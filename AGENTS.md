# AGENTS.md

本文件为 AI 编码助手 / 开发者在此仓库中工作时提供指导和上下文。

- 当前实现的**完整设计说明**见 [docs/architecture.md](docs/architecture.md)（流程、配置参考、已知限制）；本文是工作速查与约定，两者若与源码不一致，**以源码为准**并请同步修订。
- 面向使用者的说明见 [README.md](README.md) / [readme.en.md](readme.en.md)。
- 设计/历史资料见 [docs/](#文档与设计资料)。
- 校对基线：2026-12-14，提交 `1510968` 及其后的工作树（当时仅文档改动）。若源码行为已变化，请更新本文与 `docs/architecture.md`。

## 项目概述

Delta Force 三角洲行动 自动化制造脚本。支持：

1. **单账号制造** — 截图 → OCR 文字识别 → 模拟鼠标键盘操作，自动完成游戏内制造流程
2. **多账号批量制造** — 通过 WeGame 账号切换，按顺序登录多个账号分别执行制造流程
3. **每日自动补货** — 多账号模式下，钛合金/高级燃料固定每日 2:00 定时检查或手动触发补货
4. **两种自动关机方式** — 多账号控制面板一次性三选一：A 制造完成后关机；B 制造完成且 2:00 补货完成后关机。“制造完成”= 下一轮预约时间（现有 `_calc_next_cycle_time()`），不再是脚本轮结束立刻关机

另有：tkinter GUI（默认入口）、PyInstaller EXE 打包。

## 运行环境

- **Python**: 3.11 (conda env: `deltaforce`，路径 `D:\Anaconda3\envs\deltaforce`)
- **OS**: Windows only（使用 pywin32、keyboard、pyautogui、psutil、PIL ImageGrab 等）
- **Tesseract-OCR**: 由 `core.utils.resolve_tesseract_path()` 定位：配置路径（**原样判断，相对路径按 CWD**）→ 项目根 `dist/Tesseract-OCR/tesseract.exe` → 项目根 `Tesseract-OCR/tesseract.exe`。仓库自带的 Tesseract 位于被 `.gitignore` 的 `dist/Tesseract-OCR/`
- **运行依赖**: `conda run -n deltaforce pip install -r requirements.txt`；测试还需 `requirements-dev.txt`（pytest）。注意：`requirements.txt` 未显式列出 `Pillow`（由 pyautogui 间接安装），未列 `PyInstaller`；`beautifulsoup4` 是已删除 `daily_fetcher` 的遗留依赖，当前代码无引用
- **打包**: 需要环境中已安装 PyInstaller；`build.bat` / `build.spec` 硬编码了本机 conda 路径，详见 [打包设计](docs/superpowers/specs/2026-06-19-pyinstaller-packaging-design.md)

## 运行方式

### 默认启动：GUI 模式

```bash
set PYTHONIOENCODING=utf-8
D:/Anaconda3/envs/deltaforce/python.exe gui/app.py
```

GUI 基于 tkinter，包含：
- **单账号**标签页：启动/停止、状态灯（红=停止/绿=运行/橙=正在停止）、调试模式勾选、快捷键提示、四部门制造配方只读下拉框、保存配方、运行日志（含“清空日志”）
- **多账号**标签页：账号列表、控制面板（启动全部/停止、循环执行、循环间隔、自动执行至时、补货配置与手动补货、关机方式 A/B 下拉 / 取消关机）、WeGame 可滚动配置区
- 多账号日志也输出到单账号页的日志框

### 后台 CLI 模式（仅调试用）

```bash
set PYTHONIOENCODING=utf-8
D:/Anaconda3/envs/deltaforce/python.exe main.py
```

CLI 下无 GUI、无多账号；`python main.py` 不导入 `core.wegame_switcher`，因此 `pyautogui.FAILSAFE` 仍是默认 `True`（见“关键机制”）。

### 打包为 EXE

```bash
cd /d H:\GithubProjects\DeltaForceSS
build.bat
```

`build.bat`：检查 `D:\Anaconda3\envs\deltaforce\python.exe` → 清理 `build\` 与 `dist\DeltaForceSS\`（保留 `dist\Tesseract-OCR\`）→ `"%PYTHON%" -m PyInstaller build.spec` → 将 `_internal\` 中的 `config.yaml`、`user_config.yaml`、`data`、`Tesseract-OCR` 移到 EXE 同级 → `pause`。

> **构建前提**：必须从仓库根目录运行（`build.spec` 用 `os.getcwd()`，`build.bat` 也是相对路径）；`dist/Tesseract-OCR/` 必须已准备好（被 gitignore，干净 clone 没有）；需预装 PyInstaller（requirements 未声明）；硬编码 conda 环境路径。详见 [打包设计](docs/superpowers/specs/2026-06-19-pyinstaller-packaging-design.md)。
>
> **资源定位**：`core.utils.project_root()` 源码模式=仓库根、EXE 模式=EXE 所在目录；`config.yaml`、`user_config.yaml`、`data/accounts.yaml`、`log/`（`cs.OUTPUT_DIR`）均基于它。例外：`gui/app.py` 的 `log/app.log` 按 `app.py` 的 `__file__` 上两级计算（源码模式即仓库根 `log/`）。
>
> **日志**：隐藏控制台时 `gui/app.py` 先把 stdout/stderr 指向 `log/app.log`（`open('w')`，每次启动截断）；`MainWindow` 构造完成后换成 `_StdoutRedirector`（GUI 日志队列），此后所有 `print` 都进入日志面板，不再写 `app.log`。
>
> 打包相关文件：`build.spec`（入口 `gui/app.py`、`datas` 含 `_tcl_data`/`_tk_data`、`runtime_hooks` 指向 `packaging/runtime_hook.py`、`console=False`、`upx=False`）、`packaging/runtime_hook.py`（设置 `TCL_LIBRARY`/`TK_LIBRARY`）。注意 `build.spec` 头部注释仍写 `conda run ...`，与实际 `build.bat` 不一致，实际以 `build.bat` 为准。

### 关闭程序

```bash
# 查看 Python 进程
tasklist //fi "IMAGENAME eq python.exe"

# 强制关闭所有 Python 进程（GUI 和后台任务）
taskkill //f //im python.exe

# 或按 PID 单独关闭
taskkill //f //pid <进程ID>
```

> 注意：Windows 下在 git-bash 中使用 `taskkill` 时参数前需加双斜杠 `//` 避免路径转换；`pkill` 在 Windows git-bash 中可能无效。

## 架构速查

代码按职责收敛为 `core/` 包：`utils`（共享工具）、`config_store`（配置与全局状态）、`vision`（截图/图像）、`ocr`（识别/匹配）、`automator`（单账号业务流程）、`wegame_switcher`（WeGame 窗口与点击导航）、`replenishment`（补货）、`debug_capture`（独立调试截图捕获）、`anchors`（登录链模板/ROI/OCR 语义锚点）、`foreground_watch`（登录链前台切换事件监听）、`tesseract_runtime`（pytesseract 子进程无控制台补丁）、`round_report`（单轮制造的严格结果，不依赖截图/OCR）、`power_control`（自动关机目标计算、Windows `shutdown.exe` 后端与一次性预约状态机）、`shutdown_batch`（关机批次 A/B 纯状态机）。`assets/anchors/` 放锚点模板（PNG，由 `build.spec` 打进 `_internal/assets/anchors`）。`main.py` 为薄壳（重导出 `core.automator.main` 与蜂鸣/滚动/异常，另含调试函数和 CLI 入口），`gui/` 为界面，`tests/` 为 pytest，`scripts/` 为未入库的旧 OCR 实验，`packaging/` 为打包钩子。

深入细节（每一步的返回值、边界、GUI 线程时序）见 [docs/architecture.md](docs/architecture.md)。以下是维护时最常踩到的要点。

### 单账号模式（`core/automator.py` + `main.py`）

主循环 `main(stop_event=None, status_callback=None, single_cycle=False)`：

1. 入口 `cs._global_stop_event = stop_event`；`win32gui.FindWindow('UnrealWindow', '三角洲行动  ')` **只在进入循环前查一次**。
2. 每轮：`high_beep()`（后台线程播放，不阻塞）→ 可中断休眠 0.5s → `ShowWindow(SW_RESTORE)` → `set_screen_resolution()`（只接受 `1920x1080`、`2560x1440`、`3840x2160`，否则抛 `IncorrectResolution`）→ 缩放 `departments_coords` → `_wait_for_dashboard(8.0)`（**就绪即走**：每 0.45s 用 `is_main_page(attempts=1, save_fail_shots=False, save_debug=False)` 探测，命中立即继续；8s 超时返回 False 交给 `dash_page` 复检；停止返回 None 则退出。取代原先固定 6s）→ `update_wait_list()` → `dash_page(skip_main_page_check=ready)` → **再次** `update_wait_list()` → `status_callback(remain_times, cs.wait_list)` → `single_cycle` 则返回 → 可中断休眠 3s → `remain_time = (min(remain_times) if remain_times else 0) + 30` → `print_restart_info()` → `low_beep()`（同样异步）→ 可中断休眠 `remain_time`。
3. `_interruptible_sleep(seconds)`：`calc_jitter` 后 `stop_event.wait`，返回 `True`=已停止。`main`/`dash_page`/`list_page_operation` 检查返回值；`craft`/`buy_material`/`initalize_preparation`/`scroll_down_x4` **忽略**返回值 → 停止不是硬中断，需等当前点击/购买序列结束到检查点。
4. `status_callback`：正常一轮 `dash_page()` 后回调；`stop_event` 非空时的通用异常路径回调 `([0,0,0,0], 全 None wait_list)`；`IncorrectPageError` 与 `single_cycle=True` 的异常路径**不回调**。
5. 异常：`IncorrectPageError` → 蜂鸣、打印；`single_cycle` 直接返回，否则 30s 后重试。其他异常：`single_cycle` 返回；`stop_event is not None` 回调后返回；CLI 则 `input()` 等回车后退出。

**页面检测 `is_main_page(attempts=2, save_fail_shots=True, save_debug=True, verbose=True)`**：`--psm 7 -l chi_sim` OCR `tech_dep_region` 是否含“技术中心”；默认最多 2 次、无间隔；`save_fail_shots=True` 时失败无论 debug 是否开启都保存 `main_page_fail_full` 全屏图与 `main_page_fail_region` 区域彩色图到 `log/`，返回 False，`dash_page()` 抛 `IncorrectPageError`；`save_debug=False` 不写调试图、`verbose=False` 不打印每次 OCR 行（供 `_wait_for_dashboard` 轮询）。

**仪表盘 `dash_page(skip_main_page_check=False)`**：debug 时先清空重建 `log/` → 校验主页面（`skip_main_page_check=True` 表示调用方已确认就绪、跳过）→ 灰度截图 → 状态 `-1` 完成 / `-2` 空闲 / `>0` 剩余秒（边界 `0` 不属于 -1/-2、不计入 `valid_timer_count`，最终按占用中打印并追加 0）→ 首轮：`-1` 无论队列都点击 + 空格收集，若 `wait_list[dep]` 非空再点开列表；`-2` 且有队列则打开列表。最多 3 轮重试（每轮先等 5s；`valid_timer_count` 为 0 则整轮跳过），只处理不在 `processing_department` 的部门。**重试里的“新完成”分支无条件标记已处理、忽略 `list_page` 返回值**；“新空闲”分支检查返回值。最终返回 `remain_times`：`-1` → 0；`-2` 且 `wait_list[dep]` 非空 → 0；`-2` 且队列空 → **不追加**；其余（含 `>0`、`0`）→ 秒数。返回列表**不保证 4 项**，顺序依赖 YAML `dash_page` 键顺序；提前停止返回 `[]`。

**列表 `list_page()` / `list_page_operation()`**：`wait_list[dep]` 的实际结构为 `[category, target_name]`；按 `OCR_factors[dep]` 阈值用 `fuzz.ratio` 匹配 `departments[dep][category]`。每轮先检查 `cells[0]` 与上次顶部的相似度（`>= factor` 且**上次**顶部不含“侧置”）判定“未找到”；然后遍历所有 cell 取唯一最佳匹配，`match == target and score >= factor` 时 `craft((x, y_offset+y), department)`；无命中滚轮 4 次，最多 100 轮，超时/停止发 `esc` 返回 False。

**制造/材料**：
- `craft()`：点击物品 → 1s → `initalize_preparation()`；材料齐则点击 `build_position` → 3s → `write_user_config(department)` → `esc` → 1s → True；不齐则 `esc` → 1s → False。不校验建造按钮点击结果；不传 `department` 不消耗队列。
- `find_buy_state()`：全屏 `binary` 截图中 `buy_points` 两块 36×36 区域的白色像素占比 `>= 0.05` 返回索引（0/1），否则 -1。
- `buy_material()`：价格区域 `combined_binary` OCR 最多 11 轮；前 10 轮识别到价格就点击 `price_position` 并等 3s；第 11 轮仍有价格则 `esc` 返回 -1；某轮 `price is None` 直接返回 None。**实际只返回 -1/None，不会返回 int/0**（docstring 已过时）。
- `initalize_preparation()`：不缺料返回 True；否则点击 `buy_positions[buy_state]`（注意检测用 `buy_points`、点击用 `buy_positions`）→ 3s → `buy_material()`；`price == -1` 仅打印；`price == 0` 分支**不可达**；`price is None` 不打印不发 `esc`；最后重检缺料并返回是否 `== -1`。无法购买的材料能否判为不足取决于重检结果，没有额外成功校验。

**部门状态/OCR**：
- `department_status()`：裁 `free` 区 → `OCR_is_free_with_text()`（**一次** `-l chi_sim` OCR 后与“空闲中”做 `fuzz.ratio`，`> 60` 得 `is_free=True`，同时返回原始文本供 DEBUG 行使用，不受 `debug_mode` 控制）→ `is_free` 为真返回 -2，否则继续；再 OCR `timmer` 区（`--psm 7`，白名单 `0123456789:`），原始严格空串 → None，仅空白 strip 后为 `''`，两者最终都在 `time_to_seconds()` 解析失败后返回 -1；`time_to_seconds()` 按 `:` 拆**恰好 3 段**（失败 → None → -1）；可解析返回秒数；不校验范围。
- `OCR_item_name()`：使用 `OCR_configs[dep]`，“番”→“盔”，debug 打印。`best_match_item()`：输入 strip，严格 `>` 取最高分（并列取先），无命中 `(None,0)`。`OCR_price()`：`--oem 3 --psm 6`，删除非数字，空 → None，可返回 0。
- `vision.screenshot()`：PIL `ImageGrab.grab` → BGR `original` → 灰度 → Otsu；`final_thresh = max(otsu, 50)`，全屏再 `-10`；`binary` 用该阈值；`combined_binary` 用红色通道**固定阈值 128** 异或；`original` 返回 BGR。`save_debug=True`（默认）时 debug 下任何 type 都保存 4 张调试图；`save_debug=False` 供就绪轮询等高频截图场景使用（保存的 combinedBinary 用红色通道 Otsu，仅观察）；`cropImage` debug 保存 `cropped`；`match_list_items` debug 保存 `list_lines`。`match_list_items()` 用 Canny + Hough 水平线 + `cut_by_lines`（`minArea` 实际比较 `cell.size` 像素总数）；边界见 architecture 第 2.6 节。

### 多账号模式（`gui/account_panel.py` + `core/wegame_switcher.py`）

以 `AccountPanel` 为入口，按 `data/accounts.yaml` 中 `enabled` 为真的账号顺序执行；`_run_one_cycle()` 逐账号完成“激活 WeGame → 登录导航（步骤 1–9）→ 一轮制造（步骤 10）→ 退出游戏（步骤 11）→ 退出 WeGame”。

- **激活 WeGame** `activate_wegame()`：先最多 6 次（约 1s 间隔）按 `wegame.exe` 进程的可见窗口查找（优先标题含 wegame）→ 找到则 `bring_to_foreground(..., require_exact_hwnd=True)`（WeGame 仅前台 hwnd 等于主窗口才算成功，排除同 PID 的 `#32770 "no_active_wnd"` 等窗口；成败均继续）+ 0.5s 返回句柄。找不到 → `exit_wegame()` 强杀 + 1s → 等 7s → 路径（配置值，空/不存在时 `_find_wegame_path()`：运行中进程 exe → Program Files 常见路径 → `C:\wegame` → D–H 盘 `\Tencent\wegame\wegame.exe`）→ `os.startfile` → 最多 12 次（约 2s/次）查窗口；找到后等 3s → 置前 → 等 2s 返回；约 24s 未见窗口返回 None。
- **导航 `_login_and_navigate(account, wg_cfg, skip_step9=False, wegame_hwnd=None)`**：登录链等待已改为 `core/anchors.py` 的画面锚点轮询（`_wait_for_anchor` 未命中后按 interval 抖动休眠，默认 0.5s；步骤6 模式标签加载轮询传 1.0s；超时/停止返回 False 并中止后续点击）：步骤1前 `check_login_button` → 可选步骤1后 `check_account_list_open`（暗像素占比 >0.75 **且** 登录按钮模板分 <0.70，即下拉面板遮住按钮）。**步骤1点击补点**：`_run_one_cycle`/`_run_replenish_cycle` 把 `activate_wegame` 返回的 `wegame_hwnd` 传入；点击前前台若不是该主窗口（典型是同 PID 的 `no_active_wnd`），记录点击前后前台 hwnd；若点击前 != `wegame_hwnd` 且点击后 == `wegame_hwnd`（首击只激活了主窗口），先确认 `check_account_list_open` 仍未展开（含 1s 渲染宽限，避免把已展开的面板点关），再补点一次并进入原有 15s 锚点等待。→ 步骤2后 `check_login_ready`（**只要求登录按钮模板 ≥0.88**；下拉面板暗像素占比仅用于调试，深色登录背景可达 0.71，不能再用 <0.50 判收起）→ 步骤3后 `check_game_app_tile` → 步骤4 `click_game_app` 后 `detect_launch_button_state` 判定右下角按钮：`launch` 直接按原路径点击；`update` 时先 `login_05_before_click_update` 并 `click_launch_btn` 点一次开始更新，`_wait_for_game_update_ready` 每约 3s 轮询（`_user_stop` 可中断）：`find_window` 出现即视为更新后自动启动、跳过第二次点击；否则等按钮恢复 `launch` 后再 `login_05_before_click_launch` 并点一次启动；期间“更新/更新中/暂停/继续”等任何非 `launch` 状态都只等、不重复点击；`wait_game_update` 默认 3600s（缺失/非法/≤0 回退），超时打印最后 OCR 结果并 `anchor_timeout` 快照（extra.anchor=`game_update`）后返回 False。`launch_start` 从真正点击启动或发现自动启动的游戏窗口时起算（不含更新等待），然后以 `wait_game_launch` 秒为窗口出现预算轮询 `find_window`（若已自动启动则跳过此轮询）；找到窗口后不再等满配额，改用 `win32gui.IsWindowVisible` 1s 抖动轮询等窗口可见；可见后 `_ensure_game_foreground`（若 `_game_is_foreground(hwnd)` 已为真直接返回，不再走 `bring_to_foreground` 的 1s 等待，否则反复 `bring_to_foreground` 并校验前台，超时/失败→False，不 OCR）。模式锚点等待共用 `load_deadline = launch_start + wait_game_launch + game_anchor_timeout`（每次 `mode_attempt` 重算剩余预算，`_wait_for_anchor(..., interval=1.0)` 未命中后约 1s 再试），总预算耗尽→False。只有游戏窗口在当前前台（同 hwnd/同 PID）时才对整屏做 `check_mode_label`：OCR 找“烽火地带”（PSM11 1.0×、未确认再 1.5×；候选放大 2× PSM6 合并成完整词、fuzzy≥85），用 OCR 框中心点击**一次**（**不再使用 `mode_btn_pos`**，也不再双击）。**前台校验覆盖 OCR 前后和点击瞬间**：`_check_mode_label` 在 OCR 前验前台，OCR 完成后再验一次；若耗时约 3s 的 OCR 期间 WeGame 弹窗抢走前台，则作废本次命中并重试（必要时重新 `bring_to_foreground`）。外层 `mode_attempt` 最多 3 次：OCR 后、`_capture` 后都再验前台，命中后在点击前再次校验前台；点击一次后直接转入大厅状态等待（`click_game_mode` 不再固定 sleep，若点击后前台被抢则转入状态等待）。**后续大厅/弹窗/菜单锚点也都有前台门禁**（`_detect_game_state_for(hwnd)`、`_check_menu`）；`_wait_for_game_lobby` 在前台丢失时最多每秒尝试一次重新置前。2026-12-15 的误点根因是 OCR 完成后未复核前台：OCR 前的游戏截图命中，3.3s 后前台已变成 WeGame/桌面；**事后那张 WeGame 页面截图并不含“烽火地带”，对它重新 OCR 返回 None**。步骤7 `_wait_for_game_lobby(name, timeout, hwnd=hwnd)`：`popup_continue` 模板命中优先 → 每次 `press_space()` 一次、最多3次；`lobby_hud` 连续两次命中才通过；`unknown` 继续等；超时 20s → False。步骤8 `_tab_and_wait_main_menu(name, timeout, hwnd=hwnd)`：`press_tab()` 后等 `topnav_teqinchu` 模板；超时则按当前状态：弹窗→关闭并等大厅后重试 Tab，仍是大厅→重试 Tab，unknown 或前台非游戏→False，最多2次。WeGame 锚点超时固定 15s、游戏锚点超时固定 20s、菜单锚点超时固定 10s（`WEGAME_ANCHOR_TIMEOUT` / `GAME_ANCHOR_TIMEOUT` / `MENU_ANCHOR_TIMEOUT`，定义在 `gui/account_panel.py`）；旧的 `wait_before_app` / `wait_before_space` 已废弃，GUI 不显示且代码不读取；步骤9 `skip_step9=False` 才点击 `dash_entry_pos`。
- **步骤 10**：`main(stop_event, status_callback=_capture_callback, single_cycle=True)`；回调把 `remain_times` 存闭包并往 `main_window.status_queue` 放 `(remain_times, wait_list)` 元组（`MainWindow._poll_loop` 只认 `None` 哨兵，元组被丢弃；完成时间用闭包变量）。`main` 现在另返回 `core.round_report.ManufacturingReport`（拍照时间、按部门名映射的最终状态、最终队列是否非空、本轮启动的部门；停止/异常/部门缺失为失败状态）；完整状态由 `dash_page(..., department_states=...)` 在最终检查时提供，不能由会省略“空闲且无队列”部门的旧 `remain_times` 列表反推。该报告只用于日志诊断与“制造步骤是否正常”的判定，不参与关机时刻计算，也不替换旧 `estimated_end`。完成后 `valid_times = [t for t in latest_remain_times[1:] if t > 0]`，`min` 正值 → `now + 秒数` 的 `%H:%M` 写入 `estimated_end`，否则写 `'—'`；每个账号处理完即 `_save_accounts()`。**固定排除下标 0，假定为 tech**；`dash_page` 列表可能缩短导致错位（见限制）。
- **步骤 11 / 退出**：`wg_cfg.get('exit_method', 'taskkill')` 传给 `_exit_game()`；`exit_game(method='alt_f4')` 底层默认是 `alt_f4`，支持 alt_f4 / wm_close / taskkill，未知 method 静默无操作；`_exit_game()` 最多轮询 30s（每轮 jitter_sleep(1)）等待窗口消失，超时再 taskkill；随后 `exit_wegame()` + `_wait_check(3)`。
- **失败判定 `_cycle_has_failure`**：WeGame 激活失败、导航失败、外层异常、或至少 2 个账号有有效 `estimated_end` 且分钟差跨天修正后 > 480（8h）。`main(single_cycle=True)` 内部异常/`IncorrectPageError` **不置失败标志**，通常写 `'—'`。仅预约模式（`_is_monitoring` 且 `loop_var.get()` 且未停止）重试，`_retry_count` 最多 3 次，重试在 finally 里调用 `_start_one_cycle(round_id=self._power_round_id)` 新起线程并 `return`（沿用同一关机轮次，不重绑、不执行追加补货）；重试耗尽（>3）后不清计数，只有进入 `else` 分支（无失败，或非预约重试条件：非监控、未勾选循环执行、已停止）才清零，因此之后再次失败可能不再重试。
- **预约调度（“循环执行”）**：`loop_var` 不持久化。勾选时若 `_is_running`（正在跑一轮）只打印“预约将在本轮完成后生效”并返回，**不启动监控**，事后也不会补启。否则启动 `_schedule_thread`。监控循环：读取启用账号 → 下次时间 = 所有有效 `estimated_end` 中“今天该时刻”的最晚值 + 1 分钟，已过则 +1 天；无有效值则 `time.time() + loop_interval`（默认 28800）→ 可中断等待（每约 0.5s 检查 `_user_stop`/`loop_var`/`_schedule_dirty`，dirty 时重算）→ 到点后若 `now_hour <= auto_run_until_hour` 自动执行，否则 `messagebox.askyesno`（选否：`_abort_batch_without_manufacture()` 后退出监控）→ `_handle_manufacture_due()` → 等本轮结束；有活动关机批次时进入 `_wait_until_batch_finished()`（批次结束/取消前不再排下一轮），否则循环。`_stop_scheduler`（停止/F8）只置停止标志，不清 `loop_var`；取消勾选只停监控，不影响已启动的看门狗；预约等待期间停止按钮禁用。
- **F8/全局热键**：`MainWindow` 启动时读取 `hotkey`（默认 f8），`keyboard.add_hotkey`（全局），失败降级窗口 `bind`；1s 节流；回调 `after(0)` 到主线程。逻辑：单账号 worker 存活 → 停止单账号；`account_panel._is_running`（**仅正在执行的一轮**）→ `_stop_scheduler`；否则启动单账号。**仅预约等待时按 F8 会启动单账号，而不是停止预约**；`_start_automation` 只拒绝正在执行的一轮。
- **自动关机：A / B 两种方式（`core/power_control.py` + `core/shutdown_batch.py`）**：控制面板一次性三选一下拉（关闭 / A 制造完成后 / B 制造完成且 2:00 补货完成后），状态仅内存。选中后只绑定之后新开始的一轮制造（`armed`；当前已运行的不追溯）。**“制造完成”= 现有 `_calc_next_cycle_time()` 得到的下一轮预约时刻 `T_C`**：`_run_one_cycle` 脚本成功结束后算出（各启用账号 `estimated_end` 最晚值 +1 分钟，已过顺延次日；无有效值用 `now + loop_interval`），到 `T_C` 才 `finish_round`；不再用固定 8h30，也不是脚本轮结束立刻关机。关机时刻 = 最后条件满足时刻 + `GRACE_SECONDS(300)`。A 只等 `T_C`（2:00 自动补货照旧跳过；不设 `_replenish_after_cycle`）。B 还要 `T_R`（选中时之后第一个本地 02:00；`auto_replenish.enabled` 关闭则无补货义务）：`T_R < T_M` 时先补货→(超时则立即)制造→等 `T_C`；`T_M < T_R ≤ T_C` 时 `T_R` 只挂待办、`T_C` 后追加补货；`T_C < T_R` 时制造完等到 `T_R` 补货；同刻补货优先，一个批次只一轮制造。纯状态机在 `core/shutdown_batch.py`（`next_action()` → start_replenish/start_manufacture/finish/wait、`next_deadline()`、`succeeded()`）；面板用 `_batch_lock` + `_batch_job` 串行泵（`_handle_manufacture_due`/`_handle_replenish_due`/`_pump_shutdown_batch_locked`），`_begin_power_round` 在每批首项任务启动时只 `begin_round(batch_id)` 一次、`round_id` 即批次 id；`_shutdown_batch_timer_loop` 等 `T_C`；`_run_one_cycle` 重试链最终终结时才结算，成功等 `T_C`、失败/停止 `finish_round(success=False)` 不关机；`_run_replenish_cycle` 新增失败标志（WeGame 激活/导航/补货异常/停止/无账号），B 失败即整批不关机。批次成功/失败（`_power_auto_closed`）后监控停下、停补货；预约监控在批次等待期间保活但不排下一轮。未提交时改回“关闭”或取消循环执行/弹窗选否（若还没有制造轮）→ 撤销/批次失败不关机；`bound` 时不能直接换 A/B；`scheduled` 后只能“取消关机”（`/a`），计划随程序关闭/崩溃保留。关闭窗口 `_prepare_power_close()` 清未提交批次并唤醒定时器。`armed/bound` 仍阻止单账号/手动补货。详见 [docs/architecture.md 3.8](docs/architecture.md#38-自动关机a-制造完成后--b-制造完成且补货完成后)。
- **GUI 写回**：`_save_accounts()` 把内存 `accounts`+`wegame` 整体写回 `accounts.yaml` 并置 `_schedule_dirty=True`；`_save_wg_config()` 保存 6 个坐标、2 个等待（`wait_game_launch`、`wait_game_update`）、`loop_interval`、`wegame_path`，**不写 `exit_method`**；`_start_scheduler` 会先调 `_save_wg_config()`（失败不阻断启动），若在监控则 `loop_var.set(False)`，然后启动一轮并**无条件新建** watchdog。预约监控每轮开头 `_load_accounts()` 重读文件，会丢弃未保存的界面修改。
- **账号对话框**：名称、点击坐标 + 3 秒获取、向下滚轮次数（0–10 仅提示，不校验范围）、完成时间 + “当前时间”/“清空”；**无启用字段**（新增恒启用，编辑保留原值）。`parse_end_time` 接受空/`—`/`-`/`--` → `''`，`H:MM` 自动补零、全角冒号兼容、范围 00:00–23:59。`'—'` 在编辑框显示为空，不改直接确定会写回 `''`。手工完成时间会被下一轮实际运行覆盖。

### 自动补货模式（`core/replenishment.py` + `AccountPanel`）

- **触发**：看门狗 `_replenish_watchdog` 只在“启动全部”（`_start_scheduler`，每次新建）或成功进入预约监控（`_start_schedule_monitor`，仅无存活看门狗时；若勾选“循环执行”时正在跑一轮，则既不启监控也不启看门狗）后存在；只打开 GUI 不会自动补货。看门狗循环睡到下一个本地 02:00（`_wait_check`，仅认 `_user_stop`），醒来重读 `user_config.auto_replenish.enabled`；关闭则跳过并 `_void_shutdown_batch_replenish()`；否则调 `_handle_replenish_due()`：**B 批次**（waiting/due）纳入关机批次状态机（制造未开始/已完成→补货；制造脚本中/等 `T_C`→挂待办、`T_C` 后追加）；**A 批次**仍跳过；无批次时保持原规则（`_power_auto_closed` 或非 idle 跳过；`_is_running` 则置 `_replenish_after_cycle=True`，否则 `_start_replenish_cycle()`）。没有 2:00–5:00 窗口。取消“循环执行”不会停看门狗；若批次还缺制造轮则 `_abort_batch_without_manufacture()` 撤销/失败；点“停止”只把 `_user_stop` 置 True（使看门狗退出）；之后的“启动全部”/预约到点/手动补货/新一轮启动会把它重新置 False。
- **手动补货**：`_start_replenish_cycle()` 拒绝 `_is_running`，并要求关机控制器为 `idle`（`armed/bound/scheduling/scheduled` 均拒绝）；显式手动补货会清 `_power_auto_closed`。不检查 `enabled`、不检查单账号、不停预约监控；阈值/数量直接取 GUI 变量。补货轮不置 `_cycle_has_failure`、不重试、不写 `estimated_end`、不消费 `_replenish_after_cycle`；新增本地 `failed` 只用于 B 批次判断是否成功。看门狗醒来若 `_power_auto_closed` 置位或控制器非 `idle`（且无 B 批次）则跳过，不置 `_replenish_after_cycle`。
- **补货轮 `_run_replenish_cycle`**：`_load_accounts()` → 启用账号 → 读 GUI 阈值/数量 → 从 `config.yaml` 读原始 `replenish_coords` → 逐账号：`activate_wegame` → 等 3s → `_login_and_navigate(..., skip_step9=True)` → `do_replenish_materials(coords, threshold, qty)`（异常仅打印）→ `_exit_game(exit_method)` → `exit_wegame()` → 等 3s；结束 `exit_wegame()`。本地 `failed` 会在无启用账号、WeGame 激活失败、导航失败、补货异常、外层异常或用户停止时记真；finally 调 `_finish_replenish_job(not failed and not _user_stop)`：B 批次内 → `on_replenish_finished(ok)` 后继续泵（可能启动制造或收尾）；批外 → 原 `after(0, _on_scheduler_stopped)`。
- **`_replenish_after_cycle`**：只在 `_run_one_cycle` 的 finally 被消费（在重试判断之后；若触发重试会 return 延后到重试轮）。若 2:00 正在跑的是手动补货轮，标记会留到下一次制造轮结束。
- **`do_replenish_materials(coords, threshold, quantity)`**：步骤 9–12 导航（部门标签 → 军需处 → 医疗部门 → 收集品）；顺序处理钛合金、高级燃料：点击材料 → 1s → 按材料自己的 `quantity_region` 缩放截屏（PIL+灰度+Otsu+`--psm 7` 数字白名单，失败→0）→ `>= threshold` 跳过；否则点 `increase_btn` `quantity` 次（各 0.3s）→ `fill_btn`（1s）→ `buy_btn`（1s）→ 再点 `buy_btn`（2s）。两材料后**无条件**步骤 18–21：`esc` → `warehouse_tab` → `sort_btn` → `confirm_sort`（各 1s）。不检查停止信号、不校验分辨率、无界面切换检测、无按材料异常处理、不写 debug 截图。
- **补货坐标**（`config.yaml`，1920×1080）：`dep_tab [580,55]`、`quartermaster [464,107]`、`medical_dep [555,680]`、`collectibles_tab [327,127]`；钛合金 `click [1173,481]`/`quantity_region [1668,774,12,19]`、高级燃料 `click [305,699]`/`quantity_region [1593,774,12,19]`；`increase_btn [1762,833]`、`fill_btn [1638,935]`、`buy_btn [1057,754]`、`warehouse_tab [319,50]`、`sort_btn [1210,904]`、`confirm_sort [1749,957]`。点击经 `wegame_switcher.click_position` 缩放；`quantity_region` 在补货模块内按 `pyautogui.size()[0]/1920` 缩放。
- **Tesseract**：补货模块导入时调用 `resolve_tesseract_path()` **不传 `TESSERACT_PATH`**，找到 dist/根候选即覆盖 `pytesseract.tesseract_cmd`；纯补货（本进程未导入 `config_store`）时自定义路径不生效；一旦跑过制造并导入 `config_store`，全局命令会被解析后的配置值覆盖并沿用至后续补货 OCR。

## 配置文件

### `config.yaml`

- `departments` — 物品数据库（部门/类别/物品；当前物品表最后实质更新为 S10，S11/S12 只更新模式坐标，新物品需手工补）
- `departments_coords` — 制造坐标：
  - `dash_page.<dep>`：`free`/`free_size`、`timmer`/`timmer_size`
  - `list_black_spot`、`list_point`、`list_size`、`item_size`
  - `price_point`/`price_size`/`price_position`
  - `buy_points`（缺料检测块）/`buy_positions`（进入购买点击）/`buy_size`
  - `build_position`、`tech_dep_region`
  - `standard_screen` — `[1920, 1080]`，**当前代码未读取**（历史保留）
- `OCR_configs`（work 带字符白名单）、`OCR_factors`（tech 71 / work 96.5 / medical 80 / armor 80）
- `replenish_coords` — 补货全部坐标（含每材料 `click`/`quantity_region` 与仓库整理三项），全部字段被使用

### `user_config.yaml`

- `tech/work/medical/armor` — 制造队列 `[物品名, 数量]`；每部门只取首项；`-1` 无限、`0/1` 制造后删除整项、`>1` 减 1；物品名不在 `config.yaml` 会在 `update_wait_list` 抛 `ValueError`
- `auto_run_until_hour` — 仅多账号预约监控与 GUI；仓库值 `11`，缺失 fallback `10`；语义 `now_hour <= 值`：默认 11 → 00:00–11:59 自动；23 → 全天；0 → 仅 00:00–00:59 自动，其余弹窗
- `TESSERACT_PATH` — 启动/导入时解析；缺失会使 `config_store` 导入 `KeyError`
- `hotkey` — 仅 GUI 启动时读取一次，缺失 fallback `f8`
- `debug_mode` — `config_store` 首次导入时固定；缺失会使导入 `KeyError`；GUI 勾选只写文件，见限制
- `debug_capture` — 独立调试截图捕获开关，仓库值 `true`，缺失按 `false`；每次调用按文件 mtime 缓存读取，改后即时生效；环境变量 `DF_DEBUG_CAPTURE=1/0` 优先（`DF_DEBUG_CAPTURE_DIR` 覆盖输出根目录）。已接入 `_login_and_navigate` 的动作前关键点（常规路径 8 个：`login_00_start`、`login_02_before_click_account`、`login_03_before_click_login`、`login_04_before_click_app`、`login_05_before_click_launch`、`login_06_before_click_mode`、`login_07_before_tab`、`login_08_before_step9`，`phase='before'`，extra 带 `account`/`skip_step9`；检测到“更新”时点击更新前额外有 `login_05_before_click_update`，恢复启动后的点击仍抓 `login_05_before_click_launch`；补货路径也经过这些点）；锚点等待超时还会尝试 `snapshot('anchor_timeout', phase='timeout')`。补货内部、制造与其他流程不采集，无逐秒 tick。同开关下，`_run_one_cycle` / `_run_replenish_cycle` 起止时还会启停 `foreground_watch`，把前台切换事件流追加到同一会话目录的 `foreground_events.jsonl`（并打印 `[前台监听]` 日志）
- `auto_replenish` — `enabled/threshold/quantity`；仓库当前 `true/3/2`，缺失 fallback `false/3/3`

### `data/accounts.yaml`

- `accounts` — `name`、`click_pos`（1920×1080 基准）、`enabled`（缺失视为 true）、`estimated_end`（`HH:MM` 或 `'—'`；程序自动写入，也可在账号对话框设置；下一轮会被覆盖）、`scroll_before_click`
- `wegame` — 坐标 `switch_account_btn_pos`（可选，假值跳过步骤1）、`login_btn_pos`、`game_app_pos`、`launch_btn_pos`、`dash_entry_pos`、`mode_btn_pos`（仍被 GUI 保存，但登录链已不使用，步骤6 用 OCR 动态中心）；`wait_game_launch` 是步骤6 窗口出现 + 窗口可见的最晚等待预算（不再等满；总截止还含 `game_anchor_timeout` 的 OCR 预算）；`wait_game_update` 是步骤5 检测到“更新”按钮并点击后等待更新完成（按钮恢复“启动”或游戏窗口出现）的最长秒数，默认 3600、缺失/非数字/≤0 回退 3600。旧的 `wait_before_app` / `wait_before_space` 已废弃：GUI 不再显示、代码不再读取，锚点超时固定为 `WEGAME_ANCHOR_TIMEOUT=15` / `GAME_ANCHOR_TIMEOUT=20` / `MENU_ANCHOR_TIMEOUT=10` 秒。GUI 中等待项为 `wait_game_launch`（fallback 80，仓库示例 83）和 `wait_game_update`（默认 3600）；`exit_method`（alt_f4/wm_close/taskkill，默认 taskkill，GUI 无控件）；`loop_interval`（默认 28800）；`wegame_path`（示例为作者本机路径，空/不存在自动检测）；`craft_start_wait` 为历史遗留，**代码不读取**，保存时会原样写回
- 已移除的旧配置：`background_mode`、`auto_update_recipes`（`daily_fetcher` 已删除，旧键被忽略）

## 关键机制

### GameInputSvc.exe 抢前台处理

- `bring_to_foreground(hwnd, require_exact_hwnd=False)`：默认首次置前 + 1s 后检查前台 hwnd 或 PID 是否为目标（游戏窗口沿用）；`activate_wegame` 传 `require_exact_hwnd=True`，只认前台 hwnd 严格等于 WeGame 主窗口（同 PID 的 `#32770 "no_active_wnd"` 等窗口不算成功，修复 2026-12-18 的“成功置前”误判）；失败时**不判断当前前台进程是谁**，一律 `taskkill /f /im GameInputSvc.exe` 后重试一次（+1s 置前 +1s），返回最终是否成功；`activate_wegame` 即使置前失败也继续返回窗口句柄。每次调用打印 `[置前 HH:MM:SS.mmm]` 日志：开始时的目标与当前前台、`restore_window()` 的 `ShowWindow(SW_RESTORE)` 前后 visible/iconic、`SwitchToThisWindow` 后立即前台、第 1 次成功/失败、杀进程后第 2 次结果与耗时（含 hwnd/pid/进程/类名/标题/visible/iconic/topmost）。`_ensure_game_foreground` 每次 attempt 打印调用前后前台描述、目标窗口状态、`bring_ok`、是否游戏前台、累计耗时；`_foreground_description` 输出 hwnd/PID/进程/标题/class/visible/iconic。
- 步骤 4 点击三角洲应用前：仅当前台进程名小写含 `gameinput` 时才杀 GameInputSvc 并等 1s。

### 坐标与点击

- 所有配置坐标以 1920×1080 为基准。
- 单账号：`set_screen_resolution()` 白名单校验（1080p/1440p/4K），`cs.scale_factor = width/1920`，`cs.departments_coords` 在每轮 `main` 递归缩放；`automator.click_position` 直接用已缩放坐标。
- 多账号/补货：`wegame_switcher.scale_pos()` 与 `replenishment._get_scale_factor()` 每次用 `pyautogui.size()[0]/1920`，**不校验分辨率**；`click_position()` 缩放后交 `click_at()`（±3px 随机 + 0.2–0.5s 移动）；补货 `quantity_region` 自行缩放。
- `gui` 的“获取/获取鼠标位置”记录的是物理像素，2K/4K 下直接使用会与基准缩放冲突（应在 1920×1080 下采集或手工换算）。
- `pyautogui.FAILSAFE = False` 仅在导入 `core.wegame_switcher` 时设置：GUI 会导入（经 `account_panel`）；裸 CLI `python main.py` 不导入，FAILSAFE 仍为默认 True。
- 抖动：`jitter_sleep`/`_interruptible_sleep` 使用 `calc_jitter`（±20%，>150s 时抖动封顶 ±30s，结果下限 0.1s）；唯一未经抖动的固定 sleep 是 `scroll_down_x4` 内每次滚轮后的 `pyautogui.sleep(0.1)`；`keyboard.send` 不附带 sleep。

### 截屏、debug 与日志

- `screenshot()` 阈值：`max(Otsu, 50)`，全屏再 `-10`；`combined_binary` 的返回值用红色通道固定 128 与 binary 异或；保存的调试图用 Otsu。
- debug（`cs.debug_mode`）时：`dash_page` 每轮开始清空重建 `log/`；每次 `screenshot` 保存 `original/gray/binary/combinedBinary` 四张；`cropImage` 保存 `cropped`；`match_list_items` 保存 `list_lines`；`OCR_item_name`/`list_page` 打印 OCR 文本。`is_main_page()` 失败截图与 debug 无关，总写入 `log/`。
- GUI：stdout/stderr 在 `MainWindow` 构造后进入队列，主线程 100ms 轮询；`status_queue` 只处理 `None` 哨兵（单账号线程结束）。多账号写入的 `(remain_times, wait_list)` 元组会被取出后丢弃。`_StdoutRedirector` 对每个非空 `write` 加 `[HH:MM:SS]`。
- `debug_mode`、`hotkey`、`TESSERACT_PATH` 都只在启动/首次导入时读取一次；GUI 勾选调试只写 `user_config.yaml`，首次运行前切换可生效，跑过一轮之后切换需重启程序。`hotkey` 修改需重启；`TESSERACT_PATH` 修改需重启。补货模块导入时自身不读该配置：纯补货（进程从未导入 `config_store`，如只点“手动补货”）时自定义 `TESSERACT_PATH` 不生效且重启也不会生效；一旦本进程跑过制造并导入 `config_store`，全局 `tesseract_cmd` 会被解析后的配置值覆盖，之后的补货 OCR 也会沿用该值。

### UTF-8 编码兼容

`read_with_encoding_fallback` 仅捕获 `UnicodeDecodeError`：先 UTF-8，失败打印提示后用 GBK 重读；`load_yaml`/`load_ruamel` 均经它读取；写回一律 UTF-8（ruamel）。`_save_user_config`/`_save_recipes`/`write_user_config` 用 ruamel 保留注释；`_save_accounts` 重建 `{accounts, wegame}` 写回，外部手工改动可能被界面内存值覆盖。

### 停止/线程

| 线程 | 创建 | 停止 |
|------|------|------|
| 单账号 `worker_thread` | 启动/F8 | `stop_event`；关闭时 join 3s |
| 多账号 `scheduler_thread` | 启动全部/预约到点/手动补货/重试 | `_user_stop=True` + `stop_event.set()`；关闭时仅在 `_is_running` 时 join 3s |
| 预约监控 `_schedule_thread` | 勾选循环执行 | `loop_var=False` 或 `_user_stop=True`；`_stop_schedule_monitor` 只置引用 None，不 join；关闭时**未显式停止** |
| 看门狗 `_replenish_watchdog_thread` | 启动全部（每次新建）/循环执行（无存活时） | 仅 `_user_stop=True`；取消循环执行**不会**停；关闭时**未显式停止** |
| 关机批次定时器 `_batch_timer_thread` | 选定 A/B 后按需（`_ensure_batch_timer`） | 批次结束/取消/关闭时 `_batch_timer_wake.set()` 使其退出或重算；daemon |
| 关机取消线程 | 点击“取消关机” | 一次性调用串行化的 `shutdown.exe /a`，完成后用 `after` 回主线程；无独立停止机制 |

`_on_close()` 先对已提交/正在提交的系统关机计划确认“关闭不会取消”，再调用 `account_panel._prepare_power_close()`（`close()` 清掉未提交的预约并拒绝迟到回调，但保留已接受计划），之后才注销热键、停并 join 单账号 worker（3s）、若 `account_panel._is_running` 真则 stop + join scheduler_thread（3s）、恢复 stdout 后 destroy；预约监控与看门狗是 daemon，随进程退出结束。

### GUI 单账号/配方/热键

- 启动前检查 worker 与 `_is_multi_running`（仅正在执行的多账号一轮）；启动时清 `stop_event`、状态灯/按钮/状态栏更新；`_run_automation` 通过 `import main as auto_module; auto_module.main(stop_event=self.stop_event)` 跑单账号，结束往 `status_queue.put(None)`；`_on_automation_stopped` 恢复并刷新配方显示。
- 配方：四部门 `ttk.Combobox(state='readonly')`，选项在 GUI 启动时从 `config.yaml` 拍平去重；初始显示 `user_config` 该部门队首名；`_save_recipes` 仅修改队首物品名（无队列则 `[[name,-1]]`），不改数量/后续项；选项列表修改需重启 GUI；保存后下一次 `update_wait_list()` 生效。
- 热键：`_load_hotkey` 读取 `hotkey` → `keyboard.add_hotkey`；失败窗口 `bind('<F8>')`；1s 节流；逻辑见多账号节；`_on_global_hotkey` 通过 `after(0)` 回主线程。
- GUI 窗口标题仍为 `Force 自动制造  v1.0`（未随版本表更新）。

## 已知实现限制与待修点（截至 2026-12-20）

完整列表与证据见 [docs/architecture.md 第 9 节](docs/architecture.md#9-已知实现限制与注意点)；维护或修 bug 时优先关注：

1. `debug_mode`/`hotkey`/`TESSERACT_PATH` 非动态生效；GUI 勾选调试只写文件。
2. `auto_run_until_hour` 是小时级 `<=` 且只影响预约监控（默认 11 → 至 11:59；0 只覆盖 0 点这一小时，不是“每次弹窗”）。
3. “循环执行”在运行中勾选不启动监控；启动全部取消监控；停止/弹窗拒绝不联动 `loop_var`；仅预约等待时 F8 启动单账号；等待中停止按钮禁用。
4. 看门狗只在启动全部/循环执行后存在；取消循环执行不停看门狗；启动全部每次新建看门狗；2:00 长等待有抖动漂移、醒来不重校验时间。
5. 自动重试仅预约模式且只看 `_cycle_has_failure`；制造异常/页面检测失败不置位、通常写 `'—'`；完成时间差需 ≥2 个有效值；重试计数耗尽（>3）后只有进入 `else` 分支（无失败，或非监控/未勾选循环执行/已停止）才清零。
6. `dash_page` 返回列表不固定 4 项，而多账号固定 `[1:]` 排除下标 0（假定 tech）→ 空队列会错位；仅 tech 制造会记 `'—'`。
7. 重试轮“新完成”分支忽略 `list_page` 返回值、无条件标记已处理。
8. 停止不是硬中断（`craft`/`buy_material`/`initalize_preparation`/`scroll_down_x4`/补货等待不检查停止）。
9. `'—'` 在账号编辑框显示为空，保存会变 `''`；手工 `estimated_end` 下一轮被覆盖。
10. GUI 坐标“获取”记录物理像素，2K/4K 与 1920×1080 基准缩放冲突；补货/多账号不校验分辨率。
11. `exit_method` 无 GUI 控件但 GUI 固定文案写“taskkill 强制结束”；底层 `exit_game` 默认 `alt_f4`；窗口判断依赖精确标题。
12. `buy_material()` 只返回 -1/None，`price == 0` 分支不可达；`None` 后重检缺料可能误判（需实机验证）。
13. `_save_accounts` 会覆盖运行期间的外部手动修改；`_save_wg_config` 失败不阻止“启动全部”；预约监控重读账号会丢弃未保存界面值（含 `loop_interval`）；阈值/补货量只有点 Spinbox 箭头才落盘，但补货轮读界面变量。
14. 测试依赖未入库的 `dist/Tesseract-OCR` 与完整 Windows 依赖；`PyInstaller` 未声明；`Pillow` 仅隐式依赖；`build.bat`/`build.spec` 硬编码本机环境且须从仓库根运行。
15. `config.yaml` 的 `standard_screen`、`data/accounts.yaml` 的 `craft_start_wait` 未被读取；`beautifulsoup4` 是遗留依赖；`scripts/` 为未入库且坐标过时的 OCR 实验；`main.test2()` 会真实消耗 tech 队列首项；GUI 标题仍为 v1.0。
16. 自动关机的口径是“最后一项条件满足的时刻 + 5 分钟”：A 等 `T_C`（现有 `_calc_next_cycle_time()` 得到的下一轮预约时间：`estimated_end` 最晚值 +1 分钟，已过顺延次日，无有效值用 `loop_interval`）；B 再等一次 2:00 补货完成。**不另加 8h30 之类的固定制造时长，也不校验游戏内制造真的完成**。只能选 A/B（不是勾选），一个批次只做一轮制造与一次补货；`/f` 可能丢失其他程序未保存内容，Windows 策略也可能阻止关机。“已接受”不等于“已关机”。计划一旦提交会随程序关闭/崩溃保留，新进程不接管其归属；取消成功不会恢复已停止的监控/补货。仅支持多账号，`armed` 会阻止单账号/补货，当前已在运行的轮次不追溯；等 `T_C`/等 2:00 期间程序必须保持运行。
17. 游戏更新处理仅覆盖步骤5 的“启动/更新”按钮文字（`detect_launch_button_state`：启动模板 + 橙色掩码定位 + OCR；OCR 文本先排除“更新中/暂停/继续/下载/失败”等进度或异常词，再与启动/更新做 `fuzz.partial_ratio` ≥90）。点击“更新”后只点一次并等待，期间“更新中/暂停/继续”等任何非 `launch` 状态都只等不点；若出现更新确认/磁盘空间/权限等弹窗、更新已暂停、画面被遮挡，或进入步骤5时更新已经进行中（按钮不是“更新”），都会等待超时按导航失败处理（`wait_game_update` 默认 3600s；可按停止中断，超时快照 extra.anchor=`game_update`）。

## 测试

- **pytest**（`tests/`，12 个文件、141 个用例；2026-12-22 全部通过）：

  ```bash
  D:/Anaconda3/envs/deltaforce/python.exe -m pytest tests -q
  # 或
  conda run -n deltaforce python -m pytest tests
  ```

  - `tests/test_utils.py`（9）：`calc_jitter`×2、编码回退×2、`project_root`、YAML 往返、`resolve_tesseract_path`×2、`click_at` 抖动
  - `tests/test_ocr.py`（8）：`best_match_item`×4、`time_to_seconds`×4
  - `tests/test_automator.py`（8）：`_wait_for_dashboard` 命中即返回/超时不落盘/停止返回 None（monkeypatch `is_main_page`，不截图）、`department_status` 空闲判定只 OCR 一次、结构化报告保留部门/队列/秒级时间与停止/空/缺项状态；`main(single_cycle=True)` 即使旧剩余时间列表被缩短也返回完整部门状态；`dash_page` 只把本轮启动的部门记入 `started_departments`
  - `tests/test_power_control.py`（18）：结束时刻 + 5 分钟、自定义冗余/最短提示、非法冗余与超范围拒绝、不再接受制造计时参数、失败轮不提交并回传原因、`shutdown.exe` 参数/退出码/超时、预约仅绑定下一轮、重试不重复提交、失败/取消/关闭生命周期、状态快照在系统调用中可读及提交与取消串行化；全部注入假后端，不执行真实关机
  - `tests/test_account_panel.py`（40）：`parse_end_time`×16 + 登录捕获 8 个点顺序与“位于对应动作前”×2（`skip_step9` False/True）+ `login_07` 弹窗状态单次空格后 Tab + 锚点超时返回 None 并触发 timeout 调试捕获 + 前台不是游戏窗口时跳过大厅/弹窗判定 + OCR 期间前台被抢走时作废命中、重新置前并重试 + 不再睡满 `wait_game_launch`、以 1s 轮询等窗口可见后立即做模式 OCR + 旧 `wait_before_app`/`wait_before_space` 被忽略、锚点超时使用固定常量 + `_wait_for_anchor` 支持自定义轮询间隔 + 模式轮询静默 OCR 明细（`verbose=False`）、未命中日志 10s 节流 + 步骤1首击仅激活 `no_active_wnd` 主窗口时补点一次、首击已展开面板不再补点、前台未变化超时也不补点 + 步骤5 “更新→点一次→等恢复启动→再点启动”顺序与次数、更新后自动启动跳过第二次点击、更新等待中停止、等待超时快照、`wait_game_update` 回退（6 个参数化）
  - `tests/test_anchors.py`（22）：模板文件/尺寸与搜索窗命中、登录就绪组合判定、弹窗优先的状态判定、OCR 粗扫→局部复检与 token 合并、无候选返回 None、已确认命中的 bbox 内的粗扫碎片不再重复复检（OCR 用 fake `image_to_data`）+ `detect_launch_button_state` 的模板命中、橙色掩码定位+OCR、启动/更新/更新中/暂停/低置信度/空标签/图标噪声/含进度词分类（11 个参数化）与无按钮/OCR 异常
  - `tests/test_debug_capture.py`（7）：开关配置/环境变量优先级、全屏+区域裁剪+清单写入、区域裁剪、label 清理、抓屏失败不抛异常、`ensure_session_dir` 在首次截图前创建会话
  - `tests/test_foreground_watch.py`（4）：事件记录字段与 prev、SHOW/HIDE 仅记录 WeGame/游戏顶层窗口、最小化/还原事件；直接调用 `_on_event`，不注册真实钩子、不依赖桌面
  - `tests/test_tesseract_runtime.py`（4）：`subprocess_args` 带 `CREATE_NO_WINDOW` 且保留 SW_HIDE/管道设置、补丁幂等、版本/语言检查经由的 `run/check_output` 代理也带该标志、已有 creationflags 合并
  - `tests/test_wegame_switcher.py`（2）：`bring_to_foreground(require_exact_hwnd=True)` 拒绝同 PID 的其它窗口、接受精确 hwnd（默认模式仍接受同 PID）
  - `tests/test_shutdown_batch.py`（14）：`ShutdownBatch` 纯状态机（A 只等制造完成、B 的补货先/制造先/制造期间 2:00、同刻补货优先、自动补货关闭/void、失败、只能一轮制造、取消、`next_replenish_time`）
  - `tests/test_shutdown_batch_panel.py`（6）：面板泵按状态机串行启动（同刻只跑一项、补货跨过制造预约后追加制造、制造期间 2:00 只挂待办、A 忽略补货、失败、别的任务还在跑时不并发启动），用 stub 替换启动/收尾函数，不启动线程
  - 特点：不启动游戏/不模拟输入；**但** `test_account_panel` 会导入 `gui.account_panel`（连带 tkinter、OpenCV、pyautogui、psutil、win32gui、wegame_switcher、replenishment，需 `requirements.txt` 的完整 Windows 依赖）；`test_resolve_tesseract_missing_falls_back` 依赖本地存在 `dist/Tesseract-OCR/tesseract.exe`（被 gitignore，干净 clone 下会失败）；没有调度、看门狗、配方保存、补货或 GUI 的自动化测试。
- 调试函数：`main.list_OCR_test(department, categories)`（需游戏窗口与列表页）、`test1()`（枚举可见窗口）、`test2()`（校验配置并**真实消耗 `user_config.yaml` 中 tech 队列首项**，谨慎运行）。
- `scripts/test_ocr_qty*.py` / `scripts/test_scan_full.py`：本地遗留的补货数量 OCR 实验（`.gitignore`，未纳入版本控制），硬编码旧的 `(1596,775,9,17)` 区域和 `dist/Tesseract-OCR`、`.img/材料库存.jpg`，不代表当前实现。
- debug：`user_config.yaml` 的 `debug_mode: true` 或 GUI 勾选；每轮 `dash_page` 清空 `log/`；`is_main_page()` 失败图无论 debug 都会保存。
- 独立调试捕获：`core/debug_capture.py` 的 `is_enabled()`/`snapshot(label, region=None, *, phase=None, full=True, extra=None)`；开启后（`debug_capture: true` 或环境变量）保存全屏 PNG（可选物理像素 `region` 裁剪图）并追加 `manifest.jsonl`（序号、时间、耗时、label/phase、region、屏幕分辨率、前台窗口、extra）到 `debug_capture/<时间>_<pid>/`；不写 `log/`，不会被 `dash_page` 清空；抓屏/保存失败只打印不抛异常。调用点：`AccountPanel._login_and_navigate` 内常规路径 8 个动作前关键点（`login_00_start`、`login_02_before_click_account`、`login_03_before_click_login`、`login_04_before_click_app`、`login_05_before_click_launch`、`login_06_before_click_mode`、`login_07_before_tab`、`login_08_before_step9`；最后一点在 `skip_step9=True` 补货路径也抓），检测到“更新”时在点击更新前额外抓 `login_05_before_click_update`（更新后自动启动则没有 `login_05_before_click_launch`）；锚点等待超时还会尝试 `snapshot('anchor_timeout', phase='timeout', ...)`。补货内部、制造与其他流程不采集；无逐秒 tick。
- 前台切换事件流：`core/foreground_watch.py`，与 `debug_capture` 同开关。`_run_one_cycle`/`_run_replenish_cycle` 开始时 `foreground_watch.start()`（`debug_capture.ensure_session_dir()` 补建会话），`finally` 里 `stop()`（重试/补货轮会重新启动、继续追加同一文件）；`_login_and_navigate` 找到游戏窗口后 `set_game_hwnd(hwnd)`，每账号开始先清空。独立线程用 `SetWinEventHook`（OUTOFCONTEXT）监听：`EVENT_SYSTEM_FOREGROUND`（全部）、最小化/还原（全部）、`EVENT_OBJECT_SHOW/HIDE`（仅顶层且进程为 `browser.exe`/`wegame.exe` 或 hwnd 等于目标游戏窗口）。每条记录写入 `debug_capture/<时间>_<pid>/foreground_events.jsonl` 并打印 `[前台监听 HH:MM:SS.mmm]`：`time/epoch/mono/event`、`hwnd/pid/process/class/title/visible/iconic/topmost/exists`、`is_game/game_hwnd`、`game`（游戏窗口当前状态）、FOREGROUND 的 `prev`、`dwms_event_time`。只监听，不发送键鼠、不改变前台；注册或写入失败只打印，不影响流程。
- **Tesseract 隐藏控制台抢前台修复**：`core/tesseract_runtime.py`，`core/__init__.py` 导入时自动应用。根因：在 `console=False` 的 PyInstaller EXE 中，pytesseract 启动的 `tesseract.exe` 是新建控制台的进程；首次调用时 `get_tesseract_version()` 的 `subprocess.check_output(['tesseract','--version'])` 没带任何窗口标志，`run_tesseract()` 的 `subprocess_args()` 只带 `STARTUPINFO(SW_HIDE)` 而不带 `CREATE_NO_WINDOW`——隐藏的 `ConsoleWindowClass` 窗口曾成为 `GetForegroundWindow()`，约 200ms 后全屏游戏 `MINIMIZE_START`（iconic=True），WeGame 变为前台，OCR 结果因此被前台校验作废/重试。修复：包装 `pt.subprocess_args()` 返回的 kwargs 并 OR `creationflags=subprocess.CREATE_NO_WINDOW`，同时把 pytesseract 模块内的 `subprocess` 替换成代理（`Popen/run/check_output/check_call/call` 都补该标志），覆盖 `get_tesseract_version`/`get_languages` 这类不经过 `subprocess_args()` 的调用；`STARTUPINFO` 原样保留。幂等、非 Windows 空操作、不修改全局 subprocess 模块。
- 登录链锚点：`core/anchors.py` + `assets/anchors/*.png`。`_wait_for_anchor` 命中/超时打印 `[锚点]`，未命中首次及之后最多每 10s 一条；`check_mode_label(verbose=True)` 默认打印 `[锚点OCR]`，步骤6 加载轮询以 `verbose=False` 调用（命中详情看 `[锚点] 命中` 的 detail）；`click_game_mode` 不再单独打印点击行（由调用方打印“已点击烽火地带”）；`_ensure_game_foreground` 打印置前失败次数和当前前台进程/标题；`_wait_for_game_lobby` 打印双状态分数、空格次数与超时。锚点等待失败返回 `False`（上层 `_run_one_cycle` 记该账号导航失败），不会继续点击；`_user_stop` 可中断等待。前台不是游戏窗口时 OCR/状态/菜单锚点都不匹配、不按键；mode 锚点会在 OCR 前后和点击前复核前台，失去前台的结果作废重试。
- 根目录的 `空闲中.jpg`、`计时器.jpg` 等 OCR 素材未入库（如出现于工作树，`git status` 会显示为未跟踪，不要随文档提交）。

## 文档与设计资料

| 路径 | 定位 |
|------|------|
| [docs/architecture.md](docs/architecture.md) | **现行实现**的架构、流程、配置参考、线程、已知限制（主设计说明） |
| [docs/superpowers/specs/2026-06-19-pyinstaller-packaging-design.md](docs/superpowers/specs/2026-06-19-pyinstaller-packaging-design.md) | 现行打包方案与前提（原设计稿已于 2026-12-14 按实现校对） |
| [docs/superpowers/specs/2026-07-13-replenishment-design.md](docs/superpowers/specs/2026-07-13-replenishment-design.md) | 现行补货设计（原设计稿已于 2026-12-14 按实现校对，含与原设计的差异） |
| [docs/superpowers/plans/2026-07-13-replenishment-plan.md](docs/superpowers/plans/2026-07-13-replenishment-plan.md) | **历史归档**：已完成的旧实施计划，不要照此执行；顶部有差异摘要 |
| [补货流程](补货流程) | 根目录速查笔记（步骤 9–21 与坐标，已按当前实现校对） |

维护约定：改流程、配置键/默认值、GUI 控件、调度/看门狗行为时，同步更新 `docs/architecture.md`、本文件与 README（中/英）；若改的是历史设计稿正文，请保留“历史归档”说明并使用 [docs/architecture.md](docs/architecture.md) 作为当前依据。

## 版本历史

> 说明：下表是 AGENTS 历史上沿用的功能版本记录，**版本号与 Git tag 并非一一对应**（部分 tag 指向更早提交，例如 `v3.12` tag 位于 `17d71ca`）。核对时以提交哈希与 `git log` 为准。

| 版本 | 提交 | 说明 |
|------|------|------|
| v3.2 | `890c7cd` | 原仓库最新版本 (S9 赛季) |
| v3.3 | `f6e1b03` | 多账号制造流程重构：启动即走、阶段分组GUI、F8快捷键、可配置等待时长 |
| v3.4 | `ee842b4` | 修复空闲检测误判：partial_ratio → ratio；auto_run_until_hour 可配置 |
| v3.5 | `fa5b808` | 修复计时器OCR误读导致部门状态误判；UTF-8编码兼容回退机制；GUI多账号面板新增自动执行时段控件；手动更新配方按钮（该按钮及推荐配方更新功能后于 `d1a4572` 移除） |
| v3.6 | `22c7aa0` | 新增每日自动补货功能：看门狗定时2点触发、独立补货循环、GUI配置阈值/补货量/手动补货按钮；钛合金和高级燃料使用独立quantity_region坐标 |
| v3.7 | `8e2493f` / `753a69e` | 补货完成后自动整理仓库（步骤18-21 ESC→仓库→整理→确认）；推荐配方自动更新勾选（`auto_update_recipes`，已于 `d1a4572` 移除） |
| v3.8 | `d1a4572` / `01d6579` / `1ce519e` | 移除每日更新推荐配方功能（`daily_fetcher`、`auto_update_recipes`）；移除后台模式（`background_mode` 与 alt_tab）；F8 改为系统级全局热键（`keyboard.add_hotkey`）；GUI 制造配方可修改（四部门一行并列只读下拉框，选项来自 `config.yaml`，保存写回 `user_config.yaml`）；多账号 WeGame 配置重排（路径置顶、左侧登录+启动、右侧导航、移除退出阶段）；业务模块收敛到 `core/` 包，新增 pytest |
| v3.9 | `b6188e1` | 多账号账号编辑对话框新增“完成时间”编辑（`estimated_end`，HH:MM，留空=未设置，“当前时间”/“清空”按钮，`parse_end_time()` 校验归一化）；GUI 修改账号后预约监控重算下次执行时间（`_schedule_dirty`） |
| v3.10 | `17d71ca` | 适配 S11 游戏模式选择界面：步骤 6 烽火地带坐标改为 (530, 814)（GUI 默认值与 `data/accounts.yaml` 同步） |
| v3.13 | `a9f8626` | 适配 S12 游戏模式选择界面：步骤 6 烽火地带坐标改为 (511, 835)（GUI 默认值与 `data/accounts.yaml` 同步） |
| v3.14 | `baecc8a` | 按当前源码全量校对文档：重写 AGENTS.md、README/readme.en、补货与打包设计，新增 `docs/architecture.md`，归档补货实施计划，更新根目录 `补货流程`；无运行时行为变更；`README` 索引路径由 `readme.md` 统一为 `README.md` |
| v3.15 | `e8337be` / `59e9e63` / `f5190d4` | 多账号登录链锚点化与前台校验、Tesseract 控制台抢前台修复、就绪即走等待优化；步骤6 改为 OCR 动态定位并只点击一次；锚点超时固定为 15/20/10 秒，移除 GUI 的 `wait_before_app` / `wait_before_space` 配置 |

> 注：v3.13 的提交哈希在 `23c0fde`（“补记 v3.13 提交号”）中补记；本表的 `v3.13` 指功能提交 `a9f8626`。v3.14 仅文档整理，不创建 Git tag。v3.15 的 tag 指向补记版本历史的文档提交，GitHub Release 资产为重建的 `DeltaForceSS-v3.15.zip`。
