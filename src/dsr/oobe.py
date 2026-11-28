# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""首次启动引导（OOBE）。

三页：许可协议 -> 基础设置 -> 更新公告。
关闭窗口或退出引导不会写入完成标记，下次启动会重新出现。
"""
from __future__ import annotations

import math
import os
import subprocess
import sys
import threading
import tkinter as tk
import tkinter.font as tkfont

from PIL import Image, ImageDraw, ImageFilter, ImageTk

from . import paths, update
from .uishared import (
    ACCENT, ACCENT_D, FONT, S, font, px,
)

# ---------------------------------------------------------------- 配色
BG_L = "#F7FAFE"
BG_L2 = "#EDF3FB"
PANEL_TOP = "#DCEAFA"
PANEL_BOT = "#C6DDF6"
PANEL_LINE = "#CFE0F3"
INK = "#1B2B43"
SUB = "#5C6E88"
LINE = "#E1E9F4"
CARD = "#FFFFFF"
BLUE = "#2B6CB0"
BLUE_HOVER = "#3380C8"
BLUE_PRESS = "#22518A"
MINT = "#2F855A"
MUTED = "#8A99AE"
WARN = "#B7791F"

W = px(920)
H = px(612)
HEAD_H = px(84)
FOOT_H = px(98)
STAGE_H = H - HEAD_H - FOOT_H
LEFT_W = px(600)
PAD_L = px(58)
PAD_R = px(40)
CONTENT_W = LEFT_W - PAD_L - PAD_R

LICENSE_TEXT = (
    "GNU 通用公共许可证第 3 版（GPL-3.0-or-later）· 要点\n\n"
    "· 自由使用：个人、学校、商用都可以，不需要付费。\n"
    "· 自由修改：可以按自己的需要改代码，给自己或别人用。\n"
    "· 自由分享：可以复制、分发原版或修改后的版本。\n"
    "· 同一许可：分发修改版时，必须继续使用 GPL-3.0，\n"
    "  并把修改后的源代码一并公开。\n"
    "· 无担保：软件按「现状」提供，作者不承担使用造成的损失。\n\n"
    "完整条款以 GNU 官方英文原文为准：\n"
    "https://www.gnu.org/licenses/gpl-3.0.txt\n"
    "源码仓库：https://github.com/olykin/classDesktopManager"
)

FALLBACK_NOTES = [
    ("v1.9.0", "2026-11-28", [
        "内置覆盖更新：发现新版本可一键下载并自动替换",
        "英语课优先归档到桌面上已有的 English 文件夹",
        "托盘菜单改为「一键归档未归档文件」",
        "关于窗口显示开源仓库地址，ClassIsland 设置旁可下载插件",
    ]),
    ("v1.8.1", "2026-11-13", [
        "修复「全部归档」跳过需要手动选择文件夹的文件",
    ]),
    ("v1.8.0", "2026-10-24", [
        "新增「强制要求归档」：隐藏稍后处理与关闭键",
    ]),
]


# ---------------------------------------------------------------- 小工具
def _round_rect(canvas, x1, y1, x2, y2, r, fill, outline="", width=1):
    """在 Canvas 上画圆角矩形（四角用 pieslice，中间用矩形补齐）。"""
    r = max(0, int(r))
    if r == 0:
        return canvas.create_rectangle(x1, y1, x2, y2, fill=fill,
                                       outline=outline, width=width)
    items = []
    for sx, sy, start in ((x1, y1, 90), (x2 - 2 * r, y1, 0),
                          (x2 - 2 * r, y2 - 2 * r, 270), (x1, y2 - 2 * r, 180)):
        items.append(canvas.create_arc(
            sx, sy, sx + 2 * r, sy + 2 * r, start=start, extent=90,
            fill=fill, outline=outline, width=width, style="pieslice"))
    items.append(canvas.create_rectangle(x1 + r, y1, x2 - r, y2, fill=fill,
                                         outline="", width=0))
    items.append(canvas.create_rectangle(x1, y1 + r, x2, y2 - r, fill=fill,
                                         outline="", width=0))
    return items


def _ease_out(t):
    return 1 - (1 - t) ** 3


class PillButton(tk.Canvas):
    """圆角按钮，带 hover / press / disabled 状态。"""

    def __init__(self, master, text, command, kind="primary",
                 w=px(132), h=px(44), size=10):
        super().__init__(master, width=w, height=h, bg=master["bg"],
                         highlightthickness=0, bd=0)
        self._cw, self._ch = w, h
        self._text = text
        self._command = command
        self._kind = kind
        self._size = size
        self._enabled = True
        self._hover = False
        self._press = False
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<Button-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<Configure>", lambda e: self._draw())
        self._draw()

    def _palette(self):
        if not self._enabled:
            return "#C9D5E4", "#FFFFFF"
        if self._kind == "ghost":
            if self._press:
                return "#E3ECF8", BLUE
            if self._hover:
                return "#EAF1FA", BLUE
            return "#FFFFFF", BLUE
        if self._kind == "soft":
            return ("#DDEBF9" if not self._press else "#CFE2F6"), BLUE
        if self._press:
            return BLUE_PRESS, "#FFFFFF"
        if self._hover:
            return BLUE_HOVER, "#FFFFFF"
        return BLUE, "#FFFFFF"

    def _draw(self):
        self.delete("all")
        fill, fg = self._palette()
        w = max(10, self.winfo_width() if self.winfo_width() > 1 else self._cw)
        h = max(10, self.winfo_height() if self.winfo_height() > 1 else self._ch)
        border = "" if self._kind == "primary" else LINE
        if not self._enabled:
            border = ""
        _round_rect(self, 1, 1, w - 1, h - 1, px(12), fill, border, 1)
        self.create_text(w // 2, h // 2, text=self._text, fill=fg,
                         font=font(self._size, True))

    def set_enabled(self, flag):
        flag = bool(flag)
        if flag == self._enabled:
            return
        self._enabled = flag
        self.configure(cursor="hand2" if flag else "arrow")
        self._draw()

    def set_text(self, text):
        self._text = text
        self._draw()

    def _on_enter(self, _e=None):
        if not self._enabled:
            return
        self._hover = True
        self.configure(cursor="hand2")
        self._draw()

    def _on_leave(self, _e=None):
        self._hover = False
        self._press = False
        self._draw()

    def _on_press(self, _e=None):
        if not self._enabled:
            return
        self._press = True
        self._draw()

    def _on_release(self, _e=None):
        if not self._enabled:
            return
        was = self._press
        self._press = False
        self._draw()
        if was and self._command:
            self._command()


class Toggle(tk.Canvas):
    """开关控件，切换时有短动画。"""

    def __init__(self, master, var, w=px(46), h=px(26)):
        super().__init__(master, width=w, height=h, bg=master["bg"],
                         highlightthickness=0, bd=0)
        self.var = var
        self._cw, self._ch = w, h
        self._pos = 1.0 if var.get() else 0.0
        self._anim = None
        self.configure(cursor="hand2")
        self.bind("<Button-1>", self._toggle)
        self._draw()

    def _draw(self):
        self.delete("all")
        on = self._pos
        track = self._blend("#D5DEEA", BLUE, on)
        _round_rect(self, 1, px(3), self._cw - 1, self._ch - px(3),
                    (self._ch - px(6)) // 2, track)
        pad = px(3)
        d = self._ch - 2 * pad
        x = pad + (self._cw - 2 * pad - d) * on
        self.create_oval(x, pad, x + d, pad + d, fill="#FFFFFF", outline="")

    @staticmethod
    def _blend(c1, c2, t):
        a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
        b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
        return "#%02X%02X%02X" % tuple(
            int(a[i] + (b[i] - a[i]) * t) for i in range(3))

    def _toggle(self, _e=None):
        val = not bool(self.var.get())
        self.var.set(val)
        target = 1.0 if val else 0.0
        start = self._pos
        if self._anim:
            try:
                self.after_cancel(self._anim)
            except Exception:
                pass

        def tick(i=0):
            i += 1
            t = min(1.0, i / 7.0)
            self._pos = start + (target - start) * _ease_out(t)
            self._draw()
            if t < 1.0:
                self._anim = self.after(16, lambda i=i: tick(i))

        tick()


class CheckBox(tk.Canvas):
    """方形勾选框。"""

    def __init__(self, master, var, size=px(22), command=None):
        super().__init__(master, width=size, height=size, bg=master["bg"],
                         highlightthickness=0, bd=0)
        self.var = var
        self._s = size
        self._cmd = command
        self._hover = False
        self.configure(cursor="hand2")
        self.bind("<Button-1>", self._click)
        self.bind("<Enter>", lambda e: self._set_hover(True))
        self.bind("<Leave>", lambda e: self._set_hover(False))
        var.trace_add("write", lambda *a: self._draw())
        self._draw()

    def _set_hover(self, flag):
        self._hover = flag
        self._draw()

    def _click(self, _e=None):
        self.var.set(not bool(self.var.get()))
        if self._cmd:
            self._cmd()

    def _draw(self):
        self.delete("all")
        s = self._s
        on = bool(self.var.get())
        edge = BLUE if (on or self._hover) else "#C3D1E2"
        if on:
            _round_rect(self, 1, 1, s - 1, s - 1, px(6), BLUE)
        else:
            _round_rect(self, 1, 1, s - 1, s - 1, px(6), edge)
            _round_rect(self, 2, 2, s - 2, s - 2, px(5), "#FFFFFF")
        if on:
            self.create_line(s * 0.26, s * 0.53, s * 0.44, s * 0.71,
                             s * 0.76, s * 0.31, fill="#FFFFFF",
                             width=max(2, int(px(2.2))),
                             capstyle="round", joinstyle="round")


class Radio(tk.Canvas):
    def __init__(self, master, var, value, size=px(18)):
        super().__init__(master, width=size, height=size, bg=master["bg"],
                         highlightthickness=0, bd=0)
        self.var, self.value, self._s = var, value, size
        self.configure(cursor="hand2")
        self.bind("<Button-1>", lambda e: (self.var.set(self.value), self._draw()))
        var.trace_add("write", lambda *a: self._draw())
        self._draw()

    def _draw(self):
        self.delete("all")
        s = self._s
        on = self.var.get() == self.value
        self.create_oval(1, 1, s - 1, s - 1,
                         outline=BLUE if on else "#C3D1E2",
                         width=max(1, int(px(1.6))), fill="#FFFFFF")
        if on:
            self.create_oval(s * 0.29, s * 0.29, s * 0.71, s * 0.71, fill=BLUE,
                             outline="")


# ---------------------------------------------------------------- 主窗口
class OobeWindow:
    def __init__(self, root, cfg, on_done, on_cancel):
        self.root = root
        self.cfg = cfg
        self.on_done = on_done
        self.on_cancel = on_cancel
        self.index = 0
        self.pages = []
        self._animating = False
        self._closing = False
        self._photos = []
        self._accent_items = []

        self.win = tk.Toplevel(root)
        self.win.withdraw()
        self.win.overrideredirect(True)
        self.win.configure(bg=BG_L)
        self.win.attributes("-alpha", 0.0)
        self.win.attributes("-topmost", True)
        self.win.geometry("%dx%d" % (W, H))
        self.win.protocol("WM_DELETE_WINDOW", self._confirm_exit)
        self.win.bind("<Escape>", lambda e: self._confirm_exit())

        self._build_background()
        self._build_header()
        self._build_footer()
        self._build_pages()

        self._place_center()
        self.win.deiconify()
        self.win.lift()
        self.win.focus_force()
        self._animate_alpha(0.0, 1.0, 220)
        self._bob_t0 = 0
        self._bob()

    # ------------------------------------------------------------ 位置
    def _place_center(self):
        sw = self.win.winfo_screenwidth()
        sh = self.win.winfo_screenheight()
        x = max(0, (sw - W) // 2)
        y = max(0, (sh - H) // 2 - px(10))
        self.win.geometry("%dx%d+%d+%d" % (W, H, x, y))

    # ------------------------------------------------------------ 背景
    def _build_background(self):
        self.canvas = tk.Canvas(self.win, width=W, height=H, bg=BG_L,
                                highlightthickness=0, bd=0)
        self.canvas.place(x=0, y=0, width=W, height=H)

        bg = Image.new("RGB", (W, H), BG_L)
        d = ImageDraw.Draw(bg)
        # 左侧极淡的竖向渐变
        for y in range(H):
            t = y / float(H - 1)
            c = self._mix((250, 252, 255), (238, 244, 252), t)
            d.line([(0, y), (LEFT_W, y)], fill=c)
        # 右侧面板：圆角 + 渐变 + 光斑
        panel = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        pd = ImageDraw.Draw(panel)
        panel_x = LEFT_W - px(10)
        r = px(38)
        for y in range(H):
            t = y / float(H - 1)
            c = self._mix((220, 234, 250), (198, 221, 246), t)
            pd.line([(panel_x, y), (W, y)], fill=c + (255,))
        for cx, cy, rr, alpha in (
                (W - px(90), px(80), px(150), 60),
                (W - px(250), H - px(90), px(190), 55),
                (W - px(60), H - px(260), px(110), 40)):
            pad = rr
            glow = Image.new("RGBA", (rr * 4, rr * 4), (0, 0, 0, 0))
            ImageDraw.Draw(glow).ellipse(
                [pad, pad, pad + rr * 2, pad + rr * 2],
                fill=(255, 255, 255, alpha))
            glow = glow.filter(ImageFilter.GaussianBlur(rr * 0.45))
            panel.alpha_composite(glow, (cx - rr - pad, cy - rr - pad))
        # 面板左边缘做一段柔和的透明过渡，避免生硬的竖线
        ramp = max(8, px(56))
        edge = Image.new("L", (W, H), 255)
        ed = ImageDraw.Draw(edge)
        ed.rectangle([0, 0, panel_x, H], fill=0)
        for i in range(ramp):
            ed.line([(panel_x + i, 0), (panel_x + i, H)],
                    fill=int(255 * (i / float(ramp)) ** 1.6))
        alpha = panel.split()[3]
        from PIL import ImageChops
        panel.putalpha(ImageChops.multiply(alpha, edge))
        bg = Image.alpha_composite(bg.convert("RGBA"), panel).convert("RGB")
        self._bg_photo = ImageTk.PhotoImage(bg)
        self._photos.append(self._bg_photo)
        self.canvas.create_image(0, 0, image=self._bg_photo, anchor="nw")

        # 人物：主立绘 + 右侧探头的小人
        self._place_character(px(336), H - px(2), px(404), px(18), 0)
        self._place_character(px(128), H - px(10), px(128), px(-232), 1)

        # 星点装饰
        self._stars = []
        for sx, sy, r, col in (
                (px(690), px(118), px(4), "#FFFFFF"),
                (px(806), px(196), px(3), "#F2C879"),
                (px(648), px(300), px(3), "#9CC4EC"),
                (px(842), px(384), px(4), "#FFFFFF"),
                (px(724), px(470), px(3), "#F2C879")):
            item = self.canvas.create_oval(sx - r, sy - r, sx + r, sy + r,
                                           fill=col, outline="")
            self._stars.append((item, sx, sy, r))

    @staticmethod
    def _mix(c1, c2, t):
        return tuple(int(c1[i] + (c2[i] - c1[i]) * t) for i in range(3))

    def _place_character(self, area_w, bottom, height, offset_x, which):
        cid = "teacher_nene" if which == 0 else "teacher_f"
        files = paths.character_files(cid) or []
        if not files:
            return
        try:
            im = Image.open(files[0]).convert("RGBA")
        except Exception:
            return
        ratio = height / float(im.height)
        nw = max(1, int(im.width * ratio))
        im = im.resize((nw, height), Image.LANCZOS)
        photo = ImageTk.PhotoImage(im)
        self._photos.append(photo)
        x = W - area_w + offset_x
        y = bottom - height
        item = self.canvas.create_image(x, y, image=photo, anchor="nw")
        if which == 0:
            self._char_item = item
            self._char_base = (x, y)
            self._char_h = height
        else:
            self._char2_item = item
            self._char2_base = (x, y)

    # ------------------------------------------------------------ 顶栏
    def _build_header(self):
        head = tk.Frame(self.win, bg=BG_L, height=HEAD_H)
        head.place(x=0, y=0, width=LEFT_W, height=HEAD_H)
        head.pack_propagate(False)

        logo = tk.Canvas(head, width=px(30), height=px(30), bg=BG_L,
                         highlightthickness=0, bd=0)
        logo.place(x=PAD_L, y=px(28))
        _round_rect(logo, 1, 1, px(29), px(29), px(9), BLUE)
        logo.create_oval(px(9), px(9), px(21), px(21), fill="#FFFFFF",
                         outline="")
        logo.create_oval(px(14), px(14), px(17), px(17), fill=BLUE, outline="")

        tk.Label(head, text="classDesktopManager", bg=BG_L, fg=INK,
                 font=font(11, True)).place(x=PAD_L + px(40), y=px(30))
        tw = tkfont.Font(font=font(11, True)).measure("classDesktopManager")
        tk.Label(head, text="v%s" % paths.APP_VERSION, bg=BG_L, fg=MUTED,
                 font=font(8)).place(x=PAD_L + px(40) + tw + px(10), y=px(35))

        exit_btn = tk.Label(self.win, text="退出引导", bg=PANEL_TOP, fg=SUB,
                            font=font(9), cursor="hand2", padx=px(8),
                            pady=px(4))
        exit_btn.place(relx=1.0, x=-px(22), y=px(24), anchor="ne")
        exit_btn.bind("<Button-1>", lambda e: self._confirm_exit())
        exit_btn.bind("<Enter>", lambda e: exit_btn.configure(fg=BLUE))
        exit_btn.bind("<Leave>", lambda e: exit_btn.configure(fg=SUB))

        # 拖动整个顶栏
        for ev, fn in (("<Button-1>", self._drag_start),
                       ("<B1-Motion>", self._drag_move)):
            head.bind(ev, fn)
            for child in head.winfo_children():
                if child is not exit_btn:
                    child.bind(ev, fn)

    def _drag_start(self, ev):
        self._drag = (ev.x_root - self.win.winfo_x(),
                      ev.y_root - self.win.winfo_y())

    def _drag_move(self, ev):
        if not hasattr(self, "_drag"):
            return
        dx, dy = self._drag
        self.win.geometry("+%d+%d" % (ev.x_root - dx, ev.y_root - dy))

    # ------------------------------------------------------------ 底栏
    def _build_footer(self):
        self.stage = tk.Frame(self.win, bg=BG_L, width=LEFT_W, height=STAGE_H)
        self.stage.place(x=0, y=HEAD_H, width=LEFT_W, height=STAGE_H)
        self.stage.pack_propagate(False)

        foot = tk.Frame(self.win, bg=BG_L, height=FOOT_H, width=LEFT_W)
        foot.place(x=0, y=HEAD_H + STAGE_H, width=LEFT_W, height=FOOT_H)
        foot.pack_propagate(False)

        self.progress = tk.Canvas(foot, width=CONTENT_W, height=px(4),
                                  bg=BG_L, highlightthickness=0, bd=0)
        self.progress.place(x=PAD_L, y=0)
        _round_rect(self.progress, 0, 0, CONTENT_W, px(4), px(2), LINE)
        self._progress_fill = self.progress.create_rectangle(
            0, 0, 2, px(4), fill=BLUE, outline="", width=0)
        self._progress_w = 2.0

        self.step_label = tk.Label(foot, text="", bg=BG_L, fg=MUTED,
                                   font=font(8))
        self.step_label.place(x=PAD_L, y=px(20))

        self.dots = tk.Canvas(foot, width=px(64), height=px(10), bg=BG_L,
                              highlightthickness=0, bd=0)
        self.dots.place(x=PAD_L + px(120), y=px(24))
        self._dot_items = []
        for i in range(3):
            item = self.dots.create_oval(0, 0, 1, 1, fill="#C9D6E6", outline="")
            self._dot_items.append(item)

        self.btn_back = PillButton(foot, "上一步", self._back, kind="ghost",
                                   w=px(104), h=px(42), size=9)
        self.btn_back.place(x=LEFT_W - PAD_R - px(104) - px(12) - px(126),
                            y=px(26))
        self.btn_next = PillButton(foot, "下一步", self._next, kind="primary",
                                   w=px(126), h=px(42), size=9)
        self.btn_next.place(x=LEFT_W - PAD_R - px(126), y=px(26))
        self.btn_back.place_forget()

    def _draw_dots(self):
        x = 0
        for i, item in enumerate(self._dot_items):
            active = i == self.index
            w = px(16) if active else px(6)
            h = px(6)
            self.dots.coords(item, x, px(2), x + w, px(2) + h)
            self.dots.itemconfigure(item, fill=BLUE if active else "#C9D6E6")
            x += w + px(6)

    def _set_progress(self, idx, animate=True):
        target = CONTENT_W * (idx + 1) / 3.0
        start = self._progress_w
        if not animate:
            self._progress_w = target
            self._paint_progress(target)
            return

        def tick(i=0):
            i += 1
            t = min(1.0, i / 12.0)
            self._progress_w = start + (target - start) * _ease_out(t)
            self._paint_progress(self._progress_w)
            if t < 1.0:
                self.win.after(16, lambda i=i: tick(i))

        tick()

    def _paint_progress(self, w):
        self.progress.coords(self._progress_fill, 0, 0, max(2, w), px(4))

    # ------------------------------------------------------------ 页面
    def _new_page(self):
        page = tk.Frame(self.stage, bg=BG_L, width=LEFT_W, height=STAGE_H)
        page.pack_propagate(False)
        return page

    def _build_pages(self):
        self.p1 = self._new_page()
        self.p2 = self._new_page()
        self.p3 = self._new_page()
        self.pages = [self.p1, self.p2, self.p3]
        self._build_page_license()
        self._build_page_basic()
        self._build_page_news()
        for p in self.pages:
            p.place_forget()
        self.p1.place(x=0, y=0, width=LEFT_W, height=STAGE_H)
        self.index = 0
        self._draw_dots()
        self.progress.after(120, lambda: self._set_progress(0, animate=True))
        self._update_footer()

    def _page_intro(self, page, step, title, subtitle):
        tk.Label(page, text=step, bg=BG_L, fg=BLUE, font=font(8, True)
                 ).place(x=PAD_L, y=px(4))
        tk.Label(page, text=title, bg=BG_L, fg=INK, font=font(20, True),
                 anchor="w").place(x=PAD_L, y=px(26), width=CONTENT_W)
        tk.Label(page, text=subtitle, bg=BG_L, fg=SUB, font=font(9),
                 justify="left", anchor="w", wraplength=CONTENT_W
                 ).place(x=PAD_L, y=px(72), width=CONTENT_W)

    # ---------------------------- 第 1 页：许可
    def _build_page_license(self):
        page = self.p1
        self._page_intro(
            page, "01 / 03 · 许可协议", "先聊聊许可这件事",
            "classDesktopManager 使用 GNU GPL v3 发布：你可以自由使用、修改和再分享，"
            "改动后的版本也要继续开源。")

        card = tk.Frame(page, bg=CARD, highlightthickness=1,
                        highlightbackground=LINE)
        card.place(x=PAD_L, y=px(118), width=CONTENT_W, height=px(224))

        box = tk.Text(card, wrap="word", bd=0, bg=CARD, fg="#34455C",
                      font=font(9), padx=px(16), pady=px(10),
                      spacing1=px(1), spacing3=px(2), cursor="arrow",
                      relief="flat", highlightthickness=0)
        box.insert("1.0", LICENSE_TEXT)
        box.configure(state="disabled")
        sb = tk.Scrollbar(card, orient="vertical", command=box.yview,
                          width=px(9), bd=0, relief="flat",
                          troughcolor=CARD, bg="#DCE6F2", activebackground=BLUE)
        box.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y", pady=px(6))
        box.pack(side="left", fill="both", expand=True)

        self.agree = tk.BooleanVar(value=False)
        self.agree.trace_add("write", lambda *a: self._sync_agree())
        self.chk = CheckBox(page, self.agree)
        self.chk.place(x=PAD_L, y=px(360))
        txt = tk.Label(page, text="我已阅读并同意 GNU 通用公共许可证第 3 版",
                       bg=BG_L, fg=INK, font=font(9), cursor="hand2")
        txt.place(x=PAD_L + px(32), y=px(360))
        txt.bind("<Button-1>", lambda e: self.chk._click())
        self._agree_hint = tk.Label(
            page, text="勾选后才能继续", bg=BG_L, fg=WARN, font=font(8))
        self._agree_hint.place(x=PAD_L + px(32), y=px(382))

    def _sync_agree(self):
        ok = bool(self.agree.get())
        if ok:
            self._agree_hint.place_forget()
        else:
            self._agree_hint.place(x=PAD_L + px(32), y=px(382))
        self._update_footer()

    # ---------------------------- 第 2 页：基础设置
    def _build_page_basic(self):
        page = self.p2
        self._page_intro(
            page, "02 / 03 · 基础设置", "让它按你的习惯工作",
            "这几项以后都能在设置窗口里修改，现在先选个顺手的。")

        self.var_autostart = tk.BooleanVar(value=bool(self.cfg.get("autostart")))
        self.var_shortcut = tk.BooleanVar(
            value=bool(self.cfg.get("desktop_shortcut", True)))
        mode = str(self.cfg.get("detect_mode") or "smart")
        self.var_mode = tk.StringVar(value=mode if mode in
                                     ("smart", "usb", "all") else "smart")

        card = tk.Frame(page, bg=CARD, highlightthickness=1,
                        highlightbackground=LINE)
        card.place(x=PAD_L, y=px(112), width=CONTENT_W, height=px(238))

        self._switch_row(card, px(16), "开机自启动",
                         "登录 Windows 后自动在托盘里待命",
                         self.var_autostart)

        tk.Frame(card, bg=LINE, height=1).place(x=px(16), y=px(76),
                                                width=CONTENT_W - px(32))

        self._switch_row(card, px(88), "创建桌面快捷方式",
                         "在桌面放一个 classDesktopManager 图标",
                         self.var_shortcut)

        tk.Frame(card, bg=LINE, height=1).place(x=px(16), y=px(146),
                                                width=CONTENT_W - px(32))

        tk.Label(card, text="检测任务", bg=CARD, fg=INK, font=font(9, True)
                 ).place(x=px(18), y=px(156))
        tk.Label(card, text="决定什么时候提醒你归档", bg=CARD, fg=MUTED,
                 font=font(8)).place(x=px(88), y=px(158))

        opts = [("smart", "智能（推荐）", "U 盘来源或关注类型"),
                ("usb", "仅 U 盘", "只处理 U 盘文件"),
                ("all", "所有新文件", "任何新文件都提醒")]
        for i, (val, name, desc) in enumerate(opts):
            radio = Radio(card, self.var_mode, val)
            # 横向三列
            col = px(18) + i * px(166)
            radio.place(x=col, y=px(192))
            lbl = tk.Label(card, text=name, bg=CARD, fg=INK, font=font(8, True),
                           cursor="hand2")
            lbl.place(x=col + px(24), y=px(190))
            lbl.bind("<Button-1>", lambda e, v=val: self.var_mode.set(v))
            tk.Label(card, text=desc, bg=CARD, fg=MUTED, font=font(7),
                     wraplength=px(134), justify="left", anchor="w"
                     ).place(x=col + px(24), y=px(206), width=px(134))

        tk.Label(page, text="提示：开机自启动会写入当前用户的启动项，关闭后立即移除。",
                 bg=BG_L, fg=MUTED, font=font(8)).place(x=PAD_L, y=px(366))

    def _switch_row(self, card, y, title, desc, var):
        tk.Label(card, text=title, bg=CARD, fg=INK, font=font(9, True),
                 anchor="w").place(x=px(18), y=y)
        tk.Label(card, text=desc, bg=CARD, fg=MUTED, font=font(8),
                 anchor="w").place(x=px(18), y=y + px(18))
        Toggle(card, var).place(x=CONTENT_W - px(18) - px(46), y=y + px(4))

    # ---------------------------- 第 3 页：更新公告
    def _build_page_news(self):
        page = self.p3
        self._page_intro(
            page, "03 / 03 · 更新公告", "最近更新",
            "公告同步自 GitHub Releases；网络不通时会显示随软件附带的记录。")

        card = tk.Frame(page, bg=CARD, highlightthickness=1,
                        highlightbackground=LINE)
        card.place(x=PAD_L, y=px(112), width=CONTENT_W, height=px(250))

        self.notes = tk.Text(card, wrap="char", bd=0, bg=CARD, fg="#34455C",
                             font=font(9), padx=px(16), pady=px(10),
                             spacing1=px(2), spacing3=px(4), cursor="arrow",
                             relief="flat", highlightthickness=0)
        self.notes.tag_configure("ver", font=font(10, True), foreground=INK,
                                 spacing1=px(6))
        self.notes.tag_configure("date", font=font(8), foreground=MUTED)
        self.notes.tag_configure("bullet", font=font(9), foreground="#3E4F66",
                                 lmargin1=px(4), lmargin2=px(16))
        self.notes.tag_configure("hint", font=font(8), foreground=MUTED)
        self.notes.insert("1.0", "正在从 GitHub 获取最新公告…")
        self.notes.configure(state="disabled")
        sb = tk.Scrollbar(card, orient="vertical", command=self.notes.yview,
                          width=px(9), bd=0, relief="flat",
                          troughcolor=CARD, bg="#DCE6F2", activebackground=BLUE)
        self.notes.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y", pady=px(6))
        self.notes.pack(side="left", fill="both", expand=True)

        link = tk.Label(page, text="在浏览器里打开发布页面",
                        bg=BG_L, fg=BLUE, font=font(8, True), cursor="hand2")
        link.place(x=PAD_L, y=px(374))
        link.bind("<Button-1>", lambda e: self._open_releases())

        self._news_loaded = False
        self.win.after(220, self._load_notes)

    def _open_releases(self):
        try:
            os.startfile(update.RELEASE_PAGE)      # noqa: S606
        except Exception:
            pass

    def _load_notes(self):
        def work():
            try:
                rels = update.fetch_recent_releases(
                    3, source=self.cfg.get("update_source", "github"))
            except Exception:
                rels = []
            try:
                self.win.after(0, lambda: self._fill_notes(rels))
            except Exception:
                pass

        threading.Thread(target=work, daemon=True).start()

    def _fill_notes(self, releases):
        if self._closing:
            return
        self._news_loaded = True
        box = self.notes
        box.configure(state="normal")
        box.delete("1.0", "end")
        if releases:
            for rel in releases:
                date = str(rel.get("date") or "")[:10]
                box.insert("end", "v%s" % rel.get("version"), "ver")
                if date:
                    box.insert("end", "   " + date, "date")
                box.insert("end", "\n")
                for line in self._bullets(rel.get("notes") or ""):
                    box.insert("end", "· " + line + "\n", "bullet")
                box.insert("end", "\n")
        else:
            box.insert("end", "暂时连不上 GitHub，下面是随软件附带的更新记录。\n\n",
                       "hint")
            for ver, date, bullets in FALLBACK_NOTES:
                box.insert("end", ver, "ver")
                box.insert("end", "   " + date, "date")
                box.insert("end", "\n")
                for b in bullets:
                    box.insert("end", "· " + b + "\n", "bullet")
                box.insert("end", "\n")
        box.configure(state="disabled")
        box.yview_moveto(0)

    @staticmethod
    def _bullets(notes, limit=5):
        out = []
        for raw in str(notes).splitlines():
            ln = raw.strip()
            if not ln or ln.startswith("#") or ln.startswith("<!--"):
                continue
            ln = ln.replace("**", "").replace("__", "").replace("`", "")
            ln = ln.lstrip("-*•·> ").strip()
            if ln.startswith("<!--") or "classisland_pkg_md5" in ln.lower():
                continue
            if len(ln) < 3:
                continue
            out.append(ln)
            if len(out) >= limit:
                break
        return out

    # ------------------------------------------------------------ 导航
    def _update_footer(self):
        n = self.index + 1
        self.step_label.configure(text="%02d / 03" % n)
        self.btn_back.place_forget() if self.index == 0 else self.btn_back.place(
            x=LEFT_W - PAD_R - px(104) - px(12) - px(126), y=px(26))
        if self.index == 2:
            self.btn_next.set_text("开始使用")
        else:
            self.btn_next.set_text("下一步")
        if self.index == 0:
            self.btn_next.set_enabled(bool(self.agree.get()))
        else:
            self.btn_next.set_enabled(True)
        self._draw_dots()
        self._set_progress(self.index, animate=True)

    def _can_next(self):
        if self.index == 0:
            return bool(self.agree.get())
        return True

    def _next(self):
        if self._animating or not self._can_next():
            return
        if self.index >= 2:
            self._finish()
            return
        self._goto(self.index + 1)

    def _back(self):
        if self._animating or self.index <= 0:
            return
        self._goto(self.index - 1)

    def _goto(self, idx):
        if idx == self.index or idx < 0 or idx > 2:
            return
        self._animating = True
        cur = self.pages[self.index]
        nxt = self.pages[idx]
        direction = 1 if idx > self.index else -1
        nxt.place(x=direction * LEFT_W, y=0, width=LEFT_W, height=STAGE_H)
        nxt.lift()
        frames = 18
        delay = 16

        def tick(i=0):
            i += 1
            t = min(1.0, i / float(frames))
            e = _ease_out(t)
            off = int(LEFT_W * e)
            cur.place(x=-direction * off, y=0, width=LEFT_W, height=STAGE_H)
            nxt.place(x=direction * (LEFT_W - off), y=0,
                      width=LEFT_W, height=STAGE_H)
            if t < 1.0:
                self.win.after(delay, lambda i=i: tick(i))
                return
            cur.place_forget()
            nxt.place(x=0, y=0, width=LEFT_W, height=STAGE_H)
            self.index = idx
            self._animating = False
            self._update_footer()

        tick()

    # ------------------------------------------------------------ 完成 / 退出
    def _finish(self):
        if self._closing:
            return
        self._closing = True
        result = {
            "autostart": bool(self.var_autostart.get()),
            "desktop_shortcut": bool(self.var_shortcut.get()),
            "detect_mode": str(self.var_mode.get() or "smart"),
        }
        self._animate_alpha(1.0, 0.0, 160, then=lambda: self._destroy(result))

    def _confirm_exit(self):
        if self._closing:
            return
        from tkinter import messagebox
        ok = messagebox.askyesno(
            "还没设置完",
            "现在退出的话，下次启动会重新进入引导。\n确定要退出吗？",
            parent=self.win)
        if ok:
            self._closing = True
            self._animate_alpha(1.0, 0.0, 140, then=self._abort)

    def _destroy(self, result=None):
        try:
            self.win.destroy()
        except Exception:
            pass
        if result is not None and self.on_done:
            self.on_done(result)

    def _abort(self):
        try:
            self.win.destroy()
        except Exception:
            pass
        if self.on_cancel:
            self.on_cancel()

    # ------------------------------------------------------------ 动画
    def _animate_alpha(self, a, b, ms, then=None):
        frames = max(1, ms // 16)

        def tick(i=0):
            i += 1
            t = min(1.0, i / float(frames))
            try:
                self.win.attributes("-alpha", a + (b - a) * t)
            except Exception:
                return
            if t < 1.0:
                self.win.after(16, lambda i=i: tick(i))
            elif then:
                then()

        tick()

    def _bob(self):
        if self._closing:
            return
        try:
            t = self.win.tk.call("clock", "milliseconds") / 1000.0
        except Exception:
            t = 0
        try:
            if hasattr(self, "_char_item"):
                x, y = self._char_base
                dy = math.sin(t * 1.15) * px(4)
                self.canvas.coords(self._char_item, x, y + dy)
            if hasattr(self, "_char2_item"):
                x, y = self._char2_base
                dy = math.sin(t * 1.45 + 1.2) * px(5)
                self.canvas.coords(self._char2_item, x, y + dy)
            for i, (item, sx, sy, r) in enumerate(self._stars):
                dy = math.sin(t * 1.6 + i * 0.9) * px(3)
                self.canvas.coords(item, sx - r, sy - r + dy,
                                   sx + r, sy + r + dy)
        except Exception:
            pass
        # 窗口不可见时放慢心跳，避免在后台白烧 CPU
        try:
            visible = self.win.winfo_viewable()
        except Exception:
            visible = False
        self.win.after(66 if visible else 500, self._bob)


# ---------------------------------------------------------------- 快捷方式
def _ps_quote(text):
    return "'" + str(text).replace("'", "''") + "'"


def create_desktop_shortcut():
    """在桌面创建快捷方式。返回 (ok, err)。"""
    if paths.is_frozen():
        target = sys.executable
        args = ""
    else:
        pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
        target = pyw if os.path.isfile(pyw) else sys.executable
        args = os.path.join(paths.resource_root(), "src", "main.py")
    icon = paths.asset_path("app.ico")
    workdir = os.path.dirname(target) if paths.is_frozen() else paths.resource_root()
    desktop = os.path.join(os.path.expanduser("~"), "Desktop")
    lnk = os.path.join(desktop, "classDesktopManager.lnk")
    script = (
        "$s=(New-Object -ComObject WScript.Shell).CreateShortcut(%s)\n"
        "$s.TargetPath=%s\n"
        "$s.Arguments=%s\n"
        "$s.WorkingDirectory=%s\n"
        "$s.IconLocation=%s\n"
        "$s.Description='classDesktopManager'\n"
        "$s.Save()\n"
        % (_ps_quote(lnk), _ps_quote(target), _ps_quote(args),
           _ps_quote(workdir), _ps_quote(icon + ",0")))
    try:
        import base64
        encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        flags = 0x08000000 if os.name == "nt" else 0
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand",
             encoded],
            capture_output=True, creationflags=flags, timeout=30)
        if proc.returncode != 0:
            return False, (proc.stderr or b"").decode("utf-8", "replace")[:300]
        return (os.path.isfile(lnk),
                "" if os.path.isfile(lnk) else "快捷方式没有创建成功")
    except Exception as e:  # noqa: BLE001
        return False, str(e)
