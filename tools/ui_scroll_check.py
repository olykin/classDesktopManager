# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""真实设置窗口里的触控/滚轮自检：在真实控件上发事件，看页面是否翻动。"""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, HERE)

from dsr import config, winapi  # noqa: E402

ok_all = True


def check(name, cond, extra=""):
    global ok_all
    ok_all = ok_all and bool(cond)
    print("%-4s %s %s" % ("PASS" if cond else "FAIL", name, extra), flush=True)


def yview(area):
    a, b = area.canvas.yview()
    return a, b


def px(n):
    return int(round(n * 1.25))


def gesture(w, x, y, dy, steps=10):
    w.event_generate("<Button-1>", x=x, y=y, rootx=w.winfo_rootx() + x,
                     rooty=w.winfo_rooty() + y)
    for i in range(1, steps + 1):
        w.event_generate("<B1-Motion>", state=0x100, x=x,
                         y=y + dy * i // steps,
                         rootx=w.winfo_rootx() + x,
                         rooty=w.winfo_rooty() + y + dy * i // steps)
    w.event_generate("<ButtonRelease-1>", state=0x0, x=x, y=y + dy,
                     rootx=w.winfo_rootx() + x,
                     rooty=w.winfo_rooty() + y + dy)


def gesture_abs(w, x0, y0, dy, steps=10):
    """按屏幕坐标拖动：内容一滚动，控件自己的 y 就变了，所以坐标要提前定死。"""
    w.event_generate("<Button-1>", x=5, y=5, rootx=x0, rooty=y0)
    for i in range(1, steps + 1):
        w.event_generate("<B1-Motion>", state=0x100, x=5, y=5,
                         rootx=x0, rooty=y0 + dy * i // steps)
    w.event_generate("<ButtonRelease-1>", state=0x0, x=5, y=5,
                     rootx=x0, rooty=y0 + dy)


def main():
    winapi.set_dpi_awareness()
    cfg = config.load()
    cfg.update({"desktop_path": os.environ.get("TEMP", "."), "first_run": False})

    import tkinter as tk
    root = tk.Tk()
    root.withdraw()

    from dsr.app import App
    app = App(root, cfg)
    app.open_settings()
    win = app.settings_window
    root.update()
    root.after(50, lambda: None)
    root.update()

    # 找一页内容比视口高的（常规页内容短，滚不动）
    area = None
    for i, page in enumerate(win.pages):
        win.goto(i)
        root.update()
        if page.body.winfo_reqheight() > page.canvas.winfo_height() + 4:
            area = page
            name = win._titles[i][0]
            break
    check("找到内容溢出的页面", area is not None,
          "第 %d 页 %s" % (i, name if area else ""))
    if area is None:
        print("\n没有可测试的页面")
        return 1
    a0, b0 = yview(area)
    check("内容比视口高", b0 - a0 < 0.999, "view=(%.3f, %.3f)" % (a0, b0))

    kids = []

    def walk(w, depth=0):
        for c in w.winfo_children():
            kids.append(c)
            walk(c, depth + 1)
    walk(area.body)

    # 1. 滚轮落在子控件上
    target = next((k for k in kids if isinstance(k, tk.Label)), None)
    check("找到普通子控件", target is not None)
    target.event_generate("<MouseWheel>", delta=-360, x=4, y=4,
                          rootx=target.winfo_rootx() + 4,
                          rooty=target.winfo_rooty() + 4)
    root.update()
    check("滚轮在设置页生效", yview(area)[0] > a0,
          "%.3f -> %.3f" % (a0, yview(area)[0]))
    area.to_top()
    root.update()

    # 2. 上滑翻页
    a0, _ = yview(area)
    gesture(target, 30, px(30), dy=-px(120))
    root.update()
    a1 = yview(area)[0]
    check("上滑能往下翻", a1 > a0, "%.3f -> %.3f" % (a0, a1))

    # 3. 下滑回去（用视口里当前可见的控件）
    root.update()
    gx = area.canvas.winfo_rootx() + px(30)
    gy = area.canvas.winfo_rooty() + px(40)
    under = area.canvas.winfo_containing(gx, gy)
    ok_under = under is not None and under is not area.canvas
    a0 = yview(area)[0]
    if ok_under:
        gesture(under, gx - under.winfo_rootx(), gy - under.winfo_rooty(),
                dy=px(140))
        root.update()
    check("下滑能回到上面", ok_under and yview(area)[0] < a0,
          "%s %.3f -> %.3f" % (under, a0, yview(area)[0]))

    # 4. 开关：滑动不误触、点击要生效（先把开关滚到视口里）
    sw = None
    for frac in (0.2, 0.4, 0.6, 0.8, 0.0):
        area.canvas.yview_moveto(frac)
        root.update()
        top = area.canvas.winfo_rooty()
        bottom = top + area.canvas.winfo_height()
        for k in kids:
            if k.__class__.__name__ not in ("Switch", "CheckRow"):
                continue
            y = k.winfo_rooty() + k.winfo_height() // 2
            if top + 40 < y < bottom - 40:
                sw = k
                break
        if sw is not None:
            break
    if sw is None:
        print("SKIP 本页没有开关", flush=True)
    else:
        get_val = (lambda: sw.value) if hasattr(sw, "value") else (lambda: sw.var.get())
        v0 = get_val()
        cx = sw.winfo_rootx() + sw.winfo_width() // 2
        cy = sw.winfo_rooty() + sw.winfo_height() // 2
        a0 = yview(area)[0]
        gesture_abs(sw, cx, cy, dy=-px(100))
        root.update()
        check("设置页滑动不误触开关", get_val() == v0,
              "%r -> %r" % (v0, get_val()))
        check("从开关上也能滑页面", yview(area)[0] > a0,
              "%.3f -> %.3f" % (a0, yview(area)[0]))
        sw.event_generate("<Button-1>", x=5, y=5)
        sw.event_generate("<ButtonRelease-1>", x=5, y=5)
        root.update()
        check("设置页点击仍能切换", get_val() != v0,
              "%r -> %r" % (v0, get_val()))

    app.shutdown()
    print("\n%s" % ("全部通过" if ok_all else "有失败项"))
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
