# -*- coding: utf-8 -*-
"""第 6 项：移动不丢其他文件的待提醒状态；仅在切换监视目录时重建基线。"""
import os
import threading
import time

from dsr import config
from dsr.app import App
from dsr.desktopwatch import DesktopWatcher


class Clock:
    def __init__(self, start=1000.0):
        self.t = float(start)

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += float(seconds)


def touch(path, data):
    with open(path, "wb") as f:
        f.write(data)


def emitted(w, now):
    return [(name, size) for name, size, _mtime in w._tick(now=now)]


def make_watcher(directory, clock, events=None):
    def on_new(p, s, m):
        if events is not None:
            events.append(os.path.basename(p))
    w = DesktopWatcher(str(directory), interval=0.05, on_new_file=on_new, clock=clock)
    w.rescan_calls = 0
    _orig_rescan = w.rescan

    def counting_rescan(*a, **kw):
        w.rescan_calls += 1
        return _orig_rescan(*a, **kw)

    w.rescan = counting_rescan
    w._prime()
    return w


def make_app(tmp_path, monkeypatch, desktop, watcher):
    import dsr.app as app_module
    monkeypatch.setattr(app_module, "_log", lambda *_a, **_k: None)
    monkeypatch.setattr(config, "load_history", lambda: [])
    root = tmp_path / "root"
    root.mkdir(exist_ok=True)
    app = App.__new__(App)
    app.root = None
    app._closing = False
    app.watcher = watcher
    app.dl_watcher = None
    app.main_window = None
    app.settings_window = None
    app.tray = None
    app.desk_bubbles = []
    app._archiving = set()
    app._archive_cond = threading.Condition()
    app._recent = {}
    app.desktop = str(desktop)
    app.downloads = ""
    app.cfg = dict(config.DEFAULTS)
    app.cfg.update({
        "desktop_path": str(desktop),
        "subjects_root": str(root),
        "subjects": [config.normalize_subject("数学"), config.normalize_subject("英语")],
        "paused": False,
        "watch_downloads": False,
        "autostart": False,
        "first_run": False,
    })
    return app, root


def test_moving_one_file_does_not_drop_other_pending_reminders(tmp_path, monkeypatch):
    desk = tmp_path / "desk"
    desk.mkdir()
    clock = Clock()
    events = []
    w = make_watcher(desk, clock, events)
    app, root = make_app(tmp_path, monkeypatch, desk, w)

    touch(desk / "数学作业A.docx", b"AAA")
    touch(desk / "英语作业B.docx", b"BBB")
    assert emitted(w, clock()) == []             # 两个都进入待稳定队列
    assert set(w._pending) == {"数学作业A.docx", "英语作业B.docx"}

    # 老师把 A 归档走（内部会 acknowledge A）；B 仍在复制/等待中，绝不能被当成已知文件
    ok, target, err, gone = app._archive_one(str(desk / "数学作业A.docx"), "数学")
    assert ok and not gone and err is None
    assert os.path.isfile(target)
    assert w.rescan_calls == 0                    # 移动后没有整表 rescan
    assert "数学作业A.docx" not in w._pending
    assert "英语作业B.docx" in w._pending         # 别的文件的待提醒状态原样保留

    clock.advance(1.0)
    assert emitted(w, clock()) == []             # B 还没稳定满 2 秒
    clock.advance(1.0)
    assert emitted(w, clock()) == [("英语作业B.docx", 3)]
    assert events == ["英语作业B.docx"]           # 提醒没有丢
    # A 不会因为还在 _known 里或被移走而重复提醒
    clock.advance(3.0)
    assert emitted(w, clock()) == []
    assert events == ["英语作业B.docx"]


def test_only_switching_desktop_directory_rebuilds_baseline(tmp_path, monkeypatch):
    desk1 = tmp_path / "desk1"
    desk2 = tmp_path / "desk2"
    desk1.mkdir()
    desk2.mkdir()
    touch(desk2 / "早就存在.docx", b"old")
    clock = Clock()
    w = make_watcher(desk1, clock)
    app, _root = make_app(tmp_path, monkeypatch, desk1, w)
    monkeypatch.setattr(config, "save", lambda cfg: True)
    monkeypatch.setattr(app, "_sync_autostart", lambda: None)
    monkeypatch.setattr(app, "_sync_downloads_watcher", lambda: None)

    touch(desk1 / "刚到的新文件.docx", b"new")
    assert emitted(w, clock()) == []
    assert "刚到的新文件.docx" in w._pending

    # 保存设置但桌面目录没变：不得重建基线，待提醒文件继续被追踪
    new_cfg = dict(app.cfg)
    new_cfg["ask_unknown"] = False
    app.apply_config(new_cfg)
    assert w.rescan_calls == 0
    assert "刚到的新文件.docx" in w._pending
    clock.advance(1.0)
    assert emitted(w, clock()) == []
    clock.advance(1.0)
    assert emitted(w, clock()) == [("刚到的新文件.docx", 3)]

    # 切换监视目录：此时才重建基线，新目录里已有的旧文件不补报
    new_cfg = dict(app.cfg)
    new_cfg["desktop_path"] = str(desk2)
    app.apply_config(new_cfg)
    assert w.rescan_calls == 1
    assert w._pending == {}
    assert "早就存在.docx" in w._known
    for _ in range(4):
        clock.advance(1.0)
        assert emitted(w, clock()) == []


def test_concurrent_tick_rescan_and_acknowledge_keep_state_consistent(tmp_path):
    desk = tmp_path / "desk"
    desk.mkdir()
    clock = Clock()
    w = make_watcher(desk, clock)
    errors = []
    stop = threading.Event()

    def ticker():
        try:
            while not stop.is_set():
                w._tick(now=time.time())
                time.sleep(0.002)
        except Exception as e:  # pragma: no cover
            errors.append(e)

    def rescanner():
        try:
            while not stop.is_set():
                w.rescan()
                time.sleep(0.004)
        except Exception as e:  # pragma: no cover
            errors.append(e)

    def acker():
        try:
            i = 0
            while not stop.is_set():
                i += 1
                name = "f%d.txt" % (i % 3)
                if name in w._pending:
                    w.register_reminder(name)
                    w.acknowledge(name)
                touch(desk / name, ("data-%d" % i).encode())
                time.sleep(0.003)
        except Exception as e:  # pragma: no cover
            errors.append(e)

    threads = [threading.Thread(target=f) for f in (ticker, rescanner, acker, acker)]
    for t in threads:
        t.start()
    time.sleep(0.4)
    stop.set()
    for t in threads:
        t.join(5.0)
    assert errors == []
    assert isinstance(w._known, dict) and isinstance(w._pending, dict)
