"""确定性 Markdown 报告生成器。"""

from __future__ import annotations

from pineye.models import CheckFinding, CheckReport
from pineye.optimizer import PinOptimizationReport

CATEGORY_LABELS = {
    "connection": "引脚连接",
    "isolated_net": "网络隔离",
    "bom": "BOM 用料",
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


def render_markdown_report(report: CheckReport) -> str:
    """将校验结果渲染为内容完全确定（无随机字段/时间戳）的 Markdown 报告。"""
    lines: list[str] = [
        f"# 全视之眼（PinEye）原理图与 BOM 复核报告",
        "",
        f"- **工程名称**：{report.project_name}",
        f"- **规则版本**：v{report.rule_version}",
        f"- **最终状态**：**{report.overall_status}**",
        f"- **检查统计**：总计 {report.total} 项 | 通过 {report.passed} 项 | 失败 {report.failed} 项 | 警告 {report.warnings} 项",
        "",
    ]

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

    for grp in opt_report.groups:
        lines.append(f"## 优化组 `[{grp.group_id}]` — {grp.designator}（{grp.description}）")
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

    return "\n".join(lines)
