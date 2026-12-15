# 按贴装版本签核

同一套 PCB 可以装出不同功能。Pulse Link 的 `full` 版贴装发射器 U1 和接收器 U2，`tx-only` 版只贴 U1。主 BOM、原理图、焊盘和 DRC 共用一份快照。两个版本能否实现同一条功能要求，要分别运行规则。[贴装方案](../examples/variants/pulse-link.yaml) · [示例工程](../examples/pulse_link/)

```sh
pineye variants --snapshot examples/pulse_link/baseline --variants examples/variants/pulse-link.yaml
pineye variants --snapshot examples/pulse_link/baseline --variants examples/variants/pulse-link.yaml --before full --after tx-only
pineye signoff --snapshot examples/pulse_link/baseline --rules examples/pulse_link/rules.yaml --variants examples/variants/pulse-link.yaml --variant full --require-go
```

将最后一条命令的 `--variant` 改为 `tx-only`，原有脉冲通路 `pulse_path`、接收器供电 `logic_supply` 和 IO 电平 `pulse_level` 都会报出 U2 未贴装，结论为 `NO_GO`。如果产品本来就只有发射功能，应为这一版声明实际需要满足的规则。

## 贴装方案

- 独立 YAML 使用 `version: 1`。在 `variants` 中给每个版本命名，使用 `populate` 或 `dnp` 列出要改变状态的位号。空映射 `{}` 继承主 BOM。
- `required` 列出所有版本都必须贴装的器件。`optional` 列出允许随版本改变的位号。省略 `optional` 时，从各版本声明的位号推导可选清单。可选与必装重叠、同版重复声明或必装件被设为 DNP 都会报错。
- 主 BOM 应含各版本可能使用的全部受控位号。每次都从主 BOM 计算新的单板清单。合并行按位号拆开，贴装用量为 1，DNP 用量为 0。变体指令不会修改快照文件。
- `connections` 默认要求功能路径的起点和终点贴装。如需检查预留焊盘上的铜网，可在这条连接规则显式设 `require_populated: false`。串联路径中的器件仍需贴装。隔离规则一直检查实际铜网。供电脚和 IO 电平的目标是已装器件。

## 签核报告

| 维度 | 如何读数 |
| --- | --- |
| 设计健康度 | 从 100 分起，每个错误扣 20 分，每个未处理警告扣 5 分，最低为 0。缺证据与缺设计规则分别体现在后两项。接入的硬件和固件问题参与健康度、灯号及投板结论。 |
| 规则覆盖 | 报告可执行的连接、隔离、物料、供电、IO 规则数，以及被引用的物理脚、网络、BOM 位号占各自总数的比例。交换组仅约束布局建议。 |
| 证据完整度 | 计入网表、BOM、PCB 布局、SCH DRC 和 PCB DRC，各占一项。完整有效的违规报告也计为已提供，同时其违规会进入健康度和签核结论。 |

健康度 100 且证据 5/5 时，若没有可执行的设计意图规则，结论仍为 `CONDITIONAL_GO`。启用 `--require-go` 后，这种结果在 CI 返回 1。红灯给出 `NO_GO`。有明确约束且全部必要证据齐备、所有红黄灯均已处理时可得到 `GO`。工程师可结合各维度的明细判断本次检查覆盖了哪些功能。

SCH DRC 黄灯的人工确认关联到工程、规则、消息、页与图元标识。本地工程副本导出时，若清单和布局提供一致的板卡 UUID，使用 EDA 类型、工程名和板卡 UUID 关联签核记录。其他输入沿用工程 ID。复制工程另作新项目时请改名，以区分共用板卡 UUID 的副本。同样的消息出现在另一个器件上需要重新确认。缺少可定位图元的警告会保留为待处理。旧版本确认的 SCH DRC 黄灯在新指纹下需复核一次。

## 网络改名后的复核

`pineye diff` 的改名项会显示新版 PCB 上已同步的物理端点数。只改原理图时，例如 ESP_RXD 两个脚都仍接旧网，报告会给出 0/2 并列出 U1.97、U14.11 的实际网络。只改一个焊盘时显示 1/2。新版 PCB 缺失时显示待核对。JSON 的 `renameSync` 保留逐脚结果，便于在改版评审中追踪。
