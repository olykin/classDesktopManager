# -*- coding: utf-8 -*-
"""第 9 项：config.json 损坏时先备份原件并提示用户，不静默重置。"""
import glob
import json
import os

import pytest

from dsr import config, paths


@pytest.fixture(autouse=True)
def _isolate_notice(tmp_path, monkeypatch):
    """所有读写都落在临时目录，绝不碰真实 %APPDATA%。"""
    cfg_path = tmp_path / "cfgdir" / "config.json"
    cfg_path.parent.mkdir()
    monkeypatch.setattr(paths, "config_path", lambda: str(cfg_path))
    monkeypatch.setattr(paths, "log_path", lambda: str(tmp_path / "app.log"))
    monkeypatch.setattr(config, "_LOAD_NOTICE", None)
    monkeypatch.setattr(config, "_PROTECTED_CONFIG", None)
    yield cfg_path


def backups_of(cfg_path):
    return glob.glob(str(cfg_path) + ".corrupt-*.bak")


def test_corrupt_json_backed_up_reset_and_reported(_isolate_notice):
    cfg_path = _isolate_notice
    broken = '{"subjects": [ {"name": "数'
    cfg_path.write_text(broken, encoding="utf-8")

    loaded = config.load()
    # 仍然能正常拿到默认配置
    assert loaded["version"] == config.DEFAULTS["version"]
    assert loaded["subjects"]

    # 原件被完整备份，一字不差
    baks = backups_of(cfg_path)
    assert len(baks) == 1
    assert open(baks[0], "r", encoding="utf-8").read() == broken

    # 提示可取一次，包含备份位置
    notice = config.pop_load_notice()
    assert notice is not None and notice["kind"] == "corrupt"
    assert notice["backup"] == baks[0] and notice["protected"] is False
    assert config.pop_load_notice() is None

    # 配置已重置为合法 JSON 默认值
    assert json.loads(cfg_path.read_text(encoding="utf-8"))["version"] == config.DEFAULTS["version"]
    # 日志里也留有记录（不静默）
    assert "配置文件损坏" in (cfg_path.parent.parent / "app.log").read_text(encoding="utf-8")


def test_backup_name_does_not_overwrite_earlier_backup(_isolate_notice, monkeypatch):
    cfg_path = _isolate_notice
    import time as _time
    monkeypatch.setattr(config.time, "strftime", lambda fmt, *a: "20260101-120000")
    earlier = str(cfg_path) + ".corrupt-20260101-120000.bak"
    with open(earlier, "w", encoding="utf-8") as f:
        f.write("更早一次损坏留下的备份")
    cfg_path.write_text("{bad json", encoding="utf-8")

    config.load()
    notice = config.pop_load_notice()
    assert notice["backup"] != earlier and os.path.exists(notice["backup"])
    assert open(earlier, "r", encoding="utf-8").read() == "更早一次损坏留下的备份"
    assert open(notice["backup"], "r", encoding="utf-8").read() == "{bad json"


def test_non_object_json_is_also_treated_as_corrupt(_isolate_notice):
    cfg_path = _isolate_notice
    cfg_path.write_text("[1, 2, 3]", encoding="utf-8")
    config.load()
    notice = config.pop_load_notice()
    assert notice is not None and os.path.exists(notice["backup"])
    assert open(notice["backup"], "r", encoding="utf-8").read() == "[1, 2, 3]"


def test_valid_config_does_not_create_backup_or_notice(_isolate_notice):
    cfg_path = _isolate_notice
    cfg_path.write_text(json.dumps({"version": 1, "oobe_done": True}), encoding="utf-8")
    config.load()
    assert config.pop_load_notice() is None
    assert backups_of(cfg_path) == []


def test_backup_failure_keeps_original_and_blocks_overwrite(_isolate_notice, monkeypatch):
    cfg_path = _isolate_notice
    broken = "{definitely not json"
    cfg_path.write_text(broken, encoding="utf-8")

    def deny(*_a, **_kw):
        raise PermissionError(13, "denied")

    monkeypatch.setattr(config.shutil, "copy2", deny)
    monkeypatch.setattr(config.os, "replace", deny)

    loaded = config.load()
    assert loaded["version"] == config.DEFAULTS["version"]
    # 备份失败：原文件原封不动，且提示 protected
    assert cfg_path.read_text(encoding="utf-8") == broken
    notice = config.pop_load_notice()
    assert notice is not None and notice["backup"] == "" and notice["protected"] is True
    # 后续保存也不能覆盖这份没备份成功的原件
    ok, msg = config.save(dict(loaded))
    assert ok is False and "config.json" in msg
    assert cfg_path.read_text(encoding="utf-8") == broken


def test_config_notice_is_shown_to_user_as_bubble(monkeypatch):
    from dsr.app import App
    captured = []
    monkeypatch.setattr(App, "_show", lambda self, spec, **kw: captured.append((spec, kw)))
    app = App.__new__(App)
    app.cfg = dict(config.DEFAULTS)
    app.notify_config_notice({"kind": "corrupt", "backup": r"D:\备份\config.json.corrupt-1.bak",
                              "protected": False})
    assert len(captured) == 1
    spec, kw = captured[0]
    assert "配置文件" in spec["title"] and "损坏" in spec["title"]
    joined = "\n".join(spec["body"])
    assert r"D:\备份\config.json.corrupt-1.bak" in joined
    assert any(b.get("text") == "知道了" for b in spec["buttons"])
