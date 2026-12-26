# -*- coding: utf-8 -*-
"""第 10 项：usbscan 索引增加 mtime 比对；限制同一磁盘的整盘重扫频率。"""
import inspect
import os
import types

import pytest

from dsr import usbscan


def touch(path, content, mtime):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    os.utime(path, (mtime, mtime))
    return path


@pytest.fixture
def drive(tmp_path, monkeypatch):
    """一个假的「U 盘」根目录 + 可控时钟；索引缓存清空。"""
    root = tmp_path / "usb"
    root.mkdir()
    clock = {"now": 5000.0}
    monkeypatch.setattr(usbscan, "time", types.SimpleNamespace(time=lambda: clock["now"]))
    monkeypatch.setattr(usbscan, "removable_roots", lambda: [str(root)])
    usbscan.invalidate()
    yield root, clock
    usbscan.invalidate()


def test_mtime_must_match_name_and_size(drive):
    root, _clock = drive
    src = touch(root / "资料" / "第三单元练习.docx", b"hello usb!", 1700000000)
    # 同名同大小且 mtime 吻合 → 认为是 U 盘来源
    assert usbscan.find_source("第三单元练习.docx", 10, 1700000000) == (str(root), str(src))
    # 同名同大小但 mtime 对不上（是另一个文件）→ 不能误判成来自 U 盘
    assert usbscan.find_source("第三单元练习.docx", 10, 1700000600) == (None, None)
    # 不提供 mtime 时无法确认，不冒充来源
    assert usbscan.find_source("第三单元练习.docx", 10) == (None, None)


def test_mtime_tolerates_fat_two_second_granularity(drive):
    root, _clock = drive
    src = touch(root / "a.txt", b"abc", 1700000000)
    # FAT 时间戳 2 秒粒度：±1 秒内视为同一时间
    assert usbscan.find_source("a.txt", 3, 1700000001)[1] == str(src)
    assert usbscan.find_source("a.txt", 3, 1699999999)[1] == str(src)
    assert usbscan.find_source("a.txt", 3, 1700000004) == (None, None)


def test_same_name_and_size_with_different_mtimes_all_indexed(drive):
    root, _clock = drive
    older = touch(root / "班1" / "作业.xlsx", b"1111", 1600000000)
    newer = touch(root / "班2" / "作业.xlsx", b"2222", 1600000100)
    assert usbscan.find_source("作业.xlsx", 4, 1600000000)[1] == str(older)
    assert usbscan.find_source("作业.xlsx", 4, 1600000100)[1] == str(newer)
    assert usbscan.find_source("作业.xlsx", 4, 1600000500) == (None, None)


def test_full_rescan_is_rate_limited_and_cached_until_ttl(drive, monkeypatch):
    root, clock = drive
    calls = []
    real_scan = usbscan._index_drive

    def counting_scan(r, *a, **kw):
        calls.append(r)
        return real_scan(r, *a, **kw)

    monkeypatch.setattr(usbscan, "_index_drive", counting_scan)

    # 刚扫过之后短时间内反复查找一个不存在的文件：不应反复整盘重扫
    assert usbscan.find_source("不存在.docx", 1, 1700000000) == (None, None)
    assert len(calls) == 1
    for _ in range(10):
        clock["now"] += 1.0
        assert usbscan.find_source("不存在.docx", 1, 1700000000) == (None, None)
    assert len(calls) == 1

    # 过了重扫最小间隔、但还在缓存 TTL 内：只有「未命中后的强制刷新」会再扫一次
    clock["now"] += usbscan.RESCAN_MIN_INTERVAL
    assert usbscan.find_source("不存在.docx", 1, 1700000000) == (None, None)
    assert len(calls) == 2

    # 缓存 TTL 过期后：普通查找也会重新整盘扫描
    clock["now"] += usbscan.CACHE_TTL + 1
    assert usbscan.find_source("不存在.docx", 1, 1700000000) == (None, None)
    assert len(calls) == 3


def test_new_usb_file_found_after_interval_not_before(drive, monkeypatch):
    root, clock = drive
    assert usbscan.find_source("新文件.pdf", 5, 1700000000) == (None, None)
    created = touch(root / "新文件.pdf", b"12345", 1700000000)
    # 还在最小重扫间隔内：不重扫，暂未发现
    clock["now"] += 5.0
    assert usbscan.find_source("新文件.pdf", 5, 1700000000) == (None, None)
    # 超过间隔后允许重扫并命中
    clock["now"] += usbscan.RESCAN_MIN_INTERVAL
    assert usbscan.find_source("新文件.pdf", 5, 1700000000) == (str(root), str(created))


def test_app_passes_mtime_when_looking_up_usb_source():
    from dsr.app import App
    src = inspect.getsource(App._handle_new_file)
    assert "usbscan.find_source(name, size, mtime)" in src
