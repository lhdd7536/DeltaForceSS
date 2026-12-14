"""修复 Windows 上 pytesseract 子进程的控制台窗口抢前台问题。

背景（2026-12-15 实测）：pytesseract 用 ``STARTUPINFO`` 的
``STARTF_USESHOWWINDOW + SW_HIDE`` 隐藏 tesseract.exe 的控制台窗口，但在
``console=False`` 的 PyInstaller EXE（没有父控制台）里，tesseract 仍会创建
一个新的（隐藏的）ConsoleWindowClass 窗口。这个隐藏窗口曾成为
``GetForegroundWindow()``，约 200ms 后全屏游戏窗口收到最小化
（``iconic=True``），WeGame 因此变成前台，OCR 结果被前台校验作废。

``SW_HIDE`` 只是隐藏，控制台窗口仍然存在；给子进程加
``CREATE_NO_WINDOW`` 才是不分配控制台窗口。

实测还发现：首次调用 pytesseract 时，``get_tesseract_version()`` 用
``subprocess.check_output([tesseract, '--version'])`` 查询版本，这个调用既没有
startupinfo 也没有任何窗口标志（只有第一次会执行，之后 ``@run_once`` 缓存；
所以同一进程里往往只有第一个账号中招）。因此除了给 ``subprocess_args()``
返回的参数补 creationflags，本模块还把 pytesseract 模块内的 ``subprocess``
替换成一个小代理，使 ``run/check_output/check_call/call/Popen`` 一律带
``CREATE_NO_WINDOW``。覆盖项目里所有 ``pytesseract.image_to_string/image_to_data``
调用点。

``core/__init__.py`` 在包导入时调用 :func:`patch_pytesseract_no_console`，
因此任何 ``import core.*`` 之后执行的 OCR 都已生效。非 Windows 环境为空操作。
"""

from __future__ import annotations

import os
import subprocess

_APPLIED = False


class _NoWindowSubprocessProxy:
    """只替换 pytesseract 模块里的 subprocess：所有启动都带 CREATE_NO_WINDOW。

    其它常量/函数（PIPE、DEVNULL、STARTUPINFO、CalledProcessError …）原样转发，
    不修改全局真正的 subprocess 模块。
    """

    _df_no_console_proxy = True

    def __init__(self, module, creationflags):
        self._module = module
        self._creationflags = creationflags

    def __getattr__(self, name):
        return getattr(self._module, name)

    def _with_flag(self, kwargs):
        kwargs['creationflags'] = (
            int(kwargs.get('creationflags', 0) or 0) | self._creationflags)
        return kwargs

    def Popen(self, *args, **kwargs):
        return self._module.Popen(*args, **self._with_flag(kwargs))

    def run(self, *args, **kwargs):
        return self._module.run(*args, **self._with_flag(kwargs))

    def check_output(self, *args, **kwargs):
        return self._module.check_output(*args, **self._with_flag(kwargs))

    def check_call(self, *args, **kwargs):
        return self._module.check_call(*args, **self._with_flag(kwargs))

    def call(self, *args, **kwargs):
        return self._module.call(*args, **self._with_flag(kwargs))


def patch_pytesseract_no_console():
    """给 pytesseract 启动 tesseract.exe 的 subprocess 参数补 CREATE_NO_WINDOW。

    幂等：重复调用不会重复包装；失败（非 Windows / pytesseract 结构不符）时
    静默返回，不影响 OCR（只是保留旧行为）。
    """
    global _APPLIED
    if _APPLIED:
        return
    create_no_window = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    if os.name != 'nt' or not create_no_window:
        return
    try:
        import pytesseract.pytesseract as pt
    except Exception:
        return
    original = getattr(pt, 'subprocess_args', None)
    if original is None:
        return
    if getattr(original, '_df_no_console_wrapper', False):
        _APPLIED = True
        return

    def subprocess_args(include_stdout=True):
        kwargs = original(include_stdout=include_stdout)
        kwargs['creationflags'] = (
            int(kwargs.get('creationflags', 0) or 0) | create_no_window)
        return kwargs

    subprocess_args._df_no_console_wrapper = True
    subprocess_args._df_original = original
    pt.subprocess_args = subprocess_args

    # get_tesseract_version()/get_languages() 直接用 pt.subprocess.run /
    # check_output，不经过 subprocess_args，因此这里同时替换模块内的
    # subprocess 引用为带 CREATE_NO_WINDOW 的代理。
    module_subprocess = getattr(pt, 'subprocess', None)
    if module_subprocess is not None and not getattr(
            module_subprocess, '_df_no_console_proxy', False):
        pt.subprocess = _NoWindowSubprocessProxy(module_subprocess, create_no_window)
    _APPLIED = True


def is_patched():
    """测试/诊断用：当前 pytesseract 是否已包装。"""
    try:
        import pytesseract.pytesseract as pt
        return bool(getattr(pt.subprocess_args, '_df_no_console_wrapper', False))
    except Exception:
        return False
