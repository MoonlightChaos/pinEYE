"""从已核准的样板生成可审阅的规则草稿，统计已声明的设计意图。"""

from __future__ import annotations

import re

import yaml

from pineye.checker import _resolve_pin
from pineye.heuristics import BUS_SIGNAL_KEYWORDS, _extract_rail_voltage, _is_positive_supply
from pineye.models import BomEntry, NetlistData, NetPin
from pineye.rules import PinEyeRuleSet

INTERFACE = re.compile(
    r"(?:^|[_-])(?:TX|RX|SCK|SCL|SDA|CTS|RTS|USB|CAN\d*|I2S\d*|SWDIO|SWCLK|"
    r"JTAG|MCLK|BCLK|LRCK|SDIO|LCD|FPC|RESET|RST|EN|CS\d*|D[+-])(?:$|[_-])", re.I,
)


def _interface(name: str) -> bool:
    return bool(INTERFACE.search(name) or any(p.search(name) for p in BUS_SIGNAL_KEYWORDS.values()))


def _ratio(covered: int, total: int) -> dict:
    return {"covered": covered, "total": total, "percent": round(100 * covered / total, 1) if total else 0}


def rule_coverage(netlist: NetlistData, bom: dict[str, BomEntry] | None, rules: PinEyeRuleSet | None) -> dict:
    protected = set()
    touched = set()
    parts = set()
    if rules:
        for _, endpoint in rules.endpoints():
            pin, _ = _resolve_pin(netlist, endpoint)
            if pin:
                protected.add((pin.designator, pin.number))
                if pin.net:
                    touched.add(pin.net)
        for rule in rules.bom_rules:
            parts.update(rule.designators)
    pin_count = sum(len(c.pins_by_number) for c in netlist.components.values())
    uncovered = sorted(name for name in netlist.nets if name not in touched and _interface(name))
    return {
        "pins": _ratio(len(protected), pin_count),
        "nets": _ratio(len(touched), len(netlist.nets)),
        "bom": _ratio(len(parts.intersection(bom)), len(bom)) if bom is not None else None,
        "uncovered_interfaces": uncovered,
    }


def _endpoint(pin: NetPin) -> dict:
    item = {"designator": pin.designator, "pin": pin.number}
    if pin.name:
        item["pin_name"] = pin.name
    return item


def draft_rules(netlist: NetlistData, bom: dict[str, BomEntry], *, nets: list[str] | None = None,
                parts: list[str] | None = None, project: str = "") -> dict:
    """显式选择时只生成选中项。默认覆盖跨器件信号与具备可识别物料的 BOM。"""
    auto = not nets and not parts
    connections = []
    materials = []
    for name in sorted(set(nets or (netlist.nets if auto else []))):
        if auto and (name.startswith("$") or _is_positive_supply(name) or _extract_rail_voltage(name) is not None):
            continue
        pins = netlist.nets.get(name, [])
        if len({pin.designator for pin in pins}) < 2:
            if auto:
                continue
            raise ValueError(f"网络 {name} 不存在或没有跨器件连接")
        first = pins[0]
        for other in pins[1:]:
            connections.append({
                "id": f"net_{len(connections) + 1}", "name": f"{name} · {first.designator}.{first.number} → {other.designator}.{other.number}",
                "from": _endpoint(first), "to": _endpoint(other), "expected_net": name,
            })
    for des in sorted(set(parts or (bom if auto else []))):
        if des not in bom or des not in netlist.components:
            if auto:
                continue
            raise ValueError(f"请核对 {des} 的网表与 BOM 位号")
        row = bom[des]
        item = {"id": f"bom_{des}", "designators": [des]}
        if row.populate is False:
            item["dnp"] = True
        else:
            identifiers = {"mpn": row.manufacturer_part, "supplier_part": row.supplier_part}
            if any(identifiers.values()):
                item["allowed_parts"] = [{k: v for k, v in identifiers.items() if v}]
            if row.footprint:
                item["allowed_footprints"] = [row.footprint]
            if not any(identifiers.values()) and not row.footprint:
                if auto:
                    continue
                raise ValueError(f"{des} 缺少可用于生成白名单的料号或封装")
        materials.append(item)
    if not connections and not materials:
        raise ValueError("没有可生成规则的跨器件网络或物料")
    doc = {"version": 1, "project": project or netlist.project_id or "PinEye",
           "connections": connections, "bom_rules": materials}
    text = yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, width=110)
    return {
        "rulesYaml": "# 从当前网表和 BOM 提取的草稿。请对照已验证的设计意图审核后再启用。\n" + text,
        "summary": {"connections": len(connections), "bom_rules": len(materials)},
    }
