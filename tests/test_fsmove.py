# -*- coding: utf-8 -*-
"""fsmove 安全归档的单元测试。

覆盖：正常/大文件/特殊文件名归档、重名顺延与不覆盖、候选耗尽、临时文件冲突、
复制中修改、校验后修改、校验失败、复制异常、磁盘满、源文件被占用、删除失败回滚、
目标目录不可访问、只读源文件、遗留临时文件清理，以及多线程并发归档。
所有用例都校验归档后的文件内容（SHA-256），而不只是「文件存在」。
"""
import ctypes
import errno
import hashlib
import os
import stat
import threading
from ctypes import wintypes
from pathlib import Path

import pytest

from conftest import hold_open, release_handle
from dsr import fsmove


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def names_in(directory):
    return sorted(os.listdir(directory))


def make_file(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def bump_mtime_via_handle(handle, delta_seconds=5.0):
    """在同一句柄上把「最后修改时间」往后拨，模拟复制期间源文件的元数据变化。"""
    snap = fsmove._snapshot_handle(handle)
    ticks = (snap.mtime_ns + int(delta_seconds * 1e9)) // 100 + fsmove._EPOCH_AS_FILETIME
    ft = wintypes.FILETIME()
    ft.dwLowDateTime = ticks & 0xFFFFFFFF
    ft.dwHighDateTime = (ticks >> 32) & 0xFFFFFFFF
    assert fsmove._k32.SetFileTime(handle, None, None, ctypes.byref(ft))


@pytest.fixture(autouse=True)
def _clean(fsmove_clean):
    yield


@pytest.fixture(autouse=True)
def _force_cross_volume_copy(tmp_path, monkeypatch):
    """本文件原有用例覆盖的是「跨盘复制 + 校验」路径：强制按跨盘处理。

    真实同盘改名路径的用例在 test_fsmove_item2.py 中单独覆盖。
    """
    monkeypatch.setattr(fsmove, "_same_volume", lambda a, b: False)


# ---------------------------------------------------------------- 正常归档
def test_normal_archive_verifies_content_and_removes_source(tmp_path):
    data = b"hello archive \x00\x01\xff" * 100
    src = make_file(tmp_path / "桌面" / "第三单元数学测试卷.docx", data)
    dst = tmp_path / "科目" / "数学"
    logs = []
    target = fsmove.archive_to(src, dst, log=logs.append)

    assert target == os.path.join(dst, "第三单元数学测试卷.docx")
    assert os.path.isfile(target)
    assert not os.path.exists(src)
    assert sha256_file(target) == hashlib.sha256(data).hexdigest()
    with open(target, "rb") as f:
        assert f.read() == data
    # 临时分片已全部消失，目标目录里只有正式文件
    assert names_in(dst) == ["第三单元数学测试卷.docx"]
    # 完整 SHA-256 写进了日志
    joined = "\n".join(logs)
    assert "SHA-256" in joined
    assert hashlib.sha256(data).hexdigest() in joined
    assert not fsmove._PENDING_TARGETS and not fsmove._ACTIVE_PARTS


def test_archive_creates_missing_subject_directory(tmp_path):
    src = make_file(tmp_path / "src_a.pdf", b"%PDF-1.4 demo")
    dst = tmp_path / "学科" / "物理" / "电学"
    target = fsmove.archive_to(src, dst)
    assert os.path.dirname(target) == str(dst)
    with open(target, "rb") as f:
        assert f.read() == b"%PDF-1.4 demo"
    assert not src.exists()


def test_archive_large_file_uses_chunked_copy_and_full_hash(tmp_path):
    data = bytes(range(256)) * (5 * 1024 * 1024 // 256)  # 5 MiB
    src = make_file(tmp_path / "大文件.bin", data)
    target = fsmove.archive_to(src, tmp_path / "dst")
    assert os.path.getsize(target) == len(data)
    assert sha256_file(target) == hashlib.sha256(data).hexdigest()
    assert not src.exists()
    assert names_in(tmp_path / "dst") == ["大文件.bin"]


def test_mtime_is_preserved(tmp_path):
    src = make_file(tmp_path / "a.txt", b"mtime test")
    old_ns = 1_500_000_000_123_456_700
    os.utime(src, ns=(old_ns, old_ns))
    target = fsmove.archive_to(src, tmp_path / "dst")
    got = os.stat(target).st_mtime_ns
    assert abs(got - old_ns) < 1000  # NTFS 100ns 精度


def test_unicode_spaces_special_and_long_names(tmp_path):
    name = "高一（上） 数学 测试 [A#1] & 50% + 复习要点——最终版.docx"
    src = make_file(tmp_path / "src" / name, b"special-name-content")
    first = fsmove.archive_to(src, tmp_path / "dst")
    assert os.path.basename(first) == name
    with open(first, "rb") as f:
        assert f.read() == b"special-name-content"

    long_name = "很长的文件名" * 20 + ".pdf"  # 约 140 个字符
    src2 = make_file(tmp_path / "src" / long_name, b"long-name")
    second = fsmove.archive_to(src2, tmp_path / "dst")
    assert os.path.basename(second) == long_name
    with open(second, "rb") as f:
        assert f.read() == b"long-name"


# ---------------------------------------------------------------- 不覆盖 / 重名
def test_existing_same_name_files_are_never_overwritten(tmp_path):
    dst = tmp_path / "dst"
    make_file(dst / "作业.pdf", b"old-1")
    make_file(dst / "作业 (2).pdf", b"old-2")
    src = make_file(tmp_path / "作业.pdf", b"new-content")

    target = fsmove.archive_to(src, dst)

    assert os.path.basename(target) == "作业 (3).pdf"
    with open(dst / "作业.pdf", "rb") as f:
        assert f.read() == b"old-1"
    with open(dst / "作业 (2).pdf", "rb") as f:
        assert f.read() == b"old-2"
    with open(target, "rb") as f:
        assert f.read() == b"new-content"
    assert not src.exists()
    assert names_in(dst) == ["作业 (2).pdf", "作业 (3).pdf", "作业.pdf"]


def test_move_to_exact_existing_target_raises_and_keeps_everything(tmp_path):
    dst = tmp_path / "dst"
    make_file(dst / "a.pdf", b"existing")
    src = make_file(tmp_path / "a.pdf", b"incoming")

    with pytest.raises(fsmove.TargetExistsError) as ei:
        fsmove.move(src, dst / "a.pdf")

    assert ei.value.kind == "exists"
    with open(dst / "a.pdf", "rb") as f:
        assert f.read() == b"existing"
    with open(src, "rb") as f:
        assert f.read() == b"incoming"
    assert names_in(dst) == ["a.pdf"]
    assert not fsmove._PENDING_TARGETS and not fsmove._ACTIVE_PARTS


def test_all_candidate_names_occupied_raises_and_keeps_source(tmp_path, monkeypatch):
    monkeypatch.setattr(fsmove, "MAX_NAME_ATTEMPTS", 3)
    dst = tmp_path / "dst"
    for name in ("a.pdf", "a (2).pdf", "a (3).pdf"):
        make_file(dst / name, b"occupied:" + name.encode())
    src = make_file(tmp_path / "a.pdf", b"incoming")

    with pytest.raises(fsmove.TargetNameExhaustedError) as ei:
        fsmove.archive_to(src, dst)
    assert ei.value.kind == "exists"
    assert "3" in str(ei.value)
    with open(src, "rb") as f:
        assert f.read() == b"incoming"
    assert names_in(dst) == ["a (2).pdf", "a (3).pdf", "a.pdf"]
    assert not fsmove._PENDING_TARGETS and not fsmove._ACTIVE_PARTS

    # unique_target 查询同样不允许返回已存在的路径
    with pytest.raises(fsmove.TargetNameExhaustedError):
        fsmove.unique_target(dst, "a.pdf", max_attempts=3)


# ---------------------------------------------------------------- 临时文件
def test_temp_name_collision_retries_without_touching_existing_part(tmp_path, monkeypatch):
    dst = tmp_path / "dst"
    os.makedirs(dst)
    pre = dst / "cdm-dup.cdmpart"
    pre.write_bytes(b"pre-existing-part")
    tokens = iter(["dup", "dup", "unique-ok"])
    monkeypatch.setattr(fsmove, "_part_token", lambda: next(tokens))
    src = make_file(tmp_path / "a.txt", b"temp-collision")

    target = fsmove.archive_to(src, dst)

    assert os.path.basename(target) == "a.txt"
    with open(target, "rb") as f:
        assert f.read() == b"temp-collision"
    assert pre.read_bytes() == b"pre-existing-part"
    assert names_in(dst) == ["a.txt", "cdm-dup.cdmpart"]


def test_temp_name_exhausted_fails_cleanly_and_keeps_source(tmp_path, monkeypatch):
    dst = tmp_path / "dst"
    os.makedirs(dst)
    pre = dst / "cdm-same.cdmpart"
    pre.write_bytes(b"occupied")
    monkeypatch.setattr(fsmove, "TEMP_NAME_ATTEMPTS", 3)
    monkeypatch.setattr(fsmove, "_part_token", lambda: "same")
    src = make_file(tmp_path / "a.txt", b"source-kept")

    with pytest.raises(fsmove.MoveError) as ei:
        fsmove.archive_to(src, dst)

    assert ei.value.kind == "temp_conflict"
    assert "临时文件" in str(ei.value)
    with open(src, "rb") as f:
        assert f.read() == b"source-kept"
    assert pre.read_bytes() == b"occupied"
    assert names_in(dst) == ["cdm-same.cdmpart"]
    assert not fsmove._PENDING_TARGETS and not fsmove._ACTIVE_PARTS


# ---------------------------------------------------------------- 修改 / 校验 / 异常
def test_source_changed_during_copy_is_detected_source_kept(tmp_path, monkeypatch):
    src = make_file(tmp_path / "changing.docx", b"version-1" * 1000)
    dst = tmp_path / "dst"
    real_copy = fsmove._copy_and_hash

    def copy_then_touch(src_handle, dst_handle):
        res = real_copy(src_handle, dst_handle)
        bump_mtime_via_handle(src_handle)
        return res

    monkeypatch.setattr(fsmove, "_copy_and_hash", copy_then_touch)

    with pytest.raises(fsmove.MoveError) as ei:
        fsmove.archive_to(src, dst)

    assert ei.value.kind == "changed"
    assert "原文件" in str(ei.value)
    with open(src, "rb") as f:
        assert f.read() == b"version-1" * 1000
    assert not dst.exists() or names_in(dst) == []
    assert not fsmove._PENDING_TARGETS and not fsmove._ACTIVE_PARTS


def test_source_changed_after_verification_rolls_back_published_target(tmp_path, monkeypatch):
    src = make_file(tmp_path / "changing2.docx", b"version-1" * 2000)
    dst = tmp_path / "dst"
    real_hash = fsmove._hash_handle
    calls = {"n": 0}

    def tampered_second_source_hash(handle):
        calls["n"] += 1
        size, digest = real_hash(handle)
        if calls["n"] == 3:  # 1=临时文件, 2=已发布目标, 3=删除前复查源文件
            return size, "0" * 64
        return size, digest

    monkeypatch.setattr(fsmove, "_hash_handle", tampered_second_source_hash)

    with pytest.raises(fsmove.MoveError) as ei:
        fsmove.archive_to(src, dst)

    assert ei.value.kind == "changed"
    assert calls["n"] == 3  # 走到了「删除前复查源文件」
    assert "已撤销目标文件" in str(ei.value)
    with open(src, "rb") as f:
        assert f.read() == b"version-1" * 2000
    assert os.path.isdir(dst) and names_in(dst) == []  # 已发布的目标被回滚
    assert not fsmove._PENDING_TARGETS and not fsmove._ACTIVE_PARTS


@pytest.mark.parametrize("bad_call", [1, 2])
def test_verification_failure_leaves_no_archived_file(tmp_path, monkeypatch, bad_call):
    src = make_file(tmp_path / "verify.docx", b"verify-me" * 500)
    dst = tmp_path / "dst"
    real_hash = fsmove._hash_handle
    calls = {"n": 0}

    def bad_hash(handle):
        calls["n"] += 1
        size, digest = real_hash(handle)
        if calls["n"] == bad_call:
            return size, "f" * 64
        return size, digest

    monkeypatch.setattr(fsmove, "_hash_handle", bad_hash)

    with pytest.raises(fsmove.MoveError) as ei:
        fsmove.archive_to(src, dst)

    assert ei.value.kind == "verify"
    assert "SHA-256" in str(ei.value)
    with open(src, "rb") as f:
        assert f.read() == b"verify-me" * 500
    assert names_in(dst) == []  # 既没有正式文件，也没有残留分片


def test_exception_during_copy_cleans_temp_and_keeps_source(tmp_path, monkeypatch):
    src = make_file(tmp_path / "boom.docx", b"x" * 4096)
    dst = tmp_path / "dst"
    real_copy = fsmove._copy_and_hash

    def copy_then_fail(src_handle, dst_handle):
        real_copy(src_handle, dst_handle)
        raise OSError("simulated copy failure")

    monkeypatch.setattr(fsmove, "_copy_and_hash", copy_then_fail)

    with pytest.raises(fsmove.MoveError) as ei:
        fsmove.archive_to(src, dst)

    assert "原文件" in str(ei.value)
    with open(src, "rb") as f:
        assert f.read() == b"x" * 4096
    assert names_in(dst) == []
    assert not fsmove._PENDING_TARGETS and not fsmove._ACTIVE_PARTS


def test_keyboard_interrupt_mid_copy_still_cleans_temp(tmp_path, monkeypatch):
    """模拟归档中途被强行打断：临时分片/句柄必须被 finally 清理，源文件不动。"""
    src = make_file(tmp_path / "interrupt.docx", b"interrupt-data" * 100)
    dst = tmp_path / "dst"

    def copy_then_interrupt(src_handle, dst_handle):
        buf = ctypes.create_string_buffer(b"partial-written")
        fsmove._write_all(dst_handle, buf, 15)
        raise KeyboardInterrupt()

    monkeypatch.setattr(fsmove, "_copy_and_hash", copy_then_interrupt)

    with pytest.raises(KeyboardInterrupt):
        fsmove.archive_to(src, dst)

    with open(src, "rb") as f:
        assert f.read() == b"interrupt-data" * 100
    assert names_in(dst) == []
    assert not fsmove._PENDING_TARGETS and not fsmove._ACTIVE_PARTS


@pytest.mark.parametrize("exc_factory,expected_kind", [
    (lambda: fsmove.Win32Failure(112), "disk_full"),
    (lambda: OSError(errno.ENOSPC, "No space left on device"), "disk_full"),
    (lambda: fsmove.Win32Failure(39), "disk_full"),
])
def test_disk_full_keeps_source_and_cleans_temp(tmp_path, monkeypatch, exc_factory, expected_kind):
    src = make_file(tmp_path / "big.docx", b"need-space" * 1024)
    dst = tmp_path / "dst"

    def write_fail(dst_handle, buf, n):
        raise exc_factory()

    monkeypatch.setattr(fsmove, "_write_all", write_fail)

    with pytest.raises(fsmove.MoveError) as ei:
        fsmove.archive_to(src, dst)

    assert ei.value.kind == expected_kind
    assert "磁盘空间不足" in str(ei.value)
    with open(src, "rb") as f:
        assert f.read() == b"need-space" * 1024
    assert names_in(dst) == []
    assert not fsmove._PENDING_TARGETS and not fsmove._ACTIVE_PARTS


def test_source_held_by_other_program_reports_busy_and_keeps_source(tmp_path):
    src = make_file(tmp_path / "opened.docx", b"opened-by-word")
    dst = tmp_path / "dst"
    handle = hold_open(src)  # 其他程序只读打开、不共享删除
    try:
        with pytest.raises(fsmove.MoveError) as ei:
            fsmove.archive_to(src, dst)
    finally:
        release_handle(handle)

    assert ei.value.kind == "busy"
    assert "占用" in str(ei.value)
    with open(src, "rb") as f:
        assert f.read() == b"opened-by-word"
    assert not dst.exists() or names_in(dst) == []


def test_delete_failure_rolls_back_published_target(tmp_path, monkeypatch):
    src = make_file(tmp_path / "locked-on-delete.docx", b"keep-source")
    dst = tmp_path / "dst"
    monkeypatch.setattr(fsmove, "_delete_source_by_handle", lambda *a, **k: 32)

    with pytest.raises(fsmove.MoveError) as ei:
        fsmove.archive_to(src, dst)

    assert ei.value.kind == "busy"
    assert "无法删除原文件" in str(ei.value)
    assert "已撤销目标文件并保留原文件" in str(ei.value)
    with open(src, "rb") as f:
        assert f.read() == b"keep-source"
    assert names_in(dst) == []  # 刚发布的目标被撤销，不留看似正常的归档
    assert not fsmove._PENDING_TARGETS and not fsmove._ACTIVE_PARTS


def test_destination_is_a_file_or_not_accessible_keeps_source(tmp_path):
    src = make_file(tmp_path / "a.txt", b"data")
    blocker = make_file(tmp_path / "not_a_dir", b"i am a file")

    with pytest.raises(fsmove.MoveError) as ei:
        fsmove.archive_to(src, blocker)

    assert "原文件" in str(ei.value)
    with open(src, "rb") as f:
        assert f.read() == b"data"
    with open(blocker, "rb") as f:
        assert f.read() == b"i am a file"


def test_permission_denied_creating_temp_keeps_source(tmp_path, monkeypatch):
    src = make_file(tmp_path / "a.txt", b"data")
    dst = tmp_path / "dst"

    def deny(dst_dir):
        raise fsmove.Win32Failure(5)

    monkeypatch.setattr(fsmove, "_create_temp", deny)

    with pytest.raises(fsmove.MoveError) as ei:
        fsmove.archive_to(src, dst)

    assert ei.value.kind == "denied"
    assert "没有权限" in str(ei.value)
    with open(src, "rb") as f:
        assert f.read() == b"data"
    assert names_in(dst) == []


def test_missing_source_raises_missing(tmp_path):
    with pytest.raises(fsmove.MoveError) as ei:
        fsmove.archive_to(tmp_path / "nope.docx", tmp_path / "dst")
    assert ei.value.kind == "missing"


def test_readonly_source_can_be_archived(tmp_path):
    src = make_file(tmp_path / "readonly.docx", b"readonly-data")
    os.chmod(src, stat.S_IREAD)
    target = fsmove.archive_to(src, tmp_path / "dst")
    with open(target, "rb") as f:
        assert f.read() == b"readonly-data"
    assert not os.path.exists(src)


# ---------------------------------------------------------------- 遗留临时文件
def test_cleanup_stale_parts_only_removes_old_inactive_parts(tmp_path):
    stale = make_file(tmp_path / "cdm-old.cdmpart", b"stale")
    fresh = make_file(tmp_path / "cdm-fresh.cdmpart", b"fresh")
    active = make_file(tmp_path / "cdm-active.cdmpart", b"active")
    normal = make_file(tmp_path / "normal.docx", b"normal")
    old = 1_000_000_000
    for p in (stale, active):
        os.utime(p, (old, old))

    with fsmove._ALLOC_LOCK:
        fsmove._ACTIVE_PARTS.add(fsmove._key(active))
    try:
        removed = fsmove.cleanup_stale_parts([tmp_path], min_age=1800)
    finally:
        with fsmove._ALLOC_LOCK:
            fsmove._ACTIVE_PARTS.discard(fsmove._key(active))

    assert removed == 1
    assert not os.path.exists(stale)
    assert os.path.exists(fresh) and os.path.exists(active) and os.path.exists(normal)


def test_abandoned_part_from_crash_is_cleaned_and_source_still_archivable(tmp_path):
    """模拟上次归档中途断电：遗留 .cdmpart 不影响后续启动清理与重新归档。"""
    dst = tmp_path / "dst"
    make_file(dst / "cdm-crashed-run.cdmpart", b"half-written")
    old = 1_000_000_000
    os.utime(dst / "cdm-crashed-run.cdmpart", (old, old))
    src = make_file(tmp_path / "a.docx", b"real-content")

    assert fsmove.cleanup_stale_parts([dst], min_age=1800) == 1
    target = fsmove.archive_to(src, dst)
    with open(target, "rb") as f:
        assert f.read() == b"real-content"
    assert names_in(dst) == ["a.docx"]


# ---------------------------------------------------------------- 并发
def test_two_threads_same_name_different_sources_both_preserved(tmp_path):
    dst = tmp_path / "dst"
    srcs = []
    contents = {}
    for i in range(2):
        data = ("content-from-source-%d|" % i).encode() * 500
        src = make_file(tmp_path / ("src%d" % i) / "同名.docx", data)
        srcs.append(src)
        contents[data] = i
    results = {}
    errors = []
    barrier = threading.Barrier(len(srcs))

    def run(src):
        try:
            barrier.wait(timeout=5)
            results[src] = fsmove.archive_to(src, dst)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(s,)) for s in srcs]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)

    assert errors == []
    targets = sorted(os.path.basename(p) for p in results.values())
    assert targets == ["同名 (2).docx", "同名.docx"]
    # 每个目标的内容都必须完整属于某一个来源，不能被另一个来源覆盖
    got = {}
    for src, target in results.items():
        with open(target, "rb") as f:
            got[os.path.basename(target)] = f.read()
    assert set(got.values()) == set(contents.keys())
    for src in srcs:
        assert not os.path.exists(src)
    assert names_in(dst) == ["同名 (2).docx", "同名.docx"]
    assert not fsmove._PENDING_TARGETS and not fsmove._ACTIVE_PARTS


def test_many_threads_same_name_get_distinct_names(tmp_path):
    dst = tmp_path / "dst"
    n = 5
    srcs = {}
    for i in range(n):
        data = ("payload-%d-" % i).encode() * 300
        srcs[make_file(tmp_path / ("s%d" % i) / "并发.docx", data)] = data
    results = {}
    errors = []
    barrier = threading.Barrier(n)

    def run(src):
        try:
            barrier.wait(timeout=5)
            results[src] = fsmove.archive_to(src, dst)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(s,)) for s in srcs]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)

    assert errors == []
    expected = ["并发.docx"] + ["并发 (%d).docx" % i for i in range(2, n + 1)]
    assert sorted(os.path.basename(p) for p in results.values()) == sorted(expected)
    assert names_in(dst) == sorted(expected)
    for src, target in results.items():
        with open(target, "rb") as f:
            assert f.read() == srcs[src]
        assert not os.path.exists(src)
    assert not fsmove._PENDING_TARGETS and not fsmove._ACTIVE_PARTS


def test_concurrent_archives_same_source_only_one_wins(tmp_path):
    """同一源文件被两个线程同时归档：最多一个成功，另一个明确失败，不会出现两份。"""
    dst = tmp_path / "dst"
    src = make_file(tmp_path / "one.docx", b"one-source" * 5000)
    barrier = threading.Barrier(2)
    out = []
    lock = threading.Lock()

    def run():
        barrier.wait(timeout=5)
        try:
            target = fsmove.archive_to(src, dst)
            res = ("ok", target)
        except fsmove.MoveError as exc:
            res = ("err", exc.kind)
        with lock:
            out.append(res)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)

    kinds = [r[0] for r in out]
    assert kinds.count("ok") == 1
    assert kinds.count("err") == 1
    assert names_in(dst) == ["one.docx"]
    with open(dst / "one.docx", "rb") as f:
        assert f.read() == b"one-source" * 5000
    assert not os.path.exists(src)
    assert not fsmove._PENDING_TARGETS and not fsmove._ACTIVE_PARTS
