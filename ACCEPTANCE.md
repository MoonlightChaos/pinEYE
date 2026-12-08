# 全视之眼（PinEye）验收说明

本文档说明如何基于真实工程 **CUBE（CH32V307 + ESP8266 开源桌面信息屏）** 复现全套功能与只读安全性验收。

---

## 一、 验收标准

1. **正确基线通过**：在未篡改的 CUBE 导出数据与规则 [rules/cube.pineye.yaml](./rules/cube.pineye.yaml) 上执行检查，返回退出码 `0`，报告总体状态为 `PASS`，且连续运行两次输出的 Markdown 报告**字节级完全一致**。
2. **案例 A「串口接反」检出失败**：在测试副本中将 `U14 (ESP-WROOM-02D-N4)` 的 `11 (RXD)` 与 `12 (TXD)` 网络对调，工具返回退出码 `1`，报告精准点名 `U1 -> U14` 及对应引脚 `97 (PE0) -> 11 (RXD)`、`98 (PE1) -> 12 (TXD)`，给出预期网络与实际网络。
3. **案例 B「同封装错料」检出失败**：在测试副本中保持 `U14` 封装 `WIFIM-SMD_19P-L18.0-W20.0-P1.50` 不变，将料号替换为非白名单型号 `ESP-WROOM-02U-N4`（`C700000`），工具返回退出码 `1`，报告精准点名位号 `U14` 及实际错误料号。
4. **原工程零改动**：使用 `--live-eda` 接入真实 `.epro2`/`.eprj3` 工程导出时，运行前后对原工程计算 SHA-256 指纹并断言完全一致。
5. **单元测试全通过**：`parsers`、`checker`、`cli`、`optimizer` 四组单元测试全部通过。

---

## 二、 一键复现命令

### 1. 运行全部单元测试

```bash
PYTHONPATH=src:. python3 -m unittest discover -s tests -v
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

已在真实 CUBE 工程上实测通过，生成的验收报告样本保存在：

- 基线通过报告：[examples/cube/acceptance_reports/baseline_pass.md](./examples/cube/acceptance_reports/baseline_pass.md)
- 案例 A 串口接反失败报告：[examples/cube/acceptance_reports/case_a_uart_swapped_fail.md](./examples/cube/acceptance_reports/case_a_uart_swapped_fail.md)
- 案例 B 同封装错料失败报告：[examples/cube/acceptance_reports/case_b_wrong_mpn_fail.md](./examples/cube/acceptance_reports/case_b_wrong_mpn_fail.md)
- V2 布局后引脚优化探索报告：[examples/cube/pin_optimization_report.md](./examples/cube/pin_optimization_report.md)（实测 `U1` Port E 引脚组飞线交叉由 `46` 降至 `40`）
