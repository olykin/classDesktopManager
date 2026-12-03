# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""文件移动自检：复制 → 校验 → 隐藏原文件 → 延迟删除，以及占用时的回滚。"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from dsr import fsmove, winapi  # noqa: E402

ok_all = True


def check(name, cond, extra=""):
    global ok_all
    ok_all = ok_all and bool(cond)
    print("%-4s %s %s" % ("PASS" if cond else "FAIL", name, extra), flush=True)


def read(path):
    with open(path, "rb") as f:
        return f.read()


def main():
    base = os.path.join(tempfile.gettempdir(), "cdm_move_check")
    shutil.rmtree(base, ignore_errors=True)
    src_dir = os.path.join(base, "桌面")
    dst_dir = os.path.join(base, "桌面", "数学")
    os.makedirs(src_dir, exist_ok=True)

    # ---------------- 正常移动 ----------------
    data = os.urandom(1024 * 1024 * 2)
    src = os.path.join(src_dir, "练习卷.docx")
    with open(src, "wb") as f:
        f.write(data)
    os.utime(src, (1700000000, 1700000000))
    dst = os.path.join(dst_dir, "练习卷.docx")
    got = fsmove.move(src, dst, delay=0.05, retries=1)
    check("返回的目标路径正确", got == dst, repr(got))
    check("目标文件内容一致", os.path.exists(dst) and read(dst) == data)
    check("原文件已删除", not os.path.exists(src))
    check("目标不是隐藏文件",
          not (winapi.file_attributes(dst) or 0) & winapi.FILE_ATTRIBUTE_HIDDEN)
    check("保留修改时间", abs(os.path.getmtime(dst) - 1700000000) < 2,
          "%s" % os.path.getmtime(dst))
    check("没有留下临时分片",
          not [n for n in os.listdir(dst_dir) if n.endswith(fsmove.PART_SUFFIX)],
          repr(os.listdir(dst_dir)))

    # ---------------- 原名带点、目录不存在 ----------------
    src2 = os.path.join(src_dir, "a.b.c.txt")
    with open(src2, "w", encoding="utf-8") as f:
        f.write("hello")
    dst2 = os.path.join(base, "新目录", "子目录", "a.b.c.txt")
    fsmove.move(src2, dst2, delay=0, retries=1)
    check("自动创建目标目录", read(dst2) == b"hello" and not os.path.exists(src2))

    # ---------------- 原文件被占用：回滚 ----------------
    src3 = os.path.join(src_dir, "被占用.pdf")
    with open(src3, "wb") as f:
        f.write(b"x" * 4096)
    dst3 = os.path.join(dst_dir, "被占用.pdf")
    holder = open(src3, "rb")
    try:
        try:
            fsmove.move(src3, dst3, delay=0, retries=2)
            raised = False
        except fsmove.MoveError as exc:
            raised = True
            reason = str(exc)
    finally:
        holder.close()
    check("被占用时抛 MoveError", raised)
    check("错误信息提示占用", "占用" in reason, reason)
    check("回滚后原文件还在", os.path.exists(src3))
    check("回滚后没有隐藏原文件",
          not (winapi.file_attributes(src3) or 0) & winapi.FILE_ATTRIBUTE_HIDDEN)
    check("回滚后不留副本", not os.path.exists(dst3))
    check("回滚后不留临时分片",
          not [n for n in os.listdir(dst_dir) if n.endswith(fsmove.PART_SUFFIX)])

    # ---------------- 隐藏属性控制 ----------------
    probe = os.path.join(base, "hidden_probe.txt")
    with open(probe, "w", encoding="utf-8") as f:
        f.write("p")
    check("设置隐藏", winapi.set_hidden(probe, True)
          and (winapi.file_attributes(probe) or 0) & winapi.FILE_ATTRIBUTE_HIDDEN)
    check("清除隐藏", winapi.set_hidden(probe, False)
          and not (winapi.file_attributes(probe) or 0) & winapi.FILE_ATTRIBUTE_HIDDEN)
    check("不存在的文件返回 False", winapi.set_hidden(
        os.path.join(base, "nope.txt"), True) is False)

    shutil.rmtree(base, ignore_errors=True)
    print("\n%s" % ("全部通过" if ok_all else "有失败项"))
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
