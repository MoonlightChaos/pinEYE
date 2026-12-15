# 启动 PinEye 工作台

准备 Python 3.10 或更新版本，在解压的 PinEye 1.0.0 目录中运行对应脚本。

从项目的 GitHub Releases 下载 `PinEye-1.0.0.zip` 后完整解压，进入其中的 `PinEye-1.0.0` 目录即可找到启动脚本、wheel、示例和说明。单独提供的 `pineye-assistant_v1.0.0.eext` 可导入 EDA 扩展管理器，`demo.mp4` 为演示视频。发布页的 `SHA256SUMS` 列出 ZIP、wheel、扩展和视频的 SHA-256。只下载 ZIP 时，可用 PowerShell 的 `Get-FileHash PinEye-1.0.0.zip`、macOS 的 `shasum -a 256 PinEye-1.0.0.zip` 或 Linux 的 `sha256sum PinEye-1.0.0.zip` 与相应条目核对。

| 环境 | 启动并打开浏览器 | 只诊断 |
| --- | --- | --- |
| Linux、macOS 终端 | `./start.sh` | `./start.sh --check` |
| Windows PowerShell | `.\start.ps1` | `.\start.ps1 -Check` |

首次启动会在脚本所在目录创建 `.venv`。脚本优先安装同目录或 `dist/` 下的 `pineye-1.0.0-py3-none-any.whl`。源码检出也可启动，此时由 pip 使用 `pyproject.toml` 构建。基础功能依赖 PyYAML。需要从软件源获取依赖时，首次安装需要网络。离线使用可提前在脚本旁或 `dist/` 放入 PinEye wheel 和与本机 Python、操作系统匹配的 PyYAML wheel。

后续启动会核对项目虚拟环境里的 PinEye 版本和 PyYAML，匹配后直接运行 `pineye doctor`。必需组件检查通过后执行 `pineye serve --open`，终端会显示本地网址。使用期间保持终端打开，按 Ctrl+C 结束。缺少 EDA 命令、PDF 文本提取组件或模型配置时，仍可使用本地快照进行离线复核。

需要在没有 Poppler 的机器上提取 PDF 文字时，可在首次启动后安装发布 wheel 的 PDF 组件。Linux 或 macOS 使用 `.venv/bin/python -m pip install './pineye-1.0.0-py3-none-any.whl[pdf]'`，Windows 使用 `.\.venv\Scripts\python.exe -m pip install '.\pineye-1.0.0-py3-none-any.whl[pdf]'`。在源码目录中可将 wheel 参数替换为 `'.[pdf]'`。[数据手册工作流](datasheet.md)

只诊断模式不启动工作台或安装软件。若尚无项目虚拟环境，脚本会用本机 Python 检查源码或临时解包的 wheel。缺少 PyYAML 时会提示运行普通启动命令。Linux 报 `ensurepip` 或 `venv` 不可用时，请先安装发行版为该 Python 提供的 venv 组件。
