# 固件引脚与原理图核对

给定一个 MCU 位号，PinEye 读取本次构建的引脚定义，将固件中的信号、GPIO 名、原理图网络及物理脚号逐项对照。它只读取本次指定的文件。多 MCU 工程应按目标位号分别运行。

## 在公开 CUBE 样例中核验 GPIO

CUBE 的 `ESP_EN` 信号接到主控 U1 的物理 1 脚，符号名为 `PE2`。在临时目录中创建 `demo.h`，内容如下。

```c
#define WIFI_ENABLE_Pin GPIO_PIN_2
#define WIFI_ENABLE_GPIO_Port GPIOE
```

在同一目录创建 `signals.json`，将固件符号映射到原理图网络。数组 `required` 中填写本次必须核对的**原理图网络名**。

```json
{
  "mcu": "U1",
  "aliases": {"WIFI_ENABLE": "ESP_EN"},
  "required": ["ESP_EN"]
}
```

从仓库根目录运行以下命令，将路径替换为刚创建的文件。

```bash
pineye firmware --snapshot examples/cube/baseline \
  --firmware /path/to/demo.h --firmware /path/to/signals.json --mcu U1 --json
```

正确时，`comparisons` 中的 `ESP_EN` 行显示 `expected=PE2`、`actual=PE2`、`pin=1` 和 `status=pass`。把 `GPIO_PIN_2` 改为 `GPIO_PIN_3` 后，该行应报告错脚。综合评审可用 `pineye audit` 的相同 `--firmware` 和 `--mcu` 参数。

## 输入与证据

| 输入 | 示例用途 |
| --- | --- |
| `.h`、`.hpp`、`.c`、`.cpp` | 读取形如 `FEATURE_PIN PA5` 的宏、成对的 `FEATURE_Pin GPIO_PIN_5` 和 `FEATURE_GPIO_Port GPIOA`，以及简单 `const` / `constexpr` 引脚常量 |
| CubeMX `.ioc` | 将形如 `PA5.GPIO_Label=STATUS_LED` 的用户标签与引脚对应 |
| 一个 JSON 映射文件 | 用 `aliases` 对齐源码信号与原理图网络，或通过 `pins` 直接提供当前构建的板级配置 |

JSON 中 `pins` 的键为**原理图网络**，值为目标 MCU 的 **GPIO 名**，如 `{"pins":{"ESP_EN":"PE2"}}`。这里的 `PE2` 与封装物理脚号 `1` 分别表示固件控制的 GPIO 和在板上定位的焊盘。缺少项目源码、采用动态配置或芯片 SDK 宏难以解析时，可提供从本次构建导出的显式映射，并保留对应构建版本。

报告按信号列出实际 GPIO、期望 GPIO、文件名和可获得的行号。明确不一致或缺少必查信号记为错误。遇到多个候选、动态表达式、引脚名称未知或同一 MCU 在该网上有多个物理端点时，报告会提示进一步核对。只包含连接器或显示模块的板卡可能没有可与固件对应的 MCU 端点。

静态核对覆盖指定文件中的声明。编译参数、跨文件条件宏、运行时初始化顺序、复用寄存器、外设时钟和实际烧录镜像需要构建或实机证据。存在多种硬件版本时，请选择当前变体，并把关键网络列入 `required`。
