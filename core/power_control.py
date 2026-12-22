"""Windows 自动关机的计划、系统调用与一次性预约状态机。

关机时刻只看**最后一项关机条件满足的时刻 + 固定冗余**。条件是什么
（A：制造完成；B：制造完成且 2:00 补货完成）由 `gui/account_panel.py` 的
关机批次状态机决定；本模块只在调用 `finish_round()` 时按“此刻 + 冗余”预约。

本模块不依赖 tkinter。界面线程只读取快照或提交事件；实际 `shutdown.exe`
调用由控制器串行化，测试可注入假后端，绝不执行真实关机。
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
import math
import os
import subprocess
import threading


# 最后一项关机条件满足后等待多久关机（5 分钟）
GRACE_SECONDS = 300
MIN_NOTICE_SECONDS = 60
MAX_DELAY_SECONDS = 315360000
SHUTDOWN_COMMENT = "自动制造：本批任务已完成，5 分钟后电脑将自动关机。可在 Force 自动制造中取消。"


@dataclass(frozen=True)
class ShutdownPlan:
    allowed: bool
    target: datetime | None = None
    delay_seconds: int | None = None
    reason: str = ""


@dataclass(frozen=True)
class CommandResult:
    ok: bool
    message: str = ""


@dataclass(frozen=True)
class ShutdownSnapshot:
    state: str
    target: datetime | None = None
    round_id: object = None
    closed: bool = False


@dataclass(frozen=True)
class FinishResult:
    handled: bool
    scheduled: bool
    state: str
    target: datetime | None = None
    message: str = ""


def plan_shutdown(now, *, grace_seconds=GRACE_SECONDS,
                  min_notice_seconds=MIN_NOTICE_SECONDS):
    """按“当前时刻 + 冗余”算出系统关机目标。

    `now` 是最后一项关机条件满足（批次完成）的时刻；默认加 5 分钟。
    冗余异常时退回最短提示时间，仍超出 Windows 定时范围则拒绝。
    """

    try:
        delay = max(int(min_notice_seconds), int(math.ceil(float(grace_seconds))))
    except (TypeError, ValueError, OverflowError):
        return ShutdownPlan(False, reason="关机冗余时间无效")
    if delay > MAX_DELAY_SECONDS:
        return ShutdownPlan(False, reason="关机时间超出 Windows 定时范围")
    return ShutdownPlan(
        True,
        target=now + timedelta(seconds=delay),
        delay_seconds=delay,
        reason="",
    )


class WindowsShutdownBackend:
    """调用 Windows 自带 shutdown.exe；只把退出码 0 视为系统已接受。"""

    def __init__(self, runner=None, executable=None, platform_name=None):
        self._runner = runner
        self._platform_name = os.name if platform_name is None else platform_name
        if executable:
            self._exe = executable
        else:
            root = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows"
            self._exe = os.path.join(root, "System32", "shutdown.exe")

    def _run(self, args):
        if self._platform_name != "nt":
            return -1, "仅支持 Windows 定时关机"
        runner = self._runner or subprocess.run
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            completed = runner(args, capture_output=True, timeout=15, creationflags=flags)
        except subprocess.TimeoutExpired:
            return -1, "关机命令调用超时；系统状态未知，请检查 Windows 是否已计划关机"
        except OSError as exc:
            return -1, f"无法调用系统关机命令: {exc}"
        except Exception as exc:  # 防止异常穿过状态机，导致界面状态未收尾
            return -1, f"系统关机命令执行失败: {exc}"

        code = getattr(completed, "returncode", -1)
        raw = getattr(completed, "stderr", b"") or getattr(completed, "stdout", b"") or b""
        if isinstance(raw, bytes):
            try:
                raw = raw.decode("mbcs", errors="replace")
            except LookupError:
                raw = raw.decode("utf-8", errors="replace")
        detail = " ".join(str(raw).split())
        if code != 0:
            return code, detail or f"shutdown.exe 退出码 {code}"
        return 0, detail

    def schedule(self, delay_seconds, comment=SHUTDOWN_COMMENT):
        args = [
            self._exe, "/s", "/t", str(int(delay_seconds)), "/f",
            "/d", "p:0:0", "/c", comment,
        ]
        code, detail = self._run(args)
        if code == 0:
            return CommandResult(True, detail or "Windows 已接受关机计划")
        return CommandResult(False, detail)

    def cancel(self):
        code, detail = self._run([self._exe, "/a"])
        if code == 0:
            return CommandResult(True, detail or "Windows 已取消关机计划")
        return CommandResult(False, detail or "Windows 未取消关机计划")


class ShutdownController:
    """一次性预约状态机。

    状态：idle → armed（等待本轮关机批次开始）→ bound（绑定到这一批）
    → scheduling → scheduled；任何提交失败或未满足条件都会清回 idle。
    `round_id` 是调用方给的“关机批次”标识；本控制器不关心批内有哪些工作。
    """

    IDLE = "idle"
    ARMED = "armed"
    BOUND = "bound"
    SCHEDULING = "scheduling"
    SCHEDULED = "scheduled"

    def __init__(self, backend=None, clock=None, *,
                 grace_seconds=GRACE_SECONDS,
                 min_notice_seconds=MIN_NOTICE_SECONDS,
                 comment=SHUTDOWN_COMMENT):
        self._backend = backend or WindowsShutdownBackend()
        self._clock = clock or datetime.now
        self._grace = grace_seconds
        self._min_notice = min_notice_seconds
        self._comment = comment
        self._state_lock = threading.RLock()
        # 串行化会改变 Windows 计划的系统调用；状态读取不等待这些调用。
        self._op_lock = threading.RLock()
        self._state = self.IDLE
        self._round_id = None
        self._target = None
        self._closed = False

    def snapshot(self):
        with self._state_lock:
            return ShutdownSnapshot(
                state=self._state, target=self._target,
                round_id=self._round_id, closed=self._closed)

    def arm_next_round(self):
        with self._state_lock:
            if self._closed or self._state != self.IDLE:
                return False
            self._state = self.ARMED
            self._round_id = None
            self._target = None
            return True

    def cancel_reservation(self):
        """撤销尚未交给 Windows 的意图；不能撤销已建立的系统计划。"""
        with self._state_lock:
            if self._state not in (self.ARMED, self.BOUND):
                return False
            self._state = self.IDLE
            self._round_id = None
            self._target = None
            return True

    def begin_round(self, round_id):
        """绑定一轮；一轮已在运行时才勾选不会追溯绑定该轮。"""
        with self._state_lock:
            if self._closed or self._state != self.ARMED:
                return False
            self._state = self.BOUND
            self._round_id = round_id
            self._target = None
            return True

    def is_bound(self, round_id):
        with self._state_lock:
            return self._state == self.BOUND and self._round_id == round_id

    def finish_round(self, round_id, *, success=True, reason=""):
        """终结绑定的关机批次并预约关机；自动重试时不能调用。

        `success=False`（账号失败/异常/被停止/补货失败）时不关机。成功时
        只按“此刻 + `grace_seconds`”预约；调用时机由关机批次状态机决定。
        """
        with self._op_lock:
            with self._state_lock:
                if (self._closed or self._state != self.BOUND
                        or self._round_id != round_id):
                    return FinishResult(False, False, self._state)
                self._round_id = None
                if not success:
                    self._state = self.IDLE
                    return FinishResult(
                        True, False, self._state,
                        message=reason or "本轮制造存在失败、停止或异常")
                result = plan_shutdown(
                    self._clock(), grace_seconds=self._grace,
                    min_notice_seconds=self._min_notice)
                if not result.allowed:
                    self._state = self.IDLE
                    return FinishResult(True, False, self._state, message=result.reason)
                self._target = result.target
                self._state = self.SCHEDULING
                delay = result.delay_seconds
                target = result.target

            command = self._backend.schedule(delay, self._comment)
            with self._state_lock:
                if command.ok:
                    self._state = self.SCHEDULED
                    self._target = target
                    return FinishResult(
                        True, True, self._state, target=target,
                        message=command.message or "Windows 已接受关机计划")
                self._state = self.IDLE
                self._target = None
                return FinishResult(
                    True, False, self._state,
                    message=f"Windows 未接受关机计划：{command.message or '未知错误'}")

    def cancel_shutdown(self):
        """仅撤销本控制器成功建立的计划。失败时保持 scheduled。"""
        with self._op_lock:
            with self._state_lock:
                if self._state != self.SCHEDULED:
                    return CommandResult(False, "当前没有本程序建立的可取消关机计划")
            result = self._backend.cancel()
            if result.ok:
                with self._state_lock:
                    if self._state == self.SCHEDULED:
                        self._state = self.IDLE
                        self._target = None
                        self._round_id = None
            return result

    def close(self):
        """程序关闭：清除未提交的预约；已建立的系统计划保留。"""
        with self._op_lock:
            with self._state_lock:
                self._closed = True
                if self._state in (self.ARMED, self.BOUND):
                    self._state = self.IDLE
                    self._round_id = None
                    self._target = None
