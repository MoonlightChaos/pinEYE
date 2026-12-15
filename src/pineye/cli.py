"""PinEye 命令行入口：sessions / export / check / run / review-* / signoff / optimize-* / ignore / mcp / serve。"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

from pineye import __version__, extended_cli
from pineye.checker import run_checks
from pineye.cost import analyze_bom_cost
from pineye.consistency import compare_enets
from pineye.diff import compare_snapshots, render_diff
from pineye.intent import draft_rules, rule_coverage
from pineye.snapshots import FILES, MANIFEST, evidence_source, review_identity, verify_inputs, verify_snapshot
from pineye.exporter import (
    ExportArtifacts,
    ExportError,
    export_live_session,
    export_project,
    list_live_sessions,
    select_live_session,
    project_source,
    protect_output,
)
from pineye.http_bridge import serve_http_bridge
from pineye.ignores import add_ignore, load_ignores
from pineye.mcp_server import serve_stdio_mcp
from pineye.optimizer import explore_pin_optimizations
from pineye.parsers import parse_bom_csv, parse_netlist_json
from pineye.reporter import (
    cost_report_to_dict,
    render_cost_markdown,
    render_coverage,
    render_markdown_report,
    render_optimization_markdown,
    render_stage_review_markdown,
    stage_review_to_dict,
)
from pineye.rules import RuleSchemaError, load_rules
from pineye.scoring import StageReviewResult, apply_ignores_and_score, pre_fab_signoff, review_placement, review_schematic

EXIT_PASS = 0
EXIT_CHECK_FAILED = 1
EXIT_RUNTIME_ERROR = 2


def _add_eda_source_args(parser: argparse.ArgumentParser, allow_pcb: bool = False) -> None:
    parser.add_argument("--snapshot", help="使用快照目录，自动校验已有清单")
    parser.add_argument("--project", help="工程路径（.epro2 文件或 .eprj3 目录）")
    parser.add_argument("--live", action="store_true", help="直连当前已打开的嘉立创 EDA 窗口")
    parser.add_argument("--session", help="指定要直连的 EDA 会话 ID（隐含 --live）")
    parser.add_argument("--netlist", help="离线网表 JSON 路径")
    parser.add_argument("--bom", help="离线 BOM CSV/TSV 路径")
    if allow_pcb:
        parser.add_argument("--pcb", help="离线 PCB 布局导出 JSON 路径")
    parser.add_argument(
        "--eda-bin",
        "--lceda-bin",
        dest="lceda_bin",
        default="auto",
        help="嘉立创 EDA / EasyEDA Pro CLI 路径或命令名（默认自动探测 lceda-pro / easyeda-pro）",
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pineye",
        description="全视之眼 (PinEye) — 嘉立创 EDA 原理图复核、布局优化、成本分析与 MCP/插件引擎",
    )
    parser.add_argument("--version", action="version", version=f"pineye {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    # sessions
    p_sess = sub.add_parser("sessions", help="查看当前已打开的嘉立创 EDA / EasyEDA Pro 桌面窗口会话")
    p_sess.add_argument("--eda-bin", "--lceda-bin", dest="lceda_bin", default="auto", help="EDA CLI 路径或命令名（默认自动探测 lceda-pro / easyeda-pro）")
    p_sess.add_argument("--json", action="store_true", help="以 JSON 格式输出会话列表")

    # export
    p_export = sub.add_parser("export", help="从工程副本或已打开 EDA 窗口只读导出网表与 BOM")
    p_export.add_argument("--project", help="工程路径（.epro2 文件或 .eprj3 目录）")
    p_export.add_argument("--live", action="store_true", help="直连当前已打开的 EDA 窗口")
    p_export.add_argument("--session", help="指定要直连的 EDA 会话 ID（隐含 --live）")
    p_export.add_argument("--out-dir", required=True, help="导出产物输出目录")
    p_export.add_argument("--eda-bin", "--lceda-bin", dest="lceda_bin", default="auto", help="EDA CLI 路径或命令名（默认自动探测 lceda-pro / easyeda-pro）")
    p_export.add_argument("--include-pcb", action="store_true", help="同时导出 PCB 元件与焊盘布局快照")

    p_export.add_argument("--include-drc", action="store_true", help="同时导出本版布局、原理图和 PCB 的详细 DRC 证据")

    # check (V1 严格规则)
    p_check = sub.add_parser("check", help="离线读取网表、BOM 与规则文件执行严格规则校验（CI 友好）")
    p_check.add_argument("--snapshot", help="网表与 BOM 快照目录")
    p_check.add_argument("--netlist", help="JLCEDA / EasyEDA JSON 网表路径")
    p_check.add_argument("--bom", help="BOM CSV/TSV 文件路径")
    p_check.add_argument("--rules", required=True, help="PinEye YAML 规则文件路径")
    p_check.add_argument("--report", help="可选：Markdown 报告输出路径（不指定则打印到 stdout）")

    draft = sub.add_parser("draft-rules", help="从已知基准网表和 BOM 生成待审核 YAML")
    _add_eda_source_args(draft)
    draft.add_argument("--net", action="append", help="仅保护指定网络，可重复")
    draft.add_argument("--part", action="append", help="仅保护指定位号，可重复")
    draft.add_argument("--name", default="", help="草稿工程名称")
    draft.add_argument("--out", dest="report", help="写入新的 YAML 文件，默认输出到终端")

    coverage = sub.add_parser("coverage", help="列出显式规则覆盖率及未受保护的接口网络")
    _add_eda_source_args(coverage)
    coverage.add_argument("--rules", required=True)
    coverage.add_argument("--report")
    coverage.add_argument("--json", action="store_true")

    compare = sub.add_parser("diff", help="比较两个快照中的改网、换料、贴装和焊盘差异")
    compare.add_argument("--before", required=True)
    compare.add_argument("--after", required=True)
    compare.add_argument("--fail-on-change", action="store_true", help="发现变化时返回 1")
    compare.add_argument("--report")
    compare.add_argument("--json", action="store_true")

    verify = sub.add_parser("verify-snapshot", help="核对清单和同批快照文件的 SHA-256")
    verify.add_argument("directory")

    enet = sub.add_parser("check-enet", help="直接比对原理图和 PCB 的两份 .enet 网表")
    enet.add_argument("--netlist", required=True, help="原理图 .enet")
    enet.add_argument("--pcb-netlist", required=True, help="PCB .enet")
    enet.add_argument("--report")
    enet.add_argument("--json", action="store_true")

    # run (V1 一键)
    p_run = sub.add_parser("run", help="一键在临时副本或已打开 EDA 窗口导出并执行严格规则校验")
    p_run.add_argument("--project", help="工程路径（.epro2 文件或 .eprj3 目录）")
    p_run.add_argument("--live", action="store_true", help="直连当前已打开的 EDA 窗口")
    p_run.add_argument("--session", help="指定要直连的 EDA 会话 ID（隐含 --live）")
    p_run.add_argument("--rules", required=True, help="PinEye YAML 规则文件路径")
    p_run.add_argument("--report", help="可选：Markdown 报告输出路径")
    p_run.add_argument("--export-dir", help="可选：保留导出中间文件的目录")
    p_run.add_argument("--eda-bin", "--lceda-bin", dest="lceda_bin", default="auto", help="EDA CLI 路径或命令名（默认自动探测 lceda-pro / easyeda-pro）")

    # validate-rules
    p_val = sub.add_parser("validate-rules", help="仅校验规则 YAML 文件语法与结构")
    p_val.add_argument("--rules", required=True, help="PinEye YAML 规则文件路径")

    # optimize-pins (V2 独立引脚优化)
    p_opt = sub.add_parser("optimize-pins", help="布局完成后探索受 PinMux 约束的只读引脚优化建议（V2）")
    _add_eda_source_args(p_opt, allow_pcb=True)
    p_opt.add_argument("--rules", required=True, help="PinEye YAML 规则文件路径")
    p_opt.add_argument("--report", help="可选：优化建议 Markdown 报告输出路径")

    # 按钮 1：review-schematic
    p_rs = sub.add_parser("review-schematic", help="按钮 1【原理图确认】：规则 + 通用启发式 + 评分红黄绿灯")
    _add_eda_source_args(p_rs, allow_pcb=False)
    p_rs.add_argument("--rules", help="可选：PinEye YAML 规则文件路径")
    p_rs.add_argument("--ignores", help="可选：人工忽略列表 JSON 文件路径")
    p_rs.add_argument("--report", help="可选：Markdown 报告输出路径")
    p_rs.add_argument("--json", action="store_true", help="以 JSON 格式输出评分与详情")

    # 按钮 2：review-placement
    p_rp = sub.add_parser("review-placement", help="按钮 2【布局后中期确认】：布局距离启发式 + Pin 优化 + 评分红黄绿灯")
    _add_eda_source_args(p_rp, allow_pcb=True)
    p_rp.add_argument("--rules", help="可选：PinEye YAML 规则文件路径")
    p_rp.add_argument("--ignores", help="可选：人工忽略列表 JSON 文件路径")
    p_rp.add_argument("--report", help="可选：Markdown 报告输出路径")
    p_rp.add_argument("--json", action="store_true", help="以 JSON 格式输出评分与详情")

    # 按钮 3：signoff
    p_so = sub.add_parser("signoff", help="按钮 3【投板前确认】：综合原理图/BOM/布局/DRC 签核与投板建议")
    p_so.add_argument("--include-drc", action="store_true", help="从工程或会话一次取得同批布局及两端 DRC")
    p_so.add_argument("--require-go", action="store_true", help="CI 严格模式，黄灯也返回 1")
    p_so.add_argument("--sch-drc", help="本版原理图的详细 DRC JSON 文件")
    p_so.add_argument("--pcb-drc", help="本版 PCB 的详细 DRC JSON 文件")
    _add_eda_source_args(p_so, allow_pcb=True)
    p_so.add_argument("--rules", help="可选：PinEye YAML 规则文件路径")
    p_so.add_argument("--ignores", help="可选：人工忽略列表 JSON 文件路径")
    p_so.add_argument("--report", help="可选：Markdown 报告输出路径")
    p_so.add_argument("--json", action="store_true", help="以 JSON 格式输出评分与签核结论")

    # 按钮 4：optimize-cost
    p_oc = sub.add_parser("optimize-cost", help="按钮 4【成本优化】：BOM 基础库覆盖率、扩展库提醒与同值多料号归一")
    _add_eda_source_args(p_oc, allow_pcb=False)
    p_oc.add_argument("--report", help="可选：Markdown 报告输出路径")
    p_oc.add_argument("--json", action="store_true", help="以 JSON 格式输出优化建议")

    # ignore
    p_ign = sub.add_parser("ignore", help="人工确认忽略指定黄灯告警 Key（红灯不可忽略）")
    p_ign.add_argument("--ignores-file", required=True, help="忽略列表 JSON 文件路径")
    p_ign.add_argument("--key", required=True, help="待忽略的黄灯 finding_key")
    p_ign.add_argument("--reason", default="人工确认无需处理", help="忽略原因说明")

    # mcp
    sub.add_parser("mcp", help="启动本地 STDIO MCP Server（暴露 4 大评审工具给任意 MCP 客户端）")

    # serve
    p_srv = sub.add_parser("serve", help="启动本地 HTTP Bridge 服务（供嘉立创 EDA 扩展面板调用）")
    p_srv.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    p_srv.add_argument("--port", type=int, default=18421, help="监听端口（默认 18421）")
    p_srv.add_argument("--allow-origin", action="append", default=[], help="额外允许的 EDA 面板 Origin，需完整匹配")
    p_srv.add_argument("--ignores-file", help="可选：默认人工忽略列表 JSON 文件路径")

    p_srv.add_argument("--open", action="store_true", help="在默认浏览器打开本地工作台")
    for stage in (p_check, p_rs, p_so, p_oc, draft):
        extended_cli.variant_args(stage)
    extended_cli.register(sub)
    return parser


def _write_or_print_report(markdown: str, report_path: str | None) -> None:
    if report_path:
        out = Path(report_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=out.parent, delete=False) as tmp:
            pending = Path(tmp.name)
        try:
            pending.write_text(markdown, encoding="utf-8")
            pending.replace(out)
        finally:
            pending.unlink(missing_ok=True)
    else:
        sys.stdout.write(markdown)
        if not markdown.endswith("\n"):
            sys.stdout.write("\n")


def _cmd_check(
    netlist_path: str | Path,
    bom_path: str | Path,
    rules_path: str | Path,
    report_path: str | None,
    args: argparse.Namespace | None = None,
) -> int:
    rules = load_rules(rules_path)
    if not (rules.connections or rules.isolated_nets or rules.bom_rules or rules.power_domains):
        raise RuleSchemaError("check 至少需要一条连接、隔离、供电或 BOM 规则")
    netlist = parse_netlist_json(netlist_path)
    bom_entries = extended_cli.variant_bom(args, netlist, parse_bom_csv(bom_path))
    report = run_checks(rules, netlist, bom_entries)
    markdown = render_markdown_report(report, rule_coverage(netlist, bom_entries, rules))
    _write_or_print_report(markdown, report_path)
    return EXIT_PASS if report.failed == 0 else EXIT_CHECK_FAILED


def _acquire_eda_artifacts(
    *,
    project: str | None,
    live: bool,
    session: str | None,
    out_dir: str | Path,
    lceda_bin: str,
    include_pcb: bool,
    include_drc: bool = False,
) -> ExportArtifacts:
    use_live = live or bool(session)
    if project and use_live:
        raise ExportError("--project 与 --live/--session 不能同时使用")
    if not project and not use_live:
        raise ExportError("请指定 --project <工程路径>，或使用 --live / --session <会话ID> 直连已打开的 EDA 窗口")

    if use_live:
        return export_live_session(
            out_dir=out_dir,
            session_id=session,
            lceda_bin=lceda_bin,
            include_pcb=include_pcb, include_drc=include_drc,
        )
    assert project is not None
    return export_project(
        project_path=project,
        out_dir=out_dir,
        lceda_bin=lceda_bin,
        include_pcb=include_pcb, include_drc=include_drc,
    )


def _load_stage_inputs(args: argparse.Namespace, need_bom: bool, need_pcb: bool) -> tuple[object, dict, dict | None]:
    use_eda = bool(getattr(args, "project", None) or getattr(args, "live", False) or getattr(args, "session", None))
    has_offline = bool(getattr(args, "netlist", None) or getattr(args, "bom", None) or getattr(args, "pcb", None))
    if use_eda and has_offline:
        raise ExportError("离线参数 (--netlist/--bom/--pcb) 不能与 --project/--live/--session 混用")

    if use_eda:
        with tempfile.TemporaryDirectory(prefix="pineye_stage_") as tmp_out:
            artifacts = _acquire_eda_artifacts(
                project=args.project,
                live=args.live,
                session=args.session,
                out_dir=tmp_out,
                lceda_bin=args.lceda_bin,
                include_pcb=need_pcb,
            )
            netlist = parse_netlist_json(artifacts.netlist_path)
            bom = parse_bom_csv(artifacts.bom_path) if need_bom else {}
            pcb = (
                json.loads(artifacts.pcb_layout_path.read_text(encoding="utf-8"))
                if artifacts.pcb_layout_path
                else None
            )
            return netlist, extended_cli.variant_bom(args, netlist, bom), pcb

    net_arg = getattr(args, "netlist", None)
    bom_arg = getattr(args, "bom", None)
    pcb_arg = getattr(args, "pcb", None)
    if not net_arg:
        raise ExportError("请提供离线文件 (--netlist ...)，或使用 --live / --project")
    if need_bom and not bom_arg:
        raise ExportError("离线模式下缺少 --bom 参数")
    if need_pcb and not pcb_arg:
        raise ExportError("离线模式下缺少 --pcb 参数")

    netlist = parse_netlist_json(net_arg)
    bom = parse_bom_csv(bom_arg) if need_bom else {}
    pcb = json.loads(Path(pcb_arg).read_text(encoding="utf-8")) if pcb_arg else None
    return netlist, extended_cli.variant_bom(args, netlist, bom), pcb


def _offline_inputs(args: argparse.Namespace) -> dict | None:
    """解析目录简写，或核对用户显式给出的离线文件。"""
    folder = getattr(args, "snapshot", None)
    use_eda = any(getattr(args, key, None) for key in ("project", "live", "session"))
    if folder:
        if use_eda or any(getattr(args, key, None) for key in FILES):
            raise ValueError("--snapshot 不能与独立文件、工程或活动会话混用")
        for key, name in FILES.items():
            path = Path(folder) / name
            if hasattr(args, key) and (key in ("netlist", "bom") or path.is_file()):
                setattr(args, key, str(path))
    if args.command == "check" and not (args.netlist and args.bom):
        raise ValueError("check 需要 --snapshot 或 --netlist 与 --bom")
    if args.command == "signoff":
        if args.include_drc and not use_eda:
            raise ValueError("--include-drc 需要指定工程或活动会话")
        if use_eda and (args.sch_drc or args.pcb_drc):
            raise ValueError("工程签核请用 --include-drc，外部 DRC 请配合同批离线快照")
    return verify_inputs({key: getattr(args, key, None) for key in FILES})


def _signoff(args: argparse.Namespace, rules, ignores, manifest):
    if args.include_drc:
        with tempfile.TemporaryDirectory(prefix="pineye_signoff_") as out:
            _acquire_eda_artifacts(project=args.project, live=args.live, session=args.session,
                                   out_dir=out, lceda_bin=args.lceda_bin, include_pcb=True, include_drc=True)
            offline = argparse.Namespace(**vars(args))
            offline.project, offline.live, offline.session = None, False, None
            offline.snapshot, offline.include_drc = out, False
            return _signoff(offline, rules, ignores, _offline_inputs(offline))
    has_pcb_source = bool(args.pcb or args.project or args.live or args.session)
    netlist, bom, pcb_data = _load_stage_inputs(args, need_bom=True, need_pcb=has_pcb_source)
    netlist = replace(netlist, project_id=review_identity(manifest, pcb_data, netlist.project_id))
    result = pre_fab_signoff(
        netlist, bom, pcb_layout=pcb_data, rules=rules, ignores=ignores,
        sch_drc=json.loads(Path(args.sch_drc).read_text(encoding="utf-8")) if args.sch_drc else None,
        pcb_drc=json.loads(Path(args.pcb_drc).read_text(encoding="utf-8")) if args.pcb_drc else None,
    )
    source = evidence_source(manifest, session=not args.netlist)
    return replace(result, evidence={**result.evidence, "snapshot": source})


def _emit(args: argparse.Namespace, data: dict, markdown: str) -> None:
    text = json.dumps(data, ensure_ascii=False, indent=2) if args.json else markdown
    _write_or_print_report(text, args.report)


def main(argv: list[str] | None = None) -> int:
    """CLI 主入口，返回标准化退出码（0=通过，1=校验失败，2=运行错误）。"""
    parser = _build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command in extended_cli.COMMANDS:
            return extended_cli.execute(args, _write_or_print_report)
        manifest = _offline_inputs(args) if hasattr(args, "snapshot") else None
        if getattr(args, "report", None):
            inputs = [
                Path(value)
                for key, value in vars(args).items()
                if key in {"project", "rules", "netlist", "bom", "pcb", "ignores", "variants", "sch_drc", "pcb_drc", "pcb_netlist"} and value is not None
            ]
            folders = {Path(value).parent for key, value in vars(args).items() if key in FILES and value}
            if args.command == "diff":
                folders.update([Path(args.before), Path(args.after)])
            for folder in folders:
                inputs.extend(folder / name for name in (*FILES.values(), MANIFEST))
            if getattr(args, "live", False) or getattr(args, "session", None):
                session = select_live_session(args.lceda_bin, args.session)
                args.session = session.session_id
                if session.path:
                    inputs.append(project_source(Path(session.path)))
            if getattr(args, "project", None):
                inputs.append(project_source(Path(args.project)))
            if getattr(args, "export_dir", None):
                export_dir = Path(args.export_dir)
                inputs.extend(export_dir / name for name in (*FILES.values(), MANIFEST))
                if Path(args.report).resolve() == export_dir.resolve():
                    raise ExportError("报告路径与导出目录相同")
            protect_output(Path(args.report), inputs)

        if args.command == "verify-snapshot":
            data = verify_snapshot(Path(args.directory))
            print(f"快照清单校验通过，已核对 {len(data['files'])} 个文件。")
            return EXIT_PASS

        if args.command == "diff":
            for folder in (Path(args.before), Path(args.after)):
                verify_snapshot(folder, required=False)
            data = compare_snapshots(Path(args.before), Path(args.after))
            _emit(args, data, render_diff(data))
            return EXIT_CHECK_FAILED if args.fail_on_change and data["changes"] else EXIT_PASS

        if args.command == "check-enet":
            schematic = parse_netlist_json(args.netlist)
            board = parse_netlist_json(args.pcb_netlist, pcb=True)
            if Path(args.netlist).samefile(args.pcb_netlist):
                raise ValueError("请分别提供原理图和 PCB 网表")
            findings, summary = apply_ignores_and_score(compare_enets(schematic, board))
            result = StageReviewResult("enet", schematic.project_id or "NET", summary, findings)
            _emit(args, stage_review_to_dict(result), render_stage_review_markdown(result))
            return EXIT_CHECK_FAILED if summary.error_count else EXIT_PASS

        if args.command in ("draft-rules", "coverage"):
            netlist, bom, _ = _load_stage_inputs(args, need_bom=True, need_pcb=False)
            if args.command == "coverage":
                data = rule_coverage(netlist, bom, load_rules(args.rules))
                _emit(args, data, render_coverage(data))
            else:
                draft = draft_rules(netlist, bom, nets=args.net, parts=args.part, project=args.name)
                if args.report:
                    out = Path(args.report)
                    out.parent.mkdir(parents=True, exist_ok=True)
                    with out.open("x", encoding="utf-8") as file:
                        file.write(draft["rulesYaml"])
                else:
                    sys.stdout.write(draft["rulesYaml"])
            return EXIT_PASS

        if args.command == "sessions":
            sessions = list_live_sessions(args.lceda_bin)
            if args.json:
                print(
                    json.dumps(
                        [
                            {
                                "sessionId": s.session_id,
                                "origin": s.origin,
                                "headless": s.headless,
                                "title": s.title,
                                "path": s.path,
                            }
                            for s in sessions
                        ],
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            elif not sessions:
                print("当前没有活动中的嘉立创 EDA 会话。")
            else:
                for s in sessions:
                    print(
                        f"{s.session_id}\torigin={s.origin}\theadless={s.headless}\ttitle={s.title or '-'}\tpath={s.path or '-'}"
                    )
            return EXIT_PASS

        if args.command == "validate-rules":
            rules = load_rules(args.rules)
            print(
                f"规则校验通过: project='{rules.project}', "
                f"connections={len(rules.connections)}, "
                f"isolated_nets={len(rules.isolated_nets)}, "
                f"bom_rules={len(rules.bom_rules)}, "
                f"pinmux_constraints={len(rules.pinmux_constraints)}, "
                f"power_domains={len(rules.power_domains)}, io_levels={len(rules.io_levels)}"
            )
            return EXIT_PASS

        if args.command == "export":
            artifacts = _acquire_eda_artifacts(
                project=args.project,
                live=args.live,
                session=args.session,
                out_dir=args.out_dir,
                lceda_bin=args.lceda_bin,
                include_pcb=args.include_pcb,
                include_drc=args.include_drc,
            )
            print(
                json.dumps(
                    {
                        "ok": True,
                        "mode": "live" if (args.live or args.session) else "project-copy",
                        "sessionId": artifacts.session_id,
                        "projectName": artifacts.project_name,
                        "netlist": str(artifacts.netlist_path),
                        "bom": str(artifacts.bom_path),
                        "pcbLayout": str(artifacts.pcb_layout_path) if artifacts.pcb_layout_path else None,
                        "schDrc": str(artifacts.sch_drc_path) if artifacts.sch_drc_path else None,
                        "pcbDrc": str(artifacts.pcb_drc_path) if artifacts.pcb_drc_path else None,
                        "manifest": str(artifacts.netlist_path.parent / MANIFEST),
                        "sourceSha256": artifacts.source_sha256_after,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return EXIT_PASS

        if args.command == "check":
            return _cmd_check(args.netlist, args.bom, args.rules, args.report, args)

        if args.command == "run":
            if args.export_dir:
                artifacts = _acquire_eda_artifacts(
                    project=args.project,
                    live=args.live,
                    session=args.session,
                    out_dir=args.export_dir,
                    lceda_bin=args.lceda_bin,
                    include_pcb=False,
                )
                return _cmd_check(artifacts.netlist_path, artifacts.bom_path, args.rules, args.report)

            with tempfile.TemporaryDirectory(prefix="pineye_export_") as tmp_out:
                artifacts = _acquire_eda_artifacts(
                    project=args.project,
                    live=args.live,
                    session=args.session,
                    out_dir=tmp_out,
                    lceda_bin=args.lceda_bin,
                    include_pcb=False,
                )
                return _cmd_check(artifacts.netlist_path, artifacts.bom_path, args.rules, args.report)

        if args.command == "optimize-pins":
            rules = load_rules(args.rules)
            netlist, bom, pcb_data = _load_stage_inputs(args, need_bom=bool(args.bom), need_pcb=True)
            assert pcb_data is not None
            opt_report = explore_pin_optimizations(rules, netlist, pcb_data, bom)
            markdown = render_optimization_markdown(opt_report)
            _write_or_print_report(markdown, args.report)
            return EXIT_PASS

        if args.command in ("review-schematic", "review-placement", "signoff"):
            rules = load_rules(args.rules) if args.rules else None
            ignores = load_ignores(args.ignores)
            if args.command == "review-schematic":
                netlist, bom, _ = _load_stage_inputs(args, need_bom=True, need_pcb=False)
                res = review_schematic(netlist, bom, rules=rules, ignores=ignores)
            elif args.command == "review-placement":
                netlist, _, pcb_data = _load_stage_inputs(args, need_bom=False, need_pcb=True)
                assert pcb_data is not None
                res = review_placement(netlist, pcb_data, rules=rules, ignores=ignores)
            else:
                res = _signoff(args, rules, ignores, manifest)
            _emit(args, stage_review_to_dict(res), render_stage_review_markdown(res))
            if args.command == "signoff" and args.require_go and res.verdict != "GO":
                return EXIT_CHECK_FAILED
            return EXIT_PASS if res.summary.error_count == 0 else EXIT_CHECK_FAILED

        if args.command == "optimize-cost":
            netlist, bom, _ = _load_stage_inputs(args, need_bom=True, need_pcb=False)
            cost_res = analyze_bom_cost(netlist, bom)
            output_text = (
                json.dumps(cost_report_to_dict(cost_res), ensure_ascii=False, indent=2)
                if args.json
                else render_cost_markdown(cost_res)
            )
            _write_or_print_report(output_text, args.report)
            return EXIT_PASS

        if args.command == "ignore":
            updated = add_ignore(args.ignores_file, args.key, reason=args.reason)
            print(f"已忽略黄灯条目 '{args.key}'，当前共有 {len(updated)} 条忽略记录 ({args.ignores_file})")
            return EXIT_PASS

        if args.command == "mcp":
            return serve_stdio_mcp()

        if args.command == "serve":
            serve_http_bridge(
                host=args.host, open_browser=args.open,
                allowed_origins=tuple(args.allow_origin),
                port=args.port,
                ignores_path=Path(args.ignores_file) if args.ignores_file else None,
            )
            return EXIT_PASS

        return EXIT_RUNTIME_ERROR
    except (ValueError, ExportError, OSError, subprocess.TimeoutExpired) as exc:
        print(f"[PinEye ERROR] {exc}", file=sys.stderr)
        return EXIT_RUNTIME_ERROR
