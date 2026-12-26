# -*- coding: utf-8 -*-
"""配置 / 历史记录的原子写入与并发安全（tests for config.py）。"""
import glob
import json
import os
import threading
import time

import pytest

from dsr import config, paths


def read_cfg_raw():
    with open(paths.config_path(), "r", encoding="utf-8") as f:
        return json.load(f)


def stray_tmp_files():
    folder = os.path.dirname(paths.config_path())
    return glob.glob(os.path.join(folder, "*.tmp-*"))


def test_atomic_write_replaces_content_and_leaves_no_temp_file(appdata):
    path = paths.config_path()
    config._atomic_write_json(path, {"a": 1})
    assert read_cfg_raw() == {"a": 1}
    config._atomic_write_json(path, {"a": 2, "中文": "内容"})
    assert read_cfg_raw() == {"a": 2, "中文": "内容"}
    assert stray_tmp_files() == []


def test_failure_while_writing_keeps_old_config_and_cleans_temp(appdata, monkeypatch):
    path = paths.config_path()
    config._atomic_write_json(path, {"good": True, "版本": 1})

    def boom(_data, _fp, **_kw):
        _fp.write('{"half": ')  # 模拟写到一半
        raise RuntimeError("disk hiccup")

    monkeypatch.setattr(config.json, "dump", boom)
    with pytest.raises(RuntimeError):
        config._atomic_write_json(path, {"good": False})

    assert read_cfg_raw() == {"good": True, "版本": 1}
    assert stray_tmp_files() == []


def test_failure_while_replacing_keeps_old_config_and_cleans_temp(appdata, monkeypatch):
    path = paths.config_path()
    config._atomic_write_json(path, {"old": 1})

    def deny_replace(_src, _dst):
        raise PermissionError(13, "replace denied")

    monkeypatch.setattr(config.os, "replace", deny_replace)
    with pytest.raises(PermissionError):
        config._atomic_write_json(path, {"new": 2})

    assert read_cfg_raw() == {"old": 1}
    assert stray_tmp_files() == []


def test_save_reports_failure_and_keeps_previous_file(appdata, monkeypatch):
    cfg_ok = dict(config.DEFAULTS)
    cfg_ok["subjects"] = []
    cfg_ok["desktop_path"] = "D:/原来的桌面"
    ok, msg = config.save(cfg_ok)
    assert ok and msg == ""

    def fail(*_a, **_kw):
        raise OSError("no permission")

    monkeypatch.setattr(config, "_atomic_write_json", fail)
    changed = dict(cfg_ok, desktop_path="D:/新的桌面")
    ok, msg = config.save(changed)
    assert ok is False
    assert "no permission" in msg
    assert read_cfg_raw()["desktop_path"] == "D:/原来的桌面"  # 旧配置没有被破坏


def test_save_then_load_roundtrip(appdata):
    cfg = dict(config.DEFAULTS)
    cfg["subjects"] = [config.normalize_subject("数学"), config.normalize_subject("物理")]
    cfg["subjects_root"] = r"D:\我的科目\2026"
    cfg["ext_subjects"] = {".xlsx": "数学"}
    cfg["unknown_future_key"] = {"keep": [1, 2, 3]}
    ok, _ = config.save(cfg)
    assert ok
    loaded = config.load()
    assert loaded["subjects_root"] == r"D:\我的科目\2026"
    assert [s["name"] for s in loaded["subjects"]] == ["数学", "物理"]
    assert loaded["ext_subjects"] == {".xlsx": "数学"}
    assert loaded["unknown_future_key"] == {"keep": [1, 2, 3]}


def test_corrupt_config_loads_defaults_instead_of_crashing(appdata):
    with open(paths.config_path(), "w", encoding="utf-8") as f:
        f.write('{"subjects": [ {"name": "数')  # 截断的 JSON
    loaded = config.load()
    assert loaded["version"] == config.DEFAULTS["version"]
    assert loaded["subjects"]  # 默认科目
    # 旧配置（没有 oobe_done 键）被当作升级处理，不再强制弹首次引导
    with open(paths.config_path(), "w", encoding="utf-8") as f:
        json.dump({"subjects": [config.normalize_subject("数学")]}, f, ensure_ascii=False)
    upgraded = config.load()
    assert upgraded["oobe_done"] is True
    assert [s["name"] for s in upgraded["subjects"]] == ["数学"]


def test_concurrent_writes_and_reads_never_yield_partial_json(appdata):
    path = paths.config_path()
    big_text = "第三单元数学测试卷 " * 40
    config._atomic_write_json(path, {"writer": -1, "items": []}, indent=2)

    total_writes = 120
    state = {"done": False}
    problems = []
    writes_ok = [0]
    write_errors = []
    transient_reader_errors = [0]
    reader_reads = [0]
    lock = threading.Lock()

    def writer():
        try:
            for i in range(total_writes):
                payload = {"writer": i, "items": [
                    {"idx": j, "text": big_text, "n": i} for j in range(60)]}
                ok, msg = config.save(payload)
                if ok:
                    with lock:
                        writes_ok[0] += 1
                else:
                    with lock:
                        write_errors.append(msg)
                time.sleep(0.002)
        finally:
            state["done"] = True

    def reader():
        while not state["done"]:
            try:
                with open(path, "r", encoding="utf-8") as f:
                    raw = f.read()
            except OSError:
                # Windows 上正被 os.replace 的瞬间打开可能遇到共享冲突；这不是读到坏数据
                with lock:
                    transient_reader_errors[0] += 1
                time.sleep(0.0005)
                continue
            try:
                data = json.loads(raw)
            except Exception as exc:  # noqa: BLE001
                with lock:
                    problems.append("invalid JSON: %r" % (exc,))
                continue
            with lock:
                reader_reads[0] += 1
            time.sleep(0.003)  # 模拟真实读取方：读完放手一小会儿；Windows 上读方一直占着目标文件会让 os.replace 报 WinError 5
            if not (isinstance(data, dict) and isinstance(data.get("items"), list)
                    and isinstance(data.get("writer"), int)):
                with lock:
                    problems.append("unexpected shape: %r" % (data,))
                continue
            items = data["items"]
            if items:
                expected_n = data["writer"]
                if not all(it.get("n") == expected_n and it.get("text") == big_text
                           for it in items):
                    with lock:
                        problems.append("mixed payload from two writes")
            elif data["writer"] != -1:
                with lock:
                    problems.append("items missing for writer %r" % data["writer"])

    readers = [threading.Thread(target=reader) for _ in range(3)]
    wt = threading.Thread(target=writer)
    for r in readers:
        r.start()
    wt.start()
    wt.join(60)
    for r in readers:
        r.join(10)

    assert problems == []
    assert writes_ok[0] == total_writes, write_errors[:3]
    assert reader_reads[0] > 0
    assert stray_tmp_files() == []
    final = read_cfg_raw()
    assert final["writer"] == total_writes - 1 and len(final["items"]) == 60


def test_concurrent_append_history_does_not_lose_entries(appdata):
    threads_n, per_thread = 4, 25
    barrier = threading.Barrier(threads_n)

    def worker(tid):
        barrier.wait(timeout=5)
        for i in range(per_thread):
            config.append_history("文件-%d-%d.docx" % (tid, i), "数学", ts=1000.0 + i)

    threads = [threading.Thread(target=worker, args=(t,)) for t in range(threads_n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)

    hist = config.load_history()
    names = [h["name"] for h in hist]
    assert len(hist) == threads_n * per_thread  # 100 条一条不少
    expected = {"文件-%d-%d.docx" % (t, i) for t in range(threads_n) for i in range(per_thread)}
    assert set(names) == expected
    assert all(h["subject"] == "数学" for h in hist)
    assert stray_tmp_files() == []


def test_append_history_keeps_latest_records_within_limit(appdata):
    for i in range(5):
        config.append_history("f%d.docx" % i, "英语", limit=3, ts=i)
    hist = config.load_history()
    assert [h["name"] for h in hist] == ["f2.docx", "f3.docx", "f4.docx"]


def test_rewrite_history_failure_keeps_old_history(appdata, monkeypatch):
    old = [{"name": "旧.docx", "subject": "数学", "ts": 1.0},
           {"name": "旧2.docx", "subject": "语文", "ts": 2.0}]
    assert config.rewrite_history(old) is True

    monkeypatch.setattr(config, "_atomic_write_json",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("disk error")))
    assert config.rewrite_history([{"name": "新.docx", "subject": "数学", "ts": 3.0}]) is False
    assert config.load_history() == old
    assert stray_tmp_files() == []


def test_rewrite_history_dump_failure_keeps_old_history(appdata, monkeypatch):
    old = [{"name": "保留.docx", "subject": "物理", "ts": 9.0}]
    assert config.rewrite_history(old) is True

    def boom(_data, fp, **_kw):
        fp.write("[")
        raise OSError("disk full")

    monkeypatch.setattr(config.json, "dump", boom)
    assert config.rewrite_history([]) is False
    assert config.load_history() == old
    assert stray_tmp_files() == []


def test_load_history_handles_missing_and_corrupt_file(appdata):
    assert config.load_history() == []
    os.makedirs(os.path.dirname(paths.history_path()), exist_ok=True)
    with open(paths.history_path(), "w", encoding="utf-8") as f:
        f.write('[{"name": "截断')
    assert config.load_history() == []
    with open(paths.history_path(), "w", encoding="utf-8") as f:
        json.dump({"not": "a list"}, f)
    assert config.load_history() == []
