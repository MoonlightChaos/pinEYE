"""按钮 4：BOM 成本与 SMT 工艺优化分析（基础库覆盖率、扩展库提醒、同值多料号归一）。"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass

from pineye.models import BomEntry, NetlistData

PASSIVE_DES_RE = re.compile(r"^(?:R|C|D|LED|L)\d+$", re.IGNORECASE)


@dataclass(frozen=True)
class CostOpportunity:
    """单条确定性成本/SMT 工艺优化建议。"""

    category: str  # "extended_part" | "duplicate_value" | "missing_lcsc"
    severity: str
    designators: list[str]
    current_part: str
    footprint: str
    detail: str
    suggestion: str


@dataclass(frozen=True)
class CostOptimizationReport:
    """BOM 成本与工艺优化总览。"""

    project_name: str
    total_bom_lines: int
    basic_part_lines: int
    extended_part_lines: int
    unknown_class_lines: int
    opportunities: list[CostOpportunity]
    ai_advice: str = ""


def analyze_bom_cost(
    netlist: NetlistData,
    bom_entries: dict[str, BomEntry],
    project_name: str = "",
) -> CostOptimizationReport:
    """分析 BOM 的立创基础库覆盖率、扩展库换料费隐患及同参数多料号归一机会。"""
    # 按 (supplier_part, mpn, footprint, value_or_comment) 聚合成 BOM 行，避免单颗电阻拆散统计
    grouped_rows: dict[tuple[str, str, str, str], list[str]] = defaultdict(list)
    part_classes: dict[str, str] = {}
    for des, bom in sorted(bom_entries.items()):
        if bom.populate is False:
            continue
        comp = netlist.components.get(des)
        if comp and comp.jlcpcb_part_class:
            identifiers = [(comp.supplier_part, bom.supplier_part), (comp.manufacturer_part, bom.manufacturer_part)]
            comparable = [(old, current) for old, current in identifiers if old and current]
            if comparable and all(old == current for old, current in comparable):
                part_classes[des] = comp.jlcpcb_part_class
        key = (
            bom.supplier_part,
            bom.manufacturer_part,
            bom.footprint,
            bom.value or bom.comment,
        )
        grouped_rows[key].append(des)

    opportunities: list[CostOpportunity] = []
    # 1. 检测标称值相同、料号不同的物料组合（如 CUBE 里 100nF 0402/0603 用了 3 个料号）
    by_value_family: dict[tuple[str, str], list[tuple[tuple[str, str, str, str], list[str]]]] = defaultdict(list)
    for key, des_list in sorted(grouped_rows.items()):
        sp, mpn, fp, val = key
        if not val:
            continue
        # 只针对阻容感等无源通用器件检查同值多料号归一
        if all(PASSIVE_DES_RE.match(d) for d in des_list):
            prefix = re.match(r"^[A-Za-z]+", des_list[0]).group(0).upper()
            # SI 的 m 和 M 相差九个数量级；仅对常用小电容单位进行无歧义归一。
            value_key = val.strip()
            if prefix == "C" and re.fullmatch(r"[0-9.]+\s*[pnu]f", value_key, re.IGNORECASE):
                value_key = value_key.upper()
            by_value_family[(prefix, value_key)].append((key, des_list))

    for (prefix, val), variants in sorted(by_value_family.items()):
        distinct_parts = {(k[0], k[1]) for k, _ in variants if k[0] or k[1]}
        if len(distinct_parts) > 1:
            all_des = [d for _, ds in variants for d in ds]
            variant_desc = "；".join(
                f"{k[1] or k[0]}({k[0] or '无C号'}, {k[2]}, {len(ds)}颗)" for k, ds in variants
            )
            opportunities.append(
                CostOpportunity(
                    category="duplicate_value",
                    severity="warning",
                    designators=sorted(all_des),
                    current_part=", ".join(sorted(k[1] or k[0] for k, _ in variants)),
                    footprint=", ".join(sorted({k[2] for k, _ in variants if k[2]})),
                    detail=f"同类器件 {prefix} 参数 '{val}' 分散使用了 {len(distinct_parts)} 种不同料号：{variant_desc}",
                    suggestion="逐项比对封装、额定电压/电流、功率、精度及温度特性，规格和布局均兼容后再评估统一料号。",
                )
            )

    # 2. 检查缺少立创编号的贴片器件
    for key, des_list in sorted(grouped_rows.items()):
        sp, mpn, fp, val = key
        if not sp:
            opportunities.append(
                CostOpportunity(
                    category="missing_lcsc",
                    severity="warning",
                    designators=sorted(des_list),
                    current_part=mpn or val or "<未命名>",
                    footprint=fp or "<空>",
                    detail=f"共 {len(des_list)} 颗器件未关联立创商城编号 (Supplier Part)",
                    suggestion="补充立创编号以便 SMT 核价并优先匹配基础库（Basic Part）。",
                )
            )

    base_report = CostOptimizationReport(
        project_name=project_name or netlist.project_id or "Project",
        total_bom_lines=len(grouped_rows),
        basic_part_lines=0,
        extended_part_lines=0,
        unknown_class_lines=len(grouped_rows),
        opportunities=opportunities,
    )
    return enrich_cost_with_part_classes(base_report, bom_entries, part_classes)


def enrich_cost_with_part_classes(
    report: CostOptimizationReport,
    bom_entries: dict[str, BomEntry],
    part_classes_by_designator: dict[str, str],
) -> CostOptimizationReport:
    """结合原理图网表属性中的 `JLCPCB Part Class`（Basic/Extended）识别 SMT 换料费优化项。"""
    grouped: dict[tuple[str, str, str, str], list[str]] = defaultdict(list)
    for des, bom in sorted(bom_entries.items()):
        if bom.populate is False:
            continue
        grouped[(bom.supplier_part, bom.manufacturer_part, bom.footprint, bom.value or bom.comment)].append(des)

    basic = 0
    ext = 0
    unknown = 0
    extra_opps: list[CostOpportunity] = list(report.opportunities)

    for (sp, mpn, fp, val), des_list in sorted(grouped.items()):
        classes = {
            part_classes_by_designator[d].strip().casefold()
            for d in des_list if part_classes_by_designator.get(d)
        }
        if classes and classes <= {"basic", "basic part"}:
            basic += 1
        elif classes and classes <= {"extended", "extended part"}:
            ext += 1
            if all(PASSIVE_DES_RE.match(d) for d in des_list):
                extra_opps.append(
                    CostOpportunity(
                        category="extended_part",
                        severity="warning",
                        designators=sorted(des_list),
                        current_part=f"{mpn} ({sp})" if sp else mpn,
                        footprint=fp,
                        detail=f"通用无源器件当前为扩展库 (Extended Part)，SMT 报价可能涉及额外换料费（共 {len(des_list)} 颗，参数 {val}）",
                        suggestion="可检索同规格基础库候选，并以本次 SMT 报价确认费用。",
                    )
                )
        else:
            unknown += 1

    return CostOptimizationReport(
        project_name=report.project_name,
        total_bom_lines=report.total_bom_lines,
        basic_part_lines=basic,
        extended_part_lines=ext,
        unknown_class_lines=unknown,
        opportunities=extra_opps,
        ai_advice=report.ai_advice,
    )
