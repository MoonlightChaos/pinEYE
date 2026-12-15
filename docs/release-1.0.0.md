# PinEye 1.0.0 · 在本机完成 PCB 投板前复核

下载 `PinEye-1.0.0.zip`，解压后在 Windows PowerShell 运行 `.\start.ps1`，在 Linux 或 macOS 运行 `./start.sh`。需要 Python 3.10 或更新版本。第一次安装可能需要联网获取 PyYAML。也可以安装单独的 wheel，运行 `pineye serve --open`。使用 EDA 面板时，请同时导入新版 `.eext`。

## 一分钟试用

1. 打开 CUBE 公开样例，在 PCB 风险地图搜索 `U14`，再到固件引脚页查看四条示例声明。
2. 在「导入工程」载入 Pulse Link。完整的虚构样例得到 `GO`。保持规则不变，在「投板签核」选择 `tx-only` 后重跑。缺少接收器 U2 会触发 `NO_GO`。
3. 载入故障版本，查看「版本差异」中 U2.2 从 PULSE 变为 GND 的记录。导出独立 HTML 或复检用 JSON。

## 更新内容

- 分别展示设计健康度、规则覆盖和签核证据。补齐关键端点不贴装、DRC 确认跨对象误用、网络改名后 PCB 未同步的检查。
- 支持电路模块识别、上电前网络复核、去耦焊盘距离、实测线长与差分长度差检查。
- 核对固件静态引脚声明，比较贴装方案，按同一检查范围追踪整改任务。
- 从带文字层的 PDF 或文本提取手册候选。可选模型只在明确启用后参与，供电规则仍需人工选择后单独导出。

## 使用范围

样例可完全离线使用。实际工程采集已在嘉立创 EDA 专业版 4.1.126 单板工程副本上验证。规则覆盖和五项签核证据都不能代替实物验证。线长需同版布线测量，GPIO 静态分析不能确认运行时配置。手册提取可使用 Poppler 或 `pineye[pdf]`，扫描件须先 OCR。

[使用说明](https://github.com/MoonlightChaos/pinEYE/blob/v1.0.0/README.md) · [验收方法](https://github.com/MoonlightChaos/pinEYE/blob/v1.0.0/ACCEPTANCE.md) · [演示视频](https://github.com/MoonlightChaos/pinEYE/releases/download/v1.0.0/demo.mp4)

#嘉立创EDA AI生态热身赛
