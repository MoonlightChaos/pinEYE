"""V2 模块：布局后受 PinMux/GPIO 约束的只读引脚连接优化探索。"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass

from pineye.models import NetlistData
from pineye.rules import PinEyeRuleSet, PinMuxGroup

POWER_OR_GROUND_NETS = {"GND", "AGND", "DGND", "VSS", "3V3", "P3V3", "5V", "VDD", "VCC", "VBUS", "VBAT"}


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


def _build_pad_index(pcb_layout: dict) -> tuple[dict[str, dict[str, dict]], dict[str, list[tuple[str, dict]]]]:
    comp_pads: dict[str, dict[str, dict]] = {}
    net_pads: dict[str, list[tuple[str, dict]]] = {}

    for comp in pcb_layout.get("components") or []:
        des = str(comp.get("designator") or "").strip()
        if not des:
            continue
        pad_map = comp_pads.setdefault(des, {})
        for pad in comp.get("pads") or []:
            pnum = str(pad.get("padNumber") or "").strip()
            net = str(pad.get("net") or "").strip()
            if pnum:
                pad_map[pnum] = pad
            if net:
                net_pads.setdefault(net, []).append((des, pad))

    return comp_pads, net_pads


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
        if des != src_des
    ]
    if not candidates:
        return None
    return min(
        candidates,
        key=lambda item: (
            math.hypot(float(item[1]["x"]) - sx, float(item[1]["y"]) - sy),
            item[0],
            str(item[1].get("padNumber") or ""),
        ),
    )


def _optimize_single_group(
    group: PinMuxGroup,
    netlist: NetlistData,
    comp_pads: dict[str, dict[str, dict]],
    net_pads: dict[str, list[tuple[str, dict]]],
) -> GroupOptimizationResult:
    des = group.designator
    pads_of_comp = comp_pads.get(des)
    if not pads_of_comp:
        raise ValueError(f"PCB 中缺少器件 {des}")
    sch_comp = netlist.components.get(des)
    if sch_comp is None:
        raise ValueError(f"原理图中缺少器件 {des}")

    locked = set(group.locked_pins)
    candidate_pins: list[str] = []
    for pnum in group.swappable_pins:
        if pnum in locked:
            continue
        pad = pads_of_comp.get(pnum)
        if not pad:
            raise ValueError(f"PCB 缺少焊盘 {des}.{pnum}")
        net = pad["net"].strip()
        sch_pin = sch_comp.pins_by_number.get(pnum)
        if sch_pin is None or sch_pin.net != net:
            raise ValueError(f"{des}.{pnum} 的原理图与 PCB 网络不一致或缺少引脚")
        if net in POWER_OR_GROUND_NETS:
            return GroupOptimizationResult(
                group_id=group.id,
                designator=des,
                description=group.description,
                before=LayoutMetrics(0, 0, 0.0, 0.0),
                after=LayoutMetrics(0, 0, 0.0, 0.0),
                improved=False,
                assignments=[],
                skipped_reason=f"焊盘 '{des}.{pnum}' 接入了电源/地网络 '{net}'，已硬锁定禁止交换",
            )
        if not net or any(other != des for other, _ in net_pads.get(net, [])):
            candidate_pins.append(pnum)

    # 为每个候选引脚建立信号需求（net + 目标外部焊盘）；未连接引脚作为空槽位保留
    signal_items: list[tuple[str, str, str, str, float, float, int]] = []
    # (original_pin, net, dst_des, dst_pin, dst_x, dst_y, dst_layer)
    for pnum in candidate_pins:
        pad = pads_of_comp[pnum]
        net = str(pad.get("net") or "").strip()
        if not net:
            continue
        nearest = _nearest_external_pad(des, pad, net, net_pads)
        if nearest is None:
            continue
        dst_des, dst_pad = nearest
        signal_items.append(
            (
                pnum,
                net,
                dst_des,
                str(dst_pad.get("padNumber") or ""),
                float(dst_pad["x"]),
                float(dst_pad["y"]),
                int(dst_pad.get("layer") or 1),
            )
        )

    if len(signal_items) < 2:
        return GroupOptimizationResult(
            group_id=group.id,
            designator=des,
            description=group.description,
            before=LayoutMetrics(0, 0, 0.0, 0.0),
            after=LayoutMetrics(0, 0, 0.0, 0.0),
            improved=False,
            assignments=[],
            skipped_reason="可交换引脚中有效外部连接不足 2 条，无需优化",
        )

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
                dst_pin=str(dst_pad.get("padNumber") or ""),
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

    if len(candidate_pins) <= 7 and len(signal_items) <= 7:
        for perm in itertools.permutations(candidate_pins, len(signal_items)):
            m = _compute_metrics(build_segments(perm), background_segments)
            if _score_key(m) < _score_key(best_metrics):
                best_metrics = m
                best_order = perm
    else:
        # 超过 7 个引脚时采用确定性 2-opt 贪心搜索
        current = list(initial_order)
        unused = [p for p in candidate_pins if p not in current]
        improved_step = True
        while improved_step:
            improved_step = False
            for i in range(len(current)):
                for j in range(i + 1, len(current)):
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


def explore_pin_optimizations(
    rules: PinEyeRuleSet,
    netlist: NetlistData,
    pcb_layout_data: dict,
) -> PinOptimizationReport:
    """基于布局后 PCB 焊盘坐标与规则 PinMux 约束，执行只读引脚重映射优化探索。"""
    if not rules.pinmux_constraints:
        raise ValueError("缺少 pinmux_constraints 优化约束")
    validate_pcb_layout(pcb_layout_data)
    comp_pads, net_pads = _build_pad_index(pcb_layout_data)
    results = [
        _optimize_single_group(group, netlist, comp_pads, net_pads)
        for group in rules.pinmux_constraints
    ]
    return PinOptimizationReport(
        project_name=rules.project,
        pcb_name=str(pcb_layout_data.get("pcbName") or "PCB"),
        groups=results,
    )
