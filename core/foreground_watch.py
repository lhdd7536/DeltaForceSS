"""前台窗口切换事件监听（登录链诊断用）。

用途：回答“游戏在点击前为什么突然失去前台”。在 ``_wait_for_anchor`` 里只在
OCR 前后各采样一次前台，看不到两次采样之间发生了什么；本模块用 Windows 的
``SetWinEventHook`` 事件流记录：

* ``EVENT_SYSTEM_FOREGROUND``：每一次前台切换（含切换前窗口、新窗口
  hwnd/pid/进程/类名/标题/visible/iconic/topmost，以及目标游戏窗口当前状态）；
* ``EVENT_SYSTEM_MINIMIZESTART`` / ``EVENT_SYSTEM_MINIMIZEEND``：窗口最小化/还原；
* ``EVENT_OBJECT_SHOW`` / ``EVENT_OBJECT_HIDE``：只记录目标游戏窗口以及
  WeGame 进程（browser.exe / wegame.exe）的顶层窗口，用来判断是 WeGame
  新弹了一个窗口，还是原来的主窗口被重新显示。

事件同时打印到日志面板（毫秒级时间）并追加写入当前 ``debug_capture``
会话目录的 ``foreground_events.jsonl``。本模块只监听，不发送键鼠、不改变
前台窗口；任何失败只打印，不影响业务流程。

与 ``debug_capture`` 同一开关：未开启（且无 ``DF_DEBUG_CAPTURE=1`` 等覆盖）
时 ``start()`` 直接返回 None，不注册任何钩子。
"""

from __future__ import annotations

import ctypes
import json
import os
import threading
import time
from ctypes import wintypes
from datetime import datetime

import psutil
import win32con
import win32gui
import win32process

from core import debug_capture

EVENT_SYSTEM_FOREGROUND = 0x0003
EVENT_SYSTEM_MINIMIZESTART = 0x0016
EVENT_SYSTEM_MINIMIZEEND = 0x0017
EVENT_OBJECT_SHOW = 0x8002
EVENT_OBJECT_HIDE = 0x8003

OBJID_WINDOW = 0
WINEVENT_OUTOFCONTEXT = 0x0000
WM_QUIT = 0x0012
GA_ROOT = 2

EVENTS_FILE_NAME = 'foreground_events.jsonl'

_EVENT_NAMES = {
    EVENT_SYSTEM_FOREGROUND: 'FOREGROUND',
    EVENT_SYSTEM_MINIMIZESTART: 'MINIMIZE_START',
    EVENT_SYSTEM_MINIMIZEEND: 'MINIMIZE_END',
    EVENT_OBJECT_SHOW: 'SHOW',
    EVENT_OBJECT_HIDE: 'HIDE',
}

_WEGAME_PROCESSES = {'browser.exe', 'wegame.exe'}

if os.name == 'nt':
    _user32 = ctypes.windll.user32
    _kernel32 = ctypes.windll.kernel32
    _WinEventProc = ctypes.WINFUNCTYPE(
        None,
        wintypes.HANDLE, wintypes.DWORD, wintypes.HWND,
        wintypes.LONG, wintypes.LONG, wintypes.DWORD, wintypes.DWORD,
    )
    _user32.SetWinEventHook.restype = wintypes.HANDLE
    _user32.SetWinEventHook.argtypes = [
        wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, _WinEventProc,
        wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
    ]
    _user32.UnhookWinEvent.restype = wintypes.BOOL
    _user32.UnhookWinEvent.argtypes = [wintypes.HANDLE]
    _user32.GetMessageW.restype = ctypes.c_int
    _user32.GetMessageW.argtypes = [
        ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT,
    ]
    _user32.GetAncestor.restype = wintypes.HWND
    _user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    _user32.PostThreadMessageW.restype = wintypes.BOOL
    _user32.PostThreadMessageW.argtypes = [
        wintypes.DWORD, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t,
    ]
    _kernel32.GetCurrentThreadId.restype = wintypes.DWORD


def _window_info(hwnd):
    """读取窗口的只读状态；任何失败都归入默认值，不抛异常。"""
    info = {
        'hwnd': int(hwnd) if hwnd else None,
        'exists': False,
        'pid': None,
        'process': None,
        'class': None,
        'title': None,
        'visible': False,
        'iconic': False,
        'topmost': False,
    }
    if not hwnd:
        return info
    try:
        if not win32gui.IsWindow(hwnd):
            return info
    except Exception:
        return info
    info['exists'] = True
    try:
        info['visible'] = bool(win32gui.IsWindowVisible(hwnd))
    except Exception:
        pass
    try:
        info['iconic'] = bool(win32gui.IsIconic(hwnd))
    except Exception:
        pass
    try:
        info['topmost'] = bool(
            win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE) & win32con.WS_EX_TOPMOST)
    except Exception:
        pass
    try:
        info['title'] = win32gui.GetWindowText(hwnd)
    except Exception:
        pass
    try:
        info['class'] = win32gui.GetClassName(hwnd)
    except Exception:
        pass
    try:
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        info['pid'] = int(pid) if pid else None
        if pid:
            try:
                info['process'] = psutil.Process(pid).name()
            except Exception:
                pass
    except Exception:
        pass
    return info


def _brief(info):
    """前台窗口快照的摘要（用于 prev / START 记录）。"""
    if not info:
        return None
    keys = ('hwnd', 'exists', 'pid', 'process', 'class', 'title',
            'visible', 'iconic', 'topmost')
    return {key: info.get(key) for key in keys}


def _fmt_window(info):
    """把窗口信息格式化成一行可读日志。"""
    if not info:
        return '<无>'
    hwnd = info.get('hwnd')
    if not hwnd:
        return '<无窗口>'
    try:
        hex_hwnd = f'0x{int(hwnd):X}'
    except (TypeError, ValueError):
        hex_hwnd = str(hwnd)
    if not info.get('exists', True):
        return f'hwnd={hex_hwnd} <窗口不存在>'
    return (f'hwnd={hex_hwnd} pid={info.get("pid")} process={info.get("process")} '
            f'class={info.get("class")} title="{info.get("title")}" '
            f'visible={info.get("visible")} iconic={info.get("iconic")} '
            f'topmost={info.get("topmost")}')


class ForegroundWatcher:
    """一次监听会话：独立线程 + WinEventHook 消息循环。"""

    def __init__(self, output_dir):
        self.output_dir = output_dir
        self.path = os.path.join(output_dir, EVENTS_FILE_NAME)
        self._state_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._game_hwnd = None
        self._last_fg = None
        self._thread = None
        self._thread_id = None
        self._hooks = []
        self._callback = None
        self._ready = threading.Event()
        self._running = False

    def is_running(self):
        return bool(self._running)

    def set_game_hwnd(self, hwnd):
        value = int(hwnd) if hwnd else None
        with self._state_lock:
            if value == self._game_hwnd:
                return
            self._game_hwnd = value
        target = f'0x{value:X}' if value else 'None'
        print(f'[前台监听] 目标游戏窗口={target}')

    def start(self):
        self._thread = threading.Thread(
            target=self._thread_main, name='foreground-watch', daemon=True)
        self._thread.start()
        if not self._ready.wait(3.0):
            print('[前台监听] 启动超时（监听线程未就绪）')
            return False
        if not self._running:
            return False
        print(f'[前台监听] 已启动，事件文件: {self.path}')
        return True

    def stop(self):
        thread_id = self._thread_id
        if thread_id:
            try:
                _user32.PostThreadMessageW(thread_id, WM_QUIT, 0, 0)
            except Exception as exc:
                print(f'[前台监听] 发送停止消息失败: {exc}')
        thread = self._thread
        if thread is not None:
            thread.join(timeout=2.0)
            if thread.is_alive():
                print('[前台监听] 停止超时，监听线程仍在等待消息')
            else:
                print('[前台监听] 已停止')
                self._thread = None

    # ── 线程与消息循环 ─────────────────────────────────

    def _thread_main(self):
        try:
            self._callback = _WinEventProc(self._on_event)
            hook_ranges = (
                (EVENT_SYSTEM_FOREGROUND, EVENT_SYSTEM_FOREGROUND),
                (EVENT_SYSTEM_MINIMIZESTART, EVENT_SYSTEM_MINIMIZEEND),
                (EVENT_OBJECT_SHOW, EVENT_OBJECT_HIDE),
            )
            for low, high in hook_ranges:
                hook = _user32.SetWinEventHook(
                    low, high, None, self._callback, 0, 0, WINEVENT_OUTOFCONTEXT)
                if hook:
                    self._hooks.append(hook)
                else:
                    print(f'[前台监听] SetWinEventHook 注册失败 '
                          f'range=0x{low:X}-0x{high:X}')
            self._thread_id = _kernel32.GetCurrentThreadId()
            self._running = bool(self._hooks)
            if self._running:
                fg = _window_info(win32gui.GetForegroundWindow())
                with self._state_lock:
                    self._last_fg = _brief(fg)
                self._emit('START', fg)
            self._ready.set()
            if not self._running:
                return

            msg = wintypes.MSG()
            while True:
                ret = _user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
                _user32.TranslateMessage(ctypes.byref(msg))
                _user32.DispatchMessageW(ctypes.byref(msg))
        except Exception as exc:
            print(f'[前台监听] 线程异常: {exc}')
            self._ready.set()
        finally:
            for hook in self._hooks:
                try:
                    _user32.UnhookWinEvent(hook)
                except Exception:
                    pass
            self._hooks = []
            self._running = False
            self._thread_id = None

    def _on_event(self, hook, event, hwnd, id_object, id_child, thread_id, event_time):
        try:
            hwnd_int = int(hwnd or 0)
            if event in (EVENT_OBJECT_SHOW, EVENT_OBJECT_HIDE):
                if id_object != OBJID_WINDOW or not hwnd_int:
                    return
                try:
                    if int(_user32.GetAncestor(hwnd, GA_ROOT) or 0) != hwnd_int:
                        return
                except Exception:
                    return
                info = _window_info(hwnd_int)
                process = (info.get('process') or '').lower()
                with self._state_lock:
                    game_hwnd = self._game_hwnd
                if process not in _WEGAME_PROCESSES and not (
                        game_hwnd and info.get('hwnd') == game_hwnd):
                    return
            elif event in _EVENT_NAMES:
                info = _window_info(hwnd_int)
            else:
                return

            prev = None
            if event == EVENT_SYSTEM_FOREGROUND:
                with self._state_lock:
                    prev = self._last_fg
                    self._last_fg = _brief(info)
                # prev 里存的是上一次 FOREGROUND 事件时的快照；窗口的
                # visible/iconic 之后可能已变化（例如 SHOW 不会产生
                # FOREGROUND），这里按旧 hwnd 重新取一次当前状态，避免
                # 日志里出现“切换前 visible=False”这种过期描述。
                if prev and prev.get('hwnd'):
                    try:
                        prev = _brief(_window_info(prev['hwnd']))
                    except Exception:
                        pass
            self._emit(_EVENT_NAMES[event], info,
                       prev=prev, extra={'dwms_event_time': int(event_time)})
        except Exception as exc:
            # 回调里不能让异常进入系统；只打印。
            print(f'[前台监听] 处理事件异常: {exc}')

    # ── 记录与输出 ─────────────────────────────────────

    def _emit(self, event_name, info, prev=None, extra=None):
        now = datetime.now().astimezone()
        with self._state_lock:
            game_hwnd = self._game_hwnd
        record = {
            'time': now.isoformat(timespec='milliseconds'),
            'epoch': round(time.time(), 6),
            'mono': round(time.monotonic(), 3),
            'event': event_name,
            'hwnd': info.get('hwnd'),
            'exists': info.get('exists'),
            'pid': info.get('pid'),
            'process': info.get('process'),
            'class': info.get('class'),
            'title': info.get('title'),
            'visible': info.get('visible'),
            'iconic': info.get('iconic'),
            'topmost': info.get('topmost'),
            'is_game': (info.get('hwnd') == game_hwnd) if game_hwnd else None,
            'game_hwnd': game_hwnd,
        }
        if prev is not None:
            record['prev'] = prev
        if game_hwnd:
            record['game'] = _brief(_window_info(game_hwnd))
        if extra:
            record.update(extra)

        with self._write_lock:
            try:
                with open(self.path, 'a', encoding='utf-8') as f:
                    f.write(json.dumps(record, ensure_ascii=False, default=str) + '\n')
            except Exception as exc:
                print(f'[前台监听] 写事件文件失败: {exc}')

        try:
            stamp = now.strftime('%H:%M:%S.%f')[:-3]
            line = f'[前台监听 {stamp}] {event_name} {_fmt_window(info)}'
            if prev is not None:
                line += f' | prev={_fmt_window(prev)}'
            game = record.get('game')
            if game is not None:
                line += (f' | game=0x{game_hwnd:X} exists={game.get("exists")} '
                         f'iconic={game.get("iconic")} visible={game.get("visible")}')
            print(line)
        except Exception as exc:
            print(f'[前台监听] 打印事件失败: {exc}')


# ── 模块级单例入口（供 AccountPanel 一轮流程使用） ──────

_watcher = None
_watcher_lock = threading.Lock()


def start():
    """开启一次前台监听（与 debug_capture 同开关）；返回 watcher 或 None。"""
    global _watcher
    with _watcher_lock:
        if _watcher is not None and _watcher.is_running():
            return _watcher

    if not debug_capture.is_enabled():
        print('[前台监听] debug_capture 未开启，不启动前台事件记录')
        return None
    try:
        output_dir = debug_capture.ensure_session_dir()
    except Exception as exc:
        print(f'[前台监听] 无法创建捕获会话目录: {exc}')
        return None
    if not output_dir:
        print('[前台监听] 无法创建捕获会话目录，不启动')
        return None

    watcher = ForegroundWatcher(output_dir)
    try:
        if not watcher.start():
            print('[前台监听] 启动失败')
            try:
                watcher.stop()
            except Exception:
                pass
            return None
    except Exception as exc:
        print(f'[前台监听] 启动异常: {exc}')
        try:
            watcher.stop()
        except Exception:
            pass
        return None

    with _watcher_lock:
        _watcher = watcher
    return watcher


def stop():
    """停止当前前台监听（未启动时静默）。"""
    global _watcher
    with _watcher_lock:
        watcher = _watcher
        _watcher = None
    if watcher is None:
        return
    try:
        watcher.stop()
    except Exception as exc:
        print(f'[前台监听] 停止异常: {exc}')


def set_game_hwnd(hwnd):
    """告知监听器当前要保护的游戏窗口 hwnd（None 表示暂无）。"""
    with _watcher_lock:
        watcher = _watcher
    if watcher is None:
        return
    try:
        watcher.set_game_hwnd(hwnd)
    except Exception as exc:
        print(f'[前台监听] 设置目标游戏窗口失败: {exc}')


def is_running():
    with _watcher_lock:
        return _watcher is not None and _watcher.is_running()
