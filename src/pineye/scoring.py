"""确定性红黄绿灯评分模型与四阶段综合评审流程（原理图 / 布局后 / 投板签核）。"""

from __future__ import annotations

from dataclasses import dataclass, replace
import json
from typing import Any, Literal

from pineye.checker import run_checks
from pineye.consistency import review_consistency
from pineye.intent import rule_coverage
from pineye.heuristics import (
    ReviewFinding,
    make_finding_key,
    run_placement_heuristics,
    run_schematic_heuristics,
)
from pineye.models import BomEntry, NetlistData
from pineye.optimizer import PinOptimizationReport, explore_pin_optimizations
from pineye.rules import PinEyeRuleSet

TrafficLight = Literal["GREEN", "YELLOW", "RED"]
SignoffVerdict = Literal["GO", "CONDITIONAL_GO", "NO_GO"]


@dataclass(frozen=True)
class ScoreSummary:
    """红黄绿灯与 0~100 确定性评分摘要。"""

    score: int
    light: TrafficLight
    error_count: int
    warning_count: int
    ignored_count: int


@dataclass(frozen=True)
class StageReviewResult:
    """阶段评审统一返回结构（原理图确认 / 布局后中期确认 / 投板前签核）。"""

    stage: Literal["schematic", "placement", "signoff", "enet"]
    project_name: str
    summary: ScoreSummary
    findings: list[ReviewFinding]
    optimization: PinOptimizationReport | None = None
    verdict: SignoffVerdict | None = None
    verdict_reason: str = ""
    ai_summary: str = ""
    coverage: dict | None = None
    evidence: dict | None = None
    dimensions: dict | None = None


def apply_ignores_and_score(
    raw_findings: list[ReviewFinding],
    ignores: dict[str, dict[str, Any]] | None = None,
) -> tuple[list[ReviewFinding], ScoreSummary]:
    """应用人工忽略记录（仅限 warning）并计算确定性 0~100 评分与红黄绿灯。"""
    ignore_map = ignores or {}
    processed: list[ReviewFinding] = []
    errors = 0
    active_warnings = 0
    ignored_warnings = 0

    for item in raw_findings:
        if item.severity == "warning" and item.ignorable and item.finding_key in ignore_map:
            reason = str(ignore_map[item.finding_key].get("reason") or "已人工确认忽略")
            processed.append(replace(item, ignored=True, hint=f"{item.hint}（已忽略：{reason}）".strip("（）")))
            ignored_warnings += 1
        else:
            processed.append(item)
            if item.severity == "error":
                errors += 1
            else:
                active_warnings += 1

    score = max(0, 100 - errors * 20 - active_warnings * 5)
    if errors > 0:
        light: TrafficLight = "RED"
    elif active_warnings > 0:
        light = "YELLOW"
    else:
        light = "GREEN"

    return processed, ScoreSummary(
        score=score,
        light=light,
        error_count=errors,
        warning_count=active_warnings,
        ignored_count=ignored_warnings,
    )


def _convert_rule_findings(
    rules: PinEyeRuleSet,
    netlist: NetlistData,
    bom_entries: dict[str, BomEntry],
) -> list[ReviewFinding]:
    report = run_checks(rules, netlist, bom_entries)
    items: list[ReviewFinding] = []
    for f in report.findings:
        if f.status != "FAIL":
            continue
        items.append(
            ReviewFinding(
                finding_key=make_finding_key(f.rule_id, f.designator, f.pin, f.actual),
                rule_id=f.rule_id,
                title=f.rule_name,
                stage="schematic",
                source="rule",
                severity=f.severity,
                designator=f.designator,
                pin=f.pin,
                expected=f.expected,
                actual=f.actual,
                hint=f.hint,
                ignorable=(f.severity == "warning"),
            )
        )
    return items


def _convert_sch_drc(sch_drc: list[Any] | None, project: str = "") -> list[ReviewFinding]:
    if sch_drc is None:
        return []
    if not isinstance(sch_drc, list):
        raise ValueError("SCH DRC 需要详细检查结果数组")
    items: list[ReviewFinding] = []
    for idx, err in enumerate(sch_drc):
        refs = []
        locations = []
        if isinstance(err, str):
            msg = err
            sev = "error"
            code = f"sch_drc_{idx}"
        elif isinstance(err, dict):
            raw_type = str(err.get("type") or err.get("errorType") or "error").lower()
            sev = "warning" if "warn" in raw_type else "error"
            primitives = err.get("primitives")
            if isinstance(primitives, list):
                refs = sorted({str(item["name"]).split("(")[0].strip() for item in primitives
                               if isinstance(item, dict) and item.get("name")})
                for obj in primitives:
                    if not isinstance(obj, dict):
                        continue
                    # 页、图元 ID 和位号一起参与指纹；数组重排不影响人工确认。
                    loc = {key: obj[key] for key in ("sheet", "primitiveId", "name", "pin", "pinNumber")
                           if obj.get(key) is not None and obj.get(key) != ""}
                    if any(k in loc for k in ("primitiveId", "name")):
                        locations.append(json.dumps(loc, sort_keys=True, ensure_ascii=False))
            code = str(err.get("rule") or err.get("code") or f"sch_drc_{idx}")
            msg = str(err.get("message") or err.get("msg") or err.get("errorMessage") or err.get("description") or
                      (f"{code} · {', '.join(refs)}" if refs else json.dumps(err, sort_keys=True, ensure_ascii=False)))
        else:
            raise ValueError("DRC 违规条目格式错误")
        items.append(
            ReviewFinding(
                finding_key=make_finding_key(code, project, "SCH_DRC",
                                             json.dumps([msg, sorted(locations)], ensure_ascii=False)),
                rule_id=code,
                title="嘉立创 EDA 原理图 ERC/DRC 告警",
                stage="schematic",
                source="drc",
                severity=sev,
                designator=", ".join(refs) or "SCH",
                pin="-",
                expected="通过原理图电气规则检查",
                actual=msg,
                hint="来自官方 SCH_Drc 检查结果。",
                ignorable=(sev == "warning" and bool(locations)),
            )
        )
    return items


def _convert_pcb_drc(pcb_drc: dict[str, Any] | list[Any] | None) -> list[ReviewFinding]:
    if pcb_drc is None:
        return []
    raw_list = pcb_drc
    if isinstance(pcb_drc, dict):
        raw_list = pcb_drc.get("violations", pcb_drc.get("errors"))
    if not isinstance(raw_list, list):
        raise ValueError("PCB DRC 缺少有效的违规明细数组")

    if isinstance(pcb_drc, dict):
        # IPCB_DrcResult 提供状态和计数；旧版快照可以只含明细。
        state = pcb_drc.get("state")
        if "state" in pcb_drc and state not in ("passed", "failed"):
            raise ValueError(f"PCB DRC 未提供已完成的检查结果，state={state!r}")
        for key in ("failedItems", "totalCount"):
            if key in pcb_drc and (type(pcb_drc[key]) is not int or pcb_drc[key] < 0):
                raise ValueError(f"PCB DRC {key} 必须为非负整数")
        if pcb_drc.get("failedItems", 0) > 0:
            raise ValueError(f"PCB DRC 有 {pcb_drc['failedItems']} 项检查执行失败，请重新导出完整结果")
        if "totalCount" in pcb_drc and pcb_drc["totalCount"] != len(raw_list):
            raise ValueError("PCB DRC totalCount 与违规明细数量不一致")
        if "passed" in pcb_drc and type(pcb_drc["passed"]) is not bool:
            raise ValueError("PCB DRC passed 必须为布尔值")
        if not raw_list and (state == "failed" or pcb_drc.get("passed") is False):
            raw_list = ["PCB DRC 未通过，客户端没有返回违规明细"]

    items: list[ReviewFinding] = []
    for idx, v in enumerate(raw_list):
        if isinstance(v, str):
            msg, rule = v, f"pcb_drc_{idx}"
        elif isinstance(v, dict):
            msg = str(v.get("explanation") or v.get("message") or v.get("description") or v.get("name") or v)
            rule = str(v.get("ruleName") or v.get("type") or f"pcb_drc_{idx}")
        else:
            raise ValueError("DRC 违规条目格式错误")
        items.append(
            ReviewFinding(
                finding_key=make_finding_key(rule, "PCB_DRC", "-", msg),
                rule_id=rule,
                title="嘉立创 EDA PCB DRC 违规",
                stage="signoff",
                source="drc",
                severity="error",
                designator="PCB",
                pin="-",
                expected="通过 PCB 设计规则检查（间距/未连飞线/线宽）",
                actual=msg,
                hint="来自官方 PCB_Drc 检查结果，投板前必须修复。",
                ignorable=False,
            )
        )
    return items


def validate_drc_results(sch_drc: list[Any], pcb_drc: dict[str, Any] | list[Any]) -> None:
    """验证一次双端 DRC 导出的完整性；有效的违规明细也应保留供签核处理。"""
    if sch_drc is None or pcb_drc is None:
        raise ValueError("DRC 导出需要同时提供 SCH 和 PCB 的详细结果")
    _convert_sch_drc(sch_drc)
    _convert_pcb_drc(pcb_drc)


def review_schematic(
    netlist: NetlistData,
    bom_entries: dict[str, BomEntry],
    rules: PinEyeRuleSet | None = None,
    ignores: dict[str, dict[str, Any]] | None = None,
    sch_drc: list[Any] | None = None,
) -> StageReviewResult:
    """按钮 1：原理图确认（规则校验 + 通用启发式 + 可选 SCH DRC + 红黄绿灯评分）。"""
    raw: list[ReviewFinding] = []
    if rules is not None:
        raw.extend(_convert_rule_findings(rules, netlist, bom_entries))
    raw.extend(run_schematic_heuristics(netlist, bom_entries))
    raw.extend(_convert_sch_drc(sch_drc, netlist.project_id))

    findings, summary = apply_ignores_and_score(raw, ignores)
    proj = rules.project if rules else (netlist.project_id or "SchematicProject")
    return StageReviewResult(
        stage="schematic",
        coverage=rule_coverage(netlist, bom_entries, rules),
        project_name=proj,
        summary=summary,
        findings=findings,
    )


def review_placement(
    netlist: NetlistData,
    pcb_layout: dict[str, Any],
    rules: PinEyeRuleSet | None = None,
    ignores: dict[str, dict[str, Any]] | None = None,
) -> StageReviewResult:
    """按钮 2：布局后中期确认（几何布局合理性 + PinMux 飞线优化评估 + 评分红绿灯）。"""
    raw = run_placement_heuristics(netlist, pcb_layout)
    consistency = review_consistency(netlist, None, pcb_layout)
    raw.extend(consistency)
    opt_report: PinOptimizationReport | None = None
    if rules and rules.pinmux_constraints and not any(f.severity == "error" for f in consistency):
        opt_report = explore_pin_optimizations(rules, netlist, pcb_layout)
        for grp in opt_report.groups:
            if grp.improved:
                saved_cross = grp.before.crossings - grp.after.crossings
                actual = (
                    f"可交换组 {grp.designator}[{grp.group_id}] 飞线交叉 {grp.before.crossings} -> {grp.after.crossings}"
                    f"（可减少 {saved_cross} 处打结）"
                )
                raw.append(
                    ReviewFinding(
                        finding_key=make_finding_key("pin_swap_opt", grp.designator, grp.group_id, str(grp.after.crossings)),
                        rule_id="placement_pin_swap_available",
                        title="检测到可减少飞线交叉的引脚优化空间",
                        stage="placement",
                        source="layout",
                        severity="warning",
                        designator=grp.designator,
                        pin=",".join(a.original_pin for a in grp.assignments if a.changed) or "-",
                        expected="尽量减少飞线交叉与绕线打结",
                        actual=actual,
                        hint="可参考下方引脚优化建议表调整连线与固件 PinMux，或确认维持现状后忽略。",
                        ignorable=True,
                    )
                )

    findings, summary = apply_ignores_and_score(raw, ignores)
    proj = rules.project if rules else str(pcb_layout.get("pcbName") or "PCBProject")
    return StageReviewResult(
        stage="placement",
        coverage=rule_coverage(netlist, None, rules),
        project_name=proj,
        summary=summary,
        findings=findings,
        optimization=opt_report,
    )


def pre_fab_signoff(
    netlist: NetlistData,
    bom_entries: dict[str, BomEntry],
    pcb_layout: dict[str, Any] | None = None,
    rules: PinEyeRuleSet | None = None,
    ignores: dict[str, dict[str, Any]] | None = None,
    sch_drc: list[Any] | None = None,
    pcb_drc: dict[str, Any] | list[Any] | None = None,
    extra_findings: list[ReviewFinding] | None = None,
) -> StageReviewResult:
    """按钮 3：投板前综合确认（汇总原理图 + 布局 + BOM 完整性 + DRC 并给出是否可投板建议）。"""
    raw: list[ReviewFinding] = list(extra_findings or [])
    if rules is not None:
        raw.extend(_convert_rule_findings(rules, netlist, bom_entries))
    raw.extend(run_schematic_heuristics(netlist, bom_entries))
    sch_findings = _convert_sch_drc(sch_drc, netlist.project_id)
    raw.extend(sch_findings)

    if not bom_entries:
        raise ValueError("投板签核需要包含器件明细的 BOM")
    opt_report: PinOptimizationReport | None = None
    if pcb_layout is not None:
        raw.extend(run_placement_heuristics(netlist, pcb_layout))
    raw.extend(review_consistency(netlist, bom_entries, pcb_layout))
    if pcb_layout and rules and rules.pinmux_constraints and not any(f.severity == "error" for f in raw):
        opt_report = explore_pin_optimizations(rules, netlist, pcb_layout, bom_entries)

    for label, evidence in (("PCB 布局", pcb_layout), ("SCH DRC", sch_drc), ("PCB DRC", pcb_drc)):
        if evidence is None:
            raw.append(ReviewFinding(
                finding_key=make_finding_key("signoff_missing", label, "-", "missing"),
                rule_id="signoff_missing_evidence", title=f"缺少{label}结果", stage="signoff",
                source="rule", severity="warning", designator=label, pin="-",
                expected="提供本版工程的检查结果", actual="未提供",
                hint="补齐本次签核数据后重新运行。", ignorable=False,
            ))

    pcb_findings = _convert_pcb_drc(pcb_drc)
    raw.extend(pcb_findings)

    # BOM 下单完整性：已加入 BOM 的器件不可缺少封装，缺少 MPN/立创编号给黄灯
    for des, bom in sorted(bom_entries.items()):
        if bom.populate is False:
            continue
        if not bom.footprint:
            raw.append(
                ReviewFinding(
                    finding_key=make_finding_key("bom_no_fp", des, "-", "empty_footprint"),
                    rule_id="signoff_bom_missing_footprint",
                    title="BOM 贴片器件缺少封装信息",
                    stage="signoff",
                    source="rule",
                    severity="error",
                    designator=des,
                    pin="-",
                    expected="非空 PCB 封装名",
                    actual="Footprint 为空",
                    hint="SMT 下单前必须补全器件封装。",
                    ignorable=False,
                )
            )
        if not bom.manufacturer_part and not bom.supplier_part:
            raw.append(
                ReviewFinding(
                    finding_key=make_finding_key("bom_no_part", des, "-", "empty_part"),
                    rule_id="signoff_bom_missing_part",
                    title="BOM 器件缺少原厂型号与立创编号",
                    stage="signoff",
                    source="heuristic",
                    severity="warning",
                    designator=des,
                    pin="-",
                    expected="包含 Manufacturer Part 或立创编号 (Cxxxxx)",
                    actual="型号与立创编号均为空",
                    hint="若为无需贴片的测试座/排针或手动采购件，可确认忽略。",
                    ignorable=True,
                )
            )

    coverage = rule_coverage(netlist, bom_entries, rules)
    rule_count = sum(len(group) for group in (rules.connections, rules.isolated_nets, rules.bom_rules,
                                               rules.power_domains, rules.io_levels)) if rules else 0
    if not rule_count:
        raw.append(ReviewFinding(
            finding_key=make_finding_key("signoff_no_intent_rules", "规则", "-", "missing"),
            rule_id="signoff_no_intent_rules", title="缺少可执行的设计意图规则", stage="signoff",
            source="rule", severity="warning", designator="规则", pin="-",
            expected="提供经审核的连接、隔离、物料、供电或 IO 规则", actual="本次执行 0 条设计意图规则",
            hint="补充本版关键接口和器件的约束后重新签核。", ignorable=False,
        ))
    findings, summary = apply_ignores_and_score(raw, ignores)
    health_items = [item for item in findings if not (
        item.stage == "signoff" and (
            (item.source == "rule" and item.rule_id in {"signoff_missing_evidence", "signoff_no_intent_rules"})
            or (item.source == "hardware" and item.rule_id in {
                "fast_route_evidence", "pair_route_evidence", "decoupling_geometry_missing", "decoupling_return_review"
            })
        )
    )]
    health_errors = sum(item.severity == "error" for item in health_items)
    health_warnings = sum(item.severity == "warning" and not item.ignored for item in health_items)
    inputs = {"netlist": True, "bom": bool(bom_entries), "pcb": pcb_layout is not None,
              "schDrc": sch_drc is not None, "pcbDrc": pcb_drc is not None}
    present = sum(inputs.values())
    dimensions = {
        "health": {"score": max(0, 100 - 20 * health_errors - 5 * health_warnings),
                   "errors": health_errors, "warnings": health_warnings},
        "coverage": {"ruleCount": rule_count, **coverage},
        "evidence": {"present": present, "total": len(inputs), "percent": 100 * present / len(inputs),
                     "missing": [source for source, available in inputs.items() if not available]},
    }

    if summary.light == "RED":
        verdict: SignoffVerdict = "NO_GO"
        reason = f"存在 {summary.error_count} 项红灯阻断问题，强烈建议修复后再投板。"
    elif summary.light == "YELLOW":
        verdict = "CONDITIONAL_GO"
        reason = f"有 {summary.warning_count} 项黄灯，请在投板前逐项复核。"
    else:
        verdict = "GO"
        reason = "已提供的规则和证据未发现未处理问题。投板前请复核覆盖范围及实际设计要求。"

    proj = rules.project if rules else (netlist.project_id or "Project")
    return StageReviewResult(
        stage="signoff",
        coverage=coverage, dimensions=dimensions,
        evidence={"bom": bool(bom_entries), "pcb": pcb_layout is not None,
                  "schDrc": sch_drc is not None, "pcbDrc": pcb_drc is not None,
                  "schDrcCount": len(sch_findings) if sch_drc is not None else None,
                  "pcbDrcCount": len(pcb_findings) if pcb_drc is not None else None},
        project_name=proj,
        summary=summary,
        findings=findings,
        optimization=opt_report,
        verdict=verdict,
        verdict_reason=reason,
    )
