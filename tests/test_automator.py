"""automator 的就绪轮询与页面检测行为（不截图、不 OCR）。"""
from datetime import datetime, timedelta
import threading

import pytest

from core import automator
from core import config_store as cs


def test_wait_dashboard_returns_true_on_first_hit(monkeypatch):
    calls = []
    monkeypatch.setattr(automator, 'is_main_page', lambda **kw: calls.append(kw) or True)
    monkeypatch.setattr(automator, '_interruptible_sleep', lambda s: pytest.fail('命中后不应休眠'))

    assert automator._wait_for_dashboard(8.0) is True
    assert len(calls) == 1
    assert calls[0]['attempts'] == 1
    assert calls[0]['save_fail_shots'] is False
    assert calls[0]['save_debug'] is False


def test_wait_dashboard_timeout_returns_false_without_saving_shots(monkeypatch):
    calls = []
    monkeypatch.setattr(automator, 'is_main_page', lambda **kw: calls.append(kw) or False)
    monkeypatch.setattr(automator, '_interruptible_sleep', lambda s: False)

    assert automator._wait_for_dashboard(timeout=0.01, interval=0.01) is False
    assert calls
    assert all(c['save_fail_shots'] is False for c in calls)
    assert all(c['attempts'] == 1 for c in calls)


def test_wait_dashboard_returns_none_when_stopped(monkeypatch):
    stop = threading.Event()
    stop.set()
    monkeypatch.setattr(cs, '_global_stop_event', stop)
    monkeypatch.setattr(automator, 'is_main_page', lambda **kw: pytest.fail('停止后不应再探测'))

    assert automator._wait_for_dashboard(1.0) is None


def test_department_status_free_uses_single_ocr(monkeypatch):
    calls = []

    def fake_ocr(_img):
        calls.append(_img)
        return True, '空闲中'

    monkeypatch.setattr(automator, 'OCR_is_free_with_text', fake_ocr)
    monkeypatch.setattr(automator, 'cropImage', lambda _img, _region: 'crop')
    coords = {
        'free': (0, 0), 'free_size': (10, 10),
        'timmer': (0, 0), 'timmer_size': (10, 10),
    }

    assert automator.department_status('dash', coords, 'tech') == -2
    assert len(calls) == 1


def test_cycle_report_keeps_department_names_time_and_queue(monkeypatch):
    monkeypatch.setattr(cs, '_global_stop_event', None)
    captured = datetime(2026, 12, 17, 23, 0)
    report = automator._build_cycle_report(
        {'tech': 30, 'work': -2}, {'tech': ['物品', 1], 'work': None},
        ['tech', 'work'], captured, {'tech'})
    assert report.status == 'ok'
    assert report.captured_at == captured
    assert report.remaining_by_department == {'tech': 30, 'work': -2}
    assert report.queued_by_department == {'tech': True, 'work': False}
    assert report.started_departments == frozenset({'tech'})


def test_cycle_report_distinguishes_stop_empty_and_partial_results(monkeypatch):
    stop = threading.Event()
    monkeypatch.setattr(cs, '_global_stop_event', stop)
    assert automator._build_cycle_report({}, {}, ['tech'], datetime.now()).status == 'incomplete'
    stop.set()
    assert automator._build_cycle_report({}, {}, ['tech'], datetime.now()).status == 'stopped'
    assert automator._build_cycle_report(
        {'tech': 30}, {}, ['tech', 'work'], datetime.now()).status == 'incomplete'


def test_main_returns_full_report_even_when_legacy_remain_list_is_short(monkeypatch):
    stop = threading.Event()
    coords = cs.config['departments_coords']
    order = list(coords['dash_page'])
    states = {dep: -2 for dep in order}
    states[order[0]] = 45
    wait_list = {dep: None for dep in order}
    wait_list[order[0]] = ['物品', 1]
    captured_callback = []

    monkeypatch.setattr(cs, '_global_stop_event', None)
    monkeypatch.setattr(cs, 'departments_coords', coords)
    monkeypatch.setattr(cs, 'config', {'departments_coords': coords})
    monkeypatch.setattr(cs, 'wait_list', wait_list)
    monkeypatch.setattr(cs, 'set_screen_resolution', lambda: None)
    monkeypatch.setattr(cs, 'scale_coords', lambda value: value)
    monkeypatch.setattr(cs, 'update_wait_list', lambda: None)
    monkeypatch.setattr(automator.win32gui, 'FindWindow', lambda *args: 1)
    monkeypatch.setattr(automator.win32gui, 'ShowWindow', lambda *args: None)
    monkeypatch.setattr(automator, 'high_beep', lambda: None)
    monkeypatch.setattr(automator, 'low_beep', lambda: None)
    monkeypatch.setattr(automator, '_interruptible_sleep', lambda seconds: False)
    monkeypatch.setattr(automator, '_wait_for_dashboard', lambda timeout: True)

    def fake_dash(skip_main_page_check=False, department_states=None,
                  started_departments=None):
        assert skip_main_page_check is True
        department_states.update(states)
        started_departments.update([order[0]])
        # 真实 dash_page 会省略空闲且无队列的部门，旧列表只剩正在计时的 tech。
        return [45]

    monkeypatch.setattr(automator, 'dash_page', fake_dash)
    report = automator.main(
        stop_event=stop, single_cycle=True,
        status_callback=lambda times, queues: captured_callback.append((times, queues)))

    assert report.status == 'ok'
    assert report.remaining_by_department == states
    assert report.queued_by_department == {order[0]: True, **{
        dep: False for dep in order[1:]}}
    assert report.started_departments == frozenset({order[0]})
    assert captured_callback == [([45], wait_list)]


def test_dash_page_records_only_departments_started_this_round(monkeypatch):
    """本轮只给有队列的空闲部门开了列表；轮前已在制造的部门不算启动。"""
    deps = {'tech': {'free': [10, 10]}, 'work': {'free': [20, 20]}}
    monkeypatch.setattr(cs, 'debug_mode', False)
    monkeypatch.setattr(cs, 'departments_coords', {
        'dash_page': deps, 'build_position': [0, 0]})
    monkeypatch.setattr(cs, 'wait_list', {'tech': ['物品', 1], 'work': None})
    monkeypatch.setattr(cs, 'scale_factor', 1)
    monkeypatch.setattr(automator, 'department_status',
                        lambda img, coords, dep: -2 if dep == 'tech' else 3600)
    monkeypatch.setattr(automator, 'screenshot', lambda *a, **k: 'img')
    monkeypatch.setattr(automator, 'is_main_page', lambda **k: True)
    monkeypatch.setattr(automator, 'click_position', lambda pos: None)
    monkeypatch.setattr(automator, '_interruptible_sleep', lambda seconds: False)
    monkeypatch.setattr(automator.keyboard, 'send', lambda key: None)
    monkeypatch.setattr(automator, 'list_page', lambda dep: True)

    department_states = {}
    started = set()
    remain = automator.dash_page(
        department_states=department_states, started_departments=started)

    assert started == {'tech'}
    assert department_states == {'tech': -2, 'work': 3600}
    # 旧语义：空闲且有队列的 tech 记为 0；work 正在计时。
    assert remain == [0, 3600]
