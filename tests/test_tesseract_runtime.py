"""pytesseract 子进程不创建控制台窗口的回归测试（不启动真实 tesseract）。"""
import subprocess

from core import tesseract_runtime as tr


def test_core_import_patches_pytesseract_with_create_no_window():
    assert tr.is_patched()
    import pytesseract.pytesseract as pt

    kwargs = pt.subprocess_args()
    assert kwargs['creationflags'] & subprocess.CREATE_NO_WINDOW
    # 保留 pytesseract 原有的 SW_HIDE startupinfo 和管道设置
    assert kwargs.get('startupinfo') is not None
    assert kwargs['stdout'] is subprocess.PIPE

    no_stdout = pt.subprocess_args(include_stdout=False)
    assert no_stdout['creationflags'] & subprocess.CREATE_NO_WINDOW
    assert no_stdout['stdout'] is subprocess.DEVNULL


def test_patch_is_idempotent_and_keeps_original_kwargs():
    import pytesseract.pytesseract as pt

    before = pt.subprocess_args
    original = getattr(before, '_df_original', None)
    assert original is not None

    tr._APPLIED = False  # 模拟重复调用
    tr.patch_pytesseract_no_console()
    after = pt.subprocess_args

    assert after is before
    assert getattr(after, '_df_original', None) is original
    assert after()['creationflags'] & subprocess.CREATE_NO_WINDOW


def test_pytesseract_version_and_language_checks_also_get_create_no_window(monkeypatch):
    """get_tesseract_version/get_languages 用 subprocess.run/check_output，同样要带标志。"""
    import pytesseract.pytesseract as pt

    proxy = pt.subprocess
    assert getattr(proxy, '_df_no_console_proxy', False)
    assert pt.subprocess.PIPE is subprocess.PIPE
    assert pt.subprocess.DEVNULL is subprocess.DEVNULL

    calls = {}

    def fake_check_output(args, **kwargs):
        calls['args'] = args
        calls['kwargs'] = kwargs
        return b'tesseract 5.5.0'

    def fake_run(args, **kwargs):
        calls['args'] = args
        calls['kwargs'] = kwargs
        return None

    monkeypatch.setattr(proxy._module, 'check_output', fake_check_output)
    monkeypatch.setattr(proxy._module, 'run', fake_run)

    proxy.check_output(['tesseract', '--version'], stderr=subprocess.STDOUT)
    assert calls['args'] == ['tesseract', '--version']
    assert calls['kwargs']['creationflags'] & subprocess.CREATE_NO_WINDOW
    assert calls['kwargs']['stderr'] is subprocess.STDOUT

    proxy.run(['tesseract', '--list-langs'], stdout=subprocess.PIPE)
    assert calls['args'] == ['tesseract', '--list-langs']
    assert calls['kwargs']['creationflags'] & subprocess.CREATE_NO_WINDOW
    assert calls['kwargs']['stdout'] is subprocess.PIPE


def test_subprocess_proxy_merges_existing_creationflags(monkeypatch):
    import pytesseract.pytesseract as pt

    proxy = pt.subprocess
    seen = {}

    def fake_popen(args, **kwargs):
        seen.update(kwargs)
        return 'proc'

    monkeypatch.setattr(proxy._module, 'Popen', fake_popen)
    assert proxy.Popen(['x'], creationflags=0x00000010) == 'proc'
    assert seen['creationflags'] == (0x00000010 | subprocess.CREATE_NO_WINDOW)
