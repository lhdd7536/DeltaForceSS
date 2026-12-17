from datetime import datetime, timedelta
from types import SimpleNamespace
import subprocess
import threading

import pytest

from core import power_control
from core.power_control import (
    CommandResult,
    ShutdownController,
    WindowsShutdownBackend,
    plan_shutdown,
)


NOW = datetime(2026, 12, 17, 23, 0, 0)


class Backend:
    def __init__(self):
        self.schedule_result = CommandResult(True, "已经接受")
        self.cancel_result = CommandResult(True, "已经取消")
        self.scheduled = []
        self.cancelled = 0
        self.on_schedule = None

    def schedule(self, delay, comment):
        self.scheduled.append((delay, comment))
        if self.on_schedule:
            self.on_schedule()
        return self.schedule_result

    def cancel(self):
        self.cancelled += 1
        return self.cancel_result


class Clock:
    def __init__(self, value=NOW):
        self.value = value

    def __call__(self):
        return self.value


def _controller(backend=None, clock=None, grace=power_control.GRACE_SECONDS):
    return ShutdownController(
        backend or Backend(), clock or Clock(),
        grace_seconds=grace, min_notice_seconds=60, comment="测试关机")


# ── 时间计算：本轮运行结束 + 固定冗余 ─────────────────


def test_plan_uses_round_end_plus_five_minutes():
    plan = plan_shutdown(NOW)
    assert plan.allowed
    assert plan.delay_seconds == 300
    assert plan.target == NOW + timedelta(minutes=5)
    # 常量本身也必须是 5 分钟，避免被悄悄改掉。
    assert power_control.GRACE_SECONDS == 300


def test_plan_ignores_any_manufacturing_timers():
    """全新口径：只看传入的结束时刻，函数不再接受任何账号/部门计时。"""
    with pytest.raises(TypeError):
        plan_shutdown(NOW, [{"tech": 21600}])
    plan = plan_shutdown(NOW)
    assert plan.target == NOW + timedelta(seconds=300)


def test_plan_honours_configured_grace_and_minimum_notice():
    plan = plan_shutdown(NOW, grace_seconds=30)
    assert plan.delay_seconds == 60  # 最少提示 60 秒
    plan = plan_shutdown(NOW, grace_seconds=180.5)
    assert plan.delay_seconds == 181
    plan = plan_shutdown(NOW, grace_seconds=600, min_notice_seconds=120)
    assert plan.delay_seconds == 600


@pytest.mark.parametrize("grace", ["abc", None, float("inf")])
def test_plan_refuses_invalid_grace(grace):
    plan = plan_shutdown(NOW, grace_seconds=grace)
    assert not plan.allowed
    assert "冗余" in plan.reason


def test_plan_refuses_delay_outside_windows_range():
    plan = plan_shutdown(NOW, grace_seconds=power_control.MAX_DELAY_SECONDS + 1000)
    assert not plan.allowed
    assert "范围" in plan.reason


# ── Windows 命令后端 ──────────────────────────────────


def test_backend_uses_argument_list_and_requires_zero_exit():
    calls = []

    class Runner:
        def __init__(self, code):
            self.code = code

        def __call__(self, args, **kwargs):
            calls.append((args, kwargs))
            return SimpleNamespace(returncode=self.code, stdout=b"", stderr=b"boom")

    backend = WindowsShutdownBackend(
        runner=Runner(0), executable=r"C:\Windows\System32\shutdown.exe",
        platform_name="nt")
    assert backend.schedule(123, "安全提示").ok
    args, kwargs = calls[-1]
    assert args == [
        r"C:\Windows\System32\shutdown.exe",
        "/s", "/t", "123", "/f", "/d", "p:0:0", "/c", "安全提示",
    ]
    assert kwargs["capture_output"] is True
    assert kwargs["timeout"] == 15
    assert kwargs["creationflags"] == subprocess.CREATE_NO_WINDOW

    assert backend.cancel().ok
    assert calls[-1][0][-1] == "/a"

    rejected = WindowsShutdownBackend(
        runner=Runner(1190), executable="shutdown.exe", platform_name="nt")
    result = rejected.schedule(60)
    assert not result.ok
    assert "boom" in result.message
    assert not rejected.cancel().ok


def test_backend_handles_timeout_missing_platform_and_default_runner(monkeypatch):
    def timeout(args, **kwargs):
        raise subprocess.TimeoutExpired(args, 15)

    result = WindowsShutdownBackend(
        runner=timeout, executable="shutdown.exe", platform_name="nt").schedule(60)
    assert not result.ok
    assert "超时" in result.message

    result = WindowsShutdownBackend(
        runner=timeout, executable="shutdown.exe", platform_name="posix").schedule(60)
    assert not result.ok
    assert "Windows" in result.message

    # 默认 runner 也必须走注入点；这里替换 subprocess.run，防止测试触发真实关机。
    invoked = []
    monkeypatch.setattr(
        subprocess, "run",
        lambda args, **kwargs: invoked.append(args) or SimpleNamespace(returncode=0))
    assert WindowsShutdownBackend(
        executable="shutdown.exe", platform_name="nt").schedule(60).ok
    assert invoked and invoked[0][1] == "/s"


# ── 一次性状态机 ───────────────────────────────────────


def test_current_round_is_not_retroactively_bound_and_next_round_binds_once():
    backend = Backend()
    ctl = _controller(backend)
    # 当前轮先开始，之后才勾选：它没有绑定资格。
    assert not ctl.begin_round("current")
    assert ctl.arm_next_round()
    assert ctl.finish_round("current").handled is False
    assert backend.scheduled == []
    assert ctl.begin_round("next")
    assert ctl.finish_round("old").handled is False
    # 旧/错误轮次不能终结已绑定的新轮。
    assert ctl.snapshot().state == ShutdownController.BOUND
    result = ctl.finish_round("next")
    assert result.handled and result.scheduled
    assert len(backend.scheduled) == 1
    assert backend.scheduled[0][1] == "测试关机"
    assert backend.scheduled[0][0] == 300
    assert not ctl.begin_round("later")
    assert ctl.finish_round("next").handled is False
    assert len(backend.scheduled) == 1


def test_uncheck_before_submit_clears_intent_without_touching_running_round():
    backend = Backend()
    ctl = _controller(backend)
    assert ctl.arm_next_round()
    assert ctl.begin_round(1)
    assert ctl.cancel_reservation()
    assert ctl.snapshot().state == ShutdownController.IDLE
    assert not ctl.finish_round(1).handled
    assert backend.scheduled == []


def test_failed_round_never_calls_backend_and_reports_reason():
    backend = Backend()
    ctl = _controller(backend)
    ctl.arm_next_round()
    ctl.begin_round(1)
    result = ctl.finish_round(1, success=False, reason="账号2: 制造异常")
    assert result.handled and not result.scheduled
    assert "账号2" in result.message
    assert backend.scheduled == []
    assert ctl.snapshot().state == ShutdownController.IDLE


def test_successful_round_ignores_manufacturing_state_entirely():
    """本轮成功结束就预约关机；不关心是否启动过制造、有没有计时。"""
    backend = Backend()
    ctl = _controller(backend)
    ctl.arm_next_round()
    ctl.begin_round(1)
    result = ctl.finish_round(1, success=True)
    assert result.handled and result.scheduled
    assert result.target == NOW + timedelta(minutes=5)
    assert backend.scheduled == [(300, "测试关机")]


def test_rejected_system_plan_is_not_reported_as_scheduled():
    backend = Backend()
    backend.schedule_result = CommandResult(False, "拒绝访问")
    ctl = _controller(backend)
    ctl.arm_next_round()
    ctl.begin_round(1)
    result = ctl.finish_round(1)
    assert result.handled and not result.scheduled
    assert "拒绝访问" in result.message
    assert ctl.snapshot().state == ShutdownController.IDLE
    assert not ctl.cancel_shutdown().ok
    assert backend.cancelled == 0


def test_cancel_success_clears_and_cancel_failure_keeps_plan():
    backend = Backend()
    ctl = _controller(backend)
    ctl.arm_next_round()
    ctl.begin_round(1)
    assert ctl.finish_round(1).scheduled
    target = ctl.snapshot().target

    backend.cancel_result = CommandResult(False, "没有可取消的关机")
    result = ctl.cancel_shutdown()
    assert not result.ok
    assert ctl.snapshot().state == ShutdownController.SCHEDULED
    assert ctl.snapshot().target == target

    backend.cancel_result = CommandResult(True)
    assert ctl.cancel_shutdown().ok
    assert ctl.snapshot().state == ShutdownController.IDLE
    assert ctl.snapshot().target is None
    # 已经撤销后再次点击不能凭空再调用 /a。
    assert not ctl.cancel_shutdown().ok
    assert backend.cancelled == 2


def test_close_drops_unsubmitted_reservations_but_preserves_accepted_plan():
    backend = Backend()
    ctl = _controller(backend)
    ctl.arm_next_round()
    ctl.close()
    assert ctl.snapshot().state == ShutdownController.IDLE
    assert not ctl.begin_round(1)
    assert not ctl.arm_next_round()

    backend = Backend()
    ctl = _controller(backend)
    ctl.arm_next_round()
    ctl.begin_round(1)
    ctl.finish_round(1)
    ctl.close()
    assert ctl.snapshot().state == ShutdownController.SCHEDULED
    assert backend.cancelled == 0
    # 关闭只影响迟到结果，不妨碍用户在窗口关闭前显式撤销。
    assert ctl.cancel_shutdown().ok


def test_snapshot_remains_responsive_while_command_is_in_flight_and_cancel_waits():
    entered = threading.Event()
    release = threading.Event()
    backend = Backend()

    def blocking_schedule():
        entered.set()
        release.wait(2)

    backend.on_schedule = blocking_schedule
    ctl = _controller(backend)
    ctl.arm_next_round()
    ctl.begin_round(1)
    result = {}

    def finish():
        result["finish"] = ctl.finish_round(1)

    thread = threading.Thread(target=finish)
    thread.start()
    assert entered.wait(1)
    # 系统调用尚未返回时，界面读取快照不应被阻塞，也不能显示成已计划。
    assert ctl.snapshot().state == ShutdownController.SCHEDULING
    assert not ctl.cancel_reservation()

    cancel_result = {}

    def cancel():
        cancel_result["cancel"] = ctl.cancel_shutdown()

    canceler = threading.Thread(target=cancel)
    canceler.start()
    # 取消操作必须等系统接受结果出来后再调用 /a，不能与提交并发。
    canceler.join(0.05)
    assert canceler.is_alive()
    release.set()
    thread.join(1)
    canceler.join(1)
    assert result["finish"].scheduled
    assert cancel_result["cancel"].ok
    assert ctl.snapshot().state == ShutdownController.IDLE
    assert backend.cancelled == 1
