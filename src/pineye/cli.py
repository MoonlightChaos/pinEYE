"""PinEye 命令行入口：export / check / run / validate-rules / optimize-pins。"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from pineye import __version__
from pineye.checker import run_checks
from pineye.exporter import ExportError, export_project, project_source, protect_output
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

    # export
    p_export = sub.add_parser("export", help="从 .epro2 或 .eprj3 工程副本只读导出网表与 BOM")
    p_export.add_argument("--project", required=True, help="工程路径（.epro2 文件或 .eprj3 目录）")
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
    p_run = sub.add_parser("run", help="一键在临时副本导出并执行规则校验（不修改原工程）")
    p_run.add_argument("--project", required=True, help="工程路径（.epro2 文件或 .eprj3 目录）")
    p_run.add_argument("--rules", required=True, help="PinEye YAML 规则文件路径")
    p_run.add_argument("--report", help="可选：Markdown 报告输出路径")
    p_run.add_argument("--export-dir", help="可选：保留导出中间文件的目录")
    p_run.add_argument("--lceda-bin", default="lceda-pro", help="嘉立创 EDA CLI 路径或命令名")

    # validate-rules
    p_val = sub.add_parser("validate-rules", help="仅校验规则 YAML 文件语法与结构")
    p_val.add_argument("--rules", required=True, help="PinEye YAML 规则文件路径")

    # optimize-pins (V2)
    p_opt = sub.add_parser("optimize-pins", help="布局完成后探索受 PinMux 约束的只读引脚优化建议（V2）")
    p_opt.add_argument("--netlist", required=True, help="JLCEDA 格式网表 JSON 路径")
    p_opt.add_argument("--pcb", required=True, help="PCB 布局导出 JSON 路径")
    p_opt.add_argument("--rules", required=True, help="PinEye YAML 规则文件路径")
    p_opt.add_argument("--report", help="可选：优化建议 Markdown 报告输出路径")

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


def _cmd_check(netlist_path: str | Path, bom_path: str | Path, rules_path: str | Path, report_path: str | None) -> int:
    rules = load_rules(rules_path)
    if not (rules.connections or rules.isolated_nets or rules.bom_rules):
        raise RuleSchemaError("check 至少需要一条连接、隔离或 BOM 规则")
    netlist = parse_netlist_json(netlist_path)
    bom_entries = parse_bom_csv(bom_path)
    report = run_checks(rules, netlist, bom_entries)
    markdown = render_markdown_report(report)
    _write_or_print_report(markdown, report_path)
    return EXIT_PASS if report.failed == 0 else EXIT_CHECK_FAILED


def main(argv: list[str] | None = None) -> int:
    """CLI 主入口，返回标准化退出码（0=通过，1=校验失败，2=运行错误）。"""
    parser = _build_parser()
    args = parser.parse_args(argv)

    try:
        if getattr(args, "report", None):
            inputs = [Path(value) for key, value in vars(args).items()
                      if key in {"project", "rules", "netlist", "bom", "pcb"}]
            if args.command == "run":
                inputs.append(project_source(Path(args.project)))
            if getattr(args, "export_dir", None):
                export_dir = Path(args.export_dir)
                inputs.extend(export_dir / name for name in ("netlist.json", "bom.csv", "pcb_layout.json"))
                if Path(args.report).resolve() == export_dir.resolve():
                    raise ExportError("报告路径与导出目录相同")
            protect_output(Path(args.report), inputs)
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
            artifacts = export_project(
                project_path=args.project,
                out_dir=args.out_dir,
                lceda_bin=args.lceda_bin,
                include_pcb=args.include_pcb,
            )
            print(
                json.dumps(
                    {
                        "ok": True,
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
                artifacts = export_project(
                    project_path=args.project,
                    out_dir=args.export_dir,
                    lceda_bin=args.lceda_bin,
                )
                return _cmd_check(artifacts.netlist_path, artifacts.bom_path, args.rules, args.report)

            with tempfile.TemporaryDirectory(prefix="pineye_export_") as tmp_out:
                artifacts = export_project(
                    project_path=args.project,
                    out_dir=tmp_out,
                    lceda_bin=args.lceda_bin,
                )
                return _cmd_check(artifacts.netlist_path, artifacts.bom_path, args.rules, args.report)

        if args.command == "optimize-pins":
            rules = load_rules(args.rules)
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
