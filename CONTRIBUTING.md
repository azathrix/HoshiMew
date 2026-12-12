# 参与 HoshiMew

开发环境使用 Windows x64、Python 3.14 和 Node.js。请先阅读 [工程说明](universal_translator/README.md) 与 [安全说明](SECURITY.md)。

1. 使用独立虚拟环境，执行 `python -m pip install -r requirements.txt` 和 `npm ci --prefix universal_translator`。
2. 在根目录执行 `python -m unittest discover -s tests`。测试使用临时目录、合成样本和模拟模型。不要带入真实令牌、玩家数据或游戏文件。
3. 本地界面调试可用 `python -m universal_translator.server --port 0 --data .build/dev`。只在本机使用，退出时终止调试服务。Windows 安装包由 `npm run build:win --prefix universal_translator` 构建。
4. 新读写器请覆盖扫描、同版本增量、占位符、已有中文、构建回读。UI 修改请附脱敏截图，并检查窄面板及键盘操作。

## 游戏插件

源码调试默认直接加载两个游戏插件。要验证空白安装与升级流程，在启动调试服务前设置 `$env:HOSHIMEW_PACKAGED_PLUGINS='1'` 并使用独立的测试数据目录。测试完成后在新的终端运行常规回归测试。

发行插件的文件由 `game_plugins/<id>/plugin.json` 显式列出。保留已有游戏和读写器 ID。修改已发布的插件时递增其独立版本号，运行以下命令，连同源码一起提交 `registry/` 中生成的清单及 ZIP。禁止用同一版本号发布不同内容。

```powershell
python -X utf8 game_plugins/package_plugins.py
python -X utf8 game_plugins/package_plugins.py --check
```

## 官网与桌面版

静态官网位于 `site/`，无需构建。发布者可在确认页面和截图不含个人数据后，从主分支执行 `git subtree push --prefix site origin gh-pages`，将该目录发布到 GitHub Pages。首页优先使用最新正式版的下载链接，更新版本时同步维护页面中的回退链接。

桌面程序版本号需同步更新 `package.json`、锁文件、启动页和手册。在 `release-notes/` 写入对应版本说明。推送与版本号一致的 `vX.Y.Z` 标签会触发 Windows 测试和打包。发布任务核对安装包和 `latest.yml` 的 SHA-512 后，上传 EXE、blockmap 和清单到 GitHub Releases。仅在获得发版授权后推送标签。

提交 PR 时说明问题、影响的读写器、复现步骤、验证结果与兼容性。贡献的原创代码采用本项目 MIT 许可。请勿提交游戏安装文件、工具二进制、工程数据库、模型响应或未经许可的素材。
