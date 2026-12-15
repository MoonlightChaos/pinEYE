"""对比两版导出快照中原理图、BOM 和可用的 PCB 连接。"""

from __future__ import annotations

import html
import json
from collections import Counter, defaultdict
from pathlib import Path

from pineye.models import NetlistData
from pineye.optimizer import validate_pcb_layout
from pineye.parsers import inclusion_flag, parse_bom_csv, parse_netlist_json


def _net_endpoints(netlist: NetlistData) -> dict[str, frozenset[tuple[str, str]]]:
    return {name: frozenset((p.designator, p.number) for p in pins) for name, pins in netlist.nets.items()}


def _labels(endpoints) -> list[str]:
    return [f"{designator}.{pin}" for designator, pin in sorted(endpoints)]


def _network_changes(before: NetlistData, after: NetlistData, record) -> dict[str, str]:
    old, new = _net_endpoints(before), _net_endpoints(after)
    # 只有旧名消失、新名出现且所有物理端点完全一致时归为改名。
    # 若 A 和 B 都仍存在，彼此交换一个端点必须保留为同名网络的连接变更。
    new_by_signature: dict[frozenset, list[str]] = defaultdict(list)
    for name in new.keys() - old.keys():
        new_by_signature[new[name]].append(name)
    old_signatures = Counter(old[name] for name in old.keys() - new.keys())
    renames = {}
    for name in old.keys() - new.keys():
        matches = new_by_signature[old[name]]
        if old_signatures[old[name]] == 1 and len(matches) == 1:
            renames[name] = matches[0]
            record("net_renamed", name, name, matches[0])
        else:
            record("net_removed", name, _labels(old[name]), None)
    for name in new.keys() - old.keys() - set(renames.values()):
        record("net_added", name, None, _labels(new[name]))
    for name in old.keys() & new.keys():
        if old[name] != new[name]:
            record("net_rewired", name, _labels(old[name] - new[name]), _labels(new[name] - old[name]))
    return renames


def _pcb_pad_nets(path: Path) -> dict[tuple[str, str], set[str]]:
    layout = json.loads(path.read_text(encoding="utf-8-sig"))
    validate_pcb_layout(layout)
    nets = defaultdict(set)
    for component in layout["components"]:
        des = str(component.get("designator") or "").strip()
        for pad in component["pads"]:
            number = str(pad.get("padNumber", "")).strip() if pad.get("padNumber") is not None else ""
            if des and number:
                # 编号相同的多个物理焊盘可共同代表一个电气引脚。
                nets[des, number].add(pad["net"].strip())
    return nets


def _compare_records(old: dict, new: dict, prefix: str, fields: dict, record) -> None:
    def values(item):
        return {name: getattr(item, attr) for name, attr in fields.items()}

    for ref in old.keys() - new.keys():
        record(f"{prefix}_removed", ref, values(old[ref]), None)
    for ref in new.keys() - old.keys():
        record(f"{prefix}_added", ref, None, values(new[ref]))
    for ref in old.keys() & new.keys():
        for name, attr in fields.items():
            a, b = getattr(old[ref], attr), getattr(new[ref], attr)
            if a != b:
                kind = "schematic" if prefix == "component" else prefix
                record(f"{kind}_{name}_changed", ref, a, b)


def compare_snapshots(before: Path, after: Path) -> dict:
    """读取目录内的 netlist.json、bom.csv，以及双方均提供的 pcb_layout.json。"""
    before, after = Path(before), Path(after)
    old_netlist, new_netlist = (parse_netlist_json(root / "netlist.json") for root in (before, after))
    old_bom, new_bom = (parse_bom_csv(root / "bom.csv") for root in (before, after))
    changes = []

    def record(kind, target, previous, current):
        changes.append(dict(kind=kind, target=target, before=previous, after=current))

    renames = _network_changes(old_netlist, new_netlist, record)
    component_fields = {"mpn": "manufacturer_part", "supplier_part": "supplier_part",
                        "footprint": "footprint_name", "device": "device_name"}
    bom_fields = {"mpn": "manufacturer_part", "supplier_part": "supplier_part", "footprint": "footprint",
                  "populate": "populate", "value": "value"}
    _compare_records(old_netlist.components, new_netlist.components, "component", component_fields, record)
    _compare_records(old_bom, new_bom, "bom", bom_fields, record)

    old_pcb, new_pcb = (root / "pcb_layout.json" for root in (before, after))
    pcb_compared = old_pcb.is_file() and new_pcb.is_file()
    new = _pcb_pad_nets(new_pcb) if new_pcb.is_file() and (pcb_compared or renames) else None
    if pcb_compared:
        old = _pcb_pad_nets(old_pcb)
        assert new is not None
        for key in old.keys() | new.keys():
            target = ".".join(key)
            if key not in old:
                record("pcb_pad_added", target, None, sorted(new[key]))
            elif key not in new:
                record("pcb_pad_removed", target, sorted(old[key]), None)
            elif old[key] != new[key]:
                if {renames.get(net, net) for net in old[key]} != new[key]:
                    record("pcb_pad_net_changed", target, sorted(old[key]), sorted(new[key]))

    changes.sort(key=lambda item: (item["kind"], item["target"]))
    counts = dict(sorted(Counter(item["kind"] for item in changes).items()))
    rename_sync = []
    for before_name, after_name in sorted(renames.items()):
        endpoints = sorted({(p.designator, p.number) for p in new_netlist.nets[after_name]
                            if inclusion_flag(new_netlist.components[p.designator].convert_to_pcb) is not False})
        pending = []
        if new is not None:
            for endpoint in endpoints:
                actual = new.get(endpoint)
                if actual != {after_name}:
                    pending.append({"target": ".".join(endpoint), "expected": after_name,
                                    "actual": sorted(actual) if actual is not None else None})
        rename_sync.append({
            "before": before_name, "after": after_name, "total": len(endpoints),
            "matched": len(endpoints) - len(pending) if new is not None else None,
            "unsynced": pending,
        })
    return {"changes": changes, "renameSync": rename_sync,
            "summary": {"total": len(changes), "counts": counts, "pcb_compared": pcb_compared}}


_LABELS = {
    "net_renamed": "网络改名", "net_added": "新增网络", "net_removed": "删除网络",
    "net_rewired": "网络端点变化（移出 → 加入）", "component_added": "原理图新增器件",
    "component_removed": "原理图删除器件", "bom_added": "BOM 新增位号", "bom_removed": "BOM 删除位号",
    "pcb_pad_added": "PCB 新增焊盘", "pcb_pad_removed": "PCB 删除焊盘", "pcb_pad_net_changed": "PCB 焊盘换网",
}
_FIELD_LABELS = {"mpn": "原厂料号", "supplier_part": "供应商料号", "footprint": "封装",
                 "populate": "贴装状态", "value": "标称值", "device": "器件名称"}


def _kind_label(kind: str) -> str:
    if kind in _LABELS:
        return _LABELS[kind]
    source, field = kind.removesuffix("_changed").split("_", 1)
    return f"{'BOM' if source == 'bom' else '原理图'} {_FIELD_LABELS.get(field, field)}变化"


def _table_value(value) -> str:
    if isinstance(value, dict):
        return "，".join(f"{_FIELD_LABELS.get(k, k)}={_table_value(v)}" for k, v in value.items() if v != "")
    if isinstance(value, list):
        return "，".join(_table_value(item) for item in value) or "—"
    if value is True:
        return "贴装"
    if value is False:
        return "不贴装（DNP）"
    if value is None:
        return "—"
    return (html.escape(str(value)).replace("\\", "&#92;").replace("|", "&#124;")
            .replace("`", "&#96;").replace("[", "&#91;").replace("]", "&#93;")
            .replace("\r", " ").replace("\n", " ") or "（空）")


def render_diff(report: dict) -> str:
    """把机器可读差异渲染为用于复核的中文 Markdown。"""
    summary = report["summary"]
    pcb_note = "已对比两侧 PCB 焊盘网络。" if summary["pcb_compared"] else "PCB 焊盘网络未比较，至少一侧缺少 pcb_layout.json。"
    lines = ["# 快照语义差异", "", f"共 {summary['total']} 项变化。{pcb_note}"]
    if report["changes"]:
        lines.extend(["", "| 变化类型 | 对象 | 变更前 | 变更后 |", "| --- | --- | --- | --- |"])
        for item in report["changes"]:
            cells = [_kind_label(item["kind"]), _table_value(item["target"]),
                     _table_value(item["before"]), _table_value(item["after"])]
            lines.append("| " + " | ".join(cells) + " |")
    for item in report.get("renameSync", []):
        name = _table_value(item["after"])
        if item["matched"] is None:
            lines.extend(["", f"改名后的 {name} 缺少新版 PCB，待核对 {item['total']} 个端点。"])
        elif item["total"] == 0:
            lines.extend(["", f"改名后的 {name} 没有需要上板的端点。"])
        else:
            lines.extend(["", f"改名后的 {name} 在新版 PCB 已同步 **{item['matched']}/{item['total']}** 个端点。"])
            if item["unsynced"]:
                lines.append("")
            for pad in item["unsynced"]:
                actual = "、".join(_table_value(n) for n in pad["actual"]) if pad["actual"] is not None else "缺少焊盘"
                lines.append(f"- {_table_value(pad['target'])} 应为 {name}，PCB 实际为 {actual}。")
    return "\n".join(lines) + "\n"
