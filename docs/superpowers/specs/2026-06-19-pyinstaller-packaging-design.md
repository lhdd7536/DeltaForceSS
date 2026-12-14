# PyInstaller 打包方案（现行实现）

> **文档状态**：本文原名《PyInstaller 打包方案》，最初写于 2026-06-19 的设计阶段。2026-12-14 已按当前 `build.bat`、`build.spec`、`packaging/runtime_hook.py`、`gui/app.py` 与 `core/utils.py` 全文校对更新，描述现行打包方式；早期设计稿原文可通过 git 历史查看（`1510968` 及更早版本）。
> 完整架构、运行方式与已知限制见 [docs/architecture.md](../../architecture.md)。

## 1. 目标与产物形态

将 GUI 程序打包为独立的 Windows 目录（PyInstaller onedir），不要求目标机器安装 Python：

- 输出目录：`dist/DeltaForceSS/`
- 入口：`gui/app.py`
- 窗口程序：`console=False`（无控制台窗口）
- 单文件：否；压缩分发时打包整个文件夹
- 产物不纳入版本控制：`/dist`、`/build` 均在 `.gitignore` 中

## 2. 前置条件

当前构建脚本针对作者本机环境硬编码，以下条件必须满足（否则需自行修改脚本/规格）：

1. **Windows + conda 环境**：`D:\Anaconda3\envs\deltaforce\python.exe`（Python 3.11）存在；`build.bat` 与该路径不匹配时会报错退出。
2. **运行依赖**：该环境中已安装 `requirements.txt` 中的依赖；`Pillow` 目前由 `pyautogui` 间接安装，`requirements.txt` 未显式列出。
3. **PyInstaller**：`requirements.txt` / `requirements-dev.txt` **均未声明**，需预先安装到该 conda 环境（`build.bat` 执行 `"%PYTHON%" -m PyInstaller build.spec`）。代码按 PyInstaller 6+ 的 `_internal` 布局搬移资源，旧版本布局可能不适用。
4. **Tesseract-OCR 源目录**：`dist/Tesseract-OCR/` 必须已存在并包含 `tesseract.exe` 与 `tessdata/chi_sim.traineddata` 等文件。该目录被 `.gitignore` 忽略、不在仓库中；**干净 clone 不能直接构建**。`build.spec` 的 `datas` 直接引用它。
5. **Tcl/Tk 源目录**：`D:\Anaconda3\envs\deltaforce\Library\lib\tcl8.6` 与 `tk8.6` 存在（`build.spec` 会将其作为 `_tcl_data`/`_tk_data` 打包）。
6. **从仓库根目录运行**：`build.spec` 用 `PROJECT_ROOT = os.getcwd()` 定位输入；`build.bat` 内的相对路径（`build`、`dist\DeltaForceSS` 等）也依赖 CWD。先 `cd /d H:\GithubProjects\DeltaForceSS`，再执行 `build.bat`。脚本本身没有 `cd /d %~dp0`。

## 3. 构建流程

`build.bat`：

1. 设置 `PYTHON=D:\Anaconda3\envs\deltaforce\python.exe`；不存在则打印错误、`pause`、`exit /b 1`。
2. 清理旧输出：删除 `build\` 与 `dist\DeltaForceSS\`；**保留** `dist\Tesseract-OCR\`（构建输入）与其他分发 zip。
3. 执行 `"%PYTHON%" -m PyInstaller build.spec`；失败则 `pause`、`exit /b 1`。
4. PyInstaller 6+ 默认把 `datas` 放到 `dist\DeltaForceSS\_internal\`，脚本随后把 4 项移动到 EXE 同级：
   - `_internal\Tesseract-OCR` → `dist\DeltaForceSS\Tesseract-OCR`
   - `_internal\data` → `dist\DeltaForceSS\data`
   - `_internal\config.yaml` → `dist\DeltaForceSS\config.yaml`
   - `_internal\user_config.yaml` → `dist\DeltaForceSS\user_config.yaml`
5. 列出输出目录并 `pause`，不自动压缩/发布。

`build.spec` 关键内容：

| 项 | 当前值 / 说明 |
|----|---------------|
| `PROJECT_ROOT` | `os.getcwd()` |
| `CONDA_ENV` | `D:\Anaconda3\envs\deltaforce`（硬编码） |
| PATH 修正 | 把 `CONDA_ENV\Library\bin` 加到 PATH 前部，确保找到正确的 Tcl/Tk DLL |
| `TCL_LIB` / `TK_LIB` | `CONDA_ENV\Library\lib\tcl8.6`、`tk8.6`，作为 `_tcl_data`/`_tk_data` 打包 |
| `Analysis` 入口 | `gui/app.py`，`pathex=[PROJECT_ROOT]` |
| `datas` | `config.yaml`、`user_config.yaml`、`data/`、`dist/Tesseract-OCR/`、`_tcl_data/`、`_tk_data/` |
| `hiddenimports` | `win32com`、`win32api`、`win32gui`、`win32process`、`win32con`、`keyboard`（其中 `win32com`/`win32api` 当前无直接 import，为历史保留） |
| `runtime_hooks` | `packaging/runtime_hook.py` |
| `excludes` | `tkinter.test`、`PIL.ImageShow` |
| `EXE` / `COLLECT` | `name='DeltaForceSS'`、`console=False`、`upx=False`、`debug=False` |

`packaging/runtime_hook.py`：把 `sys._MEIPASS/_tcl_data`、`_tk_data`（若存在）设为 `TCL_LIBRARY`/`TK_LIBRARY` 环境变量，供冻结后的 tkinter 找到 Tcl/Tk 脚本库。文件末尾针对 `_MEIPASS/tcl8.6`、`tk8.6` 的备用分支与当前 `build.spec` 的打包目录名不一致，正常不会命中，属历史兼容代码。

注意：`build.spec` 头部注释仍写着 `conda run -n deltaforce pyinstaller build.spec`，`build.spec` 的注释/包名用法与当前 `build.bat` 直接调用 `python -m PyInstaller` 不一致；**实际入口以 `build.bat` 为准**。

## 4. 产物结构

```text
dist\DeltaForceSS\
├── DeltaForceSS.exe          # GUI 主程序（无控制台）
├── _internal\                # Python 运行时、依赖库、_tcl_data/_tk_data 等
│   ├── python311.dll
│   └── ...
├── config.yaml               # 物品/坐标/OCR 配置（外部可编辑）
├── user_config.yaml          # 用户队列、调度/调试/补货配置（外部可编辑）
├── data\
│   └── accounts.yaml         # 多账号与 WeGame 配置（外部可编辑）
├── Tesseract-OCR\            # OCR 引擎（外部资源）
│   ├── tesseract.exe
│   └── tessdata\...
└── log\                      # 运行后生成：失败截图 / debug 截图（dash_page 每轮可能清空）
```

- `_internal\` 是运行必需的，不能删除；对外分发应打包**整个 `dist\DeltaForceSS` 文件夹**。
- “只替换 `DeltaForceSS.exe` 即可升级”并不保证成立：exe 与 `_internal` 中的依赖、Tcl/Tk 数据强耦合；跨版本或依赖变化时应整体替换程序文件，仅保留用户的外部配置（`config.yaml`、`user_config.yaml`、`data/`、`Tesseract-OCR/`，按需迁移）。`dist/` 下的历史 zip 未由构建脚本自动生成。
- 仓库自带的 `data/accounts.yaml` 是作者本机示例（`wegame_path`、账号坐标、`estimated_end` 等）；分发前应替换为使用者自己的数据。`data/last_update_date.txt` 是已删除的 `daily_fetcher` 留下的本地缓存（gitignore，不影响运行），发布时不应携带。

## 5. 运行时资源定位与日志

- `core.utils.project_root()`：源码模式为仓库根；`sys.frozen` 为真时为 `sys.executable` 所在目录（即 EXE 所在目录）。`config.yaml`、`user_config.yaml`、`data/accounts.yaml`、`log/`（`cs.OUTPUT_DIR`）均基于此定位，因此 EXE 模式下启动 CWD 不影响这些读取。
- 例外：`gui/app.py` 的早期日志路径按 `gui/app.py` 自身的 `__file__` 上两级计算 `log/app.log`（`open(..., 'w')`，每次隐藏控制台启动时截断）；不是 `project_root()`。源码模式下该路径即仓库根 `log/app.log`；冻结后 `__file__` 位于 PyInstaller 的 `_MEIPASS`，实际落点未在此仓库实机复核。
- 隐藏控制台时 `sys.stdout` 为 `None`，`gui/app.py` 在创建 `MainWindow` 前将 stdout/stderr 重定向到 `log/app.log`，避免启动早期 `print` 抛 `ValueError`。`MainWindow.__init__` 构建完成后把 stdout/stderr 换成 `_StdoutRedirector`（GUI 日志队列），此后所有 `print`（含工作线程/多账号）进入单账号页“运行日志”，不再写入 `app.log`。
- `core.config_store.setup_output_directory(cs.OUTPUT_DIR)` 在 `debug_mode=True` 时每轮 `dash_page` 开头执行 `shutil.rmtree(log)` + 重建；`is_main_page()` 失败截图在 debug 关闭时也会写入 `log/`（`cs.OUTPUT_DIR` = 项目根 `log/`，EXE 下为 EXE 同级 `log/`）。`gui/app.py` 的 `app.log` 按 `__file__` 计算路径：按 PyInstaller 6 onedir 惯例，冻结后入口位于 `_MEIPASS/gui/app.py`，上两级是 `_internal`，即 `app.log` 推算落在 `_internal/log/app.log`，与被清空的 EXE 同级 `log/` **很可能不是同一目录**；该落点未实机复核，不应假定一定存在目录占用冲突。
- Tesseract：`config_store` 导入时按 `user_config.TESSERACT_PATH`（原样路径，相对路径按 CWD）→ `project_root()/dist/Tesseract-OCR/tesseract.exe` → `project_root()/Tesseract-OCR/tesseract.exe` 顺序解析。命中哪一档取决于启动 CWD 与配置值：CWD 为 EXE 同级时通常第一档（相对配置 `Tesseract-OCR\tesseract.exe`）命中；CWD 不同时配置路径通常不存在，回退到 EXE 同级 `Tesseract-OCR`。若都找不到，保留配置原字符串。`core.replenishment` 导入时另行不带配置调用 `resolve_tesseract_path()`，只按后两档定位，找到时覆盖 `pytesseract` 命令。纯补货（进程未导入 `config_store`）时自定义 `TESSERACT_PATH` 不生效；一旦本进程跑过制造并导入 `config_store`，全局命令会被配置值覆盖，之后的补货 OCR 也会沿用。详见 [architecture.md 第 7 节](../../architecture.md#7-运行环境与资源定位)。

## 6. 使用方式

1. 将整个 `dist\DeltaForceSS\` 解压/复制到**纯英文路径**（Tesseract 及部分依赖对非 ASCII 路径敏感），目录名建议保持 `DeltaForceSS`。
2. 按需修改同级的 `config.yaml`、`user_config.yaml`、`data/accounts.yaml`。
3. 建议以管理员身份运行 `DeltaForceSS.exe`（全局热键、向游戏窗口发送输入等操作在部分环境下需要）；若热键注册失败程序会自动降级为窗口内快捷键，详见 GUI 日志。
4. 程序启动 GUI；日志显示在单账号页“运行日志”，启动最早的输出（若走隐藏控制台重定向）在 `log/app.log`。
5. 需要排查识别时可在 GUI 开启“调试模式”（写入 `user_config.yaml`，生效时机见下）后重新运行；`debug_mode=true` 每轮会清空 `log/`。

## 7. 验证与已知限制

- 本次文档校对**没有重新执行打包**，也没有启动 `dist/` 中的 EXE 验证；以上基于 `build.bat`、`build.spec`、`packaging/runtime_hook.py`、`gui/app.py` 与 `core/utils.py` 的静态核对。
- `build.bat` / `build.spec` 硬编码了 `D:\Anaconda3\envs\deltaforce`、Python 3.11、Tcl/Tk 路径；在其他机器/环境打包需改这两处。
- 构建依赖未入库的 `dist/Tesseract-OCR/`，且 PyInstaller 未在 requirements 声明；见第 2 节。
- `debug_mode` / `hotkey` / `TESSERACT_PATH` 都是启动或首次导入时读取；在 GUI 中修改后需要重启程序才生效（首次启动自动化前修改 `debug_mode` 可在首次导入时生效）。
- `gui/app.py` 的 app.log 路径与 `project_root()` 不一致，冻结后实际落点未复核；详见第 5 节（推测通常位于 `_internal/log/`，与被清空的 EXE 同级 `log/` 不同目录）。如需可靠验证，应在目标 EXE 上实际开启 debug 跑一轮。
- 其他运行限制（分辨率白名单、GUI 坐标采集的 1920×1080 基准、调度/看门狗行为等）见 [architecture.md 第 9 节](../../architecture.md#9-已知实现限制与注意点)。
