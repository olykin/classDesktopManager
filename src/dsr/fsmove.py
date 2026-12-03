# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""文件移动：复制到目标位置 → 校验 → 隐藏原文件 → 延迟删除。

为什么不用 ``shutil.move``：

* 跨盘时它也是先整份复制再删除，但中途失败会留下半个文件；
* 同盘时它直接改名，文件瞬间消失。老师正好在这一刻双击打开，
  拿到的就是一条已经失效的路径（或者干脆打不开）。

这里的顺序是：先写到目标目录里的 ``*.cdmpart`` 临时名，校验通过后
``os.replace`` 成正式文件名（正式名一出现内容就是完整的），再给原文件
加上隐藏属性并删除；删不掉（被占用）就先等一会儿再重试几次。仍然失败
就撤掉刚复制的副本、恢复原文件属性并抛 :class:`MoveError`，保证不会
出现「两边各一份」的半吊子状态。
"""
from __future__ import annotations

import hashlib
import os
import shutil
import time

from . import winapi

CHUNK = 1024 * 1024
# 超过这个大小的文件只比对首尾各 4 MB 的散列，避免移动大视频时多读一遍
SAMPLE_LIMIT = 256 * 1024 * 1024
SAMPLE_BYTES = 4 * 1024 * 1024
HIDE_DELAY = 0.35          # 隐藏原文件后等多久再删（秒）
RETRIES = 6
PART_SUFFIX = ".cdmpart"


class MoveError(Exception):
    """移动失败。``target`` 是打算放到的位置（可能已经写入失败）。"""

    def __init__(self, message, target=""):
        super().__init__(message)
        self.target = target


def _digest(path, sample=SAMPLE_BYTES):
    """计算内容摘要；大文件只算首尾，避免整份再读一遍。"""
    size = os.path.getsize(path)
    h = hashlib.sha256()
    with open(path, "rb") as f:
        if size > sample * 4:
            h.update(f.read(sample))
            f.seek(size - sample)
            h.update(f.read(sample))
            h.update(("|%d" % size).encode("ascii"))
        else:
            while True:
                block = f.read(CHUNK)
                if not block:
                    break
                h.update(block)
    return h.hexdigest()


def _verify(src, dst):
    """校验复制结果，返回 (是否一致, 原因)。"""
    try:
        if os.path.getsize(src) != os.path.getsize(dst):
            return False, "大小不一致"
        if _digest(src) != _digest(dst):
            return False, "内容不一致"
    except OSError as exc:
        return False, str(exc)
    return True, ""


def _remove_quiet(path):
    try:
        os.remove(path)
    except OSError:
        pass


def _set_hidden(path, hidden):
    try:
        return bool(winapi.set_hidden(path, hidden))
    except Exception:
        return False


def move(src, target, delay=HIDE_DELAY, retries=RETRIES, log=None):
    """把 ``src`` 移到 ``target``（目标名由调用方保证不重复）。

    :param delay: 隐藏原文件后等待多少秒再删除。
    :param retries: 原文件被占用时的重试次数。
    :param log: 可选的 ``log(msg)`` 回调，用于写应用日志。
    :returns: 实际写入的目标路径。
    """
    def _log(msg):
        if log:
            try:
                log(msg)
            except Exception:
                pass

    src = os.path.abspath(src)
    target = os.path.abspath(target)
    if not os.path.exists(src):
        raise MoveError("源文件已经不存在", target)
    os.makedirs(os.path.dirname(target) or ".", exist_ok=True)

    part = target + PART_SUFFIX
    _remove_quiet(part)
    try:
        shutil.copy2(src, part)
        ok, why = _verify(src, part)
        if not ok:
            raise MoveError("复制后校验失败（%s）" % why, target)
        os.replace(part, target)
    except MoveError:
        _remove_quiet(part)
        raise
    except Exception as exc:  # noqa: BLE001
        _remove_quiet(part)
        raise MoveError("复制失败：%s" % exc, target)

    _log("复制并校验完成：%s -> %s" % (src, target))

    # 原文件先藏起来再删：两边同时存在的这一小会儿，就算被双击也只会打开
    # 一个隐藏文件，不会出现「文件正在被移动」的报错。删除先试一次，正常
    # 情况立刻成功（批量归档不至于每个文件都等一会儿）；被占用时再等一等
    # 重试，给缩略图/杀毒/预览窗格一点放手的时间。
    hidden = _set_hidden(src, True)

    last = None
    for i in range(max(1, int(retries))):
        try:
            os.remove(src)
            return target
        except FileNotFoundError:
            return target
        except OSError as exc:
            last = exc
            time.sleep(delay if i == 0 and delay > 0 else 0.15 + 0.12 * i)

    # 删不掉：撤销副本，恢复原文件，保持「要么整个移走、要么原样不动」
    _remove_quiet(target)
    if hidden:
        _set_hidden(src, False)
    raise MoveError("原文件正被占用，请关掉打开它的程序后再试", target)
