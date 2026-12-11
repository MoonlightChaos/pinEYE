# 全视之眼（PinEye）验收说明

本文档说明如何基于真实工程 **CUBE（CH32V307 + ESP8266 开源桌面信息屏）** 复现全套功能、四阶段评审、扩展包与只读安全性验收。

---

## 一、 验收标准

1. **正确基线通过**：在未篡改的 CUBE 导出数据与规则 [rules/cube.pineye.yaml](./rules/cube.pineye.yaml) 上执行检查，返回退出码 `0`，报告总体状态为 `PASS`，且连续运行两次输出的 Markdown 报告**字节级完全一致**。
2. **案例 A「串口接反」检出失败**：在测试副本中将 `U14 (ESP-WROOM-02D-N4)` 的 `11 (RXD)` 与 `12 (TXD)` 网络对调，工具返回退出码 `1`，报告精准点名 `U1 -> U14` 及对应引脚 `97 (PE0) -> 11 (RXD)`、`98 (PE1) -> 12 (TXD)`，给出预期网络与实际网络。
3. **案例 B「同封装错料」检出失败**：在测试副本中保持 `U14` 封装 `WIFIM-SMD_19P-L18.0-W20.0-P1.50` 不变，将料号替换为非白名单型号 `ESP-WROOM-02U-N4`（`C700000`），工具返回退出码 `1`，报告精准点名位号 `U14` 及实际错误料号。
4. **原工程零改动与直连安全**：使用 `--live-eda` 接入真实 `.epro2` 工程导出时，运行前后原工程 SHA-256 指纹完全一致；使用 `--live` 直连活动窗口时不会关闭或改动用户窗口。
5. **四阶段评审、MCP 与扩展包验证**：
   - `review-schematic` / `review-placement` / `signoff` / `optimize-cost` 正常输出评分与红黄绿灯，黄灯确认忽略后分数与状态同步刷新（红灯不可忽略）；
   - `pineye mcp` STDIO JSON-RPC 正常响应 5 个工具；
   - [pineye-assistant_v0.3.3.eext](./extension/dist/pineye-assistant_v0.3.3.eext) 压缩包清单 MD5 与脚本语法校验通过。
6. **全量单元测试全通过**：13 个测试模块共 56 个单元测试用例全部通过。

---

## 二、 一键复现命令

### 1. 运行全部单元测试（56 个用例）

```bash
PYTHONPATH=src:. python3 -m unittest discover -s tests -v
node tests/panel_project_state.cjs
```

### 2. 运行自动化验收脚本（离线快照模式，无需安装 EDA 客户端）

```bash
python3 scripts/run_acceptance.py
```

### 3. 运行实机 EDA 验收（需要本机已安装嘉立创 EDA 专业版 `lceda-pro`）

```bash
python3 scripts/run_acceptance.py \
  --live-eda "/path/to/ProPrj_CUBE.epro2" \
  --report-dir /tmp/pineye_acceptance_reports
```

---

## 三、 实测验收输出示例

### 0.3.3 单板实机签核

使用本机嘉立创 EDA 专业版对 CUBE 的 `.epro2` 副本运行 `export --include-drc`，并将同次导出的五份文件交给安装后的 `pineye signoff`。PCB DRC 返回 `passed`，违规数和执行失败数均为 0。综合签核为 **80/100，CONDITIONAL_GO**，0 项红灯，4 项黄灯。

| 待复核项 | 投板前应核对的内容 |
| --- | --- |
| 原理图 DRC 规则 `ATTRMATCHCODE` | 在 EDA 中查看 U1、U5、U12 对应的告警详情。 |
| U10 第 6 脚 `nRESET` 悬空 | 对照芯片数据手册和设计意图确认复位电平。 |
| CON1、LCD1 各缺采购料号 | 两个位号的原厂型号和立创编号均为空，分别确认采购或手装安排。 |

面板另用两个模拟 EDA 工程验证规则和黄灯记录隔离。本机 Bridge 的四个评审接口均可调用，MCP 的标准输入输出接口可列出 5 个工具。

### CUBE 基线及故障注入报告

已在真实 CUBE 工程上实测通过，生成的验收报告样本保存在：

- 基线通过报告：[examples/cube/acceptance_reports/baseline_pass.md](./examples/cube/acceptance_reports/baseline_pass.md)
- 案例 A 串口接反失败报告：[examples/cube/acceptance_reports/case_a_uart_swapped_fail.md](./examples/cube/acceptance_reports/case_a_uart_swapped_fail.md)
- 案例 B 同封装错料失败报告：[examples/cube/acceptance_reports/case_b_wrong_mpn_fail.md](./examples/cube/acceptance_reports/case_b_wrong_mpn_fail.md)
- V2 布局后引脚优化探索报告：[examples/cube/pin_optimization_report.md](./examples/cube/pin_optimization_report.md)（实测 `U1` Port E 引脚组飞线交叉由 `46` 降至 `40`）
