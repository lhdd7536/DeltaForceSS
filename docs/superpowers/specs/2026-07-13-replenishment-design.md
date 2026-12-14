# 制造材料补货功能设计（现行实现）

> **文档状态**：本文原名《制造材料补货功能设计》，最初写于 2026-07-13 的设计阶段。2026-12-14 已按当前源码**全文校对更新**，描述现行实现；早期设计稿原文可通过 git 历史查看（`1510968` 及更早版本）。
> 完整架构、配置与已知限制见 [docs/architecture.md](../../architecture.md)；使用者说明见 [README.md](../../../README.md)。

## 1. 目标与范围

多账号模式下，除自动制造外，每天 2:00 自动登录各启用账号，到军需处 → 收集品界面检查**钛合金**与**高级燃料**库存：低于阈值时自动增加购买数量、一键补齐、购买；两种材料处理完后整理仓库。GUI 另提供“手动补货”按钮。

当前实现只覆盖多账号模式（`AccountPanel`）；单账号模式没有补货调度。补货材料固定为钛合金、高级燃料，不提供配置项。

涉及文件：

| 文件 | 职责 |
|------|------|
| `core/replenishment.py` | 补货导航（步骤 9–12）、数量 OCR、购买与整理仓库（步骤 18–21） |
| `gui/account_panel.py` | 补货配置控件、2:00 看门狗、补货轮、手动补货、复用登录导航 |
| `config.yaml` → `replenish_coords` | 全部补货坐标（1920×1080 基准） |
| `user_config.yaml` → `auto_replenish` | `enabled` / `threshold` / `quantity` |

## 2. 配置

### 2.1 `config.yaml`：`replenish_coords`

全部坐标为 1920×1080 基准，当前值如下（**以 `config.yaml` 为准**）：

```yaml
replenish_coords:
  dep_tab: [580, 55]              # 步骤 9 部门标签
  quartermaster: [464, 107]       # 步骤 10 军需处
  medical_dep: [555, 680]         # 步骤 11 医疗部门
  collectibles_tab: [327, 127]    # 步骤 12 收集品界面
  materials:
    titanium_alloy:
      click: [1173, 481]          # 钛合金
      quantity_region: [1668, 774, 12, 19]
    advanced_fuel:
      click: [305, 699]           # 高级燃料
      quantity_region: [1593, 774, 12, 19]
  increase_btn: [1762, 833]       # 步骤 15 增加购买数量
  fill_btn: [1638, 935]           # 步骤 16 一键补齐
  buy_btn: [1057, 754]            # 步骤 17 购买（实际连续点击两次）
  warehouse_tab: [319, 50]        # 步骤 19 仓库
  sort_btn: [1210, 904]           # 步骤 20 整理
  confirm_sort: [1749, 957]       # 步骤 21 确认整理
```

坐标缩放方式：`click_position()` 来自 `core.wegame_switcher`，每次调用按当前屏幕宽度 `width / 1920` 缩放后再点击（±3px 抖动）；`quantity_region` 由 `core/replenishment.py` 内部按同一比例缩放（`x,y,w,h`，宽高至少 1px）。补货路径**不调用** `config_store.scale_coords()`，也不做分辨率白名单校验。

### 2.2 `user_config.yaml`：`auto_replenish`

```yaml
auto_replenish:
  enabled: true       # 仓库当前值；GUI 未配置时 fallback false
  threshold: 3        # 低于此值触发补货；fallback 3
  quantity: 2         # “增加购买数量”按钮点击次数；仓库当前值，fallback 3
```

- `enabled` 由看门狗在每次 2:00 醒来后从文件重读；为假则跳过本次。
- `threshold` / `quantity` 在补货轮开始时取自 **GUI 的 StringVar**，不是直接读 YAML；GUI 保存（`_save_user_config`）只在这两个 Spinbox 点箭头、勾选切换或改“自动执行至时”时触发，手输后不点箭头不会写盘，但本次补货会使用界面上的值。
- 保存函数使用 ruamel 读取 `user_config.yaml`（保留注释），只改 `auto_run_until_hour` 与 `auto_replenish` 两项。

## 3. 补货模块 `core/replenishment.py`

### 3.1 入口签名

```python
do_replenish_materials(coords, threshold, quantity)
```

- `coords`：调用方从 `config.yaml` 读取的**未缩放** `replenish_coords` 字典，含嵌套 `materials`。
- `threshold`：库存低于该值才补货。
- `quantity`：点击“增加购买数量”的次数。
- 前置条件：角色已在基地（由调用方用 `_login_and_navigate(..., skip_step9=True)` 完成步骤 1–8，且未点击特勤处）；模块自行从部门标签开始导航（步骤 9–12）。

### 3.2 主流程

```text
_navigate_to_collectibles(coords):       # 步骤 9-12，每步 jitter_sleep(1)
    click dep_tab → click quartermaster → click medical_dep → click collectibles_tab

for 材料 in [钛合金(titanium_alloy), 高级燃料(advanced_fuel)]:
    click_position(material.click); jitter_sleep(1)
    # 数量 OCR：按宽度缩放 quantity_region，ImageGrab → 灰度 → Otsu → OCR
    current_qty = OCR_quantity(binary)
    if current_qty >= threshold:
        continue                          # 数量充足，跳过购买
    for _ in range(quantity):
        click_position(increase_btn); jitter_sleep(0.3)
    click_position(fill_btn); jitter_sleep(1)
    click_position(buy_btn);  jitter_sleep(1)
    click_position(buy_btn);  jitter_sleep(2)   # 第二次点击确认购买弹窗

# 无论前面是否发生购买，两种材料后都执行步骤 18-21
keyboard.send('esc'); jitter_sleep(1)
click_position(warehouse_tab); jitter_sleep(1)
click_position(sort_btn);      jitter_sleep(1)
click_position(confirm_sort);  jitter_sleep(1)
```

要点：

- 材料顺序固定为钛合金 → 高级燃料；两材料各自有独立 `quantity_region`。
- `OCR_quantity(image)`：`--psm 7 -c tessedit_char_whitelist=0123456789`；空文本或 `int()` 失败返回 0；返回 0 会被视为低于阈值并执行补货。
- 数量截图在模块内直接用 PIL `ImageGrab` + OpenCV 完成：灰度、`THRESH_BINARY + THRESH_OTSU`（没有 `vision.screenshot` 的 50 阈值下限），不经过 `core.vision`，**debug 模式不会保存补货截图**。
- 购买按钮连续点两次：第一次进入/触发购买，第二次确认弹窗；各次点击间有 1s/2s 等待。
- 两材料都处理完后**无条件**整理仓库（即使两材料都数量充足、没有发生购买）。
- 本模块不使用停止信号、不做分辨率校验、不检测界面是否切换、无按材料的异常处理/重试；`jitter_sleep` 均不可中断。`do_replenish_materials` 内任何异常会抛给调用方 `_run_replenish_cycle` 的 `try/except`，之后的材料与整理步骤被跳过，但仍会继续退出游戏。
- Tesseract：模块在导入时调用 `resolve_tesseract_path()`（**不带 `user_config.yaml` 的 `TESSERACT_PATH`**）；找到 `project_root()/dist/Tesseract-OCR/tesseract.exe` 或 `project_root()/Tesseract-OCR/tesseract.exe` 即写入 `pytesseract.pytesseract.tesseract_cmd`，覆盖先前设置。若用户只使用补货、本进程未触发 `config_store` 导入，自定义的 `TESSERACT_PATH` 不会被采用；一旦本进程跑过制造并导入 `config_store`，全局命令会被解析后的配置值覆盖，之后的补货 OCR 也会沿用该值。

## 4. GUI 与持久化（`gui/account_panel.py`）

补货控件位于多账号页“控制面板”的**第二行 `ctrl_row2`**（不是“自动执行至时”右侧）：

| 控件 | 绑定/范围 | 行为 |
|------|-----------|------|
| `每日2点自动补货` 复选 | `self._replenish_var` ← `auto_replenish.enabled` | `_on_replenish_toggle()` 打印日志并 `_save_user_config()` |
| `阈值:` Spinbox | 1–99，`self._replenish_threshold_var` | `command=_save_user_config`（仅箭头触发；`_run_replenish_cycle` 直接读取该变量） |
| `补货量:` Spinbox | 1–99，`self._replenish_qty_var` | 同上 |
| `手动补货` 按钮 | 无 | `_start_replenish_cycle()`：若正在执行一轮则静默返回；不检查 `enabled`、不检查单账号 worker、不停止预约监控；会重置 `_user_stop`/`stop_event` 并设置按钮状态 |

- 加载：`__init__` 中 `_load_auto_replenish()`（ruamel）；缺失字段 fallback `{'enabled': False, 'threshold': 3, 'quantity': 3}`。
- 看门狗每次醒来只重新读取 `enabled`（`_load_auto_replenish()`），不回写 GUI 变量。

## 5. 调度集成

### 5.1 2:00 看门狗 `_replenish_watchdog()`

```text
while not self._user_stop:
    now = datetime.now()
    next_2am = 今天 02:00; 若 now >= next_2am: next_2am += 1 天
    if self._wait_check((next_2am - now).total_seconds()):
        return                                  # 用户停止
    self._auto_replenish = self._load_auto_replenish()
    if not enabled: continue                    # 未启用，睡到下一天
    if self._is_running:                        # 正在跑一轮制造/补货
        self._replenish_after_cycle = True
    else:
        self._start_replenish_cycle()           # 直接开始补货轮
```

与最初设计的关键差异：**没有**“2:00–5:00 窗口”、**没有**“当前小时 < 3 且有即将到来的制造预约则等制造后补”的第三个分支，也不读取 `next_cycle_time`；固定只睡到下一个 02:00。`_wait_check` 只检查 `_user_stop`（不读 `stop_event`），每段实际 `jitter_sleep(0.5)`（0.4–0.6s）却按 0.5s 累加，长时间等待可能偏离恰好 2:00；醒来后不重新校验当前时间。

线程创建位置：

- `_start_scheduler()`（“启动全部”）：**每次**都新建一个 watchdog 线程（不判断是否已有存活的 watchdog）。
- `_start_schedule_monitor()`（“循环执行”/预约监控）：仅当 `_replenish_watchdog_thread` 不存在或已不存活时启动。
- 只打开 GUI、不点“启动全部”也不勾选“循环执行”：不会启动看门狗，因此 2:00 不会自动补货。

生命周期注意：

- 取消“循环执行”（`_stop_schedule_monitor`）**不会**置 `_user_stop`，因此不会停止已启动的看门狗；之后 2:00 若未在跑一轮，仍会直接开始补货轮。
- 点“停止”（`_stop_scheduler`）会置 `_user_stop=True` 并 `stop_event.set()`，看门狗在下一次 `_wait_check` 检查时退出；手动补货/下一轮启动会再次把 `_user_stop` 置回 `False`。
- 反复触发“启动全部”可能产生多个存活的看门狗线程（静态推导风险）。
- 关闭窗口 `_on_close()` 不显式停止预约监控线程与看门狗线程；它们为 daemon，随进程退出。

### 5.2 制造轮结束后的追加补货

在 `_run_one_cycle()` 的 `finally`（重试逻辑之后）：

```python
if self._replenish_after_cycle:
    self._replenish_after_cycle = False
    self._run_replenish_cycle()
else:
    self.after(0, self._on_scheduler_stopped)
```

- 若本轮失败并触发自动重试，重试分支会 `return`（见 `_run_one_cycle`），**不会在本轮执行补货**；`_replenish_after_cycle` 保留到重试轮的 finally 才消费。
- 若 2:00 时正在跑的是**手动补货轮**（它同样占用 `scheduler_thread`，使 `_is_running` 为真），标记会等到下一次**制造轮**结束才执行，而不是当前补货轮结束后。
- `_run_replenish_cycle()` 的 finally 不消费 `_replenish_after_cycle`。

### 5.3 补货轮 `_run_replenish_cycle()`

```text
_load_accounts(); 取 enabled 账号; 为空则 return
threshold = int(self._replenish_threshold_var.get())
qty       = int(self._replenish_qty_var.get())
replenish_coords = load_yaml(config.yaml)['replenish_coords']

for account in accounts:
    if _user_stop: return
    if not activate_wegame(wegame_path): continue
    if _wait_check(3): return
    if not _login_and_navigate(account, wg_cfg, skip_step9=True): continue
    try:
        do_replenish_materials(replenish_coords, threshold, qty)
    except Exception:
        print(...)                       # 只打印，继续退出流程
    _exit_game(exit_method)
    if _user_stop: return
    exit_wegame()
    if _wait_check(3): return

exit_wegame()
finally:
    after(0, _on_scheduler_stopped)
```

- 补货轮**不置** `_cycle_has_failure`、不触发自动重试、不写 `estimated_end`；WeGame 激活或导航失败只打印并跳过该账号。
- `_start_replenish_cycle()` 只检查 `self._is_running`（`scheduler_thread` 是否存活）；如果正在执行的是制造轮或另一个补货轮，则手动按钮静默无效。
- `skip_step9=True` 时 `_login_and_navigate` 只执行步骤 1–8（登录到游戏主菜单、双击烽火地带、跳动画、Tab），不点击特勤处；补货模块自行从部门标签开始导航（步骤 9–12）。
- 补货轮结束后 `_on_scheduler_stopped()` 刷新按钮/状态并刷新单账号页配方显示；若处于预约监控中，状态回到“预约等待中...”，否则为“已停止”。

## 6. 错误处理现状

| 场景 | 当前行为 |
|------|----------|
| 账号 WeGame 激活失败 | 该账号跳过（不置失败、不重试） |
| 登录/导航失败 | 该账号跳过（不置失败、不重试） |
| 补货模块内异常（含 OCR/点击异常） | `_run_replenish_cycle` 捕获并打印，剩余材料/整理步骤跳过，仍尝试退出游戏，继续下一账号 |
| OCR 数量失败返回 0 | 视为低于阈值并执行补货 |
| 库存 >= 阈值 | 跳过该材料购买；两材料后仍整理仓库 |
| 购买界面未弹出/界面异常 | **无检测**：仍按顺序点击按钮，结果不可保证 |
| 补货异常后的整体调度 | 不重试；外层异常打印后由 finally 恢复 UI；不改变预约监控的 `loop_var` 状态 |

## 7. 验证方式

当前没有针对补货的自动化测试（`tests/` 仅覆盖 `parse_end_time`、OCR 纯函数与 utils）。修改补货坐标/流程后需在游戏内实机验证：至少确认步骤 9–12 导航、两材料数量区域 OCR、步骤 15–17 购买两次确认、步骤 18–21 整理仓库，以及 2:00 看门狗/手动补货两条入口。`scripts/test_ocr_qty*.py` 与 `scripts/test_scan_full.py` 是早期本地 OCR 实验（区域已过时、未纳入版本控制），不能作为当前区域或实现依据。

## 8. 与最初设计稿的主要差异（历史记录）

| 原设计 | 当前实现 |
|--------|----------|
| 每天 2:00–5:00 窗口补货 | 固定每天 2:00 单点触发；无窗口判断 |
| 看门狗含“3 点前/后有预约”三分支 | 仅“正在跑一轮则等本轮结束；否则立即补货” |
| `do_replenish_materials(threshold, quantity)` | 增加 `coords` 首参，由调用方传入未缩放配置 |
| 单一共享 `quantity_region`（9×17） | 两材料各自 `quantity_region`（12×19） |
| 购买按钮点击一次 | 连续点击两次（第二次确认弹窗），`buy_btn` 坐标也更新为 `[1057, 754]` |
| 无整理仓库 | 步骤 18–21：ESC → 仓库 → 整理 → 确认（两材料后无条件执行） |
| GUI 控件在“自动执行至时”右侧，文案“每日2-5点自动补货” | 控制面板第二行，文案“每日2点自动补货”，新增“手动补货”按钮 |
| 补货配置由 `_save_wg_config()`/`_load_accounts()` 处理 | `_save_user_config()` / `_load_auto_replenish()`；看门狗醒来重读 `enabled` |
| 模块位于根目录 `replenishment.py`，导入 `wegame_switcher`/`utils` | `core/replenishment.py`，导入 `core.wegame_switcher`/`core.utils`；调度侧传 `skip_step9=True` |
| “补货不侵入现有代码” | 现由 `AccountPanel` 的 finally 分支、看门狗与 `_login_and_navigate` 的 `skip_step9` 直接集成 |
| 购买界面未弹出时跳过该材料等错误处理 | 未实现；异常只在外层捕获，之后直接进入退出流程 |
