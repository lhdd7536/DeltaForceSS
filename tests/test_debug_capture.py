"""debug_capture 独立调试截图捕获测试（不依赖真实屏幕）"""
import json
from pathlib import Path

import pytest
from PIL import Image

from core import debug_capture as dc


@pytest.fixture(autouse=True)
def isolate_capture(tmp_path, monkeypatch):
    monkeypatch.setattr(dc, 'project_root', lambda: str(tmp_path))
    monkeypatch.setenv(dc.ENV_DIR, str(tmp_path / 'out'))
    monkeypatch.delenv(dc.ENV_ENABLE, raising=False)
    monkeypatch.setattr(
        dc, '_foreground_window_info',
        lambda: {'hwnd': 1, 'pid': 2, 'process': 'demo.exe', 'title': 'demo window', 'class': 'Demo'})
    dc.reset_session()
    dc._state['config_cache'] = None
    yield
    dc.reset_session()
    dc._state['config_cache'] = None


def _fake_screen(width=120, height=80):
    return Image.new('RGB', (width, height), (20, 40, 60))


def test_disabled_by_default_writes_nothing(tmp_path):
    assert dc.is_enabled() is False

    assert dc.snapshot('login_step04') is None
    assert not (tmp_path / 'out').exists()


def test_config_switch_and_env_override(tmp_path, monkeypatch):
    cfg = tmp_path / 'user_config.yaml'
    cfg.write_text('debug_capture: true\n', encoding='utf-8')
    assert dc.is_enabled() is True

    cfg.write_text('debug_capture: false\n', encoding='utf-8')
    assert dc.is_enabled() is False

    cfg.write_text('debug_capture: true\n', encoding='utf-8')
    monkeypatch.setenv(dc.ENV_ENABLE, '0')
    assert dc.is_enabled() is False

    monkeypatch.setenv(dc.ENV_ENABLE, '1')
    assert dc.is_enabled() is True


def test_snapshot_saves_full_crop_and_manifest(tmp_path, monkeypatch):
    monkeypatch.setenv(dc.ENV_ENABLE, '1')
    monkeypatch.setattr(dc, '_grab_screen', lambda: _fake_screen(120, 80))

    first = dc.snapshot('login_step04', region=(10, 15, 30, 20),
                        phase='pre', extra={'note': '等待前'})
    assert first is not None
    record = first['record']
    assert record['seq'] == 1
    assert record['label'] == 'login_step04'
    assert record['phase'] == 'pre'
    assert record['region'] == [10, 15, 30, 20]
    assert record['screen'] == [120, 80]
    assert record['foreground']['title'] == 'demo window'
    assert record['extra'] == {'note': '等待前'}

    full_path = first['full_path']
    crop_path = first['crop_path']
    assert record['full'] in full_path
    assert record['crop'] in crop_path
    with Image.open(full_path) as img:
        assert img.size == (120, 80)
        assert img.format == 'PNG'
    with Image.open(crop_path) as img:
        assert img.size == (30, 20)

    second = dc.snapshot('login_step04', phase='post', full=False)
    assert second is not None
    assert second['record']['seq'] == 2
    assert second['full_path'] is None
    assert second['crop_path'] is None
    assert second['record']['full'] is None

    manifest = tmp_path / 'out'
    manifests = list(manifest.glob('*/manifest.jsonl'))
    assert len(manifests) == 1
    lines = manifests[0].read_text(encoding='utf-8').strip().splitlines()
    assert len(lines) == 2
    entries = [json.loads(line) for line in lines]
    assert [e['seq'] for e in entries] == [1, 2]
    assert entries[0]['crop'].endswith('_region.png')
    assert entries[1]['phase'] == 'post'


def test_snapshot_clamps_region_to_screen(monkeypatch):
    monkeypatch.setenv(dc.ENV_ENABLE, '1')
    monkeypatch.setattr(dc, '_grab_screen', lambda: _fake_screen(120, 80))

    result = dc.snapshot('clamped', region=(-10, -5, 500, 500))
    assert result is not None
    with Image.open(result['crop_path']) as img:
        assert img.size == (120, 80)


def test_snapshot_sanitizes_label(monkeypatch):
    monkeypatch.setenv(dc.ENV_ENABLE, '1')
    monkeypatch.setattr(dc, '_grab_screen', lambda: _fake_screen())

    result = dc.snapshot('login step/04: 前置', phase='a/b')
    assert result is not None
    filename = result['record']['full']
    assert '/' not in filename and ':' not in filename and ' ' not in filename
    assert result['record']['label'] == 'login step/04: 前置'


def test_snapshot_failure_is_non_fatal(tmp_path, monkeypatch):
    monkeypatch.setenv(dc.ENV_ENABLE, '1')

    def boom():
        raise RuntimeError('capture failed')

    monkeypatch.setattr(dc, '_grab_screen', boom)

    assert dc.snapshot('login_step04') is None
    assert dc.current_session_dir() is None
    assert not (tmp_path / 'out').exists()


def test_ensure_session_dir_creates_session_before_first_snapshot(monkeypatch):
    assert dc.ensure_session_dir() is None
    monkeypatch.setenv(dc.ENV_ENABLE, '1')
    first = dc.ensure_session_dir()
    assert first is not None
    assert Path(first).is_dir()
    assert dc.ensure_session_dir() == first
    assert dc.snapshot('login_00_start')['record']['seq'] == 1
    assert dc.current_session_dir() == first
