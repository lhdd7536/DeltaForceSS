# 当前实现架构与设计

> **校对基线**：2026-12-14，基于 `main` 分支提交 `1510968` 及其后的工作树源码。
> 本文描述**当前实际行为**，不是目标方案；若与源码不一致，以源码为准，并请同步修订本文与 [AGENTS.md](../AGENTS.md)。
> 相关文档：[README](../README.md)（使用说明）、[打包设计](superpowers/specs/2026-06-19-pyinstaller-packaging-design.md)、[补货设计](superpowers/specs/2026-07-13-replenishment-design.md)、[历史补货实施计划](superpowers/plans/2026-07-13-replenishment-plan.md)。

## 1. 总览

Delta Force 自动制造程序，Windows only。默认以 tkinter GUI 启动，业务逻辑通过截图 → OCR → 模拟鼠标/键盘完成。

| 模式 | 入口 | 说明 |
|------|------|------|
| 单账号制造 | GUI“单账号”标签页 或 `python main.py`（仅调试） | 循环检测四个制造部门，收集已完成物品并继续制造 |
| 多账号批量制造 | GUI“多账号”标签页 `AccountPanel` | 通过 WeGame 切换账号，逐账号“登录 → 一轮制造 → 退出”，支持预约调度与重试 |
| 每日自动补货 | 多账号页“手动补货”或 2:00 看门狗 | 逐账号登录并检查钛合金、高级燃料库存，补货后整理仓库 |

### 目录与模块

```text
core/                     业务核心（不依赖 tkinter）
  automator.py            单账号制造主循环、仪表盘、列表、制造、购买材料
  config_store.py         config/user_config 加载、全局状态、坐标缩放、写回队列
  vision.py               截图、二值化、列表单元格切分、调试图片
  ocr.py                  OCR 识别、模糊匹配、计时器解析
  wegame_switcher.py      WeGame 窗口查找/激活、点击、导航步骤、退出
  replenishment.py        补货导航、库存 OCR、购买、整理仓库
  debug_capture.py        独立调试截图捕获（开关/会话目录/清单；已接入登录链 8 个关键点）
  anchors.py              登录链画面锚点（模板/ROI/OCR 语义锚点；不负责等待与输入）
  foreground_watch.py     登录链前台切换事件监听（WinEventHook → foreground_events.jsonl）
  round_report.py         单轮制造的严格结果与关机确定性评估（不依赖截图/OCR）
  power_control.py        一次性关机预约状态机、目标计算、Windows shutdown.exe 后端
  shutdown_batch.py       关机批次纯状态机（A：制造完成 / B：制造完成且补货完成）
  tesseract_runtime.py    pytesseract 子进程 CREATE_NO_WINDOW 补丁（防止隐藏控制台抢前台）
  utils.py                路径、抖动、YAML 读写、Tesseract 定位、点击原语
assets/anchors/           登录链锚点灰度模板来源（PNG，源图裁剪；随 PyInstaller 打包）
gui/
  app.py                  GUI 启动入口
  main_window.py          主窗口、单账号页、全局热键、日志重定向
  account_panel.py        多账号页：账号/WeGame 配置、调度、补货、重试、自动关机接线
main.py                   单账号命令入口（从 core.automator 重导出 main）+ 调试函数
packaging/runtime_hook.py PyInstaller 运行时钩子（Tcl/Tk 路径）
config.yaml               物品表、制造/补货坐标、OCR 配置
user_config.yaml          制造队列、调试/热键/Tesseract/自动补货/自动执行时段
data/accounts.yaml        账号列表与 WeGame 配置
tests/                    pytest（逻辑测试；部分用例导入完整 GUI 依赖）
scripts/                  本地遗留 OCR 实验脚本（已 .gitignore，未纳入版本控制）
docs/                     架构、设计与归档文档
```

关键分层：`config_store` 是单账号的模块级状态；`automator` 通过 `from core import config_store as cs` 读取；`vision`/`ocr` 也读取 `cs.debug_mode`、`cs.config` 等。多账号调度运行在 `AccountPanel` 中，通过 `import main as auto_module; auto_module.main(..., single_cycle=True)` 复用单账号的一轮制造。

## 2. 单账号制造

### 2.1 主循环 `core.automator.main(stop_event=None, status_callback=None, single_cycle=False)`

1. 入口先把 `cs._global_stop_event = stop_event`；`win32gui.FindWindow('UnrealWindow', '三角洲行动  ')` **只在进入循环前执行一次**，循环内不重新查找/校验。
2. 循环条件 `stop_event is None or not stop_event.is_set()`。每轮：
   - `high_beep()`（在后台线程播放，不阻塞主流程）→ 可中断休眠 0.5s → `ShowWindow(hwnd, SW_RESTORE)`；
   - `set_screen_resolution()` 校验分辨率并计算 `scale_factor` → 将 `config['departments_coords']` 递归缩放写入 `cs.departments_coords`；
   - `_wait_for_dashboard(8.0)`：**就绪即走**，每 0.45s 用 `is_main_page(attempts=1, save_fail_shots=False, save_debug=False)` 探测 `tech_dep_region`，命中“技术中心”立即继续（打印 `[初始化] 仪表盘已就绪（耗时 x.xxs）`）；8s 未命中打印未就绪并返回 `False`；收到停止信号返回 `None`，`main` 打印“用户手动停止”后返回。替换了原先固定的 6s 等待（正常 1~2s 即可进入检测）；
   - `update_wait_list()` → `dash_page(skip_main_page_check=ready)`（轮询命中时跳过重复的 `is_main_page()` 校验；超时则由 `dash_page` 复检 2 次并保存失败截图）→ 再次 `update_wait_list()`；
   - 若有 `status_callback`，回调 `status_callback(remain_times, cs.wait_list)`；
   - `single_cycle=True`：打印并返回；否则再可中断休眠 3s；
   - `remain_time = (min(remain_times) if remain_times else 0) + 30`，打印倒计时，`low_beep()`，可中断休眠 `remain_time`。
3. 停止：`_interruptible_sleep(seconds)` 先 `calc_jitter(seconds)`；若 `cs._global_stop_event is not None`，返回 `event.wait(timeout=actual)`（被 set 时立即返回 `True`，否则等满后返回 `False`）；否则 `time.sleep(actual)` 返回 `False`。`main`、`dash_page`、`list_page_operation` 的循环/等待点检查返回值；`craft`、`buy_material`、`initalize_preparation`、`scroll_down_x4` **忽略**返回值，因此这些步骤中按停止不会立刻中断，要回到检查点才退出。
4. `status_callback` 的调用时机：
   - 正常一轮 `dash_page()` 后调用，参数为 `dash_page()` 返回的剩余时间列表和当前 `wait_list`；
   - `single_cycle=False` 且通用异常、`stop_event` 非空时，也会回调 `([0, 0, 0, 0], {k: None ...})` 后返回；
   - `IncorrectPageError` 不回调；`single_cycle=True` 的所有异常路径也不回调。
5. 异常处理：
   - `IncorrectPageError`：`low_beep()`、打印；`single_cycle` 直接返回；否则可中断休眠 30s 后重试（检测到停止则返回）。
   - 其他 `Exception`：`low_beep()`、打印；`single_cycle` 直接返回；`stop_event is not None` 时按上条回调后返回；CLI（`stop_event is None`）`input('程序异常, 按 *回车* 键退出')` 后返回。

### 2.2 页面检测 `is_main_page(attempts=2, save_fail_shots=True, save_debug=True, verbose=True)`

- 进入即 `os.makedirs(cs.OUTPUT_DIR, exist_ok=True)`（与 debug 开关无关）。
- 最多 `attempts` 次（默认 2）对 `tech_dep_region`（当前 `[194, 245, 90, 35]`）截图并 OCR：`--psm 7 -l chi_sim`，判断文本是否包含“技术中心”。两次之间无等待。
- `save_fail_shots=False` 时失败直接返回 `False`、不落盘失败截图（供 `_wait_for_dashboard` 高频轮询）；`save_debug=False` 时 `screenshot()` 不写调试图；`verbose=False` 时不打印每次 OCR 的 DEBUG 行。
- `save_fail_shots=True`（默认）且失败：无论 `debug_mode` 是否开启，都保存全屏 BGR 图 `*_main_page_fail_full.png` 与区域彩色图 `*_main_page_fail_region_{x},{y},{w},{h}.png` 到 `log/`（`cs.OUTPUT_DIR`），返回 `False`；`dash_page()` 随即抛出 `IncorrectPageError`。debug 开启时 `screenshot()` 还会额外落盘其 4 张调试图。

### 2.3 仪表盘 `dash_page(skip_main_page_check=False)`

1. `cs.debug_mode` 为真时先 `setup_output_directory(cs.OUTPUT_DIR)`：**清空并重建整个 `log/`**。
2. `skip_main_page_check=False`（默认）时 `is_main_page()` 失败 → `raise IncorrectPageError()`；`True` 表示调用方（`main` 的 `_wait_for_dashboard`）已确认就绪，跳过重复校验。
3. 全屏 `screenshot('gray', 'department_status')`；`get_remain_times()` 按 `departments_coords['dash_page']` 的 YAML 顺序（tech、work、medical、armor）逐部门调用 `department_status()`。状态含义：
   - `-1`：已完成可领取；
   - `-2`：空闲中；
   - `> 0`：进行中的剩余秒数。
   - 边界 `0`（如 OCR 解析为 `0:00:00`）：不属于 -1/-2，不计入 `valid_timer_count`（要求 `> 0`），最终汇总时按“占用中”打印并追加 `0`。
4. 首轮处理每个部门：
   - `-1`：**无论该部门队列是否为空**，点击 `free` → 等 3s → 发 `space` → 等 3s，然后视作 `-2`；若 `cs.wait_list[dep]` 非空，再点击 `free` → 等 3s → `list_page(dep)`，仅当返回 `True` 才加入 `processing_department`。
   - `-2` 且 `cs.wait_list[dep]` 非空：点击 `free` → 等 3s → `list_page(dep)`，返回 `True` 才加入 `processing_department`。
   - 任一等待点检测到停止则 `return []`。
5. 重试最多 3 轮：每轮先可中断休眠 5s，再重新截图并识别全部部门。`valid_timer_count = 各部门状态 > 0 的数量`；为 0 则 `continue`（跳过整轮，即使有部门显示已完成）。只处理不在 `processing_department` 的部门：
   - `-1` 且 `wait_list[dep]` 非空：`free` → 3s → `space` → 3s → `free` → 3s → `list_page(dep)` → 0.5s，然后**无条件**加入 `processing_department` 并置 `has_new_work=True`（忽略 `list_page` 的返回值）。
   - `-2` 且 `wait_list[dep]` 非空：`free` → 3s → `list_page(dep)`，仅返回 `True` 时加入集合并置 `has_new_work=True`。
   - 整轮无新增工作则 `break`；否则继续下一轮（最多 3 轮）。
6. 最终再次截图识别，构造返回值 `remain_times` 并打印：
   - `-1`：追加 `0`；
   - `-2`：仅当 `wait_list[dep]` 非空时追加 `0`；队列为空时**不追加**；
   - `> 0`：追加秒数。
   因此返回列表**不保证 4 项**，顺序依赖 YAML 中 `dash_page` 的键顺序；提前停止时返回 `[]`。

### 2.4 列表导航 `list_page(department)` / `list_page_operation(department, category, target)`

- `wait_list[dep]` 的结构是 `[category, target_name]`；`list_page` 解包后调用 `list_page_operation`。每个部门只取 `user_config.yaml` 队列首项。
- `reference = config['departments'][department][category]`，`factor = config['OCR_factors'][department]`；每轮最多 100 次。
- 每轮先 `match_list_items()` 对列表区域做灰度截图、Canny、Hough 水平线检测和单元格切分。
- 顶部判定：取 `cells[0]` 的 OCR 文本 `current_top_item`，与上一次顶部 `last_top_item` 做 `fuzz.ratio`；`score >= factor` 且 `last_top_item` 不含“侧置”时，判定列表到底/目标未找到 → 发 `esc`，返回 `False`。该判定从第 2 轮才开始，且“侧置”豁免只检查**上一次**顶部。
- 对每个单元格 OCR 后调用 `best_match_item(text, reference)`（`fuzz.ratio` 取唯一最高分）；仅当 `match == target and score >= factor` 时，调用 `craft((x, y_offset + y), department)` 并直接返回其结果。
- 本轮无命中则 `scroll_down_x4(black_spot)`：移动后滚轮 4 次 `-120`（每次固定 sleep 0.1s），再可中断休眠 1s（返回值忽略）。
- 100 轮耗尽：发 `esc`，可中断休眠 0.3s，返回 `False`；循环头检测到停止时发 `esc` 返回 `False`。`match_list_items()` 的异常向上冒泡到 `main` 的通用异常处理。

### 2.5 制造与材料 `craft()` / `initalize_preparation()` / `buy_material()` / `find_buy_state()`

`craft(coordination, department=None)`：

1. 点击物品 → 可中断休眠 1s → `initalize_preparation()`；
2. 材料齐全：点击 `build_position` → 等 3s → 若 `department` 为真则 `write_user_config(department)` 消耗队列首项 → 发 `esc` → 等 1s → 返回 `True`；
3. 材料不齐：发 `esc` → 等 1s → 返回 `False`，不消耗队列。
4. 代码**不校验建造按钮点击结果**；`write_user_config` 仅表示“已尝试建造”。不传 `department` 时即使建造成功也不消耗队列。

`find_buy_state()`：全屏 `screenshot('binary', 'buyState')`；遍历 `buy_points` 两项，各裁 `buy_size`（`[36,36]`）区域，`白像素数 / 区域像素数 >= 0.05` 时返回该索引（`0` 或 `1`；对应“三材料/四材料”缺料按钮的位置），都不满足返回 `-1`。

`buy_material()`：对 `price_point/price_size` 区域循环最多 11 次 `screenshot('combined_binary', ...)` + `OCR_price`：

- `price is not None` 且不是最后一轮（`i < 10`）：点击 `price_position`，等 3s，继续 OCR；
- 最后一轮（`i == 10`）仍识别到价格：发 `esc`，等 1s，返回 `-1`（判定缺货/买不到）；
- 某轮 `price is None`：立即返回 `None`。

当前实现中 `buy_material()` 实际只可能返回 `-1` 或 `None`（`OCR_price` 自身可返回 `0`，但循环在 `i == 10` 时直接返回 `-1`）；docstring 中“返回 int 价格”的说明不成立。

`initalize_preparation()`：

1. `find_buy_state() == -1` → 直接返回 `True`；
2. 否则点击 `buy_positions[buy_state]`（注意：检测用 `buy_points`，点击用 `buy_positions`）→ 等 3s → `price = buy_material()`；
3. `price == -1`：仅打印“购买失败/可能缺货”（`esc` 已由 `buy_material` 发出）；
4. `price == 0`：打印“缺少无法购买的物品，例如高级燃料，钛合金”并发 `esc`——该分支当前**不可达**；
5. `price is None`：不打印、不发 `esc`；
6. 重新 `find_buy_state()`，返回 `buy_state == -1`。

因此“高级燃料、钛合金等无法购买的材料”能否最终被 `craft()` 判为材料不足，取决于 `buy_material()` 返回 `None` 后重新 `find_buy_state()` 时界面上的缺料按钮是否仍被识别到；代码本身没有额外的购买成功校验。

### 2.6 部门状态与 OCR / 图像

- `department_status(dash_img, dep_coords, dep_name='')`：
  1. 裁 `free/free_size` → 调 `OCR_is_free_with_text()` 只做**一次** `-l chi_sim` OCR，返回 `(是否空闲中, 原始文本)`（内部与“空闲中”做 `fuzz.ratio`，`> 60` 则 `is_free=True`），同一结果用于打印 `[DEBUG department_status]` 行（该行不受 `debug_mode` 控制）→ `is_free` 为真返回 `-2`，否则继续。`OCR_is_free()` 仍保留，内部转调 `OCR_is_free_with_text()`。
  2. 裁 `timmer/timmer_size`，`OCR_remain_time()` 用 `--psm 7` + 白名单 `0123456789:`；原始输出严格为空串 → `None`；仅空白则 strip 后为 `''`。两者经 `time_to_seconds()` 都无法解析，最终均为 `-1`。
  3. `time_to_seconds()` 按 `:` 拆成**恰好 3 段**转整数秒；任何解析失败（如 `MM:SS`、噪声 `7`、字母）→ `None` → `department_status` 返回 `-1`。不校验时/分/秒范围。
  4. 可解析时返回秒数。
- `OCR_item_name()` 使用 `config['OCR_configs'][dep]`；把“番”替换为“盔”；debug 时打印替换后、strip 前的文本。`best_match_item()` 只 `strip()` 输入，遍历 reference 取 `fuzz.ratio` 最高分（严格 `>`，并列取先出现者），无命中返回 `(None, 0)`。
- `OCR_price()`：`--oem 3 --psm 6` + 白名单 `0123456789,`；删掉所有非数字字符；为空返回 `None`；否则 `int(price)`（可为 0）；打印识别结果。

**截图 `core.vision.screenshot(type='binary', hint='placeholder', region=None, save_debug=True)`**：

- 区域给定时 `ImageGrab.grab(bbox=(x, y, x+w, y+h))`，否则全屏；RGB→BGR 得 `original_img`；再转灰度并求 Otsu 阈值；`final_thresh = max(otsu_thresh, 50)`，全屏（无 region）再减 10；以该阈值做 `THRESH_BINARY` 得 `binary`。
- `type='binary'` 返回 `binary`；`'original'` 返回 BGR 图；`'gray'` 返回灰度；`'combined_binary'` 额外对红色通道以固定阈值 128 二值化后与 `binary` 异或（用于价格页）；其他类型抛 `ValueError`。
- `debug_mode` 为真且 `save_debug=True`（默认）时，**任何 type** 的调用都会保存 `{时间戳}_{hint}_original/_gray/_binary/_combinedBinary.png` 四张图；`save_debug=False` 供就绪轮询等高频截图场景使用。其中保存的 `combinedBinary` 用红色通道 **Otsu** 阈值后异或，与 `combined_binary` 返回值（固定 128）不同，仅用于观察。
- `cropImage()` 在 debug 下保存 `{时间戳}_cropped_{x},{y},{w},{h}.png`；`match_list_items()` debug 下保存 `list_lines`（把边缘图转 RGB 后画绿线保存）。
- `match_list_items()`：`list_point/list_size` 区域灰度截图 → `Canny(10, 40)` → `HoughLinesP(..., threshold=100, minLineLength=list_size[0]*0.8, maxLineGap=50)` → 收集水平线 (`abs(y2-y1) < 5`) → `cut_by_lines()` 按线切分，`minArea = int(item_size[0]*item_size[1]*0.8)`（实际比较 `cell.size` 像素总数并严格 `>`，非黑像素数；`cut_by_lines` 会原地向传入列表 append 图像高度并排序），返回 `[(cell_img, center_y)]`。边界：`lines is None` 抛异常（debug 下会在 `debug_visualize_lines` 先抛 `TypeError`）；若 `lines` 非空但无水平线，`horizontal_lines` 为空列表，`cut_by_lines` 补入图像高度后**按当前区域尺寸会把整图当作一个 cell 返回**（348×816 远大于 24,729 的 `minArea`）；`if horizontal_lines is None` 为死代码。

## 3. 多账号模式（`gui/account_panel.py` + `core/wegame_switcher.py`）

### 3.1 流程总览

`AccountPanel` 按 `data/accounts.yaml` 中 `enabled` 为真的账号顺序执行。一个“制造轮”`_run_one_cycle()`：

```
逐账号:
  激活 WeGame → 等 3s
  步骤 1-9 登录并导航
  步骤 10 main(stop_event, status_callback, single_cycle=True)  // 启动即走
  由 remain_times 计算 estimated_end 并写回 accounts.yaml
  步骤 11 退出游戏 → 退出 WeGame → 等 3s
所有账号结束后:
  根据 estimated_end 判断是否失败 → 预约模式下决定重试
  退出 WeGame
```

`_start_scheduler()`（“启动全部”）会：校验没有正在执行的轮次、没有单账号 worker、`accounts` 非空 → `_save_wg_config()`（失败不阻断）→ 若在预约监控则 `loop_var.set(False)` → 启动 `scheduler_thread` 执行 `_run_one_cycle` → 无条件新建并启动一个 `_replenish_watchdog` 线程。

### 3.2 登录导航 `_login_and_navigate(account, wg_cfg, skip_step9=False)`

| 步骤 | 实际行为 |
|------|----------|
| 0 | 先等 `check_login_button`（登录按钮模板）命中；WeGame 各锚点超时统一用固定常量 `WEGAME_ANCHOR_TIMEOUT = 15` 秒；超时或 `_user_stop` 返回 False |
| 1 | 取 `switch_account_btn_pos`；**仅当值为真**才调用 `_click_switch_account_and_wait_panel(name, switch_pos, wegame_hwnd, 15s)`：记录点击前后前台 hwnd → 点击账号管理（点击 + 1s）→ 若点击前前台不是 `activate_wegame()` 返回的 WeGame 主窗口、点击后变成该主窗口（典型：同 PID 的 `#32770 "no_active_wnd"` 占着前台，首击只激活主窗口），先用 `check_account_list_open` 并再给 1s 渲染宽限确认面板仍未展开，再补点一次；随后等 `check_account_list_open`（ROI `[852,607,216,105]` 灰度<45 占比 >0.75 **且** 登录按钮模板分 <0.70，即面板遮住按钮）；假值跳过本步与该等待 |
| 2 | `scroll_before_click > 0`：`scroll_then_click(click_pos, N)`（内部逻辑同原实现）；否则 `click_account`（缩放点击 + 0.5s）→ 等 `check_login_ready`：**只要求登录按钮模板完整命中（≥0.88）**，下拉面板暗像素占比仅写调试文字、不参与判定（深色登录背景占比可达 0.71；列表展开时按钮模板分会降到 0.18–0.31） |
| 3 | `click_login(login_btn_pos)`（缩放点击 + 2s）→ 等 `check_game_app_tile`（左侧“最近在玩→三角洲行动”模板） |
| 4 | 等 `check_game_app_tile` 命中后读取前台进程：若进程名小写含 `gameinput` → `taskkill /f /im GameInputSvc.exe` + 等 1s；`jitter_sleep(0.5)` → `click_game_app(game_app_pos)`（+1s）→ 等待 `detect_launch_button_state` 判定右下角按钮为“启动”或“更新”（WeGame 锚点超时 15 秒） |
| 5 | 按钮状态为 `launch`：`login_05_before_click_launch` → `click_launch_btn(launch_pos)`（点击 + 2s）。状态为 `update`：`login_05_before_click_update` → `click_launch_btn(launch_pos)` 点击一次开始更新 → `_wait_for_game_update_ready(name, wait_game_update)` 每约 3 秒轮询（每轮检查 `_user_stop`）：`find_window` 找到游戏窗口则视为更新后自动启动，跳过第二次点击直接进入步骤 6；否则等按钮恢复 `launch` 后再 `login_05_before_click_launch` → `click_launch_btn(launch_pos)`。点击更新后，按钮显示“更新/更新中/暂停/继续/百分比”等任何非 `launch` 状态都只继续等、不重复点击。`wait_game_update` 默认 3600 秒（缺失/非数字/≤0 回退默认），超时打印最后识别结果、调用 `snapshot('anchor_timeout', phase='timeout', extra={'anchor': 'game_update', ...})` 并返回 False。`launch_start` / `load_deadline` 从真正点击启动或发现自动启动的游戏窗口时起算，不含更新等待时间。 |
| 6 | （若步骤5 更新后游戏已自动启动，`hwnd` 已确定，跳过窗口出现轮询）先以 `wait_game_launch` 秒为窗口出现预算轮询 `find_window`（`time.monotonic()` 计时）；找到窗口后**不再等满配额**，改用 `win32gui.IsWindowVisible` + 1s 抖动轮询等待窗口显示可见（含可见等待与模式检测的总截止 `load_deadline = launch_start + wait_game_launch + game_anchor_timeout`）。可见后 `_ensure_game_foreground(hwnd, game_anchor_timeout)`：若 `_game_is_foreground(hwnd)` 已为真直接返回（不再 `bring_to_foreground` 的 1s 等待），否则反复 `bring_to_foreground(hwnd)` 并校验前台 hwnd 或同 PID，失败/超时打印当前前台进程并返回 False，**不执行 OCR**。`_check_mode_label` 在 OCR **前后**都验前台（被切走时先尝试重新置前，OCR 后若已被切走则作废结果）。整屏 OCR 找“烽火地带”（PSM 11 的 1.0×，未确认再试 1.5×；候选局部放大 2× 用 PSM 6 复检并合并同一行 token，fuzzy≥85），用命中框的 `center` 作为动态点击坐标。外层 `mode_attempt` 最多 3 次：OCR 命中后再验前台、`_capture` 后再验前台、点击前用即时坐标；若 OCR 后/截图后前台已切换则丢弃本轮不点击并重新等待 OCR；命中后只调用 `click_game_mode(center)` 点击**一次**（2026-12-16 规则更新：不再双击），`click_game_mode` 点击后不再固定 sleep，直接转入 `_wait_for_game_lobby` 轮询大厅/弹窗状态（若点击后前台被切走也转入状态等待）。`find_text_anchor()` 在某个粗扫候选放大复检确认命中后，跳过中心落在该命中 bbox 内的其它粗扫碎片候选，避免同一“烽火地带”标签被拆成多个 token 时重复 OCR。**不再使用 `mode_btn_pos` 的固定值**。模式锚点等待使用剩余总预算 `load_deadline - time.monotonic()`（每次 `mode_attempt` 重算），`_wait_for_anchor(..., interval=1.0)` 未命中后约 1s 再试；总预算耗尽 → 返回 False。`game_anchor_timeout` 为固定常量 20 秒（`GAME_ANCHOR_TIMEOUT`），用于置前、模式等待与大厅锚点超时。2026-12-15 00:12 的实测是：OCR 开始时前台是游戏、OCR 耗时 3.3s 期间 WeGame 弹窗抢回前台，旧代码用 OCR 之前的命中坐标点击到了 WeGame；**事后那张 `login_06_before_click_mode` 截图（WeGame 页面）本身并不含“烽火地带”，对它重新 OCR 返回 None**，命中来自切换前的游戏截图。所以只做 OCR 前的前台校验不够，必须校验 OCR 完成后到点击瞬间的前台 |
| 7 | 仅在 `_game_is_foreground(hwnd)` 为真时调用 `detect_game_state()`；前台不是游戏窗口时不判定（不发送空格/Tab），并最多每秒尝试一次 `bring_to_foreground(hwnd)` 以在前台被抢走后恢复。`popup_continue` 命中（优先）→ `press_space()` 单次，最多 3 次，继续轮询；`lobby_hud` 连续两次命中 → 通过；`unknown` 继续等；`game_anchor_timeout`（固定 20 秒）超时 → False |
| 8 | `press_tab()` 后等 `topnav_teqinchu` 模板（超时固定 `MENU_ANCHOR_TIMEOUT = 10` 秒；同样要求前台为游戏窗口），超时后检测状态（同样要求前台）：`popup` → `_wait_for_game_lobby` 关闭并确认大厅后重试 Tab，`lobby` → 重试 Tab，`unknown` → False；Tab 最多 2 次 |
| 9 | `skip_step9=False`：`click_dash_entry(dash_entry_pos)`（点击 + 0.6s；页面就绪改由步骤 10 的 `_wait_for_dashboard` 轮询保证，原固定 3s 已移除）；`skip_step9=True`（补货）：只打印跳过 |

锚点实现位于 `core/anchors.py`（不负责等待与输入）：模板来自 `assets/anchors/`，按 1920×1080 基准定位；`grab_screen_gray_base()` 每次抓主屏并归一到 1920×1080 灰度图。模板匹配使用 `TM_CCOEFF_NORMED`，阈值 0.88，各模板的搜索窗与文件见 `TEMPLATE_SPECS`；`check_account_list_open` = 暗像素占比 >0.75 **且** 登录按钮模板分 <0.70；`check_login_ready` 只要求登录按钮模板命中（暗像素占比仅写调试文字，深色登录背景会达到 0.71 但列表实际已收起）；`detect_game_state` 同时匹配 `lobby_hud` 与 `popup_continue` 并让弹窗优先。步骤 5 的 `detect_launch_button_state()` 不依赖静态“更新”模板：先用现有 `launch_button` 整按钮模板（≥0.88）判 `launch`；未命中时在 `launch_button` 搜索窗 `(1360,850,360,130)` 内用 HSV 橙色掩码（H 10–30、S≥80、V≥150，最大连通域面积≥5000 像素）定位按钮本体，再把橙色区域内缩 8px 的文字区灰度/Otsu 二值化、放大 2× 后以 `chi_sim --psm 7` OCR，规范化中文并先排除“更新中/正在更新/启动中/下载/暂停/继续/取消/停止/重试/失败/完成/等待”等进度或异常词，再与“启动/更新”做 `fuzz.partial_ratio`，≥90 才判为对应状态（可容忍图标 OCR 成边缘噪声字符；含排除词一律 `unknown`）；详情日志包含原始 OCR 文本与分数。`find_text_anchor()` 是两步 OCR：整屏粗扫候选 → 局部放大复检并合并同一行 token；确认命中的 bbox 会覆盖同一标签的其余粗扫碎片候选（跳过复检，不再重复 OCR）；`check_mode_label()` 的 `center` 是 OCR 框中心。`_wait_for_anchor(..., interval=0.5)` 未命中后按 interval 抖动休眠（默认 0.5s；步骤6 的“烽火地带”加载轮询传 1.0s）再抓屏检查；命中/超时始终打印 `[锚点]` 调试行，未命中只在首次及之后最多每 10s 打印一条；步骤6 的 `check_mode_label(verbose=False)` 不再每轮输出 `[锚点OCR]` 明细（命中详情由 `[锚点] 命中` 的 result.detail 带出）；超时还调用 `debug_capture.snapshot('anchor_timeout', phase='timeout', extra=...)`（仅当捕获开关开启才落盘）。`_wait_for_game_lobby`、`_tab_and_wait_main_menu` 打印状态分数与空格次数等调试信息。`AccountPanel._ensure_game_foreground` 反复置前并校验（日志带当前前台进程/标题），`_game_is_foreground(hwnd)` 判定同 hwnd 或同 PID；OCR 模式锚点、大厅/弹窗状态判定、Tab 后的菜单锚点都必须先通过这个前台门禁。**注意截图→OCR→点击之间存在时间差（TOCTOU）**：`_check_mode_label` 在 OCR 后必须再次校验前台，命中结果无效时重新轮询；点击循环还会在 OCR 后、调试截图后和点击前复核前台，不能拿旧截图的结果直接点。

2026-12-18 修复“步骤 1 点击切换账号后下拉面板始终未展开”：实测点击前的前台是同一 `wegame.exe` PID 的 `#32770 "no_active_wnd"`（hwnd `0x46F06E8`），点击 `[1043,576]` 后前台才切换为 `TWINCONTROL "WeGame"`（hwnd `0x2506E2`）；首击只是激活 WeGame 主窗口，不是点中切换账号控件。此后 15 秒内登录按钮模板分一直为 0.997–0.999（面板展开时应为 0.18–0.31）、暗像素占比 0.280–0.680，说明面板确实没有打开，不是检测阈值或超时问题。修复：`bring_to_foreground(hwnd, require_exact_hwnd=True)` 供 WeGame 激活使用（只认前台 hwnd 严格等于主窗口，默认仍按同 hwnd/同 PID 供游戏窗口）；`_run_one_cycle`/`_run_replenish_cycle` 保存 `activate_wegame()` 返回的 `wegame_hwnd` 并传入 `_login_and_navigate(..., wegame_hwnd=wegame_hwnd)`；步骤 1 的 `_click_switch_account_and_wait_panel` 在“点击前前台 != `wegame_hwnd` 且点击后 == `wegame_hwnd`”时确认面板仍未展开后补点一次（已展开不会补点；前台未变化或普通超时仍按原逻辑失败）。回归测试见 `tests/test_account_panel.py`、`tests/test_wegame_switcher.py`。

**步骤 5 游戏更新处理的边界**：仅自动识别并处理按钮文字为“启动”/“更新”的两种状态。点击“更新”后只等待一次，期间不重复点击；若 WeGame 弹出更新确认、磁盘空间/权限提示、需要重新登录，或更新被暂停而按钮显示“继续”，程序不会代点，最终等待超时按导航失败处理（`debug_capture` 开启时留下 `anchor_timeout` 全屏图，日志有最后 OCR 结果）。若进入步骤 5 时更新已经在进行（按钮显示“更新中/暂停”等而非“更新”），首次 15 秒锚点等待也会超时失败。等待更新依赖 WeGame 画面可见且无其他窗口遮挡，与原有 WeGame 锚点等待前提一致；期间的轮询不强制把 WeGame 置前。

调试截图捕获（仅当 `debug_capture` 开启时，由 `AccountPanel._login_and_navigate` 内的 `debug_capture.snapshot(label, phase='before', extra={'account': name, 'skip_step9': skip_step9})` 写盘）：常规路径按流程顺序共 8 个“动作前”关键点；检测到“更新”时在点击更新前额外有 `login_05_before_click_update`（恢复“启动”后仍用 `login_05_before_click_launch`，更新后自动启动则没有该点）。无逐秒 tick，也不捕获制造 / 补货内部。`login_00_start`（登录按钮锚点命中后、步骤 1 前；无步骤 1 时即点账号前）→ `login_02_before_click_account`（账号下拉面板锚点命中后）→ `login_03_before_click_login`（登录就绪锚点命中后）→ `login_04_before_click_app`（游戏入口锚点命中 + 前台检查 / 可能的 GameInputSvc 处理与 0.5s 抖动之后）→ `login_05_before_click_launch`（启动按钮锚点命中后）→ `login_06_before_click_mode`（OCR 确认“烽火地带”并得到动态坐标后）→ `login_07_before_tab`（大厅 HUD 连续命中确认后，弹窗已被空格关闭时也到这里）→ `login_08_before_step9`（“特勤处”导航锚点命中后；`skip_step9=True` 也抓这一张）。每张为全屏彩色 PNG（不传 `region`）。原 `login_07_before_press_space` 已改名为 `login_07_before_tab`。

前台切换事件流（诊断用，与 `debug_capture` 同开关）：`core/foreground_watch.py`。`AccountPanel._run_one_cycle` / `_run_replenish_cycle` 开始时 `foreground_watch.start()`（`debug_capture.ensure_session_dir()` 可先创建会话目录，无需等第一张截图），`finally` 里 `stop()`；预约重试/补货轮会重新启动并继续追加同一 `debug_capture/<时间>_<pid>/foreground_events.jsonl`。`_login_and_navigate` 每账号开始时 `set_game_hwnd(None)`，找到游戏窗口后 `set_game_hwnd(hwnd)`。独立线程消息循环注册 `SetWinEventHook`（OUTOFCONTEXT）：`EVENT_SYSTEM_FOREGROUND`（全部）、`EVENT_SYSTEM_MINIMIZESTART/END`（全部）、`EVENT_OBJECT_SHOW/HIDE`（仅顶层 `OBJID_WINDOW` 且进程为 `browser.exe`/`wegame.exe` 或 hwnd 为目标游戏窗口）。每条事件写入 JSONL 并打印 `[前台监听 HH:MM:SS.mmm]`：`time/epoch/mono/event`、窗口 `hwnd/pid/process/class/title/visible/iconic/topmost/exists`、`is_game/game_hwnd`、`game`（事件时游戏窗口状态）、FOREGROUND 的 `prev`（上一前台窗口）、`dwms_event_time`。启动时多发一条 `START`（初始前台）。只监听，不发送键鼠、不改变前台；注册/读取/写入失败只打印，不影响流程；`stop()` 用 `PostThreadMessage(WM_QUIT)` 结束线程并 `UnhookWinEvent`。

2026-12-15 由该事件流定位并修复的“点击烽火地带前游戏突然回后台”：在 `console=False` 的 EXE 里，pytesseract 的隐藏 `tesseract.exe` 控制台窗口（`ConsoleWindowClass visible=False`）在首次 OCR 时成为前台，随后约 200ms 游戏窗口 `iconic=True`（`MINIMIZE_START`），WeGame 才变成前台，OCR 命中被前台校验作废重试。`core/tesseract_runtime.py` 在 `core/__init__.py` 导入时自动应用：包装 `pytesseract.pytesseract.subprocess_args()`，给返回的 kwargs OR 上 `creationflags=subprocess.CREATE_NO_WINDOW`（保留原 `STARTUPINFO/SW_HIDE` 与管道设置）；同时把 pytesseract 模块内的 `subprocess` 引用替换成代理，`Popen/run/check_output/check_call/call` 一律补该标志，覆盖不经过 `subprocess_args()` 的 `get_tesseract_version()`（`subprocess.check_output([tesseract,'--version'])`，`@run_once`，首次调用才执行，所以常常只有本进程第一个账号中招）和 `get_languages()`。幂等；非 Windows 空操作；不改全局 `subprocess` 模块。回归测试见 `tests/test_tesseract_runtime.py`。

登录前 WeGame 激活：`activate_wegame(wegame_path)` 先最多 6 次（每次间隔约 1s）通过 `psutil` 找 `wegame.exe` 进程的可见窗口，优先标题含 `wegame` 的窗口；找到则 `bring_to_foreground(wegame_hwnd, require_exact_hwnd=True)`（成败都继续）+ 等 0.5s 后返回句柄。找不到窗口 → `exit_wegame()`（强杀 wegame.exe + 1s）→ 等 7s → 路径为空/不存在则 `_find_wegame_path()`（运行中进程 exe → Program Files 常见路径 → `C:\wegame` → D–H 盘 `\Tencent\wegame\wegame.exe`）→ `os.startfile` → 最多 12 次（每次约 2s）查窗口，找到后等 3s → 置前 → 等 2s → 返回。约 24s 内未出现窗口则返回 `None`；调用方记为失败（见 3.5）。

`bring_to_foreground(hwnd, require_exact_hwnd=False)`：`ShowWindow(SW_RESTORE)` + `SwitchToThisWindow`；等 1s 后检查前台 hwnd 或前台进程 PID 是否为目标；`require_exact_hwnd=True` 时只认前台 hwnd 严格等于目标（WeGame 激活传入，避免把同 PID 的 `#32770 "no_active_wnd"` 当成主窗口成功置前）；失败时**不判断当前前台进程是谁**，一律 `taskkill /f /im GameInputSvc.exe` 后重试一次（1s + 置前 + 1s），返回最终是否成功。与步骤 4 的“仅当前台是 gameinput 才杀”不同。每次调用打印 `[置前 HH:MM:SS.mmm]`：开始时的目标/当前前台窗口描述、`restore_window()` 的 `ShowWindow(SW_RESTORE)` 前后 visible/iconic、`SwitchToThisWindow` 后立即前台、第 1 次成功或失败耗时、杀进程后第 2 次结果与累计耗时；`_describe_window()` 统一给出 hwnd/pid/进程/类名/标题/visible/iconic/topmost。`_ensure_game_foreground` 每次 attempt 都打印调用前的前台描述、目标窗口 visible/iconic、调用后的 bring_ok/是否游戏前台/累计耗时；`AccountPanel._foreground_description()` 同步扩为 hwnd/PID/进程/标题/class/visible/iconic。`_get_foreground_hwnd()` 返回当前前台 hwnd（失败 0），供步骤 1 的 `_click_switch_account_and_wait_panel` 判断点击前后前台是否变化；`_check_account_list_open_quiet()` 在补点前检查面板（异常按未展开）。仅加日志，不改变游戏置前或重试逻辑。

### 3.3 步骤 10：一轮制造与完成时间

- 调用前 `self.stop_event.clear()`；`latest_remain_times = [0, 0, 0, 0]`。
- `_capture_callback(remain_times, wait_list)`：保存到闭包变量并 `main_window.status_queue.put((remain_times, wait_list))`。`MainWindow._poll_loop` 只消费 `None` 哨兵，元组会被取出丢弃；完成时间计算不依赖队列，而依赖闭包变量。
- 调用 `auto_module.main(stop_event=self.stop_event, status_callback=_capture_callback, single_cycle=True)`；`main` 内部异常自己吞掉，调用处的 `except` 只打印。
- 计算：`valid_times = [t for t in latest_remain_times[1:] if t > 0]`，`min_remain = min(valid_times)` 或 0。`> 0` → `estimated_end = (datetime.now() + timedelta(seconds=min_remain)).strftime('%H:%M')`；否则 `'—'`。每个账号处理完即 `_save_accounts()` 并刷新账号列表。
- `main(single_cycle=True)` 另返回 `core.round_report.ManufacturingReport`：记录最终一次仪表盘检查的准确时间、按部门名映射的原始状态、最终队列是否非空、以及本轮启动制造的部门；停止、异常、部门缺失或结果不完整返回失败状态。完整状态由 `dash_page(..., department_states=...)` 在最终检查时直接提供，不能用会省略“空闲且无队列”部门的 `remain_times` 反推。该报告**只用于日志与诊断**（逐账号打印制造步骤是否正常、本轮启动过哪些部门），不参与关机时刻计算，也不替换上面的 `estimated_end` 计算、不改变原有回调。
- **固定排除下标 0（按设计是 tech）**；若 `dash_page()` 返回列表因空队列部门被省略而缩短，下标会与部门错位（已知限制，见第 9 节）。
- 回调未发生（如 `IncorrectPageError`/异常）时 `latest_remain_times` 保持 `[0,0,0,0]` → 写 `'—'`；回调发生但 `dash_page()` 返回缩短列表或 `[]`（如空队列部门被省略、提前停止）时，`[1:]` 可能为空（→ `'—'`）或错位取到其他部门的秒数（→ 写错时间）。这两种情况都**不会**置 `_cycle_has_failure`。

### 3.4 步骤 11：退出

- `_exit_game(exit_method)`：记录窗口是否存在 → `wegame_switcher.exit_game(exit_method)` → 最多轮询 30s（每轮 `jitter_sleep(1)`、`elapsed += 1`；`_user_stop` 时提前返回）等待 `is_window_exist()` 为假；超时调用 `exit_game('taskkill')` 再查一次。
- `wegame_switcher.exit_game(method='alt_f4')`：窗口不存在直接返回；`alt_f4`（恢复窗口 + 0.5s + `keyboard.send('alt+f4')` + 2s）；`wm_close`（`PostMessage(WM_CLOSE)` + 2s）；`taskkill`（按窗口 PID `taskkill /f /pid`，否则按标题过滤 + 2s）；未知 method 静默无操作。**底层函数默认 `alt_f4`，应用层调用方默认 `taskkill`**（`wg_cfg.get('exit_method', 'taskkill')`）；`data/accounts.yaml` 自带值为 `taskkill`。
- 随后 `wegame_switcher.exit_wegame()` 强杀 `wegame.exe` + 等 1s；再 `_wait_check(3)`，进入下一账号。

### 3.5 失败判定与自动重试

`_cycle_has_failure` 为真的来源：

1. `activate_wegame()` 返回假（该账号跳过，继续下一个）；
2. `_login_and_navigate()` 返回假（该账号跳过）；
3. 整个 `_run_one_cycle` 的外层异常；
4. 所有账号处理完后，若至少有两个账号的 `estimated_end` 是有效 `HH:MM`（非空、非 `'—'`、可解析），计算分钟差；若 `max - min > 720` 则 `diff = 1440 - diff`；若 `diff > 480`（8 小时）则判定失败并打印。

注意：`main(single_cycle=True)` 内的 `IncorrectPageError`/其他异常不会传播到外层，也不会置失败标志；仅当至少两个账号有有效完成时间时才会做差值判断。

`_run_one_cycle` 的 `finally`：

- 失败且 `_is_monitoring`、`loop_var.get()`、`not _user_stop`：`_retry_count += 1`；`<= 3` 时打印并在 finally 内启动新的 `_start_one_cycle()` 线程后 `return`（**本轮不执行 `_replenish_after_cycle`**，留给重试轮的 finally）；超过 3 次只打印“停止重试”，不清零。只有进入 `else` 分支（无失败，或未处于预约重试条件：非监控、未勾选循环执行、已停止）才把 `_retry_count` 清零。
- 有活动关机批次（`_shutdown_batch`，见 3.8）时：成功 → `on_manufacture_script_succeeded(T_C)` 后等批次定时器；失败/停止 → `on_manufacture_failed()` → `finish_round(success=False)`；`return` 前不再走 `_replenish_after_cycle`。无批次时保持原补货标记路径：`if self._replenish_after_cycle:` 清标志并在**当前线程内直接** `_run_replenish_cycle()`（其 finally 会调用 `_on_scheduler_stopped`）；否则 `after(0, _on_scheduler_stopped)`。
- 重试只发生在预约模式（`_is_monitoring` 且 `loop_var` 为真）；“启动全部”手动一轮不重试。

### 3.6 预约调度（“循环执行”）

- `loop_var` 为 GUI 内存状态，不持久化。`_on_loop_toggle()`：
  - 勾选时若 `_is_running`（`scheduler_thread` 存活，正在执行一轮制造/补货）→ 只打印“预约将在本轮完成后生效”并返回，**不会启动监控**，之后也不会自动补启；需要等本轮结束后取消再重新勾选。
  - 若已在监控则返回；否则 `_start_schedule_monitor()`：`_user_stop=False`、`stop_event.clear()`、`_schedule_dirty=False`，起 `_schedule_thread`，并在没有存活 watchdog 时起 watchdog。
  - 取消勾选 → `_stop_schedule_monitor()`：仅打印并置 `_schedule_thread=None`；不置 `_user_stop`，**不影响已启动的 watchdog**。若此时还有缺少制造轮的关机批次，会 `_abort_batch_without_manufacture()`（不关机、清批次）。
- `_schedule_monitor_thread()` 循环（`while loop_var and not _user_stop and not _power_auto_closed`；各等待/启动检查点也检查该事件）：
  1. `_load_accounts()` 重读 `data/accounts.yaml`（会丢弃尚未保存的 WeGame 界面修改）；取启用账号；为空则打印并 `break`。
  2. `_calc_next_cycle_time(accounts)`：`_get_next_run_time()` 取每个启用账号的 `estimated_end`（跳过空/`'—'`/无法解析），取“今天该 HH:MM”中的最晚值，`+1 分钟`；若 `<= now` 则 `+1 天`；全部无效返回 `None`，此时降级为 `time.time() + int(wegame_cfg.get('loop_interval', 28800))`。
  3. 设置 `next_cycle_time`（供 `_poll_next_cycle()` 每 1s 刷新“下次执行: HH:MM:SS”）。`remaining > 1` 时每约 0.5s 检查 `_user_stop`、`loop_var`、`_schedule_dirty`；若 dirty 被置位（GUI 保存账号/完成时间/启停等）则清标志并 `continue` 重算。`_schedule_dirty` 只在**等待期间**被消费；监控线程正在等本轮结束时不会被重算。
  4. 到点后：`now_hour = datetime.now().hour`；若 `now_hour <= self._auto_run_hour` 自动执行；否则通过 `after(0, ...)` 在主线程弹 `messagebox.askyesno`（先把主窗口置前）；选“否”则 `_abort_batch_without_manufacture()` 后 `break` 退出监控（`loop_var` 仍保持勾选）。`_auto_run_hour` 来自 `user_config.auto_run_until_hour`，缺失时默认 10；仓库值为 11。
  5. 到点调 `_handle_manufacture_due()`（有批次时交状态机决定是否/何时启动制造；无批次才是原来的 `_start_one_cycle()`）→ 等待 `while _is_running`（每 1s；`_user_stop`/取消勾选则返回）。若此时仍有停机批次，则进入 `_wait_until_batch_finished()` 只等批次结束/取消（期间不再计算下一轮），然后循环。
  6. `finally`：`next_cycle_time=None`、状态“预约已停止”、`_schedule_thread=None`。
- 交互注意：
  - `_start_scheduler()`（点“启动全部”）会取消正在等待的预约监控（`loop_var.set(False)`）并立即跑一轮；若监控线程尚在收尾，未等待其 join。
  - `_stop_scheduler()`（“停止”按钮或 F8 停止多账号）只置 `_user_stop=True` 和 `stop_event`，不清 `loop_var`。预约等待期间 `_set_ui_running` 未调用，**“停止”按钮处于禁用状态**。
   - `MainWindow._is_multi_running` 只判断 `account_panel._is_running`（正在执行的一轮），所以**仅预约等待时**：F8 不会停止预约，而会尝试启动单账号；若自动关机处于 `armed`/`bound`/`scheduled`，`_start_automation` 会阻止该启动。原有关闭/看门狗等交互仍按本节及第 9 节。
   - 勾选时若关机已处于 `bound`/`scheduling`/`scheduled`（已绑定本轮或已计划关机），“循环执行”会被拒绝并恢复未勾选；批次终结后监控停止（`loop_var=False`、`_schedule_thread=None`），需要用户重新勾选才能恢复。已 `armed`（A/B 已选、等待新一轮）时允许启动预约监控，到点的新一轮就是被预约的这一轮。

### 3.7 账号编辑与完成时间

- 账号列表 Treeview：`# / 名称 / 坐标 / 滚轮 / 启用 / 完成时间`；双击或“编辑”打开 `_AccountDialog`。
- 对话框字段：名称、点击坐标 X/Y + “获取鼠标位置”（3 秒倒计时后取 `pyautogui.position()` 物理坐标）、向下滚轮次数（Spinbox 0–10，仅提示；`_ok` 只做 int 转换不校验范围）、完成时间 Entry + “当前时间”/“清空”、确定/取消。**没有启用字段**：新增固定 `enabled: True`；编辑保留原 `enabled`。
- `parse_end_time(raw)`：去空白、全角冒号→半角；`''`/`'—'`/`'-'`/`'--'` → `('', None)`；`HH:MM`（允许 1–2 位时/分，自动补零，00:00–23:59）→ `('HH:MM', None)`；否则返回错误信息。编辑时 `'—'` 会显示为空；不改内容直接确定会写回 `''`，即丢失“无需制造”占位（调度效果同样视为无有效时间）。
- 所有增删改移/启停操作都会调用 `_save_accounts()`：把内存中的 `accounts` 与 `wegame` 两段整体写回 `data/accounts.yaml`，并置 `_schedule_dirty=True`。`_save_wg_config()` 保存 6 个坐标、2 个等待时长（`wait_game_launch`、`wait_game_update`）、`loop_interval`、`wegame_path`；**不写 `exit_method`**（保留内存中从 yaml 读到的原值；GUI 无该控件）。
- GUI“保存配置”/“启动全部”使用内存中的 `self.accounts`；若运行期间在外部手改了 `accounts.yaml`，之后保存/启动会覆盖外部修改。`_schedule_monitor_thread` 每轮开头又会重读文件；未保存的界面修改可能被丢弃。
- 完成时间可手动填写，用于当前排程；**每轮实际运行后会被自动重算覆盖**（见 3.3）。调度与失败判定都会跳过 `'—'`、空值和非法值。

### 3.8 自动关机（A 制造完成后 / B 制造完成且补货完成后）

- “控制面板”是**三选一**下拉：`关闭`（默认）/ `A：制造完成后关机` / `B：制造完成且补货完成后关机`；另有状态文字和仅系统已接受计划时出现的“取消关机”按钮。选择仅内存、不写 YAML，重启不保留。
- 两种方式共用“制造完成”的口径：**下一轮预约时间**。本轮制造脚本 `_run_one_cycle` 结束后，用现有 `_calc_next_cycle_time(accounts)` 得到下一轮预约时刻（最晚 `estimated_end` + 1 分钟，已过则顺延次日；无有效 `estimated_end` 用 `now + loop_interval`），记为 `T_C`；到 `T_C` 才算本轮制造完成。**不引入固定 8h30 之类的常量，也不再另算游戏内制造计时**。关机时刻 = 最后一项条件满足的时刻 + `GRACE_SECONDS(300)` → `shutdown.exe /s /t 300 ...`（`MIN_NOTICE_SECONDS=60` 只作兜底）。
- **A**：只等 `T_C`。到点 `finish_round(success=True)` → 预约关机。补货不是 A 的条件；关机预约 `armed`/`bound` 期间 2:00 自动补货仍按旧规则跳过（不设置 `_replenish_after_cycle`）。
- **B**：在 A 之外还含一次 02:00 补货。选定 B 时记 `T_R` = 之后第一个本地 02:00（当天已过取次日；若自动补货未启用则该批没有补货义务）；`T_M` = 勾选后新开始的那轮制造到点时刻。顺序：`T_R < T_M` → 补货，若补货耗时超过 `T_M` 则补完立即制造，否则等到 `T_M` → 制造 → 到 `T_C` → 关机；`T_M < T_R ≤ T_C` → 2:00 到点时制造已开始未完成，不打断不补货 → `T_C` 后立即补货 → 关机；`T_C < T_R` → 制造完成 → 等 `T_R` → 补货 → 关机。同刻按补货先；一个批次只认一轮制造，等待期间即使循环执行又算出新的预约也不再开工；2:00 到点会重新读 `auto_replenish.enabled`，关闭则该项义务作废（`void_replenish`）。
- 状态机在 `core/shutdown_batch.py` 的 `ShutdownBatch`（纯逻辑，`now` 入参，无 tkinter/线程/IO）：补货状态 `none/waiting/due/running/done/failed`，制造状态 `waiting_due/due/running/waiting_complete/done/failed`；`next_action()` 返回 `start_replenish/start_manufacture/finish/wait`，`next_deadline()` 返回 `T_C`，`succeeded()` 判断结果。`AccountPanel` 用 `_batch_lock` + `_batch_job` 串行推进：`_handle_manufacture_due()`（制造到点）、`_handle_replenish_due()`（2:00 到点）、`_pump_shutdown_batch_locked()`（按 `next_action()` 启动下一项或收尾）。同一时刻只跑一个任务；另一个到期只挂为待办。`_start_one_cycle` 只在该批次还没启动过制造时允许启动一轮。控制器 `armed` 下首项任务启动时 `_begin_power_round()` 调一次 `begin_round(batch_id)` → `bound`，`round_id` 即批次 id；补货先绑定后，制造沿用同一 id（重试也沿用）。
- `T_C` 定时：`_shutdown_batch_timer_loop` 守护线程按 `next_deadline()` 用 `Event.wait(timeout)` 等到 `T_C`，调 `on_manufacture_completed()` 并泵；取消/完成/关闭时 `_batch_timer_wake.set()` 让它退出或重算。唤醒后还核对 `_shutdown_batch` 与状态，忽略过期定时。
- **触发入口**：2:00 看门狗不再因关机状态非 idle 直接跳过，改为 `_handle_replenish_due()`：有批次时 B 的 `waiting/due` 标记 `on_replenish_due()` 并泵，A/已处理/无义务仍打印跳过；无批次时完全沿用原规则（`_power_auto_closed` 或非 `idle` 跳过；正在跑则 `_replenish_after_cycle=True`，否则立即补货）。预约监控到点改调 `_handle_manufacture_due()`：无批次照旧 `_start_one_cycle()`；有批次则 `on_manufacture_due()` 后泵。批次接管本轮制造后，监控线程保留存活、进入 `_wait_until_batch_finished()` 只等批次结束（或被取消），期间不再用 `estimated_end` 重算/启动下一轮；这保证 `_is_monitoring` 仍为真，现有自动重试条件仍有效。批次终结（`_power_auto_closed`）后监控退出；取消后恢复常规预约。
- **制造脚本轮终结**（`_run_one_cycle` finally，自动重试链最终终结时）：原有成功判定不变（`_cycle_has_failure`/外层异常/用户停止/单账号 worker 仍存活/各账号报告 `status == 'ok'` 等）。有批次时，成功 → `on_manufacture_script_succeeded(T_C)` → 等定时器；失败/异常/停止 → `on_manufacture_failed()` → `finish_round(success=False)` 不关机。无批次时保留原 `finish_round` + `_replenish_after_cycle` 路径。
- **补货结果**：`_run_replenish_cycle` 增加失败标志（无启用账号、`activate_wegame` 失败、登录导航失败、`do_replenish_materials` 异常、外层异常、用户停止都算失败；补完且无这些情况才成功）。B 批次内补货结束回调 `on_replenish_finished(ok)`，再泵（可能启动本轮制造或收尾）；失败 → 整批失败不关机。批外手动补货仍用原 `_on_scheduler_stopped` 收尾。
- **结算**：只在批次两项义务完成（或失败）时调一次 `finish_round(batch_id, success=...)`。成功且 Windows 接受 → `scheduled` + `_power_auto_closed`，清 `_replenish_after_cycle`，`_on_power_result_ui` 设 `loop_var=False`，停监控/看门狗；失败或被 Windows 拒绝 → 不关机但也结束批次并停自动任务。`scheduled` 后禁用新制造/补货；“取消关机”后台线程调 `/a`，成功才回 `idle`，失败保留原计划。
- **取消/失败**：未提交时改回“关闭” → `cancel_reservation()` 解除批次（进行中任务不打断，之后按原流程调度）；`bound` 时切换 A/B 被拒绝，需先取消；取消循环执行或弹窗选“否”导致批次还没有制造 → `_abort_batch_without_manufacture()` 按失败/撤销处理（不关机）；`scheduled` 后只能“取消关机”；关闭窗口 `_prepare_power_close()` 清未提交批次并唤醒定时器，已接受计划保留。`armed`/`bound` 期间单账号启动、手动补货仍被阻止。
- `scheduling` 时主线程读快照不等待系统调用；提交和撤销用独立操作锁串行。仅 `shutdown.exe` 退出码 0 才进入 `scheduled`。命令为 `/s /t <秒> /f /d p:0:0 /c <提示>`：到期会强制关闭其他程序，可能丢失未保存内容。计划一旦提交随程序关闭/崩溃保留，新进程不接管其归属。
- 纯状态机测试：`tests/test_shutdown_batch.py`；面板泵顺序测试：`tests/test_shutdown_batch_panel.py`（都不执行真实关机）。

## 4. 自动补货

### 4.1 触发与线程

- `_start_scheduler()` 每次都会新建并启动一个 `_replenish_watchdog` 守护线程；`_start_schedule_monitor()` 仅在当前没有存活 watchdog 时启动一个。只打开 GUI、不点“启动全部”/不勾“循环执行”时**没有**看门狗。
- 自动补货检查先看有没有活动关机批次（3.8）：B 批次的 `waiting/due` 记 `on_replenish_due()` 后按批次状态机排序（可能先补货再制造，或制造后追加补货）；A 批次或已处理过仍跳过。无批次时要求关机控制器为 `idle` 且 `_power_auto_closed` 未置位；`armed`/`bound`/`scheduled` 或绑定轮终结后均跳过，不设置 `_replenish_after_cycle`。手动“手动补货”同样要求 `idle`，显式新动作会清除 `_power_auto_closed`。成功取消关机不会自动恢复已停止的预约监控或补货。
- 看门狗循环（`while not _user_stop`）：取当前时间，构造下一个本地 `02:00`（若当前时间已过今天 02:00 则 +1 天）；`_wait_check((next_2am - now).total_seconds())` 可中断等待（每段约 0.5s，检查 `_user_stop`，**不读 `stop_event`**）；醒来后重新从 `user_config.yaml` 读取 `auto_replenish.enabled`，为假则打印跳过并继续下一天。
- 到点后统一调 `_handle_replenish_due()`：无批次时若 `_is_running`（正在跑一轮制造或补货）只置 `_replenish_after_cycle=True`，否则立即 `_start_replenish_cycle()`；B 批次内（`waiting/due`）由状态机决定：制造未开始或已完成 → 启动补货；制造正在脚本/等 `T_C` 完成 → 记待办，到 `T_C` 后追加；`T_R` 时重读 `enabled`，关闭则 `void_replenish()`。
- 手动“手动补货”按钮 → `_start_replenish_cycle()`：若 `_is_running` 则静默返回；不检查单账号 worker、不检查 `auto_replenish.enabled`、不停止预约监控；重置 `_user_stop/stop_event`，启动 `scheduler_thread` 执行 `_run_replenish_cycle`。
- `_replenish_after_cycle` 只在 `_run_one_cycle` 的 finally 被消费（见 3.5）。若 2:00 时正在跑的是手动补货轮（同样占用 `scheduler_thread`），该标记会留到**下一次制造轮**结束才执行补货。`_run_replenish_cycle` 的 finally 不消费它。

### 4.2 一轮补货 `_run_replenish_cycle()`

1. `_load_accounts()`；取启用账号；为空打印并记失败返回。
2. `threshold = int(self._replenish_threshold_var.get())`、`qty = int(self._replenish_qty_var.get())`——取 **GUI 当前变量**，不是 `user_config.yaml` 的已保存值（Spinbox 只有点箭头才触发保存，手输不落盘）。
3. 从 `config.yaml` 读取原始 `replenish_coords`（不缩放，交给下层各自缩放）。
4. 逐账号（检查 `_user_stop`）：
   - `activate_wegame(wg_cfg.get('wegame_path',''))` 失败 → 打印跳过并记 `failed=True`；
   - `_wait_check(3)` → `_login_and_navigate(account, wg_cfg, skip_step9=True)`（步骤 1–8；不点击特勤处）失败 → 跳过并记 `failed=True`；
   - `try: replenishment.do_replenish_materials(replenish_coords, threshold, qty) except Exception: 打印`——补货异常只打印、记 `failed=True`，然后仍继续退出流程；
   - `_exit_game(wg_cfg.get('exit_method','taskkill'))` → 检查 `_user_stop` → `exit_wegame()` → `_wait_check(3)` → 完成提示；
   - 不触发重试、不写 `estimated_end`、不置 `_cycle_has_failure`；仅 `failed` 供关机批次判断补货是否成功。
5. 全部账号后 `exit_wegame()`；`finally` 调 `_finish_replenish_job(not failed and not _user_stop)`：属于关机批次的补货 → `on_replenish_finished(ok)` 并继续泵；否则沿用 `after(0, _on_scheduler_stopped)`。

### 4.3 补货步骤与坐标（`core/replenishment.py`）

`do_replenish_materials(coords, threshold, quantity)`：

1. 导航（步骤 9–12）：点击 `dep_tab` 部门标签 → `quartermaster` 军需处 → `medical_dep` 医疗部门 → `collectibles_tab` 收集品界面，每步 `jitter_sleep(1)`。
2. 材料顺序固定：钛合金（`materials.titanium_alloy`）→ 高级燃料（`materials.advanced_fuel`）。每种：
   - `click_position(mat['click'])` → `jitter_sleep(1)`；
   - 取该材料的 `quantity_region`，按 `pyautogui.size()[0] / 1920` 缩放 `x,y,w,h`（`max(1,...)` 保护宽高）；`ImageGrab.grab` → 灰度 → Otsu（无 50 下限）→ `OCR_quantity()`（`--psm 7` 数字白名单；空/`ValueError` → 0）；
   - 若 `current_qty >= threshold`：打印并跳过该材料（不点按钮）；
   - 否则点击 `increase_btn` 共 `quantity` 次（每次 `jitter_sleep(0.3)`）→ 点击 `fill_btn`（1s）→ 点击 `buy_btn`（1s）→ 再次点击 `buy_btn`（2s，第二次用于确认购买弹窗）。
3. 两种材料都处理完后，**无条件**执行步骤 18–21：`keyboard.send('esc')`（1s）→ `warehouse_tab` 仓库（1s）→ `sort_btn` 整理（1s）→ `confirm_sort` 确认（1s）。
4. 本模块不使用 `core.vision`/debug 截图/`stop_event`；等待均为不可中断 `jitter_sleep`；无分辨率校验、无界面切换检测；异常直接抛给 `_run_replenish_cycle` 的 `except`，后续材料与整理步骤会被跳过，但仍会继续退出游戏。

当前 `config.yaml` 的 `replenish_coords`：

| 键 | 值 |
|----|----|
| `dep_tab` | `[580, 55]` |
| `quartermaster` | `[464, 107]` |
| `medical_dep` | `[555, 680]` |
| `collectibles_tab` | `[327, 127]` |
| `materials.titanium_alloy.click` / `.quantity_region` | `[1173, 481]` / `[1668, 774, 12, 19]` |
| `materials.advanced_fuel.click` / `.quantity_region` | `[305, 699]` / `[1593, 774, 12, 19]` |
| `increase_btn` / `fill_btn` / `buy_btn` | `[1762, 833]` / `[1638, 935]` / `[1057, 754]` |
| `warehouse_tab` / `sort_btn` / `confirm_sort` | `[319, 50]` / `[1210, 904]` / `[1749, 957]` |

`click_position` 来自 `core.wegame_switcher`（按 1920×1080 基准缩放 + ±3px 抖动）；`quantity_region` 在本模块内单独缩放。Tesseract 路径：`replenishment` 在导入时调用 `resolve_tesseract_path()`（**不传 `TESSERACT_PATH` 配置值**），找到 `dist/Tesseract-OCR` 或 `Tesseract-OCR` 即写入 `pytesseract.pytesseract.tesseract_cmd`；若用户只走补货且未导入 `config_store`，自定义 `TESSERACT_PATH` 不会生效。

## 5. 配置参考

### 5.1 `config.yaml`

| 分组 | 内容 / 使用情况 |
|------|-----------------|
| `departments` | 四部门 `tech/work/medical/armor` 按类别列出的物品名；GUI 配方的选项来源。当前物品表最后一次实质变更是 S10 赛季，S11/S12 只改了模式坐标，新增物品需手工补充 |
| `departments_coords.dash_page` | 各部门 `free`/`free_size`（空闲检测）与 `timmer`/`timmer_size`（计时器） |
| `list_black_spot`、`list_point`、`list_size`、`item_size` | 列表滚动点、截图区域与单元格面积参数 |
| `price_point`、`price_size`、`price_position` | 交易行价格 OCR 区域与“购买”点击坐标 |
| `buy_points`、`buy_positions`、`buy_size` | `buy_points` 用于缺料按钮白像素检测；`buy_positions` 用于进入购买的点击；`buy_size` 为检测块大小 |
| `build_position` | 点击“建造”的位置 |
| `tech_dep_region` | “技术中心”页面检测区域 |
| `standard_screen` | `[1920, 1080]`，**当前代码未读取**（历史保留） |
| `OCR_configs` | 各部门物品名 OCR 参数；`work` 带字符白名单 |
| `OCR_factors` | 匹配阈值：tech 71 / work 96.5 / medical 80 / armor 80 |
| `replenish_coords` | 补货全部坐标，见 4.3；全部字段均被使用 |

### 5.2 `user_config.yaml`

| 字段 | 当前仓库值 | 缺失时行为 / 生效时机 |
|------|-----------|----------------------|
| `tech/work/medical/armor` | 各 1 项 `[物品名, -1]` | 队列，`[物品名, 数量]`；数量 `-1` 无限，`0/1` 在制造后删除整项，`>1` 减 1；`update_wait_list()` 每轮重读；物品名不在 `config.yaml` 会抛 `ValueError` |
| `auto_run_until_hour` | `11` | 仅多账号预约监控 + GUI 使用；缺失默认 `10`；语义为 `now_hour <= 值` 时自动执行（见 3.6） |
| `TESSERACT_PATH` | `Tesseract-OCR\tesseract.exe` | `config_store` 导入时读取并解析；缺失会在 `config_store` 导入时 `KeyError` |
| `hotkey` | `f8` | 仅 GUI 启动时读取一次；缺失默认 `f8` |
| `debug_mode` | `false` | `config_store` 首次导入时读取并固定；缺失会在 `config_store` 导入时 `KeyError`。GUI 勾选只写回文件（见第 9 节） |
| `debug_capture` | `false` | 独立调试截图捕获开关，缺失按 `false`；每次 `debug_capture.is_enabled()` 按文件 mtime 缓存读取，改后即时生效；环境变量 `DF_DEBUG_CAPTURE=1/0` 优先，`DF_DEBUG_CAPTURE_DIR` 可覆盖输出根目录。已接入 `_login_and_navigate` 的动作前关键点（常规路径 8 个，更新路径额外 `login_05_before_click_update`，见 3.2）；补货内部 / 制造 / 其他流程未接入。同开关也在一轮多账号制造/补货起止启停 `foreground_watch`，写同会话 `foreground_events.jsonl` |
| `auto_replenish.enabled/threshold/quantity` | `true / 3 / 2` | 缺失时 GUI fallback 为 `false / 3 / 3`；看门狗每次醒来只重读 `enabled`；阈值/数量由补货轮取 GUI 变量；GUI 保存由 `_save_user_config()` 写回（ruamel，保留注释） |

### 5.3 `data/accounts.yaml`

| 字段 | 说明 |
|------|------|
| `accounts[].name` | 显示名/日志前缀 |
| `accounts[].click_pos` | 1920×1080 基准的账号点击坐标 |
| `accounts[].enabled` | 仅启用账号参与制造、补货、预约；缺失视为启用 |
| `accounts[].estimated_end` | `HH:MM` 或 `'—'`；手工设置参与排程，每轮运行后自动重算；`'—'` 与空值不参与排程和失败差值判定 |
| `accounts[].scroll_before_click` | 点击账号前在账号列表向下滚轮次数；缺失/0 直接点击 |
| `wegame.switch_account_btn_pos` | 步骤 1 切换账号按钮；缺失/假值跳过该步 |
| `wegame.login_btn_pos`、`game_app_pos`、`launch_btn_pos`、`dash_entry_pos` | 步骤 3/4/5/9 点击坐标 |
| `wegame.mode_btn_pos` | 字段仍被 GUI 保存，但**登录链不再使用**：步骤6 用 OCR 返回的“烽火地带”框中心动态点击 |
| 旧 `wegame.wait_before_app`、`wait_before_space` | **已废弃**：GUI 不再显示，代码不再读取（旧 YAML 中残留的键会被忽略）。改为固定常量：WeGame 锚点超时 15 秒（`WEGAME_ANCHOR_TIMEOUT`），游戏锚点超时 20 秒（`GAME_ANCHOR_TIMEOUT`），菜单锚点超时 10 秒（`MENU_ANCHOR_TIMEOUT`），定义在 `gui/account_panel.py` |
| `wegame.wait_game_launch` | 步骤6：窗口出现 + 窗口可见的最晚等待预算（不再等满）；可见后立即开始 OCR 语义锚点轮询。总截止为 `launch_start + wait_game_launch + game_anchor_timeout`（从 `launch_start` 起算） |
| `wegame.wait_game_update` | 步骤5 检测到“更新”按钮并点击后，等待更新完成（按钮恢复“启动”或游戏窗口出现）的最长秒数；默认 3600，缺失/非数字/≤0 回退 3600；GUI“游戏更新等待”可配置 |
| `wegame.exit_method` | `alt_f4` / `wm_close` / `taskkill`；无 GUI 控件；应用层缺失默认 `taskkill`；GUI 导航阶段固定文案错误地写“taskkill 强制结束” |
| `wegame.loop_interval` | 无有效 `estimated_end` 时的预约降级间隔（秒），默认 28800 |
| `wegame.wegame_path` | WeGame 路径；空/不存在时自动查找；仓库示例为作者本机路径 |
| `wegame.craft_start_wait` | 历史遗留字段，**当前代码不读取**；`_save_accounts` 会原样写回 |

已从运行逻辑中移除的旧配置：`user_config.yaml` 的 `background_mode`、`auto_update_recipes`（均无效果，旧文件保留会被忽略）；相关 `daily_fetcher` 已删除。

## 6. 线程、停止信号与日志

| 线程 | 创建者 | 停止方式 |
|------|--------|----------|
| 单账号 `MainWindow.worker_thread`（daemon） | “启动”/F8 | `stop_event.set()`；`main` 在可中断等待点返回；关闭窗口时 join 3s |
| 多账号 `AccountPanel.scheduler_thread`（daemon） | “启动全部”、预约到点、手动补货、重试 | `_user_stop=True` 且 `stop_event.set()`；`_wait_check` 与 `main` 返回；关闭窗口时仅在 `_is_running` 真时 join 3s |
| 预约监控 `_schedule_thread`（daemon） | 勾选“循环执行” | `loop_var=False` 或 `_user_stop=True`；线程自行退出；`_stop_schedule_monitor` 仅置引用为 None，**不 join**；关闭窗口**未显式停止** |
| 补货看门狗 `_replenish_watchdog_thread`（daemon） | “启动全部”每次新建；勾选“循环执行”且当前无存活看门狗时新建 | 仅 `_user_stop=True` 令 `_wait_check` 返回；取消“循环执行”**不会**停止它；关闭窗口**未显式停止** |
| 关机取消 `threading.Thread`（daemon） | 点击“取消关机” | 仅调用一次串行化的 `shutdown.exe /a`，结束后把结果交回 Tk 主线程；无独立停止机制 |

- `stop_event`（单账号/多账号 main 共用）：`_interruptible_sleep` 读取，供 `automator` 使用。
- `_user_stop`（`AccountPanel` 实例）：`_wait_check`、`_login_and_navigate`、`_run_one_cycle`、`_run_replenish_cycle`、看门狗检查。`_start_scheduler`/`_start_one_cycle`/`_start_replenish_cycle`/`_start_schedule_monitor` 会把它重置为 `False`。
- 关闭窗口 `_on_close`：若已有或正在提交系统关机计划则先确认“关闭程序不会取消它”；随后 `_prepare_power_close()` 阻止迟到结果并清除未提交的预约（已接受的计划保留）→ 注销热键 → 若单账号 worker 存活则 set + join 3s → 仅当 `account_panel._is_running` 为真时 `_stop_scheduler()` 并 join `scheduler_thread` 3s → 恢复 stdout/stderr → `destroy()`。未停止预约监控线程、看门狗，也未清 `loop_var`；它们为 daemon，随进程退出结束。
- 日志：`gui/app.py` 在隐藏控制台（`sys.stdout` 为空）时把 stdout/stderr 重定向到按 `gui/app.py` 的 `__file__` 上两级计算的 `log/app.log`（`open(..., 'w')`，每次启动截断；源码模式即仓库根 `log/`）；`MainWindow.__init__` 构造完成后把 stdout/stderr 换成 `_StdoutRedirector`，之后所有 `print` 带时间戳进入 `log_queue`，由主线程每 100ms 追加到单账号页“运行日志”。多账号日志也输出到同一个日志框。`status_queue` 只把 `None` 当作单账号线程结束哨兵；多账号写入的元组被忽略。

## 7. 运行环境与资源定位

- Python 3.11，Windows；依赖见 `requirements.txt`（含 pywin32、keyboard、pyautogui、pytesseract、opencv、rapidfuzz、ruamel.yaml、psutil 等）；测试依赖 `requirements-dev.txt`（pytest）。
- `core.utils.project_root()`：源码模式为仓库根（`core` 的父目录）；`sys.frozen` 时为 `sys.executable` 所在目录。`config.yaml`、`user_config.yaml`、`data/accounts.yaml`、`log/`（`cs.OUTPUT_DIR`）都基于它定位；`gui/app.py` 的 `log/app.log` 是例外（按 `__file__` 计算）。
- Tesseract：`resolve_tesseract_path(configured_path=None)` 依次检查 `configured_path`（**原样判断，相对路径按 CWD，不相对项目根**）、`project_root()/dist/Tesseract-OCR/tesseract.exe`、`project_root()/Tesseract-OCR/tesseract.exe`，返回第一个存在的路径，否则 `None`。
  - `config_store` 导入时用 `user_config['TESSERACT_PATH']` 调用；都找不到时仍把配置原字符串赋给 `pytesseract.pytesseract.tesseract_cmd`。
  - `replenishment` 导入时不带配置值调用，只按后两档定位；找到时覆盖 `tesseract_cmd`（都没找到则不动已有设置）。
- 分辨率：`config_store.set_screen_resolution()` 只接受精确白名单 `{(1920,1080), (2560,1440), (3840,2160)}`，否则抛 `IncorrectResolution`；仅单账号 `main()` 会调用并校验。多账号 WeGame 点击与补货按 `pyautogui.size()[0]/1920` 独立缩放，**不校验分辨率**。`click_at()` 本身不缩放；`automator.click_position()` 使用已缩放的 `cs.departments_coords`；`wegame_switcher.click_position()` 与补货点击每次按当前宽度缩放。
- 打包见 [PyInstaller 打包设计](superpowers/specs/2026-06-19-pyinstaller-packaging-design.md)；构建脚本硬编码本机 conda 环境，且要求从仓库根执行。

## 8. 测试与调试

- `pytest tests`（或 `conda run -n deltaforce python -m pytest tests`）：12 个测试文件、141 个用例（2026-12-22 全部通过）：
  - `test_utils.py`：`calc_jitter`、编码回退、`project_root`、YAML 往返、`resolve_tesseract_path`、`click_at`；
  - `test_ocr.py`：`best_match_item`、`time_to_seconds`；
  - `test_account_panel.py`：`parse_end_time`（16 个参数化）+ 登录链 8 个捕获点的顺序 / 位于对应动作前（2 个参数化，覆盖 `skip_step9`）+ `login_07` 弹窗状态只按一次空格并先于 Tab + 锚点超时返回 None 并触发 timeout 调试捕获 + 前台不是游戏窗口时跳过大厅/弹窗判定 + OCR 期间前台被抢走时作废命中、重新置前并重试 + 步骤1首击只激活 `no_active_wnd` 主窗口时补点一次、首击已展开面板不补点、前台未变化超时不补点 + 步骤5 “更新→点击一次→等待恢复启动→再点启动”顺序与点击次数、更新后游戏自动启动跳过第二次点击、更新等待中用户停止不点启动、更新等待超时快照、`wait_game_update` 缺省/非法/非正值回退。
  - `test_anchors.py`：模板文件/尺寸、模板在搜索窗内命中、深色登录背景下的就绪判定（不再依赖暗像素占比）、弹窗优先的游戏状态判定、OCR 粗扫→局部放大合并 token、无候选时返回 None（OCR 用 fake 的 `image_to_data`，不依赖真实屏幕/游戏）+ `detect_launch_button_state` 的模板命中、橙色掩码定位+OCR、文字分类（启动/更新/更新中/暂停/低置信度）与 OCR 异常。
  - `test_debug_capture.py`：开关/环境变量优先级、全屏+区域裁剪+清单、region 裁剪、label 清理、抓屏失败不抛异常、`ensure_session_dir` 在首次截图前创建会话（不依赖真实屏幕）。
  - `test_foreground_watch.py`：事件记录字段与 `prev`、SHOW/HIDE 仅记录 WeGame/游戏顶层窗口、最小化/还原事件；直接调用 `_on_event`，不注册真实 WinEventHook、不依赖桌面。
  - `test_tesseract_runtime.py`：`subprocess_args` 带 `CREATE_NO_WINDOW` 且保留 SW_HIDE/管道设置、补丁幂等、`run/check_output` 代理同样带该标志、已有 creationflags 合并。
  - `test_power_control.py`：关机时刻 = 结束时刻 + 5 分钟、自定义冗余/最短提示、非法冗余与超范围拒绝、“不看制造计时”的参数约束、失败轮不提交并回传原因、`shutdown.exe` 参数与退出码/超时、一次性预约、当前轮不追溯、过期轮次、重试链终结前不提交、系统拒绝、取消成功/失败保留状态、关闭时清理未提交预约但保留已接受计划，以及系统调用进行中快照可读、提交和取消串行化。全部使用假后端，不执行真实关机。
  - `test_automator.py` 另覆盖结构化报告保留部门/秒级时间/队列，区分停止、空结果与部门缺失；`main(single_cycle=True)` 在旧 `remain_times` 被省略/缩短时仍从完整状态生成报告；`dash_page` 只把本轮启动制造的部门记入 `started_departments`。
  - `test_wegame_switcher.py`：`bring_to_foreground(require_exact_hwnd=True)` 拒绝同 PID 的其它窗口、接受精确 hwnd（默认模式仍接受同 PID）。
  - `test_shutdown_batch.py`：`ShutdownBatch` 纯状态机（A 只等制造完成、B 的补货先/制造先/制造期间到 2:00、同刻补货优先、自动补货关闭/void、失败、只能一轮制造、取消、`next_replenish_time`）。
  - `test_shutdown_batch_panel.py`：面板泵按状态机串行启动（同刻只跑一项、补货跨过制造预约后追加制造、制造期间 2:00 只挂待办、A 忽略补货、失败 `finish-fail`），用 stub 替换启动/收尾函数，不启动线程。
- 测试不启动游戏、不需要真实桌面输入或执行真实关机，但需要 Windows 与 `requirements.txt` 的完整依赖（`test_account_panel` 会导入 `gui.account_panel`，连带 tkinter/OpenCV/pyautogui/psutil/win32gui/wegame_switcher/replenishment）；`test_resolve_tesseract_missing_falls_back` 依赖本地存在被 `.gitignore` 的 `dist/Tesseract-OCR/tesseract.exe`，干净 clone 下会失败。没有完整调度、看门狗、配方保存、补货或 Tk 界面的自动化测试；关机批次状态机与面板泵顺序已单测，`_shutdown_batch_timer_loop`、真实线程/Tk 控件接线和 Windows 关机命令仍需人工冒烟验证。
- 调试函数：`main.list_OCR_test(department, categories)`（需游戏窗口与列表页，OCR 列表物品）、`test1()`（枚举可见窗口）、`test2()`（校验配置并**真实消耗 `user_config.yaml` 中 tech 队列首项**，谨慎运行）。
- `scripts/test_ocr_qty*.py`、`scripts/test_scan_full.py`：本地遗留的补货数量 OCR 实验脚本（`.gitignore` 未纳入版本控制），区域仍是旧的 `(1596, 775, 9, 17)`，仅作历史参考，不代表当前实现。
- debug 模式：`user_config.yaml` 的 `debug_mode: true` 或 GUI 勾选（写回文件，生效时机见第 9 节）；每轮 `dash_page` 开始清空 `log/`。`screenshot()` 按 `{时间戳}_{hint}_original|_gray|_binary|_combinedBinary.png` 保存四张；`cropImage()` 保存 `{时间戳}_cropped_{x},{y},{w},{h}.png`；`is_main_page()` 失败图无论开关都会保存为 `{时间戳}_main_page_fail_full.png` 与 `{时间戳}_main_page_fail_region_{x},{y},{w},{h}.png`。源码模式下 `python main.py` 可直接看到控制台输出；GUI 中看日志面板。
- 独立调试捕获：`core/debug_capture.py`，与 `debug_mode`/`log/` 无关。开关：`user_config.yaml` 的 `debug_capture: true` 或环境变量 `DF_DEBUG_CAPTURE=1`（环境变量优先；`0/false` 可强制关闭；`DF_DEBUG_CAPTURE_DIR` 覆盖输出根目录）。`snapshot(label, region=None, *, phase=None, full=True, extra=None)`：未开启返回 `None`；开启后第一次调用创建 `debug_capture/<时间>_<pid>/`，保存全屏原图 PNG（`full=True`）、可选物理像素 `region=(x, y, w, h)` 的同帧裁剪图，并向 `manifest.jsonl` 追加一行（序号、本地时间/epoch、会话相对耗时、label/phase、文件名、region、屏幕分辨率、前台窗口 hwnd/pid/进程/标题/类名、extra）。抓屏/写文件异常只打印并返回 `None`，不抛异常；`reset_session()` 可开始新目录、`current_session_dir()` 查询当前会话目录、`ensure_session_dir()` 在捕获开启时立即创建/返回会话目录（供前台事件流提前写入）。当前调用点只有 `_login_and_navigate` 的动作前截图（常规路径 8 个，更新路径另加 `login_05_before_click_update`，见 3.2）；补货内部、制造流程与其他流程没有调用点，也没有逐秒 tick。锚点等待超时会额外尝试 `snapshot('anchor_timeout', phase='timeout', ...)`。
- 前台切换事件流：`core/foreground_watch.py`，与 `debug_capture` 同开关。`start()` 在 `debug_capture.is_enabled()` 为假时返回 `None`；开启时用 `debug_capture.ensure_session_dir()` 复用/创建会话目录，事件追加到同一会话的 `foreground_events.jsonl`（`time/epoch/mono` 可与 `manifest.jsonl` 对齐）。`_run_one_cycle`/`_run_replenish_cycle` 起止启停；`set_game_hwnd()` 由 `_login_and_navigate` 维护。事件类型 `START`/`FOREGROUND`/`MINIMIZE_START`/`MINIMIZE_END`/`SHOW`/`HIDE`；记录字段与过滤规则见 3.2。监听线程为 daemon；停止超时只打印。

## 9. 已知实现限制与注意点

以下为按当前源码核对的现状（多数为行为特点或待修问题，本次仅修订文档，不改代码）。带“需实机验证”的条目是静态推导，未在游戏/EXE 环境验证。

1. **配置读取时机**：`debug_mode`、`TESSERACT_PATH`、`hotkey` 都只在启动/首次导入时读取一次。GUI 勾选调试模式只写文件：在首次启动自动化（首次 `import main` 加载 `config_store`）之前修改可生效；已经跑过一轮后再改，同一进程内不生效，需要重启程序。热键修改也需要重启。`TESSERACT_PATH` 修改同理。补货模块自身不读 `TESSERACT_PATH`：纯补货（进程内从未导入 `config_store`，例如只点“手动补货”）时它会按 `dist/` 或根候选定位，自定义路径不生效且重启也不会生效；一旦本进程跑过制造并导入 `config_store`，全局 `tesseract_cmd` 会被解析后的配置值覆盖，之后的补货 OCR 也会沿用该值。
2. **`auto_run_until_hour` 语义**：只影响多账号预约监控，且是 `now_hour <= 值`（小时级、含该整小时）。默认 11 → 00:00–11:59 自动；23 → 全天自动；0 → 仅 00:00–00:59 自动，01:00 起弹窗。对单账号、手动“启动全部”、补货均无效。缺失时 fallback 为 10，仓库文件为 11。
3. **“循环执行”交互**：在一轮运行中勾选不会启动监控（且之后不会自动补启）；“启动全部”会取消正在等待的预约监控；弹窗选“否”或停止后 `loop_var` 不会自动取消勾选；预约等待期间“停止”按钮禁用；仅等待预约时 F8 会启动单账号而不是停止预约，且单账号与预约监控可并存（到点可能再起多账号）。
4. **看门狗生命周期**：只在本次进程内点过“启动全部”或勾过“循环执行”后存在；取消勾选不会停止已启动的看门狗（`_stop_schedule_monitor` 不置 `_user_stop`），之后 2:00 仍可能直接开始补货；点“停止”或退出程序才会停。`_start_scheduler` 每次新建 watchdog（未判存活），反复“启动全部”可能并存多个，同一 2:00 可能重复触发（静态推导，需实机验证）。
5. **2:00 定时精度**：看门狗用 `_wait_check` 分段等待，每段实际 `jitter_sleep(0.5)`（约 0.4–0.6s）但按 0.5s 累加，长时间等待可能提前/延后；醒来后不重新校验当前时间是否 >= 02:00，因此理论上存在提前触发或同一天重复触发的可能（静态推导，需实机验证）。
6. **失败判定/重试盲区**：`_cycle_has_failure` 只由 WeGame 激活失败、导航失败、外层异常、完成时间差 >8h（需至少 2 个有效 HH:MM）置位。`single_cycle` 内部页面检测失败/异常不置位，通常写 `'—'`，不会触发重试；仅预约模式重试；`_retry_count` 在重试分支耗尽（>3）后不清零，只有进入 `else` 分支（无失败，或非预约重试条件：非监控、未勾选循环执行、已停止）才清零，因此之后再次进入可重试的失败轮时可能因计数仍 >3 而不再重试；重试立即开始、无额外延迟。单账号模式或仅 1 个启用账号时，没有完成时间差保护。
7. **`remain_times` 与 tech 排除**：`dash_page()` 返回列表不含“空闲且无队列”的部门，长度不固定；`_run_one_cycle` 固定用 `[1:]` 排除下标 0 并假定它是 tech。若 tech 无队列而其他部门在制造，下标会错位；仅 tech 有制造时会得到 `'—'`。这是当前完成时间估算的已知隐患。
8. **重试轮“新完成”分支**：忽略 `list_page()` 返回值，无条件把部门加入 `processing_department` 并 `has_new_work=True`；之后重试不再处理该部门。首轮和新空闲分支会检查 `list_page` 返回值。
9. **停止不是硬中断**：`craft`、`buy_material`、`initalize_preparation`、`scroll_down_x4` 中的等待不检查/忽略停止返回值；补货流程完全不检查停止；`_wait_check` 只认 `_user_stop`、不认 `stop_event`；`_interruptible_sleep` 只认 `stop_event`。GUI 停止可能在一次购买/整理/点击序列结束后才生效。
10. **`estimated_end` 细节**：手工设置会被下一轮实际运行覆盖；“无需制造”的 `'—'` 在编辑对话框里显示为空，不改直接确定会写回 `''`（效果相同但丢失标记）；仅含 tech 在制造时结果为 `'—'`（见第 7 条）。
11. **坐标采集与缩放**：GUI 的“获取/获取鼠标位置”记录的是 `pyautogui.position()` 物理像素；WeGame/账号坐标按 1920×1080 基准缩放，在 2K/4K 下直接捕获的值会被二次缩放。应在 1920×1080 下采集，或手工换算为 1080p 基准值。补货的 `quantity_region` 也按宽度缩放；补货流程不校验分辨率。
12. **退出方式**：无 GUI 输入控件；`exit_method` 由 `data/accounts.yaml` 决定（缺省 `taskkill`），底层 `exit_game()` 自身默认 `alt_f4`；GUI 步骤 11 的固定文案错误地写“taskkill 强制结束”。所有退出/窗口存在性判断依赖精确标题 `三角洲行动  `（末尾两空格）；标题变化会被视为窗口不存在。
13. **购买材料**：`buy_material()` 实际只返回 `-1`/`None`，`initalize_preparation()` 的 `price == 0` 分支不可达；`None` 时不发 `esc` 就重检缺料按钮，若界面未切回导致误判“已无缺料”，`craft()` 会在未成功购买时点击建造并消耗队列（需实机验证）。`find_buy_state()` 依赖全屏二值图的白色像素占比 ≥5%。
14. **Python/PyAutoGUI FAILSAFE**：`pyautogui.FAILSAFE = False` 只在导入 `core.wegame_switcher` 时设置。GUI 启动会经 `account_panel` 导入它；裸 CLI `python main.py` 不导入该模块，FAILSAFE 保持默认 `True`。`click_at` 的抖动范围 ±3px、移动 0.2–0.5s；大部分等待用 `jitter_sleep`/`_interruptible_sleep`（±20%，超过 150s 时抖动封顶 ±30s，结果下限 0.1s），唯一未经抖动的固定 sleep 是 `scroll_down_x4` 内每次滚轮后的 `pyautogui.sleep(0.1)`；`keyboard.send` 不附带 sleep。
15. **配置文件写回**：`_save_accounts()` 会把内存中的 `accounts`+`wegame` 整体写回；运行中外部修改后经 GUI 保存/启动会被旧内存值覆盖。`_save_wg_config()` 失败（如坐标非数字）只弹错误框，`_start_scheduler()` 不检查返回值仍继续启动。预约监控每轮开头重读账号文件，未保存的 WeGame 界面修改（包括 `loop_interval`）可能被丢弃。`_save_user_config()` 仅写 `auto_run_until_hour` 与 `auto_replenish`；阈值/补货量 Spinbox 只有点箭头才触发保存，手输后不落盘但补货轮会直接读取界面变量。
16. **未使用的配置/依赖**：`config.yaml` 的 `departments_coords.standard_screen` 与 `data/accounts.yaml` 的 `wegame.craft_start_wait` 代码不读取；`user_config.yaml` 的 `background_mode`、`auto_update_recipes` 已移除；`requirements.txt` 中 `beautifulsoup4` 为已删除 `daily_fetcher` 的遗留依赖；`Pillow` 被直接 import 但仅在依赖链中间接声明；`PyInstaller` 未列入 requirements；`build.spec` 头注释的 `conda run` 用法与 `build.bat` 实际调用不一致。
17. **测试/构建前提**：`test_resolve_tesseract_missing_falls_back` 依赖未入库的 `dist/Tesseract-OCR`；`build.bat`/`build.spec` 硬编码 `D:\Anaconda3\envs\deltaforce`、`PROJECT_ROOT=os.getcwd()`（须从仓库根运行），并依赖 `dist/Tesseract-OCR` 存在；干净 clone 需自行准备 Tesseract 与 PyInstaller 才能构建或完整测试。
18. **杂项**：GUI 窗口标题仍是 `v1.0`；`main.test2()` 会真实消耗队列；`scripts/` 为未入库的过时 OCR 实验脚本；`补货流程` 为根目录跟踪的速查笔记（已按当前实现更新，以 `config.yaml`/源码为准）。
19. **自动关机的时刻口径**：A 的关机 = 本轮制造“下一轮预约时间” `T_C` + 5 分钟（`GRACE_SECONDS=300`）；B 则取制造 `T_C` 与 02:00 补货都完成后的最后时刻 + 5 分钟。“制造完成”不是脚本把制造发起完，而是按现有 `_calc_next_cycle_time()`（`estimated_end` 最晚值 +1 分钟，已过顺延次日，无有效值用 `loop_interval`）算出的下次预约时刻；**不另加 8h30 之类的固定制造时长，也不校验游戏真的完成制造**。Windows 策略或阻止关机的程序仍可能让关机失败；“系统已接受”不等于“已关机”。强制关闭参数 `/f` 可能丢失其他程序的未保存内容。
20. **自动关机生命周期**：关机方式不是配置项，重启后不保留；已交给 Windows 的计划不依赖本进程，关闭/崩溃后仍执行。新进程不识别旧计划的归属，不能从 GUI 取消，也不会对未知计划调用 `/a`。取消成功只清理本控制器状态，不恢复已停止的预约监控、补货或后台任务。
21. **自动关机范围与限制**：仅多账号页，不适用于单账号循环；只认选好 A/B 后**新开始**的那一轮制造，当前已运行的一轮不追溯。`armed/bound` 会阻止单账号/手动补货，用户需先取消；若单账号在勾选前已运行，批次终结时仍检测到它存活就不安排关机。B 只在勾选时 `auto_replenish.enabled` 为真才有补货义务；一个批次只做一轮制造与一次 02:00 补货；批次完成/失败/被取消后需用户重新操作。关机等待期间（等 `T_C` 或等 2:00）程序必须保持运行；关闭窗口会清掉未提交的批次，已提交的 Windows 计划保留。

## 10. 文档索引与维护

| 文档 | 定位 |
|------|------|
| [README.md](../README.md) / [readme.en.md](../readme.en.md) | 面向使用者：安装、配置、操作步骤、注意事项、开发/测试入口 |
| [AGENTS.md](../AGENTS.md) | 面向编码助手/开发者：定位、运行方式、模块要点、测试、版本历史与文档索引 |
| 本文 | 当前实现的架构、流程、配置与已知限制（源码级设计说明） |
| [PyInstaller 打包设计](superpowers/specs/2026-06-19-pyinstaller-packaging-design.md) | 现行构建流程、前置条件、产物结构与资源定位 |
| [制造材料补货设计](superpowers/specs/2026-07-13-replenishment-design.md) | 现行补货设计（原设计稿标题保留，内容已按实现校对） |
| [补货实施计划（历史）](superpowers/plans/2026-07-13-replenishment-plan.md) | 已完成的旧实施计划，仅归档；不再作为实现依据 |
| [补货流程](../补货流程) | 根目录速查笔记（步骤 9–21 与坐标）；以 `config.yaml` 与源码为准 |

维护约定：修改流程、配置字段、默认值、GUI 控件或线程/调度行为时，同步更新本文、AGENTS 与 README（中英）；历史计划只在顶部保留归档说明，不再改写其正文。
