"""automator 的就绪轮询与页面检测行为（不截图、不 OCR）。"""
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
