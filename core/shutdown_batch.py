"""关机批次的纯状态机（A / B 两种关机方式）。

- A：制造完成后关机。只等到“下一轮预约时间”即认为本轮制造完成。
- B：制造完成且本批次关联的一次 02:00 补货完成后关机。

本模块不依赖 tkinter、线程或真实时钟；`now`/完成时刻由调用方传入，便于测试。
真正的任务启动、线程与 Windows 关机仍由 `gui.account_panel` 和
`core.power_control` 负责。这里只回答“下一步该做什么”。
"""

from __future__ import annotations

from datetime import datetime, timedelta


MODE_A = 'A'   # 制造完成后关机
MODE_B = 'B'   # 制造完成且补货完成后关机

ACTION_START_REPLENISH = 'start_replenish'
ACTION_START_MANUFACTURE = 'start_manufacture'
ACTION_FINISH = 'finish'
ACTION_WAIT = 'wait'


def next_replenish_time(now):
    """返回 now 之后（严格大于）的下一个本地 02:00。"""
    candidate = now.replace(hour=2, minute=0, second=0, microsecond=0)
    if candidate <= now:
        candidate += timedelta(days=1)
    return candidate


class ShutdownBatch:
    """一次关机选择对应的“关机批次”。

    制造状态: waiting_due -> due -> running -> waiting_complete -> done / failed
    补货状态: none（无义务）/ waiting -> due -> running -> done / failed
    制造与补货都完成后 next_action() 返回 ACTION_FINISH；失败也返回
    ACTION_FINISH（由 succeeded() 区分是否成功）。
    """

    def __init__(self, mode, *, now, replenish_enabled=False):
        if mode not in (MODE_A, MODE_B):
            raise ValueError(f'未知关机模式: {mode!r}')
        self.mode = mode
        self.created_at = now
        self.batch_id = None
        self.cancelled = False

        self.manufacture_state = 'waiting_due'
        self.manufacture_complete_at = None

        # A 不需要补货；B 且选择了补货才产生“下一次 02:00”的义务。
        self.replenish_at = None
        if mode == MODE_B and replenish_enabled:
            self.replenish_at = next_replenish_time(now)
            self.replenish_state = 'waiting'
        else:
            self.replenish_state = 'none'

    # ── 制造事件 ─────────────────────────────────────────

    def on_manufacture_due(self):
        """预约下一轮到点。只在还没到过点时有效；重复到点忽略。"""
        if self.manufacture_state == 'waiting_due':
            self.manufacture_state = 'due'
            return True
        return False

    def on_manufacture_started(self):
        if self.manufacture_state in ('waiting_due', 'due'):
            self.manufacture_state = 'running'
            return True
        return False

    def on_manufacture_script_succeeded(self, complete_at):
        """本轮脚本已把制造发起完；complete_at = 下一轮预约时间（制造完成）。"""
        if self.manufacture_state != 'running' or complete_at is None:
            return False
        self.manufacture_state = 'waiting_complete'
        self.manufacture_complete_at = complete_at
        return True

    def on_manufacture_completed(self):
        if self.manufacture_state != 'waiting_complete':
            return False
        self.manufacture_state = 'done'
        return True

    def on_manufacture_failed(self):
        if self.manufacture_state not in ('running', 'waiting_due', 'due'):
            return False
        self.manufacture_state = 'failed'
        return True

    # ── 补货事件 ─────────────────────────────────────────

    def on_replenish_due(self):
        if self.replenish_state == 'waiting':
            self.replenish_state = 'due'
            return True
        return False

    def on_replenish_started(self):
        if self.replenish_state == 'due':
            self.replenish_state = 'running'
            return True
        return False

    def on_replenish_finished(self, ok):
        if self.replenish_state != 'running':
            return False
        self.replenish_state = 'done' if ok else 'failed'
        return True

    def void_replenish(self):
        """自动补货未启用/无看门狗：本批不再需要补货；已到点未开始的义务作废。"""
        if self.replenish_state in ('waiting', 'due'):
            self.replenish_state = 'none'
            self.replenish_at = None
            return True
        return False

    def cancel(self):
        self.cancelled = True

    # ── 决策 ─────────────────────────────────────────────

    def next_action(self):
        """返回下一步动作（调用方负责保证同一时刻只执行一个任务）。

        规则：
        - 任一义务失败 → finish（succeeded()==False）；
        - 两项都完成（或无补货义务）→ finish；
        - 补货到期且制造还没开始（或已完成）→ 先补货；
        - 制造到期且补货不在待办/运行中 → 制造；
        - 其余等待（制造已开始但还没到完成时刻时，补货只能等）。
        """
        if self.cancelled:
            return None
        if self.manufacture_state == 'failed' or self.replenish_state == 'failed':
            return ACTION_FINISH
        if (self.manufacture_state == 'done'
                and self.replenish_state in ('done', 'none')):
            return ACTION_FINISH
        if (self.replenish_state == 'due'
                and self.manufacture_state not in ('running', 'waiting_complete')):
            return ACTION_START_REPLENISH
        if (self.manufacture_state == 'due'
                and self.replenish_state not in ('due', 'running')):
            return ACTION_START_MANUFACTURE
        return ACTION_WAIT

    def next_deadline(self):
        """定时器下一次该醒来的时刻（目前只有制造完成时刻需要定时器）。"""
        if self.manufacture_state == 'waiting_complete':
            return self.manufacture_complete_at
        return None

    def succeeded(self):
        return (self.manufacture_state == 'done'
                and self.replenish_state in ('done', 'none'))
