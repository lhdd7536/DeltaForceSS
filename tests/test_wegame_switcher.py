"""WeGame 窗口置前相关测试（不需要真实窗口）"""

from core import wegame_switcher as ws


def test_bring_to_foreground_require_exact_rejects_same_pid_other_window(monkeypatch):
    """同 PID 的其它窗口（如 no_active_wnd）只在默认模式算成功，WeGame 严格模式不算。"""
    monkeypatch.setattr(ws.win32gui, 'GetForegroundWindow', lambda: 222)
    monkeypatch.setattr(ws.win32process, 'GetWindowThreadProcessId', lambda hwnd: (0, 100))
    monkeypatch.setattr(ws, 'restore_window', lambda hwnd: None)
    monkeypatch.setattr(ws, 'jitter_sleep', lambda seconds: None)
    monkeypatch.setattr(ws, '_hide_cmd', lambda command: None)

    assert ws.bring_to_foreground(111) is True
    assert ws.bring_to_foreground(111, require_exact_hwnd=True) is False


def test_bring_to_foreground_require_exact_accepts_exact_hwnd(monkeypatch):
    monkeypatch.setattr(ws.win32gui, 'GetForegroundWindow', lambda: 111)
    monkeypatch.setattr(ws.win32process, 'GetWindowThreadProcessId', lambda hwnd: (0, 100))
    monkeypatch.setattr(ws, 'restore_window', lambda hwnd: None)
    monkeypatch.setattr(ws, 'jitter_sleep', lambda seconds: None)

    assert ws.bring_to_foreground(111, require_exact_hwnd=True) is True
