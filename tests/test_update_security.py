# -*- coding: utf-8 -*-
"""第 3 项：自动更新的清单签名校验与批处理替换安全。"""
import importlib.util
import os
import subprocess
import time

import pytest

import dsr.app as app_module
import dsr.update as update
from dsr import config
from dsr.app import App

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_release_sign():
    path = os.path.join(ROOT, "tools", "release_sign.py")
    spec = importlib.util.spec_from_file_location("release_sign_tool", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def rs():
    return _load_release_sign()


@pytest.fixture(scope="module")
def key(rs):
    return rs.generate_key(bits=1024)


@pytest.fixture(scope="module")
def pub(key):
    return (int(key["n"], 16), int(key["e"]))


def _exe(tmp_path, data=b"MZ-fake-installer-bytes" * 64):
    p = tmp_path / "classDesktopManager.exe"
    p.write_bytes(data)
    return str(p)


# ---------------------------------------------------------------- 签名 / 验签
def test_signed_manifest_verifies_and_tampering_is_rejected(rs, key, pub, tmp_path):
    exe = _exe(tmp_path)
    manifest = rs.build_manifest(exe, "v9.9.9")
    sig = rs.sign_manifest(manifest, key)

    ok, reason = update.verify_release(exe, manifest, sig, expect_version="v9.9.9", public_key=pub)
    assert ok, reason
    assert rs.verify_bytes(manifest.encode("utf-8"), sig, pub)

    # 1) exe 被改了一个字节 -> 哈希不符
    with open(exe, "ab") as f:
        f.write(b"x")
    ok, reason = update.verify_release(exe, manifest, sig, expect_version="v9.9.9", public_key=pub)
    assert not ok and "SHA-256" in reason
    os.remove(exe)
    exe = _exe(tmp_path)

    # 2) 清单被改（换版本行）-> 签名不符
    bad_manifest = manifest.replace("version=v9.9.9", "version=v9.9.8")
    ok, reason = update.verify_release(exe, bad_manifest, sig, expect_version="v9.9.8", public_key=pub)
    assert not ok and "签名" in reason

    # 3) 签名内容损坏 / 非 base64 / 为空 -> 拒绝
    for bad_sig in ("AAAA", "not base64!!", "", sig[:-8] + "AAAAAAA="):
        ok, reason = update.verify_release(exe, manifest, bad_sig, expect_version="v9.9.9", public_key=pub)
        assert not ok and "签名" in reason

    # 4) 用另一把钥匙签名 -> 内置公钥验不过
    other = rs.generate_key(bits=1024)
    other_sig = rs.sign_manifest(manifest, other)
    ok, reason = update.verify_release(exe, manifest, other_sig, expect_version="v9.9.9", public_key=pub)
    assert not ok and "签名" in reason

    # 5) 清单版本与要更新的版本不一致（防重放旧签名包）
    ok, reason = update.verify_release(exe, manifest, sig, expect_version="v9.9.8", public_key=pub)
    assert not ok and "版本" in reason

    # 6) 篡改清单后重新用私钥签名，但哈希是别的文件的 -> 哈希不符
    wrong_hash = rs.build_manifest(exe, "v9.9.9").replace(
        rs.sha256_file(exe), "0" * 64)
    sig2 = rs.sign_manifest(wrong_hash, key)
    ok, reason = update.verify_release(exe, wrong_hash, sig2, expect_version="v9.9.9", public_key=pub)
    assert not ok and "SHA-256" in reason

    # 7) 合法签名但 exe 不存在 -> 拒绝
    ok, reason = update.verify_release(exe + ".missing", manifest, sig, expect_version="v9.9.9", public_key=pub)
    assert not ok and "不存在" in reason


def test_embedded_public_key_is_production_strength(rs):
    assert update._PUBLIC_KEY_E == 65537
    assert update._PUBLIC_KEY_N.bit_length() == 2048
    assert update.MANIFEST_NAME == rs.MANIFEST_NAME == "SHA256SUMS.txt"
    assert update.SIGNATURE_NAME == rs.SIGNATURE_NAME == "SHA256SUMS.sig"
    # 私钥默认位置在仓库之外的用户目录
    key_path = rs.default_key_path()
    assert "classDesktopManager-release" in key_path
    assert not os.path.abspath(key_path).startswith(os.path.abspath(ROOT) + os.sep)


def test_release_sign_cli_sign_and_verify(rs, key, pub, tmp_path, monkeypatch, capsys):
    exe = _exe(tmp_path)
    out = tmp_path / "out"
    mp, sp = rs.write_release_signature(exe, "v9.9.9", key, str(out))
    assert open(mp, "rb").read().startswith(rs.MANIFEST_HEADER.encode())
    assert os.path.isfile(sp)
    ok, reason = rs.verify_release_files(exe, "v9.9.9", str(out), pub)
    assert ok, reason
    # 清单被替换成未签名的内容 -> 自检失败
    with open(mp, "a", encoding="utf-8") as f:
        f.write("0" * 64 + "  evil.exe\n")
    ok, reason = rs.verify_release_files(exe, "v9.9.9", str(out), pub)
    assert not ok


def test_verify_downloaded_exe_fetches_official_manifest_and_signature(rs, key, pub, tmp_path, monkeypatch):
    exe = _exe(tmp_path)
    manifest = rs.build_manifest(exe, "v9.9.9")
    sig = rs.sign_manifest(manifest, key)
    calls = []

    def fake_fetch(tag, name, timeout=15):
        calls.append((tag, name))
        if name == update.MANIFEST_NAME:
            return manifest.encode("utf-8")
        if name == update.SIGNATURE_NAME:
            return (sig + "\r\n").encode("ascii")
        raise AssertionError("unexpected asset " + name)

    monkeypatch.setattr(update, "fetch_release_file", fake_fetch)
    ok, reason = update.verify_downloaded_exe(exe, "v9.9.9", public_key=pub)
    assert ok, reason
    assert calls == [("v9.9.9", "SHA256SUMS.txt"), ("v9.9.9", "SHA256SUMS.sig")]

    # 下载不到清单/签名（例如旧 Release 没附签名文件）-> 拒绝
    def broken_fetch(tag, name, timeout=15):
        raise OSError("HTTP 404")

    monkeypatch.setattr(update, "fetch_release_file", broken_fetch)
    ok, reason = update.verify_downloaded_exe(exe, "v9.9.9", public_key=pub)
    assert not ok and "清单" in reason

    # 清单签名合法但 exe 被替换 -> 拒绝
    monkeypatch.setattr(update, "fetch_release_file", fake_fetch)
    with open(exe, "ab") as f:
        f.write(b"tampered")
    ok, reason = update.verify_downloaded_exe(exe, "v9.9.9", public_key=pub)
    assert not ok and "SHA-256" in reason


# ---------------------------------------------------------------- App 更新流程
def _stub_app(tmp_path, monkeypatch):
    import queue
    import threading
    monkeypatch.setattr(app_module, "_log", lambda *_a, **_k: None)
    app = App.__new__(App)
    app.root = None
    app.desktop = str(tmp_path / "desktop")
    os.makedirs(app.desktop, exist_ok=True)
    app.downloads = ""
    app.cfg = dict(config.DEFAULTS)
    app.cfg["desktop_path"] = app.desktop
    app.cfg["subjects"] = [config.normalize_subject("数学")]
    app.cfg["subjects_root"] = str(tmp_path / "subjects")
    app.cfg["update_source"] = "github"
    app._closing = False
    app._recent = {}
    app._archive_cond = threading.Condition(threading.RLock())
    app._archiving = {}
    app._ui_q = queue.Queue()
    app.shown = []
    app._show = lambda spec, duration=None, on_action=None: app.shown.append((spec, on_action))
    app._ui = lambda fn: fn()
    app.opened = []
    app.open_url = lambda url: app.opened.append(url)
    app.ready = []
    app._show_update_ready = lambda dest, info: app.ready.append((dest, info))
    return app


INFO = {"version": "9.9.9", "tag": "v9.9.9", "page": "https://github.com/olykin/classDesktopManager/releases/tag/v9.9.9",
        "asset_url": "https://github.com/olykin/classDesktopManager/releases/download/v9.9.9/classDesktopManager.exe",
        "notes": "", "size": 10}


def test_start_update_deletes_exe_and_never_offers_restart_when_verification_fails(tmp_path, monkeypatch):
    app = _stub_app(tmp_path, monkeypatch)
    dl_dir = tmp_path / "dl"
    monkeypatch.setattr(update, "download_dir", lambda: str(dl_dir))
    monkeypatch.setattr(update, "can_self_update", lambda: True)

    def fake_download(url, dest, timeout=120, source="github"):
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "wb") as f:
            f.write(b"unverified payload")
        return True, ""

    monkeypatch.setattr(update, "download", fake_download)
    monkeypatch.setattr(update, "verify_downloaded_exe", lambda *a, **k: (False, "清单签名验证失败"))
    applied = []
    monkeypatch.setattr(update, "apply_update", lambda *a, **k: applied.append(a) or True)

    app._start_update(dict(INFO))

    dest = os.path.join(str(dl_dir), "classDesktopManager-9.9.9.exe")
    assert not os.path.exists(dest), "校验失败的安装包必须删除"
    assert app.ready == [], "校验失败绝不能提示重启更新"
    assert applied == []
    # 给出失败提示，并能打开官方 Release 页面手动下载
    spec, on_action = app.shown[-1]
    assert "校验" in spec["title"] or "验证" in spec["title"]
    assert "已删除" in "".join(spec["body"] + [spec.get("hint", "")]) or "删除" in "".join(spec["body"] + [spec.get("hint", "")])
    assert any(b["id"] == "page" for b in spec["buttons"])
    on_action("page", type("W", (), {"begin_close": lambda self: None})())
    assert app.opened and app.opened[-1] == INFO["page"]


def test_start_update_shows_ready_only_after_signature_and_hash_pass(tmp_path, monkeypatch):
    app = _stub_app(tmp_path, monkeypatch)
    dl_dir = tmp_path / "dl"
    monkeypatch.setattr(update, "download_dir", lambda: str(dl_dir))
    monkeypatch.setattr(update, "can_self_update", lambda: True)

    def fake_download(url, dest, timeout=120, source="github"):
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "wb") as f:
            f.write(b"payload")
        return True, ""

    monkeypatch.setattr(update, "download", fake_download)
    verified = []

    def fake_verify(path, tag, **kw):
        verified.append((path, tag))
        return True, ""

    monkeypatch.setattr(update, "verify_downloaded_exe", fake_verify)
    app._start_update(dict(INFO))
    dest = os.path.join(str(dl_dir), "classDesktopManager-9.9.9.exe")
    assert verified == [(dest, "v9.9.9")]
    assert os.path.isfile(dest)
    assert app.ready and app.ready[-1][0] == dest and app.ready[-1][1]["version"] == "9.9.9"


# ---------------------------------------------------------------- 批处理替换脚本
def test_update_script_is_pure_ascii_and_quotes_variables():
    script = update.build_update_script(restart=True)
    script.encode("ascii")  # 非 GBK 字符不进批处理，路径经 Unicode 环境变量传入
    for needle in ('set "SRC=%CDM_SRC%"', 'set "DST=%CDM_DST%"', 'set "BAK=%CDM_BAK%"',
                   'copy /y "%DST%" "%BAK%"', 'move /y "%SRC%" "%DST%"',
                   'if exist "%BAK%" copy /y "%BAK%" "%DST%"',
                   'start "" "%DST%"'):
        assert needle in script, needle
    # 失败回滚分支：先恢复备份，再启动旧 exe
    fail_block = script.split(":fail", 1)[1].split(":clean", 1)[0]
    assert 'copy /y "%BAK%" "%DST%"' in fail_block
    assert 'start "" "%DST%"' in fail_block
    # 没有重启标记时不启动程序
    assert 'if "%RESTART%"=="1" start "" "%DST%"' in fail_block
    # 不带 restart 的脚本在成功分支不启动
    done_block = script.split(":done", 1)[1].split(":fail", 1)[0]
    assert 'if "%RESTART%"=="1" start "" "%DST%"' in done_block
    # 不再用未加引号的 set SRC=
    assert "set SRC=" not in script and "set DST=" not in script


def test_apply_update_passes_special_paths_via_environment(monkeypatch, tmp_path):
    d = tmp_path / "A&B 100% 数学"
    d.mkdir()
    old = d / "old & 50% 程序.exe"
    new = d / "new %TEMP% 安装 & 包.exe"
    old.write_bytes(b"old")
    new.write_bytes(b"new")
    captured = {}

    def fake_popen(cmd, **kw):
        captured["cmd"] = cmd
        captured["kw"] = kw
        return object()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    assert update.apply_update(str(new), str(old), restart=True, retries=7) is True
    script_path = captured["cmd"][-1]
    try:
        raw = open(script_path, "rb").read()
        text = raw.decode("ascii")  # 纯 ASCII，不含任何原始路径
        assert str(old) not in text and str(new) not in text
        assert 'set "SRC=%CDM_SRC%"' in text
        env = captured["kw"]["env"]
        assert env["CDM_SRC"] == os.path.abspath(str(new))
        assert env["CDM_DST"] == os.path.abspath(str(old))
        assert env["CDM_BAK"].startswith(os.path.abspath(str(old)))
        assert env["CDM_BAK"].endswith(".cdmbak")
        assert env["CDM_RETRY"] == "7"
        assert env["CDM_RESTART"] == "1"
    finally:
        try:
            os.remove(script_path)
        except OSError:
            pass


@pytest.mark.skipif(os.name != "nt", reason="批处理只在 Windows 上实际执行")
def test_apply_update_e2e_replaces_file_and_cleans_backup(tmp_path):
    old = tmp_path / "classDesktopManager.exe"
    new = tmp_path / "downloaded & 100% 新.exe"
    old.write_bytes(b"MZ-old-build")
    new.write_bytes(b"MZ-new-build")
    assert update.apply_update(str(new), str(old), restart=False, retries=40) is True
    deadline = time.time() + 20
    while time.time() < deadline:
        if old.read_bytes() == b"MZ-new-build":
            break
        time.sleep(0.1)
    assert old.read_bytes() == b"MZ-new-build"
    # 备份文件在成功后被清理、新文件被移走
    deadline = time.time() + 5
    while time.time() < deadline and os.path.exists(str(new)):
        time.sleep(0.1)
    assert not new.exists()
    leftovers = [n for n in os.listdir(str(tmp_path)) if n.endswith(".cdmbak")]
    assert leftovers == []
