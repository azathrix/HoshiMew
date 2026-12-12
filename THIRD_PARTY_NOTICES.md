# HoshiMew 第三方组件与资源

[MIT](LICENSE) 适用于本项目的原创代码。游戏、模组、美术、第三方服务和下列组件保留各自的许可。发行二进制前请保留所使用版本随附的版权声明和许可文件。Windows 构建在安装根目录保留 Electron、Chromium 的许可，在 resources/backend/_internal 下保留 Python、NumPy、Pillow 的许可。

| 组件 | 用途 | 上游 |
| --- | --- | --- |
| Electron、Chromium、Node.js | 桌面窗口和运行环境 | [Electron](https://github.com/electron/electron)、[Node.js](https://github.com/nodejs/node) |
| electron-builder、NSIS | Windows 安装包 | [electron-builder](https://github.com/electron-userland/electron-builder)、[NSIS](https://nsis.sourceforge.io/) |
| electron-updater | 编辑器版本检查、下载和安装 | [electron-builder](https://github.com/electron-userland/electron-builder/tree/master/packages/electron-updater) |
| Python、SQLite、PyInstaller | 本地服务、工程存储、封装 | [Python](https://www.python.org/)、[SQLite](https://sqlite.org/)、[PyInstaller](https://pyinstaller.org/) |
| Pillow、NumPy | 图像处理 | [Pillow](https://github.com/python-pillow/Pillow)、[NumPy](https://github.com/numpy/numpy) |

## 彩虹岛 SPF 格式

彩虹岛韩服插件的 [SPF 读写实现](game_plugins/latale/spf.py) 使用 Python 与 NumPy。格式互操作参考了 [latale-tools-rust v0.0.5 的 SPF 模块](https://github.com/mago960806/latale-tools-rust/tree/v0.0.5/src/spf)。本项目不分发该工具，编辑器和插件运行时均无需该工具。仓库内的 [Rust 示例](game_plugins/latale/tools/cvoice_overlay.rs) 仅供历史工作流参考，不进入插件包。

请自行取得有权使用的游戏数据。发行包和插件包不含游戏归档、贴图和本机历史按钮标注。

## 模型与图标

Ollama、Codex、OpenCode 等均由用户自行安装或配置。模型调用可能产生费用，翻译内容可能发送到第三方。星喵形象为本项目使用生成式 AI 设计，[透明原图](brand/hoshimew.png)用于生成 [Web Logo](universal_translator/web/hoshimew.png) 和 [Windows 图标](universal_translator/app.ico)。项目与游戏或模型提供商没有官方隶属关系。
