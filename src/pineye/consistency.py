"""以位号和物理脚号交叉核对原理图、单板 BOM 和 PCB 快照。"""

from __future__ import annotations

import re
from collections import defaultdict

from pineye.heuristics import ReviewFinding, make_finding_key
from pineye.models import BomEntry, NetComponent, NetlistData
from pineye.parsers import inclusion_flag


PadNets = list[tuple[str, str]]
# 保留同一位号的所有元件记录，重复位号交由复核报告。
BoardComponents = dict[str, list[PadNets]]
AUTO_NET = re.compile(r"\$[0-9]+N[0-9]+")


def _finding(
    rule: str, title: str, stage: str, des: str, expected: str, actual: str,
    hint: str, *, pin: str = "-", warning: bool = False,
) -> ReviewFinding:
    # 人工确认依赖两侧数据；任一侧改变时须重新核对。
    return ReviewFinding(
        finding_key=make_finding_key(rule, des, pin, f"{expected}\n{actual}"),
        rule_id=rule, title=title, stage=stage,
        source="layout" if stage == "placement" else "rule",
        severity="warning" if warning else "error", designator=des, pin=pin,
        expected=expected, actual=actual, hint=hint, ignorable=warning,
    )


def _review_bom(netlist: NetlistData, entries: dict[str, BomEntry]) -> list[ReviewFinding]:
    findings: list[ReviewFinding] = []
    for des in sorted(netlist.components.keys() | entries.keys()):
        comp = netlist.components.get(des)
        row = entries.get(des)
        if comp is None:
            findings.append(_finding(
                "consistency_bom_extra_designator", "BOM 位号未见于原理图", "signoff", des,
                "下单器件可追溯到本版原理图", f"BOM 含 {des}，网表中无此位号",
                "核对是否为单独采购的附件或上版遗留物料。", warning=True,
            ))
            continue
        include = inclusion_flag(comp.add_into_bom)
        if row is None:
            if include is True:
                findings.append(_finding(
                    "signoff_bom_missing_designator", "下单 BOM 漏列位号", "signoff", des,
                    "网表标记为加入 BOM 的器件应出现在下单清单", f"BOM 中缺少 {des}",
                    "核对工程版本、导出筛选条件和同料合并行中的位号列表。",
                ))
            elif include is None and (comp.manufacturer_part or comp.supplier_part):
                findings.append(_finding(
                    "consistency_bom_unconfirmed", "有采购料号的器件未列入 BOM", "signoff", des,
                    "确认本版是否下单", f"BOM 中缺少 {des}，网表没有明确的加入 BOM 标记",
                    "核对变体、手焊件和导出筛选条件。", warning=True,
                ))
            continue
        if row.populate is False:
            continue
        if include is False:
            findings.append(_finding(
                "consistency_bom_excluded_designator", "BOM 含原理图排除的位号", "signoff", des,
                "原理图标记为不加入 BOM", f"下单清单包含 {des} 且未标记 DNP",
                "核对本版贴装变体。", warning=True,
            ))
        for field, label, schematic, order in (
            ("footprint", "封装", comp.footprint_name, row.footprint),
            ("mpn", "原厂型号", comp.manufacturer_part, row.manufacturer_part),
            ("supplier_part", "供应商料号", comp.supplier_part, row.supplier_part),
        ):
            if schematic and order and schematic != order:
                findings.append(_finding(
                    f"consistency_bom_{field}", f"原理图与 BOM 的{label}不同", "signoff", des,
                    f"原理图{label}={schematic}", f"BOM {label}={order}",
                    "核对封装映射、允许的替代料和本版下单清单。", warning=field != "footprint",
                ))
    return findings


def _auto_net_aliases(netlist: NetlistData, components: BoardComponents) -> dict[str, str]:
    """EDA 可在 SCH/PCB 分别编号自动网。仅认同完整物理端点集合相同的自动网。"""
    endpoints: dict[str, set[tuple[str, str]]] = defaultdict(set)
    for des, matches in components.items():
        for pads in matches:
            for number, net in pads:
                if AUTO_NET.fullmatch(net):
                    endpoints[net].add((des, number))
    board_names = {frozenset(pins): net for net, pins in endpoints.items()}
    aliases: dict[str, str] = {}
    for net, pins in netlist.nets.items():
        if AUTO_NET.fullmatch(net):
            matched = board_names.get(frozenset((pin.designator, pin.number) for pin in pins))
            if matched is not None:
                aliases[net] = matched
    return aliases


def _review_pads(
    comp: NetComponent, pads: PadNets, aliases: dict[str, str],
) -> list[ReviewFinding]:
    des = comp.designator
    nets_by_number: dict[str, set[str]] = defaultdict(set)
    unnamed_nets: set[str] = set()
    for number, net in pads:
        if number:
            nets_by_number[number].add(net)
        elif net:
            unnamed_nets.add(net)
    findings: list[ReviewFinding] = []
    if unnamed_nets:
        findings.append(_finding(
            "consistency_pcb_unnumbered_pad", "带网络的焊盘缺少物理脚号", "placement", des,
            "通过物理脚号核对原理图与 PCB", "无编号焊盘接入 " + ", ".join(sorted(unnamed_nets)),
            "检查封装中无编号的屏蔽焊盘、散热焊盘或网桥。", warning=True,
        ))
    unmatched_pads = [
        f"{number}={' / '.join(sorted(net or '<未连接>' for net in nets_by_number[number]))}"
        for number in sorted(nets_by_number.keys() - comp.pins_by_number.keys())
    ]
    for number in sorted(comp.pins_by_number.keys() | nets_by_number.keys()):
        pin = comp.pins_by_number.get(number)
        pad_nets = nets_by_number.get(number)
        if pad_nets is None:
            if pin is not None and pin.net:
                actual = f"PCB 缺少编号 {number} 的焊盘"
                if unmatched_pads:
                    actual += "；PCB 其他未匹配脚号 " + ", ".join(unmatched_pads)
                findings.append(_finding(
                    "consistency_pcb_missing_pad", "有网络的原理图引脚缺少焊盘", "placement", des,
                    f"物理脚 {number} 接入 {pin.net}", actual,
                    "核对符号脚号、封装脚号和 PCB 版本。", pin=number,
                ))
        elif len(pad_nets) > 1:
            actual = " / ".join(sorted(net or "<未连接>" for net in pad_nets))
            findings.append(_finding(
                "consistency_pcb_ambiguous_pad", "同编号焊盘对应多个网络", "placement", des,
                f"编号 {number} 的焊盘网络应唯一", f"PCB 焊盘网络={actual}",
                "核对重叠焊盘、网桥和自定义脚号映射。", pin=number,
            ))
        else:
            net = next(iter(pad_nets))
            if pin is None and net:
                findings.append(_finding(
                    "consistency_pcb_extra_pad", "带网络的焊盘缺少原理图引脚", "placement", des,
                    f"物理脚 {number} 可追溯到原理图", f"PCB 焊盘网络={net}",
                    "核对封装散热焊盘、屏蔽端子或网桥的连接。", pin=number, warning=True,
                ))
            elif pin is not None and pin.net != net and aliases.get(pin.net) != net:
                findings.append(_finding(
                    "consistency_pcb_pad_net", "原理图引脚与 PCB 焊盘网络不符", "placement", des,
                    f"原理图网络={pin.net or '<未连接>'}", f"PCB 焊盘网络={net or '<未连接>'}",
                    "按位号和物理脚号核对原理图、封装以及 PCB 更新结果。", pin=number,
                ))
    return findings


def _review_board_components(netlist: NetlistData, components: BoardComponents) -> list[ReviewFinding]:
    findings: list[ReviewFinding] = []
    aliases = _auto_net_aliases(netlist, components)
    for des in sorted(netlist.components.keys() | components.keys()):
        comp = netlist.components.get(des)
        matches = components.get(des, [])
        if len(matches) > 1:
            findings.append(_finding(
                "consistency_pcb_duplicate_designator", "PCB 位号重复", "placement", des,
                "每个位号应唯一对应一个板上器件", f"PCB 中有 {len(matches)} 个 {des}",
                "核对重复元件、拼板和原理图使用的板卡范围。",
            ))
            continue
        if comp is None:
            findings.append(_finding(
                "consistency_pcb_extra_designator", "PCB 位号未见于原理图", "placement", des,
                "确认该板上器件的用途", f"PCB 含 {des}，网表中无此位号",
                "核对定位点、机械附件或旧版遗留器件。", warning=True,
            ))
            continue
        convert = inclusion_flag(comp.convert_to_pcb)
        if not matches:
            if convert is True or (convert is None and comp.footprint_name and comp.pins_by_number):
                findings.append(_finding(
                    "consistency_pcb_missing_designator", "原理图器件未见于 PCB", "placement", des,
                    "原理图标记为转到 PCB" if convert else "原理图有电气引脚和封装，未明确标记是否上板",
                    f"PCB 中缺少 {des}", "核对上板属性、选定的板卡和导出版本。", warning=convert is None,
                ))
            continue
        if convert is False:
            findings.append(_finding(
                "consistency_pcb_excluded_designator", "PCB 含原理图标记为不上板的位号", "placement", des,
                "原理图标记为不转到 PCB", f"PCB 中存在 {des}",
                "检查是否有意单独放置此元件或保留了旧器件。", warning=True,
            ))
            continue
        findings.extend(_review_pads(comp, matches[0], aliases))
    return findings


def review_consistency(
    netlist: NetlistData, bom_entries: dict[str, BomEntry] | None, pcb_layout: dict | None,
) -> list[ReviewFinding]:
    """在调用方验证布局结构后核对各数据源。None 表示本阶段没有该类输入。"""
    findings = _review_bom(netlist, bom_entries) if bom_entries is not None else []
    if pcb_layout is not None:
        components: BoardComponents = defaultdict(list)
        unnamed_connected = 0
        for comp in pcb_layout["components"]:
            des = str(comp.get("designator") or "").strip()
            pads = [
                (str(p["padNumber"]).strip() if p.get("padNumber") is not None else "", p["net"].strip())
                for p in comp["pads"]
            ]
            if des:
                components[des].append(pads)
            elif any(net for _, net in pads):
                unnamed_connected += 1
        if unnamed_connected:
            findings.append(_finding(
                "consistency_pcb_unnamed_component", "带网络的 PCB 元件缺少位号", "placement", "-",
                "带电气连接的元件可按位号核对", f"{unnamed_connected} 个带网络的 PCB 元件无位号",
                "检查这些对象是否为有意保留的独立 PCB 图元。", warning=True,
            ))
        findings.extend(_review_board_components(netlist, components))
    return findings


def compare_enets(schematic: NetlistData, pcb: NetlistData) -> list[ReviewFinding]:
    """直接核对两份 .enet 的器件及物理网络，无需坐标、BOM 或 DRC。"""
    for label, data in (("原理图", schematic), ("PCB", pcb)):
        if not any(comp.pins_by_number for comp in data.components.values()):
            raise ValueError(f"{label}网表缺少可供核对的物理脚号")
    components = {
        des: [[(pin.number, pin.net) for pin in comp.pins_by_number.values()]]
        for des, comp in pcb.components.items()
    }
    findings = _review_board_components(schematic, components)
    if schematic.project_id and pcb.project_id and schematic.project_id != pcb.project_id:
        findings.append(_finding(
            "consistency_pcb_project_id", "两份网表的工程标识不同", "placement", "-",
            f"原理图工程={schematic.project_id}", f"PCB 工程={pcb.project_id}",
            "核对选择的版本，以及 PCB 是否来自另存的工程副本。", warning=True,
        ))
    for des in sorted(schematic.components.keys() & pcb.components.keys()):
        source = schematic.components[des]
        board = pcb.components[des]
        if (inclusion_flag(source.convert_to_pcb) is not False and source.footprint_name
                and board.footprint_name and source.footprint_name != board.footprint_name):
            findings.append(_finding(
                "consistency_pcb_footprint", "原理图与 PCB 的封装不同", "placement", des,
                f"原理图封装={source.footprint_name}", f"PCB 封装={board.footprint_name}",
                "核对本版封装选型和 PCB 更新结果。",
            ))
    return findings
