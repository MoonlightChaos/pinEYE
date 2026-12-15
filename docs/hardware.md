# 硬件模块、上电前、去耦和高速信号复核

硬件分析读取同一版的原理图网表、单板 BOM 和可选 PCB 布局，输出带器件位号、物理脚号及定位坐标的发现。用 [CUBE 约束示例](../examples/hardware/cube_constraints.json) 可以检查特定供电脚的去耦和差分对，用 [Pulse Link 约束示例](../examples/hardware/pulse_constraints.json) 可以复核装配变体要求。示例中的距离和长度上限仅用于演示，实际工程请填写自己的设计约束。

## 输入

| 可选字段 | 如何填写 | 可以核验的内容 |
| --- | --- | --- |
| `required_populated` | 本版实现功能必须贴装的位号数组，如 `["U1","U2"]` | 必装位号被标为 DNP、缺少网表或 BOM 证据 |
| `rails` | 每项填 `net`，可以加参考地 `ground`、一个 `source`、多个 `loads`。每个端点均使用 `{"designator":"U1","pin":"1"}` | 来源与负载实际接网、供电或地脚悬空、已列装零欧电阻把供电短接到参考地 |
| `decoupling` | 每项填 `designator`、物理脚号字符串 `pin` 和 `max_distance_mil`。可指定电容位号数组 `capacitors`、地端距离上限 `max_return_mil` | 同电源及同参考地的贴装候选、电容和 IC 对应焊盘的距离及供电端是否兼容同层 |
| `differential_pairs` | 每项填 `id`、`positive`、`negative`，可加 `max_skew_mm`、`max_length_mm` | 两侧端点及实际支路长度，计算绝对长度差 |
| `high_speed` | 每项填 `net` 和 `max_length_mm` | 单端信号的实际布线长度超限 |
| `routes` | 实际布线测长数组，每项填 `net`、`length_mm`，可加 `source` 记录报告来源 | 有测量数据的支路才产生长度和长度差结果 |

选择物理引脚时保留导出的脚号，如 `"A12"`。距离 `mil` 沿用 EDA PCB 快照的焊盘坐标单位，走线测量统一使用毫米。相同网络只接受一条完整测量，分段或多点网络请先在 EDA 工具中按约定范围测量。脚号、坐标和长度来源分别保留在结果中。

## 如何读结果

**功能模块**根据命名、器件属性与接线拓扑给出候选。I²C/SPI/UART 的互补网络须有至少两个共同器件，连接了片选、数据/命令和串行时钟的 SPI 屏可单独识别。模块还涵盖模拟/数字音频、并行显示、晶振、MCU 及其供电/复位外围。稳压器注明线性稳压且具有输入、输出和地时归为 LDO。SW/LX 接到外部电感时可标记开关电源候选。每项给出 `confidence`、`evidence`、涉及位号及网络。高/中是启发式证据级别；模块清单描述电路拓扑，装配要求在当前变体中单独声明。

**上电前**的红灯可追溯到明确声明或图纸与 BOM 中的冲突。供电脚悬空和装配证据不足会提示人工核对。软件读取设计文件，板上实际电压、限流表现、焊接质量和电源时序仍需台架测量。

**去耦**按每个 IC 供电脚寻找二端电容，检查电源、参考地、贴装状态及 PCB 焊盘网络。自动筛选支持 BOM 中带单位的 100 pF 至 10 µF 候选，指定 `capacitors` 可覆盖自动容值范围。地端距离取目标器件同一参考地网络最近的焊盘。指定 `max_return_mil` 后，优先选择两项距离都满足的候选。不同供电脚可能共用同一候选，匹配本身不证明数量充足。输出距离为平面焊盘直线距离，实际回流还取决于过孔、铺铜和叠层。

**高速信号**可显式声明差分对，也可从成对命名推断候选，例如 `USB_DP/USB_DM`、`ETH_RXP/ETH_RXN`。两侧器件不对称为复核提示，串联元件分段时尤其需要核对。没有完整的已布线测量时，差分长度差保持 `null`，即使两侧都有 PCB 焊盘坐标。在单支路已有长度时仍会检查该支路的独立上限。测长数据来自调用者选取的同版 PCB。传播时延、阻抗、参考平面和过孔效应需要另外的布线或叠层证据。

**证据不足时的签核**　明确设置了线长、差分长度差或去耦距离上限，但缺少对应测量时，`audit` 保留黄灯。未设上限的自动识别候选仅作提示。硬件专项命令按阻断错误返回非零，要求全部通过时请在综合命令使用 `--require-go`。

## 离线调用

```bash
pineye hardware --snapshot examples/cube/baseline --constraints examples/hardware/cube_constraints.json
```

如有同版走线实测表，可加 `--routes routes.csv`。仓库的 [格式示例](../examples/hardware/route_format.csv) 使用虚构网络名，仅演示列结构。

在仓库根目录安装 PinEye，或以 `PYTHONPATH=src` 运行以下 Python 代码。

```python
import json
from pathlib import Path

from pineye.hardware import analyze_hardware
from pineye.parsers import parse_bom_csv, parse_netlist_json

base = Path("examples/cube/baseline")
report = analyze_hardware(
    parse_netlist_json(base / "netlist.json"),
    parse_bom_csv(base / "bom.csv"),
    json.loads((base / "pcb_layout.json").read_text(encoding="utf-8")),
    json.loads(Path("examples/hardware/cube_constraints.json").read_text(encoding="utf-8")),
)
print(report["summary"])
print(report["differential_pairs"])
```

也可从 CSV 导入走线测量。表头为 `net,length_mm`，可加 `source`。读取后将 `parse_route_csv(text)` 的结果赋给约束的 `routes` 字段，函数位于 `pineye.hardware_constraints`。[CSV 格式示例](../examples/hardware/route_format.csv) 中的两条数据和网名均为虚构格式样例。

报告包含 `modules`、`findings`、`decoupling`、`differential_pairs`、`high_speed`、`summary` 和 `evidence`。有唯一对应焊盘时，发现中的 `x/y/layer` 对应物理焊盘；仅定位到器件时使用布局中已有的中心坐标。缺少坐标时保留 `null`。
