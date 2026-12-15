"""确定性 Markdown 报告与结构化 JSON 序列化器。"""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from pineye.cost import CostOptimizationReport
from pineye.models import CheckFinding, CheckReport
from pineye.optimizer import PinOptimizationReport
from pineye.scoring import StageReviewResult

CATEGORY_LABELS = {
    "connection": "引脚连接",
    "isolated_net": "网络隔离",
    "bom": "BOM 用料",
    "power": "电源域",
    "io_level": "IO 电平",
}

STAGE_TITLES = {
    "schematic": "原理图确认报告",
    "placement": "布局后中期确认报告",
    "signoff": "投板前综合签核报告",
    "enet": "原理图与 PCB 网表核对（仅器件、封装及连接）",
}

LIGHT_LABELS = {
    "GREEN": "🟢 绿灯 (PASS)",
    "YELLOW": "🟡 黄灯 (需确认/可优化)",
    "RED": "🔴 红灯 (阻断错误)",
}


def _esc(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ").strip()


def _render_table(findings: list[CheckFinding]) -> list[str]:
    lines = [
        "| 状态 | 类别 | 规则名称 | 位号 | 引脚 | 预期值 | 实际值 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for f in findings:
        badge = "FAIL" if f.status == "FAIL" else "PASS"
        if f.status == "FAIL" and f.severity == "warning":
            badge = "WARN"
        cat = CATEGORY_LABELS.get(f.category, f.category)
        lines.append(
            f"| {badge} | {cat} | {_esc(f.rule_name)} | `{_esc(f.designator)}` "
            f"| `{_esc(f.pin)}` | {_esc(f.expected)} | {_esc(f.actual)} |"
        )
    return lines


def render_coverage(coverage: dict) -> str:
    lines = ["## 设计规则覆盖范围", "", "| 对象 | 规则涉及 / 总数 | 覆盖率 |", "| --- | ---: | ---: |"]
    for key, label in (("pins", "物理引脚"), ("nets", "网络"), ("bom", "BOM 位号")):
        metric = coverage[key]
        if metric is not None:
            lines.append(f"| {label} | {metric['covered']} / {metric['total']} | {metric['percent']:g}% |")
    nets = coverage["uncovered_interfaces"]
    if nets:
        lines.extend(["", "按名称识别、尚未声明规则的接口网络包括 " + "、".join(_esc(n) for n in nets) + "。"])
    lines.extend(["", "覆盖率统计显式规则涉及的对象。网络中任一端点被引用即计入。", ""])
    return "\n".join(lines)


def render_markdown_report(report: CheckReport, coverage: dict | None = None) -> str:
    """将 V1 规则校验结果渲染为内容完全确定（无随机字段/时间戳）的 Markdown 报告。"""
    lines: list[str] = [
        "# 全视之眼（PinEye）原理图与 BOM 复核报告",
        "",
        f"- **工程名称**：{report.project_name}",
        f"- **规则版本**：v{report.rule_version}",
        f"- **最终状态**：**{report.overall_status}**",
        f"- **检查统计**：总计 {report.total} 项 | 通过 {report.passed} 项 | 失败 {report.failed} 项 | 警告 {report.warnings} 项",
        "",
    ]

    if coverage:
        lines.append(render_coverage(coverage))
    failed_items = [f for f in report.findings if f.status == "FAIL"]
    if failed_items:
        lines.extend(
            [
                "## 异常与失败明细",
                "",
                *_render_table(failed_items),
                "",
                "### 定位与修改建议",
                "",
            ]
        )
        for idx, item in enumerate(failed_items, start=1):
            lines.append(
                f"{idx}. **[{item.rule_id}] {item.rule_name}**（位号 `{item.designator}`，引脚 `{item.pin}`）"
            )
            lines.append(f"   - **预期**：{item.expected}")
            lines.append(f"   - **实际**：{item.actual}")
            if item.hint:
                lines.append(f"   - **建议**：{item.hint}")
        lines.append("")

    lines.extend(
        [
            "## 全部检查项汇总",
            "",
            *_render_table(report.findings),
            "",
        ]
    )
    return "\n".join(lines)


def _optimization_lines(opt_report: PinOptimizationReport) -> list[str]:
    lines: list[str] = []
    for grp in opt_report.groups:
        lines.append(f"### 优化组 `[{grp.group_id}]` — {grp.designator}（{grp.description}）")
        lines.append("")
        if grp.skipped_reason:
            lines.append(f"- **状态**：跳过（{grp.skipped_reason}）")
            lines.append("")
            continue

        status_text = "发现更优引脚分配方案" if grp.improved else "当前引脚分配已为该组局部最优"
        lines.extend(
            [
                f"- **评估结论**：**{status_text}**",
                "",
                "| 指标 | 优化前（当前布局） | 优化后（建议方案） | 变化 |",
                "| --- | --- | --- | --- |",
                f"| 飞线交叉数（打结估计） | {grp.before.crossings} | {grp.after.crossings} | {grp.after.crossings - grp.before.crossings:+d} |",
                f"| 跨层焊盘对数（换层风险） | {grp.before.layer_mismatches} | {grp.after.layer_mismatches} | {grp.after.layer_mismatches - grp.before.layer_mismatches:+d} |",
                f"| 欧氏飞线总长 (mil) | {grp.before.total_euclidean_mil:.2f} | {grp.after.total_euclidean_mil:.2f} | {grp.after.total_euclidean_mil - grp.before.total_euclidean_mil:+.2f} |",
                f"| 曼哈顿总长 (mil) | {grp.before.total_manhattan_mil:.2f} | {grp.after.total_manhattan_mil:.2f} | {grp.after.total_manhattan_mil - grp.before.total_manhattan_mil:+.2f} |",
                "",
                "| 信号网络 | 目标外部焊盘 | 当前引脚 | 建议引脚 | 是否调整 |",
                "| --- | --- | --- | --- | --- |",
            ]
        )
        for a in grp.assignments:
            flag = "建议交换" if a.changed else "保持"
            lines.append(
                f"| `{_esc(a.signal_net)}` | `{_esc(a.target_pad)}` | `{grp.designator}.{_esc(a.original_pin)}` | `{grp.designator}.{_esc(a.suggested_pin)}` | {flag} |"
            )
        lines.append("")
    return lines


def render_optimization_markdown(opt_report: PinOptimizationReport) -> str:
    """渲染布局后受 PinMux 约束的只读引脚优化建议报告。"""
    lines: list[str] = [
        "# 全视之眼（PinEye）布局后引脚连接优化探索报告（只读建议）",
        "",
        f"- **工程名称**：{opt_report.project_name}",
        f"- **PCB 文档**：{opt_report.pcb_name}",
        "- **安全提示**：本工具仅基于布局后焊盘坐标与 `pinmux_constraints` 给出优化建议，**不会自动修改原理图或 PCB**；若采纳建议，请同步更新原理图连线与固件 GPIO/PinMux 配置。",
        "",
    ]
    if not opt_report.groups:
        lines.append("当前规则文件中未配置 `pinmux_constraints`，暂无可探索的可交换引脚组。")
        lines.append("")
        return "\n".join(lines)
    lines.extend(_optimization_lines(opt_report))
    return "\n".join(lines)


def render_stage_review_markdown(review: StageReviewResult) -> str:
    """渲染原理图确认 / 布局中期确认 / 投板前综合签核报告（含评分与红黄绿灯）。"""
    title = STAGE_TITLES.get(review.stage, "工程复核报告")
    light_str = LIGHT_LABELS.get(review.summary.light, review.summary.light)
    score_label = "综合评分（含签核缺项）" if review.dimensions else "质量评分"
    lines: list[str] = [
        f"# 全视之眼（PinEye）{title}",
        "",
        f"- **工程名称**：{review.project_name}",
        f"- **综合状态**：**{light_str}**",
        f"- **{score_label}**：**{review.summary.score} / 100**",
        f"- **问题统计**：红灯错误 {review.summary.error_count} 项 | 未忽略黄灯 {review.summary.warning_count} 项 | 已人工忽略 {review.summary.ignored_count} 项",
    ]
    if review.verdict:
        lines.append(f"- **投板结论**：**{review.verdict}** — {review.verdict_reason}")
    lines.append("")
    if review.dimensions:
        health = review.dimensions["health"]
        coverage = review.dimensions["coverage"]
        evidence = review.dimensions["evidence"]
        lines.extend([
            "## 签核的三个维度", "",
            f"- **设计健康度** {health['score']}/100。当前有 {health['errors']} 项错误和 {health['warnings']} 项待确认警告。",
            f"- **规则覆盖** {coverage['ruleCount']} 条显式规则，涉及 {coverage['pins']['covered']}/{coverage['pins']['total']} 个物理脚。",
            f"- **证据完整度** {evidence['present']}/{evidence['total']}（{evidence['percent']:g}%）。", "",
        ])

    if review.evidence:
        checks = (("bom", "BOM"), ("pcb", "PCB 布局"), ("schDrc", "SCH DRC"), ("pcbDrc", "PCB DRC"))
        lines.append("已取得 " + "、".join(label for key, label in checks if review.evidence.get(key)) + "。")
        for key, label in (("schDrcCount", "原理图"), ("pcbDrcCount", "PCB")):
            count = review.evidence.get(key)
            lines.append(f"{label} DRC " + (f"报告 {count} 项问题。" if count is not None else "未提供。"))
        if review.evidence.get("snapshot"):
            lines.append(f"快照来源为 {review.evidence['snapshot']}。")
        lines.append("")
    if review.coverage:
        lines.append(render_coverage(review.coverage))
    active = [f for f in review.findings if not f.ignored]
    ignored = [f for f in review.findings if f.ignored]

    if active:
        lines.extend(
            [
                "## 待处理问题明细",
                "",
                "| 灯号 | Key | 问题标题 | 位号 | 引脚 | 预期 | 实际 |",
                "| --- | --- | --- | --- | --- | --- | --- |",
            ]
        )
        for item in active:
            badge = "🔴 红灯" if item.severity == "error" else "🟡 黄灯"
            lines.append(
                f"| {badge} | `{item.finding_key}` | {_esc(item.title)} | `{_esc(item.designator)}` "
                f"| `{_esc(item.pin)}` | {_esc(item.expected)} | {_esc(item.actual)} |"
            )
        lines.append("")

    if ignored:
        lines.extend(
            [
                "## 已人工确认忽略项",
                "",
                "| Key | 问题标题 | 位号 | 说明 |",
                "| --- | --- | --- | --- |",
            ]
        )
        for item in ignored:
            lines.append(f"| `{item.finding_key}` | {_esc(item.title)} | `{_esc(item.designator)}` | {_esc(item.hint)} |")
        lines.append("")

    if review.optimization and review.optimization.groups:
        lines.append("## 引脚连接优化评估")
        lines.append("")
        lines.extend(_optimization_lines(review.optimization))

    if review.ai_summary:
        lines.extend(["## AI 辅助工程解读", "", review.ai_summary, ""])

    return "\n".join(lines)


def render_cost_markdown(report: CostOptimizationReport) -> str:
    """渲染 BOM 成本与 SMT 工艺优化报告。"""
    lines: list[str] = [
        "# 全视之眼（PinEye）BOM 成本与 SMT 工艺优化报告",
        "",
        f"- **工程名称**：{report.project_name}",
        f"- **BOM 种类总数**：{report.total_bom_lines} 种",
        f"- **物料分类统计**：基础库 (Basic) {report.basic_part_lines} 种 | 扩展库 (Extended) {report.extended_part_lines} 种 | 未标注分类 {report.unknown_class_lines} 种",
        "",
    ]
    if not report.opportunities:
        lines.append("当前 BOM 未发现明显的同参多料号分散或扩展库换料优化项。")
        lines.append("")
    else:
        lines.extend(
            [
                "## 优化机会明细",
                "",
                "| 类型 | 涉及位号 | 当前料号 | 封装 | 问题说明 | 优化建议 |",
                "| --- | --- | --- | --- | --- | --- |",
            ]
        )
        for opp in report.opportunities:
            des_str = ", ".join(opp.designators[:8]) + (" ..." if len(opp.designators) > 8 else "")
            lines.append(
                f"| `{opp.category}` | `{_esc(des_str)}` | `{_esc(opp.current_part)}` | `{_esc(opp.footprint)}` | {_esc(opp.detail)} | {_esc(opp.suggestion)} |"
            )
        lines.append("")

    if report.ai_advice:
        lines.extend(["## AI 选型与替代料建议", "", report.ai_advice, ""])

    return "\n".join(lines)


def stage_review_to_dict(review: StageReviewResult) -> dict[str, Any]:
    return {
        "stage": review.stage,
        "projectName": review.project_name,
        "summary": asdict(review.summary),
        "coverage": review.coverage,
        "evidence": review.evidence,
        "dimensions": review.dimensions,
        "verdict": review.verdict,
        "verdictReason": review.verdict_reason,
        "findings": [asdict(f) for f in review.findings],
        "optimization": asdict(review.optimization) if review.optimization else None,
        "aiSummary": review.ai_summary,
        "markdown": render_stage_review_markdown(review),
    }


def cost_report_to_dict(report: CostOptimizationReport) -> dict[str, Any]:
    return {
        "projectName": report.project_name,
        "totalBomLines": report.total_bom_lines,
        "basicPartLines": report.basic_part_lines,
        "extendedPartLines": report.extended_part_lines,
        "unknownClassLines": report.unknown_class_lines,
        "opportunities": [asdict(o) for o in report.opportunities],
        "aiAdvice": report.ai_advice,
        "markdown": render_cost_markdown(report),
    }
