"""V2 模块：布局后受 PinMux/GPIO 约束的只读引脚连接优化探索。"""

from __future__ import annotations

import itertools
import math
import re
from dataclasses import dataclass, replace

from pineye.checker import _resolve_pin, run_checks
from pineye.models import BomEntry, NetlistData, NetPin
from pineye.rules import PinEyeRuleSet, PinMuxGroup

POWER_OR_GROUND_NETS = {"GND", "AGND", "DGND", "VSS", "3V3", "P3V3", "5V", "VDD", "VCC", "VBUS", "VBAT"}


# 整段匹配符号功能名，避免将 LCD_RST 等普通 GPIO 信号当成芯片专用复位脚。
SUPPLY_PIN_RE = re.compile(
    r"(?:(?:[ADP]?GND|[ADPN]?V(?:SS|DD|CC)[A-Z]*|VIO|VBUS|VBAT|VIN|VCAP)"
    r"(?:_?(?:\d+[VP]?\d*[AD]?|A|D|ANA|DIG|CORE|IO))?|VREF[+-]?)", re.IGNORECASE,
)
# 常见电源域和去耦引脚，如 VDD_USB_CAP、VDDA_ADC_3P3、GND-RF。
# 每段限定为供电属性，使 VDD_SOC_EN、VCC_PLL_LOCK 等控制信号继续作为普通网络。
QUALIFIED_SUPPLY_RE = re.compile(
    r"(?:[ADPN]?V(?:DD|CC|SS)[AD]?|[ADP]?GND|VREG|VREF)"
    r"(?:[_-](?:SOC|USB|SNVS|HIGH|LOW|ANA|DIG|ADC|DAC|PLL|VCO|RF|REF|LNA|"
    r"CORE|IO|GPIO|SD\d*|DDR|RTC|RG|EXT|IN|OUT|CAP|DEC|\d+[VP]?\d*[AD]?))+",
    re.IGNORECASE,
)
# 稳压器和开关电源的专用符号脚。此列表仅用于引脚名。
REGULATOR_PIN_RE = re.compile(
    r"(?:VREFDEC|LDOO|(?:LDO|REG)_OUT|DCDC_(?:GND|IN(?:_Q)?|LP|PSWITCH))", re.IGNORECASE,
)
RESET_PIN_RE = re.compile(r"(?:(?:N_?)?(?:RST|RESET|POR)(?:_?[NB])?|MCLR)", re.IGNORECASE)
CRYSTAL_PIN_RE = re.compile(
    r"(?:(?:OSC(?:32K?)?|XTAL(?:32K?)?|X)_?(?:IN|OUT|I|O)|XTAL[12]|X[IO]|"
    r"(?:RTC|LSE|HSE)_?(?:XI|XO|IN|OUT))", re.IGNORECASE,
)
VOLTAGE_NET_RE = re.compile(r"[+-]?P?(?:\d+V\d+|\d+(?:\.\d+)?V)(?:_[AD]|_USB)?", re.IGNORECASE)


def _hard_lock_reason(pin: NetPin) -> str:
    for alias in pin.name.split("/"):
        name = alias.strip().strip("#!~{}")
        if SUPPLY_PIN_RE.fullmatch(name) or QUALIFIED_SUPPLY_RE.fullmatch(name) or REGULATOR_PIN_RE.fullmatch(name):
            return f"专用电源/地引脚 {pin.name}"
        if RESET_PIN_RE.fullmatch(name):
            return f"复位引脚 {pin.name}"
        if CRYSTAL_PIN_RE.fullmatch(name):
            return f"晶振引脚 {pin.name}"
    pin_class = re.sub(r"[ _-]", "", pin.pin_class).lower()
    if pin_class in {"power", "powerin", "powerout", "powerinput", "poweroutput", "ground"}:
        return f"电源引脚类型 {pin.pin_class}"
    if (pin.net.upper() in POWER_OR_GROUND_NETS or SUPPLY_PIN_RE.fullmatch(pin.net)
            or QUALIFIED_SUPPLY_RE.fullmatch(pin.net) or VOLTAGE_NET_RE.fullmatch(pin.net)):
        return f"电源/地网络 {pin.net}"
    return ""


def _intent_locked_pins(rules: PinEyeRuleSet, netlist: NetlistData) -> dict[str, set[str]]:
    locks = {group.designator: set() for group in rules.pinmux_constraints}

    for rule_id, spec in rules.endpoints():
        if spec.designator not in locks:
            continue
        pin, error = _resolve_pin(netlist, spec)
        if pin is None:
            raise ValueError(f"无法锁定规则 {rule_id} 的端点：{error}")
        locks[spec.designator].add(pin.number)
    return locks


@dataclass(frozen=True)
class FlylineSegment:
    """PCB 上从器件焊盘到外部目标焊盘的飞线几何表示。"""

    pin: str
    net: str
    src_x: float
    src_y: float
    src_layer: int
    dst_designator: str
    dst_pin: str
    dst_x: float
    dst_y: float
    dst_layer: int

    @property
    def euclidean_length(self) -> float:
        return math.hypot(self.dst_x - self.src_x, self.dst_y - self.src_y)

    @property
    def manhattan_length(self) -> float:
        return abs(self.dst_x - self.src_x) + abs(self.dst_y - self.src_y)

    @property
    def layer_mismatch(self) -> int:
        # layer 12 为通孔多层焊盘，不计换层压力；否则 Top(1) 与 Bottom(2) 跨层计 1
        if self.src_layer == 12 or self.dst_layer == 12:
            return 0
        return 1 if self.src_layer != self.dst_layer else 0


@dataclass(frozen=True)
class LayoutMetrics:
    """一组飞线的量化拓扑指标。"""

    crossings: int
    layer_mismatches: int
    total_euclidean_mil: float
    total_manhattan_mil: float


@dataclass(frozen=True)
class PinSwapAssignment:
    """单个引脚的优化建议映射。"""

    signal_net: str
    target_pad: str
    original_pin: str
    suggested_pin: str
    changed: bool


@dataclass(frozen=True)
class GroupOptimizationResult:
    """单个 PinMux 约束组的优化探索结果。"""

    group_id: str
    designator: str
    description: str
    before: LayoutMetrics
    after: LayoutMetrics
    improved: bool
    assignments: list[PinSwapAssignment]
    skipped_reason: str = ""


@dataclass(frozen=True)
class PinOptimizationReport:
    """完整布局后引脚优化报告。"""

    project_name: str
    pcb_name: str
    groups: list[GroupOptimizationResult]


def _segments_properly_intersect(
    a1: tuple[float, float],
    a2: tuple[float, float],
    b1: tuple[float, float],
    b2: tuple[float, float],
) -> bool:
    """判断两条 2D 线段是否发生严格交叉（忽略共享端点的情况）。"""
    eps = 1e-6
    if (
        max(a1[0], a2[0]) < min(b1[0], b2[0]) - eps
        or max(b1[0], b2[0]) < min(a1[0], a2[0]) - eps
        or max(a1[1], a2[1]) < min(b1[1], b2[1]) - eps
        or max(b1[1], b2[1]) < min(a1[1], a2[1]) - eps
    ):
        return False

    # 共享端点不计为打结交叉
    for p in (a1, a2):
        for q in (b1, b2):
            if abs(p[0] - q[0]) < eps and abs(p[1] - q[1]) < eps:
                return False

    def cross(o: tuple[float, float], p: tuple[float, float], q: tuple[float, float]) -> float:
        return (p[0] - o[0]) * (q[1] - o[1]) - (p[1] - o[1]) * (q[0] - o[0])

    d1 = cross(a1, a2, b1)
    d2 = cross(a1, a2, b2)
    d3 = cross(b1, b2, a1)
    d4 = cross(b1, b2, a2)
    return (d1 * d2 < -eps) and (d3 * d4 < -eps)


def _compute_metrics(
    active_segments: list[FlylineSegment],
    background_segments: list[FlylineSegment],
) -> LayoutMetrics:
    crossings = 0
    n = len(active_segments)
    for i in range(n):
        s1 = active_segments[i]
        a1, a2 = (s1.src_x, s1.src_y), (s1.dst_x, s1.dst_y)
        for j in range(i + 1, n):
            s2 = active_segments[j]
            if _segments_properly_intersect(a1, a2, (s2.src_x, s2.src_y), (s2.dst_x, s2.dst_y)):
                crossings += 1
        for bg in background_segments:
            if _segments_properly_intersect(a1, a2, (bg.src_x, bg.src_y), (bg.dst_x, bg.dst_y)):
                crossings += 1

    return LayoutMetrics(
        crossings=crossings,
        layer_mismatches=sum(s.layer_mismatch for s in active_segments),
        total_euclidean_mil=round(sum(s.euclidean_length for s in active_segments), 2),
        total_manhattan_mil=round(sum(s.manhattan_length for s in active_segments), 2),
    )


def _score_key(m: LayoutMetrics) -> tuple[int, int, float, float]:
    return (m.crossings, m.layer_mismatches, m.total_euclidean_mil, m.total_manhattan_mil)


def validate_pcb_layout(layout: dict) -> None:
    components = layout.get("components") if isinstance(layout, dict) else None
    if not isinstance(components, list) or not components:
        raise ValueError("PCB 快照缺少有效 components 列表")
    count = 0
    for comp in components:
        pads = comp.get("pads") if isinstance(comp, dict) else None
        if not isinstance(pads, list):
            raise ValueError("PCB 元件缺少 pads 列表")
        for pad in pads:
            if not isinstance(pad, dict) or not isinstance(pad.get("net"), str):
                raise ValueError("PCB 焊盘缺少网络字段")
            for axis in ("x", "y"):
                value = pad.get(axis)
                if type(value) not in (float, int) or not math.isfinite(value):
                    raise ValueError(f"PCB 焊盘坐标 {axis} 无效")
            if type(pad.get("layer")) is not int:
                raise ValueError("PCB 焊盘缺少有效层号")
        count += len(pads)
    if layout.get("componentCount", len(components)) != len(components) or layout.get("padCount", count) != count:
        raise ValueError("PCB 快照中的元件或焊盘数量与明细不一致")
    if count == 0:
        raise ValueError("PCB 快照没有焊盘")


@dataclass
class _ComponentPadIndex:
    pads: dict[str, dict[str, dict]]
    duplicate_designators: set[str]
    duplicate_numbers: dict[str, set[str]]
    ambiguous_nets: set[str]


def _pad_number(pad: dict) -> str:
    value = pad.get("padNumber")
    return str(value).strip() if value is not None else ""


def _build_pad_index(pcb_layout: dict) -> tuple[_ComponentPadIndex, dict[str, list[tuple[str, dict]]]]:
    comp_pads: dict[str, dict[str, dict]] = {}
    duplicate_designators: set[str] = set()
    duplicate_numbers: dict[str, set[str]] = {}
    ambiguous_nets: set[str] = set()
    net_pads: dict[str, list[tuple[str, dict]]] = {}

    for comp in pcb_layout.get("components") or []:
        des = str(comp.get("designator") or "").strip()
        if not des:
            continue
        if des in comp_pads:
            duplicate_designators.add(des)
        pad_map = comp_pads.setdefault(des, {})
        for pad in comp.get("pads") or []:
            pnum = _pad_number(pad)
            net = str(pad.get("net") or "").strip()
            if pnum:
                if pnum in pad_map:
                    duplicate_numbers.setdefault(des, set()).add(pnum)
                    ambiguous_nets.update((pad_map[pnum]["net"].strip(), net))
                pad_map[pnum] = pad
            if net:
                net_pads.setdefault(net, []).append((des, pad))

    ambiguous_nets.discard("")
    return _ComponentPadIndex(comp_pads, duplicate_designators, duplicate_numbers, ambiguous_nets), net_pads


def _nearest_external_pad(
    src_des: str,
    src_pad: dict,
    net: str,
    net_pads: dict[str, list[tuple[str, dict]]],
) -> tuple[str, dict] | None:
    sx, sy = float(src_pad["x"]), float(src_pad["y"])
    candidates = [
        (des, pad)
        for des, pad in net_pads.get(net, [])
        if des != src_des and _pad_number(pad)
    ]
    if not candidates:
        return None
    return min(
        candidates,
        key=lambda item: (
            math.hypot(float(item[1]["x"]) - sx, float(item[1]["y"]) - sy),
            item[0],
            _pad_number(item[1]),
        ),
    )


def _optimize_single_group(
    group: PinMuxGroup,
    netlist: NetlistData,
    comp_pads: _ComponentPadIndex,
    net_pads: dict[str, list[tuple[str, dict]]],
    intent_locked: set[str],
) -> GroupOptimizationResult:
    des = group.designator

    def skipped(reason: str) -> GroupOptimizationResult:
        empty = LayoutMetrics(0, 0, 0.0, 0.0)
        return GroupOptimizationResult(
            group_id=group.id, designator=des, description=group.description,
            before=empty, after=empty, improved=False, assignments=[], skipped_reason=reason,
        )

    if comp_pads.duplicate_designators:
        labels = ", ".join(sorted(comp_pads.duplicate_designators))
        return skipped(f"PCB 位号重复（{labels}），无法唯一识别飞线端点。")
    pads_of_comp = comp_pads.pads.get(des)
    if not pads_of_comp:
        raise ValueError(f"PCB 中缺少器件 {des}")
    sch_comp = netlist.components.get(des)
    if sch_comp is None:
        raise ValueError(f"原理图中缺少器件 {des}")
    group_numbers = set(group.swappable_pins)
    measured_pads = {
        number: pad["net"].strip() for number, pad in pads_of_comp.items()
        if number in group_numbers or (pad["net"].strip() and pad["net"].strip() not in POWER_OR_GROUND_NETS)
    }
    duplicate_sources = comp_pads.duplicate_numbers.get(des, set()).intersection(measured_pads)
    if duplicate_sources:
        numbers = ", ".join(sorted(duplicate_sources))
        return skipped(f"{des} 的同号多焊盘（{numbers}）无法唯一确定飞线起点。")
    ambiguous = comp_pads.ambiguous_nets.intersection(measured_pads.values())
    if ambiguous:
        return skipped(f"网络 {', '.join(sorted(ambiguous))} 含同号多焊盘，无法唯一确定飞线端点。")

    locked = set(group.locked_pins)
    # 多单元符号可能给同一物理脚导出多个名称，点名任何专用功能都应锁住该脚。
    alias_locks: dict[str, str] = {}
    for aliases in sch_comp.pins_by_name.values():
        for alias in aliases:
            if alias.number in group_numbers and alias is not sch_comp.pins_by_number.get(alias.number):
                reason = _hard_lock_reason(alias)
                if reason:
                    alias_locks[alias.number] = reason
    candidate_pins: list[str] = []
    # 仅明确未连接的脚能充当空位。已接网却没有外部目标的脚保留原分配。
    signal_items: list[tuple[str, str, str, str, float, float, int]] = []
    for pnum in group.swappable_pins:
        if pnum in locked:
            continue
        pad = pads_of_comp.get(pnum)
        if not pad:
            raise ValueError(f"PCB 缺少焊盘 {des}.{pnum}")
        net = pad["net"].strip()
        sch_pin = sch_comp.pins_by_number.get(pnum)
        if sch_pin is None or sch_pin.net != net:
            if sch_pin and re.fullmatch(r"\$[0-9]+N[0-9]+", sch_pin.net) and re.fullmatch(r"\$[0-9]+N[0-9]+", net):
                return skipped(f"{des}.{pnum} 的原理图和 PCB 自动网名不同（{sch_pin.net} / {net}），跳过该组几何优化。")
            raise ValueError(f"{des}.{pnum} 的原理图与 PCB 网络不一致或缺少引脚")
        reason = _hard_lock_reason(sch_pin) or alias_locks.get(pnum)
        if reason:
            return skipped(f"交换组包含 {des}.{pnum}（{reason}），已硬锁定。请修订 swappable_pins。")
        if not net:
            candidate_pins.append(pnum)
            continue
        nearest = _nearest_external_pad(des, pad, net, net_pads)
        if nearest is None:
            continue
        candidate_pins.append(pnum)
        dst_des, dst_pad = nearest
        signal_items.append(
            (
                pnum,
                net,
                dst_des,
                _pad_number(dst_pad),
                float(dst_pad["x"]),
                float(dst_pad["y"]),
                int(dst_pad.get("layer") or 1),
            )
        )

    if len(signal_items) < 2:
        return skipped("可交换引脚中有效外部连接不足 2 条，无需优化")

    # 收集该器件其余非交换普通信号焊盘作为背景参考飞线（避免优化后与邻近固定脚产生新交叉）
    candidate_set = set(candidate_pins)
    background_segments: list[FlylineSegment] = []
    for pnum, pad in sorted(pads_of_comp.items()):
        if pnum in candidate_set:
            continue
        net = str(pad.get("net") or "").strip()
        if not net or net in POWER_OR_GROUND_NETS:
            continue
        nearest = _nearest_external_pad(des, pad, net, net_pads)
        if nearest is None:
            continue
        dst_des, dst_pad = nearest
        background_segments.append(
            FlylineSegment(
                pin=pnum,
                net=net,
                src_x=float(pad["x"]),
                src_y=float(pad["y"]),
                src_layer=int(pad.get("layer") or 1),
                dst_designator=dst_des,
                dst_pin=_pad_number(dst_pad),
                dst_x=float(dst_pad["x"]),
                dst_y=float(dst_pad["y"]),
                dst_layer=int(dst_pad.get("layer") or 1),
            )
        )

    def build_segments(pin_assignment: tuple[str, ...]) -> list[FlylineSegment]:
        segs: list[FlylineSegment] = []
        for idx, (_, net, dst_des, dst_pin, dx, dy, dlayer) in enumerate(signal_items):
            assigned_pin = pin_assignment[idx]
            pad = pads_of_comp[assigned_pin]
            segs.append(
                FlylineSegment(
                    pin=assigned_pin,
                    net=net,
                    src_x=float(pad["x"]),
                    src_y=float(pad["y"]),
                    src_layer=int(pad.get("layer") or 1),
                    dst_designator=dst_des,
                    dst_pin=dst_pin,
                    dst_x=dx,
                    dst_y=dy,
                    dst_layer=dlayer,
                )
            )
        return segs

    initial_order = tuple(item[0] for item in signal_items)
    before_metrics = _compute_metrics(build_segments(initial_order), background_segments)
    best_order = initial_order
    best_metrics = before_metrics

    # 规则锁定的引脚继续参与原计量范围，但不作为移动信号或空闲目的地。
    available_pins = [pin for pin in candidate_pins if pin not in intent_locked]
    movable_indices = [i for i, pin in enumerate(initial_order) if pin not in intent_locked]
    if len(available_pins) <= 7:
        for perm in itertools.permutations(available_pins, len(movable_indices)):
            trial = list(initial_order)
            for i, pin in zip(movable_indices, perm):
                trial[i] = pin
            m = _compute_metrics(build_segments(tuple(trial)), background_segments)
            if _score_key(m) < _score_key(best_metrics):
                best_metrics = m
                best_order = tuple(trial)
    else:
        # 超过 7 个引脚时采用确定性 2-opt 贪心搜索
        current = list(initial_order)
        unused = [p for p in available_pins if p not in current]
        improved_step = True
        while improved_step:
            improved_step = False
            for k, i in enumerate(movable_indices):
                for j in movable_indices[k + 1:]:
                    trial = list(current)
                    trial[i], trial[j] = trial[j], trial[i]
                    m = _compute_metrics(build_segments(tuple(trial)), background_segments)
                    if _score_key(m) < _score_key(best_metrics):
                        best_metrics = m
                        best_order = tuple(trial)
                        current = trial
                        improved_step = True
                for u_idx, upin in enumerate(unused):
                    trial = list(current)
                    old_pin = trial[i]
                    trial[i] = upin
                    m = _compute_metrics(build_segments(tuple(trial)), background_segments)
                    if _score_key(m) < _score_key(best_metrics):
                        best_metrics = m
                        best_order = tuple(trial)
                        current = trial
                        unused[u_idx] = old_pin
                        improved_step = True

    improved = _score_key(best_metrics) < _score_key(before_metrics) and best_order != initial_order
    final_order = best_order if improved else initial_order
    final_metrics = best_metrics if improved else before_metrics

    assignments = [
        PinSwapAssignment(
            signal_net=item[1],
            target_pad=f"{item[2]}.{item[3]}",
            original_pin=item[0],
            suggested_pin=final_order[idx],
            changed=(item[0] != final_order[idx]),
        )
        for idx, item in enumerate(signal_items)
    ]

    return GroupOptimizationResult(
        group_id=group.id,
        designator=des,
        description=group.description,
        before=before_metrics,
        after=final_metrics,
        improved=improved,
        assignments=assignments,
    )


def _recheck_assignments(
    rules: PinEyeRuleSet, netlist: NetlistData, results: list[GroupOptimizationResult],
    bom: dict[str, BomEntry],
) -> None:
    """按物理脚模拟所有建议同时生效，复核前后规则，任何新增失败均阻止输出。"""
    changes: dict[str, dict[str, str]] = {}
    for group in results:
        if group.improved:
            mapping = changes.setdefault(group.designator, {})
            mapping.update({a.original_pin: "" for a in group.assignments})
            mapping.update({a.suggested_pin: a.signal_net for a in group.assignments})
    if not changes:
        return
    components = dict(netlist.components)
    for des, mapping in changes.items():
        comp = components[des]

        def rewire(pin: NetPin) -> NetPin:
            return replace(pin, net=mapping[pin.number]) if pin.number in mapping else pin

        components[des] = replace(
            comp,
            pins_by_number={k: rewire(pin) for k, pin in comp.pins_by_number.items()},
            pins_by_name={k: [rewire(pin) for pin in pins] for k, pins in comp.pins_by_name.items()},
        )
    nets: dict[str, list[NetPin]] = {}
    for comp in components.values():
        for pin in comp.pins_by_number.values():
            if pin.net:
                nets.setdefault(pin.net, []).append(pin)
    proposed = replace(netlist, components=components, nets=nets)

    def failures(data: NetlistData):
        return {f for f in run_checks(rules, data, bom).findings if f.status == "FAIL"}

    added = failures(proposed) - failures(netlist)
    if added:
        raise ValueError("换脚后出现新的规则冲突，已阻止建议 " + ", ".join(sorted({f.rule_id for f in added})))


def explore_pin_optimizations(
    rules: PinEyeRuleSet,
    netlist: NetlistData,
    pcb_layout_data: dict,
    bom_entries: dict[str, BomEntry] | None = None,
) -> PinOptimizationReport:
    """基于布局后 PCB 焊盘坐标与规则 PinMux 约束，执行只读引脚重映射优化探索。"""
    if not rules.pinmux_constraints:
        raise ValueError("缺少 pinmux_constraints 优化约束")
    validate_pcb_layout(pcb_layout_data)
    comp_pads, net_pads = _build_pad_index(pcb_layout_data)
    intent_locks = _intent_locked_pins(rules, netlist)
    results = [
        _optimize_single_group(group, netlist, comp_pads, net_pads, intent_locks[group.designator])
        for group in rules.pinmux_constraints
    ]
    _recheck_assignments(rules, netlist, results, bom_entries or {})
    return PinOptimizationReport(
        project_name=rules.project,
        pcb_name=str(pcb_layout_data.get("pcbName") or "PCB"),
        groups=results,
    )
