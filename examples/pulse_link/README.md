# Pulse Link 脉冲采集示例

U1 在 PULSE 网上输出脉冲，U2 采样计数。两颗器件共用 VLOGIC 和 GND。这个原创离线样例使用虚构器件和封装，电气参数及两份空 DRC 列表均为回归测试数据。

基线声明供电为 3.3 V，两颗器件的工作范围为 3.0–3.6 V。示例驱动端输出高电平至少 2.8 V，低电平最多 0.3 V。接收端要求高电平至少 2.0 V、低电平最多 0.8 V，输入上限为 3.6 V。

从仓库根目录可运行严格规则检查。

```bash
python -m pineye check --netlist examples/pulse_link/baseline/netlist.json \
  --bom examples/pulse_link/baseline/bom.csv --rules examples/pulse_link/rules.yaml
```

多工程回归会同时核对 CUBE 的 UART 故障和本工程的这些情形。

| 情形 | 预期结果 |
| --- | --- |
| 基线 | 四项规则通过。提供布局及两侧样例 DRC 时签核为 `GO` |
| 将声明供电提高到 5 V | `logic_supply` 检出两颗器件工作电压越界，`pulse_level` 检出接收端输入耐压越界 |
| 旧 PCB 将 U2.2 接到 GND | `consistency_pcb_pad_net`，签核为 `NO_GO` |
| 仅缺少 PCB DRC | `signoff_missing_evidence`，签核为 `CONDITIONAL_GO` |

### 加入另一块板

复制 [回归清单](../regression.json) 中一个工程的配置，填写唯一工程 `id` 和默认 `inputs`。文件路径相对于清单所在目录解析。每个 `case` 有独立 `id`，可覆盖输入路径，也可用 `null` 省略可选证据。

- `command: check` 使用 `netlist`、`bom` 和 `rules`，断言 `expect.exit`、异常 `rule_ids` 全集和 `pass_count`。
- `command: signoff` 可再提供 `pcb`、`sch_drc`、`pcb_drc`，断言退出码、未忽略的规则 ID 全集和 `verdict`。同一规则命中多次时只列一次 ID。
- `set_pin_nets` 可在临时副本上按位号和物理脚号改网，`from` 必须与基线吻合。带快照清单的基线先通过完整性验证。CUBE 两条换网操作演示如何复现串口接反。
- `python scripts/run_regression.py` 运行随附清单，`--manifest PATH` 可指定自定义清单。全部满足预期返回 0，结果不符返回 1，清单、输入文件或故障注入前提无效返回 2。
