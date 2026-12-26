# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""可移动磁盘（U 盘）文件检索。

用途：判断桌面新出现的文件是否来自 U 盘。
策略：在可移动磁盘上按“同名 + 同大小 + 同修改时间”查找源文件，命中才认定来自 U 盘。
带缓存、重扫限频与时间预算，避免拖慢主流程或反复整盘扫描。
"""
from __future__ import annotations

import os
import threading
import time

from . import winapi

SKIP_DIRS = {
    "$RECYCLE.BIN", "System Volume Information", ".Trash", ".Trashes",
    "$WinREAgent", "Config.Msi", "Recovery",
}

_cache_lock = threading.Lock()
# root -> (上次整盘扫描时间, {(lowername, size): [(mtime, path), ...]})
_index_cache = {}
_scan_locks = {}             # root -> 串行化同一磁盘的整盘扫描
CACHE_TTL = 180.0
RESCAN_MIN_INTERVAL = 30.0   # 同一磁盘两次整盘重扫的最小间隔（秒）
MTIME_TOLERANCE = 2.0        # FAT 时间戳只有 2 秒粒度，允许 ±2 秒误差


def removable_roots():
    return [r for r in winapi.list_removable_drives() if os.path.isdir(r)]


def _index_drive(root, budget=6.0, max_entries=120000):
    """索引一个磁盘（广度优先，有深度与条目上限）。"""
    t0 = time.time()
    index = {}
    queue = [(root, 0)]
    count = 0
    while queue:
        if time.time() - t0 > budget or count > max_entries:
            break
        path, depth = queue.pop(0)
        try:
            with os.scandir(path) as it:
                for entry in it:
                    count += 1
                    if count > max_entries:
                        break
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if depth < 4 and entry.name not in SKIP_DIRS \
                                    and not entry.name.startswith("."):
                                queue.append((entry.path, depth + 1))
                        elif entry.is_file(follow_symlinks=False):
                            st = entry.stat(follow_symlinks=False)
                            key = (entry.name.lower(), st.st_size)
                            index.setdefault(key, []).append(
                                (float(st.st_mtime), entry.path))
                    except OSError:
                        continue
        except (OSError, PermissionError):
            continue
    return index


def _get_index(root, force=False):
    """取磁盘索引。

    force=True 表示「缓存里没找到，想重扫一次」：但同一磁盘距上次整盘扫描不足
    RESCAN_MIN_INTERVAL 秒时直接复用旧索引，避免每来一个文件就把整盘重扫一遍。
    """
    def _fresh(now):
        hit = _index_cache.get(root)
        if not hit:
            return None
        age = now - hit[0]
        if age < CACHE_TTL and not force:
            return hit[1]
        if force and age < RESCAN_MIN_INTERVAL:
            return hit[1]
        return None

    with _cache_lock:
        cached = _fresh(time.time())
        if cached is not None:
            return cached
        scan_lock = _scan_locks.get(root)
        if scan_lock is None:
            scan_lock = threading.Lock()
            _scan_locks[root] = scan_lock
    with scan_lock:
        # 等锁期间别的线程可能已经扫完了，再检查一次
        with _cache_lock:
            cached = _fresh(time.time())
            if cached is not None:
                return cached
        idx = _index_drive(root)
        with _cache_lock:
            _index_cache[root] = (time.time(), idx)
        return idx


def invalidate(root=None):
    with _cache_lock:
        if root is None:
            _index_cache.clear()
        else:
            _index_cache.pop(root, None)


def _match_in_index(idx, key, mtime):
    """在索引里找同名同大小且修改时间吻合、此刻仍存在的文件。"""
    for file_mtime, file_path in idx.get(key) or ():
        if abs(file_mtime - mtime) > MTIME_TOLERANCE:
            continue
        try:
            if os.path.isfile(file_path):
                return file_path
        except OSError:
            continue
    return None


def find_source(name, size, mtime=None):
    """在所有可移动磁盘上查找同名、同大小、同修改时间的文件。

    返回 (磁盘根目录, 完整路径) 或 (None, None)。
    mtime 缺失或对不上都不算命中：宁可不认定来源，也不误判。
    """
    if not name or mtime is None:
        return None, None
    key = (name.lower(), int(size))
    try:
        want_mtime = float(mtime)
    except (TypeError, ValueError):
        return None, None
    for root in removable_roots():
        idx = _get_index(root)
        hit = _match_in_index(idx, key, want_mtime)
        if hit:
            return root, hit
        # 缓存可能过期，强制重建一次（受 RESCAN_MIN_INTERVAL 限频）
        idx = _get_index(root, force=True)
        hit = _match_in_index(idx, key, want_mtime)
        if hit:
            return root, hit
    return None, None


def drive_label(root):
    try:
        return root.rstrip("\\")
    except Exception:
        return root
