"""core.shutdown_batch 纯状态机测试（注入时间，不启动线程/真实关机）。"""
from datetime import datetime

from core.shutdown_batch import (
    ACTION_FINISH,
    ACTION_START_MANUFACTURE,
    ACTION_START_REPLENISH,
    ACTION_WAIT,
    MODE_A,
    MODE_B,
    ShutdownBatch,
    next_replenish_time,
)


def _dt(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute)


def test_next_replenish_time_before_exactly_and_after_2am():
    assert next_replenish_time(_dt(22, 1, 50)) == _dt(22, 2, 0)
    assert next_replenish_time(_dt(22, 2, 0)) == _dt(23, 2, 0)
    assert next_replenish_time(_dt(22, 2, 1)) == _dt(23, 2, 0)


def test_mode_a_only_needs_manufacture_completion_time():
    batch = ShutdownBatch(MODE_A, now=_dt(22, 17, 0), replenish_enabled=True)
    assert batch.replenish_state == 'none'
    assert batch.next_action() == ACTION_WAIT

    assert batch.on_manufacture_due()
    assert batch.next_action() == ACTION_START_MANUFACTURE
    assert batch.on_manufacture_started()
    assert batch.next_action() == ACTION_WAIT

    complete_at = _dt(22, 21, 31)
    assert batch.on_manufacture_script_succeeded(complete_at)
    assert batch.next_deadline() == complete_at
    assert batch.next_action() == ACTION_WAIT
    assert batch.on_manufacture_completed()
    assert batch.next_action() == ACTION_FINISH
    assert batch.succeeded()


def test_mode_b_replenish_first_then_wait_for_manufacture_then_finish():
    batch = ShutdownBatch(MODE_B, now=_dt(22, 1, 50), replenish_enabled=True)
    assert batch.replenish_at == _dt(22, 2, 0)

    assert batch.on_replenish_due()
    assert batch.next_action() == ACTION_START_REPLENISH
    assert batch.on_replenish_started()
    assert batch.next_action() == ACTION_WAIT
    assert batch.on_replenish_finished(True)
    assert batch.next_action() == ACTION_WAIT

    assert batch.on_manufacture_due()
    assert batch.next_action() == ACTION_START_MANUFACTURE
    assert batch.on_manufacture_started()
    assert batch.on_manufacture_script_succeeded(_dt(22, 10, 51))
    assert batch.next_action() == ACTION_WAIT
    assert batch.on_manufacture_completed()
    assert batch.next_action() == ACTION_FINISH
    assert batch.succeeded()


def test_mode_b_manufacture_first_replenish_due_during_manufacture_is_appended_after_completion():
    batch = ShutdownBatch(MODE_B, now=_dt(21, 17, 0), replenish_enabled=True)
    assert batch.replenish_at == _dt(22, 2, 0)

    assert batch.on_manufacture_due()
    assert batch.next_action() == ACTION_START_MANUFACTURE
    assert batch.on_manufacture_started()
    assert batch.on_manufacture_script_succeeded(_dt(22, 2, 18))

    # 2:00 到点：制造已开始（等完成），不启动补货，只能挂为待办
    assert batch.on_replenish_due()
    assert batch.next_action() == ACTION_WAIT

    assert batch.on_manufacture_completed()
    assert batch.next_action() == ACTION_START_REPLENISH
    assert batch.on_replenish_started()
    assert batch.on_replenish_finished(True)
    assert batch.next_action() == ACTION_FINISH
    assert batch.succeeded()


def test_mode_b_manufacture_completes_before_2am_then_waits_for_replenish():
    batch = ShutdownBatch(MODE_B, now=_dt(22, 23, 0), replenish_enabled=True)
    assert batch.replenish_at == _dt(23, 2, 0)

    assert batch.on_manufacture_due()
    batch.on_manufacture_started()
    batch.on_manufacture_script_succeeded(_dt(23, 1, 30))
    assert batch.on_manufacture_completed()
    assert batch.next_action() == ACTION_WAIT

    assert batch.on_replenish_due()
    assert batch.next_action() == ACTION_START_REPLENISH
    batch.on_replenish_started()
    batch.on_replenish_finished(True)
    assert batch.next_action() == ACTION_FINISH
    assert batch.succeeded()


def test_mode_b_replenish_running_past_manufacture_due_start_immediately_after():
    batch = ShutdownBatch(MODE_B, now=_dt(22, 1, 50), replenish_enabled=True)
    batch.on_replenish_due()
    batch.on_replenish_started()
    assert batch.on_manufacture_due()          # 2:20 到了但补货还在跑
    assert batch.next_action() == ACTION_WAIT
    batch.on_replenish_finished(True)
    assert batch.next_action() == ACTION_START_MANUFACTURE


def test_same_moment_prefers_replenish():
    batch = ShutdownBatch(MODE_B, now=_dt(22, 1, 50), replenish_enabled=True)
    batch.on_manufacture_due()
    batch.on_replenish_due()
    assert batch.next_action() == ACTION_START_REPLENISH


def test_mode_b_auto_replenish_disabled_has_no_replenish_obligation():
    batch = ShutdownBatch(MODE_B, now=_dt(22, 1, 50), replenish_enabled=False)
    assert batch.replenish_state == 'none'
    assert batch.next_action() == ACTION_WAIT
    batch.on_manufacture_due()
    batch.on_manufacture_started()
    batch.on_manufacture_script_succeeded(_dt(22, 10, 51))
    batch.on_manufacture_completed()
    assert batch.next_action() == ACTION_FINISH
    assert batch.succeeded()


def test_void_replenish_removes_pending_obligation():
    batch = ShutdownBatch(MODE_B, now=_dt(22, 1, 50), replenish_enabled=True)
    assert batch.void_replenish()
    assert batch.replenish_state == 'none'
    batch.on_manufacture_due()
    batch.on_manufacture_started()
    batch.on_manufacture_script_succeeded(_dt(22, 10, 51))
    batch.on_manufacture_completed()
    assert batch.next_action() == ACTION_FINISH
    assert batch.succeeded()


def test_failed_manufacture_finishes_unsuccessfully():
    batch = ShutdownBatch(MODE_A, now=_dt(22, 10, 0))
    batch.on_manufacture_due()
    batch.on_manufacture_started()
    assert batch.on_manufacture_failed()
    assert batch.next_action() == ACTION_FINISH
    assert not batch.succeeded()


def test_failed_replenish_finishes_unsuccessfully():
    batch = ShutdownBatch(MODE_B, now=_dt(22, 1, 50), replenish_enabled=True)
    batch.on_replenish_due()
    batch.on_replenish_started()
    assert batch.on_replenish_finished(False)
    assert batch.next_action() == ACTION_FINISH
    assert not batch.succeeded()


def test_second_manufacture_due_is_ignored_and_only_one_manufacture_start():
    batch = ShutdownBatch(MODE_A, now=_dt(22, 10, 0))
    assert batch.on_manufacture_due()
    batch.on_manufacture_started()
    assert not batch.on_manufacture_due()
    batch.on_manufacture_script_succeeded(_dt(22, 18, 31))
    assert not batch.on_manufacture_due()
    assert not batch.on_manufacture_started()
    batch.on_manufacture_completed()
    assert batch.next_action() == ACTION_FINISH


def test_cancel_disables_actions():
    batch = ShutdownBatch(MODE_B, now=_dt(22, 1, 50), replenish_enabled=True)
    batch.cancel()
    assert batch.next_action() is None


def test_unknown_mode_rejected():
    try:
        ShutdownBatch('C', now=_dt(22, 10, 0))
    except ValueError:
        pass
    else:
        raise AssertionError('未知模式应抛 ValueError')
