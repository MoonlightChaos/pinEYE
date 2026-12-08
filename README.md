# 全视之眼（PinEye）

> *One Eye to check them all.* — 面向嘉立创 EDA 专业版的打样 / SMT 前原理图设计意图与 BOM 只读复核工具

参赛话题：#嘉立创EDA AI生态热身赛

[![Python](https://img.shields.io/badge/Python-3.10%2B-blue)](#三-安装与环境要求)
[![License](https://img.shields.io/badge/License-MIT-green)](./pyproject.toml)

---

## 一、 场景与痛点

在原理图设计完成到 PCB 打样、SMT 贴片下单之间，常规的电气规则检查（ERC）主要关注“是否悬空、电源是否直连地、类型冲突”等电气连通性，**却很难发现“工程师原本打算怎么接、打算用什么料”的意图偏离**，往往到打样回板、烧录或调试时才暴露：

1. **跨芯片关键引脚接反 / 错脚**：例如主控 `CH32V307` 与联网模组 `ESP8266` 之间的串口 TX/RX 需要逐脚核对，稍有疏忽就会接反或串扰到同一网络；
2. **改板换料时的“同封装错料”**：封装完全一致（如 `WIFIM-SMD_19P` 或 `LQFP-100`），但 BOM 中的原厂型号（MPN）或立创商城编号（`Cxxxxx`）选错；
3. **布局后的绕线打结与换层压力**：PCB 初版布局完成后，部分普通控制 GPIO 若调整引脚分配，往往能显著减少飞线交叉。

**全视之眼（PinEye）** 将关键连接、隔离约束、允许料号白名单及可选 PinMux 约束写成**可随工程保存的声明式 YAML 规则**，通过只读流水线补充 EDA 自带 ERC 的盲区。

---

## 二、 核心特性

- **全流程四阶段复核工作台（CLI + 嘉立创 EDA `.eext` 扩展 + 本地 MCP）**：
  1. **原理图确认（`review-schematic`）**：结合 YAML 定制规则 + 通用硬件启发式（TX-TX 碰撞、电源/地短路、电容耐压核对、I2C 缺上拉、控制脚悬空、MCU 硬件外设未启用提醒）+ 官方 `SCH_Drc`，给出 **红/黄/绿灯与 0~100 评分**，支持黄灯**人工确认忽略**；
  2. **布局后中期确认（`review-placement`）**：检查去耦电容/晶振与芯片距离，并在 `pinmux_constraints` 范围内计算减少飞线交叉（打结）与换层风险的引脚交换建议；
  3. **投板前确认（`signoff`）**：汇总原理图、BOM 完整性、布局、未忽略告警与 `PCB_Drc`，输出 `GO` / `CONDITIONAL_GO` / `NO_GO` 投板结论；
  4. **BOM 成本优化（`optimize-cost`）**：统计立创基础库（Basic）与扩展库（Extended）分布，定位会产生 SMT 换料费的扩展库阻容与同值多料号分散归一机会。
- **支持三种接入方式**：
  - **嘉立创 EDA 四按钮扩展插件（`extension/dist/*.eext`）**：安装后直接在 EDA 顶部菜单打开四按钮交互工作台，支持配置可选 DeepSeek/OpenAI API Key 或一键复制上下文给任意 AI；
  - **本地 MCP Server（`pineye mcp`）**：通过标准 STDIO JSON-RPC 暴露 5 个工具给 Antigravity / Cursor / Claude 等客户端；
  - **直连活动窗口（`--live` / `--session`）与副本隔离（`--project`）+ 纯离线 CI（`check`）**。
- **确定性与 CI 友好退出码**：
  - 同一份工程数据 + 同一份规则重复运行，Markdown 报告字节级一致；
  - 采用 **Fail-Closed** 策略（规则引用的位号、引脚缺失即判失败，不静默跳过）；
  - 退出码：`0` = 全部通过，`1` = 存在规则失败，`2` = 输入文件/规则语法/EDA 调用等运行错误。
- **支持串联无源器件链路**：例如 `U1(PA9) -> R25(2->1) -> U12(PB11)`，可在单条规则中通过 `via` 自动拆段校验并精确定位每一段。
- **V2 布局后引脚优化探索（`optimize-pins`）**：在 `pinmux_constraints` 声明的可交换 GPIO 范围内（电源/地/复位/晶振默认硬锁定），计算真实焊盘坐标的 2D 飞线交叉数、跨层风险与总长，给出**只读**引脚交换建议。

---

## 三、 安装与环境要求

- **Python**：`3.10+`，依赖轻量（仅需 `PyYAML >= 6.0`）
- **嘉立创 EDA 专业版（仅 `export` / `run` 需要）**：V4.1.70 及以上桌面客户端（确保 `lceda-pro` 在 `PATH` 中；若仅离线运行 `check` 或 `optimize-pins`，无需安装桌面客户端）

```bash
# 方式 1：开发模式安装为全局 pineye 命令
pip install -e .

# 方式 2：免安装直接通过 PYTHONPATH 运行
PYTHONPATH=src python3 -m pineye --help
```

---

## 四、 快速上手

### 1. 纯离线校验（使用仓库自带的 CUBE 导出快照）

```bash
PYTHONPATH=src python3 -m pineye check \
  --netlist examples/cube/baseline/netlist.json \
  --bom examples/cube/baseline/bom.csv \
  --rules rules/cube.pineye.yaml \
  --report /tmp/cube_report.md
```

### 2. 直连正在打开的嘉立创 EDA 窗口运行（最省事，无需导出文件）

在嘉立创 EDA 专业版客户端中打开你的工程后，直接在终端运行：

```bash
# 查看当前活动 EDA 窗口会话（多窗口时用于指定 --session）
PYTHONPATH=src python3 -m pineye sessions

# 直连当前 EDA 窗口复核原理图与 BOM
PYTHONPATH=src python3 -m pineye run --live --rules rules/cube.pineye.yaml --report /tmp/report.md

# 直连当前 EDA 窗口分析布局后可优化的普通 GPIO 引脚
PYTHONPATH=src python3 -m pineye optimize-pins --live --rules rules/cube.pineye.yaml --report /tmp/pin_opt.md
```

### 3. 通过 `.epro2` 归档副本离线/无头运行

本次实机验收使用 `.epro2` 归档。工具也可接收 `.eprj3` 清单或工程目录，但在本机客户端 4.1.126 上，CUBE 目录副本打开后的页列表为空，导出返回 2。该环境请使用同版归档或上面的 `--live` 直连模式。

```bash
PYTHONPATH=src python3 -m pineye run \
  --project "/path/to/your_project.epro2" \
  --rules rules/cube.pineye.yaml \
  --report /tmp/report.md
```

### 4. 启动本地服务、MCP 与嘉立创 EDA 四按钮扩展插件（`.eext`）

1. **在嘉立创 EDA 客户端安装扩展**：打开 `设置 -> 扩展管理 -> 导入本地扩展`，选择 [extension/dist](./extension/dist) 下的 `.eext` 文件（或运行 `python3 extension/build_eext.py` 重新打包）。
2. **启动本地 Bridge（推荐，解锁完整 YAML 规则、Pin 优化与同值归一）**：
   ```bash
   PYTHONPATH=src python3 -m pineye serve --port 18421 --ignores-file .pineye-ignores.json
   ```
3. **启动本地 MCP Server（给任意支持 MCP 的 AI 客户端调用）**：
   ```bash
   PYTHONPATH=src python3 -m pineye mcp
   ```
4. **命令行直接跑四阶段复核**：
   ```bash
   PYTHONPATH=src python3 -m pineye review-schematic --live --rules rules/cube.pineye.yaml
   PYTHONPATH=src python3 -m pineye review-placement --live --rules rules/cube.pineye.yaml
   PYTHONPATH=src python3 -m pineye signoff --live --rules rules/cube.pineye.yaml
   PYTHONPATH=src python3 -m pineye optimize-cost --live
   ```

### 5. 分步导出与离线布局优化（V2 只读建议）

```bash
# 先导出含 PCB 焊盘坐标的快照
PYTHONPATH=src python3 -m pineye export \
  --project "/path/to/your_project.epro2" \
  --out-dir /tmp/cube_export \
  --include-pcb

# 运行受 PinMux 约束的引脚优化探索
PYTHONPATH=src python3 -m pineye optimize-pins \
  --netlist /tmp/cube_export/netlist.json \
  --pcb /tmp/cube_export/pcb_layout.json \
  --rules rules/cube.pineye.yaml \
  --report /tmp/pin_opt.md
```

---

## 五、 规则文件说明（`rules/cube.pineye.yaml`）

规则采用 YAML 编写，可随工程放入 Git 版本管理，主要包含 4 个区块：

1. **`connections`**：点对点连接检查（支持 `expected_net`、`forbid_nets`，以及经串联器件的 `via` 分段）。
2. **`isolated_nets`**：多端点网络隔离检查（检测多个信号是否误并到同一网络）。
3. **`bom_rules`**：BOM 物料与封装白名单（支持 `allowed_mpns`、`allowed_supplier_parts`、成对约束 `allowed_parts`、`allowed_footprints` 及 `dnp` 不贴片标记）。
4. **`pinmux_constraints`**（可选，V2 用）：显式声明允许在布局后探索重映射的引脚组（`swappable_pins`）与硬锁定引脚（`locked_pins`）。

受控贴片器件以导出的下单 BOM 字段为准。重复导出请使用新的输出目录。规则校验与只读保护的变化见 [修改说明](./修改说明.md)。

完整示例见 [rules/cube.pineye.yaml](./rules/cube.pineye.yaml)。

---

## 六、 CI 集成示例（GitHub Actions）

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

退出码非 `0` 时 CI 自动阻断并可通过 `pineye_report.md` 查看精确到**位号、引脚、预期值、实际值**的异常明细。

---

## 七、 目标验收表、可运行测试案例与目录结构

项目使用真实硬件工程 **CUBE（CH32V307 + ESP-WROOM-02D 开源桌面信息屏）** 完成基线与故障注入验收，完整说明另见 [ACCEPTANCE.md](./ACCEPTANCE.md)。

### 1. 目标验收表

| 验收目标 | 验收方法 | 预期结果 | 状态 |
| --- | --- | --- | --- |
| 正确基线全通过且确定性一致 | 对 CUBE 基线连续运行两次 `pineye check` | 退出码均为 `0`，14 项全 `PASS`，两次报告字节级一致 | 已通过 |
| 检出「串口接反」错误 | 测试副本对调 `U14.11(RXD)` 与 `U14.12(TXD)` 网络 | 退出码为 `1`，定位 `U1 -> U14` 及引脚 `97/11`、`98/12` | 已通过 |
| 检出「同封装错料」错误 | 测试副本保持 `U14` 封装不变，改为 `ESP-WROOM-02U-N4` / `C700000` | 退出码为 `1`，定位 `U14` 及错误型号/立创编号 | 已通过 |
| 只读安全与原工程零改动 | 运行 `--live-eda` 实机导出前后比对原 `.epro2` SHA-256 | 原工程指纹完全一致；直连 `--live` 模式不关闭用户窗口 | 已通过 |
| 布局后 Pin 优化探索（V2） | 对 CUBE 布局快照运行 `pineye optimize-pins` | 退出码为 `0`，输出只读建议且交叉估计由 `46` 降至 `40` | 已通过 |

### 2. 至少 3 个可运行测试案例及预期结果

#### 案例 1：CUBE 正确基线离线复核
```bash
PYTHONPATH=src python3 -m pineye check \
  --netlist examples/cube/baseline/netlist.json \
  --bom examples/cube/baseline/bom.csv \
  --rules rules/cube.pineye.yaml
```
- **预期结果**：退出码 `0`，终端输出 Markdown 报告，总状态为 `**PASS**`（`总计 14 项 | 通过 14 项 | 失败 0 项`）。样本见 [baseline_pass.md](./examples/cube/acceptance_reports/baseline_pass.md)。

#### 案例 2：CUBE 故障注入自动验收（基线 + 串口接反 + 同封装错料）
```bash
python3 scripts/run_acceptance.py
```
- **预期结果**：依次自动验证基线两次一致通过（`exit=0`）、案例 A「串口接反」失败定位到 `U1 -> U14` 引脚 `97/11` 与 `98/12`（`exit=1`）、案例 B「同封装错料」失败定位到 `U14` 错料 `ESP-WROOM-02U-N4`（`exit=1`），最后打印 `ALL ACCEPTANCE CHECKS PASSED!`。样本见 [case_a_uart_swapped_fail.md](./examples/cube/acceptance_reports/case_a_uart_swapped_fail.md) 与 [case_b_wrong_mpn_fail.md](./examples/cube/acceptance_reports/case_b_wrong_mpn_fail.md)。

#### 案例 3：V2 布局后 Pin 连接优化探索
```bash
PYTHONPATH=src python3 -m pineye optimize-pins \
  --netlist examples/cube/baseline/netlist.json \
  --pcb examples/cube/baseline/pcb_layout.json \
  --rules rules/cube.pineye.yaml
```
- **预期结果**：退出码 `0`，输出 `U1` Port E 引脚组（`PE2~PE6`）优化对比表，飞线交叉估计由 `46` 降至 `40`（`-6`），欧氏总长由 `7475.02 mil` 降至 `7469.10 mil`。样本见 [pin_optimization_report.md](./examples/cube/pin_optimization_report.md)。

#### 补充：运行全量单元测试套件（30 个用例）
```bash
PYTHONPATH=src:. python3 -m unittest discover -s tests -v
```
- **预期结果**：30 个测试方法全部通过（`Ran 30 tests ... OK`）。

### 3. 仓库目录结构

```text
.
├── README.md
├── ACCEPTANCE.md                 # CUBE 真实验证与验收说明
├── SKILL.md                      # AI Agent 调用指南（适配生态集成）
├── 修改说明.md                    # v0.1.0 -> v0.3.0 版本演进与修订记录
├── pyproject.toml
├── rules/
│   └── cube.pineye.yaml          # CUBE 工程基准规则示例
├── extension/                    # 嘉立创 EDA 专业版四按钮扩展插件
│   ├── extension.json
│   ├── js/index.js
│   ├── iframe/panel.html         # 4 按钮交互面板（红黄绿灯/忽略/API Key）
│   ├── images/logo.png
│   ├── build_eext.py             # .eext 扩展打包脚本
│   └── dist/pineye-assistant_v0.3.0.eext
├── examples/cube/
│   ├── baseline/                 # CUBE 真实导出快照（netlist.json / bom.csv / pcb_layout.json）
│   ├── acceptance_reports/       # 验收生成的基线通过与两个故障失败报告样本
│   └── pin_optimization_report.md
├── scripts/
│   └── run_acceptance.py         # 一键验收脚本（支持 --live-eda 实机导出）
├── src/pineye/
│   ├── cli.py                    # CLI 主入口
│   ├── exporter.py               # 直连活动窗口 & 副本隔离导出 + SHA-256 校验
│   ├── parsers.py                # JLCEDA JSON 网表 + UTF-16LE/UTF-8 BOM 解析
│   ├── rules.py                  # 严格 YAML 规则解析与校验
│   ├── checker.py                # V1 确定性规则断言引擎
│   ├── heuristics.py             # 通用原理图与布局启发式复核
│   ├── scoring.py                # 四阶段评分模型与红黄绿灯判定
│   ├── ignores.py                # 黄灯人工确认忽略持久化
│   ├── cost.py                   # BOM 成本与基础库/同值归一分析
│   ├── optimizer.py              # V2 布局后 PinMux 约束几何优化
│   ├── reporter.py               # 确定性 Markdown & JSON 报告生成
│   ├── ai_client.py              # 可选 OpenAI/DeepSeek 兼容增强客户端
│   ├── mcp_server.py             # 本地 STDIO MCP Server (5 tools)
│   ├── http_bridge.py            # 本地 HTTP Bridge (供 .eext 面板调用)
│   └── assets/lceda_export.js    # 嘉立创 EDA 官方 API 导出脚本
└── tests/                        # 30 个单元测试用例（unittest）
```
