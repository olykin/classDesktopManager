# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""桌面目录监视：轮询发现「新出现或被修改的文件」，等文件稳定后再上报。

只监视桌面**根目录**，不递归子文件夹（子文件夹正是老师最终要放的位置）。

稳定性判定（替代旧版「采样 2 次或等满 6 秒 / 300 秒后强行上报」）：
* 每次快照记录每个候选文件的身份与状态：
  ``(st_dev, st_ino, size, mtime_ns, ctime_ns)``；
* 新名字，或已见过的文件其签名发生变化（内容被追加/覆盖、被替换成新文件），
  都进入「待稳定」队列并从这一刻重新计时；
* 只有连续至少 ``MIN_STABLE_HITS`` 次观测签名完全一致、大小 > 0，
  且距最后一次变化至少 ``stable_window(size)`` 秒，才上报一次；
* 文件大小越大，稳定等待越久（见 :func:`stable_window`），避免大文件/慢速 U 盘
  还在复制时被过早提醒；
* 没有任何「超时强行上报」：一直写不完的文件只会继续等待，不会误报。
"""
from __future__ import annotations

import os
import stat
import threading
import time

from . import config

IGNORE_SUFFIX = (
    ".tmp", ".temp", ".part", ".crdownload", ".partial", ".download",
    ".!ut", ".bak~",
)
IGNORE_PREFIX = ("~$", "~", ".", "$")

MIN_STABLE_HITS = 2          # 连续多少次观测签名一致才认为稳定
BASE_STABLE_SECONDS = 2.0    # 普通大小文件：最后一次变化后至少稳定这么久
MB = 1024 * 1024
# (大小阈值(字节), 稳定等待秒数)，从大到小匹配
STABLE_WINDOWS = (
    (64 * MB, 8.0),
    (8 * MB, 4.0),
    (1 * MB, 3.0),
)


def stable_window(size):
    """按文件大小返回「最后一次变化后至少保持稳定」的秒数。"""
    try:
        n = int(size)
    except (TypeError, ValueError):
        n = 0
    for threshold, seconds in STABLE_WINDOWS:
        if n >= threshold:
            return seconds
    return BASE_STABLE_SECONDS


def _is_candidate(name):
    low = name.lower()
    if low == "desktop.ini" or low == "thumbs.db":
        return False
    if low.endswith(IGNORE_SUFFIX):
        return False
    # 快捷方式永远不提醒：老师桌面上通常有一大堆 .lnk
    if config.is_shortcut(name):
        return False
    for p in IGNORE_PREFIX:
        if name.startswith(p):
            return False
    return True


class DesktopWatcher(threading.Thread):
    """后台线程，轮询桌面目录。

    线程停止事件使用独立名称 ``_stop_event``，不覆盖 ``threading.Thread`` 的内部方法。
    """

    def __init__(self, desktop_path, interval=1.0, on_new_file=None,
                 on_error=None, clock=None):
        super().__init__(name="DesktopWatcher", daemon=True)
        self.desktop_path = desktop_path
        self.interval = max(0.3, float(interval))
        self.on_new_file = on_new_file
        self.on_error = on_error
        self._clock = clock or time.time

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._paused = False
        self._known = {}          # name -> 签名元组
        self._pending = {}        # name -> {"sig", "hits", "first", "stable_since"}
        self.primes_done = threading.Event()

    # ------------------------------------------------------------- 控制
    def stop(self):
        self._stop_event.set()

    def set_paused(self, paused):
        with self._lock:
            self._paused = bool(paused)

    @property
    def paused(self):
        return self._paused

    def set_interval(self, interval):
        with self._lock:
            self.interval = max(0.3, float(interval))

    def rescan(self, desktop_path=None):
        """重新建立基线并清空待上报队列。

        只应在切换监视目录时调用（:meth:`set_desktop`）；归档/移动单个文件后
        只能用 :meth:`acknowledge` / :meth:`register_reminder` 处理那一个文件，
        否则会把刚到、还在等待稳定的其他文件误记为已知而漏提醒。
        """
        with self._lock:
            if desktop_path:
                self.desktop_path = desktop_path
            self._known = self._snapshot() or {}
            self._pending.clear()

    def set_desktop(self, desktop_path):
        self.rescan(desktop_path)

    def register_reminder(self, name):
        """应用登记：named 文件已经/即将弹出提醒。返回它是否来自本监视器的待上报队列。"""
        with self._lock:
            if name in self._pending:
                self._pending.pop(name, None)
                return True
            return name in self._known

    def acknowledge(self, name):
        """应用登记：name 已被处理（归档成功/文件已移走）。

        只移除这一个文件：待上报队列里去掉它；如果它在目录里还暂时存在（例如原文件
        已被标记删除、但别的程序仍持有句柄），就用当前签名把它记进基线，避免过一会儿
        又把它当成「新文件」重复提醒。其他文件的观察状态完全不受影响。
        """
        with self._lock:
            self._pending.pop(name, None)
            sig = self._snapshot_one(name)
            if sig is None:
                self._known.pop(name, None)
            else:
                self._known[name] = sig

    # ------------------------------------------------------------- 内部
    def _snapshot_one(self, name):
        try:
            if not _is_candidate(name):
                return None
            st = os.lstat(os.path.join(self.desktop_path, name))
            if not stat.S_ISREG(st.st_mode):
                return None
            return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
        except OSError:
            return None

    def _snapshot(self):
        """返回 {name: sig}；目录整体不可读时返回 None（保留旧基线，不误判文件消失）。"""
        out = {}
        try:
            with os.scandir(self.desktop_path) as it:
                for entry in it:
                    try:
                        if not entry.is_file(follow_symlinks=False):
                            continue
                    except OSError:
                        continue
                    if not _is_candidate(entry.name):
                        continue
                    try:
                        # 注意：Windows 上 DirEntry.stat() 的 st_dev / st_ino 是 0，
                        # 必须用 os.lstat 才能拿到真实的卷序列号与文件索引，
                        # 否则「同名换文件」无法与旧签名区分，且与 _snapshot_one 不一致。
                        st = os.lstat(os.path.join(self.desktop_path, entry.name))
                        sig = (st.st_dev, st.st_ino, st.st_size,
                               st.st_mtime_ns, st.st_ctime_ns)
                    except OSError:
                        continue
                    out[entry.name] = sig
        except Exception as e:  # noqa: BLE001
            if self.on_error:
                try:
                    self.on_error(e)
                except Exception:  # noqa: BLE001
                    pass
            return None
        return out

    def _prime(self):
        with self._lock:
            self._known = self._snapshot() or {}
            self._pending.clear()

    def _emit(self, name, size, mtime):
        path = os.path.join(self.desktop_path, name)
        try:
            if self.on_new_file:
                self.on_new_file(path, size, mtime)
        except Exception:  # noqa: BLE001
            pass

    def _tick(self, now=None):
        """执行一次轮询，返回本次上报的 [(name, size, mtime)] 并调用回调。"""
        with self._lock:
            current = self._snapshot()
            if current is None:
                return []
            if self._paused:
                self._known = current
                self._pending.clear()
                return []
            if now is None:
                now = self._clock()
            emits = []
            # 已消失的文件不再等待
            for name in list(self._pending.keys()):
                if name not in current:
                    self._pending.pop(name, None)

            for name, sig in current.items():
                info = self._pending.get(name)
                if info is not None:
                    if sig == info["sig"]:
                        info["hits"] += 1
                    else:
                        info.update(sig=sig, hits=1, stable_since=now)
                else:
                    prev = self._known.get(name)
                    if prev is None or prev != sig:
                        # 新名字，或已知文件被修改/替换：重新观察、重新计时
                        self._pending[name] = {"sig": sig, "hits": 1,
                                               "first": now, "stable_since": now}

            # 稳定性判定（无超时强报）
            for name, info in list(self._pending.items()):
                size = info["sig"][2]
                window = stable_window(size)
                ready = (size > 0 and info["hits"] >= MIN_STABLE_HITS
                         and (now - info["stable_since"]) >= window)
                if ready:
                    self._pending.pop(name, None)
                    emits.append((name, size, info["sig"][3] / 1e9))
            self._known = current
        # 回调放在锁外，避免回调里再调用 watcher 造成阻塞
        for name, size, mtime in emits:
            self._emit(name, size, mtime)
        return emits

    def run(self):
        try:
            self._prime()
        finally:
            self.primes_done.set()
        while not self._stop_event.wait(self.interval):
            try:
                self._tick()
            except Exception as e:  # noqa: BLE001
                if self.on_error:
                    try:
                        self.on_error(e)
                    except Exception:  # noqa: BLE001
                        pass


def desktop_snapshot(path):
    """给旧调用方用的快照：{name: (size, mtime)}。目录不可读时返回 {}。"""
    watcher = DesktopWatcher(path)
    snap = watcher._snapshot() or {}
    return {name: (sig[2], sig[3] / 1e9) for name, sig in snap.items()}
