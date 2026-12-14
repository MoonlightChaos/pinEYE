"""通用、不依赖特定芯片型号的原理图与布局启发式复核引擎。"""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass

from pineye.models import BomEntry, NetComponent, NetlistData, NetPin

from pineye.optimizer import validate_pcb_layout

POWER_PIN_RE = re.compile(
    r"^(?:VCC|VDD[A-Z0-9_]*|AVDD|DVDD|3V3|P3V3|5V|VBUS|VBAT|VIN|VSYS)$",
    re.IGNORECASE,
)
GND_PIN_RE = re.compile(r"^(?:GND|AGND|DGND|PGND|VSS[A-Z0-9_]*|AVSS|DVSS)$", re.IGNORECASE)
# 常见电源域限定词；保留 EN/SENSE 等信号后缀，以免给控制网赋予固定电压。
RAIL_DOMAINS = {"A", "D", "ANA", "DIG", "IO", "AUX", "USB", "MCU", "CORE", "SYS", "ADC", "DAC", "RF", "PLL"}
POSITIVE_SUPPLIES = {"VCC", "VDD", "AVDD", "DVDD", "VBUS", "VBAT", "VIN", "VSYS"}
GROUND_RAILS = {"GND", "AGND", "DGND", "PGND", "VSS", "AVSS", "DVSS"}
ZERO_OHM_RE = re.compile(r"0+(?:[.,]0+)?\s*(?:[rR]0*|[ΩΩω]|ohms?)?", re.IGNORECASE)
GND_NET_RE = re.compile(r"(?:^|_)(?:GND|AGND|DGND|PGND|VSS)(?:$|_)", re.IGNORECASE)

TX_PIN_RE = re.compile(r"(?:^|[/_\-])(?:UART\d*_?TXD?|USART\d*_?TXD?|TXD\d*|TX)(?:$|[/_\-])", re.IGNORECASE)
RX_PIN_RE = re.compile(r"(?:^|[/_\-])(?:UART\d*_?RXD?|USART\d*_?RXD?|RXD\d*|RX)(?:$|[/_\-])", re.IGNORECASE)

CONTROL_PIN_RE = re.compile(r"^(?:EN|CHIP_EN|NRST|RESET|RST|NRESET|BOOT\d*)$", re.IGNORECASE)

VOLTAGE_TOKEN_RE = re.compile(r"(\d+(?:\.\d+)?)\s*[Vv](?![A-Za-z])")
RAIL_VOLTAGE_RE = re.compile(
    r"(?:(?:VCC|VDD|AVDD|DVDD|VIN|RAIL)_)?([+-]?)(?:P?(\d+)V(\d+)|(\d+(?:\.\d+)?)V)",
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


def _rail_label(net_name: str) -> str:
    label = net_name.strip().upper()
    parts = label.split("_")
    if parts[0] in RAIL_DOMAINS:
        parts = parts[1:]
    if parts and parts[-1] in RAIL_DOMAINS:
        parts = parts[:-1]
    return "_".join(parts)


def _extract_rail_voltage(net_name: str) -> float | None:
    label = _rail_label(net_name)
    if label in GROUND_RAILS:
        return 0.0
    match = RAIL_VOLTAGE_RE.fullmatch(label)
    if not match:
        return None
    sign, volts, fraction, decimal = match.groups()
    return float(sign + (decimal or f"{volts}.{fraction}"))


def _is_positive_supply(net_name: str) -> bool:
    return _rail_label(net_name) in POSITIVE_SUPPLIES or (_extract_rail_voltage(net_name) or 0) > 0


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


def _shared_spi_display(components: list[NetComponent]) -> bool:
    """部分 SPI 显示屏将串行时钟、数据标为 SCL、SDA。须同时有共用片选及数据/命令线。"""
    descriptions = [f"{c.device_name} {c.description} {c.footprint_name}".upper() for c in components]
    if not any("SPI" in text and ("TFT" in text or "LCD" in text) for text in descriptions):
        return False
    controls = []
    for comp in components:
        pins = {pin.name.upper(): pin.net for pin in comp.pins_by_number.values() if pin.net}
        chip_select = pins.get("CS")
        command = pins.get("DC") or pins.get("RS") or pins.get("D/C")
        if not chip_select or not command or chip_select == command:
            return False
        controls.append((chip_select, command))
    return len(set(controls)) == 1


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
            if POWER_PIN_RE.match(pname) and _extract_rail_voltage(pin.net) == 0.0:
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
            elif GND_PIN_RE.match(pname) and (
                _rail_label(pin.net) in POSITIVE_SUPPLIES or (_extract_rail_voltage(pin.net) or 0) != 0
            ):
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
        if len({pin.designator for pin in tx_ics}) >= 2:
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
        if len({pin.designator for pin in rx_ics}) >= 2 and len(rx_ics) == len(pins):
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
        if len(comp.pins_by_number) != 2 or (bom and bom.populate is False):
            continue
        first, second = sorted(comp.pins_by_number.values(), key=lambda p: p.number)
        v1 = _extract_rail_voltage(first.net)
        v2 = _extract_rail_voltage(second.net)
        if v1 is None or v2 is None:
            continue
        voltage = abs(v1 - v2)
        if voltage <= rated_v * 0.7:
            continue
        overstress = voltage > rated_v
        pins = f"{first.number}, {second.number}"
        actual = f"{first.net} 与 {second.net} 标称压差 {voltage:g}V，电容额定耐压 {rated_v:g}V"
        rule = "cap_overvoltage" if overstress else "cap_low_derating"
        findings.append(
            ReviewFinding(
                finding_key=make_finding_key(rule, des, pins, actual),
                rule_id="heuristic_voltage_overstress" if overstress else "heuristic_voltage_derating",
                title="电容两端标称压差超过额定耐压" if overstress else "电容耐压降额裕量偏小",
                stage="schematic",
                source="heuristic",
                severity="error" if overstress else "warning",
                designator=des,
                pin=pins,
                expected=f"额定耐压 >= {voltage:g}V" if overstress else "标称压差不超过额定耐压的 70%",
                actual=actual,
                hint="核对两个电源轨和物料耐压，必要时提高额定电压。",
                ignorable=not overstress,
            )
        )

    # 4. I2C 总线缺少上拉电阻（黄灯）
    for net_name, pins in sorted(netlist.nets.items()):
        if not BUS_SIGNAL_KEYWORDS["I2C"].search(net_name):
            continue
        refs = {p.designator for p in pins if p.designator in netlist.components and _is_ic(netlist.components[p.designator])}
        ic_count = len(refs)
        if ic_count < 2:
            continue
        if net_name.upper() in ("SCL", "SDA") and _shared_spi_display([netlist.components[d] for d in refs]):
            continue
        has_pullup = False
        for pin in pins:
            resistor = netlist.components.get(pin.designator)
            if resistor is None or not _is_resistor(resistor) or len(resistor.pins_by_number) != 2:
                continue
            entry = bom_entries.get(pin.designator)
            if entry is None or entry.populate is False:
                continue
            if entry.populate is None and resistor.add_into_bom.casefold() in ("no", "false", "0"):
                continue
            resistance = entry.value or entry.comment
            if ZERO_OHM_RE.fullmatch(resistance.strip()):
                continue
            if any(p.net != net_name and _is_positive_supply(p.net) for p in resistor.pins_by_number.values()):
                has_pullup = True
                break
        if not has_pullup:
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
                    actual=f"网络 {net_name} 连接 {ic_count} 颗 IC，未找到已装、跨接正电源且未标为 0Ω 的两脚电阻",
                    hint="核对电阻阵列、外部模块上拉和自定义电源名；如无上拉，请补充。",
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
        # FPGA/CPLD 的总线可由逻辑实现，不能套用固定外设管脚检查。
        if re.search(r"FPGA|CPLD", f"{comp.device_name} {comp.description}", re.I):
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
