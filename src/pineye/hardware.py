"""按原理图端点、贴装清单及可选的 PCB 焊盘/走线测量复核硬件。"""

from __future__ import annotations

import math
import re
from collections import defaultdict

from pineye.hardware_constraints import validate_constraints
from pineye.hardware_topology import _ground_pin, _nonpassive, _power_pin, identify_modules
from pineye.heuristics import (
    ZERO_OHM_RE, _extract_rail_voltage, _is_ic, _is_positive_supply,
)
from pineye.models import BomEntry, NetlistData
from pineye.optimizer import validate_pcb_layout

PAIR_PATTERNS = (
    re.compile(r"^(.*?D)([PMN])(\d*(?:\.\d+)?)$", re.I),
    re.compile(r"^(.+?)([+-])()$"),
    re.compile(r"^(.*(?:RX|TX|CLK|LVDS|USB|MIPI|DSI|CSI|LANE)\d*)[_-]?([PN])(\d*)$", re.I),
    re.compile(r"^(.+)_([PN])()$", re.I),
)
CAP_VALUE = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?|\.\d+)\s*([pnuµμ])\s*f\b", re.I)
CAP_REF = re.compile(r"C\d+[A-Z]?$", re.I)
RES_REF = re.compile(r"R\d+[A-Z]?$", re.I)


def _ground(net):
    return _extract_rail_voltage(net) == 0


def _board(layout):
    pads = defaultdict(list)
    if layout is not None:
        validate_pcb_layout(layout)
        for comp in layout["components"]:
            des = str(comp.get("designator") or "").strip()
            for pad in comp["pads"]:
                number = "" if pad.get("padNumber") is None else str(pad["padNumber"]).strip()
                if des and number:
                    pads[des, number].append(pad)
    return pads


def _pairs(netlist, constraints):
    pairs = [dict(row, declared=True) for row in constraints.get("differential_pairs", [])]
    used = {r[side] for r in pairs for side in ("positive", "negative")}
    groups = defaultdict(lambda: defaultdict(list))
    for net in sorted(netlist.nets.keys() - used):
        for expression in PAIR_PATTERNS:
            match = expression.fullmatch(net)
            if match:
                stem, polarity, suffix = match.groups()
                if re.fullmatch(r"(?:BAT(?:T(?:ERY)?)?|VBAT|VCC|VDD|VIN|VOUT|VBUS|V|GND|LED|SPK)", stem.rstrip("_-"), re.I):
                    break
                side = "positive" if polarity.upper() in ("P", "+") else "negative"
                groups[(stem.upper(), suffix)][side].append(net)
                break
    for sides in (groups[key] for key in sorted(groups)):
        if len(sides["positive"]) == len(sides["negative"]) == 1:
            plus, minus = sides["positive"][0], sides["negative"][0]
            pairs.append(dict(id=f"{plus} / {minus}", positive=plus, negative=minus, declared=False))
    return pairs


def _prepower(netlist, bom, constraints, rails, add):
    checked = set()
    def check_installed(ref, number="", net=""):
        if ref in checked:
            return
        checked.add(ref)
        if ref not in netlist.components:
            add("power_required_missing", "error", "必装器件缺少原理图记录", ref, number, net,
                "网表中没有该位号", "核对本版装配清单与原理图位号。")
        elif ref not in bom:
            add("power_required_bom_missing", "warning", "必装器件缺少 BOM 记录", ref, number, net,
                "贴装状态缺少证据", "核实本版是否单独手焊或漏列下单物料。")
        elif bom[ref].populate is False:
            add("power_required_dnp", "error", "功能必装器件标记为 DNP", ref, number, net,
                "BOM 明确标记为不贴装", "核实当前装配变体或修正 BOM 贴装标记。")
    for rail in constraints.get("rails", []):
        net, ground = rail["net"], rail.get("ground")
        if net == ground or _ground(net):
            add("power_rail_is_ground", "error", "供电网络与参考地相同", "", "", net,
                f"供电 {net}，参考地 {ground or net}", "核对供电与参考地的命名、网标及接线。")
        if net not in netlist.nets or (ground and ground not in netlist.nets):
            add("power_rail_missing", "error", "声明的供电或参考地网络不存在", "", "", net,
                f"网表未找到 {net if net not in netlist.nets else ground}", "按实际导出网络名核对声明。")
        for endpoint in ([rail["source"]] if "source" in rail else []) + rail.get("loads", []):
            ref, num = endpoint["designator"], endpoint["pin"]
            check_installed(ref, num, net)
            comp = netlist.components.get(ref)
            pin = comp.pins_by_number.get(num) if comp else None
            if pin is None or pin.net != net:
                add("power_endpoint_net", "error", "供电端点与声明不一致", ref, num, net,
                    f"声明 {net}，网表 {pin.net if pin and pin.net else '缺少端点或未连接'}",
                    "核对供电来源及负载物理脚号。")
    for ref in constraints.get("required_populated", []):
        check_installed(ref)
    for ref, comp in sorted(netlist.components.items()):
        if ref in bom and bom[ref].populate is False:
            continue
        pins = list(comp.pins_by_number.values())
        if _is_ic(comp):
            for pin in pins:
                if (_power_pin(pin) or _ground_pin(pin)) and not pin.net:
                    add("power_open_pin", "warning", "供电或地脚未连接", ref, pin.number, "",
                        f"{pin.name} 的网络为空", "按元件资料复核此脚是否允许悬空。")
                elif (_power_pin(pin) and _ground(pin.net)) or (_ground_pin(pin) and pin.net in rails):
                    add("power_pin_wrong_rail", "error", "供电与地脚网络冲突", ref, pin.number, pin.net,
                        f"{pin.name} 接到 {pin.net}", "核对符号脚号和网络标签。")
        entry = bom.get(ref)
        if not (RES_REF.fullmatch(ref) and entry and len(pins) == 2
                and ZERO_OHM_RE.fullmatch((entry.value or entry.comment).strip())):
            continue
        for pin, other in ((pins[0], pins[1]), (pins[1], pins[0])):
            if pin.net in rails and (other.net == rails[pin.net] or _ground(other.net)):
                add("power_zero_ohm_to_ground", "error", "供电经已列装零欧电阻接地", ref, pin.number, pin.net,
                    f"{pin.net} → {ref} ({entry.value or entry.comment}) → {other.net}",
                    "核对跳线、测流位置和装配变体，排除误装短接。")
                break


def _cap_pf(entry):
    match = CAP_VALUE.search((entry.value + " " + entry.comment).replace("μ", "µ"))
    if not match:
        return None
    return float(match[1]) * {"p": 1, "n": 1e3, "u": 1e6, "µ": 1e6, "μ": 1e6}[match[2].lower()]


def _distance(first, second):
    return math.hypot(first["x"] - second["x"], first["y"] - second["y"])


def _capacitor_geometry(pads, target, hot, cold, ground_pins):
    def matching(pin):
        return [p for p in pads.get((pin.designator, pin.number), []) if p["net"] == pin.net]

    returns = [_distance(g, c) for pin in ground_pins if pin.net == cold.net
               for g in matching(pin) for c in matching(cold)]
    rtn = min(returns, default=None)
    for source in matching(target):
        for cap in matching(hot):
            same = cap["layer"] == source["layer"] or 12 in (cap["layer"], source["layer"])
            yield (_distance(source, cap), hot.designator, rtn, same)


def _decoupling(netlist, bom, pads, constraints, rails, add):
    options = {(r["designator"], r["pin"]): r for r in constraints.get("decoupling", [])}
    for des, comp in netlist.components.items():
        if _is_ic(comp) and (des not in bom or bom[des].populate is not False):
            for pin in comp.pins_by_number.values():
                if _power_pin(pin) and pin.net and (pin.net in rails or not _ground(pin.net)):
                    options.setdefault((des, pin.number), {})
    targets = []
    for (des, num), config in sorted(options.items()):
        ic = netlist.components.get(des)
        pin = ic.pins_by_number.get(num) if ic else None
        rail = pin.net if pin else ""
        target = dict(designator=des, pin=num, net=rail, capacitor=None, distance_mil=None,
                      return_distance_mil=None, same_layer=None, status="unverified",
                      max_distance_mil=config.get("max_distance_mil"), max_return_mil=config.get("max_return_mil"))
        targets.append(target)
        if not pin or not rail or _ground(rail):
            add("decoupling_supply_invalid", "error", "去耦目标未接有效供电网络", des, num, rail,
                "声明的供电脚缺失、悬空或接地", "核对位号、物理脚号和供电网络。")
            continue
        if des in bom and bom[des].populate is False:
            target["status"] = "dnp"
            continue
        ground = rails.get(rail)
        ground_pins = [p for p in ic.pins_by_number.values() if p.net and
                       (p.net == ground if ground else (_ground(p.net) and _ground_pin(p)))]
        ground_nets = {p.net for p in ground_pins}
        if ground:
            ground_nets.add(ground)
        choices = []
        connected_caps = []
        for ref in sorted({p.designator for p in netlist.nets[rail]}):
            if config.get("capacitors") and ref not in config["capacitors"]:
                continue
            comp, entry = netlist.components[ref], bom.get(ref)
            if not entry or entry.populate is False or not CAP_REF.fullmatch(ref):
                continue
            if not config.get("capacitors"):
                value = _cap_pf(entry)
                if value is None or not 100 <= value <= 10e6:
                    continue
            cp = list(comp.pins_by_number.values())
            if len(cp) != 2 or len({p.net for p in cp}) != 2:
                continue
            hot = next((p for p in cp if p.net == rail), None)
            cold = next((p for p in cp if p.net in ground_nets), None)
            if not hot or not cold or hot.number == cold.number:
                continue
            connected_caps.append(ref)
            choices.extend(_capacitor_geometry(pads, pin, hot, cold, ground_pins))
        if not connected_caps:
            target["status"] = "no_candidate"
            if config:
                add("decoupling_missing", "warning", "供电脚未匹配到贴装去耦电容", des, num, rail,
                    "按电源、参考地、候选位号及 BOM 贴装状态筛选后为空", "复核电容位号、容值和该供电域的参考地。")
            continue
        target["candidates"] = connected_caps
        if not choices:
            target["status"] = "geometry_unavailable"
            if config:
                add("decoupling_geometry_missing", "warning", "缺少匹配焊盘坐标", des, num, rail,
                    "已匹配原理图电容，但供电脚或电容供电端缺少对应 PCB 焊盘",
                    "提供同版 PCB 布局并核对物理脚号。")
            continue
        return_limit = config.get("max_return_mil")
        def rank(c):
            supply, ref, rtn, _ = c
            if return_limit is not None and rtn is not None:
                return (int(supply > config["max_distance_mil"]) + int(rtn > return_limit), supply + rtn, supply, ref)
            if return_limit is not None:
                return (3, supply, supply, ref)
            return (0, supply, rtn if rtn is not None else math.inf, ref)
        distance, ref, rtn, same = min(choices, key=rank)
        target.update(capacitor=ref, distance_mil=round(distance, 3), same_layer=same,
                      return_distance_mil=None if rtn is None else round(rtn, 3), status="measured")
        limit = config.get("max_distance_mil")
        if limit is not None and distance > limit:
            target["status"] = "over_limit"
            add("decoupling_distance", "warning", "去耦电容超出项目距离上限", des, num, rail,
                f"{des}.{num} 到 {ref} 供电焊盘直线距离 {distance:.2f} mil，上限 {limit:g} mil",
                "在布局中复核电容供电端及回流焊盘位置。")
        if return_limit is not None:
            if rtn is None and target["status"] == "measured":
                target["status"] = "geometry_unavailable"
            elif rtn is not None and rtn > return_limit:
                target["status"] = "over_limit"
                add("decoupling_return_distance", "warning", "去耦参考地焊盘距离超出上限", des, num, rail,
                    f"{ref} 地端到目标器件同网地脚的直线距离 {rtn:.2f} mil，上限 {return_limit:g} mil",
                    "核对参考地脚、旁路电容及回流通道。")
        if config and (not same or rtn is None):
            level = "warning" if rtn is None and return_limit is not None else "info"
            add("decoupling_return_review", level, "去耦回路需复核", des, num, rail,
                f"{ref} {'供电端异层' if not same else '缺少匹配参考地焊盘'}；回流长度需查铜箔与过孔",
                "查看两侧焊盘的回流路径和换层过孔。")
    return targets


def _route_checks(netlist, constraints, pairs, add):
    measurements = {row["net"]: row for row in constraints.get("routes", [])}
    measured = {net: row["length_mm"] for net, row in measurements.items()}
    for net in measured.keys() - netlist.nets.keys():
        add("route_unknown_net", "warning", "走线报告含网表外网络", "", "", net,
            f"网表找不到 {net}", "核对走线报告与当前板版本及网络命名。")

    def located(code, severity, title, net, actual, hint):
        endpoints = sorted(netlist.nets.get(net, []), key=lambda p: (not _nonpassive(p.designator), p.designator, p.number))
        pin = endpoints[0] if endpoints else None
        add(code, severity, title, pin.designator if pin else "", pin.number if pin else "", net, actual, hint)

    reports = []
    for pair in sorted(pairs, key=lambda p: p["id"]):
        pos, neg = pair["positive"], pair["negative"]
        a, b = measured.get(pos), measured.get(neg)
        row = dict(pair, status="unverified", positive_mm=a, negative_mm=b, skew_mm=None,
                   positive_source=measurements.get(pos, {}).get("source"), negative_source=measurements.get(neg, {}).get("source"))
        reports.append(row)
        if pos not in netlist.nets or neg not in netlist.nets:
            missing = ", ".join(n for n in (pos, neg) if n not in netlist.nets)
            located("pair_missing_net", "error", "声明的差分网络不存在", pos if pos in netlist.nets else neg,
                    f"{pair['id']} 缺少 {missing}", "核对 P/N 命名及断线。")
            continue
        for side in (pos, neg):
            pins = netlist.nets[side]
            if len({(p.designator, p.number) for p in pins}) < 2:
                located("pair_open_net", "warning", "差分支路缺少第二个原理图端点", side,
                        f"{pair['id']} 的 {side} 仅有一个端点", "核对连接器、耦合或终端器件和分段网络。")
        peers = [{p.designator for p in netlist.nets[side] if _nonpassive(p.designator)} for side in (pos, neg)]
        if peers[0] != peers[1]:
            located("pair_endpoints", "warning", "差分两侧的器件端点不对称", pos,
                    f"{pos} 专属 {sorted(peers[0]-peers[1])}；{neg} 专属 {sorted(peers[1]-peers[0])}",
                    "核对经过独立保护器件、耦合电容或串联器件的网络分段。")
        over = False
        max_length = pair.get("max_length_mm")
        for side, length in ((pos, a), (neg, b)):
            if length is not None and max_length is not None and length > max_length:
                over = True
                located("route_length", "warning", "差分支路长度超出项目上限", side,
                        f"{length:g} mm > {max_length:g} mm", "在同版 PCB 的已布线测量中复核长度约束。")
        if a is None or b is None:
            missing = ", ".join(n for n in (pos, neg) if n not in measured)
            level = "warning" if max_length is not None or "max_skew_mm" in pair else "info"
            located("pair_route_evidence", level, "缺少完整差分走线测量", pos,
                    f"{pair['id']} 缺少 {missing} 的已布线长度", "导入同版 PCB 的正、负支路实际长度（mm）。")
        else:
            skew = abs(a - b)
            row.update(skew_mm=round(skew, 6), status="measured")
            max_skew = pair.get("max_skew_mm")
            if max_skew is not None and skew > max_skew and not math.isclose(skew, max_skew, rel_tol=1e-12, abs_tol=1e-12):
                over = True
                located("pair_skew", "warning", "差分对长度差超出项目上限", pos,
                        f"{pair['id']} 实测差 {skew:g} mm，上限 {max_skew:g} mm", "按项目约束复核差分两侧走线。")
        if over:
            row["status"] = "over_limit"
    singles = []
    for constraint in sorted(constraints.get("high_speed", []), key=lambda r: r["net"]):
        net, limit = constraint["net"], constraint["max_length_mm"]
        actual = measured.get(net)
        status = "unverified"
        if net not in netlist.nets:
            located("fast_net_missing", "error", "声明的高速网络不存在", net, "网表中无此网络", "核对名称和本版导出。")
        elif actual is None:
            located("fast_route_evidence", "warning", "高速信号缺少走线测量", net, f"{net} 缺少已布线长度",
                    "导入当前 PCB 的实际布线长度（mm）。")
        else:
            status = "over_limit" if actual > limit else "measured"
            if actual > limit:
                located("route_length", "warning", "高速信号长度超出项目上限", net,
                        f"{actual:g} mm > {limit:g} mm", "在布局布线工具中复核该网络。")
        singles.append(dict(net=net, length_mm=actual, max_length_mm=limit, status=status,
                            source=measurements.get(net, {}).get("source")))
    return reports, singles


def analyze_hardware(netlist: NetlistData, bom: dict[str, BomEntry], layout: dict | None = None,
                     constraints: dict | None = None) -> dict:
    """执行离线工程级复核，几何单位 mil，声明的实际布线长度单位 mm。"""
    config = {} if constraints is None else constraints
    validate_constraints(config)
    pads = _board(layout)
    findings = []
    centers = {comp.get("designator"): comp for comp in (layout or {}).get("components", [])
               if all(type(comp.get(k)) in (float, int) and math.isfinite(comp[k]) for k in ("x", "y"))}

    def add(rule_id, severity, title, des, pin, net, actual, hint):
        matches = pads.get((des, pin), [])
        pad = matches[0] if len(matches) == 1 else None
        position = pad or (centers.get(des) if not pin else None)
        findings.append(dict(rule_id=rule_id, severity=severity, title=title, designator=des, pin=pin, net=net,
                             actual=actual, hint=hint, x=position["x"] if position else None,
                             y=position["y"] if position else None, layer=pad["layer"] if pad else None))

    rails = {net: None for net in netlist.nets if _is_positive_supply(net)}
    rails.update({row["net"]: row.get("ground") for row in config.get("rails", [])})
    _prepower(netlist, bom, config, rails, add)
    pairs = _pairs(netlist, config)
    modules = identify_modules(netlist, pairs)
    decoupling = _decoupling(netlist, bom, pads, config, rails, add)
    differential, high_speed = _route_checks(netlist, config, pairs, add)
    severity_order = {"error": 0, "warning": 1, "info": 2}
    findings.sort(key=lambda f: (severity_order[f["severity"]], f["rule_id"], f["designator"], f["pin"], f["net"]))
    counts = {level: sum(f["severity"] == level for f in findings) for level in severity_order}
    return {"modules": modules, "findings": findings, "decoupling": decoupling,
            "differential_pairs": differential, "high_speed": high_speed,
            "summary": {"modules": len(modules), "errors": counts["error"], "warnings": counts["warning"],
                        "info": counts["info"]},
            "evidence": {"layout": layout is not None, "route_measurements": len(config.get("routes", [])),
                         "geometry_unit": "mil", "route_length_unit": "mm"}}
