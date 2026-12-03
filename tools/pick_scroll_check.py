# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""选择归档文件夹窗口的滚动自检：滚轮 + 触控拖动。"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "src"))

from dsr import config, winapi  # noqa: E402

ok_all = True


def check(name, cond, extra=""):
    global ok_all
    ok_all = ok_all and bool(cond)
    print("%-4s %s %s" % ("PASS" if cond else "FAIL", name, extra), flush=True)


def main():
    winapi.set_dpi_awareness()
    base = os.path.join(tempfile.gettempdir(), "dsr_pick_check")
    desktop = os.path.join(base, "桌面")
    shutil.rmtree(base, ignore_errors=True)
    for i in range(30):
        os.makedirs(os.path.join(desktop, "文件夹%02d" % i), exist_ok=True)

    cfg = config.load()
    cfg.update({"desktop_path": desktop, "first_run": False})

    import tkinter as tk
    from dsr.ui_pick import FolderPicker
    from dsr.uishared import px

    root = tk.Tk()
    root.withdraw()

    class _App:
        pass

    app = _App()
    app.root = root
    app.cfg = cfg
    app.desktop = desktop
    app.place_file = lambda *a, **k: None

    pick = FolderPicker(app, os.path.join(desktop, "试卷.docx"), 1024, "桌面",
                        "docx", lambda s: None)
    root.update()

    lst = pick.lst
    n = lst.size()
    check("列表有足够多条目", n > 12, "%d 条" % n)
    a0 = lst.yview()[0]
    check("列表内容可滚动", lst.yview()[1] < 0.999,
          "view=(%.3f, %.3f)" % lst.yview())

    # 滚轮
    lst.event_generate("<MouseWheel>", delta=-120, x=6, y=6,
                       rootx=lst.winfo_rootx() + 6,
                       rooty=lst.winfo_rooty() + 6)
    root.update()
    a1 = lst.yview()[0]
    check("滚轮能滚列表", a1 > a0, "%.3f -> %.3f" % (a0, a1))

    # 触控拖动：往上滑 -> 往下翻
    lst.yview_moveto(0)
    root.update()
    y0 = lst.winfo_rooty() + px(20)
    x0 = lst.winfo_rootx() + px(30)
    lst.event_generate("<Button-1>", x=px(30), y=px(20), rootx=x0, rooty=y0)
    for i in range(1, 7):
        lst.event_generate("<B1-Motion>", state=0x100, x=px(30),
                           y=px(20) - i * px(20), rootx=x0,
                           rooty=y0 - i * px(20))
    lst.event_generate("<ButtonRelease-1>", state=0x0, x=px(30),
                       y=px(20) - px(120), rootx=x0, rooty=y0 - px(120))
    root.update()
    a2 = lst.yview()[0]
    check("手指上滑能往下翻", a2 > 0.0, "0.000 -> %.3f" % a2)

    # 再滑回去
    y1 = lst.winfo_rooty() + px(20)
    lst.event_generate("<Button-1>", x=px(30), y=px(20), rootx=x0, rooty=y1)
    for i in range(1, 7):
        lst.event_generate("<B1-Motion>", state=0x100, x=px(30),
                           y=px(20) + i * px(20), rootx=x0,
                           rooty=y1 + i * px(20))
    lst.event_generate("<ButtonRelease-1>", state=0x0, x=px(30),
                       y=px(140), rootx=x0, rooty=y1 + px(120))
    root.update()
    a3 = lst.yview()[0]
    check("手指下滑能回到上面", a3 < a2, "%.3f -> %.3f" % (a2, a3))

    pick._cancel()
    root.update()
    root.destroy()
    shutil.rmtree(base, ignore_errors=True)
    print("\n%s" % ("全部通过" if ok_all else "有失败项"))
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
