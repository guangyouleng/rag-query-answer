# AITrain

AITrain 是单机桌面知识库。双击应用即可管理文档、进行多会话流式问答，以及逐题练习。应用自动启动本机文档处理和检索服务，资料、索引、会话与作答通过 SQLite 和本机文件目录保存。

## 使用

- 打开左下角的「模型设置」，选择 DeepSeek，填写 API Key 后保存。后续请求使用新设置。API Key 保存到当前用户数据目录的私有 `model.json`。
- 初次打开可使用本地演示模式。演示模式可离线入库、预览、检索和试用练习，生成摘录和按文字匹配判分。DeepSeek 模式会联网发送问题和命中的片段，资料入库和检索在本机进行。
- 问答输入框按 Enter 发送，练习输入框按 Enter 提交，两处都用 Shift+Enter 换行。流式回答在对话底部自动跟随。向上查看历史时，可以用「回到底部」重新跟随。
- 问答和智能练习默认从全部知识库检索。文档管理页可以选择知识库，按库查看和上传文件。
- 在「智能练习」点击「开始练习」直接出题。可选填主题，留空时做综合练习。左侧记录可继续未作答的题目，或通过行右侧的「···」删除练习及其作答和评分。
- 在「文档管理」点击文件，可在右侧预览。PDF 按原版面逐页显示，DOCX 保留表格行列，Markdown 按格式排版，TXT 显示分页文本。确认删除文档后清理原文件与索引，历史问答和练习记录保留。
- Windows 安装版默认将数据库、原文件及设置存到 `%LOCALAPPDATA%\AITrain`。运行源码时，如果项目已有私有 `server.toml`，应用会沿用其中配置的 SQLite 库与原文件目录。可通过 `AITRAIN_DATA_DIR` 指定其他本机数据目录。

## Windows 打包

1. 在装有 **Windows x64 Python 3.11 或更新版本**的虚拟机中，双击项目根目录的 [Build-EXE.bat](Build-EXE.bat)。脚本用 Python 自带的 `venv` 创建 `.venv-windows`，自动安装依赖并构建。首次需要连接 Python 包源。支持通过 `AITRAIN_BUILD_PYTHON` 显式指定 `python.exe` 路径。 [Python venv 文档](https://docs.python.org/3/library/venv.html)
2. 便携版输出到 `dist\windows\AITrain`。分发时保留整个文件夹，运行 `AITrain.exe`。打包脚本会用隔离的临时数据目录自动试启动一次。启动失败时，查看 `build\windows\build.log` 最后的启动测试记录。
3. 便携版构建成功后，双击同一目录的 [Build-Setup.iss](Build-Setup.iss)，在 Inno Setup 6.3 或以上版本手动选择 **Build → Compile**。输出为 `dist\windows\installer\AITrain-Setup-x64.exe`。安装器默认安装到当前用户的 `%LOCALAPPDATA%\Programs\AITrain`，并创建开始菜单入口。 [Inno Setup 6.3 发行说明](https://jrsoftware.org/files/is6.3-whatsnew.htm)

便携版和安装版都包含本机运行依赖、空白设置模板和图标。用户数据和 API Key 由应用在本机单独保存。程序和安装包使用 [Windows 图标](packaging/windows/aitrain.ico)，原图为 [PNG](packaging/windows/aitrain.png)。

## 本机开发

```bash
conda env create --prefix ./.conda --file environment.yml
conda activate ./.conda
python desktop_main.py
```

```bash
python -m pytest -q
AITRAIN_TEST_LOOPBACK=1 QT_QPA_PLATFORM=offscreen python -m pytest -q
QT_QPA_PLATFORM=offscreen python desktop_main.py --smoke-test
```

后两条检查需要允许绑定临时本机端口。

[架构设计稿](docs/architecture.md)
