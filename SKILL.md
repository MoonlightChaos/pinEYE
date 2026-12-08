---
name: pineye-schematic-guard
description: 调用「全视之眼 (PinEye)」CLI，为嘉立创 EDA 专业版工程生成原理图连接与 BOM 校验规则、执行只读确定性复核并解读报告，或在布局后探索受 PinMux 约束的引脚优化建议。
---

# PinEye（全视之眼）Agent Skill

当硬件工程师请求你完成以下任务时，按本流程调用本地 `pineye` CLI 工具：
- 发板前 / SMT 下单前核对原理图跨芯片接线（如 UART TX/RX、SPI、I2C、使能信号等）；
- 核对换料、替代料或 BOM 中的型号（MPN / 立创编号）与封装是否误选；
- 布局完成后探索是否存在可减少飞线交叉（打结）或换层风险的引脚调整空间。

---

## 强制安全约束

1. **绝不修改原工程**：运行 `pineye export` 或 `pineye run` 时，CLI 内部会自动复制副本并校验原工程 SHA-256；严禁直接编辑用户的 `.epro2` / `.eprj3` 源文件。
2. **禁止用大模型目测代替确定性检查**：所有最终“通过/失败”结论、位号、引脚与料号定位必须来自 `pineye check` 或 `pineye run` 的实际执行结果与退出码。
3. **布局后优化仅作只读建议**：运行 `pineye optimize-pins` 前，必须确保只有固件可调整的普通 GPIO 或明确支持的复用引脚列在 `pinmux_constraints` 中；电源、地、复位、晶振脚绝不允许加入可交换列表。

---

## 标准操作流程

### 1. 若工程已导出网表与 BOM（离线最快路径）
```bash
pineye check \
  --netlist <netlist.json> \
  --bom <bom.csv> \
  --rules <project.pineye.yaml> \
  --report <report.md>
```
- 退出码 `0`：全部通过；
- 退出码 `1`：存在断言失败，读取 `<report.md>` 的“异常与失败明细”向用户汇报「规则名 → 位号 → 引脚 → 预期 vs 实际 → 修改建议」；
- 退出码 `2`：规则格式错误或输入缺失，检查报错提示并修正参数。

### 2. 若用户正在嘉立创 EDA 窗口中打开工程（最推荐）
1. 先运行 `pineye sessions` 确认当前活动的 EDA 窗口（若仅有一个活动窗口可直接用 `--live`，多个窗口时指定 `--session <sessionId>`）。
2. 若尚未建立规则，先只读导出一次用于生成规则草稿：
   ```bash
   pineye export --live --out-dir <tmp_dir>
   ```
3. 一键复核或探索布局优化（不会关闭或修改用户当前编辑窗口）：
   ```bash
   pineye run --live --rules <project.pineye.yaml> --report <report.md>
   pineye optimize-pins --live --rules <project.pineye.yaml> --report <opt_report.md>
   ```

### 3. 若用户提供 `.epro2` 工程归档路径
1. 若用户尚未编写 `.pineye.yaml` 规则：
   - 先运行 `pineye export --project <path> --out-dir <tmp_dir>` 只读导出 `netlist.json` 与 `bom.csv`；
   - 读取导出文件识别核心芯片与用户关心的连接/料号，生成一份规则草稿并**请用户确认**后保存为项目规则文件。
2. 运行一键复核：
   ```bash
   pineye run --project <path> --rules <project.pineye.yaml> --report <report.md>
   ```

### 4. 离线分步探索引脚连接优化（V2）
```bash
pineye export --project <path> --out-dir <tmp_dir> --include-pcb
pineye optimize-pins \
  --netlist <tmp_dir>/netlist.json \
  --pcb <tmp_dir>/pcb_layout.json \
  --rules <project.pineye.yaml> \
  --report <opt_report.md>
```
向用户汇报优化前后的交叉数、跨层对数与飞线总长对比，并提醒：**如采纳交换建议，需同步修改原理图连线与固件 PinMux/GPIO 定义。**

### 5. 四阶段评分、成本优化与本地 MCP 工具
- 四阶段 CLI 子命令：`review-schematic`、`review-placement`、`signoff`、`optimize-cost`，以及 `ignore --ignores-file <path> --key <finding_key>`（仅黄灯可忽略，红灯不可忽略）。
- 若以 MCP Server 模式连接（`pineye mcp`），可直接调用 `review_schematic`、`review_placement`、`pre_fab_signoff`、`optimize_bom_cost` 与 `ignore_warning`。
