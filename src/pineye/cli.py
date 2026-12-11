"""PinEye 命令行入口：sessions / export / check / run / review-* / signoff / optimize-* / ignore / mcp / serve。"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from pineye import __version__
from pineye.checker import run_checks
from pineye.cost import analyze_bom_cost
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
    render_markdown_report,
    render_optimization_markdown,
    render_stage_review_markdown,
    stage_review_to_dict,
)
from pineye.rules import RuleSchemaError, load_rules
from pineye.scoring import pre_fab_signoff, review_placement, review_schematic

EXIT_PASS = 0
EXIT_CHECK_FAILED = 1
EXIT_RUNTIME_ERROR = 2


def _add_eda_source_args(parser: argparse.ArgumentParser, allow_pcb: bool = False) -> None:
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
    p_check.add_argument("--netlist", required=True, help="JLCEDA / EasyEDA JSON 网表路径")
    p_check.add_argument("--bom", required=True, help="BOM CSV/TSV 文件路径")
    p_check.add_argument("--rules", required=True, help="PinEye YAML 规则文件路径")
    p_check.add_argument("--report", help="可选：Markdown 报告输出路径（不指定则打印到 stdout）")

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
) -> int:
    rules = load_rules(rules_path)
    if not (rules.connections or rules.isolated_nets or rules.bom_rules):
        raise RuleSchemaError("check 至少需要一条连接、隔离或 BOM 规则")
    netlist = parse_netlist_json(netlist_path)
    bom_entries = parse_bom_csv(bom_path)
    report = run_checks(rules, netlist, bom_entries)
    markdown = render_markdown_report(report)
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
            return netlist, bom, pcb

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
    bom = parse_bom_csv(bom_arg) if bom_arg else {}
    pcb = json.loads(Path(pcb_arg).read_text(encoding="utf-8")) if pcb_arg else None
    return netlist, bom, pcb


def main(argv: list[str] | None = None) -> int:
    """CLI 主入口，返回标准化退出码（0=通过，1=校验失败，2=运行错误）。"""
    parser = _build_parser()
    args = parser.parse_args(argv)

    try:
        if getattr(args, "report", None):
            inputs = [
                Path(value)
                for key, value in vars(args).items()
                if key in {"project", "rules", "netlist", "bom", "pcb", "ignores", "sch_drc", "pcb_drc"} and value is not None
            ]
            if getattr(args, "live", False) or getattr(args, "session", None):
                session = select_live_session(args.lceda_bin, args.session)
                args.session = session.session_id
                if session.path:
                    inputs.append(project_source(Path(session.path)))
            if getattr(args, "project", None):
                inputs.append(project_source(Path(args.project)))
            if getattr(args, "export_dir", None):
                export_dir = Path(args.export_dir)
                inputs.extend(export_dir / name for name in ("netlist.json", "bom.csv", "pcb_layout.json"))
                if Path(args.report).resolve() == export_dir.resolve():
                    raise ExportError("报告路径与导出目录相同")
            protect_output(Path(args.report), inputs)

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
                f"pinmux_constraints={len(rules.pinmux_constraints)}"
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
                        "sourceSha256": artifacts.source_sha256_after,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return EXIT_PASS

        if args.command == "check":
            return _cmd_check(args.netlist, args.bom, args.rules, args.report)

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
            netlist, _, pcb_data = _load_stage_inputs(args, need_bom=False, need_pcb=True)
            assert pcb_data is not None
            opt_report = explore_pin_optimizations(rules, netlist, pcb_data)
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
                has_pcb_source = bool(args.pcb or args.project or args.live or args.session)
                netlist, bom, pcb_data = _load_stage_inputs(args, need_bom=True, need_pcb=has_pcb_source)
                res = pre_fab_signoff(
                    netlist, bom, pcb_layout=pcb_data, rules=rules, ignores=ignores,
                    sch_drc=json.loads(Path(args.sch_drc).read_text(encoding="utf-8")) if args.sch_drc else None,
                    pcb_drc=json.loads(Path(args.pcb_drc).read_text(encoding="utf-8")) if args.pcb_drc else None,
                )

            output_text = (
                json.dumps(stage_review_to_dict(res), ensure_ascii=False, indent=2)
                if args.json
                else render_stage_review_markdown(res)
            )
            _write_or_print_report(output_text, args.report)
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
                host=args.host,
                allowed_origins=tuple(args.allow_origin),
                port=args.port,
                ignores_path=Path(args.ignores_file) if args.ignores_file else None,
            )
            return EXIT_PASS

        return EXIT_RUNTIME_ERROR
    except (ValueError, ExportError, OSError, subprocess.TimeoutExpired) as exc:
        print(f"[PinEye ERROR] {exc}", file=sys.stderr)
        return EXIT_RUNTIME_ERROR
