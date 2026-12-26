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

from . import net, paths

REPO = "olykin/classDesktopManager"
API_RELEASES = "https://api.github.com/repos/%s/releases" % REPO
LATEST_PAGE = "https://github.com/%s/releases/latest" % REPO
RELEASE_PAGE = "https://github.com/%s/releases" % REPO
EXE_NAME = "classDesktopManager.exe"
# ClassIsland 联动插件最新正式版的下载页（离线时用来兜底的已知最新版）
PLUGIN_TAG_FALLBACK = "1.1.0.0"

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


def can_self_update():
    return paths.is_frozen()


def apply_update(new_exe, target_exe, restart=True):
    """写一个等待旧进程退出的批处理，替换 exe 后重新启动。

    返回 True 表示已经拉起替换脚本；调用方应立刻退出程序。
    """
    import subprocess
    import tempfile
    if not (os.path.isfile(new_exe) and os.path.isfile(target_exe)):
        return False
    script = os.path.join(tempfile.gettempdir(), "_cdm_apply_update.cmd")
    lines = [
        "@echo off",
        "setlocal",
        "set SRC=%s" % new_exe,
        "set DST=%s" % target_exe,
        "set N=0",
        ":wait",
        "2>nul (move /y \"%SRC%\" \"%DST%\") && goto done",
        "set /a N+=1",
        "if %N% GEQ 120 goto fail",
        "ping -n 2 127.0.0.1 >nul",
        "goto wait",
        ":done",
        ("start \"\" \"%DST%\"" if restart else "rem updated"),
        "goto clean",
        ":fail",
        "rem failed to replace",
        ":clean",
        "del \"%~f0\"",
    ]
    try:
        with open(script, "w", encoding="gbk") as f:
            f.write("\r\n".join(lines) + "\r\n")
    except Exception:
        return False
    try:
        flags = 0
        if hasattr(subprocess, "DETACHED_PROCESS"):
            flags = (subprocess.DETACHED_PROCESS
                     | subprocess.CREATE_NEW_PROCESS_GROUP)
        subprocess.Popen(["cmd", "/c", script], close_fds=True,
                         creationflags=flags, shell=False)
        return True
    except Exception:
        return False


def download_dir():
    import tempfile
    d = os.path.join(tempfile.gettempdir(), "classDesktopManager-update")
    try:
        os.makedirs(d, exist_ok=True)
    except OSError:
        return tempfile.gettempdir()
    return d
