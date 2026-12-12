# 参与 HoshiMew

开发环境使用 Windows x64、Python 3.14 和 Node.js。请先阅读 [工程说明](universal_translator/README.md) 与 [安全说明](SECURITY.md)。

1. 使用独立虚拟环境，执行 `python -m pip install -r requirements.txt` 和 `npm ci --prefix universal_translator`。
2. 在根目录执行 `python -m unittest discover -s tests`。测试使用临时目录、合成样本和模拟模型。不要带入真实令牌、玩家数据或游戏文件。
3. 本地界面调试可用 `python -m universal_translator.server --port 0 --data .build/dev`。只在本机使用，退出时终止调试服务。Windows 安装包由 `npm run build:win --prefix universal_translator` 构建。
4. 新读写器请覆盖扫描、同版本增量、占位符、已有中文、构建回读。UI 修改请附脱敏截图，并检查窄面板及键盘操作。

提交 PR 时说明问题、影响的读写器、复现步骤、验证结果与兼容性。贡献的原创代码采用本项目 MIT 许可。请勿提交游戏安装文件、工具二进制、工程数据库、模型响应或未经许可的素材。
