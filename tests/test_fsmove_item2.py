# -*- coding: utf-8 -*-
"""第 2 项：移动校验。

- 同盘：用不覆盖目标的 os.rename 原子改名，重名时顺延换名，不复制、不留分片；
- 跨盘：复制时边读边算源 SHA-256，flush 后全量读回临时文件做 SHA-256 校验，
  发布后再对正式目标全量校验；任何位置（不只是首尾）的一个字节不一致都会被发现并回滚；
- 删除源文件前确认源 size/mtime 未变化，变了就撤销目标、保留原文件。
"""
import ctypes
import hashlib
import os
from pathlib import Path

import pytest

from dsr import fsmove


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def read(path):
    with open(path, "rb") as f:
        return f.read()


def make_file(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


# ---------------------------------------------------------------- 同盘改名
def test_same_volume_uses_os_rename_not_copy(tmp_path, monkeypatch):
    data = b"same-volume-payload" * 100
    src = make_file(tmp_path / "桌面" / "作业.docx", data)
    dst = tmp_path / "科目" / "数学"
    assert fsmove._same_volume(str(src), str(dst)) is True

    calls = []
    real_rename = os.rename

    def spy_rename(a, b):
        calls.append((str(a), str(b)))
        return real_rename(a, b)

    def no_copy(*a, **k):
        raise AssertionError("同盘归档不应该走复制路径")

    monkeypatch.setattr(os, "rename", spy_rename)
    monkeypatch.setattr(fsmove, "_copy_and_hash", no_copy)
    monkeypatch.setattr(fsmove, "_create_temp", no_copy)

    target = fsmove.archive_to(src, dst)

    assert target == os.path.join(str(dst), "作业.docx")
    assert calls == [(str(src), target)]
    assert not os.path.exists(src)
    assert read(target) == data
    assert sorted(os.listdir(str(dst))) == ["作业.docx"]
    assert not fsmove._PENDING_TARGETS and not fsmove._ACTIVE_PARTS


def test_same_volume_conflict_renames_next_candidate_and_never_overwrites(tmp_path):
    dst = tmp_path / "dst"
    old1 = make_file(dst / "作业.pdf", b"old-original-1")
    old2 = make_file(dst / "作业 (2).pdf", b"old-original-2")
    src = make_file(tmp_path / "src" / "作业.pdf", b"new-content")

    target = fsmove.archive_to(src, dst)

    assert target == os.path.join(str(dst), "作业 (3).pdf")
    assert read(target) == b"new-content"
    assert read(old1) == b"old-original-1"
    assert read(old2) == b"old-original-2"
    assert not os.path.exists(src)


def test_same_volume_move_to_existing_exact_target_refuses_and_keeps_both(tmp_path):
    src = make_file(tmp_path / "src" / "a.docx", b"new")
    existing = make_file(tmp_path / "dst" / "a.docx", b"old")

    with pytest.raises(fsmove.TargetExistsError):
        fsmove.move(src, existing)

    assert read(src) == b"new"
    assert read(existing) == b"old"
    assert not fsmove._PENDING_TARGETS


def test_same_volume_preserves_mtime(tmp_path):
    src = make_file(tmp_path / "a.txt", b"mtime same volume")
    old_ns = 1_500_000_000_123_456_700
    os.utime(src, ns=(old_ns, old_ns))
    target = fsmove.archive_to(src, tmp_path / "dst")
    assert abs(os.stat(target).st_mtime_ns - old_ns) < 1000


def test_same_volume_rename_failure_keeps_source_and_cleans_reservation(tmp_path, monkeypatch):
    src = make_file(tmp_path / "a.docx", b"keep-me")
    dst = tmp_path / "dst"

    def deny(a, b):
        raise fsmove.Win32Failure(5)

    monkeypatch.setattr(os, "rename", deny)
    with pytest.raises(fsmove.MoveError) as ei:
        fsmove.archive_to(src, dst)

    assert ei.value.kind == "denied"
    assert "原文件未改动" in str(ei.value)
    assert read(src) == b"keep-me"
    assert not os.path.exists(os.path.join(str(dst), "a.docx"))
    assert not fsmove._PENDING_TARGETS and not fsmove._ACTIVE_PARTS


def test_same_volume_changed_source_after_rename_is_rolled_back(tmp_path, monkeypatch):
    """改名后核对发现文件身份/状态与打开时不一致：撤销移动（移回原处）并报错。"""
    src = make_file(tmp_path / "a.docx", b"payload")
    dst = tmp_path / "dst"
    real_rename = os.rename
    fired = {"done": False}

    def rename_then_touch_middle(a, b):
        real_rename(a, b)
        # 模拟同盘改名瞬间源文件的句柄状态被外部改动（mtime 变化）
        if not fired["done"]:
            fired["done"] = True
            st = os.stat(b)
            os.utime(b, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))

    monkeypatch.setattr(os, "rename", rename_then_touch_middle)
    with pytest.raises(fsmove.MoveError) as ei:
        fsmove.archive_to(src, dst)

    assert ei.value.kind == "changed"
    assert "已撤销" in str(ei.value)
    # 文件被移回原位置，目标目录里不留归档文件
    assert os.path.isfile(src) and read(src) == b"payload"
    assert sorted(os.listdir(str(dst))) == []
    assert not fsmove._PENDING_TARGETS and not fsmove._ACTIVE_PARTS


# ---------------------------------------------------------------- 跨盘复制校验
def test_cross_volume_copy_flushes_and_does_three_full_hash_passes(tmp_path, monkeypatch):
    data = (bytes(range(256)) * 5000)  # 1.25 MB
    src = make_file(tmp_path / "big.bin", data)
    dst = tmp_path / "dst"
    monkeypatch.setattr(fsmove, "_same_volume", lambda a, b: False)
    order = []
    real_copy, real_flush, real_hash = fsmove._copy_and_hash, fsmove._flush, fsmove._hash_handle

    def copy_spy(sh, dh):
        order.append("copy")
        return real_copy(sh, dh)

    def flush_spy(h):
        order.append("flush")
        return real_flush(h)

    def hash_spy(h):
        order.append("hash")
        return real_hash(h)

    monkeypatch.setattr(fsmove, "_copy_and_hash", copy_spy)
    monkeypatch.setattr(fsmove, "_flush", flush_spy)
    monkeypatch.setattr(fsmove, "_hash_handle", hash_spy)
    logs = []
    target = fsmove.archive_to(src, dst, log=logs.append)

    assert order == ["copy", "flush", "hash", "hash", "hash"]
    assert read(target) == data
    assert not src.exists()
    assert sha256_bytes(data) in "\n".join(logs)


def test_cross_volume_detects_corruption_in_middle_of_over_16mb_file(tmp_path, monkeypatch):
    """超过 16MB 的文件，中间任一字节不一致也必须被发现并回滚（证明不是首尾采样）。"""
    size = 17 * 1024 * 1024 + 12345
    data = (bytes(range(256)) * (size // 256 + 1))[:size]
    src = make_file(tmp_path / "huge.bin", data)
    dst = tmp_path / "dst"
    monkeypatch.setattr(fsmove, "_same_volume", lambda a, b: False)
    real_write = fsmove._write_all
    state = {"chunk": 0}

    def corrupt_middle_chunk(handle, buf, n):
        i = state["chunk"]
        state["chunk"] += 1
        if i == 8:  # 第 9 个 1MB 块 ≈ 8.5MB 处，属文件中部
            buf[n // 2] = bytes([buf.raw[n // 2] ^ 0xFF])
        return real_write(handle, buf, n)

    monkeypatch.setattr(fsmove, "_write_all", corrupt_middle_chunk)
    with pytest.raises(fsmove.MoveError) as ei:
        fsmove.archive_to(src, dst)

    assert ei.value.kind == "verify"
    assert "SHA-256" in str(ei.value)
    assert os.path.getsize(src) == size
    assert read(src) == data
    assert sorted(os.listdir(str(dst))) == []
    assert not fsmove._PENDING_TARGETS and not fsmove._ACTIVE_PARTS


def test_cross_volume_over_16mb_roundtrip_full_sha256(tmp_path, monkeypatch):
    size = 17 * 1024 * 1024 + 7
    data = (bytes(range(256)) * (size // 256 + 1))[:size]
    src = make_file(tmp_path / "huge_ok.bin", data)
    dst = tmp_path / "dst"
    monkeypatch.setattr(fsmove, "_same_volume", lambda a, b: False)
    target = fsmove.archive_to(src, dst)
    assert os.path.getsize(target) == size
    assert sha256_bytes(read(target)) == sha256_bytes(data)
    assert not src.exists()
    assert sorted(os.listdir(str(dst))) == ["huge_ok.bin"]


def test_cross_volume_source_mtime_change_before_delete_rolls_back(tmp_path, monkeypatch):
    """删除源文件前发现源 mtime 变化：撤销已发布的目标副本，保留原文件。"""
    src = make_file(tmp_path / "changing.docx", b"version-1" * 2000)
    dst = tmp_path / "dst"
    monkeypatch.setattr(fsmove, "_same_volume", lambda a, b: False)
    real_hash = fsmove._hash_handle
    calls = {"n": 0}

    def tampered_second_source_hash(handle):
        calls["n"] += 1
        size, digest = real_hash(handle)
        if calls["n"] == 3:  # 1=临时文件 2=已发布目标 3=删除前复查源文件
            return size, "0" * 64
        return size, digest

    monkeypatch.setattr(fsmove, "_hash_handle", tampered_second_source_hash)
    with pytest.raises(fsmove.MoveError) as ei:
        fsmove.archive_to(src, dst)

    assert ei.value.kind == "changed"
    assert read(src) == b"version-1" * 2000
    assert sorted(os.listdir(str(dst))) == []
