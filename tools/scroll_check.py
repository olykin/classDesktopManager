# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""触控滚动自检：滚轮和拖动都要能作用在内容控件上，且滑动时不误触开关。"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import tkinter as tk  # noqa: E402

from dsr.uikits import ScrollArea, Switch  # noqa: E402
from dsr.uishared import px  # noqa: E402

ok_all = True


def check(name, cond, extra=""):
    global ok_all
    ok_all = ok_all and bool(cond)
    print("%-4s %s %s" % ("PASS" if cond else "FAIL", name, extra), flush=True)


def yview(area):
    area.canvas.update_idletasks()
    return area.canvas.yview()[0]


def gesture(widget, x, y, dx=0, dy=0, steps=4):
    """在 widget 上按下并拖动 (dx, dy) 后松开。"""
    root = widget.winfo_toplevel()
    sx, sy = widget.winfo_rootx() + x, widget.winfo_rooty() + y
    widget.event_generate("<Button-1>", x=x, y=y, rootx=sx, rooty=sy)
    for i in range(1, steps + 1):
        nx = int(x + dx * i / float(steps))
        ny = int(y + dy * i / float(steps))
        widget.event_generate("<B1-Motion>", x=nx, y=ny,
                              rootx=sx + int(dx * i / float(steps)),
                              rooty=sy + int(dy * i / float(steps)),
                              state=0x100)
    widget.event_generate("<ButtonRelease-1>", x=x + dx, y=y + dy,
                          rootx=sx + dx, rooty=sy + dy, state=0x100)
    root.update()


def main():
    root = tk.Tk()
    root.title("scroll check")
    root.geometry("%dx%d+%d+%d" % (px(460), px(360), 80, 80))
    area = ScrollArea(root)
    area.pack(fill="both", expand=True)

    var = tk.BooleanVar(value=False)
    sw = Switch(area.body, var, bg=area.body.cget("bg"))
    sw.pack(anchor="w", padx=px(16), pady=px(8))

    rows = []
    for i in range(40):
        lbl = tk.Label(area.body, text="设置选项 %d" % i,
                       bg=area.body.cget("bg"), anchor="w",
                       font=("Microsoft YaHei UI", 10))
        lbl.pack(fill="x", padx=px(16), pady=px(6))
        rows.append(lbl)

    root.update()
    check("内容比视口高", area.canvas.yview()[1] < 0.99,
          "view=%s" % (area.canvas.yview(),))

    # 1. 滚轮停在普通 Label 上
    before = yview(area)
    rows[6].event_generate("<MouseWheel>", delta=-120,
                           x=px(10), y=px(6),
                           rootx=rows[6].winfo_rootx() + px(10),
                           rooty=rows[6].winfo_rooty() + px(6))
    root.update()
    check("滚轮在子控件上生效", yview(area) > before,
          "%.3f -> %.3f" % (before, yview(area)))

    # 2. 从下往上滑（手指上移）应向下翻
    area.to_top()
    root.update()
    before = yview(area)
    gesture(rows[8], px(20), px(8), dy=-px(180))
    check("上滑能向下翻页", yview(area) > before,
          "%.3f -> %.3f" % (before, yview(area)))

    # 3. 从上往下滑应回到上面（用当前视口里的控件，别用已经滚出去的行）
    before = yview(area)
    root.update()
    px_root = area.canvas.winfo_rootx() + px(40)
    py_root = area.canvas.winfo_rooty() + px(60)
    under = area.canvas.winfo_containing(px_root, py_root)
    ok_under = under is not None and under is not area.canvas
    if ok_under:
        gesture(under, px_root - under.winfo_rootx(),
                py_root - under.winfo_rooty(), dy=px(180))
    check("下滑能回到上面", ok_under and yview(area) < before,
          "%s %.3f -> %.3f" % (under, before, yview(area)))

    # 4. 从开关上开始滑动：应该滚页面，不切换开关
    area.to_top()
    root.update()
    before = yview(area)
    flag = var.get()
    gesture(sw, px(10), px(10), dy=-px(160))
    check("从开关上滑也能滚页面", yview(area) > before,
          "%.3f -> %.3f" % (before, yview(area)))
    check("滑动不误触开关", var.get() == flag, "value=%s" % var.get())

    # 5. 正常点一下开关还是要能切换
    flag = var.get()
    gesture(sw, px(10), px(10))
    check("点击仍能切换开关", var.get() != flag, "value=%s" % var.get())

    root.destroy()
    print("\n%s" % ("全部通过" if ok_all else "有失败项"))
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
