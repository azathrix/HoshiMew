<p align="center"><img src="universal_translator/web/hoshimew.png" alt="星喵" width="136"></p>

# HoshiMew · 星喵译坊

🐾 AI-powered game localization editor with automatic translation, image localization, terminology management and extensible plugins. | 星喵译坊 · 开源 AI 游戏汉化工具

面向游戏汉化的 Windows 桌面编辑器。以整个游戏或整合包为工程，统一管理文本、图片、术语和翻译记录。

**HoshiMew** is an AI-assisted game localization editor for Windows. Scan a modpack, translate missing strings, review images and build a Simplified Chinese localization package.

[官方网站](https://azathrix.github.io/HoshiMew/) · [Windows 下载](https://github.com/azathrix/HoshiMew/releases/latest) · [插件仓库](registry/) · [用户手册](universal_translator/README.md) · [开发与贡献](CONTRIBUTING.md) · [隐私与安全](SECURITY.md) · [MIT](LICENSE)

## 支持范围

| 来源 | 读取 | 输出 |
| --- | --- | --- |
| Minecraft | 模组、资源包、KubeJS 资源目录、FTB Quests、GUI 图片 | 中文资源包和任务配置 |
| 彩虹岛韩服 | SPF、LDT、界面图、旧译文 | 散装资源或 CVOICE 覆盖包 |
| 自定义格式 | Python 读写器插件 | 由插件定义 |

编辑器只提供一个 Windows 安装包。按需安装游戏插件，可同时使用多个插件。彩虹岛韩服插件支持加密 SPF，无需另装工具。仓库不含游戏文件、模型或密钥。

## 使用

1. 安装 [Windows x64 编辑器](https://github.com/azathrix/HoshiMew/releases/latest)，在「插件仓库」安装所需的游戏插件。也可[下载官方 ZIP](registry/) 后从本地安装。新建工程时分别选择工程目录和游戏目录。
2. 在工程设置里配置文本模型并试译。可选 OpenAI 兼容接口、Ollama、LM Studio，或已安装的 Codex、OpenCode、Ollama CLI。图片识别和编辑需要对应的视觉和图片服务。
3. 点击「一键汉化」，确认范围、费用估算和校对方案。已有译文优先保留，可以按条目重译。
4. 展开任务查看译图和结果。先检查生成的汉化包，确认后再「构建并应用」。保留工程和备份可用于增量更新和还原。

## 工程与扩展

游戏插件的读写器和封包逻辑分别位于 [彩虹岛](game_plugins/latale/) 与 [Minecraft](game_plugins/minecraft/)。编辑器统一管理工程、条目、术语、模型调用和任务。接入新的散装文本格式可参考[读写器插件示例](universal_translator/README.md#开发者读写器)。

## 从源码构建

在 Windows x64 上使用 Python 3.14、Node.js 24 或更高版本。请在独立虚拟环境中执行。

```powershell
python -m pip install -r requirements.txt
python -X utf8 -m unittest discover -s tests
npm ci --prefix universal_translator
npm run build:win --prefix universal_translator
```

安装包输出到 `universal_translator/dist/`。仅翻译和分发你有权处理的内容。提交问题前请清理截图中的密钥、私人文件路径与游戏数据。
