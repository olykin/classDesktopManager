# -*- coding: utf-8 -*-
"""第 4 项：退出/更新不打断移动、移动全局串行、启动清理残余分片。"""
import os
import queue
import threading
import time

import pytest

import dsr.app as app_module
import dsr.fsmove as fsmove
from dsr import config
from dsr.app import App


def _stub_app(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "_log", lambda *_a, **_k: None)
    app = App.__new__(App)
    app.root = None
    app.desktop = str(tmp_path / "desktop")
    os.makedirs(app.desktop, exist_ok=True)
    app.downloads = ""
    app.cfg = dict(config.DEFAULTS)
    app.cfg["desktop_path"] = app.desktop
    app.cfg["subjects"] = [config.normalize_subject("数学")]
    app.cfg["subjects_root"] = str(tmp_path / "subjects")
    app.cfg["paused"] = False
    app.watcher = None
    app.dl_watcher = None
    app.ui_thread = None
    app.bubbles = None
    app.tray = None
    app._recent = {}
    app._archive_cond = threading.Condition(threading.RLock())
    app._archiving = {}
    app._closing = False
    app._ui_q = queue.Queue()
    app.shown = []
    app._show = lambda spec, duration=None, on_action=None: app.shown.append(spec)
    app.exited = []
    app._exit_now = lambda: app.exited.append(True)
    return app


def test_shutdown_waits_for_move_timeout_prompts_and_keeps_running(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "EXIT_MOVE_TIMEOUT", 0.15)
    app = _stub_app(tmp_path, monkeypatch)
    entry, key = app._claim_source(str(tmp_path / "desktop" / "a.docx"))
    assert entry is not None

    t0 = time.time()
    assert app.shutdown() is False
    assert time.time() - t0 >= 0.1
    # 超时：没有强行退出，已提示，且恢复接单
    assert app.exited == []
    assert app._closing is False
    assert "移动" in app.shown[-1]["title"] or "归档" in app.shown[-1]["title"]
    # 超时期间新任务被拒绝
    entry_b, key_b = app._claim_source(str(tmp_path / "desktop" / "b.docx"))
    assert entry_b is not None
    app._release_source(key_b, entry_b)
    app._release_source(key, entry)

    # 移动结束后再次退出：等待完成并真正退出
    entry2, key2 = app._claim_source(str(tmp_path / "desktop" / "c.docx"))
    threading.Timer(0.1, lambda: app._release_source(key2, entry2)).start()
    t0 = time.time()
    assert app.shutdown() is True
    assert time.time() - t0 >= 0.08
    assert app.exited == [True]


def test_no_new_archive_task_is_accepted_while_exiting(tmp_path, monkeypatch):
    app = _stub_app(tmp_path, monkeypatch)
    with app._archive_cond:
        app._closing = True
    entry, _key = app._claim_source(str(tmp_path / "desktop" / "x.docx"))
    assert entry is None
    app._closing = False
    entry, key = app._claim_source(str(tmp_path / "desktop" / "x.docx"))
    assert entry is not None
    app._release_source(key, entry)


def test_apply_update_waits_for_move_and_aborts_with_hint_on_timeout(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "EXIT_MOVE_TIMEOUT", 0.15)
    app = _stub_app(tmp_path, monkeypatch)
    applied = []
    monkeypatch.setattr(app_module.update, "apply_update", lambda *a, **k: applied.append(a) or True)
    import sys
    monkeypatch.setattr(app_module.sys, "executable", str(tmp_path / "app.exe"))
    monkeypatch.setattr(app_module.paths, "is_frozen", lambda: True)

    entry, key = app._claim_source(str(tmp_path / "desktop" / "big.bin"))
    app._apply_and_exit(str(tmp_path / "new.exe"))
    # 超时：不调用替换脚本、不退出、提示稍后再试、恢复运行状态
    assert applied == []
    assert app.exited == []
    assert app._closing is False
    assert "更新" in app.shown[-1]["title"]
    assert "移动" in app.shown[-1]["title"] or "归档" in app.shown[-1]["title"]

    # 归档完成后再次点更新：放行
    app._release_source(key, entry)
    app._apply_and_exit(str(tmp_path / "new.exe"))
    assert len(applied) == 1
    assert app.exited == [True]


def test_apply_update_does_not_touch_files_when_timeout(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "EXIT_MOVE_TIMEOUT", 0.1)
    app = _stub_app(tmp_path, monkeypatch)
    monkeypatch.setattr(app_module.paths, "is_frozen", lambda: True)
    monkeypatch.setattr(app_module.sys, "executable", str(tmp_path / "app.exe"))
    called = []
    monkeypatch.setattr(app_module.update, "apply_update", lambda *a, **k: called.append(a) or True)
    entry, key = app._claim_source(str(tmp_path / "desktop" / "big.bin"))
    app._apply_and_exit(str(tmp_path / "new.exe"))
    assert called == []
    app._release_source(key, entry)


def test_move_operations_are_globally_serial(tmp_path, monkeypatch):
    """两个线程同时归档不同文件时，底层移动函数不能重叠执行。"""
    active = []
    max_active = [0]
    lock = threading.Lock()

    def fake_archive_impl(src, dst_dir, filename=None, exact_target=None, **kw):
        with lock:
            active.append(src)
            max_active[0] = max(max_active[0], len(active))
        time.sleep(0.15)
        with lock:
            active.remove(src)
        return os.path.join(dst_dir, filename or os.path.basename(src))

    monkeypatch.setattr(fsmove, "_archive_impl", fake_archive_impl)
    a = tmp_path / "a.docx"
    b = tmp_path / "b.docx"
    a.write_text("a")
    b.write_text("b")
    errs = []

    def run(src):
        try:
            fsmove.archive_to(str(src), str(tmp_path / "dst"))
        except Exception as e:  # noqa: BLE001
            errs.append(e)

    t1 = threading.Thread(target=run, args=(a,))
    t2 = threading.Thread(target=run, args=(b,))
    t1.start()
    t2.start()
    t1.join(5)
    t2.join(5)
    assert not errs
    assert max_active[0] == 1, "两次移动发生了重叠：没有全局串行锁"
