"""通用、不依赖特定芯片型号的原理图与布局启发式复核引擎。"""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass

from pineye.models import BomEntry, NetComponent, NetlistData, NetPin

from pineye.optimizer import validate_pcb_layout

POWER_PIN_RE = re.compile(
    r"^(?:V?CC|VDD[A-Z0-9_]*|AVDD|DVDD|3V3|P3V3|5V|VBUS|VBAT|VIN|VSYS)$",
    re.IGNORECASE,
)
GND_PIN_RE = re.compile(r"^(?:GND|AGND|DGND|PGND|VSS[A-Z0-9_]*|AVSS|DVSS)$", re.IGNORECASE)
POWER_NET_RE = re.compile(
    r"(?:^|_)(?:VCC|VDD|3V3|P3V3|3\.3V|5V|12V|15V|24V|48V|VBUS|VBAT|VIN|VSYS)(?:$|_)",
    re.IGNORECASE,
)
GND_NET_RE = re.compile(r"(?:^|_)(?:GND|AGND|DGND|PGND|VSS)(?:$|_)", re.IGNORECASE)

TX_PIN_RE = re.compile(r"(?:^|[/_\-])(?:UART\d*_?TXD?|USART\d*_?TXD?|TXD\d*|TX)(?:$|[/_\-])", re.IGNORECASE)
RX_PIN_RE = re.compile(r"(?:^|[/_\-])(?:UART\d*_?RXD?|USART\d*_?RXD?|RXD\d*|RX)(?:$|[/_\-])", re.IGNORECASE)

CONTROL_PIN_RE = re.compile(r"^(?:EN|CHIP_EN|NRST|RESET|RST|NRESET|BOOT\d*)$", re.IGNORECASE)

VOLTAGE_TOKEN_RE = re.compile(r"(\d+(?:\.\d+)?)\s*[Vv](?![A-Za-z])")
RAIL_VOLTAGE_RE = re.compile(
    r"(?:^|[_\-\s])(3V3|3\.3V|5V|9V|12V|15V|18V|24V|36V|48V)(?:$|[_\-\s])",
    re.IGNORECASE,
)

BUS_SIGNAL_KEYWORDS = {
    "I2C": re.compile(r"(?:^|[_\-])(?:I2C\d*|IIC\d*|SDA|SCL)(?:$|[_\-])", re.IGNORECASE),
    "SPI": re.compile(r"(?:^|[_\-])(?:SPI\d*|MOSI|MISO|SCK|SCLK)(?:$|[_\-])", re.IGNORECASE),
    "UART": re.compile(r"(?:^|[_\-])(?:UART\d*|USART\d*|TXD|RXD)(?:$|[_\-])", re.IGNORECASE),
}

PIN_PERIPH_PATTERNS = {
    "I2C": re.compile(r"(?:I2C|IIC|SDA|SCL)", re.IGNORECASE),
    "SPI": re.compile(r"(?:SPI|MOSI|MISO|SCK|SCLK)", re.IGNORECASE),
    "UART": re.compile(r"(?:UART|USART|TXD|RXD|\bTX\b|\bRX\b)", re.IGNORECASE),
}


@dataclass(frozen=True)
class ReviewFinding:
    """统一复核条目（支持红/黄/绿灯与人工忽略指纹）。"""

    finding_key: str
    rule_id: str
    title: str
    stage: str  # "schematic" | "placement" | "signoff" | "cost"
    source: str  # "rule" | "heuristic" | "drc" | "layout" | "cost"
    severity: str  # "error" (红灯) | "warning" (黄灯)
    designator: str
    pin: str
    expected: str
    actual: str
    hint: str = ""
    ignorable: bool = False
    ignored: bool = False


def make_finding_key(rule_id: str, designator: str, pin: str, actual: str) -> str:
    raw = f"{rule_id}|{designator}|{pin}|{actual}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:12]


def _extract_rail_voltage(net_name: str) -> float | None:
    m = RAIL_VOLTAGE_RE.search(net_name.upper())
    if not m:
        return None
    token = m.group(1).upper().replace("V", ".")
    if token.endswith("."):
        token = token[:-1]
    try:
        return float(token)
    except ValueError:
        return None


def _extract_rated_voltage(text: str) -> float | None:
    vals: list[float] = []
    for m in VOLTAGE_TOKEN_RE.finditer(text):
        try:
            v = float(m.group(1))
        except ValueError:
            continue
        if 1.0 <= v <= 1000.0:
            vals.append(v)
    return min(vals) if vals else None


def _is_ic(comp: NetComponent) -> bool:
    return comp.designator.upper().startswith(("U", "IC"))


def _is_capacitor(comp: NetComponent) -> bool:
    return comp.designator.upper().startswith("C") and not comp.designator.upper().startswith(("CN", "CON", "CARD"))


def _is_resistor(comp: NetComponent) -> bool:
    return comp.designator.upper().startswith(("R", "RN"))


def run_schematic_heuristics(
    netlist: NetlistData,
    bom_entries: dict[str, BomEntry],
) -> list[ReviewFinding]:
    """执行不挑芯片型号的原理图通用启发式检查（红灯错误 + 黄灯优化提醒）。"""
    findings: list[ReviewFinding] = []

    # 1. 电源脚与地脚短路冲突（红灯）
    for des, comp in sorted(netlist.components.items()):
        for pnum, pin in sorted(comp.pins_by_number.items()):
            if not pin.net:
                continue
            pname = pin.name.split("/")[0].strip()
            if POWER_PIN_RE.match(pname) and GND_NET_RE.search(pin.net):
                actual = f"{des}.{pnum} ({pin.name}) 接入了地网络 {pin.net}"
                findings.append(
                    ReviewFinding(
                        finding_key=make_finding_key("power_gnd_short", des, pnum, actual),
                        rule_id="heuristic_power_gnd_short",
                        title="电源引脚疑似接反到地网络",
                        stage="schematic",
                        source="heuristic",
                        severity="error",
                        designator=des,
                        pin=f"{pnum} ({pin.name})",
                        expected="接入正电源网络",
                        actual=actual,
                        hint="检查电源脚是否误接 GND。",
                        ignorable=False,
                    )
                )
            elif GND_PIN_RE.match(pname) and POWER_NET_RE.search(pin.net):
                actual = f"{des}.{pnum} ({pin.name}) 接入了电源网络 {pin.net}"
                findings.append(
                    ReviewFinding(
                        finding_key=make_finding_key("gnd_power_short", des, pnum, actual),
                        rule_id="heuristic_gnd_power_short",
                        title="地引脚疑似误接到电源网络",
                        stage="schematic",
                        source="heuristic",
                        severity="error",
                        designator=des,
                        pin=f"{pnum} ({pin.name})",
                        expected="接入 GND/VSS 网络",
                        actual=actual,
                        hint="检查地引脚是否误标为电源网络。",
                        ignorable=False,
                    )
                )

    # 2. 跨 IC 同向 TX-TX / RX-RX 碰撞（红灯）
    for net_name, pins in sorted(netlist.nets.items()):
        ic_pins = [p for p in pins if p.designator in netlist.components and _is_ic(netlist.components[p.designator])]
        if len(ic_pins) < 2:
            continue
        tx_ics = [p for p in ic_pins if TX_PIN_RE.search(p.name) and not RX_PIN_RE.search(p.name)]
        rx_ics = [p for p in ic_pins if RX_PIN_RE.search(p.name) and not TX_PIN_RE.search(p.name)]
        # 若排除了以太网差分 RXP/RXN/TXP/TXN，检查 UART 同向碰撞
        if "ETH" in net_name.upper() or any(k in p.name.upper() for p in ic_pins for k in ("TXP", "TXN", "RXP", "RXN")):
            continue
        if len(tx_ics) >= 2:
            des_str = " & ".join(p.designator for p in tx_ics)
            pin_str = " & ".join(f"{p.designator}.{p.number}({p.name})" for p in tx_ics)
            actual = f"网络 {net_name} 同时连接多个输出发送端: {pin_str}"
            findings.append(
                ReviewFinding(
                    finding_key=make_finding_key("tx_tx_collision", des_str, pin_str, net_name),
                    rule_id="heuristic_uart_same_direction",
                    title="多颗芯片 TX 引脚直连冲突",
                    stage="schematic",
                    source="heuristic",
                    severity="error",
                    designator=des_str,
                    pin=pin_str,
                    expected="TX 应连接对端 RX（交叉连接）",
                    actual=actual,
                    hint="排查是否串口 TX-TX 接反。",
                    ignorable=False,
                )
            )
        if len(rx_ics) >= 2:
            des_str = " & ".join(p.designator for p in rx_ics)
            pin_str = " & ".join(f"{p.designator}.{p.number}({p.name})" for p in rx_ics)
            actual = f"网络 {net_name} 同时连接多个 RX 端且无发送源: {pin_str}"
            findings.append(
                ReviewFinding(
                    finding_key=make_finding_key("rx_rx_collision", des_str, pin_str, net_name),
                    rule_id="heuristic_uart_same_direction",
                    title="多颗芯片 RX 引脚直连冲突",
                    stage="schematic",
                    source="heuristic",
                    severity="error",
                    designator=des_str,
                    pin=pin_str,
                    expected="RX 应连接对端 TX（交叉连接）",
                    actual=actual,
                    hint="排查是否串口 RX-RX 接反。",
                    ignorable=False,
                )
            )

    # 3. 电容耐压 vs 电源网络电压核对（明确超压=红灯，降额不足=黄灯）
    for des, comp in sorted(netlist.components.items()):
        if not _is_capacitor(comp):
            continue
        bom = bom_entries.get(des)
        desc_text = " ".join(
            x for x in [bom.comment if bom else "", bom.value if bom else "", comp.device_name, comp.description] if x
        )
        rated_v = _extract_rated_voltage(desc_text)
        if rated_v is None:
            continue
        for pnum, pin in sorted(comp.pins_by_number.items()):
            rail_v = _extract_rail_voltage(pin.net)
            if rail_v is None:
                continue
            if rail_v > rated_v:
                actual = f"额定耐压 {rated_v:g}V 电容挂在 {rail_v:g}V 网络 '{pin.net}'"
                findings.append(
                    ReviewFinding(
                        finding_key=make_finding_key("cap_overvoltage", des, pnum, actual),
                        rule_id="heuristic_voltage_overstress",
                        title="电容额定耐压低于所在电源网络电压",
                        stage="schematic",
                        source="heuristic",
                        severity="error",
                        designator=des,
                        pin=pnum,
                        expected=f"额定耐压 >= {rail_v * 1.5:.1f}V",
                        actual=actual,
                        hint="立即更换更高耐压电容，防止击穿烧毁。",
                        ignorable=False,
                    )
                )
            elif rail_v > rated_v * 0.7:
                actual = f"额定耐压 {rated_v:g}V 电容用于 {rail_v:g}V 网络 '{pin.net}'（余量 <30%）"
                findings.append(
                    ReviewFinding(
                        finding_key=make_finding_key("cap_low_derating", des, pnum, actual),
                        rule_id="heuristic_voltage_derating",
                        title="电容耐压降额裕量偏小",
                        stage="schematic",
                        source="heuristic",
                        severity="warning",
                        designator=des,
                        pin=pnum,
                        expected=f"推荐耐压 >= {rail_v * 1.5:.1f}V（留足降额）",
                        actual=actual,
                        hint="考虑直流偏置与浪涌余量，建议提高一档耐压或人工确认忽略。",
                        ignorable=True,
                    )
                )

    # 4. I2C 总线缺少上拉电阻（黄灯）
    for net_name, pins in sorted(netlist.nets.items()):
        if not BUS_SIGNAL_KEYWORDS["I2C"].search(net_name):
            continue
        ic_count = len({p.designator for p in pins if p.designator in netlist.components and _is_ic(netlist.components[p.designator])})
        res_count = len({p.designator for p in pins if p.designator in netlist.components and _is_resistor(netlist.components[p.designator])})
        if ic_count >= 2 and res_count == 0:
            des_str = ", ".join(sorted({p.designator for p in pins}))
            findings.append(
                ReviewFinding(
                    finding_key=make_finding_key("i2c_no_pullup", des_str, "-", net_name),
                    rule_id="heuristic_i2c_missing_pullup",
                    title="I2C 信号网络未检测到上拉电阻",
                    stage="schematic",
                    source="heuristic",
                    severity="warning",
                    designator=des_str,
                    pin="-",
                    expected="SDA/SCL 网络应经上拉电阻接电源轨（如 4.7kΩ）",
                    actual=f"网络 {net_name} 连接 {ic_count} 颗 IC，未挂接电阻",
                    hint="如外部模块内部已集成上拉可确认忽略，否则请补充上拉电阻。",
                    ignorable=True,
                )
            )

    # 5. IC 关键使能/复位引脚悬空（黄灯）
    for des, comp in sorted(netlist.components.items()):
        if not _is_ic(comp):
            continue
        for pnum, pin in sorted(comp.pins_by_number.items()):
            base_name = pin.name.split("/")[0].strip()
            if CONTROL_PIN_RE.match(base_name) and not pin.net:
                findings.append(
                    ReviewFinding(
                        finding_key=make_finding_key("floating_ctrl_pin", des, pnum, base_name),
                        rule_id="heuristic_floating_control_pin",
                        title="关键控制/复位/使能引脚悬空",
                        stage="schematic",
                        source="heuristic",
                        severity="warning",
                        designator=des,
                        pin=f"{pnum} ({pin.name})",
                        expected="接入确定电平（上拉/下拉或由 MCU 控制）",
                        actual="引脚未连接任何网络",
                        hint="确认芯片内部是否有可靠上下拉，无需处理可勾选忽略。",
                        ignorable=True,
                    )
                )

    # 6. MCU 硬件外设（I2C / SPI / UART）未使用提醒（黄灯）
    for des, comp in sorted(netlist.components.items()):
        if not _is_ic(comp) or len(comp.pins_by_number) < 16:
            continue
        # 收集该芯片符号引脚自身标出的硬件外设能力
        periph_capable_pins: dict[str, list[NetPin]] = {k: [] for k in BUS_SIGNAL_KEYWORDS}
        for pin in comp.pins_by_number.values():
            for bus_type, pat in PIN_PERIPH_PATTERNS.items():
                if pat.search(pin.name):
                    periph_capable_pins[bus_type].append(pin)

        for bus_type, net_pat in BUS_SIGNAL_KEYWORDS.items():
            capable = periph_capable_pins[bus_type]
            if not capable:
                continue
            for pnum, pin in sorted(comp.pins_by_number.items()):
                if not pin.net or not net_pat.search(pin.net):
                    continue
                if not PIN_PERIPH_PATTERNS[bus_type].search(pin.name):
                    avail_sample = ", ".join(
                        f"{p.number}({p.name})" for p in sorted(capable, key=lambda x: x.number)[:4]
                    )
                    findings.append(
                        ReviewFinding(
                            finding_key=make_finding_key("unused_hw_periph", des, pnum, f"{bus_type}:{pin.net}"),
                            rule_id="heuristic_unused_hw_peripheral",
                            title=f"总线信号未接入 MCU 硬件 {bus_type} 外设引脚",
                            stage="schematic",
                            source="heuristic",
                            severity="warning",
                            designator=des,
                            pin=f"{pnum} ({pin.name})",
                            expected=f"优先复用硬件 {bus_type} 引脚（如 {avail_sample}）",
                            actual=f"{bus_type} 网络 '{pin.net}' 当前接在非 {bus_type} 功能引脚 '{pin.name}' 上",
                            hint="若有意使用软件模拟或引脚已重映射，可人工确认忽略。",
                            ignorable=True,
                        )
                    )

    return findings


def run_placement_heuristics(
    netlist: NetlistData,
    pcb_layout: dict,
) -> list[ReviewFinding]:
    """布局后几何合理性启发式检查（去耦电容距离、晶振距离、跨层飞线提醒）。"""
    validate_pcb_layout(pcb_layout)
    for comp in pcb_layout["components"]:
        if any(type(comp.get(k)) not in (int, float) or not math.isfinite(comp[k]) for k in ("x", "y")):
            raise ValueError("布局评审需要有效的元件中心坐标")
    findings: list[ReviewFinding] = []
    comp_map = {
        str(c.get("designator") or "").strip(): c
        for c in (pcb_layout.get("components") or [])
        if c.get("designator")
    }

    # 1. 去耦电容到最近 IC 的距离（经验阈值 > 600 mil 给黄灯提醒）
    for des, comp in sorted(netlist.components.items()):
        if not _is_capacitor(comp):
            continue
        bom_val = (comp.device_name or "").upper()
        if "100N" not in bom_val and "0.1U" not in bom_val and "1UF" not in bom_val:
            continue
        pcb_cap = comp_map.get(des)
        if not pcb_cap or not pcb_cap.get("pads"):
            continue
        cap_nets = {p.net for p in comp.pins_by_number.values() if p.net and not GND_NET_RE.search(p.net)}
        if not cap_nets:
            continue
        cx, cy = float(pcb_cap["x"]), float(pcb_cap["y"])
        # 找到共享同电源网络的最近 IC 电源焊盘
        nearest_ic_dist: float | None = None
        nearest_ic_des = ""
        for net_name in cap_nets:
            for ep in netlist.nets.get(net_name, []):
                if ep.designator in netlist.components and _is_ic(netlist.components[ep.designator]):
                    ic_pcb = comp_map.get(ep.designator)
                    if not ic_pcb:
                        continue
                    for pad in ic_pcb.get("pads") or []:
                        if pad.get("net") == net_name:
                            dist = math.hypot(float(pad["x"]) - cx, float(pad["y"]) - cy)
                            if nearest_ic_dist is None or dist < nearest_ic_dist:
                                nearest_ic_dist = dist
                                nearest_ic_des = ep.designator
        if nearest_ic_dist is not None and nearest_ic_dist > 800.0:
            findings.append(
                ReviewFinding(
                    finding_key=make_finding_key("decoupling_far", des, "-", f"{nearest_ic_des}:{nearest_ic_dist:.0f}"),
                    rule_id="placement_decoupling_distance",
                    title="去耦电容距离目标 IC 电源脚偏远",
                    stage="placement",
                    source="layout",
                    severity="warning",
                    designator=f"{des} -> {nearest_ic_des}",
                    pin="-",
                    expected="去耦电容尽量紧贴 IC 电源脚（建议 <= 800 mil）",
                    actual=f"当前距离约 {nearest_ic_dist:.0f} mil ({nearest_ic_dist * 0.0254:.1f} mm)",
                    hint="如为大容量储能电容或板边限位所致，可人工确认忽略。",
                    ignorable=True,
                )
            )

    # 2. 晶振到 MCU 距离检查（经验阈值 > 1200 mil 给黄灯提醒）
    for des, comp in sorted(netlist.components.items()):
        if not des.upper().startswith(("Y", "X")):
            continue
        pcb_xtal = comp_map.get(des)
        if not pcb_xtal:
            continue
        xx, xy = float(pcb_xtal["x"]), float(pcb_xtal["y"])
        xtal_nets = {p.net for p in comp.pins_by_number.values() if p.net and not GND_NET_RE.search(p.net)}
        for net_name in sorted(xtal_nets):
            for ep in netlist.nets.get(net_name, []):
                if ep.designator in netlist.components and _is_ic(netlist.components[ep.designator]):
                    ic_pcb = comp_map.get(ep.designator)
                    if not ic_pcb:
                        continue
                    for pad in ic_pcb.get("pads") or []:
                        if pad.get("net") == net_name:
                            dist = math.hypot(float(pad["x"]) - xx, float(pad["y"]) - xy)
                            if dist > 1200.0:
                                findings.append(
                                    ReviewFinding(
                                        finding_key=make_finding_key("xtal_far", des, "-", f"{ep.designator}:{dist:.0f}"),
                                        rule_id="placement_crystal_distance",
                                        title="晶振距离 MCU 时钟脚偏远",
                                        stage="placement",
                                        source="layout",
                                        severity="warning",
                                        designator=f"{des} -> {ep.designator}",
                                        pin=str(pad.get("padNumber") or "-"),
                                        expected="晶振紧靠 MCU 时钟脚放置（建议 <= 1200 mil）",
                                        actual=f"当前距离约 {dist:.0f} mil ({dist * 0.0254:.1f} mm)",
                                        hint="高速/32.768kHz 晶振建议缩短走线并包地，确认无风险可忽略。",
                                        ignorable=True,
                                    )
                                )
                            break

    return findings
