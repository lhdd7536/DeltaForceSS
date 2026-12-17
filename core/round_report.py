"""单轮制造的结构化结果，用于日志与诊断。

`estimated_end` 是给人看的分钟级时间，且历史逻辑只取部分部门。这里保留
“最终一次仪表盘检查看到了什么、本轮启动过哪些部门、制造步骤是否正常结束”，
供日志核对；自动关机只看本轮运行结束时间，不再依赖这些计时。

本模块不依赖截图/OCR，便于独立测试。
"""

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class ManufacturingReport:
    """一个账号执行一次单轮制造检测后的结果。"""

    status: str
    captured_at: datetime | None = None
    remaining: tuple[tuple[str, int], ...] = ()
    queued: tuple[tuple[str, bool], ...] = ()
    started: tuple[str, ...] = ()
    reason: str = ""

    @classmethod
    def ok(cls, captured_at, remaining=None, queued=None, started=None):
        return cls(
            status="ok",
            captured_at=captured_at,
            remaining=tuple((remaining or {}).items()),
            queued=tuple((queued or {}).items()),
            started=tuple(started or ()),
        )

    @classmethod
    def failed(cls, status, reason=""):
        return cls(status=status, reason=reason)

    @property
    def remaining_by_department(self):
        return dict(self.remaining)

    @property
    def queued_by_department(self):
        return dict(self.queued)

    @property
    def started_departments(self):
        """本轮实际启动过制造的部门（不含本轮之前就已在制造的长计时）。"""
        return frozenset(self.started)
