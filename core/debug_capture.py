"""独立的调试截图捕获（与制造流程的 debug_mode 分离）。

用途：给登录 / 补货等尚无画面校验的流程按“阶段 + 时机”留下当时的屏幕画面和
清单，用来挑选锚点区域 / 模板，或事后排查“画面还没出来就点了”的问题。

约定：
* 默认关闭。打开方式（二者其一，环境变量优先）：
  - ``user_config.yaml`` 中 ``debug_capture: true``；每次 ``is_enabled()`` 按文件
    修改时间缓存读取，不需要重启即可生效。
  - 环境变量 ``DF_DEBUG_CAPTURE=1``。设为 0/false 可临时强制关闭。
* 输出到独立的 ``debug_capture/<时间>_<pid>/`` 目录（``DF_DEBUG_CAPTURE_DIR``
  可覆盖输出根目录），不写 ``log/``，不会被 ``dash_page()`` 的
  ``setup_output_directory()`` 清空。
* 截图 / 写文件失败只打印，不抛异常；调试捕获不能影响自动流程。
* ``region`` 为物理像素 ``(x, y, w, h)``，区域图从同一帧裁剪，不会再抓一次屏。
* ``snapshot()`` 本身不做节流、定时或变化检测，何时调用由业务流程决定。

清单：每次成功的截图向 ``manifest.jsonl`` 追加一行 JSON，含序号、本地时间、
相对会话开始的耗时、label / phase、文件名、捕获时的 ``region``、屏幕分辨率、
前台窗口信息和调用方传入的 ``extra``。
"""

import json
import os
import re
import threading
import time
from datetime import datetime

from core.utils import project_root

ENV_ENABLE = 'DF_DEBUG_CAPTURE'
ENV_DIR = 'DF_DEBUG_CAPTURE_DIR'
CONFIG_KEY = 'debug_capture'
MANIFEST_NAME = 'manifest.jsonl'

_FALSE_STRINGS = {'', '0', 'false', 'off', 'no'}
_UNSAFE_FILENAME = re.compile(r'[^\w.\-]+', re.UNICODE)

_lock = threading.RLock()
_state = {
    'session': None,
    'config_cache': None,
}


# ── 开关 ─────────────────────────────────────────────

def _env_flag(name):
    """环境变量未设置返回 None；否则按真假字符串解析"""
    raw = os.environ.get(name)
    if raw is None:
        return None
    return raw.strip().lower() not in _FALSE_STRINGS


def _config_enabled():
    """读取 user_config.yaml 的 debug_capture，按 (路径, mtime, size) 缓存"""
    path = os.path.join(project_root(), 'user_config.yaml')
    try:
        st = os.stat(path)
    except OSError:
        return False
    key = (path, st.st_mtime_ns, st.st_size)
    cached = _state['config_cache']
    if cached is not None and cached[0] == key:
        return cached[1]
    value = False
    try:
        from core.utils import load_yaml
        cfg = load_yaml(path) or {}
        value = bool(cfg.get(CONFIG_KEY, False))
    except Exception as exc:
        print(f'[capture] 读取 {CONFIG_KEY} 配置失败: {exc}')
    _state['config_cache'] = (key, value)
    return value


def is_enabled():
    """是否开启调试截图捕获（环境变量优先于 user_config.yaml）"""
    env = _env_flag(ENV_ENABLE)
    if env is not None:
        return env
    return _config_enabled()


# ── 会话目录 ─────────────────────────────────────────

def _base_output_dir():
    override = os.environ.get(ENV_DIR)
    if override:
        return override
    return os.path.join(project_root(), 'debug_capture')


def _new_session():
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    base = os.path.join(_base_output_dir(), f'{stamp}_{os.getpid()}')
    folder = base
    suffix = 1
    while os.path.exists(folder):
        suffix += 1
        folder = f'{base}_{suffix}'
    os.makedirs(folder, exist_ok=False)
    return {'dir': folder, 'started': time.time(), 'seq': 0}


def _ensure_session_locked():
    if _state['session'] is None:
        _state['session'] = _new_session()
    return _state['session']


def reset_session():
    """丢弃当前会话状态；下一次 snapshot() 会新建目录（供测试 / 手动分段用）"""
    with _lock:
        _state['session'] = None


def current_session_dir():
    """当前捕获会话目录；尚未开启过会话返回 None（不会创建目录）"""
    with _lock:
        sess = _state['session']
        return sess['dir'] if sess else None


def ensure_session_dir():
    """返回当前捕获会话目录；尚未创建时立即创建一个（未开启捕获时返回 None）。

    供前台监听等独立事件流与截图 manifest 写入同一会话目录，便于按时间对齐。
    """
    if not is_enabled():
        return None
    with _lock:
        return _ensure_session_locked()['dir']


# ── 截屏与信息采集 ───────────────────────────────────

def _grab_screen():
    """抓取主屏原始彩色图（拆成独立函数便于测试替换）"""
    from PIL import ImageGrab
    return ImageGrab.grab()


def _foreground_window_info():
    """当前前台窗口信息；任何失败都返回带 error 的 dict，不抛异常"""
    info = {'hwnd': None, 'pid': None, 'process': None, 'title': None, 'class': None}
    try:
        import psutil
        import win32gui
        import win32process

        hwnd = win32gui.GetForegroundWindow()
        info['hwnd'] = int(hwnd) if hwnd else None
        if hwnd:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            info['pid'] = int(pid) if pid else None
            info['title'] = win32gui.GetWindowText(hwnd)
            info['class'] = win32gui.GetClassName(hwnd)
            if pid:
                try:
                    info['process'] = psutil.Process(pid).name()
                except Exception:
                    info['process'] = None
    except Exception as exc:
        info['error'] = str(exc)
    return info


def _clean_filename(text):
    cleaned = _UNSAFE_FILENAME.sub('_', str(text)).strip('._')
    return (cleaned or 'shot')[:80]


def _normalize_region(region, screen_size):
    """裁剪到屏幕范围内；返回有效的 (x, y, w, h) 或 None"""
    if region is None:
        return None
    try:
        x, y, w, h = (int(v) for v in region)
    except (TypeError, ValueError):
        return None
    sw, sh = screen_size
    x = max(0, min(x, sw))
    y = max(0, min(y, sh))
    w = max(0, min(w, sw - x))
    h = max(0, min(h, sh - y))
    if w <= 0 or h <= 0:
        return None
    return x, y, w, h


# ── 捕获入口 ─────────────────────────────────────────

def snapshot(label, region=None, *, phase=None, full=True, extra=None):
    """按需保存一张调试截图及其清单记录；未开启或失败时返回 None。

    Args:
        label: 阶段标签，例如 ``login_step04``（会清理成安全文件名）。
        region: 可选物理像素 ``(x, y, w, h)``，额外保存该区域裁剪图。
        phase: 可选时机标签，例如 ``pre`` / ``post`` / ``tick`` / ``timeout``。
        full: 是否保存全屏原图（默认 True）。
        extra: 可选 dict，原样写入清单记录。

    Returns:
        包含序号、清单记录、截图绝对路径的 dict；未捕获时 None。
    """
    if not is_enabled():
        return None

    try:
        img = _grab_screen()
    except Exception as exc:
        print(f'[capture] {label}: 截图失败: {exc}')
        return None

    with _lock:
        try:
            sess = _ensure_session_locked()
            sess['seq'] += 1
            seq = sess['seq']
            now = datetime.now()
            stem = '%04d_%s_%s' % (
                seq, now.strftime('%H%M%S_%f')[:-3], _clean_filename(label))
            if phase:
                stem += '_' + _clean_filename(phase)

            screen_size = img.size
            full_name = None
            crop_name = None
            full_path = None
            crop_path = None
            if full:
                full_name = stem + '.png'
                full_path = os.path.join(sess['dir'], full_name)
                img.save(full_path, format='PNG')
            valid_region = _normalize_region(region, screen_size)
            if valid_region:
                crop = img.crop((valid_region[0], valid_region[1],
                                 valid_region[0] + valid_region[2],
                                 valid_region[1] + valid_region[3]))
                crop_name = stem + '_region.png'
                crop_path = os.path.join(sess['dir'], crop_name)
                crop.save(crop_path, format='PNG')

            record = {
                'seq': seq,
                'time': now.astimezone().isoformat(timespec='milliseconds'),
                'epoch': time.time(),
                'elapsed': round(time.time() - sess['started'], 3),
                'label': label,
                'phase': phase,
                'full': full_name,
                'crop': crop_name,
                'region': list(region) if region is not None else None,
                'screen': list(screen_size),
                'foreground': _foreground_window_info(),
                'extra': extra or {},
            }
            with open(os.path.join(sess['dir'], MANIFEST_NAME), 'a', encoding='utf-8') as f:
                f.write(json.dumps(record, ensure_ascii=False, default=str) + '\n')
        except Exception as exc:
            print(f'[capture] {label}: 保存失败: {exc}')
            return None

    return {
        'record': record,
        'dir': sess['dir'],
        'full_path': full_path,
        'crop_path': crop_path,
    }
