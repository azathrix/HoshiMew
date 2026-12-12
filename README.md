<p align="center"><img src="universal_translator/web/hoshimew.png" alt="星喵" width="136"></p>

# HoshiMew · 星喵译坊

🐾 AI-powered game localization editor with automatic translation, image localization, terminology management and extensible plugins. | 星喵译坊 · 开源 AI 游戏汉化工具

面向游戏汉化的 Windows 桌面编辑器。以整个游戏或整合包为工程，统一管理文本、图片、术语和翻译记录。

**HoshiMew** is an AI-assisted game localization editor for Windows. Scan a modpack, translate missing strings, review images and build a Simplified Chinese localization package.

[用户手册](universal_translator/README.md) · [开发与贡献](CONTRIBUTING.md) · [隐私与安全](SECURITY.md) · [MIT](LICENSE)

## 支持范围

| 来源 | 读取 | 输出 |
| --- | --- | --- |
| Minecraft | 模组、资源包、KubeJS 资源目录、FTB Quests、GUI 图片 | 中文资源包和任务配置 |
| 彩虹岛 | LDT、界面图、可选 SPF 工具 | 散装资源或 CVOICE 覆盖包 |
| 自定义格式 | Python 读写器插件 | 由插件定义 |

彩虹岛加密 SPF 扫描及封包需要[另行配置本地工具](THIRD_PARTY_NOTICES.md)。仓库不含游戏文件、模型或密钥。

## 使用

1. 使用 Windows x64 安装包，选择独立的工程目录和游戏目录。
2. 在工程设置里配置文本模型并试译。可选 OpenAI 兼容接口、Ollama、LM Studio，或已安装的 Codex、OpenCode、Ollama CLI。图片识别和编辑需要对应的视觉和图片服务。
3. 点击「一键汉化」，确认范围、费用估算和校对方案。已有译文优先保留，可以按条目重译。
4. 展开任务查看译图和结果。先检查生成的汉化包，确认后再「构建并应用」。保留工程和备份可用于增量更新和还原。

## 从源码构建

在 Windows x64 上使用 Python 3.14、Node.js 24 或更高版本。请在独立虚拟环境中执行。

```powershell
python -m pip install -r requirements.txt
python -X utf8 -m unittest discover -s tests
npm ci --prefix universal_translator
npm run build:win --prefix universal_translator
```

安装包输出到 `universal_translator/dist/`。仅翻译和分发你有权处理的内容。提交问题前请清理截图中的密钥、私人文件路径与游戏数据。
