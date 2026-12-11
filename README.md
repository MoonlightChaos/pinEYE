# 全视之眼（PinEye）| All-Seeing Eye for EasyEDA Pro & LCEDA Pro

**[中文](#中文)** | **[English](#english)**

> *One Eye to check them all.* — 同时支持 **EasyEDA Pro（国际版 `easyeda-pro`）** 与 **嘉立创 EDA 专业版（国内版 `lceda-pro`）** 的原理图、BOM、布局与成本只读复核工具

参赛话题：#嘉立创EDA AI生态热身赛

[![Python](https://img.shields.io/badge/Python-3.10%2B-blue)](#三-安装与环境要求)
[![EDA](https://img.shields.io/badge/EDA-EasyEDA%20Pro%20%7C%20LCEDA%20Pro-orange)](#三-安装与环境要求)
[![License](https://img.shields.io/badge/License-MIT-green)](./pyproject.toml)

---

## 中文

### 一、 场景与痛点

在原理图设计完成到 PCB 打样、SMT 贴片下单之间，常规的电气规则检查（ERC）主要关注“是否悬空、电源是否直连地、类型冲突”等电气连通性，**却很难发现“工程师原本打算怎么接、打算用什么料”的意图偏离**，往往到打样回板、烧录或调试时才暴露：

1. **跨芯片关键引脚接反 / 错脚**：例如主控 `CH32V307` 与联网模组 `ESP8266` 之间的串口 TX/RX 需要逐脚核对，稍有疏忽就会接反或串扰到同一网络；
2. **改板换料时的“同封装错料”**：封装完全一致（如 `WIFIM-SMD_19P` 或 `LQFP-100`），但 BOM 中的原厂型号（MPN）或立创商城编号（`Cxxxxx`）选错；
3. **布局后的绕线打结与换层压力**：PCB 初版布局完成后，部分普通控制 GPIO 若调整引脚分配，往往能显著减少飞线交叉；
4. **SMT 基础库与料号归一遗漏**：同类阻容使用多个料号或选用扩展库（Extended Part），导致额外 SMT 换料费。

**全视之眼（PinEye）** 将关键连接、隔离约束、允许料号白名单及可选 PinMux 约束写成**可随工程保存的声明式 YAML 规则**，同时融合通用硬件启发式、四阶段红黄绿灯评分与可插拔 AI / MCP 能力，补充 EDA 自带 ERC 的盲区。

---

### 二、 核心特性

- **双端无缝支持**：自动探测本机 `lceda-pro`（嘉立创 EDA 专业版）与 `easyeda-pro`（EasyEDA Pro 国际版）CLI 及导出格式（`JLCEDA` / `EasyEDA` JSON 网表、UTF-16LE/UTF-8 BOM、`.eext` 扩展）。可用 `--eda-bin` / `--lceda-bin` 显式指定。
- **全流程四阶段复核工作台（CLI + EDA `.eext` 扩展 + 本地 MCP）**：
  1. **原理图确认（`review-schematic`）**：结合 YAML 定制规则 + 不挑芯片的通用硬件启发式（TX-TX/RX-RX 碰撞、电源/地短路、电容耐压核对、I2C 缺上拉、使能/复位脚悬空、MCU 硬件外设未启用提醒）+ 官方 `SCH_Drc`，给出 **红/黄/绿灯与 0~100 评分**，支持黄灯**人工确认忽略**（红灯不可忽略）；
  2. **布局后中期确认（`review-placement`）**：检查去耦电容/晶振与芯片距离，并在 `pinmux_constraints` 范围内计算减少飞线交叉（打结）与换层风险的引脚交换建议；
  3. **投板前确认（`signoff`）**：汇总原理图、BOM 完整性、布局、未忽略告警与 `PCB_Drc`，输出 `GO` / `CONDITIONAL_GO` / `NO_GO` 投板结论；
  4. **BOM 成本优化（`optimize-cost`）**：统计立创基础库（`Basic Part`）与扩展库（`Extended Part`）占比，定位会产生 SMT 换料费的扩展库阻容与同值多料号分散归一机会。
- **三种接入方式**：
  - **EasyEDA Pro / 嘉立创 EDA 四按钮扩展插件（`extension/dist/*.eext`）**：在 EDA 顶部菜单打开四按钮工作台，支持配置 DeepSeek/OpenAI API Key 或一键复制上下文给任意 AI；
  - **本地 MCP Server（`pineye mcp`）**：通过标准 STDIO JSON-RPC 暴露 5 个工具给 Antigravity / Cursor / Claude 等客户端；
  - **直连活动窗口（`--live` / `--session`）、副本隔离（`--project`）与纯离线 CI（`check`）**：同一工程与规则重复运行结果字节级一致；退出码 `0`=通过、`1`=失败、`2`=运行错误。

---

### 三、 安装与环境要求

- **Python**：`3.10+`，仅依赖 `PyYAML >= 6.0`
- **EDA 客户端（仅 `--live` / `export` / `run` 或安装 `.eext` 需要）**：EasyEDA Pro 或 嘉立创 EDA 专业版 `V4.1.70+`（确保 `easyeda-pro` 或 `lceda-pro` 在 `PATH` 中；离线运行 `check` 或 `optimize-pins` 无需安装桌面端）

```bash
# 方式 1：安装为全局 pineye 命令
pip install -e .

# 方式 2：免安装直接运行
PYTHONPATH=src python3 -m pineye --help
```

---

### 四、 快速上手

#### 1. 纯离线校验（使用仓库自带的 CUBE 导出快照）
```bash
PYTHONPATH=src python3 -m pineye check \
  --netlist examples/cube/baseline/netlist.json \
  --bom examples/cube/baseline/bom.csv \
  --rules rules/cube.pineye.yaml \
  --report /tmp/cube_report.md
```

#### 2. 直连正在打开的 EasyEDA Pro / 嘉立创 EDA 窗口运行
```bash
# 查看当前活动 EDA 窗口会话（自动识别 lceda-pro / easyeda-pro）
PYTHONPATH=src python3 -m pineye sessions

# 直连当前 EDA 窗口复核或探索布局 Pin 优化（不关闭也不改原窗口）
PYTHONPATH=src python3 -m pineye run --live --rules rules/cube.pineye.yaml
PYTHONPATH=src python3 -m pineye optimize-pins --live --rules rules/cube.pineye.yaml
```

#### 3. 通过 `.epro2` 归档副本无头运行
```bash
PYTHONPATH=src python3 -m pineye run \
  --project "/path/to/your_project.epro2" \
  --rules rules/cube.pineye.yaml \
  --report /tmp/report.md
```
> 注：本机 `4.1.126` 打开 `.eprj3` 目录副本时可能返回空页列表（退出码 `2`），实机导出推荐使用 `.epro2` 归档或 `--live` 直连窗口。

#### 4. 安装四按钮 `.eext` 扩展、HTTP Bridge 与 MCP Server
```bash
# 1) 在 EasyEDA Pro / 嘉立创 EDA 中进入：设置 -> 扩展管理 -> 导入本地扩展
#    选择 extension/dist/pineye-assistant_v0.3.3.eext（或运行 python3 extension/build_eext.py 打包）

# 2) 启动本地 HTTP Bridge（推荐，为扩展面板提供完整 YAML 规则与 Pin 优化能力）
PYTHONPATH=src python3 -m pineye serve --port 18421 --ignores-file .pineye-ignores.json

# 3) 或启动本地 STDIO MCP Server 给 AI 客户端调用
PYTHONPATH=src python3 -m pineye mcp

# 4) 命令行直接跑四阶段复核
PYTHONPATH=src python3 -m pineye review-schematic --live --rules rules/cube.pineye.yaml
PYTHONPATH=src python3 -m pineye review-placement --live --rules rules/cube.pineye.yaml
PYTHONPATH=src python3 -m pineye signoff --live --rules rules/cube.pineye.yaml
PYTHONPATH=src python3 -m pineye optimize-cost --live
```

要从同一块板一次取得网表、BOM、布局、原理图和 PCB DRC 明细，可执行以下两步。导出目录请使用新路径。

```bash
pineye export --project "/path/to/CUBE.epro2" --out-dir snapshot --include-drc
pineye signoff --netlist snapshot/netlist.json --bom snapshot/bom.csv \
  --pcb snapshot/pcb_layout.json --sch-drc snapshot/sch_drc.json \
  --pcb-drc snapshot/pcb_drc.json --rules rules/cube.pineye.yaml
```

面板按工程保存规则和黄灯确认。首次从 0.3.2 升级时，请在目标工程粘贴并保存其 YAML，并重新确认仍适用的黄灯。修改规则文本会清除该工程旧的确认。服务地址、模型设置继续共用。显式传给 Bridge 的 `--ignores-file` 会应用于该服务的请求，请为其选择当前工程的文件。

离线签核可传入同版 EDA 导出的 `--sch-drc sch-drc.json --pcb-drc pcb-drc.json`。缺少布局或任一 DRC 时会列出待补项，最高为 `CONDITIONAL_GO`。CLI 的退出码 0 可包含黄灯；CI 若要求绿灯，应读取 `--json` 的 `verdict` 并检查是否为 `GO`。

Bridge 默认接收本机和 EDA 面板来源。若客户端使用独立来源，可在启动时通过 `--allow-origin` 指定其完整 Origin。布局、签核或带自定义规则的评审需要 Bridge 在线。


---

### 五、 规则说明与 CI 集成

规则示例见 [rules/cube.pineye.yaml](./rules/cube.pineye.yaml)，包含 `connections`（支持 `via` 串联器件分段）、`isolated_nets`、`bom_rules` 与 `pinmux_constraints`。修订历程见 [修改说明.md](./修改说明.md)。

```yaml
- name: Run PinEye Schematic & BOM Guard
  run: |
    pip install pyyaml
    PYTHONPATH=src python3 -m pineye check \
      --netlist examples/cube/baseline/netlist.json \
      --bom examples/cube/baseline/bom.csv \
      --rules rules/cube.pineye.yaml \
      --report pineye_report.md
```

---

### 六、 目标验收表、可运行测试案例与目录结构

详见 [ACCEPTANCE.md](./ACCEPTANCE.md)。

#### 目标验收表

| 验收目标 | 验收方法 | 预期结果 | 状态 |
| --- | --- | --- | --- |
| 正确基线全通过且确定性一致 | 对 CUBE 基线连续运行两次 `pineye check` | 退出码均为 `0`，14 项全 `PASS`，两次报告字节级一致 | 已通过 |
| 检出「串口接反」错误 | 测试副本对调 `U14.11(RXD)` 与 `U14.12(TXD)` 网络 | 退出码为 `1`，定位 `U1 -> U14` 及引脚 `97/11`、`98/12` | 已通过 |
| 检出「同封装错料」错误 | 测试副本保持 `U14` 封装不变，改为 `ESP-WROOM-02U-N4` / `C700000` | 退出码为 `1`，定位 `U14` 及错误型号/立创编号 | 已通过 |
| 只读安全与直连不关窗 | `--live-eda` 前后校验 `.epro2` SHA-256；`--live` 跑完查会话存活 | 原工程指纹完全一致；用户会话保持 `alive` | 已通过 |
| 四阶段评分、成本、MCP 与插件 | 运行 `signoff`/`optimize-cost`/`mcp` 及校验 `.eext` 包 | `U1` 交叉 `46->40`，`100nF` 检出 3 料号分散，56 项单测全过 | 已通过 |

#### 3 个可运行测试案例及预期结果

1. **案例 1：CUBE 正确基线离线复核**
   ```bash
   PYTHONPATH=src python3 -m pineye check --netlist examples/cube/baseline/netlist.json --bom examples/cube/baseline/bom.csv --rules rules/cube.pineye.yaml
   ```
   预期：退出码 `0`，`**PASS**`（`总计 14 项 | 通过 14 项 | 失败 0 项`）。样本见 [baseline_pass.md](./examples/cube/acceptance_reports/baseline_pass.md)。
2. **案例 2：CUBE 故障注入自动验收（基线 + 串口接反 + 同封装错料）**
   ```bash
   python3 scripts/run_acceptance.py
   ```
   预期：基线 `exit=0`；案例 A 定位 `U1 -> U14` 引脚 `97/11` 与 `98/12` 返回 `exit=1`；案例 B 定位 `U14` 错料 `ESP-WROOM-02U-N4` 返回 `exit=1`；打印 `ALL ACCEPTANCE CHECKS PASSED!`。
3. **案例 3：V2 布局后 Pin 连接优化探索**
   ```bash
   PYTHONPATH=src python3 -m pineye optimize-pins --netlist examples/cube/baseline/netlist.json --pcb examples/cube/baseline/pcb_layout.json --rules rules/cube.pineye.yaml
   ```
   预期：退出码 `0`，`U1` Port E 组飞线交叉估计由 `46` 降至 `40`（`-6`），欧氏总长由 `7475.02 mil` 降至 `7469.10 mil`。

全量单元测试（56 个用例）：
```bash
PYTHONPATH=src:. python3 -m unittest discover -s tests -v
```

---

## English

### 1. Overview & Pain Points

Between schematic completion and PCB fabrication / SMT assembly, traditional Electrical Rule Checks (ERC) catch unconnected nets or power-rail shorts, **but miss design-intent mistakes** that only surface during board bring-up:

1. **Cross-chip pin swaps / miswiring**: e.g. UART TX/RX between an MCU (`CH32V307`) and Wi-Fi module (`ESP8266`) accidentally swapped or shorted to the same net;
2. **Wrong MPN with identical footprint**: substituting a part during revisions where the footprint matches (`WIFIM-SMD_19P`, `LQFP-100`) while the exact MPN or LCSC part number is wrong;
3. **Post-placement rat's-nest crossings**: suboptimal GPIO assignments causing unnecessary wire crossings and via/layer transitions;
4. **SMT feeder & Extended-part overhead**: split passive part numbers across identical values (e.g. three different `100nF` capacitors) or `Extended` library passives instead of `Basic` parts.

**PinEye** turns your intended connections, net isolations, approved BOM whitelists, and PinMux constraints into **version-controlled YAML rules**, paired with chip-agnostic heuristics, traffic-light scoring, a 4-button EasyEDA/LCEDA Pro extension, and a local MCP server.

---

### 2. Key Features

- **Dual-Edition Support (`EasyEDA Pro` & `LCEDA Pro`)**: Automatically detects `lceda-pro` or `easyeda-pro` in `PATH` (or override via `--eda-bin` / `--lceda-bin`), handles both `JLCEDA` and `EasyEDA` JSON netlists and UTF-16LE/UTF-8 BOMs (`Supplier Part` / `LCSC Part`, `Manufacturer Part` / `MPN`, `Footprint` / `Package`).
- **4-Stage Hardware Review Cockpit**:
  1. **Schematic Review (`review-schematic`)**: Combines project YAML rules + generic heuristics (same-direction TX-TX/RX-RX collisions, power-to-ground shorts, capacitor voltage rating vs rail voltage, missing I2C pull-ups, floating control/reset pins, unused MCU hardware peripherals) + official `SCH_Drc`, returning **RED/YELLOW/GREEN traffic light + 0–100 score** with persistent **human-acknowledged ignores** for yellow warnings (red errors cannot be ignored).
  2. **Post-Placement Review (`review-placement`)**: Checks decoupling capacitor & crystal placement distances and searches constrained `pinmux_constraints` for lower-crossing / lower-length pin swaps.
  3. **Pre-Fab Sign-Off (`signoff`)**: Aggregates schematic, BOM completeness, layout, unignored warnings, and `PCB_Drc` into **`GO` / `CONDITIONAL_GO` / `NO_GO`**.
  4. **BOM Cost Optimization (`optimize-cost`)**: Reports `Basic` vs `Extended` part coverage, SMT feeder changeover opportunities, and split passive part consolidation.
- **3 Integration Modes**:
  - **4-Button `.eext` Extension** (`extension/dist/pineye-assistant_v0.3.3.eext`) inside EasyEDA Pro / LCEDA Pro, with optional OpenAI/DeepSeek API key config or one-click prompt copy for any external AI;
  - **Local STDIO MCP Server** (`pineye mcp`) exposing 5 tools (`review_schematic`, `review_placement`, `pre_fab_signoff`, `optimize_bom_cost`, `ignore_warning`);
  - **Direct Live Window (`--live` / `--session`)**, **Isolated `.epro2` Copy (`--project`)**, and **Zero-EDA Offline CI (`check`)** with deterministic byte-identical Markdown output and CI exit codes (`0`=pass, `1`=assertion failed, `2`=runtime/input error).

---

For a single-board project, `pineye export --project Board.epro2 --out-dir snapshot --include-drc` captures netlist, BOM, layout and both DRC results together. Pass `snapshot/sch_drc.json` and `snapshot/pcb_drc.json` to sign-off. Panel rules and acknowledgments are now project-specific. After upgrading from 0.3.2, save the intended rules in each project and confirm applicable warnings again.

Offline sign-off accepts same-revision DRC results via `--sch-drc` and `--pcb-drc`. Missing layout or DRC evidence limits the verdict to `CONDITIONAL_GO`. For a green-only CI gate, check the JSON verdict for `GO`. Placement, sign-off and custom rules require the bridge when using the extension.

### 3. Requirements & Installation

- **Python**: `3.10+` (`PyYAML >= 6.0` only)
- **Desktop EDA (only needed for `--live`, `export`, `run`, or `.eext`)**: EasyEDA Pro or LCEDA Pro `V4.1.70+` (`easyeda-pro` or `lceda-pro` in `PATH`). Offline `check` and `optimize-pins` require no EDA client.

```bash
pip install -e .
# or run directly without installing:
PYTHONPATH=src python3 -m pineye --help
```

---

### 4. Quick Start

```bash
# 1. Offline CI check using the included CUBE snapshot
PYTHONPATH=src python3 -m pineye check \
  --netlist examples/cube/baseline/netlist.json \
  --bom examples/cube/baseline/bom.csv \
  --rules rules/cube.pineye.yaml \
  --report /tmp/cube_report.md

# 2. Connect directly to your open EasyEDA Pro / LCEDA Pro window (never closes or edits it)
PYTHONPATH=src python3 -m pineye sessions
PYTHONPATH=src python3 -m pineye run --live --rules rules/cube.pineye.yaml
PYTHONPATH=src python3 -m pineye optimize-pins --live --rules rules/cube.pineye.yaml

# 3. Headless isolated copy run from an .epro2 archive
PYTHONPATH=src python3 -m pineye run \
  --project "/path/to/your_project.epro2" \
  --rules rules/cube.pineye.yaml

# 4. Run 4-stage reviews, HTTP Bridge (for .eext panel), or STDIO MCP Server
PYTHONPATH=src python3 -m pineye review-schematic --live --rules rules/cube.pineye.yaml
PYTHONPATH=src python3 -m pineye signoff --live --rules rules/cube.pineye.yaml
PYTHONPATH=src python3 -m pineye optimize-cost --live
PYTHONPATH=src python3 -m pineye serve --port 18421 --ignores-file .pineye-ignores.json
PYTHONPATH=src python3 -m pineye mcp
```

---

### 5. Acceptance Matrix & 3 Runnable Cases

| Target | Method | Expected Result | Status |
| --- | --- | --- | --- |
| Baseline pass & determinism | Run `pineye check` twice on CUBE baseline | Exit `0`, 14/14 PASS, byte-identical output | Passed |
| Detect swapped UART TX/RX | Swap `U14.11(RXD)` & `U14.12(TXD)` nets in copy | Exit `1`, pinpoints `U1 -> U14` pins `97/11`, `98/12` | Passed |
| Detect wrong MPN (same footprint) | Replace `U14` MPN/LCSC keeping footprint unchanged | Exit `1`, pinpoints `U14` & wrong part | Passed |
| Read-only & live-window safety | SHA-256 check on `.epro2`; `sessions` check after `--live` | Source unchanged; live window stays `alive` | Passed |
| 4-stage, Cost, MCP & `.eext` | Run `signoff`, `optimize-cost`, `mcp`, `.eext` check | Crossings `46->40`, 3x `100nF` flagged, 56 tests pass | Passed |

Runnable verification commands:
```bash
# Case 1: Baseline check (expect exit 0, PASS)
PYTHONPATH=src python3 -m pineye check --netlist examples/cube/baseline/netlist.json --bom examples/cube/baseline/bom.csv --rules rules/cube.pineye.yaml

# Case 2: Automated fault-injection acceptance (expect baseline=0, Case A=1, Case B=1)
python3 scripts/run_acceptance.py

# Case 3: Post-placement pin optimization (expect exit 0, crossings 46 -> 40)
PYTHONPATH=src python3 -m pineye optimize-pins --netlist examples/cube/baseline/netlist.json --pcb examples/cube/baseline/pcb_layout.json --rules rules/cube.pineye.yaml

# Full unit test suite (56 tests)
PYTHONPATH=src:. python3 -m unittest discover -s tests -v
```

---

### 6. Repository Structure

```text
.
├── README.md
├── ACCEPTANCE.md                 # Acceptance criteria & live EDA verification guide
├── SKILL.md                      # AI Agent skill definition
├── 修改说明.md                    # Changelog (v0.1.0 -> v0.3.3)
├── pyproject.toml
├── rules/cube.pineye.yaml        # Example ruleset for CUBE (CH32V307 + ESP8266)
├── extension/                    # EasyEDA Pro & LCEDA Pro 4-button .eext extension
│   ├── extension.json
│   ├── js/index.js
│   ├── iframe/panel.html
│   ├── images/logo.png
│   ├── build_eext.py
│   └── dist/pineye-assistant_v0.3.3.eext
├── examples/cube/                # Exported CUBE snapshots & sample reports
├── scripts/run_acceptance.py     # End-to-end acceptance runner
├── src/pineye/                   # Core Python package (CLI, exporter, heuristics, scoring, cost, MCP, HTTP bridge)
└── tests/                        # 56 unit & regression tests
```
