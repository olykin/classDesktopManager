# -*- coding: utf-8 -*-
"""pytest 公共配置：把 ``src`` 加入导入路径，并提供隔离的 APPDATA。"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)


@pytest.fixture(autouse=True)
def appdata(tmp_path, monkeypatch):
    """把 %APPDATA% 指到临时目录，任何配置/历史/日志都不会碰到真实用户数据。

    autouse：所有用例（包括 App 集成测试）默认都在隔离的 APPDATA 下运行。
    """
    base = tmp_path / "appdata"
    base.mkdir()
    monkeypatch.setenv("APPDATA", str(base))
    return base


@pytest.fixture
def fsmove_clean():
    """每个用例前后清空 fsmove 的进程内预留表，避免相互影响。"""
    from dsr import fsmove
    with fsmove._ALLOC_LOCK:
        fsmove._PENDING_TARGETS.clear()
        fsmove._ACTIVE_PARTS.clear()
    yield
    with fsmove._ALLOC_LOCK:
        fsmove._PENDING_TARGETS.clear()
        fsmove._ACTIVE_PARTS.clear()


def hold_open(path, access=0x80000000, share=0x1):
    """用 Win32 句柄以指定访问/共享模式打开文件并保持打开，模拟其他程序占用。

    默认：只读打开且只共享读——其他程序既不能写、也不能删（Word/看图软件等的典型行为）。
    """
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                                wintypes.HANDLE]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    h = k32.CreateFileW(str(path), access, share, None, 3, 0x80, None)
    if h in (None, 0, -1, 0xFFFFFFFFFFFFFFFF):
        raise OSError(ctypes.get_last_error(), "CreateFileW failed")
    return h


def release_handle(handle):
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    k32.CloseHandle(handle)
