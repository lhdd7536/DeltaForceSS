"""关机批次在 AccountPanel 中的推进顺序（不启动真实线程/不触碰 Tk）。"""
import threading
from datetime import datetime

from core import shutdown_batch as sb
from gui import account_panel as ap


def _panel():
    """构造一个只带批次状态的最小 AccountPanel，把启动/收尾替换为记录器。"""
    panel = object.__new__(ap.AccountPanel)
    panel._batch_lock = threading.RLock()
    panel._shutdown_batch = None
    panel._batch_job = None
    panel._power_mode = ''
    panel.scheduler_thread = None
    panel.events = []

    def start_manufacture():
        batch = panel._shutdown_batch
        if batch is None:
            return False
        if not batch.on_manufacture_started():
            return False
        panel._batch_job = 'manufacture'
        panel.events.append('manufacture')
        return True

    def start_replenish(batch):
        if not batch.on_replenish_started():
            return False
        panel._batch_job = 'replenish'
        panel.events.append('replenish')
        return True

    def finish(batch, reason=''):
        panel.events.append('finish-success' if batch.succeeded() else 'finish-fail')
        panel._shutdown_batch = None
        panel._batch_job = None

    panel._start_one_cycle = start_manufacture
    panel._start_batch_replenish_locked = start_replenish
    panel._finish_shutdown_batch_locked = finish

    def job_done():
        with panel._batch_lock:
            panel._batch_job = None
            return panel._pump_shutdown_batch_locked()

    panel.job_done = job_done
    return panel


def _batch(mode, replenish_enabled=True):
    # 2026-12-22 01:50 → 下一次 02:00 是当天
    return sb.ShutdownBatch(
        mode, now=datetime(2026, 12, 22, 1, 50), replenish_enabled=replenish_enabled)


def test_panel_b_mode_replenish_first_then_manufacture_then_finish():
    panel = _panel()
    batch = _batch(sb.MODE_B)
    panel._shutdown_batch = batch

    panel._handle_replenish_due()
    assert panel.events == ['replenish']
    assert batch.replenish_state == 'running'

    with panel._batch_lock:
        batch.on_replenish_finished(True)
    assert panel.job_done() == 'waiting'

    panel._handle_manufacture_due()
    assert panel.events == ['replenish', 'manufacture']
    assert batch.manufacture_state == 'running'

    with panel._batch_lock:
        batch.on_manufacture_script_succeeded(datetime(2026, 12, 22, 10, 51))
    assert panel.job_done() == 'waiting'

    with panel._batch_lock:
        batch.on_manufacture_completed()
        assert panel._pump_shutdown_batch_locked() == 'finished'
    assert panel.events == ['replenish', 'manufacture', 'finish-success']


def test_panel_b_mode_does_not_start_two_jobs_at_once():
    panel = _panel()
    batch = _batch(sb.MODE_B)
    panel._shutdown_batch = batch

    panel._handle_replenish_due()
    assert panel.events == ['replenish']

    # 补货还在跑时制造到点：只登记到点，不并发启动
    panel._handle_manufacture_due()
    assert panel.events == ['replenish']
    assert batch.manufacture_state == 'due'

    with panel._batch_lock:
        batch.on_replenish_finished(True)
    assert panel.job_done() == 'started'
    assert panel.events == ['replenish', 'manufacture']


def test_panel_b_mode_replenish_due_during_manufacture_is_appended_after_completion():
    panel = _panel()
    batch = _batch(sb.MODE_B)
    panel._shutdown_batch = batch

    panel._handle_manufacture_due()
    assert panel.events == ['manufacture']

    # 脚本发起完，还在等下一轮预约时间（制造完成）时 2:00 到点：不启动补货
    with panel._batch_lock:
        batch.on_manufacture_script_succeeded(datetime(2026, 12, 22, 2, 18))
    assert panel.job_done() == 'waiting'

    panel._handle_replenish_due()
    assert panel.events == ['manufacture']
    assert batch.replenish_state == 'due'

    with panel._batch_lock:
        batch.on_manufacture_completed()
        assert panel._pump_shutdown_batch_locked() == 'started'
    assert panel.events == ['manufacture', 'replenish']

    with panel._batch_lock:
        batch.on_replenish_finished(True)
    assert panel.job_done() == 'finished'
    assert panel.events == ['manufacture', 'replenish', 'finish-success']


def test_panel_a_mode_ignores_replenish_and_finishes_after_manufacture():
    panel = _panel()
    batch = _batch(sb.MODE_A)
    panel._shutdown_batch = batch

    panel._handle_replenish_due()
    assert panel.events == []
    assert batch.replenish_state == 'none'

    panel._handle_manufacture_due()
    assert panel.events == ['manufacture']

    with panel._batch_lock:
        batch.on_manufacture_script_succeeded(datetime(2026, 12, 22, 10, 51))
    assert panel.job_done() == 'waiting'

    with panel._batch_lock:
        batch.on_manufacture_completed()
        assert panel._pump_shutdown_batch_locked() == 'finished'
    assert panel.events == ['manufacture', 'finish-success']


def test_panel_manufacture_failure_finishes_without_success():
    panel = _panel()
    batch = _batch(sb.MODE_A)
    panel._shutdown_batch = batch
    panel._handle_manufacture_due()
    with panel._batch_lock:
        batch.on_manufacture_failed()
    assert panel.job_done() == 'finished'
    assert panel.events == ['manufacture', 'finish-fail']


class _AliveThread:
    def is_alive(self):
        return True


def test_panel_pump_skips_start_while_a_foreign_job_is_running():
    panel = _panel()
    batch = _batch(sb.MODE_B)
    panel._shutdown_batch = batch
    panel.scheduler_thread = _AliveThread()
    with panel._batch_lock:
        batch.on_replenish_due()
    # 别的（非批次）任务还在跑：不并发启动补货
    with panel._batch_lock:
        assert panel._pump_shutdown_batch_locked() == 'waiting'
    assert panel.events == []
    # 从任务自己的 finally 推进时允许忽略“本线程仍 alive”
    with panel._batch_lock:
        assert panel._pump_shutdown_batch_locked(ignore_running=True) == 'started'
    assert panel.events == ['replenish']
