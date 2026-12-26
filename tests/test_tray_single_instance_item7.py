# -*- coding: utf-8 -*-
"""第 7 项：Explorer 重启后重建托盘图标；第二次启动交给已运行实例打开主界面（--tray 静默）。"""
import ctypes
import time

import dsr.tray as tray_mod
from dsr import winapi


def pump_until(cond, timeout=3.0):
    """在测试线程里手动泵 Win32 消息，直到 cond() 为真。"""
    msg = winapi.MSG()
    deadline = time.time() + timeout
    while time.time() < deadline:
        if cond():
            return True
        while winapi.user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
            winapi.user32.TranslateMessage(ctypes.byref(msg))
            winapi.user32.DispatchMessageW(ctypes.byref(msg))
        if cond():
            return True
        time.sleep(0.01)
    return cond()


def make_real_tray(monkeypatch):
    """创建一个真实顶层托盘窗口，但把真正碰任务栏的 _add/_load_icon 换成记录桩。"""
    calls = []
    state = {"ok": True}

    def fake_load():
        calls.append("load")

    def fake_add():
        calls.append("add")
        if state["ok"]:
            t._added = True
            return True
        return False

    t = tray_mod.TrayIcon(icon_path=None, tooltip="classDesktopManager", on_command=None)
    monkeypatch.setattr(t, "_load_icon", fake_load)
    monkeypatch.setattr(t, "_add", fake_add)
    t.create()
    return t, calls, state


def test_taskbar_created_rebuilds_tray_icon(tmp_path, monkeypatch):
    created = winapi.taskbar_created_message()
    assert created > 0xC000, "TaskbarCreated 必须是 RegisterWindowMessageW 注册的消息号"
    t, calls, _state = make_real_tray(monkeypatch)
    try:
        assert calls == ["load", "add"] and t._added is True
        calls.clear()
        # 模拟 Explorer 重启后任务栏广播 TaskbarCreated
        assert winapi.user32.PostMessageW(t.hwnd, created, 0, 0)
        assert pump_until(lambda: calls == ["load", "add"]), calls
        assert t._added is True
    finally:
        t._added = False
        t.destroy()


def test_taskbar_rebuild_retries_via_timer_when_not_ready(monkeypatch):
    t, calls, state = make_real_tray(monkeypatch)
    try:
        calls.clear()
        state["ok"] = False                      # 任务栏刚重启，暂时拒绝 NIM_ADD
        t.on_message(winapi.taskbar_created_message(), 0, 0)
        assert t._added is False
        assert calls == ["load", "add"]
        state["ok"] = True                       # 稍后任务栏就绪，重试成功
        t.on_message(winapi.WM_TIMER, t._RETRY_TIMER_ID, 0)
        assert t._added is True
        assert calls == ["load", "add", "add"]
    finally:
        t._added = False
        t.destroy()


def test_show_main_message_opens_main_window_in_running_instance(monkeypatch):
    t, _calls, _state = make_real_tray(monkeypatch)
    got = []
    t.on_command = got.append
    try:
        assert winapi.user32.FindWindowW(winapi.TRAY_WINDOW_CLASS,
                                         winapi.TRAY_WINDOW_TITLE) == t.hwnd
        assert winapi.request_existing_instance_show() is True
        assert pump_until(lambda: got == [winapi.IDM_SHOW]), got
    finally:
        t._added = False
        t.destroy()


def test_request_show_returns_false_when_no_instance_window(monkeypatch):
    monkeypatch.setattr(winapi.user32, "FindWindowW", lambda *_a: None)
    assert winapi.request_existing_instance_show() is False


def test_second_launch_requests_show_unless_tray(tmp_path, monkeypatch):
    import main as entry
    called = []

    def fake_request():
        called.append(1)
        return True

    log = tmp_path / "app.log"
    monkeypatch.setattr(entry, "_boot_log", lambda _m: None)
    monkeypatch.setattr(entry.winapi, "set_dpi_awareness", lambda: None)
    monkeypatch.setattr(entry.winapi, "acquire_single_instance", lambda: False)
    monkeypatch.setattr(entry.winapi, "request_existing_instance_show", fake_request)
    monkeypatch.setattr(entry.paths, "log_path", lambda: str(log))

    # 普通第二次启动：让已运行实例打开主界面
    assert entry.main([]) == 0
    assert called == [1]

    # 带 --tray 的第二次启动（如再次开机自启）：保持静默，不发唤醒消息
    called.clear()
    assert entry.main(["--tray"]) == 0
    assert called == []

    text = log.read_text(encoding="utf-8")
    assert "主界面" in text and "静默" in text
