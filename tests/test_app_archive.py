# -*- coding: utf-8 -*-
"""App 归档流程的集成级单元测试（不创建 Tk 窗口、不启动线程/托盘）。

覆盖：_archive_one 记最终发布名与单文件登记、_move_file 成功/源消失/失败气泡与源文件保留、
同一源并发只归档一次、_wait_archives_done 等待与超时、_archive_all 统计 done/fail/skipped
并正确释放认领、认不出文件时把汇总交给后续选择流程、自定义科目位置下启动清理遗留分片。
"""
import os
import queue
import threading
import time

import pytest

import dsr.app as app_module
from dsr import config, fsmove
from dsr.app import App

from conftest import hold_open, release_handle


class FakeWatcher:
    def __init__(self, path):
        self.desktop_path = str(path)
        self.acked = []
        self.rescans = 0

    def acknowledge(self, name):
        self.acked.append(name)

    def rescan(self, *_a, **_kw):
        self.rescans += 1


def make_app(tmp_path, monkeypatch, subjects=("数学", "物理"), watcher=True):
    monkeypatch.setattr(app_module, "_log", lambda *_a, **_k: None)
    app = App.__new__(App)
    app.root = None
    app.desktop = str(tmp_path / "desktop")
    os.makedirs(app.desktop, exist_ok=True)
    app.downloads = ""
    app.cfg = dict(config.DEFAULTS)
    app.cfg["desktop_path"] = app.desktop
    app.cfg["subjects"] = [config.normalize_subject(n) for n in subjects]
    app.cfg["subjects_root"] = str(tmp_path / "subjects")
    app.cfg["paused"] = False
    app.watcher = FakeWatcher(app.desktop) if watcher else None
    app.dl_watcher = None
    app._recent = {}
    app._archive_cond = threading.Condition(threading.RLock())
    app._archiving = {}
    app._ui_q = queue.Queue()
    app._closing = False
    app.shown = []
    app._show = lambda spec, duration=None, on_action=None: app.shown.append(spec)
    return app


def write(path, data):
    os.makedirs(os.path.dirname(str(path)), exist_ok=True)
    with open(str(path), "wb") as f:
        f.write(data)
    return str(path)


def read(path):
    with open(str(path), "rb") as f:
        return f.read()


def names_in(path):
    return sorted(os.listdir(str(path)))


# ---------------------------------------------------------------- _archive_one
def test_archive_one_records_final_published_name_and_acknowledges_only_that_file(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)
    dst = os.path.join(app.cfg["subjects_root"], "数学")
    write(os.path.join(dst, "同名.docx"), b"old-existing")
    src = write(os.path.join(app.desktop, "同名.docx"), b"brand-new-content")

    ok, target, err, gone = app._archive_one(src, "数学")

    assert (ok, err, gone) == (True, None, False)
    assert os.path.basename(target) == "同名 (2).docx"
    assert read(os.path.join(dst, "同名.docx")) == b"old-existing"
    assert read(target) == b"brand-new-content"
    assert not os.path.exists(src)
    hist = config.load_history()
    assert len(hist) == 1
    assert hist[0]["name"] == "同名 (2).docx" and hist[0]["subject"] == "数学"
    assert app.watcher.acked == ["同名.docx"]  # 只登记这一个文件
    assert app.watcher.rescans == 0            # 没有重建整桌基线
    assert app._archiving == {}


def test_archive_one_missing_source_is_reported_as_gone(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)
    src = os.path.join(app.desktop, "不存在.docx")

    ok, target, err, gone = app._archive_one(src, "数学")

    assert ok is False and target is None and gone is True
    assert isinstance(err, app_module._SourceGone)
    assert config.load_history() == []
    assert app.watcher.acked == []


def test_archive_one_failure_keeps_source_and_writes_no_history(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)
    src = write(os.path.join(app.desktop, "被占用的作业.docx"), b"opened-elsewhere")
    handle = hold_open(src)
    try:
        ok, target, err, gone = app._archive_one(src, "数学")
    finally:
        release_handle(handle)

    assert ok is False and target is None and gone is False
    assert isinstance(err, fsmove.MoveError) and err.kind == "busy"
    assert read(src) == b"opened-elsewhere"
    dst = os.path.join(app.cfg["subjects_root"], "数学")
    assert not os.path.exists(dst) or names_in(dst) == []
    assert config.load_history() == []
    assert app.watcher.acked == []


def test_archive_one_history_failure_still_reports_archived(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)

    def boom(*_a, **_k):
        raise OSError("history disk error")

    monkeypatch.setattr(config, "append_history", boom)
    src = write(os.path.join(app.desktop, "历史失败.docx"), b"content-safe")

    ok, target, err, gone = app._archive_one(src, "数学")

    assert ok is True and gone is False and err is None
    assert read(target) == b"content-safe" and not os.path.exists(src)


# ---------------------------------------------------------------- _move_file / 气泡
def test_move_file_success_shows_done_bubble_and_clears_claim(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)
    src = write(os.path.join(app.desktop, "数学作业.docx"), b"done-content")

    app._move_file(src, "数学")

    target = os.path.join(app.cfg["subjects_root"], "数学", "数学作业.docx")
    assert read(target) == b"done-content" and not os.path.exists(src)
    assert len(app.shown) == 1
    spec = app.shown[0]
    assert spec["title"] == "搞定啦！"
    assert "《数学作业.docx》" in spec["body"][0]
    assert spec["body"][1] == "已经放进「数学」文件夹。"
    assert spec["accent"] == "#2F855A"
    assert app.watcher.acked == ["数学作业.docx"]
    assert app._archiving == {}


def test_move_file_source_already_gone_shows_gone_bubble(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)
    src = os.path.join(app.desktop, "刚被删掉.docx")  # 扫描前还在、处理时已经不存在

    app._move_file(src, "数学", origin="桌面")

    assert len(app.shown) == 1
    spec = app.shown[0]
    assert spec["title"] == "咦，文件不见了"
    assert "桌面" in spec["body"][0]
    assert spec["accent"] == "#B7791F"
    assert app.watcher.acked == []
    assert app._archiving == {}


def test_move_file_busy_shows_actionable_error_and_keeps_source(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)
    src = write(os.path.join(app.desktop, "正在编辑.docx"), b"locked-content")
    handle = hold_open(src)
    try:
        app._move_file(src, "数学")
    finally:
        release_handle(handle)

    assert len(app.shown) == 1
    spec = app.shown[0]
    assert spec["title"] == "没能移过去"
    assert spec["hint"] == "文件还开着，关掉后再点一次就好"
    assert spec["accent"] == "#C53030"
    assert spec["body"][1] == "目标：数学"
    assert spec["body"][2].startswith("原因：") and "占用" in spec["body"][2]
    assert read(src) == b"locked-content"
    assert app.watcher.acked == []
    assert app._archiving == {}


def test_move_file_disk_full_shows_specific_hint_and_keeps_source(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)
    src = write(os.path.join(app.desktop, "大文件.pptx"), b"needs-space")

    def no_space(_dst_handle, _buf, _n):
        raise fsmove.Win32Failure(112)

    monkeypatch.setattr(fsmove, "_write_all", no_space)
    monkeypatch.setattr(fsmove, "_same_volume", lambda a, b: False)  # 模拟跨盘复制路径
    app._move_file(src, "数学")

    assert len(app.shown) == 1
    spec = app.shown[0]
    assert spec["title"] == "没能移过去"
    assert spec["hint"] == "目标磁盘空间不足，清理后再点一次就好"
    assert "磁盘空间不足" in spec["body"][2]
    assert read(src) == b"needs-space"
    assert app._archiving == {}


def test_move_file_error_bubble_offers_custom_root_button_text(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)
    src = write(os.path.join(app.desktop, "a.docx"), b"x")
    handle = hold_open(src)
    try:
        app._move_file(src, "数学")
    finally:
        release_handle(handle)
    buttons = {b["id"]: b["text"] for b in app.shown[0]["buttons"]}
    assert buttons["open"] == "打开科目位置"  # 配置了自定义科目根目录


def test_same_source_concurrent_move_file_only_archives_once(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)
    data = b"concurrent-payload-" * 4000
    src = write(os.path.join(app.desktop, "并发作业.docx"), data)
    entered = threading.Event()
    release = threading.Event()
    real_copy = fsmove._copy_and_hash

    def slow_copy(src_handle, dst_handle):
        entered.set()
        assert release.wait(5.0)
        return real_copy(src_handle, dst_handle)

    monkeypatch.setattr(fsmove, "_copy_and_hash", slow_copy)
    monkeypatch.setattr(fsmove, "_same_volume", lambda a, b: False)  # 模拟跨盘复制路径

    t1 = threading.Thread(target=app._move_file, args=(src, "数学"))
    t1.start()
    assert entered.wait(5.0)
    t0 = time.time()
    app._move_file(src, "数学")  # 第二次触发：应立即跳过，不等待第一次完成
    assert time.time() - t0 < 1.0
    assert app.shown == []  # 第二次触发没有弹任何气泡
    assert len(app._archiving) == 1
    release.set()
    t1.join(10.0)
    assert not t1.is_alive()

    target = os.path.join(app.cfg["subjects_root"], "数学", "并发作业.docx")
    assert read(target) == data
    assert not os.path.exists(src)
    assert names_in(os.path.join(app.cfg["subjects_root"], "数学")) == ["并发作业.docx"]
    assert len(app.shown) == 1 and app.shown[0]["title"] == "搞定啦！"
    assert len(config.load_history()) == 1
    assert app.watcher.acked == ["并发作业.docx"]
    assert app._archiving == {}


# ---------------------------------------------------------------- 等待归档结束
def test_wait_archives_done_times_out_then_returns_when_released(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)
    entry, key = app._claim_source(os.path.join(app.desktop, "in-flight.docx"))

    t0 = time.time()
    assert app._wait_archives_done(timeout=0.25) is False
    assert time.time() - t0 >= 0.2

    def release_later():
        time.sleep(0.3)
        app._release_source(key, entry)

    threading.Thread(target=release_later).start()
    t0 = time.time()
    assert app._wait_archives_done(timeout=3.0) is True
    elapsed = time.time() - t0
    assert 0.2 <= elapsed < 2.5
    assert app._wait_archives_done(timeout=0.1) is True  # 已无进行中的归档
    assert entry["event"].is_set()


def test_claim_and_release_are_reentrant_safe(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)
    src = os.path.join(app.desktop, "same.docx")
    e1, k1 = app._claim_source(src)
    e2, k2 = app._claim_source(os.path.join(app.desktop, ".", "SAME.DOCX"))
    assert e1 is not None and e2 is None and k1 == k2  # 路径归一化后视为同一文件
    app._release_source(k1, e1)
    app._release_source(k1, e1)  # 重复释放不报错
    assert app._archiving == {}
    e3, _k3 = app._claim_source(src)
    assert e3 is not None


# ---------------------------------------------------------------- 批量归档
def test_archive_all_counts_done_fail_skipped_and_releases_claims(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)
    ok_src = write(os.path.join(app.desktop, "数学作业.docx"), b"ok-1")
    busy_src = write(os.path.join(app.desktop, "物理作业.docx"), b"busy-2")
    claimed_src = write(os.path.join(app.desktop, "已认领.docx"), b"claimed-3")
    gone_src = write(os.path.join(app.desktop, "已消失.docx"), b"gone-4")
    items = [
        (ok_src, "数学作业.docx", "数学", "桌面"),
        (busy_src, "物理作业.docx", "物理", "桌面"),
        (claimed_src, "已认领.docx", "数学", "桌面"),
        (gone_src, "已消失.docx", "数学", "桌面"),
    ]
    other_entry, other_key = app._claim_source(claimed_src)  # 模拟另一个工作线程正在处理
    os.remove(gone_src)  # 模拟扫描之后、归档之前文件被移走

    handle = hold_open(busy_src)
    try:
        app._archive_all(items)
    finally:
        release_handle(handle)

    assert len(app.shown) == 1
    spec = app.shown[0]
    assert spec["title"] == "批量归档完成"
    assert spec["body"] == [
        "成功归档 1 个文件",
        "有 1 个没能移动",
        "有 2 个已处理过或已不在，自动跳过",
    ]
    assert "打开科目文件夹位置可以检查一下" == spec["hint"]
    assert read(os.path.join(app.cfg["subjects_root"], "数学", "数学作业.docx")) == b"ok-1"
    assert not os.path.exists(ok_src)
    assert read(busy_src) == b"busy-2"  # 失败的源文件保留
    assert read(claimed_src) == b"claimed-3"  # 被别处认领的没有被动过
    # 其余认领都已释放，只留下模拟其他线程的那一个
    assert list(app._archiving.keys()) == [other_key]
    app._release_source(other_key, other_entry)
    assert app._archiving == {}


def test_archive_all_with_unknown_hands_summary_to_picker_callback(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)
    src = write(os.path.join(app.desktop, "数学作业.docx"), b"ok-1")
    picked = []

    def fake_then_pick(unknown, on_done=None):
        picked.append((unknown, on_done))

    app._archive_all([(src, "数学作业.docx", "数学", "桌面")],
                     unknown=[("x.docx", "桌面")], then_pick=fake_then_pick)

    assert app.shown == []  # 还有认不出的文件：先不弹汇总
    assert len(app._ui_q.queue) == 1
    fn = app._ui_q.get_nowait()
    fn()  # 模拟 UI 线程执行投递的收尾
    assert len(picked) == 1
    unknown, on_done = picked[0]
    assert unknown == [("x.docx", "桌面")]
    assert callable(on_done)
    on_done()
    assert app.shown[-1]["title"] == "批量归档完成"
    assert app.shown[-1]["body"] == ["成功归档 1 个文件"]


# ---------------------------------------------------------------- 启动清理遗留分片
def test_cleanup_stale_parts_uses_custom_subject_root_only(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)
    root = app.cfg["subjects_root"]
    old = 1_000_000_000

    stale_custom = write(os.path.join(root, "数学", "cdm-stale.cdmpart"), b"stale-part")
    os.utime(stale_custom, (old, old))
    fresh_custom = write(os.path.join(root, "cdm-fresh.cdmpart"), b"fresh-part")
    normal_custom = write(os.path.join(root, "物理", "正常作业.docx"), b"normal")
    desktop_stale = write(os.path.join(app.desktop, "数学", "cdm-desktop-old.cdmpart"), b"desktop-part")
    os.utime(desktop_stale, (old, old))

    removed = app._cleanup_stale_parts()

    # 启动时本进程尚无写入者：残留分片不论新旧都清掉
    assert removed == 2
    assert not os.path.exists(stale_custom)
    assert not os.path.exists(fresh_custom) and os.path.exists(normal_custom)
    assert os.path.exists(desktop_stale)  # 自定义科目位置后，桌面上的旧分片不在清理范围
