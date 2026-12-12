# HoshiMew 第三方组件与资源

[MIT](LICENSE) 适用于本项目的原创代码。游戏、模组、美术、第三方服务和下列组件保留各自的许可。发行二进制前请保留所使用版本随附的版权声明和许可文件。Windows 构建在安装根目录保留 Electron、Chromium 的许可，在 resources/backend/_internal 下保留 Python、NumPy、Pillow 的许可。

| 组件 | 用途 | 上游 |
| --- | --- | --- |
| Electron、Chromium、Node.js | 桌面窗口和运行环境 | [Electron](https://github.com/electron/electron)、[Node.js](https://github.com/nodejs/node) |
| electron-builder、NSIS | Windows 安装包 | [electron-builder](https://github.com/electron-userland/electron-builder)、[NSIS](https://nsis.sourceforge.io/) |
| Python、SQLite、PyInstaller | 本地服务、工程存储、封装 | [Python](https://www.python.org/)、[SQLite](https://sqlite.org/)、[PyInstaller](https://pyinstaller.org/) |
| Pillow、NumPy | 图像处理 | [Pillow](https://github.com/python-pillow/Pillow)、[NumPy](https://github.com/numpy/numpy) |

## 彩虹岛 SPF 可选支持

公开源码与默认构建不包含第三方 SPF 程序、原版归档、游戏贴图或本机历史按钮标注。MC 和散装 LDT、PNG 不需要这些程序。

如有权使用 [latale-tools-rust](https://github.com/mago960806/latale-tools-rust) v0.0.5，可在上游源码的 examples 目录放入本仓库的 [cvoice_overlay.rs](latale_workbench/tools/cvoice_overlay.rs)，按上游环境构建。需要的命令为 `cargo build --release --bin latale-spf --example cvoice_overlay`。将生成的 latale-spf.exe 与 cvoice_overlay.exe 放入独立的可信目录，设置用户环境变量 `GAME_TRANSLATOR_SPF_TOOLS` 为该目录的绝对路径，重启应用。请单独确认相关程序的使用和分发条件，勿将本地配套文件直接加入公开发行包。

## 模型与图标

Ollama、Codex、OpenCode 等均由用户自行安装或配置。模型调用可能产生费用，翻译内容可能发送到第三方。星喵形象为本项目使用生成式 AI 设计，图标文件位于 universal_translator/web/hoshimew.png 和 universal_translator/app.ico。项目与游戏或模型提供商没有官方隶属关系。
