"""The workspace, firmware, evidence and manufacturing configuration commands."""
from __future__ import annotations

import json
import tempfile
from contextlib import ExitStack
from pathlib import Path

from pineye.datasheet import confirmed_supply, read_datasheet
from pineye.exporter import export_project, protect_output
from pineye.firmware import compare_firmware
from pineye.hardware import analyze_hardware
from pineye.ignores import load_ignores
from pineye.parsers import parse_bom_csv, parse_netlist_json
from pineye.snapshots import FILES, MANIFEST, verify_snapshot
from pineye.variants import apply_variant, compare_variants, load_variants
from pineye.workbench import audit_snapshot, doctor, read_constraints, workbench_html

COMMANDS = ("audit", "hardware", "firmware", "variants", "datasheet", "doctor")


def variant_args(parser):
    parser.add_argument("--variants", help="贴装方案 YAML")
    parser.add_argument("--variant", help="选用配置中的方案名")


def variant_bom(args, netlist, entries):
    if not getattr(args, "variants", None) and not getattr(args, "variant", None):
        return entries
    if not (args.variants and args.variant):
        raise ValueError("请同时指定 --variants 和 --variant")
    return apply_variant(load_variants(args.variants), args.variant, entries, netlist)


def register(sub):
    for cmd, description in zip(COMMANDS, (
        "综合检查、风险地图、整改与复检报告", "检查电源、模块、去耦与高速信号约束",
        "联查固件 GPIO 与原理图", "列出或比较贴装方案", "摘录带页码的手册候选（需人工审核）",
        "离线诊断运行环境",
    )):
        parser = sub.add_parser(cmd, help=description)
        parser.add_argument("--report", help="Markdown 或 JSON 报告路径")
        parser.add_argument("--json", action="store_true", help="输出 JSON")
        if cmd == "doctor":
            continue
        if cmd in ("datasheet", "audit"):
            parser.add_argument("--ai", action="store_true", help="发送问题清单或手册候选至配置的模型")
        if cmd == "datasheet":
            parser.add_argument("document", type=Path)
            parser.add_argument("--confirm-supply", nargs=4, metavar=("ROW", "U1.1", "NET", "V"),
                                help="人工确认候选序号、供电脚、网络名和标称电压")
            parser.add_argument("--rule-out", type=Path, help="确认后写入全新 YAML 文件")
            continue
        sources = parser.add_mutually_exclusive_group(required=True)
        sources.add_argument("--snapshot", help="输入快照目录")
        if cmd == "audit":
            sources.add_argument("--project", help="单板工程（同时采集两端 DRC）")
            parser.add_argument("--rules")
            parser.add_argument("--ignores")
            parser.add_argument("--html", help="输出独立 HTML，可与 --report 同时使用")
            parser.add_argument("--before", help="比较的旧快照目录")
            parser.add_argument("--previous", help="上次 audit --json 的报告，用于复检")
            parser.add_argument("--require-go", action="store_true")
        if cmd in ("audit", "hardware"):
            variant_args(parser)
            parser.add_argument("--constraints", help="电源及几何约束 YAML / JSON")
            parser.add_argument("--routes", help="实测走线长度 CSV，单位 mm")
        if cmd in ("audit", "firmware"):
            parser.add_argument("--firmware", action="append", type=Path, required=cmd == "firmware",
                                help="固件映射 JSON 或 C/C++/IOC 文件，可重复")
            parser.add_argument("--mcu", help="目标位号，默认 U1")
        if cmd == "variants":
            parser.add_argument("--variants", required=True)
            parser.add_argument("--before")
            parser.add_argument("--after")


def _table(head, rows):
    def clean(value):
        return "—" if value is None else str(value).replace("|", r"\|").replace("\n", " ")
    def line(row):
        return "| " + " | ".join(map(clean, row)) + " |"
    return "\n".join([line(head), line(["---"] * len(head))] + [line(row) for row in rows])


def _markdown(cmd, data):
    if cmd == "audit":
        lines = [data["markdown"], "## 硬件分析", _markdown("hardware", data["hardware"])]
        if data["firmware"]:
            lines.extend(["## 固件核对", _markdown("firmware", data["firmware"])])
        lines.extend(["## 整改与复检", _table(["状态", "位号", "任务", "处理", "复检"],
                      [(t["status"], t["designator"], t["title"], t["action"], t["verify"]) for t in data["tasks"]])])
        if data.get("diff"):
            from pineye.diff import render_diff
            lines.append(render_diff(data["diff"]))
        if data.get("aiSummary"):
            lines += ["## AI 辅助建议（需复核）", data["aiSummary"]]
        return "\n\n".join(lines)
    if cmd == "doctor":
        return _table(["环境", "状态", "说明"], [(x["title"], x["status"], x["detail"]) for x in data["checks"]])
    if cmd == "variants":
        return "贴装方案 " + "、".join(data["variants"]) + "\n\n" + _table(
            ["位号", data.get("before", "调整前"), data.get("after", "调整后")],
            [(i["designator"], *("贴装" if i[k] else "DNP" for k in ("before", "after")))
             for i in data.get("changes", [])])
    if cmd == "firmware":
        return _table(["信号", "原理图", "固件", "状态", "说明", "位置"],
                      [(x["signal"], x["expected"], x["actual"], x["status"], x["reason"], x["source"])
                       for x in data["comparisons"]])
    if cmd == "datasheet":
        return "\n\n".join([data["note"], _table(["序号", "页码", "类别", "原文", "候选值", "置信度"],
                           [(r["index"], r["page"], r["kind"], r["quote"], r["value"], r["confidence"])
                            for r in data["candidates"]]), data["aiSummary"]])
    tables = [
        _table(["模块", "器件", "置信度", "依据"], [
            (m["title"], ", ".join(m["designators"]), m["confidence"], " / ".join(m["evidence"]))
            for m in data["modules"]]),
        _table(["风险", "位号", "引脚", "观测", "建议"], [
            (f["severity"], f.get("designator", ""), f.get("pin", ""), f["actual"], f["hint"])
            for f in data["findings"]]),
    ]
    if data["decoupling"]:
        tables.append(_table(["供电脚", "网络", "电容", "供电距离 (mil)", "回流距离 (mil)", "状态"],
                             [(x["designator"] + "." + x["pin"], x["net"], x["capacitor"], x["distance_mil"],
                               x["return_distance_mil"], x["status"]) for x in data["decoupling"]]))
    if data["differential_pairs"]:
        tables.append(_table(["差分对", "正端", "负端", "P (mm)", "N (mm)", "差值 (mm)", "状态"],
                             [(x["id"], x["positive"], x["negative"], x["positive_mm"], x["negative_mm"],
                               x["skew_mm"], x["status"]) for x in data["differential_pairs"]]))
    if data["high_speed"]:
        tables.append(_table(["高速信号", "实测 (mm)", "上限 (mm)", "来源", "状态"],
                             [(x["net"], x["length_mm"], x["max_length_mm"], x["source"], x["status"])
                              for x in data["high_speed"]]))
    return "\n\n".join(tables)


def _path(value):
    return Path(value) if value else None


def _run(args, stack):
    cmd = args.command
    if cmd == "doctor":
        return doctor()
    if cmd == "datasheet":
        return read_datasheet(args.document, ai=args.ai)
    if args.snapshot:
        folder = Path(args.snapshot)
    else:
        folder = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="pineye-audit-")))
        export_project(project_path=Path(args.project), out_dir=folder, include_pcb=True, include_drc=True)
    if cmd == "audit":
        if bool(args.variants) != bool(args.variant):
            raise ValueError("请同时指定 --variants 和 --variant")
        return audit_snapshot(folder, rules_path=_path(args.rules), constraints=_path(args.constraints),
                              routes=_path(args.routes), firmware=args.firmware, mcu=args.mcu,
                              variants=_path(args.variants), variant=args.variant or "", before=_path(args.before),
                              previous=json.loads(Path(args.previous).read_text(encoding="utf-8")) if args.previous else None,
                              ignores=load_ignores(args.ignores), ai=args.ai)
    verify_snapshot(folder, required=False)
    net = parse_netlist_json(folder / FILES["netlist"])
    if cmd == "firmware":
        return compare_firmware(net, args.firmware, args.mcu)
    bom = parse_bom_csv(folder / FILES["bom"])
    if cmd == "variants":
        catalog = load_variants(args.variants)
        if bool(args.before) != bool(args.after):
            raise ValueError("比较贴装方案时应同时指定 --before 和 --after")
        for name in catalog.names:
            apply_variant(catalog, name, bom, net)
        delta = compare_variants(catalog, args.before, args.after, bom, net) if args.before else {}
        return {"variants": catalog.names, **delta}
    board = folder / FILES["pcb"]
    layout = json.loads(board.read_text(encoding="utf-8")) if board.is_file() else None
    return analyze_hardware(net, variant_bom(args, net, bom), layout,
                            read_constraints(_path(args.constraints), _path(args.routes)))


def execute(args, write):
    inputs = [Path(v) for k, v in vars(args).items() if v and k in
              {"rules", "project", "ignores", "variants", "routes", "constraints", "document", "previous"}]
    inputs += getattr(args, "firmware", None) or []
    for name in (getattr(args, "snapshot", None), getattr(args, "before", None) if args.command == "audit" else None):
        if name:
            inputs.extend(Path(name) / n for n in (*FILES.values(), MANIFEST))
    if args.command == "datasheet" and bool(args.confirm_supply) != bool(args.rule_out):
        raise ValueError("--confirm-supply 和 --rule-out 须同时使用")
    for out in (args.report, getattr(args, "html", None), getattr(args, "rule_out", None)):
        if out:
            protect_output(Path(out), inputs)
            inputs.append(Path(out))
    with ExitStack() as stack:
        data = _run(args, stack)
    if args.command == "datasheet" and args.rule_out:
        draft = confirmed_supply(data, args.confirm_supply)
        args.rule_out.parent.mkdir(parents=True, exist_ok=True)
        with args.rule_out.open("x", encoding="utf-8") as out:
            out.write(draft)
    if getattr(args, "html", None):
        write(workbench_html(data), args.html)
    write(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) if args.json
          else _markdown(args.command, data), args.report)
    if args.command == "audit":
        return int(data["verdict"] == "NO_GO" or (args.require_go and data["verdict"] != "GO"))
    if args.command == "doctor" and not data["ok"]:
        return 2
    return int(bool(data.get("summary", {}).get("errors")))
