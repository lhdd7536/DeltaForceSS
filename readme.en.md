[中文 README](README.md)

> This project is an enhanced fork of [yi-zelin/DeltaForceSS](https://github.com/yi-zelin/DeltaForceSS) (GPL v3).
> Original author: yi-zelin. Thanks for the excellent work.

> **About this document**: This README is intended for users and was checked against the current source on 2026-12-14. For development and architecture details, see [AGENTS.md](AGENTS.md) and [docs/architecture.md](docs/architecture.md).

## Disclaimer

This project is developed solely for **technical learning and communication** purposes. It is **not a game plugin or cheating tool**. The program works through screen capture, OCR, and simulated keyboard/mouse input, and does not read or modify game memory or process data; however, automated operation may violate the game's terms of service, so please assess the risk yourself. Commercial use or any other violation of the game's terms of service is strictly prohibited.

## Overview

Please star the project, thank you!

This is a program that automates crafting at Delta Force's 特勤处 (the in-game operations base) using screenshots, OCR text recognition, and simulated mouse/keyboard input.

It supports **single-account manufacturing** and **multi-account batch manufacturing**, plus **daily auto-replenishment** and **two automatic shutdown modes** (A: after manufacturing finishes; B: after both manufacturing and the 2:00 replenishment finish) in multi-account mode. In single-account mode, the program automatically checks each department's status in a loop, collects completed items, and starts new crafting. In multi-account mode, it switches accounts through WeGame, logs in to multiple accounts in order, and runs one round of the manufacturing flow for each account.

Workflow: screenshot → OCR text recognition → simulated mouse/keyboard input

## Features

### Single-account manufacturing
- Automatically checks the status of the Tech Center / Workshop / Medical Center / Armor Center (技术中心 / 工作台 / 制药台 / 防具台): collects completed items and starts crafting from the queues in `user_config.yaml`
- Automatically buys missing materials (exchange items are not supported)
- Supports only three 16:9 resolutions: 1920×1080, 2560×1440, and 3840×2160 (exact whitelist; other resolutions are rejected)
- Uses PIL `ImageGrab` for screenshots and automatically brings the game window to the foreground
- Polls for the "技术中心" (Tech Center) dashboard before manufacturing detection (about every 0.45s, up to 8s) and continues as soon as it is ready; the fixed post-click waits are gone and prompt beeps play in the background without blocking

### Multi-account batch manufacturing
Switches accounts through WeGame and, following the order of enabled accounts in `data/accounts.yaml`, runs "log in → launch the game → navigate to 特勤处 → start one round of manufacturing → exit the game/WeGame":
- Account list management (add / edit / delete / move up / move down / enable/disable; enabled state and estimated completion time tracking)
- The estimated completion time can be set directly in the account dialog; after each actual run, the program recalculates and overwrites it from the shortest remaining time across departments (`'—'` means no crafting is needed this round)
- WeGame operation coordinates configured in phases, configurable game-load/update waits, and a 3-second countdown "获取" (Capture) button for the cursor position; when WeGame's "启动" (Launch) button turns into "更新" (Update), the program clicks Update and resumes after it finishes (`wait_game_update`)
- Three game exit methods: `alt_f4` / `wm_close` / `taskkill` (set through `exit_method` in `data/accounts.yaml`; there is no GUI control for it)
- Automatic handling of GameInputSvc stealing the foreground, plus automatic WeGame path detection
- Scheduled runs ("循环执行" / Loop execution): the next run is computed from the latest `estimated_end` of enabled accounts + 1 minute (rolled over to the next day if already past); with no valid completion time it falls back to "循环间隔(秒)" (Loop interval (s))
- Automatic retries in scheduled mode, up to 3 times; see "Notes" below for details
- Accounts outside the visible list (the 4th/5th in the sample) can log in by scrolling down first via "向下滚轮次数" (Scroll-down count)

### Daily auto-replenishment
Every day at a fixed 2:00 (the time is not configurable), automatically logs in to each enabled account, goes to the Quartermaster (军需处) → Collectibles (收集品) screen, and checks the stock of **titanium alloy** and **advanced fuel**. If stock is below the threshold it increases the purchase quantity, uses fill-to-max, clicks Buy twice in a row to confirm, and finally runs ESC → Warehouse → Sort → Confirm (steps 18–21):
- **Watchdog**: created only if "启动全部" (Start All) was clicked during this program run, or "循环执行" (Loop execution) successfully started its scheduler (i.e. it was checked while no round was running); simply opening the GUI does not trigger auto-replenishment
- **Manual replenish button ("手动补货")**: one click replenishes all enabled accounts; it is not affected by the "每日2点自动补货" (Daily 2:00 auto-replenishment) checkbox, and clicking it while a round is running has no effect
- **Independent coordinates**: titanium alloy `quantity_region [1668, 774, 12, 19]`, advanced fuel `quantity_region [1593, 774, 12, 19]`
- **Warehouse sorting after replenishment**: sorting always runs after both materials have been processed, even if neither needed buying

### Automatic shutdown: A after manufacturing / B after manufacturing and replenishment
The multi-account control panel has a one-shot three-way dropdown (`关闭` / `A：制造完成后关机` = Shut down after manufacturing finishes / `B：制造完成且补货完成后关机` = Shut down after both manufacturing and replenishment finish):
- Choosing A/B reserves the **next multi-account round that starts afterwards**; a round already running at selection is not included. Then click "启动全部" (Start All) or let a scheduled run become due.
- **"Manufacturing finished" = the next-round appointment time**, not the instant the scripted round ends, and no fixed 8h30 is used: after the scripted round, `T_C` = the latest valid `estimated_end` among enabled accounts + 1 minute (roll to the next day if passed; if no valid completion time, `now + loop_interval`). Only at `T_C` is the manufacturing considered finished, then the final shutdown step begins. **Shutdown = the last satisfied condition + 5 minutes.**
- **A** waits only for `T_C`, then shuts down 5 minutes later; it does not require replenishment (2:00 auto-replenishment is still skipped during an armed/bound shutdown as before).
- **B** also needs one 02:00 replenishment (the first local 02:00 after choosing B; if auto-replenishment is off there is no replenishment obligation). The order is automatic: 2:00 first → replenish, then wait for/start manufacturing immediately, then at `T_C` shut down; if manufacturing starts first and 2:00 arrives before `T_C` → do not interrupt, append replenishment right after `T_C`; if manufacturing completed before 2:00 → wait for the 2:00 replenishment, then shut down. Only one job runs at a time, and one batch includes only one manufacturing round and one 2:00 replenishment.
- A normally completed batch schedules shutdown (B also requires a successful replenishment); failures, exceptions, stopping, or an account whose manufacturing/replenishment step did not finish normally suppress it, and the log prints each account's result. After the batch ends no further scheduled round or additional replenishment starts.
- After Windows accepts the plan, the GUI shows its target time and a "取消关机" (Cancel shutdown) button. It uses Windows `shutdown.exe /s /t … /f`: there is at least a 60-second notice period, and at expiry other apps are force-closed, which **can lose unsaved work**. Only a successful command response is shown as planned; "accepted" does not guarantee the machine has powered off.
- Once accepted, closing or restarting this program **does not cancel** the shutdown; the close action warns again. Only "取消关机" with a successful Windows confirmation clears it. A newly opened program does not adopt the old plan. Before submission, switching back to "关闭" cancels the intent without interrupting a running task; switching A/B directly while `bound` is rejected; after `scheduled` only "取消关机" works.
- This is available only in multi-account mode and is not persisted as configuration. While `armed`/`bound`, single-account starts and replenishment are blocked. If single-account automation was already running, shutdown is not scheduled when the batch resolves. The program must stay running while waiting for `T_C` or the 2:00 replenishment; a cancelled/failed batch does not shut down.

### GUI interface
A tkinter-based GUI containing:
- **Single-Account tab (单账号)**: start/stop controls, status indicator, debug mode checkbox, hotkey hint, manufacturing recipe editing, run log (with "清空日志" / Clear log)
  - Recipes are read-only dropdowns laid out in one row for the four departments. Their options are read from `departments` in `config.yaml` at GUI startup (flattened and de-duplicated). Saving **only changes the name of the first queue item** for that department; it does not change the quantity or touch later queue items (when the queue is empty it writes `[[物品名, -1]]`). The change takes effect the next time the wait list is refreshed; after changing the item table in `config.yaml`, restart the GUI to refresh the options
- **Multi-Account tab (多账号)**: account list, control panel ("启动全部 / 停止" = Start All / Stop, "循环执行" = Loop execution, "循环间隔" = Loop interval, "自动执行至时" = Auto-run until hour, "每日2点自动补货 / 阈值 / 补货量 / 手动补货" = Daily 2:00 auto-replenish / Threshold / Quantity / Manual replenish, "关机方式" A/B dropdown = shutdown mode, "取消关机" = Cancel shutdown), WeGame configuration (path on top; login + launch phases on the left, navigation phase on the right, with a "获取" (Capture) button for cursor positions)
- **Global hotkey**: reads `hotkey` from `user_config.yaml` (default `f8`) and registers it as a system-wide hotkey through `keyboard.add_hotkey`, usable while the game is in the foreground; it has a 1-second throttle and falls back to a window-local hotkey if registration fails. Logic: single-account running → stop single-account; a multi-account round is running → stop that round; otherwise → start single-account
- Multi-account logs are also shown in the "运行日志" (Run log) panel on the single-account tab

### EXE packaging support
Packaging is provided by `build.bat` + `build.spec` (including a Tcl/Tk path fix). Editable configuration (`config.yaml`, `user_config.yaml`, `data/`, `Tesseract-OCR/`) is placed next to the EXE; `_internal/` is the dependency directory required at runtime. See the [packaging design](docs/superpowers/specs/2026-06-19-pyinstaller-packaging-design.md) for build prerequisites and the output layout.

## User guide

### 1. Download and directory layout

Go to [Releases](https://github.com/lhdd7536/DeltaForceSS/releases) and download the latest zip.
**Extract to a path containing only English/ASCII characters (Tesseract OCR only supports ASCII paths).**

After extraction you should have (`log/` is created at runtime):

```text
DeltaForceSS\
├── DeltaForceSS.exe      # Main program; running as Administrator is recommended
├── _internal\            # Python runtime and dependencies; required, do not delete
├── config.yaml           # Item database, crafting/replenishment coordinates and OCR settings
├── user_config.yaml      # User crafting queues, scheduling/debug/hotkey/replenishment settings
├── data\
│   └── accounts.yaml     # Account list and WeGame settings (sample is the author's; replace it)
├── Tesseract-OCR\        # OCR engine
└── log\                  # Created at runtime: debug/failure screenshots
```

- When updating the program, it is best to replace the program files as a whole (`DeltaForceSS.exe` and `_internal\` go together), keeping/migrating your own external configuration and `data\` as needed. Do not keep an old `_internal` while replacing only the exe.
- The repository's `data/accounts.yaml` contains 5 sample accounts (**the 5th is disabled by default**) plus the author's local `wegame_path`, coordinates, and completion times; replace them with your own configuration.

### 2. Configure the manufacturing queue (`user_config.yaml`)

Department keys: `tech` = Tech Center, `work` = Workshop, `medical` = Medical Center, `armor` = Armor Center.

```yaml
tech:
# 技术中心
  - [骨架狙击枪托, -1]
work:
# 工作台
  - [5.45x39mm BS, -1]
medical:
# 制药台
  - [精密头盔维修包, -1]
armor:
# 防具台
  - [精英防弹背心, -1]
```

- Queue format is `[item name, quantity]`; `-1` means unlimited. Only the first item of each department's queue is processed. Once materials are complete and build is clicked, the first item is consumed (quantity >1 is decremented by 1, `0/1` removes the item, `-1` stays unchanged) — the build button click result is not verified — and the next round moves on to the next item.
- The item name must exist under the corresponding department in `config.yaml`, otherwise `update_wait_list()` raises `Incorrect name`.
- In the shipped sample, `auto_replenish` is `enabled: true / threshold: 3 / quantity: 2`; if the whole section is missing, the program falls back to `false / 3 / 3`.

Advanced settings (keeping the defaults is recommended):

| Field | Description |
|------|-------------|
| `auto_run_until_hour` | **Only applies to the multi-account "循环执行" (Loop execution) scheduler**: when the current hour is **≤** this value, a due run starts automatically without a popup; otherwise a confirmation dialog appears. Shipped default `11` → runs automatically from 00:00 to 11:59; `23` → all day; `0` → automatic only from 00:00 to 00:59 and a popup from 01:00 onward. Falls back to `10` when missing. Single-account mode, a manual "启动全部" (Start All) run, and replenishment are not affected by this value |
| `TESSERACT_PATH` | OCR path. Resolution order: configured value (checked as-is; relative paths are resolved against the current working directory) → `<app root>/dist/Tesseract-OCR/tesseract.exe` → `<app root>/Tesseract-OCR/tesseract.exe`. The EXE release usually hits the `Tesseract-OCR` next to the EXE. **When only replenishment is used (the manufacturing config has not been loaded in this process), the replenishment module does not read this setting** and only locates Tesseract through the last two candidates; once a manufacturing run has imported the configuration, the global Tesseract command is set from the resolved config value and later replenishment OCR uses it too |
| `debug_mode` | Default `false`. When enabled, each `dash_page` round clears and recreates `log/` at the start and saves OCR screenshots. The GUI checkbox only writes this file; the value is read once when the manufacturing config is first loaded (see "Notes") |
| `debug_capture` | Default `false`. Independent debug screenshot-capture switch, unrelated to `debug_mode`; changes take effect immediately (env var `DF_DEBUG_CAPTURE=1/0` takes precedence). When enabled, it writes full-screen PNGs and `manifest.jsonl` under `debug_capture/<time>_<pid>/` without touching `log/`. The same switch also starts/stops the foreground-change event watcher (`foreground_events.jsonl`, `core/foreground_watch.py`). Hooked at 8 "before action" key points of the multi-account login chain (including the login segment shared by replenishment runs); replenishment internals, manufacturing and other flows are not hooked, and there are no per-second ticks; see `core/debug_capture.py` |
| `hotkey` | Global hotkey, default `f8`; read only at GUI startup, so restart the GUI after changing it |
| `auto_replenish` | `enabled` / `threshold` / `quantity`; see "Daily auto-replenishment" |

### 3. Run

**Single-account mode:**
1. Open the game and go to the 特勤处 crafting screen
2. Prepare items that cannot be bought directly in advance (e.g. titanium alloy, intermediate ammo parts / 中级子弹零件)
3. **Run `DeltaForceSS.exe` as Administrator**
4. The program switches to the game automatically and starts the loop; control it from the GUI, or press F8 to toggle

**Multi-account mode (requires `data/accounts.yaml`):**
1. Configure the `wegame.exe` path (leave it empty in the GUI to auto-detect; the sample value `H:\wegame\wegame.exe` is the author's local path)
2. In the GUI "多账号" (Multi-Account) tab, add/edit accounts: click coordinates and scroll-down count; the estimated completion time can be set in the edit dialog (format `HH:MM`, leave empty = not set)
3. **Configure WeGame coordinates and game-load/update waits**: step coordinates, `wait_game_launch` and `wait_game_update` (default 3600 seconds) can be set in the multi-account tab ("获取" / Capture uses a 3-second countdown to capture the mouse position); WeGame/in-game anchor timeouts are fixed code constants; `exit_method` (default `taskkill`) is not shown in the GUI and must be edited manually in `data/accounts.yaml`
4. Click "▶ 启动全部" (Start All) to start one automatic round (it cancels any waiting "循环执行" schedule and starts the 2:00 replenishment watchdog)
5. After this round ends, check "循环执行" (Loop execution) to start the scheduler: the next round is planned from the latest `estimated_end` across enabled accounts + 1 minute; with no valid completion time it waits for "循环间隔(秒)" (Loop interval (s), default 28800); when due, it runs automatically if the current hour ≤ `auto_run_until_hour`, otherwise it asks for confirmation
6. The sample configuration has 5 accounts and enables the first 4 by default; accounts 4/5 use the "向下滚轮次数" (scroll-down count, 1/2) to log in
7. For unattended shutdown, pick A (after manufacturing) or B (after manufacturing and 2:00 replenishment) in the control panel's shutdown-mode dropdown, then click "启动全部" or let the scheduler start the next round. It applies only to the new round started after the selection. Switch back to "关闭" before submission, or use "取消关机" after submission. Windows must permit the shutdown command; other apps will be force-closed at expiry.

> **Login-chain anchors**: Key waits in the login navigation now use screen anchors (login button, account dropdown, WeGame entry/launch button, OCR semantic anchor for "烽火地带", the two lobby/event-popup states, and the "特勤处" top-nav tab). On anchor timeout the program logs the failure and skips that account instead of clicking ahead. WeGame anchor timeout is fixed at 15s, game anchor timeout at 20s and menu anchor timeout at 10s (the old `wait_before_app`/`wait_before_space` settings are removed and ignored); `mode_btn_pos` is no longer used in step 6; "烽火地带" is clicked only once (no double-click since 2026-12-16) and the lobby status is polled right after the click; `wait_game_launch` is now the latest budget for "window appears + window becomes visible" rather than a mandatory full wait: once the window is found it only checks `IsWindowVisible` once per second, and starts polling the "烽火地带" OCR as soon as the window is visible (retry about 1s after a miss, overall deadline `launch_start + wait_game_launch + game_anchor_timeout`); when the window is already foreground it is not brought forward again. When clicking the account-switch button in step 1, if the foreground window was not the WeGame main window before the click but is after it (typically a same-PID `no_active_wnd` window held focus, so the first click only activated the main window), the program confirms the dropdown is still closed and clicks once more; WeGame foreground success is now checked against the exact main-window hwnd.

> **Game updates**: after clicking the Delta Force app in the multi-account login chain, the program reads the WeGame button label in the lower-right corner. When the button says "更新" (Update), it clicks it once to start the update and waits (polling about every 3 seconds, up to `wait_game_update` seconds, default 3600; missing/non-positive values fall back to the default); clicking "停止" (Stop) aborts the wait. Once the button returns to "启动" (Launch), the normal launch flow continues; if the game starts by itself after updating, the program does not click Launch again. Any other label during the update (更新中/暂停/继续 etc.) only keeps waiting without repeated clicks. Update confirmation, disk-space or permission dialogs still need manual handling; on timeout the last detected label is logged and that account is skipped.

> **Resolution limitation of "获取" (Capture)**: WeGame/account coordinates are based on 1920×1080 and are scaled by the screen width at runtime, whereas "获取鼠标位置" records the mouse's current physical pixels. On 2560×1440 / 3840×2160, a value captured directly will be scaled again and miss its target. Capture at 1920×1080, or convert the value manually to a 1080p base value before entering it.

**About the completion time `estimated_end`:**
- Valid format is `HH:MM`; `'—'` (or empty) means not set / no crafting needed this round, and is not used in scheduling.
- A manually set value is used for the current schedule; **after each run the program recalculates it from the remaining times returned by `dash_page` and overwrites it**.
- The current implementation takes the smallest positive value of `remain_times[1:]` (excluding index 0 of the returned list, assumed to be the Tech Center); therefore, **when only the Tech Center is crafting it is not counted**, and if other departments' queues are empty and shorten the returned list, the index may shift (known limitation).

### 4. Daily auto-replenishment

- Trigger: the fixed daily **2:00** watchdog, or clicking "手动补货" (Manual replenish).
- Watchdog creation: only after "启动全部" (Start All) was clicked, or "循环执行" (Loop execution) successfully entered the scheduler (checked while no round was running; checking during a round starts neither the scheduler nor the watchdog) in this run; merely opening the program does not trigger it. If a manufacturing/replenishment round is running at 2:00, it waits for that round (including scheduled retry rounds) to finish before replenishing; otherwise it starts replenishment immediately. **Inside a B shutdown batch** the batch order applies: 2:00 before manufacturing starts → replenish first; 2:00 after manufacturing has started (script running or waiting for `T_C`) → hold as pending and append replenishment after `T_C`; an A batch still skips this replenishment.
- Each replenishment run processes all enabled accounts in order: log in to the game (skipping "click 特勤处") → department tab → Quartermaster (军需处) → Medical department → Collectibles (收集品) screen → check titanium alloy and advanced fuel → if below threshold, increase quantity / fill / buy twice → after both materials, sort the warehouse (ESC → Warehouse → Sort → Confirm).
- The "threshold / quantity" used by a replenishment run are the **current widget values**; a Spinbox saves to `user_config.yaml` only when its arrows are clicked, so a value typed directly without clicking the arrows is not persisted, but it still affects the current replenishment.
- Manual replenishment is not restricted by `auto_replenish.enabled`; if any multi-account round is currently running, clicking it has no effect.

### 5. Notes (read first)

- **Resolution**: only 1920×1080, 2560×1440, and 3840×2160 are supported (exact whitelist); other 16:9 resolutions (e.g. 1600×900) are also rejected by single-account mode. Multi-account and replenishment do not perform the whitelist check, but scale coordinates by the 1920 width ratio, so non-16:9 screens will be off.
- **When debug mode takes effect**: checking "调试模式" (Debug mode) in the GUI writes `user_config.yaml` immediately, but the program reads the value only once when the manufacturing config is first loaded (the first automation start / multi-account run). Checking it **before the first run** works; after one round has run, switching it requires closing and restarting the program. Changes to `hotkey` and `TESSERACT_PATH` also require a restart. With debug on, `log/` is cleared every round; when `is_main_page()` detection fails, failure screenshots are saved to `log/` regardless of debug mode.
- **Interaction behavior of "循环执行" (Loop execution)**:
  - If checked while a round is running, the current implementation only prints "预约将在本轮完成后生效" (the schedule will take effect after this round finishes); it **does not start the scheduler**, and does not start it automatically later. Wait for the round to end, uncheck it, and check it again.
  - Clicking "启动全部" (Start All) cancels a waiting scheduler and immediately runs one round.
  - While waiting for the scheduled time the "停止" (Stop) button is disabled; unchecking "循环执行" exits the scheduler. Choosing "No" in the confirmation dialog exits the scheduler, but the checkbox may remain checked; after stopping/cancelling, the UI state and `loop_var` are not necessarily in sync, so uncheck/re-check manually if needed.
  - **Pressing F8 while only waiting for a scheduled run starts single-account mode**, rather than stopping the schedule; the scheduler and single-account mode can coexist (so a multi-account run may start when the time comes). To cancel the schedule, uncheck "循环执行".
- **Automatic-shutdown safety**: in A the target is "next-round appointment time `T_C` + 5 minutes"; B uses the later of `T_C` and one completed 2:00 replenishment + 5 minutes. `T_C` comes from the existing scheduling rule (latest `estimated_end` + 1 minute, or `loop_interval`); no fixed 8h30 is added, and the program does not check whether in-game crafting actually completed. The program must stay running while waiting for `T_C` or 2:00; closing the window clears an unsubmitted batch. The command uses `/f` and can discard unsaved work in other apps. If Windows policy rejects it or another shutdown is already pending, the program reports failure and does not force another mechanism. A plan accepted by Windows survives program exit or crashes and cannot be adopted/cancelled by a new process. A successful cancel does not restart stopped monitoring or replenishment. Armed/planned shutdown blocks single-account starts and replenishment.
- **Watchdog lifecycle**: unchecking "循环执行" does **not** stop an already-started 2:00 replenishment watchdog; if no round is executing at 2:00 later, replenishment may still start directly. Only clicking "停止" (which sets the stop flag, is available only while a round is running, and interrupts the watchdog) or closing the program stops the watchdog. Each "启动全部" creates a new watchdog, so repeated clicks may produce duplicate watchdogs (known risk).
- **Failure retries**: automatic retries happen only in "循环执行"/scheduled mode, up to 3 times. Triggers are WeGame activation failure, login/navigation failure, an outer exception in the round, or valid completion times of at least two accounts differing by more than 8 hours (after correcting for crossing midnight). A manual "启动全部" round does not retry. Page detection failure or an exception inside a single manufacturing round **does not** set the failure flag and usually marks that account as `'—'`, so it may not trigger a retry (known limitation).
- **Stop responsiveness**: the stop signal takes effect at interruptible wait points; a manufacturing/purchase/replenishment click sequence in progress is not interrupted immediately and must wait for that short flow to finish.
- **Single-account exceptions/retry**: when not on the manufacturing page it reports "界面异常" (abnormal screen) and retries after about 30 seconds; for a multi-account account, the manufacturing step (`single_cycle`) returns immediately on a page error without waiting 30 seconds, and the account is then usually recorded as `'—'` before exiting that account / moving to the next one. After a normal single-account round, the program waits 3 seconds after the callback and then `min(remaining time) + 30 s` (with ±20% jitter).
- **Exit method**: actual behavior follows `exit_method` in `data/accounts.yaml` (`alt_f4` / `wm_close` / `taskkill`; default `taskkill` when missing), but the hardcoded line "步骤11 自动退出: (taskkill 强制结束)" in the GUI navigation phase is inaccurate when another method is configured. Window detection relies on the exact window title (with two trailing spaces).
- **Account editing**: the completion time `'—'` is displayed as empty in the edit dialog; confirming without changing it writes back an empty string (both behave the same for scheduling/failure detection, but the "no crafting needed" marker is lost). The add/edit dialog has no "enabled" field (new accounts are always enabled; editing keeps the existing state).
- **External edits overwritten**: saving account/WeGame settings from the GUI writes the whole `accounts.yaml` back (both `accounts` and `wegame`); if you edit the file externally while the program is running, a GUI save or "启动全部" may overwrite it with the old in-memory values. The scheduler re-reads `accounts.yaml` at the start of each round, so unsaved GUI changes (including `loop_interval`) may be lost.
- **Recipe selection**: the GUI only changes the first item's name; if that department has no queue, saving creates `[[item name, -1]]`. The first queue item is consumed/shifted after the build button is clicked (the click result is not verified).
- **Other**: the three `.300 BLK` ammo types share the same name, so pin it manually; a long time in the background may require reconnecting to the network; multi-account estimated completion times, retries, and similar logic are subject to the limitations above.

## Running from Source and Development

Requires Windows and Python 3.11; the repository uses the conda environment `deltaforce` (`D:\Anaconda3\envs\deltaforce`) by default.

```bash
conda run -n deltaforce pip install -r requirements.txt
conda run -n deltaforce pip install -r requirements-dev.txt   # pytest
set PYTHONIOENCODING=utf-8
D:/Anaconda3/envs/deltaforce/python.exe gui/app.py
```

- CLI debugging: `D:/Anaconda3/envs/deltaforce/python.exe main.py` (single-account only, no GUI/multi-account).
- Tests: `D:/Anaconda3/envs/deltaforce/python.exe -m pytest tests -q` (12 files and 141 test cases; all passed on 2026-12-22). The tests do not launch the game and never execute a real shutdown, but require the full runtime dependencies to be installed; in particular, `test_resolve_tesseract_missing_falls_back` depends on a local `dist/Tesseract-OCR/tesseract.exe`, so a clean clone needs Tesseract prepared first. The shutdown state machine/time calculation and the panel's batch pump order have tests (`test_shutdown_batch.py`, `test_shutdown_batch_panel.py`); the timer thread, Tk wiring and real Windows shutdown command still need manual smoke testing.
- Packaging: `build.bat` (must be run from the repository root; requires PyInstaller to be installed and `dist/Tesseract-OCR/` to be prepared, and hardcodes the local conda path). See the [packaging design](docs/superpowers/specs/2026-06-19-pyinstaller-packaging-design.md) for details.
- Project structure: `core/` (business core: automator / config_store / vision / ocr / wegame_switcher / replenishment / utils), `gui/` (entry point and UI), `tests/`, `packaging/`, `docs/`; the root-level `config.yaml`, `user_config.yaml`, and `data/accounts.yaml` are configuration files. Any OCR scripts under `scripts/`, if present, are early experiments not tracked in version control.
- For more detailed architecture, configuration fields, the thread model, and known implementation limitations, see [docs/architecture.md](docs/architecture.md), [AGENTS.md](AGENTS.md), and the [design document](docs/superpowers/specs/2026-07-13-replenishment-design.md).

## Project information

### Completed features
- Full-item automatic manufacturing and collection
- Automatic material purchasing (exchange items are not supported)
- Full automation for the four departments: Tech Center / Workshop / Medical Center / Armor Center
- 16:9 screen support for 1080p / 1440p / 4K (PIL ImageGrab screenshots)
- Multi-account batch manufacturing (WeGame switching), account list and estimated completion time management
- Scheduling: scheduled monitoring, failure retries (3), 3-second mouse-position capture, configurable game-load wait
- GUI (real-time logs, status feedback, global hotkey, recipe editing)
- Daily auto-replenishment (titanium alloy / advanced fuel, independent quantity regions) and automatic warehouse sorting afterwards
- Two one-shot, cancellable Windows shutdown modes: A after manufacturing finishes; B after manufacturing and the 2:00 replenishment both finish (manufacturing is judged by the next-round appointment time; shutdown = last condition + 5 minutes)
- PyInstaller EXE packaging

### Known issues
- The three `.300 BLK` ammo types share the same name; pin it manually
- A long time in the background may require reconnecting to the network
- Multi-account "循环执行" interaction limitations: checking during a run does not start the scheduler, unchecking does not stop the watchdog, F8 during a scheduled wait starts single-account mode, etc. (see "Notes")
- Multi-account estimated completion always excludes index 0 and assumes `dash_page` returns a fixed-length list, so empty queues may shift the index; exceptions inside `single_cycle` do not trigger a failure retry
- Changes to debug mode / hotkey / `TESSERACT_PATH` require a restart (toggling debug before the first run takes effect)
- GUI "获取" coordinates record physical pixels; on 2K/4K screens they need to be converted to 1080p base values
- The GUI "步骤11 自动退出" text is hardcoded to taskkill and may not match the actual `exit_method`
- See [Section 9 of docs/architecture.md](docs/architecture.md#9-已知实现限制与注意点) for other implementation-level limitations

### Documentation
- [docs/architecture.md](docs/architecture.md) — current architecture, flows, configuration reference, known limitations
- [docs/superpowers/specs/2026-07-13-replenishment-design.md](docs/superpowers/specs/2026-07-13-replenishment-design.md) — replenishment design (current implementation)
- [docs/superpowers/specs/2026-06-19-pyinstaller-packaging-design.md](docs/superpowers/specs/2026-06-19-pyinstaller-packaging-design.md) — packaging design (current implementation)
- [docs/superpowers/plans/2026-07-13-replenishment-plan.md](docs/superpowers/plans/2026-07-13-replenishment-plan.md) — historical implementation plan (archived; do not follow)
- [AGENTS.md](AGENTS.md) — developer / coding-assistant quick reference and version history
- [补货流程](补货流程) — replenishment steps and coordinates quick reference
