# -*- coding: utf-8 -*-
"""第 11 项：app.log 按大小轮转，只保留最近几份历史日志。"""
import os

import pytest

from dsr import app as app_mod
from dsr import config, paths


def _line(i, tag="x"):
    """固定 40 字节一行（ASCII），方便精确计算轮转时机。"""
    return ("line-%03d " % i) + tag * 30 + "\n"


@pytest.fixture
def small_log(monkeypatch):
    """把单个日志文件上限缩到 200 字节、保留 2 份历史。"""
    monkeypatch.setattr(paths, "LOG_MAX_BYTES", 200)
    monkeypatch.setattr(paths, "LOG_BACKUP_COUNT", 2)
    return paths.log_path()


def _read(path):
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def test_rotates_when_exceeding_and_keeps_newest_files(small_log):
    for i in range(30):
        paths.append_log(_line(i))
    log = paths.log_path()
    assert log == small_log
    assert os.path.getsize(log) <= 200
    # 只保留最近 2 份历史：不会有 .3
    assert not os.path.exists(log + ".3")
    assert os.path.isfile(log + ".1") and os.path.isfile(log + ".2")
    cur, b1, b2 = _read(log), _read(log + ".1"), _read(log + ".2")
    assert [l for l in cur.splitlines()] == [_line(i).strip() for i in range(25, 30)]
    assert [l for l in b1.splitlines()] == [_line(i).strip() for i in range(20, 25)]
    assert [l for l in b2.splitlines()] == [_line(i).strip() for i in range(15, 20)]
    # 更早的行已被丢弃，总占用有上限
    for p in (log, log + ".1", log + ".2"):
        assert os.path.getsize(p) <= 200


def test_no_rotation_below_limit(small_log):
    for i in range(3):
        paths.append_log(_line(i))
    log = paths.log_path()
    assert [l for l in _read(log).splitlines()] == [_line(i).strip() for i in range(3)]
    assert not os.path.exists(log + ".1")


def test_zero_backups_discards_old_content(small_log, monkeypatch):
    monkeypatch.setattr(paths, "LOG_BACKUP_COUNT", 0)
    for i in range(30):
        paths.append_log(_line(i))
    log = paths.log_path()
    assert [l for l in _read(log).splitlines()] == [_line(i).strip() for i in range(25, 30)]
    assert not os.path.exists(log + ".1")


def test_rotation_failure_still_appends(small_log, monkeypatch):
    for i in range(5):
        paths.append_log(_line(i))

    def _boom(*a, **k):
        raise PermissionError("被占用")

    monkeypatch.setattr(paths.os, "replace", _boom)
    paths.append_log(_line(5))            # 不能因为轮转失败把日志弄丢
    log = paths.log_path()
    content = _read(log)
    assert "line-000" in content and "line-005" in content


def test_app_log_rotates(small_log):
    log = paths.log_path()
    for _ in range(30):
        app_mod._log("A" * 30)
    assert os.path.isfile(log + ".1")
    assert os.path.getsize(log) <= 200
    assert not os.path.exists(log + ".3")
    assert "A" * 30 in _read(log)


def test_config_notice_log_rotates(small_log):
    log = paths.log_path()
    for _ in range(30):
        config._notice_log("B" * 30)
    assert os.path.isfile(log + ".1")
    assert os.path.getsize(log) <= 200
    assert "B" * 30 in _read(log)


def test_boot_log_rotates(small_log):
    import main as entry
    log = os.path.join(os.environ["APPDATA"], "classDesktopManager", "app.log")
    for _ in range(30):
        entry._boot_log("C" * 30)
    assert os.path.isfile(log + ".1")
    assert os.path.getsize(log) <= 200
    assert "C" * 30 in _read(log)


def test_all_log_writers_go_through_append_log():
    root = paths.resource_root()

    def src(rel):
        with open(os.path.join(root, rel), "r", encoding="utf-8") as f:
            return f.read()

    app_src, cfg_src, main_src = src("src/dsr/app.py"), src("src/dsr/config.py"), src("src/main.py")
    # app._log / config._notice_log / main 的三处写日志都走 paths.append_log
    assert app_src.count("paths.append_log(") == 1
    assert cfg_src.count("paths.append_log(") == 1
    assert main_src.count("paths.append_log(") == 3
    # 不再有直接打开 app.log 追加的写法
    for text in (app_src, cfg_src, main_src):
        assert 'open(os.path.join(d, "app.log")' not in text
        assert 'open(log_path, "a"' not in text
        assert 'open(paths.log_path(), "a"' not in text
        assert 'open(p, "a"' not in text
