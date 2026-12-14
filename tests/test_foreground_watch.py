"""前台监听事件记录测试（不注册真实 WinEventHook、不依赖真实桌面）。"""
import json
from types import SimpleNamespace

from core import foreground_watch as fw


def _info(hwnd, pid=111, process='browser.exe', title='WeGame', **overrides):
    info = {
        'hwnd': hwnd,
        'exists': True,
        'pid': pid,
        'process': process,
        'class': 'CefTopWindow',
        'title': title,
        'visible': True,
        'iconic': False,
        'topmost': False,
    }
    info.update(overrides)
    return info


def _read_events(watcher):
    with open(watcher.path, encoding='utf-8') as f:
        return [json.loads(line) for line in f if line.strip()]


def test_window_info_of_zero_is_safe():
    info = fw._window_info(0)
    assert info['hwnd'] is None
    assert info['exists'] is False
    assert '<无窗口>' in fw._fmt_window(info)


def test_foreground_event_records_new_and_previous_window(tmp_path, monkeypatch, capsys):
    infos = {
        100: _info(100, 500, 'DeltaForceClient-Win64-Shipping.exe', '三角洲行动  '),
        200: _info(200, 21992, 'browser.exe', 'WeGame', **{'class': 'CefTopWindow'}),
    }
    monkeypatch.setattr(fw, '_window_info', lambda hwnd: infos[int(hwnd)])
    watcher = fw.ForegroundWatcher(str(tmp_path))
    watcher.set_game_hwnd(100)
    watcher._last_fg = fw._brief(infos[100])

    watcher._on_event(None, fw.EVENT_SYSTEM_FOREGROUND, 200, 0, 0, 0, 12345)
    watcher._on_event(None, fw.EVENT_SYSTEM_FOREGROUND, 100, 0, 0, 0, 12350)

    events = _read_events(watcher)
    assert [e['event'] for e in events] == ['FOREGROUND', 'FOREGROUND']
    first, second = events
    assert first['hwnd'] == 200
    assert first['pid'] == 21992
    assert first['process'] == 'browser.exe'
    assert first['title'] == 'WeGame'
    assert first['prev']['hwnd'] == 100
    assert first['is_game'] is False
    assert first['game_hwnd'] == 100
    assert first['game']['hwnd'] == 100
    assert first['game']['exists'] is True
    assert first['dwms_event_time'] == 12345
    assert second['hwnd'] == 100
    assert second['prev']['hwnd'] == 200
    assert second['is_game'] is True

    out = capsys.readouterr().out
    assert '[前台监听' in out
    assert 'FOREGROUND' in out
    assert 'pid=21992' in out
    assert 'prev=' in out


def test_show_hide_only_logs_wegame_or_game_windows(tmp_path, monkeypatch):
    infos = {
        100: _info(100, 500, 'DeltaForceClient-Win64-Shipping.exe', '三角洲行动  '),
        200: _info(200, 21992, 'browser.exe', 'WeGame'),
        300: _info(300, 888, 'explorer.exe', 'Program Manager'),
    }
    monkeypatch.setattr(fw, '_window_info', lambda hwnd: infos[int(hwnd)])
    monkeypatch.setattr(fw, '_user32', SimpleNamespace(GetAncestor=lambda hwnd, flag: hwnd))
    watcher = fw.ForegroundWatcher(str(tmp_path))
    watcher.set_game_hwnd(100)

    watcher._on_event(None, fw.EVENT_OBJECT_SHOW, 300, fw.OBJID_WINDOW, 0, 0, 0)
    watcher._on_event(None, fw.EVENT_OBJECT_SHOW, 200, fw.OBJID_WINDOW, 0, 0, 0)
    watcher._on_event(None, fw.EVENT_OBJECT_SHOW, 100, fw.OBJID_WINDOW, 0, 0, 0)
    # 子对象（非顶层窗口）的显示事件不记录
    watcher._on_event(None, fw.EVENT_OBJECT_SHOW, 200, 3, 0, 0, 0)

    events = _read_events(watcher)
    assert [(e['event'], e['hwnd']) for e in events] == [
        ('SHOW', 200), ('SHOW', 100),
    ]


def test_minimize_events_are_recorded(tmp_path, monkeypatch):
    infos = {100: _info(100, 500, 'DeltaForceClient-Win64-Shipping.exe', '三角洲行动  ')}
    monkeypatch.setattr(fw, '_window_info', lambda hwnd: infos[int(hwnd)])
    watcher = fw.ForegroundWatcher(str(tmp_path))
    watcher.set_game_hwnd(100)

    watcher._on_event(None, fw.EVENT_SYSTEM_MINIMIZESTART, 100, 0, 0, 0, 0)
    watcher._on_event(None, fw.EVENT_SYSTEM_MINIMIZEEND, 100, 0, 0, 0, 0)

    events = _read_events(watcher)
    assert [e['event'] for e in events] == ['MINIMIZE_START', 'MINIMIZE_END']
    assert all(e['is_game'] is True for e in events)
