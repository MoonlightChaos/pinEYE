"""PinEye 命令行入口：sessions / export / check / run / validate-rules / optimize-pins。"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from pineye import __version__
from pineye.checker import run_checks
from pineye.exporter import (
    ExportArtifacts,
    ExportError,
    export_live_session,
    export_project,
    list_live_sessions,
    project_source,
    protect_output,
)
from pineye.optimizer import explore_pin_optimizations
from pineye.parsers import parse_bom_csv, parse_netlist_json
from pineye.reporter import render_markdown_report, render_optimization_markdown
from pineye.rules import RuleSchemaError, load_rules

EXIT_PASS = 0
EXIT_CHECK_FAILED = 1
EXIT_RUNTIME_ERROR = 2


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pineye",
        description="全视之眼 (PinEye) — 面向嘉立创 EDA 专业版的原理图设计意图与 BOM 只读校验工具",
    )
    parser.add_argument("--version", action="version", version=f"pineye {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    # sessions
    p_sess = sub.add_parser("sessions", help="查看当前已打开的嘉立创 EDA 桌面窗口会话")
    p_sess.add_argument("--lceda-bin", default="lceda-pro", help="嘉立创 EDA CLI 路径或命令名")
    p_sess.add_argument("--json", action="store_true", help="以 JSON 格式输出会话列表")

    # export
    p_export = sub.add_parser("export", help="从工程副本或已打开 EDA 窗口只读导出网表与 BOM")
    p_export.add_argument("--project", help="工程路径（.epro2 文件或 .eprj3 目录）")
    p_export.add_argument("--live", action="store_true", help="直连当前已打开的嘉立创 EDA 窗口")
    p_export.add_argument("--session", help="指定要直连的 EDA 会话 ID（隐含 --live）")
    p_export.add_argument("--out-dir", required=True, help="导出产物输出目录")
    p_export.add_argument("--lceda-bin", default="lceda-pro", help="嘉立创 EDA CLI 路径或命令名")
    p_export.add_argument("--include-pcb", action="store_true", help="同时导出 PCB 元件与焊盘布局快照")

    # check
    p_check = sub.add_parser("check", help="离线读取网表、BOM 与规则文件执行校验（CI 友好）")
    p_check.add_argument("--netlist", required=True, help="JLCEDA 格式网表 JSON 路径")
    p_check.add_argument("--bom", required=True, help="BOM CSV/TSV 文件路径")
    p_check.add_argument("--rules", required=True, help="PinEye YAML 规则文件路径")
    p_check.add_argument("--report", help="可选：Markdown 报告输出路径（不指定则打印到 stdout）")

    # run
    p_run = sub.add_parser("run", help="一键在临时副本或已打开 EDA 窗口导出并执行规则校验")
    p_run.add_argument("--project", help="工程路径（.epro2 文件或 .eprj3 目录）")
    p_run.add_argument("--live", action="store_true", help="直连当前已打开的嘉立创 EDA 窗口")
    p_run.add_argument("--session", help="指定要直连的 EDA 会话 ID（隐含 --live）")
    p_run.add_argument("--rules", required=True, help="PinEye YAML 规则文件路径")
    p_run.add_argument("--report", help="可选：Markdown 报告输出路径")
    p_run.add_argument("--export-dir", help="可选：保留导出中间文件的目录")
    p_run.add_argument("--lceda-bin", default="lceda-pro", help="嘉立创 EDA CLI 路径或命令名")

    # validate-rules
    p_val = sub.add_parser("validate-rules", help="仅校验规则 YAML 文件语法与结构")
    p_val.add_argument("--rules", required=True, help="PinEye YAML 规则文件路径")

    # optimize-pins (V2)
    p_opt = sub.add_parser("optimize-pins", help="布局完成后探索受 PinMux 约束的只读引脚优化建议（V2）")
    p_opt.add_argument("--netlist", help="JLCEDA 格式网表 JSON 路径（离线模式）")
    p_opt.add_argument("--pcb", help="PCB 布局导出 JSON 路径（离线模式）")
    p_opt.add_argument("--project", help="工程路径（从副本导出后直接优化）")
    p_opt.add_argument("--live", action="store_true", help="直连当前已打开的嘉立创 EDA 窗口直接分析布局")
    p_opt.add_argument("--session", help="指定要直连的 EDA 会话 ID（隐含 --live）")
    p_opt.add_argument("--rules", required=True, help="PinEye YAML 规则文件路径")
    p_opt.add_argument("--report", help="可选：优化建议 Markdown 报告输出路径")
    p_opt.add_argument("--lceda-bin", default="lceda-pro", help="嘉立创 EDA CLI 路径或命令名")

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
            include_pcb=include_pcb,
        )
    assert project is not None
    return export_project(
        project_path=project,
        out_dir=out_dir,
        lceda_bin=lceda_bin,
        include_pcb=include_pcb,
    )


def main(argv: list[str] | None = None) -> int:
    """CLI 主入口，返回标准化退出码（0=通过，1=校验失败，2=运行错误）。"""
    parser = _build_parser()
    args = parser.parse_args(argv)

    try:
        if getattr(args, "report", None):
            inputs = [
                Path(value)
                for key, value in vars(args).items()
                if key in {"project", "rules", "netlist", "bom", "pcb"} and value is not None
            ]
            if args.command == "run" and getattr(args, "project", None):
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
                    print(f"{s.session_id}\torigin={s.origin}\theadless={s.headless}\ttitle={s.title or '-'}\tpath={s.path or '-'}")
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
            use_eda = bool(args.project or args.live or args.session)
            if use_eda:
                if args.netlist or args.pcb:
                    raise ExportError("离线参数 (--netlist/--pcb) 不能与 --project/--live/--session 混用")
                with tempfile.TemporaryDirectory(prefix="pineye_opt_") as tmp_out:
                    artifacts = _acquire_eda_artifacts(
                        project=args.project,
                        live=args.live,
                        session=args.session,
                        out_dir=tmp_out,
                        lceda_bin=args.lceda_bin,
                        include_pcb=True,
                    )
                    assert artifacts.pcb_layout_path is not None
                    netlist = parse_netlist_json(artifacts.netlist_path)
                    pcb_data = json.loads(artifacts.pcb_layout_path.read_text(encoding="utf-8"))
            else:
                if not args.netlist or not args.pcb:
                    raise ExportError("离线模式需要同时提供 --netlist 与 --pcb，或使用 --live / --project 直连 EDA")
                netlist = parse_netlist_json(args.netlist)
                pcb_data = json.loads(Path(args.pcb).read_text(encoding="utf-8"))

            opt_report = explore_pin_optimizations(rules, netlist, pcb_data)
            markdown = render_optimization_markdown(opt_report)
            _write_or_print_report(markdown, args.report)
            return EXIT_PASS

        return EXIT_RUNTIME_ERROR
    except (ValueError, ExportError, OSError, subprocess.TimeoutExpired) as exc:
        print(f"[PinEye ERROR] {exc}", file=sys.stderr)
        return EXIT_RUNTIME_ERROR
