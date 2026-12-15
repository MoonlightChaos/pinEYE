# 从数据手册提取可追溯的规则候选

PinEye 可以从 UTF-8 文本或带文本层的 PDF 中摘录供电、电平、去耦、复位等候选内容。每条候选带有页码、原行和数值。规则文件需要用户单独确认后才会生成。

## 用示例手册核对一次供电范围

在仓库根目录运行。随附的 [Pulse Link 两页 PDF](../examples/datasheet/pulse-demo.pdf) 是专门编写的虚构器件测试资料。

```bash
pineye datasheet examples/datasheet/pulse-demo.pdf
pineye datasheet examples/datasheet/pulse-demo.pdf --json --report pulse-candidates.json
```

示例第 1 页的第 1 条候选是 `VDD supply voltage: 3.0 V to 3.6 V`。对照手册确认这行适用于当前型号、封装与工作条件，再从原理图确认 `U1.1` 是对应供电脚，设计网络为 `VLOGIC`，标称电压为 3.3 V。随后可以生成一份新的 YAML 规则文件。

```bash
pineye datasheet examples/datasheet/pulse-demo.pdf \
  --confirm-supply 1 U1.1 VLOGIC 3.3 --rule-out pulse-supply.yaml
pineye check --snapshot examples/pulse_link/baseline --rules pulse-supply.yaml
```

`--confirm-supply` 的四个参数依次是**候选序号、位号与物理脚号、原理图网络名、标称电压（V）**。序号对应当前这份手册的提取结果。换手册版本之后应重新提取。导出文件包含来源 SHA-256、PDF 页码、原行和该供电脚的最小/最大值；如果目标文件已经存在，命令会报错并保留原文件。

## 如何复核证据

- JSON 报告的 `pages` 为页数，`blankPages` 列出未读出文本的页。候选的 `page` 从 1 开始，`quote` 为归一化空白后的原行。纯文本用换页符 `\f` 分页。扫描 PDF 需要先进行 OCR，再校对数字、小数点和单位。
- 候选的 `kind` 是按关键词得到的分类，`approved` 初始为 `false`。人工核对时请回看表头、最小/典型/最大列、脚注、温度和电源模式。报告的 `truncated` 提示候选数或摘录长度是否达到上限。
- 确认导出需要同一行里出现单一、明确且以 V 为单位的正供电区间，标称电压须落在区间内。绝对最大额定值、输入耐压、逻辑阈值、仅一个典型值、包含多条独立范围或被截断的行保留供人工阅读。
- UTF-8 文本可直接使用。PDF 优先使用本地 Poppler 的 `pdftotext`，也可在安装 PinEye 时选用 `python -m pip install '.[pdf]'`。单文件上限为 32 MiB。

## 可选 AI 复核

`pineye datasheet 手册.pdf --ai` 会在本次操作已显式启用 AI、模型凭据已配置且有候选摘录时，把最多 50 条带页码的摘录发送到配置的模型端点。默认命令在本地提取。对于非公开手册，可以先运行默认命令查看摘录范围，再决定是否使用 AI。

`aiVerified` 对照本次实际发送的摘录核验页码、原行和带单位的数值。模型给出的工程解释仍需核对适用范围和工况。模型配置缺失、回包无法解析或引用对不上时，本地候选仍可查看。AI 回包不直接生成规则；导出仍由用户选择本地候选并指定板上的实际供电脚。
