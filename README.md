# PinEye 全视之眼 · PCB 投板前复核

**[下载 1.0.0](https://github.com/MoonlightChaos/pinEYE/releases/tag/v1.0.0) · [看 67 秒演示](docs/demo.mp4) · [中文](#中文) · [English](#english) · [下载 1.0.0 扩展包](extension/dist/pineye-assistant_v1.0.0.eext) · [验收记录](ACCEPTANCE.md) · [更新说明](修改说明.md)**

[![Offline hardware regression](https://github.com/MoonlightChaos/pinEYE/actions/workflows/regression.yml/badge.svg)](https://github.com/MoonlightChaos/pinEYE/actions/workflows/regression.yml)
[![Python](https://img.shields.io/badge/Python-3.10%2B-blue)](pyproject.toml)
[![License](https://img.shields.io/badge/License-MIT-green)](pyproject.toml)

## 中文

PinEye 将嘉立创 EDA 专业版 / EasyEDA Pro 的原理图、PCB 和单板 BOM 放在一起复核。它会指出哪个位号、哪只脚、哪条网络或哪个料号发生了变化。检查可以离线运行，**不改写设计文件，也不需要模型密钥**。

![PinEye 工程复核工作台，展示 CUBE 公开快照的覆盖率、签核证据和 PCB 风险地图](docs/workbench.png)

### 直接试用工作台

[下载 PinEye-1.0.0.zip](https://github.com/MoonlightChaos/pinEYE/releases/download/v1.0.0/PinEye-1.0.0.zip)，解压后在目录中运行 `./start.sh`（Linux、macOS）或 `.\start.ps1`（Windows PowerShell）。需要 Python 3.10+，首次安装可能联网获取 PyYAML。已有安装可用 `pineye serve --open`。打开后即能操作 CUBE 和 Pulse Link 两个公开样例。[启动说明](docs/install.md) · [工作台指南](docs/workbench.md) · [风险地图大图](docs/risk-map.png)

**试一次故障定位。** 选择「导入工程 → 载入公开样例 → 载入故障版本」。进入「版本差异」，找到从 `PULSE` 变为 `GND` 的 U2.2 焊盘，再查看整改任务。正常的 Pulse Link 样例为 `GO`，故障版为 `NO_GO`。两份样例都可以导出为可离线打开的独立 HTML。

| 要解决的问题 | 入口与证据 |
| --- | --- |
| 这块板哪些地方还没查过 | [风险地图与历史记录](docs/workbench.md)可按位号定位焊盘、筛选告警、核对规则覆盖，按工程保存检查结果 |
| 供电、去耦和差分对有何风险 | [硬件分析](docs/hardware.md)标出器件和模块依据，测算去耦焊盘直线距离，导入实际走线长度后核对长度差 |
| 程序里的 GPIO 和图纸一致吗 | [固件联查](docs/firmware.md)核对 C/C++、.ioc 或 JSON 中的静态声明，报告信号、物理脚和源码位置 |
| 少贴一颗器件会影响什么 | [贴装方案](docs/signoff.md)从共同的 BOM 生成不同配置，逐版检查通路、供电和 IO |
| 手册哪一页支持这条规则 | [手册摘录](docs/datasheet.md)保留页码、原文和文件指纹，供电规则须人工确认后另存 |
| 上一版的问题修了吗 | 用 `audit --previous` 复检并导出新记录。证据缺失或核对信号被移除时，旧任务仍需复验 |

### 在原理图通过时发现 PCB 故障

![CUBE 故障注入示意图，原理图不动，仅对调 PCB 的 U14.11 和 U14.12 网络，检出两项错误](examples/cube/pcb-swap.svg)

上图是一个可复现的故障。CUBE 的设计要求 `U14.11` 接 `ESP_RXD`，`U14.12` 接 `ESP_TXD`。如果只在 PCB 副本上对调网络，原理图规则仍然能通过。现在执行 `signoff` 会列出两个焊盘的预期网络和实际网络，给出 **NO_GO**。[查看测试](tests/test_consistency.py)

### 从源码复现

克隆仓库后，在项目根目录使用 Python 3.10 或更新版本。下面使用 Linux / macOS 命令。Windows 下可用 `.venv\Scripts\Activate.ps1` 激活虚拟环境。

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .
pineye --version
pineye doctor
pineye check --snapshot examples/cube/baseline --rules rules/cube.pineye.yaml
```

示例含真实 CUBE 导出快照，离线试用无需安装 EDA。先看 [14/14 的基线报告](examples/cube/baseline_report.md)，再运行三个案例。

| 可运行案例 | 命令 | 预期结果 |
| --- | --- | --- |
| CUBE 串口接反和同封装换错料 | `python scripts/run_acceptance.py` | 基线两次输出一致，两次故障注入各返回 1，验收脚本通过 |
| Pulse Link 供电与输入电平 | `pineye check --snapshot examples/pulse_link/baseline --rules examples/pulse_link/faults/five_volt_rules.yaml` | 触发供电范围与输入耐压错误，命令有意返回 1 |
| 两个工程的自动回归 | `python scripts/run_regression.py` | 8/8 通过，包含过期 PCB、缺失 DRC 和完整签核 |

[串口接反报告](examples/cube/acceptance_reports/case_a_uart_swapped_fail.md) · [同封装错料报告](examples/cube/acceptance_reports/case_b_wrong_mpn_fail.md) · [Pulse Link 样例的参数和假设](examples/pulse_link/README.md)

### 综合报告

```bash
pineye audit --snapshot examples/cube/baseline --rules rules/cube.pineye.yaml \
  --constraints examples/hardware/cube_constraints.json --firmware examples/firmware/cube.h \
  --html cube.html --json --report previous.json
```

工作台所用的公开 CUBE 快照有三项基础证据，缺少两端 DRC。还启用了演示距离和线长约束。按上面命令复现可见健康度 **80**、显式网络覆盖 **9/137**、基础证据 **3/5**，共 8 项待确认。完整工程采集使用另一组输入，结果见[验收说明](ACCEPTANCE.md)。HTML 和 JSON 含网络、物料、布局等设计信息，请按工程权限保存。

### 用自己的工程复核

有 EDA CLI 时用 `--project` 在临时副本上采集，或用 `pineye sessions` 选择活动窗口，再指定 `--session ID`。仅有一个目标窗口时可用 `--live`。默认探测 `lceda-pro` 和 `easyeda-pro`，也可用 `--eda-bin` 指定。以下命令中的工程、目录、规则文件名请换成自己的。

```bash
# 直接在同一批次采集原理图、BOM、PCB 布局及两端 DRC，输出签核报告
pineye signoff --project Board.epro2 --include-drc --report signoff.md

# 保留一个可复查的版本。每次导出使用新目录
pineye export --project Board.epro2 --include-drc --out-dir board-v1
pineye verify-snapshot board-v1
pineye signoff --snapshot board-v1 --json
```

快照清单 `pineye.snapshot.json` 记录工程、板卡、版本和各文件的 SHA-256。已登记文件缺失、内容变化或与其他批次混用时，检查会指出具体输入。旧版无清单快照仍可读取，签核会标注来源待确认。清单能检测文件混用，板内不同步仍由三方核对判断。

只有成对的 JLCEDA JSON 网表时，使用 `pineye check-enet --netlist schematic.enet --pcb-netlist board.enet`。该命令比对器件、封装和物理脚网络，单独报告差异。缺少 BOM、坐标和 DRC 时无法完成投板签核。

### 保护已经验证的设计

1. 在已确认的设计版本上生成草稿。参数 `--net` 和 `--part` 可重复使用。两者都省略时，自动选取可识别的跨器件信号和物料。草稿只写入新文件。
2. 对照电路和数据手册审核草稿，补齐串联路径、隔离关系、供电与引脚限制。草稿会保留输入版本中的连接，错误也可能被保留。
3. 在改版后用相同规则检查，再用 `diff` 查看网络改名、实际改线、位号增删、换料、封装、DNP 或 PCB 焊盘变化。

```bash
pineye draft-rules --snapshot examples/cube/baseline --net ESP_RXD --part U14 --out draft.yaml
pineye validate-rules --rules draft.yaml
pineye coverage --snapshot examples/cube/baseline --rules rules/cube.pineye.yaml
pineye check --snapshot examples/cube/baseline --rules draft.yaml

# 两版均已导出后，可在 CI 中要求任何差异都返回 1
pineye diff --before board-v1 --after board-v2 --fail-on-change --report changes.md
```

| YAML 字段 | 用途 |
| --- | --- |
| `connections`、`isolated_nets` | 用位号与脚号或唯一脚名声明连接和隔离，`via` 校验串联器件两侧网络与贴装状态 |
| `bom_rules` | 校验型号、立创编号、封装白名单和 DNP。单板 `Quantity` 应与同一行位号数一致，仅明确不贴装时可填 0 |
| `power_domains`、`io_levels` | 用明确的电压、供电脚范围、输入耐压及高低电平阈值检查直连 IO。电平转换器按两侧分别声明，阈值应从实际器件资料取得 |
| `pinmux_constraints` | 仅允许在指定组内换脚，保护专用脚、显式锁定脚和规则引用端点，模拟换脚后重跑规则 |

[实际连接和物料规则](rules/cube.pineye.yaml) · [电压与电平规则示例](examples/pulse_link/rules.yaml)

### 如何看结果

- **覆盖范围**　CUBE 通过的 14 项断言涉及 16/538 个物理引脚、9/137 个网络和 5/119 个 BOM 位号。覆盖率按显式规则去重，网络被引用一个端点即计入。未覆盖接口按名称提示，通用启发式和 EDA DRC 分开报告。
- **换脚估计**　执行 `pineye optimize-pins --snapshot examples/cube/baseline --rules rules/cube.pineye.yaml`。保留 `U1.1` 的 `ESP_EN`，仅对调 `U1.2` 与 `U1.4`，交叉估计 **46 → 43**，欧氏飞线总长 **7475.02 → 7471.55 mil**。在网表副本回检原规则为 14/14。实际走线、PinMux 及固件定义仍需工程师确认。[优化明细](examples/cube/pin_optimization_report.md)
- **投板签核**　红灯给出 `NO_GO`，不能忽略。仍有黄灯时为 `CONDITIONAL_GO`，缺布局或任一 DRC 必须补采集。缺少可执行的设计规则也会亮黄灯。证据齐备且无待处理项为 `GO`，结论仅适用于已提交的规则和证据。CUBE 原归档在嘉立创 EDA 专业版 4.1.126 上实测 **80/100，4 项待复核**。[明细](ACCEPTANCE.md)
- **退出码**　0 表示没有阻断项，可能含黄灯。1 表示阻断或未满足指定门槛。2 表示输入、清单或运行错误。CI 要求全绿时使用 `pineye signoff --snapshot board-v1 --rules board.yaml --require-go --json`。

### EDA 工作台与 AI 接入

在 EDA 扩展管理中导入 [pineye-assistant_v1.0.0.eext](extension/dist/pineye-assistant_v1.0.0.eext)，运行 `pineye serve`，从 EDA 菜单打开 PinEye。默认 Bridge 地址为 `http://127.0.0.1:18421`。如需重新打包，运行 `python extension/build_eext.py`。

| 工作台 | 对应命令 | 重点 |
| --- | --- | --- |
| 原理图确认 | `review-schematic` | 电源、串口、上拉和控制脚提示，按规则核对设计意图 |
| 布局中期确认 | `review-placement` | 图板差异、器件距离和受约束的换脚建议 |
| 投板前确认 | `signoff` | 三方核对、两端 DRC 证据、覆盖率和签核结论 |
| 成本优化 | `optimize-cost` | 基础库、扩展库及同参数多料号的归并机会，实际价格另行核对 |

在问题行点击定位，面板优先选中引脚或焊盘，客户端不支持时回退到器件。规则草稿可预览、复制、编辑，保存后才生效。规则和黄灯确认按工程分开，修改规则后需要重新复核。多工程共用服务时请避免通过 `--ignores-file` 指定全局确认文件。

可通过 `pineye mcp` 提供本地 STDIO 工具，签核工具 `pre_fab_signoff` 支持 `{"snapshot":"board-v1"}` 或 `{"project":"Board.epro2","include_drc":true}`。[使用说明](SKILL.md)

AI 建议可选。启用后，报告摘录或物料样本会发送到所配置的模型服务。私有设计请先确认授权，不要将密钥、项目快照或本地确认文件提交到仓库。模型配置或请求失败时仍保留本地检查结果。

### 目标验收表

| 目标 | 复验方式 |
| --- | --- |
| 确定性和错误定位 | [基线与两组故障注入](scripts/run_acceptance.py)，比较报告字节、退出码、位号和脚号 |
| 防止误放行 | [一致性检查](tests/test_consistency.py)、[证据边界](tests/test_signoff_boundaries.py)、[快照与接口](tests/test_snapshot_workflow.py) |
| 换脚与电气规则 | [保护专用脚并模拟回检](tests/test_safe_optimizer.py)、[电压正反例](tests/test_electrical.py) |
| 多工程自动验收 | [回归清单](examples/regression.json) 与 [GitHub Actions](.github/workflows/regression.yml) 在推送及 PR 时运行 |

实机范围为嘉立创 EDA 专业版 4.1.126 的单板 `.epro2` 工程。多板工程若不能确定唯一对应关系，将停止采集布局。EasyEDA Pro 国际版和目录工程 `.eprj3` 的实际兼容性仍需分别验证。详见 [验收与限制](ACCEPTANCE.md)。

[嘉立创活动页面](https://oshwhub.com/activities/ai-hardware-tool-ecosystem) · #嘉立创EDA AI生态热身赛

## English

**PinEye 1.0.0** checks a schematic, a single-board BOM and PCB pads together before fabrication. Run it offline, in the EDA extension or through a local MCP server. The optional AI summary is separate from the deterministic checks. The tool leaves design files unchanged.

[Download 1.0.0](https://github.com/MoonlightChaos/pinEYE/releases/tag/v1.0.0) · [Watch the demo](docs/demo.mp4). Run `pineye serve --open` to explore the PCB map, compare assembly variants, check GPIO declarations and export an offline HTML report. Route-length checks require measurements from the board revision under review. Datasheet candidates require human verification.

```bash
python -m pip install .
pineye check --snapshot examples/cube/baseline --rules rules/cube.pineye.yaml
pineye signoff --snapshot examples/pulse_link/baseline --rules examples/pulse_link/rules.yaml --require-go
python scripts/run_regression.py
```

- **Review a new revision.** Use `export --include-drc` for a new snapshot directory. PinEye checks file hashes and compares physical pins across the schematic and board. Use `diff` to distinguish renaming from rewiring and to review part, package or population changes.
- **Capture intent.** Generate a draft from a known-good design with `draft-rules`, review it manually and measure explicit coverage with `coverage`. Provide verified voltage and logic thresholds for electrical checks.
- **Inspect findings.** [Install the extension](extension/dist/pineye-assistant_v1.0.0.eext), start `pineye serve` and select a finding to locate its component, pin or pad. To connect an MCP client, use `pineye mcp`.
- **Interpret results.** CUBE passes 14 targeted assertions. Its full review still has four warnings. Use `signoff --require-go` to block on warnings or missing evidence. The Pulse Link sample uses synthetic components and DRC results. A green result is limited to the checks and inputs provided.

The desktop integration was exercised with LCEDA Pro 4.1.126 on single-board archives. International EasyEDA Pro support has not been tested on a live installation. [Acceptance guide](ACCEPTANCE.md) · [Change log](修改说明.md)
