# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""主界面：左侧信息栏 + 右侧「桌面整理台」。

交互全部走 uikits 里的轻量组件；窗口打开时只渲染一次，刷新时仅更新文字，
空闲状态下没有任何动画定时器。
"""
from __future__ import annotations

import os
import time
import tkinter as tk
from tkinter import messagebox

from . import config, lesson, paths, update, winapi
from .uikits import (BG, BRAND, BRAND_D, CHIP, DANGER, INK, LINE, OK, SOFT,
                     SUB, SURFACE, VIOLET, WARN, AnimButton, ScrollArea,
                     round_rect)
from .uishared import center as _center, font as _font, px, short_path

WIDTH = px(880)
HEIGHT = px(650)
SIDEBAR = px(300)

MODE_TEXT = {
    "smart": "智能识别",
    "usb": "仅 U 盘",
    "all": "所有新文件",
    "off": "已关闭",
}


def _ago(ts):
    try:
        d = max(0.0, time.time() - float(ts))
    except (TypeError, ValueError):
        return ""
    if d < 60:
        return "刚刚"
    if d < 3600:
        return "%d 分钟前" % int(d // 60)
    if d < 86400:
        return "%d 小时前" % int(d // 3600)
    if d < 86400 * 7:
        return "%d 天前" % int(d // 86400)
    return time.strftime("%m-%d", time.localtime(float(ts)))


class MainWindow:
    def __init__(self, app):
        self.app = app
        self._photos = []
        self._chips = []
        self._sig = ""
        self.win = tk.Toplevel(app.root)
        self.win.title(paths.APP_NAME)
        self.win.configure(bg=BG)
        self.win.resizable(False, False)
        self.win.protocol("WM_DELETE_WINDOW", self.on_close)
        try:
            self.win.iconbitmap(paths.asset_path("app.ico"))
        except Exception:
            pass
        self._build()
        _center(self.win, WIDTH, HEIGHT, bias=4)

    # ------------------------------------------------------------ 生命周期
    def alive(self):
        try:
            return bool(self.win.winfo_exists())
        except Exception:
            return False

    def show(self):
        if not self.alive():
            return
        self.win.deiconify()
        self.win.lift()
        self.win.focus_force()
        self.refresh()

    def hide(self):
        try:
            self.win.withdraw()
        except Exception:
            pass

    def on_close(self):
        if self.app.cfg.get("close_to_tray", True):
            self.hide()
        else:
            self.app.shutdown()

    # ------------------------------------------------------------ 构建
    def _build(self):
        self.side = tk.Canvas(self.win, width=SIDEBAR, height=HEIGHT,
                              bg="#E8EFF9", highlightthickness=0, bd=0,
                              takefocus=0)
        self.side.place(x=0, y=0)
        self._paint_side()

        body = tk.Frame(self.win, bg=BG)
        body.place(x=SIDEBAR, y=0, width=WIDTH - SIDEBAR, height=HEIGHT)

        pad = px(34)
        head = tk.Frame(body, bg=BG)
        head.pack(fill="x", padx=pad, pady=(px(26), px(2)))
        tk.Label(head, text="桌面整理台", bg=BG, fg=INK,
                 font=_font(20, True)).pack(side="left")
        self.lbl_date = tk.Label(head, text="", bg=BG, fg=SUB, font=_font(9))
        self.lbl_date.pack(side="right", pady=(px(8), 0))
        link = tk.Label(head, text="打开桌面", bg=BG, fg=BRAND_D,
                        font=_font(9, True), cursor="hand2")
        link.pack(side="right", padx=(0, px(14)), pady=(px(8), 0))
        link.bind("<Button-1>", lambda e: self.app.open_desktop())
        self.lbl_hint = tk.Label(body, text="", bg=BG, fg=SUB, font=_font(9),
                                 anchor="w")
        self.lbl_hint.pack(fill="x", padx=pad)

        row = tk.Frame(body, bg=BG)
        row.pack(fill="x", padx=pad, pady=(px(18), px(6)))
        self.btn_check = AnimButton(row, "立即检测", self._check_now,
                                    kind="primary", width=px(132), height=44)
        self.btn_check.pack(side="left")
        self.btn_archive = AnimButton(row, "一键归档", self._archive_now,
                                      kind="soft", width=px(112), height=44)
        self.btn_archive.pack(side="left", padx=px(10))
        self.btn_pause = AnimButton(row, "暂停提醒", self._toggle_pause,
                                    kind="ghost", width=px(112), height=44)
        self.btn_pause.pack(side="left")
        AnimButton(row, "设置", self.app.open_settings, kind="ghost",
                   width=px(88), height=44).pack(side="right")

        scroll = ScrollArea(body, bg=BG)
        scroll.pack(fill="both", expand=True, padx=pad, pady=(px(14), px(10)))
        self.scroll = scroll
        wrap = scroll.body

        # ---- 科目卡片
        card1 = self._card(wrap, "科目文件夹", "双击打开对应文件夹")
        self.chip_box = tk.Frame(card1, bg=SURFACE)
        self.chip_box.pack(fill="x", padx=px(18), pady=(px(2), px(10)))

        # ---- 归档记录
        card2 = self._card(wrap, "最近的归档", "按时间倒序，最新的在最上面")
        self.log_box = tk.Frame(card2, bg=SURFACE)
        self.log_box.pack(fill="x", padx=px(18), pady=(px(2), px(10)))

        # ---- 小提示
        card3 = self._card(wrap, "小提示", "不需要记任何命令")
        tips = [
            "新文件出现时会弹人物气泡，点一下就归到对应科目文件夹。",
            "「一键归档」会先处理能认出的文件，认不出的再逐个问您。",
            "所有设置都能在「设置」里改，配置只保存在本机。",
        ]
        for tip in tips:
            line = tk.Frame(card3, bg=SURFACE)
            line.pack(fill="x", padx=px(18), pady=(0, px(8)))
            tk.Label(line, text="·", bg=SURFACE, fg=VIOLET,
                     font=_font(12, True), width=2).pack(side="left")
            tk.Label(line, text=tip, bg=SURFACE, fg=SUB, font=_font(9),
                     anchor="w", justify="left").pack(side="left", fill="x",
                                                      expand=True)
        tk.Frame(card3, bg=SURFACE, height=px(8)).pack()

        # ---- 状态条
        self.lbl_foot = tk.Label(body, text="", bg=BG, fg=SUB, font=_font(8),
                                 anchor="w")
        self.lbl_foot.pack(fill="x", padx=pad, pady=(0, px(12)))

    def _card(self, parent, title, sub=""):
        outer = tk.Frame(parent, bg=SURFACE, highlightthickness=1,
                         highlightbackground=LINE)
        outer.pack(fill="x", pady=(0, px(10)))
        head = tk.Frame(outer, bg=SURFACE)
        head.pack(fill="x", padx=px(18), pady=(px(13), px(6)))
        tk.Label(head, text=title, bg=SURFACE, fg=INK,
                 font=_font(12, True)).pack(side="left")
        if sub:
            tk.Label(head, text=sub, bg=SURFACE, fg=SUB,
                     font=_font(8)).pack(side="right", pady=(px(4), 0))
        return outer

    # ------------------------------------------------------------ 左侧渐变
    def _paint_side(self):
        c = self.side
        c.delete("all")
        try:
            from PIL import Image, ImageDraw, ImageTk
            w, h = SIDEBAR, HEIGHT
            top = (34, 71, 128)
            bot = (72, 96, 190)
            img = Image.new("RGB", (w, h))
            d = ImageDraw.Draw(img)
            for y in range(h):
                t = y / float(max(1, h - 1))
                col = tuple(int(top[i] + (bot[i] - top[i]) * t) for i in range(3))
                d.line([(0, y), (w, y)], fill=col, width=1)
            # 柔和光斑：高斯模糊后再叠一层很淡的白
            from PIL import ImageFilter
            glow = Image.new("L", (w, h), 0)
            gd = ImageDraw.Draw(glow)
            gd.ellipse([-w * 0.45, -h * 0.30, w * 0.72, h * 0.34], fill=54)
            gd.ellipse([w * 0.52, h * 0.56, w * 1.55, h * 1.30], fill=44)
            glow = glow.filter(ImageFilter.GaussianBlur(max(24, w // 12)))
            white = Image.new("RGB", (w, h), "#FFFFFF")
            img = Image.composite(white, img, glow)
            photo = ImageTk.PhotoImage(img)
            self._photos.append(photo)
            c.create_image(0, 0, anchor="nw", image=photo)
        except Exception:
            c.configure(bg="#2F4B86")
        c.create_text(px(30), px(34), text="classDesktopManager", anchor="w",
                      fill="#FFFFFF", font=_font(15, True))
        self.lbl_side_state = c.create_text(px(30), px(60), text="", anchor="w",
                                            fill="#C9D8F2", font=_font(8))
        # 状态胶囊
        round_rect(c, px(24), px(84), px(196), px(126), px(21),
                   fill="#2A4780", outline="")
        self.dot = c.create_oval(px(38), px(99), px(48), px(109),
                                 fill="#5AD1A0", outline="")
        self.txt_state = c.create_text(px(58), px(104), text="正在守护",
                                       anchor="w", fill="#FFFFFF",
                                       font=_font(9, True))

        # 统计
        self.stat_items = []
        labels = [("科目", "stat_subjects"), ("今日归档", "stat_today"),
                  ("待整理", "stat_pending")]
        y = px(160)
        for i, (name, _k) in enumerate(labels):
            self.stat_items.append(c.create_text(
                px(30), y + px(6), text="0", anchor="w", fill="#FFFFFF",
                font=_font(18, True)))
            c.create_text(px(30), y + px(34), text=name, anchor="w",
                          fill="#A9BFE4", font=_font(8))
            y += px(66)

        # 人物
        if self.app.cfg.get("show_character", True):
            self._ensure_art()
        c.create_text(px(30), HEIGHT - px(26), text="v%s · GPL-3.0" %
                      paths.APP_VERSION, anchor="w", fill="#8FA6CC",
                      font=_font(8))

    def _ensure_art(self):
        """按需加载侧栏立绘：关掉开关时连图片都不读，省内存。"""
        if getattr(self, "_art_item", None):
            return
        try:
            from PIL import Image, ImageTk
            cid = self.app.cfg.get("character") or "teacher_f"
            files = paths.character_files(cid) or []
            path = files[0] if files else ""
            if not (path and os.path.isfile(path)):
                return
            im = Image.open(path).convert("RGBA")
            th = px(232)
            ratio = th / float(im.height)
            im = im.resize((max(1, int(im.width * ratio)), th),
                           Image.LANCZOS)
            photo = ImageTk.PhotoImage(im)
            self._photos.append(photo)
            self._art_item = self.side.create_image(
                SIDEBAR / 2.0, HEIGHT + px(2), anchor="s", image=photo)
        except Exception:
            pass

    # ------------------------------------------------------------ 刷新
    def refresh(self):
        if not self.alive():
            return
        app = self.app
        cfg = app.cfg
        paused = bool(cfg.get("paused"))
        self.lbl_date.configure(text=time.strftime("%Y 年 %m 月 %d 日  %H:%M"))
        show_art = bool(cfg.get("show_character", True))
        if show_art:
            self._ensure_art()
        if getattr(self, "_art_item", None):
            self.side.itemconfigure(
                self._art_item, state="normal" if show_art else "hidden")
        mode = cfg.get("detect_mode", "smart")
        names = config.subject_names(cfg)
        hist = config.load_history()
        today0 = time.mktime(time.localtime()[:3] + (0, 0, 0, 0, 0, -1))
        today = 0
        for rec in hist:
            try:
                if float(rec.get("ts") or 0) >= today0:
                    today += 1
            except (TypeError, ValueError):
                continue
        pending = self._pending_count()

        self.side.itemconfigure(self.txt_state,
                               text="已暂停提醒" if paused else "正在守护")
        self.side.itemconfigure(self.dot,
                               fill="#F4C063" if paused else "#5AD1A0")
        self.side.itemconfigure(self.lbl_side_state,
                               text="暂停中 · 随时可以继续" if paused
                               else "后台监视中 · 新文件会提醒")
        self.side.itemconfigure(self.stat_items[0], text=str(len(names)))
        self.side.itemconfigure(self.stat_items[1], text=str(today))
        self.side.itemconfigure(self.stat_items[2], text=str(pending))

        self.lbl_hint.configure(
            text=("提醒已暂停，点「继续提醒」恢复" if paused else
                  "检测方式：%s · 关注 %s%s" % (
                      MODE_TEXT.get(mode, mode),
                      "、".join(config.kind_label(k)
                               for k in config.auto_kinds(cfg)) or "无",
                      " · 含下载文件夹" if cfg.get("watch_downloads") else "")))
        self.btn_pause.set_text("继续提醒" if paused else "暂停提醒")
        self.btn_pause.set_kind("soft" if paused else "ghost")

        self.lbl_foot.configure(
            text="配置：%s    ·    托盘图标单击可打开本窗口" %
                 short_path(paths.appdata_dir(), 48))

        sig = "|".join([str(len(hist)), str(len(names)), str(paused),
                        cfg.get("watch_downloads") and "1" or "0"])
        if sig != self._sig:
            self._sig = sig
            self._rebuild_subjects(names)
            self._rebuild_log(hist)

    def _pending_count(self):
        try:
            items, unknown = self.app._scan_pending()
            return len(items) + len(unknown)
        except Exception:
            return 0

    def _rebuild_subjects(self, names):
        for w in list(self.chip_box.children.values()):
            w.destroy()
        if not names:
            tk.Label(self.chip_box, text="还没有科目，去设置里添加吧",
                     bg=SURFACE, fg=SUB, font=_font(9)).pack(anchor="w")
            return
        line = tk.Frame(self.chip_box, bg=SURFACE)
        line.pack(fill="x")
        used = 0
        limit = WIDTH - SIDEBAR - px(34) * 2 - px(36) * 2
        desktop = self.app.desktop
        for name in names:
            exists = os.path.isdir(os.path.join(desktop, name))
            text = ("● " if exists else "○ ") + name
            cw = px(30) + px(13) * len(text)
            if used + cw > limit:
                line = tk.Frame(self.chip_box, bg=SURFACE)
                line.pack(fill="x")
                used = 0
            b = self._chip(line, text, exists, name)
            b.pack(side="left", padx=(0, px(8)), pady=(0, px(8)))
            used += cw + px(8)

    def _chip(self, parent, text, exists, subject):
        cv = tk.Canvas(parent, bg=SURFACE, highlightthickness=0, bd=0,
                       takefocus=0, height=px(34),
                       width=px(30) + px(13) * len(text))
        color = BRAND_D if exists else SUB
        fill = CHIP if exists else "#F1F4F9"

        def draw(hover=False):
            cv.delete("all")
            w = int(cv.cget("width"))
            round_rect(cv, 1, 1, w - 1, px(33), px(11),
                       fill=fill if not hover else "#E2ECFC", outline="")
            cv.create_text(w / 2.0, px(17), text=text, fill=color,
                           font=_font(9, exists))
        draw()
        cv.bind("<Enter>", lambda e: draw(True))
        cv.bind("<Leave>", lambda e: draw(False))
        cv.bind("<Button-1>", lambda e: self.app.open_subject_folder(subject))
        return cv

    def _rebuild_log(self, hist):
        for w in list(self.log_box.children.values()):
            w.destroy()
        if not hist:
            tk.Label(self.log_box, text="还没有归档记录", bg=SURFACE, fg=SUB,
                     font=_font(9)).pack(anchor="w", pady=px(4))
            return
        for rec in list(reversed(hist))[:8]:
            row = tk.Frame(self.log_box, bg=SURFACE)
            row.pack(fill="x", pady=px(3))
            tk.Label(row, text="↳", bg=SURFACE, fg=VIOLET,
                     font=_font(10, True), width=2).pack(side="left")
            tk.Label(row, text=config.short_name(rec.get("name", ""), 34),
                     bg=SURFACE, fg=INK, font=_font(9), anchor="w").pack(
                side="left", fill="x", expand=True)
            tk.Label(row, text=rec.get("subject", ""), bg=SURFACE, fg=BRAND_D,
                     font=_font(9, True)).pack(side="right", padx=(px(10), 0))
            tk.Label(row, text=_ago(rec.get("ts")), bg=SURFACE, fg=SUB,
                     font=_font(8), width=7, anchor="e").pack(side="right")

    # ------------------------------------------------------------ 动作
    def _check_now(self):
        self.app._spawn(self.app.check_now)

    def _archive_now(self):
        self.app._spawn(self.app.archive_now)

    def _toggle_pause(self):
        self.app.toggle_pause()
        self.refresh()

    def _about(self):
        messagebox.showinfo(
            paths.APP_NAME,
            "版本 %s\n\n监视桌面（和下载文件夹）里的新文件，用人物气泡问您\n"
            "要不要放进对应的科目文件夹，也可以一键帮您移过去。\n\n"
            "开源仓库：https://github.com/olykin/classDesktopManager\n"
            "（使用 GPL-3.0-or-later 许可证）\n\n"
            "配置文件：%s" % (paths.APP_VERSION, paths.appdata_dir()),
            parent=self.win)
