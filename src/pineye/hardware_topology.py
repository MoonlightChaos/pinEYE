"""根据器件属性、网络角色及实际端点给出可核验的功能模块候选。"""

import re
from collections import defaultdict

from pineye.heuristics import GND_PIN_RE, POWER_PIN_RE, _extract_rail_voltage, _is_ic, _shared_spi_display

# 同时具有信号角色和共同端点才标记总线。复用功能名不能单独证明总线已经启用。
BUS_ROLES = {
    "i2c": ({"SCL"}, {"SDA"}),
    "spi": ({"SCLK", "SCK", "CLK"}, {"MOSI", "MISO"}),
    "uart": ({"TXD", "TX"}, {"RXD", "RX"}),
}
BUS_LABELS = {"i2c": "I²C 总线", "spi": "SPI 总线", "uart": "UART 串口"}
NET_ROLE = re.compile(r"^(.*?)(SCLK|SCK|CLK|MOSI|MISO|SDA|SCL|TXD?|RXD?)(\d*)$", re.I)


def _power_pin(pin):
    return any(POWER_PIN_RE.fullmatch(alias.strip()) and not re.search(r"(?:EN|GOOD|SENSE|MON|DET)$", alias, re.I)
               for alias in pin.name.split("/"))


def _ground_pin(pin):
    return any(GND_PIN_RE.fullmatch(alias.strip()) for alias in pin.name.split("/"))


def _nonpassive(ref):
    return not re.fullmatch(r"(?:R|C|L|FB|TP|RN|D|Y|X)\d+[A-Z]?", ref, re.I)


def _module(kind, title, confidence, refs, nets, evidence):
    return {"kind": kind, "title": title, "confidence": confidence, "designators": sorted(set(refs)),
            "nets": sorted(set(nets)), "evidence": evidence}


def identify_modules(netlist, pairs):
    result = []
    buses = defaultdict(dict)
    for net in sorted(netlist.nets):
        match = NET_ROLE.fullmatch(net)
        if match:
            prefix, role, suffix = match.groups()
            buses[(prefix.rstrip("_-").upper(), suffix)][role.upper()] = net
    for (prefix, suffix), roles in buses.items():
        for kind, (left, right) in BUS_ROLES.items():
            if not roles.keys() & left or not roles.keys() & right:
                continue
            relevant = [roles[r] for r in sorted(roles.keys() & (left | right))]
            refs = set.intersection(*({pin.designator for pin in netlist.nets[n] if _nonpassive(pin.designator)}
                                      for n in relevant))
            if kind == "i2c" and _shared_spi_display([netlist.components[ref] for ref in sorted(refs)]):
                continue
            if len(refs) >= 2:
                result.append(_module(kind, f"{BUS_LABELS[kind]} {prefix}{suffix}".strip(), "high", refs, relevant,
                                      [f"{len(relevant)} 根角色互补的具名网络均连接 {'、'.join(sorted(refs))}"]))
    for net, pins in netlist.nets.items():
        senders = {p.designator for p in pins if p.name.upper() in {"OUT", "DOUT", "PULSE_OUT"}}
        receivers = {p.designator for p in pins if p.name.upper() in {"IN", "DIN", "PULSE_IN"}}
        if senders and receivers and senders.isdisjoint(receivers):
            result.append(_module("signal_link", "直接输入输出链路", "medium", senders | receivers, [net],
                                  ["独立器件的输出脚与输入脚同网"]))
    for comp in netlist.components.values():
        ref = comp.designator
        pins = [pin for pin in comp.pins_by_number.values() if pin.net]
        def roles(pattern):
            return {p.net for p in pins if any(re.fullmatch(pattern, a, re.I) for a in p.name.split("/"))}
        usb_power = roles(r"VBUS\d*")
        usb_pos = roles(r"(?:USB_?)?D(?:P|\+)\d*")
        usb_neg = roles(r"(?:USB_?)?D(?:[MN]|-)\d*")
        if usb_power and usb_pos and usb_neg and usb_pos.isdisjoint(usb_neg):
            result.append(_module("usb", "USB 接口候选", "high", [ref], usb_power | usb_pos | usb_neg,
                                  ["同一器件存在已接线的 VBUS、数据正端和数据负端"]))
        vin = roles(r"(?:VIN\d*|V_IN|INPUT)")
        vout = roles(r"(?:VOUT\d*|V_OUT|LDO(?:_[\w.]+)?)")
        switch = roles(r"(?:SW|LX)")
        gnd = {p.net for p in pins if _ground_pin(p)}
        part = (comp.manufacturer_part + " " + comp.device_name).upper()
        metadata = " ".join((part, comp.description, comp.footprint_name)).upper()
        ldo = re.search(r"\bLDO\b|LOW[ -]DROPOUT|LINEAR REGULATOR|线性稳压|低压差", metadata)
        if ldo:
            vin |= roles(r"IN")
            vout |= roles(r"OUT")
        if _is_ic(comp) and vin and (vout or switch) and gnd and not (vin & (vout | switch)):
            inductors = {p.designator for net in switch for p in netlist.nets[net]
                         if re.fullmatch(r"L\d+[A-Z]?", p.designator, re.I)}
            if inductors:
                result.append(_module("dc_dc", "开关电源候选", "high", {ref} | inductors, vin | switch | vout | gnd,
                                      ["VIN 与地脚接网，SW/LX 节点接有外部电感"]))
            elif vout and ldo:
                result.append(_module("ldo", "线性稳压器候选", "high", [ref], vin | vout | gnd,
                                      ["器件描述注明线性稳压，且输入、输出、地分别接网"]))
            else:
                result.append(_module("power_conversion", "电源转换候选", "high" if vout else "medium", [ref],
                                      vin | vout | switch | gnd, ["具有接网的输入、输出或开关节点，以及地脚"]))
        has_gpio = any(re.search(r"(?:^|/)(?:P[A-K]\d+|P\d+[._]\d+|GPIO[_A-Z0-9]+|IO\d+)(?:$|/)", p.name, re.I)
                       for p in pins)
        family = re.search(r"(?:STM32|GD32|CH32[A-Z0-9]|ESP(?:32|8266)|RP20(?:40|50)|MSP(?:430|M0)|MIMXRT|"
                           r"BK72\d\d|NRF5[234]|LPC\d|AT32[A-Z0-9]|CH5\d\d)", part)
        reset = roles(r"(?:N?RST[#B]?|N?RESET[#B]?|RESET_N|RST_N|MCLR)")
        power = {p.net for p in pins if _power_pin(p)}
        if family and (has_gpio or (reset and power and gnd)):
            result.append(_module("mcu", "微控制器", "high", [ref], power,
                                  ["型号系列与已接网通用引脚或电源/复位脚相符"]))
            if power and gnd and reset:
                clocks = roles(r"(?:OSC(?:32)?_?(?:IN|OUT)|XTAL[12]|XI|XO)")
                result.append(_module("mcu_support", "MCU 电源与复位外围", "high", [ref], power | gnd | reset | clocks,
                                      ["供电、地和复位脚均已接网", f"可追溯到 {len(clocks)} 个晶振功能网络"]))
        display = re.search(r"LCD|TFT|OLED|DISPLAY|显示|屏幕|液晶", metadata)
        select, command = roles(r"(?:CS|NCS|CS#)"), roles(r"(?:D/C|DC|D_C|RS|A0)")
        # D/C 是单个功能名，其中斜线不能被当成复用分隔符。
        command |= {p.net for p in pins if p.name.upper() == "D/C"}
        dclock, data = roles(r"(?:SCL|SCK|SCLK|CLK)"), roles(r"(?:SDA|SDI|MOSI)")
        if display and select and command and dclock and data:
            result.append(_module("spi_display", "串行显示接口", "high", [ref], select | command | dclock | data,
                                  ["显示器件的片选、数据/命令、时钟和串行数据引脚均已接网"]))
        elif display:
            parallel = roles(r"(?:DB?|LCD_D)\d+")
            timing = roles(r"(?:WR|RD|PCLK|HSYNC|VSYNC|DE)")
            if len(parallel) >= 4 and timing:
                result.append(_module("parallel_display", "并行显示接口候选", "high", [ref], parallel | timing,
                                      [f"显示器件有 {len(parallel)} 根并行数据网络及读写或扫描时序脚"]))
        bclk = roles(r"(?:I2S_?)?(?:BCLK|BCK|SCLK)")
        lrclk = roles(r"(?:I2S_?)?(?:LRCLK|LRCK|WCLK|WS)")
        serial_audio = roles(r"(?:I2S_?)?(?:SDIN|SDOUT|DOUT|DIN|SD|ADCDAT|DACDAT)")
        if bclk and lrclk and serial_audio:
            result.append(_module("digital_audio", "数字音频串行接口", "high", [ref], bclk | lrclk | serial_audio,
                                  ["位时钟、左右声道/字时钟与音频数据脚均已接网"]))
        analog_audio = roles(r"(?:MIC(?:IN)?|SPK(?:OUT)?|HP(?:OUT)?|LINE(?:IN|OUT))(?:[012LRPMN+-]*)")
        if analog_audio and re.search(r"AUDIO|CODEC|SPEAKER|AMPLIFIER|音频|扬声器|耳机|麦克风", metadata):
            result.append(_module("analog_audio", "模拟音频候选", "medium", [ref], analog_audio,
                                  ["音频器件描述与麦克风、耳机或扬声器引脚相符"]))
        if re.fullmatch(r"[XY]\d+", ref, re.I):
            signal_nets = {p.net for p in pins if _extract_rail_voltage(p.net) != 0}
            if len(signal_nets) == 2:
                peers = set.intersection(*({p.designator for p in netlist.nets[n] if p.designator != ref
                                            and _is_ic(netlist.components[p.designator])} for n in signal_nets))
                if peers:
                    result.append(_module("crystal", "晶振网络候选", "medium", peers | {ref}, signal_nets,
                                          ["晶振位号的两个信号端均连接同一 IC"]))
    for pair in pairs:
        nets = {pair["positive"], pair["negative"]}
        if nets <= netlist.nets.keys():
            common = set.intersection(*({p.designator for p in netlist.nets[n] if _nonpassive(p.designator)}
                                        for n in nets))
            result.append(_module("differential", f"差分信号 {pair['id']}", "high" if pair["declared"] else "medium",
                                  common, nets, ["工程显式声明 P/N" if pair["declared"] else "互补网络名称候选",
                                                 f"两侧共同器件 {len(common)} 个"]))
    return sorted(result, key=lambda m: (m["kind"], m["title"], m["designators"], m["nets"]))
