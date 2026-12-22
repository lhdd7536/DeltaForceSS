"""账号面板完成时间解析测试（纯逻辑，不需要 Tk 窗口）"""
from types import SimpleNamespace

import pytest

from gui import account_panel as ap
from gui.account_panel import parse_end_time


@pytest.mark.parametrize('raw,expected', [
    ('', ''),            # 空 -> 未设置
    ('   ', ''),
    ('—', ''),           # 制造后"无需制造"的占位符
    ('-', ''),
    ('08:30', '08:30'),
    ('8:5', '08:05'),    # 自动补零
    ('8：30', '08:30'),   # 全角冒号
    ('00:00', '00:00'),
    ('23:59', '23:59'),
])
def test_parse_end_time_ok(raw, expected):
    assert parse_end_time(raw) == (expected, None)


@pytest.mark.parametrize('raw', ['24:00', '12:60', 'abc', '12', '12:345', '1:2:3', '：'])
def test_parse_end_time_invalid(raw):
    value, err = parse_end_time(raw)
    assert value is None
    assert err


def _make_login_panel(monkeypatch, events, state_plan=('lobby',)):
    """为 _login_and_navigate 构造假的窗口/锚点环境，避免真实截屏和输入。"""
    monkeypatch.setattr(ap, 'jitter_sleep', lambda seconds: None)

    def fake_snapshot(label, **kwargs):
        events.append(('capture', label, kwargs))
        return None

    monkeypatch.setattr(ap.debug_capture, 'snapshot', fake_snapshot)

    def record(name, result=True):
        def action(*args, **kwargs):
            events.append(('action', name, args))
            return result
        return action

    fake_switcher = SimpleNamespace(
        GAME_CLASS='UnrealWindow', GAME_TITLE='三角洲行动  ',
        click_account_management=record('click_account_management'),
        click_account=record('click_account'),
        scroll_then_click=record('scroll_then_click'),
        click_login=record('click_login'),
        click_game_app=record('click_game_app'),
        click_launch_btn=record('click_launch_btn'),
        find_window=record('find_window', 123),
        bring_to_foreground=record('bring_to_foreground'),
        click_game_mode=record('click_game_mode'),
        press_space=record('press_space'),
        press_space_x3=record('press_space_x3'),
        press_tab=record('press_tab'),
        click_dash_entry=record('click_dash_entry'),
    )
    monkeypatch.setattr(ap, 'wegame_switcher', fake_switcher)
    # 假的 find_window 返回 123；置前/状态/菜单锚点都要求它在前台。
    monkeypatch.setattr(ap.win32gui, 'GetForegroundWindow', lambda: 123)
    monkeypatch.setattr(ap.win32gui, 'IsWindowVisible', lambda hwnd: True)
    monkeypatch.setattr(ap.win32gui, 'GetWindowText', lambda hwnd: '')
    monkeypatch.setattr(ap.win32process, 'GetWindowThreadProcessId', lambda hwnd: (0, 0))
    monkeypatch.setattr(ap.psutil, 'Process',
                        lambda pid: SimpleNamespace(name=lambda: 'explorer.exe'))

    panel = object.__new__(ap.AccountPanel)
    panel._user_stop = False
    panel._wait_check = lambda seconds: (events.append(('wait', seconds)), False)[1]

    anchor_module = ap.anchors

    def ok(name, bbox=None, center=None, score=1.0):
        return anchor_module.AnchorResult(name, True, score, f'{name} 命中', bbox, center)

    monkeypatch.setattr(anchor_module, 'check_login_button',
                        lambda: ok('login_button', (859, 687, 202, 36), (960, 705)))
    monkeypatch.setattr(anchor_module, 'check_account_list_open',
                        lambda: ok('account_list_open', (852, 607, 216, 105)))
    monkeypatch.setattr(anchor_module, 'check_login_ready',
                        lambda: ok('login_ready', (859, 687, 202, 36), (960, 705)))
    monkeypatch.setattr(anchor_module, 'check_game_app_tile',
                        lambda: ok('game_app_tile', (171, 332, 166, 57), (254, 360)))
    monkeypatch.setattr(
        anchor_module, 'detect_launch_button_state',
        lambda *args, **kwargs: anchor_module.LaunchButtonStateResult(
            'launch', 'fake: 启动按钮模板命中', (1409, 893, 260, 50), (1539, 918),
            '启动', 100.0))
    monkeypatch.setattr(anchor_module, 'check_mode_label',
                        lambda **kwargs: ok('mode_label', (175, 978, 86, 29), (218, 992), score=100.0))
    monkeypatch.setattr(anchor_module, 'check_topnav_teqinchu',
                        lambda: ok('topnav_teqinchu', (800, 34, 90, 45), (845, 56)))

    state_plan = list(state_plan)
    state_calls = []

    def fake_game_state():
        index = len(state_calls)
        state_calls.append(1)
        state = state_plan[min(index, len(state_plan) - 1)]
        if state == 'lobby':
            return anchor_module.GameStateResult('lobby', 1.0, 0.2, 'fake: lobby')
        if state == 'popup':
            return anchor_module.GameStateResult('popup', 0.1, 1.0, 'fake: popup')
        return anchor_module.GameStateResult('unknown', 0.1, 0.1, 'fake: unknown')

    monkeypatch.setattr(anchor_module, 'detect_game_state', fake_game_state)

    account = {'name': '测试账号', 'click_pos': [400, 300], 'scroll_before_click': 0}
    wg_cfg = {
        'switch_account_btn_pos': [10, 10], 'login_btn_pos': [20, 20],
        'game_app_pos': [30, 30], 'launch_btn_pos': [40, 40],
        'mode_btn_pos': [999, 999], 'dash_entry_pos': [60, 60],
        'wait_game_launch': 2,
    }
    return panel, account, wg_cfg


@pytest.mark.parametrize('skip_step9', [False, True])
def test_login_capture_checkpoints_before_actions(monkeypatch, skip_step9):
    """登录链只抓关键点：8 个“动作前”点，且都在对应动作之前；不抓制造/补货内部。"""
    events = []
    panel, account, wg_cfg = _make_login_panel(monkeypatch, events, state_plan=('lobby',))
    assert panel._login_and_navigate(account, wg_cfg, skip_step9=skip_step9) is True

    expected_labels = [
        'login_00_start',
        'login_02_before_click_account',
        'login_03_before_click_login',
        'login_04_before_click_app',
        'login_05_before_click_launch',
        'login_06_before_click_mode',
        'login_07_before_tab',
        'login_08_before_step9',
    ]
    captures = [e for e in events if e[0] == 'capture']
    assert [e[1] for e in captures] == expected_labels
    for event in captures:
        assert event[2]['phase'] == 'before'
        assert event[2]['extra'] == {'account': '测试账号', 'skip_step9': skip_step9}

    expected_actions = [
        'click_account_management', 'click_account', 'click_login',
        'click_game_app', 'click_launch_btn', 'find_window',
        'click_game_mode', 'press_tab',
    ]
    if not skip_step9:
        expected_actions.append('click_dash_entry')
    assert [e[1] for e in events if e[0] == 'action'] == expected_actions

    expected_next = {
        'login_00_start': 'click_account_management',
        'login_02_before_click_account': 'click_account',
        'login_03_before_click_login': 'click_login',
        'login_04_before_click_app': 'click_game_app',
        'login_05_before_click_launch': 'click_launch_btn',
        'login_06_before_click_mode': 'click_game_mode',
        'login_07_before_tab': 'press_tab',
        'login_08_before_step9': None if skip_step9 else 'click_dash_entry',
    }
    for index, event in enumerate(events):
        if event[0] != 'capture':
            continue
        following = next((e[1] for e in events[index + 1:] if e[0] == 'action'), None)
        assert following == expected_next[event[1]]

    # 步骤6 的点击必须用 OCR 返回的动态中心，而不是旧的固定 mode_btn_pos。
    mode_calls = [e[2] for e in events if e[0] == 'action' and e[1] == 'click_game_mode']
    assert mode_calls == [((218, 992),)]


def test_login_popup_state_pressed_space_once_then_lobby(monkeypatch, capsys):
    """login_07 的弹窗状态：先按一次空格，等大厅确认后再 Tab。"""
    events = []
    panel, account, wg_cfg = _make_login_panel(
        monkeypatch, events, state_plan=('popup', 'lobby'))
    assert panel._login_and_navigate(account, wg_cfg) is True
    actions = [e[1] for e in events if e[0] == 'action']
    assert actions.count('press_space') == 1
    assert 'press_space_x3' not in actions
    assert actions.index('press_space') < actions.index('press_tab')
    labels = [e[1] for e in events if e[0] == 'capture']
    assert 'login_07_before_tab' in labels
    out = capsys.readouterr().out
    assert '检测到活动弹窗' in out
    assert '大厅已就绪' in out


def test_wait_for_anchor_timeout_returns_none_and_captures(monkeypatch, capsys):
    """锚点超时要返回 None、打印分数并调用 timeout 调试捕获。"""
    panel = object.__new__(ap.AccountPanel)
    panel._user_stop = False
    clock = [0.0]
    monkeypatch.setattr(ap.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(ap, 'jitter_sleep',
                        lambda seconds: clock.__setitem__(0, clock[0] + 1.0))
    snapshots = []
    monkeypatch.setattr(ap.debug_capture, 'snapshot',
                        lambda label, **kwargs: snapshots.append((label, kwargs)))
    calls = []

    def check():
        calls.append(1)
        return ap.anchors.AnchorResult('test_anchor', False, 0.123, 'score=0.123 < 0.88')

    assert panel._wait_for_anchor('测试账号', '测试锚点', 1.0, check) is None
    assert len(calls) == 2
    assert snapshots and snapshots[0][0] == 'anchor_timeout'
    assert snapshots[0][1]['phase'] == 'timeout'
    out = capsys.readouterr().out
    assert '超时「测试锚点」' in out
    assert 'score=0.123' in out


def test_game_state_check_is_skipped_when_game_is_not_foreground(monkeypatch):
    """前台不是游戏窗口时不能做大厅/弹窗判定，更不能据此发送空格或 Tab。"""
    panel = object.__new__(ap.AccountPanel)
    panel._game_is_foreground = lambda hwnd: False
    panel._foreground_description = lambda: 'WeGame (browser.exe)'
    called = []
    monkeypatch.setattr(ap.anchors, 'detect_game_state',
                        lambda: called.append(1))
    state = panel._detect_game_state_for(123)
    assert state.state == 'unknown'
    assert '前台不是游戏窗口' in state.detail
    assert called == []


def test_foreground_stolen_during_ocr_discards_click_and_retries(monkeypatch, capsys):
    """OCR 完成后若前台已被切走，本次命中必须作废、重新置前并重新 OCR，不能点击。"""
    events = []
    panel, account, wg_cfg = _make_login_panel(monkeypatch, events, state_plan=('lobby',))
    focus = {'hwnd': 123}
    monkeypatch.setattr(ap.win32gui, 'GetForegroundWindow', lambda: focus['hwnd'])

    def fake_bring(hwnd):
        focus['hwnd'] = hwnd
        return True

    monkeypatch.setattr(ap.wegame_switcher, 'bring_to_foreground', fake_bring)
    calls = {'n': 0}

    def flaky_mode(**kwargs):
        calls['n'] += 1
        if calls['n'] == 1:
            # 模拟 OCR 耗时期间 WeGame 把前台抢走
            focus['hwnd'] = 999
        return ap.anchors.AnchorResult(
            'mode_label', True, 100.0, 'OCR 假命中', (175, 977, 86, 28), (218, 991))

    monkeypatch.setattr(ap.anchors, 'check_mode_label', flaky_mode)
    assert panel._login_and_navigate(account, wg_cfg) is True
    # 第一轮 OCR 命中被作废，没有产生点击；重新置前后第二轮只点击一次。
    mode_calls = [e[2] for e in events if e[0] == 'action' and e[1] == 'click_game_mode']
    assert mode_calls == [((218, 991),)]
    assert calls['n'] == 2
    out = capsys.readouterr().out
    assert 'OCR 完成后前台已切换' in out
    assert '尝试重新置前' in out


def test_login_no_longer_sleeps_out_launch_quota_and_waits_for_window_visible(
        monkeypatch, capsys):
    """找到窗口后不再等满 wait_game_launch；只以 1s 轮询等待窗口可见并立刻做 OCR 锚点。"""
    events = []
    panel, account, wg_cfg = _make_login_panel(monkeypatch, events, state_plan=('lobby',))
    wg_cfg['wait_game_launch'] = 83
    sleeps = []
    monkeypatch.setattr(ap, 'jitter_sleep', lambda seconds: sleeps.append(seconds))
    visibility = {'n': 0}

    def fake_visible(hwnd):
        visibility['n'] += 1
        return visibility['n'] >= 4

    monkeypatch.setattr(ap.win32gui, 'IsWindowVisible', fake_visible)

    assert panel._login_and_navigate(account, wg_cfg) is True
    # 旧实现会调用 _wait_check(剩余秒数) 等满 83s；新实现不再有这种等待。
    assert not any(e[0] == 'wait' for e in events)
    assert sleeps.count(1.0) >= 2
    assert visibility['n'] >= 4
    out = capsys.readouterr().out
    assert '等待游戏加载（最长 83 秒）' in out
    assert '游戏窗口已可见' in out


def test_anchor_timeouts_are_fixed_and_ignore_legacy_wait_keys(monkeypatch):
    """旧 wait_before_app / wait_before_space 不再影响锚点超时，超时来自代码内常量。"""
    events = []
    panel, account, wg_cfg = _make_login_panel(monkeypatch, events, state_plan=('lobby',))
    wg_cfg['wait_before_app'] = 1
    wg_cfg['wait_before_space'] = 999

    seen = []
    real_wait = panel._wait_for_anchor

    def record_wait(name, label, timeout, check, interval=0.5):
        seen.append((label, timeout))
        return real_wait(name, label, timeout, check, interval=interval)

    panel._wait_for_anchor = record_wait

    real_ensure = panel._ensure_game_foreground

    def record_ensure(name, hwnd, timeout):
        seen.append(('ensure_game_foreground', timeout))
        return real_ensure(name, hwnd, timeout)

    panel._ensure_game_foreground = record_ensure

    real_lobby = panel._wait_for_game_lobby

    def record_lobby(name, timeout, hwnd=None, max_popup_presses=3):
        seen.append(('wait_for_game_lobby', timeout))
        return real_lobby(name, timeout, hwnd=hwnd,
                          max_popup_presses=max_popup_presses)

    panel._wait_for_game_lobby = record_lobby

    assert panel._login_and_navigate(account, wg_cfg) is True
    assert ('WeGame 登录按钮', ap.WEGAME_ANCHOR_TIMEOUT) in seen
    assert ('WeGame 三角洲行动入口', ap.WEGAME_ANCHOR_TIMEOUT) in seen
    assert ('ensure_game_foreground', ap.GAME_ANCHOR_TIMEOUT) in seen
    assert ('wait_for_game_lobby', ap.GAME_ANCHOR_TIMEOUT) in seen
    assert ('主菜单顶部“特勤处”标签', ap.MENU_ANCHOR_TIMEOUT) in seen


def test_wait_for_anchor_accepts_custom_poll_interval(monkeypatch):
    """冷却等待要使用调用方给的 interval（模式标签就绪轮询用 1s）。"""
    panel = object.__new__(ap.AccountPanel)
    panel._user_stop = False
    sleeps = []
    monkeypatch.setattr(ap.time, 'monotonic', lambda: 0.0)
    monkeypatch.setattr(ap, 'jitter_sleep', lambda seconds: sleeps.append(seconds))
    calls = iter([
        ap.anchors.AnchorResult('test_anchor', False, 0.1, '未命中'),
        ap.anchors.AnchorResult('test_anchor', True, 1.0, '命中'),
    ])

    result = panel._wait_for_anchor(
        '测试账号', '测试锚点', 5.0, lambda: next(calls), interval=1.0)

    assert result is not None and result.ok
    assert sleeps == [1.0]


def test_mode_polling_uses_quiet_ocr_output(monkeypatch, capsys):
    """模式标签加载轮询不打印每轮 OCR 明细，只保留命中/节流后的未命中日志。"""
    events = []
    panel, account, wg_cfg = _make_login_panel(monkeypatch, events, state_plan=('lobby',))
    seen = []

    def fake_mode_check(**kwargs):
        seen.append(kwargs)
        return ap.anchors.AnchorResult('mode_label', True, 100.0, 'OCR 命中',
                                       (175, 978, 86, 29), (218, 992))

    monkeypatch.setattr(ap.anchors, 'check_mode_label', fake_mode_check)
    assert panel._login_and_navigate(account, wg_cfg) is True
    assert seen and all(kw.get('verbose') is False for kw in seen)
    out = capsys.readouterr().out
    assert '命中「烽火地带 OCR 标签' in out
    assert '[锚点OCR]' not in out


def test_wait_for_anchor_throttles_miss_logs_to_10_seconds(monkeypatch, capsys):
    panel = object.__new__(ap.AccountPanel)
    panel._user_stop = False
    clock = [0.0]
    monkeypatch.setattr(ap.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(ap, 'jitter_sleep',
                        lambda seconds: clock.__setitem__(0, clock[0] + 1.0))
    monkeypatch.setattr(ap.debug_capture, 'snapshot', lambda *a, **k: None)

    def always_miss():
        return ap.anchors.AnchorResult('test_anchor', False, 0.1, '未命中原因')

    assert panel._wait_for_anchor('测试账号', '测试锚点', 30.0, always_miss) is None
    out = capsys.readouterr().out
    # 30s 内只在 0s、10s、20s 打了未命中日志（旧逻辑每 2s 一条，约 15 条）。
    assert out.count('未命中（已等') == 3
    assert '超时「测试锚点」' in out


def test_switch_account_click_retried_when_first_click_only_activates_main_window(
        monkeypatch, capsys):
    """点击前前台是同 PID 的 no_active_wnd 时，首击只激活主窗口，应确认后补点一次。"""
    events = []
    panel, account, wg_cfg = _make_login_panel(monkeypatch, events, state_plan=('lobby',))
    main_hwnd, dialog_hwnd = 777, 456
    focus = {'hwnd': dialog_hwnd}
    monkeypatch.setattr(ap.win32gui, 'GetForegroundWindow', lambda: focus['hwnd'])

    clicks = {'n': 0}
    original_click_switch = ap.wegame_switcher.click_account_management

    def click_switch(pos):
        original_click_switch(pos)
        clicks['n'] += 1
        # 模拟日志中的情形：第一次点击只把 no_active_wnd 切回 WeGame 主窗口
        focus['hwnd'] = main_hwnd
        return True

    monkeypatch.setattr(ap.wegame_switcher, 'click_account_management', click_switch)

    def fake_open():
        if clicks['n'] >= 2:
            return ap.anchors.AnchorResult('account_list_open', True, 0.91, '面板已展开')
        return ap.anchors.AnchorResult(
            'account_list_open', False, 0.2,
            '暗像素占比=0.665；登录按钮 score=0.999')

    monkeypatch.setattr(ap.anchors, 'check_account_list_open', fake_open)

    # 进入游戏阶段后，前台切到 _make_login_panel 的假游戏窗口 123。
    original_click_launch = ap.wegame_switcher.click_launch_btn

    def click_launch(pos):
        result = original_click_launch(pos)
        focus['hwnd'] = 123
        return result

    monkeypatch.setattr(ap.wegame_switcher, 'click_launch_btn', click_launch)

    assert panel._login_and_navigate(account, wg_cfg, wegame_hwnd=main_hwnd) is True
    assert clicks['n'] == 2
    out = capsys.readouterr().out
    assert '步骤1 点击前 WeGame 主窗口不在前台' in out
    assert '补点一次切换账号' in out


def test_switch_account_no_extra_click_when_first_click_opens_panel(monkeypatch):
    """点击前主窗口不在前台，但第一下已经展开面板：不能再补点把面板点关。"""
    panel = object.__new__(ap.AccountPanel)
    panel._user_stop = False
    focus = {'hwnd': 456}
    monkeypatch.setattr(ap.win32gui, 'GetForegroundWindow', lambda: focus['hwnd'])
    monkeypatch.setattr(ap, 'jitter_sleep', lambda seconds: None)
    clicks = []

    def click_switch(pos):
        clicks.append(pos)
        focus['hwnd'] = 777
        return True

    monkeypatch.setattr(ap.wegame_switcher, 'click_account_management', click_switch)
    monkeypatch.setattr(
        ap.anchors, 'check_account_list_open',
        lambda: ap.anchors.AnchorResult('account_list_open', True, 0.91, '面板已展开'))
    panel._wait_for_anchor = (
        lambda *args, **kwargs:
        ap.anchors.AnchorResult('account_list_open', True, 0.91, '面板已展开'))

    assert panel._click_switch_account_and_wait_panel(
        '测试账号', [1043, 576], 777, 15.0) is True
    assert clicks == [[1043, 576]]


def test_switch_account_no_extra_click_when_foreground_unchanged(monkeypatch):
    """点击前主窗口就在前台，等待超时按原逻辑失败，不把普通失败当成窗口激活。"""
    panel = object.__new__(ap.AccountPanel)
    panel._user_stop = False
    monkeypatch.setattr(ap.win32gui, 'GetForegroundWindow', lambda: 777)
    monkeypatch.setattr(ap, 'jitter_sleep', lambda seconds: None)
    clicks = []
    monkeypatch.setattr(
        ap.wegame_switcher, 'click_account_management',
        lambda pos: clicks.append(pos) or True)
    panel._wait_for_anchor = lambda *args, **kwargs: None

    assert panel._click_switch_account_and_wait_panel(
        '测试账号', [1043, 576], 777, 15.0) is False
    assert clicks == [[1043, 576]]


def _launch_state_result(state, detail='fake'):
    label = {'launch': '启动', 'update': '更新'}.get(state, '')
    score = 100.0 if state != 'unknown' else 0.0
    return ap.anchors.LaunchButtonStateResult(
        state, detail, (1409, 893, 260, 50), (1539, 918), label, score)


def test_login_update_button_clicked_once_then_launch_after_update_ready(monkeypatch, capsys):
    """按钮为“更新”时：点一次开始更新，等待期间不重复点，恢复“启动”后再点启动。"""
    events = []
    panel, account, wg_cfg = _make_login_panel(monkeypatch, events, state_plan=('lobby',))
    wg_cfg['wait_game_update'] = 3600
    states = iter([
        _launch_state_result('update', 'OCR 按钮文字“更新”'),
        _launch_state_result('update', 'OCR 按钮文字“更新”'),   # 点击后仍显示更新：只等待
        _launch_state_result('launch', 'OCR 按钮文字“启动”'),
    ])
    probe_states = []

    def fake_probe(*args, **kwargs):
        result = next(states)
        probe_states.append(result.state)
        return result

    monkeypatch.setattr(ap.anchors, 'detect_launch_button_state', fake_probe)
    clicks = {'n': 0}

    def fake_find_window(cls, title):
        events.append(('action', 'find_window', (cls, title)))
        # 更新期间没有游戏窗口；第二次点击“启动”之后才出现。
        return 123 if clicks['n'] >= 2 else None

    monkeypatch.setattr(ap.wegame_switcher, 'find_window', fake_find_window)
    original_click = ap.wegame_switcher.click_launch_btn

    def click_launch(pos):
        clicks['n'] += 1
        return original_click(pos)

    monkeypatch.setattr(ap.wegame_switcher, 'click_launch_btn', click_launch)

    assert panel._login_and_navigate(account, wg_cfg) is True
    assert clicks['n'] == 2
    assert probe_states == ['update', 'update', 'launch']
    click_indexes = [i for i, e in enumerate(events)
                     if e[0] == 'action' and e[1] == 'click_launch_btn']
    assert len(click_indexes) == 2
    assert events[click_indexes[0] - 1][0:2] == ('capture', 'login_05_before_click_update')
    assert events[click_indexes[1] - 1][0:2] == ('capture', 'login_05_before_click_launch')
    out = capsys.readouterr().out
    assert '检测到“更新”按钮' in out
    assert '按钮已恢复“启动”' in out
    assert '更新完成，点击启动' in out


def test_update_game_auto_launch_skips_second_click(monkeypatch, capsys):
    """更新完成后游戏自行启动：不再点击 WeGame 的“启动”，直接进入加载等待。"""
    events = []
    panel, account, wg_cfg = _make_login_panel(monkeypatch, events, state_plan=('lobby',))
    wg_cfg['wait_game_update'] = 3600
    probe_calls = {'n': 0}

    def fake_probe(*args, **kwargs):
        probe_calls['n'] += 1
        if probe_calls['n'] == 1:
            return _launch_state_result('update', 'OCR 按钮文字“更新”')
        return _launch_state_result('unknown', 'OCR 按钮文字“更新中”')

    monkeypatch.setattr(ap.anchors, 'detect_launch_button_state', fake_probe)
    find_calls = {'n': 0}

    def fake_find_window(cls, title):
        find_calls['n'] += 1
        events.append(('action', 'find_window', (cls, title)))
        return 123 if find_calls['n'] >= 2 else None

    monkeypatch.setattr(ap.wegame_switcher, 'find_window', fake_find_window)

    assert panel._login_and_navigate(account, wg_cfg) is True
    launch_clicks = [e for e in events
                     if e[0] == 'action' and e[1] == 'click_launch_btn']
    assert len(launch_clicks) == 1  # 只有点击“更新”那一次
    labels = [e[1] for e in events if e[0] == 'capture']
    assert 'login_05_before_click_update' in labels
    assert 'login_05_before_click_launch' not in labels
    out = capsys.readouterr().out
    assert '视为更新完成并自动启动' in out
    assert '跳过等待窗口出现' in out


def test_update_wait_stops_when_user_stops(monkeypatch, capsys):
    """等待更新期间按停止：返回 False、不再点击，也不当作超时失败。"""
    events = []
    panel, account, wg_cfg = _make_login_panel(monkeypatch, events, state_plan=('lobby',))
    wg_cfg['wait_game_update'] = 3600
    monkeypatch.setattr(ap.wegame_switcher, 'find_window', lambda *args: None)
    probe_calls = {'n': 0}

    def fake_probe(*args, **kwargs):
        probe_calls['n'] += 1
        if probe_calls['n'] == 1:
            return _launch_state_result('update', 'OCR 按钮文字“更新”')
        panel._user_stop = True
        return _launch_state_result('unknown', 'OCR 按钮文字“更新中”')

    monkeypatch.setattr(ap.anchors, 'detect_launch_button_state', fake_probe)
    assert panel._login_and_navigate(account, wg_cfg) is False
    assert probe_calls['n'] == 2
    launch_clicks = [e for e in events
                     if e[0] == 'action' and e[1] == 'click_launch_btn']
    assert len(launch_clicks) == 1
    assert not any(e[0] == 'capture' and e[1] == 'anchor_timeout' for e in events)
    assert '用户停止，放弃等待游戏更新' in capsys.readouterr().out


def test_wait_for_game_update_times_out_and_snapshots(monkeypatch, capsys):
    panel = object.__new__(ap.AccountPanel)
    panel._user_stop = False
    clock = [0.0]
    monkeypatch.setattr(ap.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(ap, 'jitter_sleep',
                        lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    monkeypatch.setattr(ap.wegame_switcher, 'find_window', lambda *args: None)
    monkeypatch.setattr(
        ap.anchors, 'detect_launch_button_state',
        lambda *args, **kwargs: _launch_state_result('unknown', 'OCR 按钮文字“更新中”'))
    snapshots = []
    monkeypatch.setattr(ap.debug_capture, 'snapshot',
                        lambda label, **kwargs: snapshots.append((label, kwargs)))

    assert panel._wait_for_game_update_ready('测试账号', 10) is None
    assert snapshots and snapshots[0][0] == 'anchor_timeout'
    assert snapshots[0][1]['phase'] == 'timeout'
    assert snapshots[0][1]['extra']['anchor'] == 'game_update'
    out = capsys.readouterr().out
    assert '等待游戏更新超时' in out
    assert '已点击更新' in out


@pytest.mark.parametrize('cfg,expected', [
    ({}, 3600),
    ({'wait_game_update': '120'}, 120),
    ({'wait_game_update': 'abc'}, 3600),
    ({'wait_game_update': None}, 3600),
    ({'wait_game_update': 0}, 3600),
    ({'wait_game_update': -5}, 3600),
])
def test_get_game_update_wait_seconds(cfg, expected):
    assert ap.AccountPanel._get_game_update_wait_seconds(cfg) == expected
