# PinEye 1.0.0 验收说明

从仓库根目录执行以下命令。公开输入包括真实 CUBE（CH32 桌面信息屏）的导出数据和原创 Pulse Link 离线样例。Pulse Link 的器件、电气参数和 DRC 列表用于回归测试。实机签核另需安装支持扩展 API 的嘉立创 EDA 专业版并提供本地工程。 [CUBE 规则](rules/cube.pineye.yaml) · [Pulse Link 样例](examples/pulse_link/README.md)

## 离线复现

在 Python 3.10 或更新版本的虚拟环境中安装本仓库。Node.js 用于面板回归。

```bash
python -m pip install .
python -m unittest discover -s tests -t . -v
node --test tests/*.cjs
python scripts/bundle_examples.py --check
python scripts/run_acceptance.py
python scripts/run_regression.py
```

`run_acceptance.py` 检查 CUBE 基线、重复运行的报告字节一致性，并在临时副本中注入两类故障。`run_regression.py` 按清单核对退出码、命中规则及签核结论；收录其他板时可用 `--manifest PATH` 指定新的清单。 [公开回归清单](examples/regression.json)

| 场景 | 预期观测 |
| --- | --- |
| CUBE 原版网表和 BOM | 严格检查为 `PASS`，重复运行两次输出相同。 |
| CUBE 的 U14 串口脚 11、12 对调 | 退出 1，报告指出 U1.97 → U14.11 和 U1.98 → U14.12 的预期及实际网络。 |
| CUBE 的 U14 保持原封装，料号改成 ESP-WROOM-02U-N4 / C700000 | 退出 1，BOM 白名单报告列出错误料号和位号。 |
| Pulse Link，3.3 V 逻辑域，齐备的样例证据 | 严格检查通过，签核为 `GO`。 |
| Pulse Link，声明电源改为 5 V | `logic_supply`、`pulse_level` 报告供电及输入限制越界，签核为 `NO_GO`。 |
| Pulse Link，旧 PCB 将 U2.2 接到 GND | 三方核对检出 `consistency_pcb_pad_net`，签核为 `NO_GO`。 |
| Pulse Link，仅缺 PCB DRC | 签核为 `CONDITIONAL_GO`，缺少证据的黄灯需补采集才能解除。 |

CUBE 的基线及两份故障注入报告分别展示了位号、引脚与实际值。 [基线](examples/cube/acceptance_reports/baseline_pass.md) · [串口接反](examples/cube/acceptance_reports/case_a_uart_swapped_fail.md) · [同封装错料](examples/cube/acceptance_reports/case_b_wrong_mpn_fail.md)

## 1.0.0 综合工作台

```bash
pineye doctor
pineye audit --snapshot examples/pulse_link/baseline --rules examples/pulse_link/rules.yaml --require-go --html pulse.html
pineye variants --snapshot examples/pulse_link/baseline --variants examples/variants/pulse-link.yaml --before full --after tx-only
pineye audit --snapshot examples/pulse_link/baseline --rules examples/pulse_link/rules.yaml --variants examples/variants/pulse-link.yaml --variant tx-only
pineye firmware --snapshot examples/cube/baseline --firmware examples/firmware/cube.h
pineye firmware --snapshot examples/cube/baseline --firmware examples/firmware/cube-mismatch.json
pineye datasheet examples/datasheet/pulse-demo.pdf
```

- Pulse Link 完整版可离线打开 `pulse.html`。保持规则不变，切换到 `tx-only` 时，U2 为 DNP，通路、供电和 IO 规则失败，预期退出 1。
- CUBE 示例头文件应有 4 条通过。错误映射会将 ESP_EN 指向 PE3，网表为 PE2，预期退出 1。两份输入都是测试用声明。
- 手册需有 Poppler 或可选依赖 `pypdf`。两页虚构器件资料产生 6 条带原文的候选。模型的边界条件通过模拟回包验证。
- 工作台中的 CUBE 公开样例额外载入 [硬件约束](examples/hardware/cube_constraints.json) 与示例头文件。健康度 80，网表、BOM 和布局齐备，缺两端 DRC 和两项线长测量，合计 8 项黄灯，综合分 60。额外输入与实机复核不同。
- 在 [工作台测试](tests/test_workbench.py) 复现多轮缺失证据、缺失固件信号和再次采集工程副本的情形。相同检查范围未再发现的问题仍需人工确认。
- [演示视频](docs/demo.mp4) 实录公开样例从正常、切换贴装方案到焊盘错网、导出离线报告的过程。

## 布局与规则覆盖

```bash
pineye optimize-pins --snapshot examples/cube/baseline --rules rules/cube.pineye.yaml
pineye coverage --snapshot examples/cube/baseline --rules rules/cube.pineye.yaml
pineye signoff --snapshot examples/pulse_link/baseline --rules examples/pulse_link/rules.yaml --require-go --json
```

CUBE 1.0.0 的 U1 Port E 组应保留 `ESP_EN` 在 U1.1，仅建议互换 U1.2、U1.4。飞线交叉估计从 **46 降至 43**，欧氏飞线总长从 **7475.02 降至 7471.55 mil**，跨层焊盘对保持 0。回归还会将建议应用到网表副本并重跑原规则。此处测量的是布局后焊盘之间的几何关系，实际布线长度需在 EDA 完成布线后验证。

`coverage` 各项给出已受显式规则保护的数量与总数。检查未覆盖的接口网络时，可先生成草稿，用已确认的设计意图校订后再应用。草稿示例会创建新文件。

```bash
pineye draft-rules --snapshot examples/cube/baseline --net ESP_RXD --part U14 --out cube-review-draft.yaml
pineye validate-rules --rules cube-review-draft.yaml
```

## 实机单板与快照完整性

```bash
python scripts/run_acceptance.py --live-eda "/path/to/CUBE.epro2" --report-dir /tmp/pineye-acceptance
pineye export --project "/path/to/CUBE.epro2" --include-drc --out-dir snapshot-cube
pineye verify-snapshot snapshot-cube
pineye signoff --snapshot snapshot-cube --rules rules/cube.pineye.yaml --json
```

- 导出使用工程副本并检查源工程指纹。清单 `pineye.snapshot.json` 记录网表、BOM、布局及两端 DRC 的 SHA-256。可复制整份快照到临时目录，改动副本中的 `bom.csv` 后再次运行 `verify-snapshot`，应返回 2 并点名文件。原有无清单快照仍能作为离线输入，其来源由使用者核对。
- 直接签核可用 `pineye signoff --project "/path/to/CUBE.epro2" --include-drc --rules rules/cube.pineye.yaml`。直连活动窗口时先用 `pineye sessions`，再以 `--session ID` 指定工程；客户端可能打开或切换标签页。
- CUBE 的实机副本在 1.0.0 取得 **80/100，CONDITIONAL_GO**，共 4 项未确认黄灯。首次打开曾少报一条原理图 DRC，现遇空结果会在网表及 BOM 加载后再查一次。重采记录与存档一致。分别为 U10 第 6 脚 nRESET 悬空，原理图 DRC 的 ATTRMATCHCODE 涉及 U1、U5、U12，以及 CON1、LCD1 缺采购料号。该结果对应这份工程与随附规则；换版后应重新采集。
- 需要绿灯才放行的 CI 用 `signoff --require-go`。默认签核无红灯时可返回 0，测试还应断言报告中的 `verdict`。改版审查可使用 `pineye diff --before snapshot-v1 --after snapshot-v2 --fail-on-change`，出现变化时返回 1。

## 扩展与 MCP 验收

1. 导入 [PinEye 1.0.0 扩展包](extension/dist/pineye-assistant_v1.0.0.eext)，启动 `pineye serve`。运行投板前确认，查看三方核对结果、规则覆盖及具体异常。打开一项有位号的异常，确认 EDA 选中对应器件、引脚或焊盘并缩放。早期扩展在嘉立创 EDA 4.1.126 实测可在 CUBE 副本选中原理图 U1.1 与 PCB U5.6；客户端无法选择子图元时，面板提示核对器件。
2. 点击「从当前设计生成规则草稿」，验证预览、复制和载入配置。已有编辑内容需要确认替换，点击「保存配置」后才启用工程规则。面板回归还会切换两个工程，验证旧报告定位、规则和忽略记录的隔离。
3. 使用 MCP 客户端以 `pineye mcp` 启动标准输入输出服务，并用 `tools/list` 查看工具。对公开样例调用 `pre_fab_signoff`，参数采用绝对路径 `snapshot` 和 `rules`，结果应与相同输入的 CLI 一致。对真实单板使用 `project` 或 `live` 并设置 `include_drc: true`，查看报告的 `evidence` 与 `verdict`。
