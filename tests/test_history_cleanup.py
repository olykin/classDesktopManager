# -*- coding: utf-8 -*-
"""自动清理旧归档文件的安全性测试（只用临时目录）。

复现并防止：历史只存源文件名时，清理会删掉同名但并非归档产物的原有文件。
"""
import os
import threading
import time

import pytest

import dsr.app as app_module
from dsr import config

from test_app_archive import make_app


OLD = time.time() - 40 * 86400


def _write(path, data):
    os.makedirs(os.path.dirname(str(path)), exist_ok=True)
    with open(str(path), "wb") as f:
        f.write(data)
    return str(path)


def test_legacy_record_without_target_never_deletes_same_named_file(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)
    app.cfg["auto_clean_days"] = 30
    existing = _write(os.path.join(app.cfg["subjects_root"], "数学", "作业.docx"), b"original")
    config.rewrite_history([{"name": "作业.docx", "subject": "数学", "ts": OLD}])
    called = []
    monkeypatch.setattr(app_module.winapi, "recycle", lambda paths: (called.append(list(paths)) or (len(paths), 0)))

    removed, failed = app.cleanup_history()

    assert removed == 0 and failed == 0
    assert called == []
    assert os.path.exists(existing)
    # 旧记录不删，也不丢
    assert [r["name"] for r in config.load_history()] == ["作业.docx"]


def test_cleanup_deletes_only_recorded_target_not_existing_original(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)
    app.cfg["auto_clean_days"] = 30
    math_dir = os.path.join(app.cfg["subjects_root"], "数学")
    original = _write(os.path.join(math_dir, "同名.docx"), b"old-existing-keep")
    archived = _write(os.path.join(math_dir, "同名 (2).docx"), b"archived-copy")
    os.utime(archived, (OLD, OLD))
    st = os.stat(archived)
    config.rewrite_history([{
        "name": "同名 (2).docx", "subject": "数学", "ts": OLD,
        "target": archived, "size": st.st_size, "mtime": st.st_mtime,
    }])
    recycled = []

    def fake_recycle(paths):
        recycled.extend(paths)
        for p in paths:
            os.remove(p)
        return len(paths), 0

    monkeypatch.setattr(app_module.winapi, "can_recycle", lambda p: True, raising=False)
    monkeypatch.setattr(app_module.winapi, "recycle", fake_recycle)

    removed, failed = app.cleanup_history()

    assert removed == 1 and failed == 0
    assert recycled == [archived]
    assert not os.path.exists(archived)
    assert os.path.exists(original)                  # 原有同名文件绝不能被删
    assert config.load_history() == []


@pytest.mark.parametrize("change", ["size", "mtime", "target-missing"])
def test_cleanup_skips_when_size_mtime_or_target_not_matching(tmp_path, monkeypatch, change):
    app = make_app(tmp_path, monkeypatch)
    app.cfg["auto_clean_days"] = 30
    target = _write(os.path.join(app.cfg["subjects_root"], "数学", "归档.docx"), b"archived")
    os.utime(target, (OLD, OLD))
    st = os.stat(target)
    rec = {"name": "归档.docx", "subject": "数学", "ts": OLD,
           "target": target, "size": st.st_size, "mtime": st.st_mtime}
    if change == "size":
        rec["size"] = st.st_size + 1
    elif change == "mtime":
        rec["mtime"] = st.st_mtime + 10
    else:
        rec["target"] = target + ".not-here"
    config.rewrite_history([rec])
    called = []
    monkeypatch.setattr(app_module.winapi, "can_recycle", lambda p: True, raising=False)
    monkeypatch.setattr(app_module.winapi, "recycle", lambda paths: (called.append(list(paths)) or (len(paths), 0)))

    removed, failed = app.cleanup_history()

    assert removed == 0
    assert called == []
    assert os.path.exists(target)
    if change == "target-missing":
        assert config.load_history() == []
    else:
        assert len(config.load_history()) == 1


def test_cleanup_skips_file_changed_after_archive(tmp_path, monkeypatch):
    """归档后被老师打开修改过（大小/mtime 变了）→ 不是归档时那份文件，不删。"""
    app = make_app(tmp_path, monkeypatch)
    app.cfg["auto_clean_days"] = 30
    target = _write(os.path.join(app.cfg["subjects_root"], "数学", "改过.docx"), b"archived")
    os.utime(target, (OLD, OLD))
    st = os.stat(target)
    config.rewrite_history([{"name": "改过.docx", "subject": "数学", "ts": OLD,
                             "target": target, "size": st.st_size, "mtime": st.st_mtime}])
    with open(target, "ab") as f:
        f.write(b"-edited-later")
    called = []
    monkeypatch.setattr(app_module.winapi, "can_recycle", lambda p: True, raising=False)
    monkeypatch.setattr(app_module.winapi, "recycle", lambda paths: (called.append(list(paths)) or (1, 0)))

    removed, failed = app.cleanup_history()

    assert removed == 0 and called == []
    assert os.path.exists(target)
    assert len(config.load_history()) == 1


def test_cleanup_skips_without_recycle_bin_and_prompts_user(tmp_path, monkeypatch):
    """U 盘/网络盘没有回收站时会被永久删除：跳过、保留记录并提示。"""
    app = make_app(tmp_path, monkeypatch)
    app.cfg["auto_clean_days"] = 30
    target = _write(os.path.join(app.cfg["subjects_root"], "数学", "U盘旧文件.pdf"), b"archived-pdf")
    os.utime(target, (OLD, OLD))
    st = os.stat(target)
    config.rewrite_history([{"name": "U盘旧文件.pdf", "subject": "数学", "ts": OLD,
                             "target": target, "size": st.st_size, "mtime": st.st_mtime}])
    logs = []
    monkeypatch.setattr(app_module, "_log", lambda msg: logs.append(str(msg)))
    called = []
    monkeypatch.setattr(app_module.winapi, "can_recycle", lambda p: False, raising=False)
    monkeypatch.setattr(app_module.winapi, "recycle", lambda paths: (called.append(list(paths)) or (len(paths), 0)))

    removed, failed = app.cleanup_history()

    assert removed == 0 and failed == 0
    assert called == []                               # 绝不能调用回收/删除
    assert os.path.exists(target)
    assert len(config.load_history()) == 1            # 跳过 → 记录保留，下次仍可处理
    assert any("U盘旧文件.pdf" in m and ("回收站" in m or "跳过" in m) for m in logs)
    assert len(app.shown) == 1
    text = str(app.shown[0])
    assert "回收站" in text and ("U盘" in text or "网络" in text)


def test_recycle_failure_keeps_file_and_record(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)
    app.cfg["auto_clean_days"] = 30
    target = _write(os.path.join(app.cfg["subjects_root"], "数学", "被占用.docx"), b"archived")
    os.utime(target, (OLD, OLD))
    st = os.stat(target)
    config.rewrite_history([{"name": "被占用.docx", "subject": "数学", "ts": OLD,
                             "target": target, "size": st.st_size, "mtime": st.st_mtime}])
    monkeypatch.setattr(app_module.winapi, "can_recycle", lambda p: True, raising=False)
    monkeypatch.setattr(app_module.winapi, "recycle", lambda paths: (0, len(paths)))

    removed, failed = app.cleanup_history()

    assert removed == 0 and failed == 1
    assert os.path.exists(target)
    assert len(config.load_history()) == 1


def test_append_history_never_drops_cleanup_candidates_at_limit():
    cfg_ts = 1000.0
    # 一条需要被自动清理追踪的记录（带 target）
    config.append_history("归档 (2).docx", "数学", limit=5, ts=cfg_ts,
                          target=r"C:\subjects\数学\归档 (2).docx", size=10, mtime=1234.5)
    # 之后又归档了很多不带元数据的普通记录（例如旧版本写入/无 target 记录）
    for i in range(12):
        config.append_history("普通%d.docx" % i, "数学", limit=5, ts=cfg_ts + i + 1)
    hist = config.load_history()
    names = [r["name"] for r in hist]
    assert "归档 (2).docx" in names                      # 待清理记录不因上限丢失
    t = [r for r in hist if r["name"] == "归档 (2).docx"][0]
    assert t["target"].endswith("归档 (2).docx") and t["size"] == 10 and t["mtime"] == 1234.5
    # 普通记录仍按上限裁剪最旧的
    assert "普通0.docx" not in names and "普通11.docx" in names


def test_append_history_target_records_kept_even_if_all_are_candidates():
    for i in range(6):
        config.append_history("a%d.docx" % i, "数学", limit=3, ts=100 + i,
                              target=r"C:\s\a%d.docx" % i, size=1, mtime=2.0)
    names = [r["name"] for r in config.load_history()]
    assert names == ["a%d.docx" % i for i in range(6)]


def test_transaction_history_holds_lock_for_whole_read_modify_write(tmp_path):
    config.append_history("old.docx", "数学", ts=1)
    entered, release = threading.Event(), threading.Event()

    def mutator(records):
        entered.set()
        assert release.wait(5)
        records[:] = [r for r in records if r["name"] != "old.docx"]
        return "mutated"

    out = {}
    t = threading.Thread(target=lambda: out.setdefault("r", config.transaction_history(mutator)), daemon=True)
    t.start()
    assert entered.wait(5)

    done = threading.Event()

    def appender():
        config.append_history("new.docx", "数学", ts=2)
        done.set()

    ta = threading.Thread(target=appender, daemon=True)
    ta.start()
    time.sleep(0.35)
    assert not done.is_set()            # 事务进行中，读改写被锁挡住，不会丢更新
    release.set()
    t.join(5)
    ta.join(5)
    assert out.get("r") == "mutated" and done.is_set()
    assert [r["name"] for r in config.load_history()] == ["new.docx"]
    # 原子写：不留临时文件
    leftovers = [n for n in os.listdir(os.path.dirname(config.paths.history_path())) if ".tmp" in n]
    assert leftovers == []


def test_archive_one_records_target_size_mtime_for_cleanup(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)
    src = _write(os.path.join(app.desktop, "单元测试.docx"), b"payload-for-history")
    ok, target, err, gone = app._archive_one(src, "数学")
    assert ok and target and os.path.exists(target)
    st = os.stat(target)
    rec = config.load_history()[-1]
    assert rec["target"] == os.path.abspath(target)
    assert rec["name"] == os.path.basename(target)
    assert rec["size"] == st.st_size and rec["mtime"] == st.st_mtime
