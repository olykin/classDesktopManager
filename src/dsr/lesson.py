# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""ClassIsland 课程联动：读取插件写的本地快照。

ClassIsland 插件（classisland-plugin）会在上课状态变化时，把当前课程写到
``%APPDATA%\\classDesktopManager\\classisland.json``，每 10 秒刷新一次心跳。
本模块只做只读解析，任何异常都退化为「没有课程信息」，绝不影响归档主流程。
"""
from __future__ import annotations

import json
import os
import time

from . import paths

SNAPSHOT_NAME = "classisland.json"
SCHEMA = 1
DEFAULT_MAX_AGE = 60  # 秒；超过这个时间没更新就当作 ClassIsland 已退出
# ClassIsland 联动插件的唯一 ID（决定它在 ClassIsland 数据目录下的文件夹名）
PLUGIN_ID = "olykin.classdesktopmanager"


def snapshot_path():
    return os.path.join(paths.appdata_dir(), SNAPSHOT_NAME)


def _load_snapshot():
    """不做新鲜度判断地读快照；缺失或损坏返回 None。

    插件版本信息不需要 ClassIsland 正在运行，所以单独拆出来。
    """
    try:
        with open(snapshot_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return None
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        return None
    return data


def read_raw(max_age=DEFAULT_MAX_AGE):
    """读取快照原始字典；文件缺失、损坏或过期时返回 None。"""
    data = _load_snapshot()
    if not data:
        return None
    try:
        updated = float(data.get("updated") or 0)
    except (TypeError, ValueError):
        return None
    if updated <= 0 or time.time() - updated / 1000.0 > max_age:
        return None
    return data


def current(max_age=DEFAULT_MAX_AGE):
    """当前正在上的课。

    返回 ``{"subject": "数学", "state": "OnClass", "next": "语文"}``；
    不在上课、没有科目或快照过期时返回 None。
    """
    data = read_raw(max_age)
    if not data:
        return None
    subject = str(data.get("subject") or "").strip()
    if not subject or not data.get("onClass"):
        return None
    return {
        "subject": subject,
        "state": str(data.get("state") or ""),
        "next": str(data.get("nextSubject") or "").strip(),
    }


def plugin_settings(max_age=DEFAULT_MAX_AGE):
    """插件设置页里保存的两项：不启用的课程 + 自动归档时间。"""
    data = read_raw(max_age)
    if not data:
        return {"excluded": [], "auto_time": ""}
    raw = data.get("excludedSubjects") or []
    excluded = []
    if isinstance(raw, list):
        excluded = [str(x).strip() for x in raw if str(x).strip()]
    return {
        "excluded": excluded,
        "auto_time": str(data.get("autoArchiveTime") or "").strip(),
    }


def describe(max_age=DEFAULT_MAX_AGE):
    """给设置界面用的一行状态说明。"""
    data = read_raw(max_age)
    if not data:
        if os.path.exists(snapshot_path()):
            return "快照已过期（ClassIsland 可能没在运行）"
        return "未连接：请先安装并启动 ClassIsland 与配套插件"
    subject = str(data.get("subject") or "").strip()
    state = str(data.get("state") or "")
    if data.get("onClass") and subject:
        return "当前课程：%s（%s）" % (subject, state or "OnClass")
    if subject:
        return "当前不是上课时间（%s，最近科目 %s）" % (state or "未知", subject)
    return "已连接 ClassIsland（%s，暂无课程）" % (state or "无状态")


def _manifest_version(plugin_dir):
    """读插件目录里 manifest.yml 的 version 字段；读不到返回 ""。"""
    try:
        with open(os.path.join(plugin_dir, "manifest.yml"), "r",
                  encoding="utf-8-sig") as f:
            for line in f:
                s = line.strip()
                if s.lower().startswith("version:"):
                    v = s.split(":", 1)[1].strip().strip("'\"")
                    if v:
                        return v
    except Exception:
        pass
    return ""


def _candidate_plugin_dirs():
    """可能装着联动插件的目录，按可信度排序、去重。"""
    dirs = []

    def add(p):
        p = str(p or "").strip()
        if p and p not in dirs:
            dirs.append(p)

    # 1) 快照里插件自己报告的安装目录（最准：跟着真实安装走）
    data = _load_snapshot()
    if data:
        add(data.get("pluginDir"))
        # 2) 正在运行的 ClassIsland 所在目录
    try:
        from . import winapi
        for exe in winapi.find_process_paths("ClassIsland"):
            base = os.path.dirname(exe)
            parent = os.path.dirname(base)
            for root in (base, parent):
                add(os.path.join(root, "data", "Plugins", PLUGIN_ID))
                add(os.path.join(root, "Plugins", PLUGIN_ID))
    except Exception:
        pass
    # 3) 常见安装位置
    home = os.path.expanduser("~")
    for base in (os.environ.get("APPDATA"), os.environ.get("LOCALAPPDATA"),
                 home):
        if not base:
            continue
        add(os.path.join(base, "ClassIsland", "Plugins", PLUGIN_ID))
        add(os.path.join(base, "ClassIsland", "data", "Plugins", PLUGIN_ID))
    add(os.path.join(home, "ClassIsland", "data", "Plugins", PLUGIN_ID))
    return dirs


def installed_plugin_version():
    """已安装的 ClassIsland 联动插件版本；没装或读不到时返回 ""。"""
    for pdir in _candidate_plugin_dirs():
        v = _manifest_version(pdir)
        if v:
            return v
    data = _load_snapshot()
    if data:
        return str(data.get("pluginVersion") or "").strip()
    return ""
