# -*- coding: utf-8 -*-
"""DesktopWatcher 稳定性判定与线程行为的单元测试。

用注入的假时钟直接驱动 ``_tick``，精确验证：最小稳定时间、按大小加长等待、
持续写入/追加时永不强报（哪怕超过旧的 300 秒上限）、0 字节文件、同大小内容变化、
同名替换、暂停/恢复、目录不可用、acknowledge 只影响单个文件、以及真实线程启停。
"""
import os
import threading
import time

from dsr import desktopwatch
from dsr.desktopwatch import DesktopWatcher, stable_window


class Clock:
    def __init__(self, start=1000.0):
        self.t = float(start)

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += float(seconds)
        return self.t


def touch_bytes(path, data):
    with open(path, "wb") as f:
        f.write(data)


def make_watcher(directory, clock, on_new=None, on_error=None):
    return DesktopWatcher(str(directory), interval=0.05,
                          on_new_file=on_new, on_error=on_error, clock=clock)


def tick(w, clock, seconds=1.0):
    clock.advance(seconds)
    return [(os.path.basename(p), size) for p, size, _m in w._tick()]


# ---------------------------------------------------------------- 纯函数
def test_stable_window_grows_with_file_size():
    MB = 1024 * 1024
    assert stable_window(0) == 2.0
    assert stable_window(10) == 2.0
    assert stable_window(MB - 1) == 2.0
    assert stable_window(MB) == 3.0
    assert stable_window(8 * MB - 1) == 3.0
    assert stable_window(8 * MB) == 4.0
    assert stable_window(64 * MB - 1) == 4.0
    assert stable_window(64 * MB) == 8.0
    assert stable_window(10 ** 12) == 8.0
    # 旧实现里的「采样 2 次」「300 秒强报」常量必须不存在
    assert not hasattr(desktopwatch, "FORCE_AFTER")
    assert not hasattr(desktopwatch, "SAMPLE_TIMES")


# ---------------------------------------------------------------- 基本稳定判定
def test_existing_files_at_start_are_baseline_not_reported(tmp_path):
    d = tmp_path / "desk"
    d.mkdir()
    touch_bytes(d / "旧文件.docx", b"old")
    clock = Clock()
    events = []
    w = make_watcher(d, clock, on_new=lambda p, s, m: events.append(p))
    w._prime()
    for _ in range(5):
        tick(w, clock, 1.0)
    assert events == []


def test_new_file_waits_for_minimum_hits_and_window_then_reports_once(tmp_path):
    d = tmp_path / "desk"
    d.mkdir()
    clock = Clock()
    events = []
    w = make_watcher(d, clock, on_new=lambda p, s, m: events.append((os.path.basename(p), s)))
    w._prime()
    touch_bytes(d / "a.txt", b"hello")
    assert tick(w, clock, 1.0) == []   # 第 1 次看到：hits=1
    assert tick(w, clock, 1.0) == []   # hits=2，但只稳定了 1 秒 < 2 秒
    assert tick(w, clock, 1.0) == [("a.txt", 5)]  # hits=3，稳定满 2 秒
    assert events == [("a.txt", 5)]
    for _ in range(3):
        assert tick(w, clock, 1.0) == []  # 只上报一次
    assert len(events) == 1


def test_zero_byte_file_waits_for_content(tmp_path):
    d = tmp_path / "desk"
    d.mkdir()
    clock = Clock()
    w = make_watcher(d, clock)
    w._prime()
    (d / "empty.txt").write_bytes(b"")
    for _ in range(6):
        assert tick(w, clock, 1.0) == []
    touch_bytes(d / "empty.txt", b"now-has-content")
    assert tick(w, clock, 1.0) == []
    assert tick(w, clock, 1.0) == []
    assert tick(w, clock, 1.0) == [("empty.txt", 15)]


def test_file_still_being_written_is_never_force_reported(tmp_path):
    """持续追加写入超过旧的 300 秒上限也绝不强报；停笔并稳定后才提醒一次。"""
    d = tmp_path / "desk"
    d.mkdir()
    clock = Clock()
    w = make_watcher(d, clock)
    w._prime()
    target = d / "slow-copy.pptx"
    touch_bytes(target, b"chunk-0|")
    assert tick(w, clock, 1.0) == []
    for i in range(1, 321):  # 累计 320 秒仍在变化
        with open(target, "ab") as f:
            f.write(("chunk-%d|" % i).encode())
        assert tick(w, clock, 1.0) == []
    # 写完了：连续观测一致且距最后一次变化满 2 秒后才提醒
    assert tick(w, clock, 1.0) == []  # 距最后变化 1 秒
    expected_size = os.path.getsize(target)
    assert tick(w, clock, 1.0) == [("slow-copy.pptx", expected_size)]  # 距最后变化 2 秒
    assert tick(w, clock, 1.0) == []


def test_large_file_gets_longer_stable_window(tmp_path):
    d = tmp_path / "desk"
    d.mkdir()
    clock = Clock()
    w = make_watcher(d, clock)
    w._prime()
    f = d / "video.mp4"
    with open(f, "wb") as fh:
        fh.truncate(2 * 1024 * 1024)  # 2 MiB -> 窗口 3 秒
    assert tick(w, clock, 1.0) == []  # hits=1
    assert tick(w, clock, 1.0) == []  # hits=2 elapsed=1
    assert tick(w, clock, 1.0) == []  # hits=3 elapsed=2 < 3
    assert tick(w, clock, 1.0) == [("video.mp4", 2 * 1024 * 1024)]  # elapsed=3

    d2 = tmp_path / "desk2"
    d2.mkdir()
    clock2 = Clock()
    w2 = make_watcher(d2, clock2)
    w2._prime()
    g = d2 / "installer.exe"
    with open(g, "wb") as fh:
        fh.truncate(10 * 1024 * 1024)  # 10 MiB -> 窗口 4 秒
    for _ in range(4):  # elapsed 1,2,3 均不应上报
        assert tick(w2, clock2, 1.0) == []
    assert tick(w2, clock2, 1.0) == [("installer.exe", 10 * 1024 * 1024)]  # elapsed=4


# ---------------------------------------------------------------- 变化检测
def test_same_size_content_change_is_detected(tmp_path):
    d = tmp_path / "desk"
    d.mkdir()
    clock = Clock()
    w = make_watcher(d, clock)
    w._prime()
    f = d / "doc.txt"
    touch_bytes(f, b"AAAA")
    for _ in range(3):
        tick(w, clock, 1.0)
    assert os.path.getsize(f) == 4

    # 大小不变，只改内容和时间戳
    st = os.stat(f)
    touch_bytes(f, b"BBBB")
    later = max(time.time_ns(), st.st_mtime_ns + 50_000_000, st.st_ctime_ns + 50_000_000)
    os.utime(f, ns=(later, later))
    assert tick(w, clock, 1.0) == []   # 重新进入观察期
    assert tick(w, clock, 1.0) == []
    assert tick(w, clock, 1.0) == [("doc.txt", 4)]  # 重新提醒


def test_replaced_same_name_file_is_detected(tmp_path):
    d = tmp_path / "desk"
    d.mkdir()
    clock = Clock()
    w = make_watcher(d, clock)
    w._prime()
    f = d / "同名.docx"
    touch_bytes(f, b"first-version")
    for _ in range(3):
        tick(w, clock, 1.0)
    old_ns = os.stat(f).st_mtime_ns

    os.remove(f)
    touch_bytes(f, b"second-version")  # 同名但换了文件
    new_ns = max(time.time_ns(), old_ns + 100_000_000)
    os.utime(f, ns=(new_ns, new_ns))
    assert tick(w, clock, 1.0) == []
    assert tick(w, clock, 1.0) == []
    assert tick(w, clock, 1.0) == [("同名.docx", len(b"second-version"))]


def test_ignored_files_are_not_reported(tmp_path):
    d = tmp_path / "desk"
    d.mkdir()
    clock = Clock()
    w = make_watcher(d, clock)
    w._prime()
    for name in ("~$临时.docx", "下载中.crdownload", "x.tmp", "foo.part", "快捷方式.lnk", "desktop.ini"):
        touch_bytes(d / name, b"ignored")
    for _ in range(4):
        assert tick(w, clock, 1.0) == []


# ---------------------------------------------------------------- 暂停 / 目录异常
def test_pause_discards_pending_and_resume_uses_new_baseline(tmp_path):
    d = tmp_path / "desk"
    d.mkdir()
    clock = Clock()
    w = make_watcher(d, clock)
    w._prime()
    touch_bytes(d / "a.txt", b"pending-then-paused")
    tick(w, clock, 1.0)  # 进入待稳定队列
    assert "a.txt" in w._pending
    w.set_paused(True)
    assert w.paused is True
    assert tick(w, clock, 1.0) == []
    assert w._pending == {}
    assert tick(w, clock, 5.0) == []
    w.set_paused(False)
    for _ in range(4):
        assert tick(w, clock, 1.0) == []  # 暂停期间已在桌面上的文件不补报
    touch_bytes(d / "b.txt", b"new-after-resume")
    for _ in range(3):
        tick(w, clock, 1.0)
    assert os.path.exists(d / "b.txt")


def test_directory_temporarily_unavailable_keeps_baseline(tmp_path):
    d = tmp_path / "desk"
    d.mkdir()
    clock = Clock()
    errors = []
    w = make_watcher(d, clock, on_error=errors.append)
    w._prime()
    touch_bytes(d / "f.txt", b"already-known")
    for _ in range(3):
        tick(w, clock, 1.0)
    known_before = dict(w._known)

    backup = tmp_path / "desk-moved"
    os.rename(d, backup)  # 例如 U 盘被拔 / 网络盘断开
    assert tick(w, clock, 1.0) == []
    assert len(errors) >= 1
    assert w._known == known_before  # 旧基线保留，不把文件当作消失

    os.rename(backup, d)
    touch_bytes(d / "g.txt", b"brand-new")
    assert tick(w, clock, 1.0) == []
    assert tick(w, clock, 1.0) == []
    assert tick(w, clock, 1.0) == [("g.txt", 9)]  # 只有新文件被提醒
    assert w._known.get("f.txt") is not None


# ---------------------------------------------------------------- 应用登记
def test_acknowledge_only_removes_that_one_file(tmp_path):
    d = tmp_path / "desk"
    d.mkdir()
    clock = Clock()
    w = make_watcher(d, clock)
    w._prime()
    touch_bytes(d / "a.txt", b"aaa")
    touch_bytes(d / "b.txt", b"bbb")
    assert tick(w, clock, 1.0) == []  # 两个都进入待稳定
    assert set(w._pending) == {"a.txt", "b.txt"}

    w.acknowledge("a.txt")

    assert "a.txt" not in w._pending
    assert "b.txt" in w._pending
    assert tick(w, clock, 1.0) == []
    assert tick(w, clock, 1.0) == [("b.txt", 3)]
    assert tick(w, clock, 1.0) == []  # a.txt 没有被重新提醒


def test_acknowledge_removed_file_drops_it_from_baseline(tmp_path):
    d = tmp_path / "desk"
    d.mkdir()
    clock = Clock()
    w = make_watcher(d, clock)
    w._prime()
    f = d / "a.txt"
    touch_bytes(f, b"aaa")
    tick(w, clock, 1.0)
    os.remove(f)
    w.acknowledge("a.txt")
    assert "a.txt" not in w._known and "a.txt" not in w._pending
    # 之后同名的新文件仍然应该被当作新文件提醒
    touch_bytes(f, b"new-file-same-name")
    for _ in range(3):
        got = tick(w, clock, 1.0)
    assert got == [("a.txt", len(b"new-file-same-name"))]


def test_callback_can_call_watcher_methods_without_deadlock(tmp_path):
    d = tmp_path / "desk"
    d.mkdir()
    clock = Clock()
    results = []
    holder = {}

    def on_new(p, s, m):
        name = os.path.basename(p)
        results.append(holder["w"].register_reminder(name))
        holder["w"].acknowledge(name)

    w = make_watcher(d, clock, on_new=on_new)
    holder["w"] = w
    w._prime()
    touch_bytes(d / "a.txt", b"hello")
    tick(w, clock, 1.0)
    tick(w, clock, 1.0)
    assert tick(w, clock, 1.0) == [("a.txt", 5)]
    assert results == [True]
    assert w._pending == {}


# ---------------------------------------------------------------- 真实线程
def test_thread_primes_detects_and_stops_cleanly(tmp_path):
    d = tmp_path / "desk"
    d.mkdir()
    touch_bytes(d / "pre-existing.txt", b"old")
    events = []
    got = threading.Event()

    def on_new(p, s, m):
        events.append(os.path.basename(p))
        got.set()

    w = DesktopWatcher(str(d), interval=0.2, on_new_file=on_new)
    # 停止事件必须是独立名字，threading.Thread 的 _stop 方法不能被覆盖
    assert isinstance(w._stop_event, threading.Event)
    assert "stop" not in w.__dict__  # stop 仍是 Thread 上的可调用方法，没有被实例属性遮蔽
    assert callable(w.stop)
    assert not isinstance(getattr(w, "stop"), threading.Event)

    w.start()
    try:
        assert w.primes_done.wait(3.0)
        time.sleep(0.7)
        assert events == []  # 启动前就在桌面上的文件不提醒
        touch_bytes(d / "new.docx", b"new-content")
        assert got.wait(8.0), "新文件在稳定窗口后应被上报"
        assert events == ["new.docx"]
        assert w.is_alive()
    finally:
        t0 = time.time()
        w.stop()
        w.join(3.0)
    assert not w.is_alive()
    assert time.time() - t0 < 2.5


def test_two_watch_directories_report_concurrently(tmp_path):
    d1 = tmp_path / "desktop"
    d2 = tmp_path / "downloads"
    d1.mkdir()
    d2.mkdir()
    seen = []
    lock = threading.Lock()
    both = threading.Event()

    def make_cb(tag):
        def cb(p, s, m):
            with lock:
                seen.append((tag, os.path.basename(p)))
                if len(seen) >= 2:
                    both.set()
        return cb

    w1 = DesktopWatcher(str(d1), interval=0.2, on_new_file=make_cb("桌面"))
    w2 = DesktopWatcher(str(d2), interval=0.2, on_new_file=make_cb("下载"))
    w1.start()
    w2.start()
    try:
        assert w1.primes_done.wait(3.0) and w2.primes_done.wait(3.0)
        touch_bytes(d1 / "作业.docx", b"from-desktop")
        touch_bytes(d2 / "作业.docx", b"from-downloads")
        assert both.wait(10.0), "两个监视目录应同时上报各自的新文件"
    finally:
        w1.stop()
        w2.stop()
        w1.join(3.0)
        w2.join(3.0)
    assert ("桌面", "作业.docx") in seen
    assert ("下载", "作业.docx") in seen
    assert not w1.is_alive() and not w2.is_alive()
