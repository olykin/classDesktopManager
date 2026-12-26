# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""内置更新：检查 GitHub Releases、下载新版本并覆盖旧 exe。

只依赖标准库；网络失败一律静默，不打扰老师。
"""
from __future__ import annotations

import json
import os
import re
import base64
import hashlib
import hmac

from . import net, paths

REPO = "olykin/classDesktopManager"
API_RELEASES = "https://api.github.com/repos/%s/releases" % REPO
LATEST_PAGE = "https://github.com/%s/releases/latest" % REPO
RELEASE_PAGE = "https://github.com/%s/releases" % REPO
EXE_NAME = "classDesktopManager.exe"
# ClassIsland 联动插件最新正式版的下载页（离线时用来兜底的已知最新版）
PLUGIN_TAG_FALLBACK = "1.1.0.0"

# 发布端对 SHA-256 清单的离线签名：客户端只内置公钥，私钥不进仓库。
MANIFEST_NAME = "SHA256SUMS.txt"
SIGNATURE_NAME = "SHA256SUMS.sig"
_MANIFEST_READ_LIMIT = 256 * 1024
_SIGNATURE_READ_LIMIT = 8 * 1024
_PUBLIC_KEY_N = 0xbd1ceb0c2662a082bfa7794062b6646fa25ef19c1daade6ff7872d43af98d45bd3f1f847fbf22ce0997ad012f02aa44c30dad47a4b2d90a3ad43fe5a48d476f2d63659a4b05b7d5bf42841929e14ec45012c66f1280808db493f13004c728b8b217875d9368f1975e5b9aa09acdf86f912005de7b9a90d0f5b737b143b2ba494fca6d3e01e5798c96304b30b1d2986e2dffde58a8a5bb665da8d7d495600d7263d3989210a6252012bb6098b5e97bb6fd076c285fb3499ad6018795a2119d0b2a9613c2b862d679632d091dd51397dbd35c25bd570858048049cfbd201e8f03989905c0f6fa7aa80d65084f34b8e5c6ec731e8727f3532c3aa1686a9ff1f2f33
_PUBLIC_KEY_E = 65537
# PKCS#1 v1.5 的 SHA-256 DigestInfo DER 前缀
_SHA256_DER = bytes.fromhex("3031300d060960864801650304020105000420")

# 更新源：github 直连；gitproxy 走公共加速镜像（国内网络更稳）
UPDATE_SOURCES = [("github", "GitHub 直连"), ("gitproxy", "GitHub 镜像（gh-proxy）")]
SOURCE_MIRROR = {"gitproxy": "https://gh-proxy.com/"}

_UA = "classDesktopManager-updater/1.0"
_TAG_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")


def version_tuple(text):
    """把 'v1.8.1' / '1.8.1.0' 变成可比较的整数元组。"""
    s = str(text or "").strip().lstrip("vV")
    m = _TAG_RE.match("v" + s)
    if not m:
        return ()
    return tuple(int(x) for x in m.groups())


def is_newer(latest, current):
    a = version_tuple(latest)
    b = version_tuple(current)
    return bool(a and b and a > b)


# ------------------------------------------------------------ 课程联动插件
_PLUGIN_TAG_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)\.(\d+)$")


def plugin_version_tuple(text):
    """把插件版本号 '1.1.0.0' 变成可比较的四元组；非法时返回 ()。"""
    m = _PLUGIN_TAG_RE.match(str(text or "").strip())
    if not m:
        return ()
    return tuple(int(x) for x in m.groups())


def is_newer_plugin(latest, current):
    a = plugin_version_tuple(latest)
    b = plugin_version_tuple(current)
    return bool(a and b and a > b)


def plugin_page(tag=None):
    """插件某个正式版的 Release 页面地址。"""
    tag = str(tag or "").strip() or PLUGIN_TAG_FALLBACK
    return "https://github.com/%s/releases/tag/%s" % (REPO, tag)


def fetch_latest_plugin(timeout=10, source="github"):
    """返回最新的 ClassIsland 联动插件正式版信息 dict；失败返回 None。

    插件 Release 的 tag 是四段式（如 1.1.0.0），没有 v 前缀，
    与软件本体的 vX.Y.Z 区分开；跳过草稿 / 预发布和软件本体。
    """
    try:
        data = _get_json(API_RELEASES + "?per_page=30", timeout=timeout,
                         source=source)
    except Exception:
        return None
    if not isinstance(data, list):
        return None
    best = None
    for rel in data:
        if not isinstance(rel, dict) or rel.get("draft") or rel.get("prerelease"):
            continue
        tag = str(rel.get("tag_name") or "").strip()
        ver = plugin_version_tuple(tag)
        if not ver:
            continue
        asset_url = ""
        size = 0
        for asset in rel.get("assets") or []:
            if str(asset.get("name") or "").lower().endswith(".cipx"):
                asset_url = asset.get("browser_download_url") or ""
                size = int(asset.get("size") or 0)
                break
        info = {
            "version": tag,
            "tag": tag,
            "name": rel.get("name") or tag,
            "page": rel.get("html_url") or plugin_page(tag),
            "notes": rel.get("body") or "",
            "asset_url": asset_url,
            "size": size,
            "date": rel.get("published_at") or rel.get("created_at") or "",
        }
        if best is None or ver > plugin_version_tuple(best["tag"]):
            best = info
    return best


def _route(url, source="github"):
    """按更新源改写 URL。未知源按直连处理。"""
    prefix = SOURCE_MIRROR.get(str(source or "github").lower())
    if prefix and url.startswith(("https://github.com/",
                                  "https://api.github.com/",
                                  "https://objects.githubusercontent.com/")):
        return prefix + url
    return url


def _get_json(url, timeout=10, source="github"):
    # 走 net.http_get（WinHTTP）：不导入 urllib/ssl，省下常驻内存
    status, body, _final = net.http_get(_route(url, source), headers={
        "User-Agent": _UA,
        "Accept": "application/vnd.github+json",
    }, timeout=timeout, max_bytes=8 * 1024 * 1024)
    if status != 200:
        raise OSError("HTTP %d" % status)
    return json.loads(body.decode("utf-8"))


def _fetch_latest_web(timeout=10, source="github"):
    """API 被限流时的兜底：从 releases/latest 的重定向地址读出 tag。"""
    try:
        status, _body, final = net.http_get(_route(LATEST_PAGE, source),
                                            headers={"User-Agent": _UA},
                                            timeout=timeout,
                                            max_bytes=4 * 1024 * 1024)
    except Exception:
        return None
    if status != 200:
        return None
    m = re.search(r"/tag/(v\d+\.\d+\.\d+)(?:$|[#?])", final or "")
    if not m:
        return None
    tag = m.group(1)
    return {
        "version": tag[1:],
        "tag": tag,
        "name": tag,
        "page": final,
        "notes": "",
        "asset_url": ("https://github.com/%s/releases/download/%s/%s"
                      % (REPO, tag, EXE_NAME)),
        "size": 0,
    }


def fetch_latest(timeout=10, source="github"):
    """返回最新的正式版信息 dict；没有可用版本时返回 None。"""
    try:
        data = _get_json(API_RELEASES + "?per_page=30", timeout=timeout,
                         source=source)
    except Exception:
        return _fetch_latest_web(timeout, source=source)
    if not isinstance(data, list):
        return _fetch_latest_web(timeout, source=source)
    best = None
    for rel in data:
        if not isinstance(rel, dict) or rel.get("draft") or rel.get("prerelease"):
            continue
        tag = str(rel.get("tag_name") or "")
        if not _TAG_RE.match(tag):
            continue  # 插件 release（1.0.0.0）没有 v 前缀，跳过
        ver = version_tuple(tag)
        if not ver:
            continue
        asset_url = ""
        size = 0
        for asset in rel.get("assets") or []:
            if asset.get("name") == EXE_NAME:
                asset_url = asset.get("browser_download_url") or ""
                size = int(asset.get("size") or 0)
                break
        info = {
            "version": tag.lstrip("vV"),
            "tag": tag,
            "name": rel.get("name") or tag,
            "page": rel.get("html_url") or RELEASE_PAGE,
            "notes": rel.get("body") or "",
            "asset_url": asset_url,
            "size": size,
        }
        if best is None or ver > version_tuple(best["tag"]):
            best = info
    return best


def fetch_recent_releases(count=3, timeout=10, source="github"):
    """返回最近的正式版公告列表（按版本号倒序）。失败时返回 []。"""
    try:
        data = _get_json(API_RELEASES + "?per_page=20", timeout=timeout,
                         source=source)
    except Exception:
        return []
    if not isinstance(data, list):
        return []
    out = []
    for rel in data:
        if not isinstance(rel, dict) or rel.get("draft") or rel.get("prerelease"):
            continue
        tag = str(rel.get("tag_name") or "")
        if not _TAG_RE.match(tag):
            continue
        out.append({
            "version": tag.lstrip("vV"),
            "tag": tag,
            "name": rel.get("name") or tag,
            "page": rel.get("html_url") or RELEASE_PAGE,
            "notes": rel.get("body") or "",
            "date": rel.get("published_at") or rel.get("created_at") or "",
        })
    out.sort(key=lambda r: version_tuple(r["tag"]), reverse=True)
    return out[:max(1, int(count))]


def download(url, dest, timeout=120, source="github"):
    """下载到 dest（先写 .part），成功后改名。返回 (ok, 错误信息)。"""
    tmp = dest + ".part"
    try:
        with open(tmp, "wb") as f:
            status, _body, _final = net.http_get(
                _route(url, source), headers={"User-Agent": _UA},
                timeout=timeout, sink=f, max_bytes=512 * 1024 * 1024)
        if status != 200:
            raise OSError("HTTP %d" % status)
        if os.path.getsize(tmp) < 1024 * 1024:
            raise OSError("下载的文件太小，可能不是安装包")
        os.replace(tmp, dest)
        return True, ""
    except Exception as e:  # noqa: BLE001
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        return False, str(e)


# ------------------------------------------------------------ 发布清单签名校验
def sha256_file(path, chunk_size=1024 * 1024):
    """流式计算文件 SHA-256（小写十六进制）。"""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def normalize_tag(version):
    """把 '2.0.5' / 'v2.0.5' 规范成 'v2.0.5'；不合法返回 ''。"""
    s = str(version or "").strip()
    if not s:
        return ""
    if not s.lower().startswith("v"):
        s = "v" + s
    return s if _TAG_RE.match(s) else ""


def _rsa_verify(data, signature_b64, n, e):
    """RSA PKCS#1 v1.5 + SHA-256 验签（公钥运算，纯标准库）。"""
    try:
        sig = base64.b64decode("".join(str(signature_b64).split()), validate=True)
    except Exception:  # noqa: BLE001
        return False
    k = (n.bit_length() + 7) // 8
    if len(sig) != k:
        return False
    s = int.from_bytes(sig, "big")
    if s >= n:
        return False
    em = pow(s, e, n).to_bytes(k, "big")
    t = _SHA256_DER + hashlib.sha256(data).digest()
    if k < len(t) + 11:
        return False
    expected = b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t
    return hmac.compare_digest(em, expected)


def parse_manifest(text):
    """解析清单文本 -> {"version": "vX.Y.Z", "files": {文件名: sha256}}；格式不对抛 ValueError。"""
    if isinstance(text, (bytes, bytearray)):
        text = text.decode("utf-8")
    version = ""
    files = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("version="):
            version = normalize_tag(line.split("=", 1)[1])
            continue
        m = re.match(r"^([0-9a-fA-F]{64})\s+\*?(\S.+)$", line)
        if not m:
            raise ValueError("bad manifest line")
        files[m.group(2).strip()] = m.group(1).lower()
    if not version or not files:
        raise ValueError("manifest missing version or files")
    return {"version": version, "files": files}


def verify_release(exe_path, manifest, signature, expect_version=None, public_key=None):
    """校验清单签名、清单版本以及 exe 的 SHA-256。返回 (ok, 原因)。"""
    n, e = public_key or (_PUBLIC_KEY_N, _PUBLIC_KEY_E)
    manifest_bytes = manifest.encode("utf-8") if isinstance(manifest, str) else bytes(manifest)
    if isinstance(signature, (bytes, bytearray)):
        signature = signature.decode("ascii", "replace")
    if not _rsa_verify(manifest_bytes, signature, n, e):
        return False, "更新清单签名验证失败"
    try:
        parsed = parse_manifest(manifest_bytes.decode("utf-8"))
    except Exception:  # noqa: BLE001
        return False, "更新清单格式不正确"
    if expect_version:
        want = normalize_tag(expect_version)
        if not want or parsed["version"] != want:
            return False, "更新清单版本与待更新版本不一致"
    expected = parsed["files"].get(EXE_NAME, "")
    if not expected:
        return False, "更新清单中没有安装包摘要"
    if not os.path.isfile(exe_path):
        return False, "安装包不存在"
    if not hmac.compare_digest(sha256_file(exe_path), expected):
        return False, "安装包 SHA-256 与清单不一致"
    return True, ""


def fetch_release_file(tag, name, timeout=15):
    """从官方 GitHub Release 下载清单或签名文件（不经第三方镜像）。"""
    tag = normalize_tag(tag) or str(tag)
    url = "https://github.com/%s/releases/download/%s/%s" % (REPO, tag, name)
    limit = _MANIFEST_READ_LIMIT if name == MANIFEST_NAME else _SIGNATURE_READ_LIMIT
    status, body, _final = net.http_get(url, headers={"User-Agent": _UA},
                                        timeout=timeout, max_bytes=limit)
    if status != 200:
        raise OSError("HTTP %d" % status)
    return body


def verify_downloaded_exe(exe_path, tag, timeout=15, public_key=None):
    """下载官方清单与签名并校验已下载的 exe。返回 (ok, 原因)。"""
    try:
        manifest = fetch_release_file(tag, MANIFEST_NAME, timeout=timeout)
        signature = fetch_release_file(tag, SIGNATURE_NAME, timeout=timeout)
    except Exception as e:  # noqa: BLE001
        return False, "获取更新清单或签名失败：%s" % e
    return verify_release(exe_path, manifest, signature, expect_version=tag, public_key=public_key)


def can_self_update():
    return paths.is_frozen()


def build_update_script(restart=True):
    """生成纯 ASCII 的替换批处理。

    路径（可能含 &、%、空格、非 GBK 字符）不经批处理文本传递，而是由父进程放进
    Unicode 环境变量 CDM_SRC / CDM_DST / CDM_BAK，批处理只用 `set "X=%CDM_X%"` 取值，
    以双引号包裹使用，避免转义与代码页问题。成功：备份旧程序→替换→按需重启→清理；
    失败：用备份恢复旧程序并启动旧版。
    """
    lines = [
        "@echo off",
        "setlocal DisableDelayedExpansion",
        'set "SRC=%CDM_SRC%"',
        'set "DST=%CDM_DST%"',
        'set "BAK=%CDM_BAK%"',
        'set "RETRY=%CDM_RETRY%"',
        'set "PING=%CDM_PING%"',
        'set "RESTART=%CDM_RESTART%"',
        "set N=0",
        ":backup",
        'copy /y "%DST%" "%BAK%" >nul 2>nul',
        "if errorlevel 1 goto fail",
        ":wait",
        'move /y "%SRC%" "%DST%" >nul 2>nul',
        "if errorlevel 1 goto retry",
        'if exist "%SRC%" goto retry',
        "goto done",
        ":retry",
        "set /a N+=1",
        "if %N% GEQ %RETRY% goto fail",
        "ping -n %PING% 127.0.0.1 >nul",
        "goto wait",
        ":done",
        'if "%RESTART%"=="1" start "" "%DST%"',
        'del "%BAK%" >nul 2>nul',
        'del "%SRC%" >nul 2>nul',
        "goto clean",
        ":fail",
        'if exist "%BAK%" copy /y "%BAK%" "%DST%" >nul 2>nul',
        'if exist "%DST%" if "%RESTART%"=="1" start "" "%DST%"',
        ":clean",
        'del "%~f0" >nul 2>nul',
    ]
    return "\r\n".join(lines) + "\r\n"


def apply_update(new_exe, target_exe, restart=True, retries=120):
    """拉起替换脚本：等待旧进程退出后备份、替换 exe 并按需重启。

    返回 True 表示已经拉起替换脚本；调用方应立刻退出程序。
    """
    import subprocess
    import tempfile
    new_exe = os.path.abspath(str(new_exe))
    target_exe = os.path.abspath(str(target_exe))
    if not (os.path.isfile(new_exe) and os.path.isfile(target_exe)):
        return False
    if os.path.normcase(new_exe) == os.path.normcase(target_exe):
        return False
    backup = "%s.%d.cdmbak" % (target_exe, os.getpid())
    script = os.path.join(tempfile.gettempdir(),
                          "_cdm_apply_update_%d_%s.cmd" % (os.getpid(), os.urandom(4).hex()))
    try:
        with open(script, "w", encoding="ascii", newline="") as f:
            f.write(build_update_script(restart=restart))
    except Exception:
        return False
    env = os.environ.copy()
    env.update({
        "CDM_SRC": new_exe,
        "CDM_DST": target_exe,
        "CDM_BAK": backup,
        "CDM_RETRY": str(max(1, int(retries))),
        "CDM_PING": "2",
        "CDM_RESTART": "1" if restart else "0",
    })
    try:
        flags = 0
        if hasattr(subprocess, "DETACHED_PROCESS"):
            flags = (subprocess.DETACHED_PROCESS
                     | subprocess.CREATE_NEW_PROCESS_GROUP)
        subprocess.Popen(["cmd", "/c", script], close_fds=True,
                         creationflags=flags, shell=False, env=env)
        return True
    except Exception:
        try:
            os.remove(script)
        except OSError:
            pass
        return False


def download_dir():
    import tempfile
    d = os.path.join(tempfile.gettempdir(), "classDesktopManager-update")
    try:
        os.makedirs(d, exist_ok=True)
    except OSError:
        return tempfile.gettempdir()
    return d
