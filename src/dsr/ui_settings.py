# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""设置界面：左侧导航 + 右侧分页，切页时短促滑动。

所有控件都按触屏尺寸设计（行高 ≥ 44），滚动区域支持按住拖动。
"""
from __future__ import annotations

import copy
import os
import threading
import tkinter as tk
from tkinter import messagebox, simpledialog

from . import config, lesson, paths, update, winapi
from .uikits import (BG, BRAND, BRAND_D, CHIP, DANGER, INK, LINE, OK, SOFT,
                     SUB, SURFACE, VIOLET, WARN, AnimButton, CheckRow,
                     NavItem, PageStack, ScrollArea, Segmented, Slider, Switch,
                     round_rect)
from .uishared import center as _center, font as _font, px, short_path

WA = winapi.work_area()
W = min(px(900), int(WA[2] * 0.94))
H = min(px(680), int((WA[3] - WA[1]) * 0.94))
SIDEBAR = px(196)

CORNERS = [("br", "右下"), ("bl", "左下"), ("tr", "右上"), ("tl", "左上")]
MODES = [("smart", "智能"), ("usb", "仅 U 盘"), ("all", "所有文件")]
# 兜底下载页：联网拿到最新正式版后会被替换成真实的 Release 链接
CI_PLUGIN_PAGE = update.plugin_page()

NAV = [("grid", "常规"), ("bell", "提醒方式"), ("folder", "文件与科目"),
       ("dot", "提示人物"), ("dot", "课程联动"), ("refresh", "更新与清理")]


class SettingsWindow:
    def __init__(self, app):
        self.app = app
        self.cfg = copy.deepcopy(app.cfg)
        self._thumbs = []
        self.win = tk.Toplevel(app.root)
        self.win.title("设置 - %s" % paths.APP_NAME)
        self.win.configure(bg=BG)
        self.win.resizable(False, False)
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        try:
            self.win.iconbitmap(paths.asset_path("app.ico"))
        except Exception:
            pass
        self._build()
        _center(self.win, W, H, bias=5)

    # ------------------------------------------------------------ 基础
    def alive(self):
        try:
            return bool(self.win.winfo_exists())
        except Exception:
            return False

    def show(self):
        if self.alive():
            self.win.deiconify()
            self.win.lift()
            self.win.focus_force()

    def close(self):
        """关闭即销毁窗口，下次打开再重建。

        以前用 withdraw 藏起来，控件和角色缩略图会一直留在内存里（约 7 MB）；
        设置内容每次打开都会从当前配置重新生成，所以销毁不会丢东西。
        """
        if self.app.settings_window is self:
            self.app.settings_window = None
        try:
            self.win.destroy()
        except Exception:
            pass
        winapi.empty_working_set()

    def _var(self, key, default=None):
        val = self.cfg.get(key, config.DEFAULTS.get(key, default))
        if isinstance(config.DEFAULTS.get(key), bool):
            return tk.BooleanVar(value=bool(val))
        return tk.Variable(value=val)

    # ------------------------------------------------------------ 构建
    def _build(self):
        # 侧栏
        self.nav_box = tk.Frame(self.win, bg=SURFACE, width=SIDEBAR)
        self.nav_box.place(x=0, y=0, width=SIDEBAR, height=H)
        tk.Label(self.nav_box, text="设置", bg=SURFACE, fg=INK,
                 font=_font(17, True)).pack(anchor="w", padx=px(24),
                                            pady=(px(24), 0))
        tk.Label(self.nav_box, text="改完记得点右下角保存", bg=SURFACE, fg=SUB,
                 font=_font(8)).pack(anchor="w", padx=px(24),
                                     pady=(px(2), px(18)))
        self.nav = []
        for i, (icon, text) in enumerate(NAV):
            item = NavItem(self.nav_box, text, lambda i=i: self.goto(i),
                           bg=SURFACE, icon=icon)
            item.pack(padx=px(12), pady=px(2))
            self.nav.append(item)
        tk.Label(self.nav_box, text="v%s · 本机保存" % paths.APP_VERSION,
                 bg=SURFACE, fg="#66768D", font=_font(8)).pack(
            side="bottom", anchor="w", padx=px(24), pady=(0, px(18)))

        # 右侧头
        head = tk.Frame(self.win, bg=BG)
        head.place(x=SIDEBAR, y=0, width=W - SIDEBAR, height=px(86))
        self.lbl_title = tk.Label(head, text="常规", bg=BG, fg=INK,
                                  font=_font(16, True))
        self.lbl_title.pack(anchor="w", padx=px(30), pady=(px(22), 0))
        self.lbl_sub = tk.Label(head, text="", bg=BG, fg=SUB, font=_font(9))
        self.lbl_sub.pack(anchor="w", padx=px(30))

        # 页面容器
        self.stack = PageStack(self.win, bg=BG)
        self.stack.place(x=SIDEBAR, y=px(86), width=W - SIDEBAR,
                         height=H - px(86) - px(72))
        self.pages = []
        self._build_general()
        self._build_alerts()
        self._build_files()
        self._build_persona()
        self._build_lesson()
        self._build_update()
        for p in self.pages:
            self.stack.add(p)

        # 底栏
        foot = tk.Frame(self.win, bg=BG, height=px(72))
        foot.place(x=SIDEBAR, y=H - px(72), width=W - SIDEBAR, height=px(72))
        AnimButton(foot, "恢复默认", self._reset, kind="ghost",
                   width=px(104), height=42).pack(side="left", padx=px(30),
                                                  pady=px(15))
        AnimButton(foot, "保存设置", self.save, kind="primary",
                   width=px(120), height=42).pack(side="right", padx=(px(10), 0),
                                                  pady=px(15))
        AnimButton(foot, "取消", self.close, kind="ghost",
                   width=px(88), height=42).pack(side="right", pady=px(15))
        self.goto(0, animate=False)

    # ------------------------------------------------------------ 页面骨架
    def _page(self, title, sub):
        area = ScrollArea(self.stack, bg=BG)
        body = tk.Frame(area.body, bg=BG)
        body.pack(fill="both", expand=True, padx=px(30), pady=(0, px(12)))
        self.pages.append(area)
        self._titles = getattr(self, "_titles", [])
        self._titles.append((title, sub))
        return body

    def _card(self, parent, title="", pad=px(18)):
        outer = tk.Frame(parent, bg=SURFACE, highlightthickness=1,
                         highlightbackground=LINE)
        outer.pack(fill="x", pady=(0, px(12)))
        if title:
            tk.Label(outer, text=title, bg=SURFACE, fg=SUB,
                     font=_font(9, True)).pack(anchor="w", padx=pad,
                                               pady=(px(14), px(6)))
        return outer

    def _row_space(self, parent, h=px(6)):
        tk.Frame(parent, bg=SURFACE, height=h).pack()

    def _label_row(self, parent, text, note="", pad=px(18)):
        wrap = tk.Frame(parent, bg=SURFACE)
        wrap.pack(fill="x", padx=pad, pady=(px(2), px(6)))
        tk.Label(wrap, text=text, bg=SURFACE, fg=INK,
                 font=_font(10, True), anchor="w").pack(anchor="w")
        if note:
            tk.Label(wrap, text=note, bg=SURFACE, fg=SUB, font=_font(8),
                     anchor="w", justify="left").pack(anchor="w", pady=(px(1), 0))
        return wrap

    # ------------------------------------------------------------ 常规
    def _build_general(self):
        body = self._page("常规", "启动方式、托盘行为与安全选项")
        card = self._card(body, "启动与托盘")
        self.v_autostart = self._var("autostart")
        self.v_start_min = self._var("start_minimized")
        self.v_close_tray = self._var("close_to_tray")
        self.v_sound = self._var("sound")
        self.v_paused = tk.BooleanVar(value=bool(self.cfg.get("paused")))
        for text, note, var in (
                ("开机自动启动", "登录 Windows 后在托盘里待命，不弹窗", self.v_autostart),
                ("启动后直接最小化到托盘", "开机时不打扰，桌面出现新文件才提醒", self.v_start_min),
                ("关闭主窗口时最小化到托盘", "点窗口关闭键不退出程序", self.v_close_tray),
                ("弹出提醒时播放提示音", "用系统提示音提醒您", self.v_sound),
                ("暂停所有提醒", "临时休息，随时可以继续", self.v_paused)):
            self._spacer(card)
            CheckRow(card, text, var, note).pack(fill="x", padx=px(18),
                                                 pady=(0, px(2)))
        self._spacer(card, px(10))

        card2 = self._card(body, "安全")
        self.v_force = self._var("force_archive")
        self._spacer(card2)
        CheckRow(card2, "强制要求归档", self.v_force,
                 "开启后气泡不再有「稍后处理」和右上角关闭键，"
                 "必须选一个科目文件夹才能关掉").pack(fill="x", padx=px(18))
        self._spacer(card2, px(14))

    def _spacer(self, parent, h=px(10)):
        tk.Frame(parent, bg=SURFACE, height=h).pack(fill="x")

    # ------------------------------------------------------------ 提醒方式
    def _build_alerts(self):
        body = self._page("提醒方式", "什么时候提醒、气泡放在哪、停留多久")
        self.v_mode = tk.StringVar(value=self.cfg.get("detect_mode", "smart"))
        self.v_corner = tk.StringVar(value=self.cfg.get("corner", "br"))
        self.v_duration = tk.IntVar(value=int(self.cfg.get("duration") or 14))
        self.v_move = self._var("show_move_button")
        self.v_open = self._var("show_open_button")

        card = self._card(body, "检测范围")
        box = tk.Frame(card, bg=SURFACE)
        box.pack(fill="x", padx=px(18), pady=(0, px(8)))
        Segmented(box, MODES, self.v_mode, bg=SURFACE,
                  height=46).pack(anchor="w")
        tk.Label(card, text="智能：U 盘来源或关注类型的新文件才会打扰您",
                 bg=SURFACE, fg=SUB, font=_font(8), anchor="w").pack(
            anchor="w", padx=px(18), pady=(0, px(14)))

        card = self._card(body, "气泡位置")
        box = tk.Frame(card, bg=SURFACE)
        box.pack(fill="x", padx=px(18), pady=(0, px(14)))
        Segmented(box, CORNERS, self.v_corner, bg=SURFACE,
                  height=46).pack(anchor="w")

        card = self._card(body, "停留时长")
        row = tk.Frame(card, bg=SURFACE)
        row.pack(fill="x", padx=px(18), pady=(0, px(6)))
        Slider(row, self.v_duration, lo=5, hi=60, bg=SURFACE,
               width=420, command=lambda v: self.lbl_dur.configure(
                   text="%d 秒" % v)).pack(side="left", fill="x", expand=True)
        self.lbl_dur = tk.Label(row, text="%d 秒" % self.v_duration.get(),
                                bg=SURFACE, fg=BRAND_D, font=_font(10, True),
                                width=6)
        self.lbl_dur.pack(side="right")
        self._spacer(card, px(6))

        card = self._card(body, "气泡里的按钮")
        self._spacer(card)
        CheckRow(card, "显示「移动到科目文件夹」按钮", self.v_move,
                 "推荐开启，点一下就归档").pack(fill="x", padx=px(18),
                                                pady=(0, px(6)))
        CheckRow(card, "显示「放置在其他文件夹」按钮", self.v_open,
                 "需要手动挑选文件夹时使用").pack(fill="x", padx=px(18))
        self._spacer(card, px(14))

        card = self._card(body, "下载文件夹")
        self.v_downloads = self._var("watch_downloads")
        self._spacer(card)
        CheckRow(card, "同时监视下载文件夹", self.v_downloads,
                 "默认关闭；开启后下载完成的文件也会提醒").pack(
            fill="x", padx=px(18), pady=(0, px(10)))
        dlrow = tk.Frame(card, bg=SURFACE)
        dlrow.pack(fill="x", padx=px(18), pady=(0, px(16)))
        self.lbl_dl = tk.Label(dlrow, text="", bg=SURFACE, fg=SUB,
                               font=_font(9), anchor="w", justify="left")
        self.lbl_dl.pack(side="left", fill="x", expand=True)
        AnimButton(dlrow, "自动定位", self._use_auto_downloads, kind="soft",
                   width=px(96), height=40).pack(side="right")
        AnimButton(dlrow, "更改…", self._pick_downloads, kind="ghost",
                   width=px(88), height=40).pack(side="right", padx=px(8))
        self._refresh_dl_label()

    # ------------------------------------------------------------ 文件与科目
    def _build_files(self):
        body = self._page("文件与科目", "关注哪些文件、认不出时怎么问、科目文件夹")
        card = self._card(body, "关注的文件类型")
        self.v_kinds = {}
        cur = config.auto_kinds(self.cfg)
        for kind, label in config.AUTO_KIND_CHOICES:
            var = tk.BooleanVar(value=kind in cur)
            self.v_kinds[kind] = var
            self._spacer(card, px(4))
            CheckRow(card, label, var).pack(fill="x", padx=px(18),
                                            pady=(0, px(2)))
        self._spacer(card, px(6))
        self.v_ask = self._var("ask_unknown")
        CheckRow(card, "认不出科目时，弹气泡问我放进哪个文件夹",
                 self.v_ask).pack(fill="x", padx=px(18))
        self._spacer(card, px(14))

        card = self._card(body, "科目文件夹")
        # 科目文件夹位置：默认跟随桌面，也可以放到任意文件夹
        rootrow = tk.Frame(card, bg=SURFACE)
        rootrow.pack(fill="x", padx=px(18), pady=(0, px(10)))
        self.lbl_root = tk.Label(rootrow, text="", bg=SURFACE, fg=INK,
                                 font=_font(9), anchor="w", justify="left")
        self.lbl_root.pack(side="left", fill="x", expand=True)
        AnimButton(rootrow, "改回桌面", self._use_desktop_root, kind="soft",
                   width=px(96), height=40).pack(side="right")
        AnimButton(rootrow, "更改…", self._pick_subjects_root, kind="ghost",
                   width=px(88), height=40).pack(side="right", padx=px(8))
        self._refresh_root_label()
        tk.Label(card, text="归档时文件会移动到「科目文件夹位置」下的同名文件夹；"
                            "不在桌面也没关系，可以点「更改…」自己选。",
                 bg=SURFACE, fg=SUB, font=_font(8), anchor="w",
                 justify="left").pack(anchor="w", padx=px(18),
                                      pady=(0, px(8)))
        self.lst = tk.Listbox(card, bg=SOFT, fg=INK, font=_font(10),
                              relief="flat", bd=0, highlightthickness=0,
                              height=7, selectbackground="#E4EDFC",
                              selectforeground=INK, activestyle="none")
        self.lst.pack(fill="x", padx=px(18))
        self.lst.bind("<Double-Button-1>", lambda e: self._edit_subject())
        brow = tk.Frame(card, bg=SURFACE)
        brow.pack(fill="x", padx=px(18), pady=px(12))
        AnimButton(brow, "添加", self._add_subject, kind="soft",
                   width=px(80), height=40).pack(side="left")
        AnimButton(brow, "编辑", self._edit_subject, kind="ghost",
                   width=px(80), height=40).pack(side="left", padx=px(8))
        AnimButton(brow, "删除", self._del_subject, kind="danger",
                   width=px(80), height=40).pack(side="left")
        AnimButton(brow, "扫描文件夹", self._import_subjects, kind="ghost",
                   width=px(112), height=40).pack(side="right")
        self._reload_subjects()

    # ------------------------------------------------------------ 人物
    def _build_persona(self):
        body = self._page("提示人物", "气泡左侧的小人，点一下就能换")
        self.v_character = tk.StringVar(
            value=self.cfg.get("character", "teacher_f"))
        card = self._card(body, "选择提示人物")
        box = tk.Frame(card, bg=SURFACE)
        box.pack(fill="x", padx=px(18), pady=(px(4), px(12)))
        try:
            from PIL import Image, ImageTk
        except Exception:
            Image = None
        self._char_cells = []
        for cid, name, path in paths.builtin_characters():
            cell = tk.Frame(box, bg=SOFT, highlightthickness=1,
                            highlightbackground=LINE)
            cell.pack(side="left", padx=(0, px(12)), pady=px(2))
            photo = None
            if Image is not None and path:
                try:
                    im = Image.open(path).convert("RGBA")
                    im.thumbnail((px(120), px(120)), Image.LANCZOS)
                    bgim = Image.new("RGBA", im.size, (247, 250, 255, 255))
                    bgim.alpha_composite(im)
                    photo = ImageTk.PhotoImage(bgim.convert("RGB"))
                    self._thumbs.append(photo)
                except Exception:
                    photo = None
            if photo is not None:
                lbl = tk.Label(cell, image=photo, bg=SOFT, cursor="hand2")
                lbl.image = photo
                lbl.pack(padx=px(6), pady=(px(6), px(2)))
            else:
                lbl = tk.Label(cell, text="(无预览)", bg=SOFT, fg=SUB,
                               font=_font(8), width=10, height=5)
                lbl.pack(pady=px(6))
            chk = tk.Label(cell, text=("✓ " if not self.v_character.get()
                                       or self.v_character.get() == cid else "") + name,
                           bg=SOFT, fg=INK, font=_font(9), cursor="hand2")
            chk.pack(pady=(0, px(6)))
            for w in (cell, lbl, chk):
                w.bind("<Button-1>", lambda e, c=cid: self._pick_char(c))
            self._char_cells.append((cid, name, cell, chk))
        self._pick_char(self.cfg.get("character") or "teacher_f")

        AnimButton(body, "预览气泡效果", self._preview, kind="soft",
                   width=px(140), height=42).pack(anchor="w", pady=(px(2), 0))

    def _pick_char(self, cid):
        self.v_character.set(cid)
        for cid2, name, cell, chk in getattr(self, "_char_cells", []):
            active = cid2 == cid
            chk.configure(text=("✓ " if active else "") + name,
                          fg=BRAND_D if active else INK,
                          font=_font(9, active))
            cell.configure(highlightbackground=BRAND if active else LINE,
                           highlightthickness=2 if active else 1)

    # ------------------------------------------------------------ 课程联动
    def _build_lesson(self):
        body = self._page("课程联动", "配合 ClassIsland 插件，按当前课程归档")
        self.v_lesson = self._var("classisland_enabled")
        self.v_lesson_auto = self._var("classisland_auto")
        card = self._card(body, "ClassIsland 联动")
        self._spacer(card)
        CheckRow(card, "按当前课程建议归档科目", self.v_lesson,
                 "上课时，新文件优先归到当前课程对应的科目文件夹").pack(
            fill="x", padx=px(18), pady=(0, px(8)))
        CheckRow(card, "上课时直接归档，不再弹气泡", self.v_lesson_auto,
                 "适合已经信任课程识别的老师").pack(fill="x", padx=px(18))
        self._spacer(card, px(8))
        self._plugin_latest = None
        self._plugin_checking = False
        self._plugin_failed = False
        self._plugin_url = update.plugin_page()
        self.lnk_plugin = tk.Label(card, text="去下载最新插件 →", bg=SURFACE,
                                   fg=BRAND_D, font=_font(9, True),
                                   cursor="hand2")
        self.lnk_plugin.pack(anchor="w", padx=px(18), pady=(0, px(2)))
        self.lnk_plugin.bind("<Button-1>",
                             lambda e: self.app.open_url(self._plugin_url))
        self.lbl_plugin = tk.Label(card, text="", bg=SURFACE, fg=SUB,
                                   font=_font(8), anchor="w", justify="left")
        self.lbl_plugin.pack(anchor="w", padx=px(18), pady=(0, px(6)))
        tk.Label(card,
                 text="插件只在本机写一个状态文件，不上传任何数据；"
                      "关掉 ClassIsland 或超过一分钟没更新就自动忽略。",
                 bg=SURFACE, fg=SUB, font=_font(8), anchor="w",
                 justify="left").pack(anchor="w", padx=px(18),
                                      pady=(0, px(14)))

        card = self._card(body, "当前状态")
        self.lbl_ci = tk.Label(card, text="", bg=SURFACE, fg=INK,
                               font=_font(9), anchor="w", justify="left")
        self.lbl_ci.pack(anchor="w", padx=px(18), pady=(px(2), px(6)))
        crow = tk.Frame(card, bg=SURFACE)
        crow.pack(fill="x", padx=px(18), pady=(0, px(12)))
        AnimButton(crow, "刷新状态", self._refresh_ci_label, kind="ghost",
                   width=px(104), height=40).pack(side="left")
        AnimButton(crow, "检查插件更新", self._check_plugin_update, kind="soft",
                   width=px(132), height=40).pack(side="left", padx=px(8))
        self.lbl_ci_extra = tk.Label(
            card, text="", bg=SURFACE, fg=SUB, font=_font(8), anchor="w",
            justify="left")
        self.lbl_ci_extra.pack(anchor="w", padx=px(18), pady=(0, px(14)))
        self._refresh_ci_label()
        self._refresh_plugin_label()
        self._check_plugin_update()

    # ------------------------------------------------------------ 更新与清理
    def _build_update(self):
        body = self._page("更新与清理", "更新源、自动检查，以及旧归档文件清理")
        self.v_update = self._var("update_notify")
        self.v_source = tk.StringVar(
            value=self.cfg.get("update_source", "github"))
        card = self._card(body, "软件更新")
        self._spacer(card)
        CheckRow(card, "自动检查更新", self.v_update,
                 "有新版本时弹气泡提醒；关掉后不再检查").pack(
            fill="x", padx=px(18))
        self._spacer(card, px(12))
        self._label_row(card, "更新源",
                        "GitHub 直连不通时，可切换为镜像加速")
        box = tk.Frame(card, bg=SURFACE)
        box.pack(fill="x", padx=px(18), pady=(0, px(10)))
        Segmented(box, [(v, t) for v, t in update.UPDATE_SOURCES],
                  self.v_source, bg=SURFACE, height=46).pack(anchor="w")
        urow = tk.Frame(card, bg=SURFACE)
        urow.pack(fill="x", padx=px(18), pady=(0, px(16)))
        tk.Label(urow, text="当前版本 v%s" % paths.APP_VERSION, bg=SURFACE,
                 fg=SUB, font=_font(9)).pack(side="left")
        AnimButton(urow, "检查更新", self._check_updates, kind="soft",
                   width=px(104), height=40).pack(side="right")

        card = self._card(body, "自动清理旧归档")
        self.v_clean = tk.StringVar(value=str(int(
            self.cfg.get("auto_clean_days") or 0)))
        self._spacer(card)
        tk.Label(card, text="只删除「已经归档到科目文件夹」的历史文件，"
                            "删除时放进回收站，可随时还原。",
                 bg=SURFACE, fg=SUB, font=_font(8), anchor="w",
                 justify="left").pack(anchor="w", padx=px(18),
                                      pady=(0, px(8)))
        box = tk.Frame(card, bg=SURFACE)
        box.pack(fill="x", padx=px(18), pady=(0, px(12)))
        Segmented(box, [("0", "不清理"), ("7", "7 天"), ("15", "15 天"),
                        ("30", "30 天"), ("60", "60 天")],
                  self.v_clean, bg=SURFACE, height=46).pack(anchor="w")
        crow = tk.Frame(card, bg=SURFACE)
        crow.pack(fill="x", padx=px(18), pady=(0, px(16)))
        self.lbl_clean = tk.Label(crow, text="", bg=SURFACE, fg=SUB,
                                  font=_font(8), anchor="w", justify="left")
        self.lbl_clean.pack(side="left", fill="x", expand=True)
        AnimButton(crow, "立即清理", self._clean_now, kind="ghost",
                   width=px(104), height=40).pack(side="right")
        self._refresh_clean_label()
        self.v_clean.trace_add("write",
                               lambda *a: self._refresh_clean_label())

    # ------------------------------------------------------------ 导航
    def goto(self, index, animate=True):
        if index >= len(self.pages):
            return
        self.stack.show(index, animate=animate)
        for i, item in enumerate(self.nav):
            item.set_active(i == index)
        title, sub = self._titles[index]
        self.lbl_title.configure(text=title)
        self.lbl_sub.configure(text=sub)
        # 切页很轻，顺手回到顶部
        try:
            self.pages[index].to_top()
        except Exception:
            pass

    # ------------------------------------------------------------ 下载文件夹
    def _downloads_display(self):
        custom = str(self.cfg.get("downloads_path") or "").strip()
        path = custom or winapi.get_downloads_path()
        if not path or not os.path.isdir(path):
            return "没找到下载文件夹，点「更改…」手动指定"
        return "下载目录：" + short_path(path, 42)

    def _refresh_dl_label(self):
        self.lbl_dl.configure(text=self._downloads_display())

    def _pick_downloads(self):
        from tkinter import filedialog
        cur = (str(self.cfg.get("downloads_path") or "").strip()
               or winapi.get_downloads_path())
        chosen = filedialog.askdirectory(
            parent=self.win, title="选择下载文件夹",
            initialdir=cur if os.path.isdir(cur) else None)
        if not chosen:
            return
        self.cfg["downloads_path"] = os.path.normpath(chosen)
        self._refresh_dl_label()

    def _use_auto_downloads(self):
        self.cfg["downloads_path"] = ""
        self._refresh_dl_label()

    # ------------------------------------------------------------ 清理
    def _refresh_clean_label(self):
        days = int(self.v_clean.get() or 0)
        hist = config.load_history()
        dated = sum(1 for r in hist if r.get("ts"))
        self.lbl_clean.configure(
            text=("保留 %d 天，过期后自动放进回收站" % days) if days
            else "不清理，全部保留（共 %d 条归档记录）" % len(hist) if hist
            else "不清理，全部保留")

    def _clean_now(self):
        days = int(self.v_clean.get() or 0)
        if days <= 0:
            messagebox.showinfo("自动清理", "当前设置为「不清理」，先把保留天数选好。",
                                parent=self.win)
            return
        old = self.app.cfg.get("auto_clean_days")
        self.app.cfg["auto_clean_days"] = days
        removed, failed = self.app.cleanup_history(force=True)
        self.app.cfg["auto_clean_days"] = old
        info = getattr(self.app, "_last_cleanup", {}) or {}
        skipped = info.get("skipped") or []
        messagebox.showinfo(
            "清理完成",
            "已把 %d 个超过 %d 天的归档文件放进回收站。" % (removed, days)
            + ("\n有 %d 个文件没能删除。" % failed if failed else "")
            + ("\n有 %d 个文件位于可能没有回收站的位置（U 盘/网络盘），"
               "为避免被永久删除已跳过，文件没有动。" % len(skipped) if skipped else ""),
            parent=self.win)
        self._refresh_clean_label()

    # ------------------------------------------------------------ 科目位置
    def _subjects_root_display(self):
        custom = config.custom_subject_root(self.cfg)
        if custom:
            text = "科目文件夹位置：" + short_path(custom, 38)
            if not os.path.isdir(custom):
                text += "（文件夹还不存在，归档时会自动创建）"
            return text
        return "科目文件夹位置：跟随桌面（默认）"

    def _refresh_root_label(self):
        self.lbl_root.configure(text=self._subjects_root_display())

    def _pick_subjects_root(self):
        from tkinter import filedialog
        cur = config.subject_root(self.cfg)
        chosen = filedialog.askdirectory(
            parent=self.win, title="选择科目文件夹位置",
            initialdir=cur if os.path.isdir(cur) else None)
        if not chosen:
            return
        self.cfg["subjects_root"] = os.path.normpath(chosen)
        self._refresh_root_label()
        self._reload_subjects()

    def _use_desktop_root(self):
        """把科目文件夹位置改回「跟随桌面」。"""
        self.cfg["subjects_root"] = ""
        self._refresh_root_label()
        self._reload_subjects()

    # ------------------------------------------------------------ 更新
    def _check_updates(self):
        self.app.check_updates(True)

    # ------------------------------------------------------------ 插件版本
    def _refresh_plugin_label(self):
        try:
            installed = lesson.installed_plugin_version()
        except Exception:  # noqa: BLE001
            installed = ""
        latest = getattr(self, "_plugin_latest", None)
        parts = ["已安装插件 v%s" % installed if installed
                 else "未检测到已安装的联动插件"]
        if latest:
            ver = str(latest.get("version") or "")
            if installed and update.is_newer_plugin(ver, installed):
                parts.append("发现新版本 v%s，建议更新" % ver)
            elif installed:
                parts.append("已是最新（v%s）" % ver)
            else:
                parts.append("最新版本 v%s" % ver)
        elif getattr(self, "_plugin_checking", False):
            parts.append("正在获取最新版本…")
        elif getattr(self, "_plugin_failed", False):
            parts.append("暂时获取不到最新版本，链接指向已知最新正式版 v%s"
                         % update.PLUGIN_TAG_FALLBACK)
        text = " · ".join(parts)
        if latest and update.is_newer_plugin(latest.get("version"), installed or ""):
            self.lbl_plugin.configure(text=text, fg="#B7791F")
        else:
            self.lbl_plugin.configure(text=text, fg=SUB)

    def _check_plugin_update(self):
        """后台获取插件最新正式版，把下载链接更新到对应 Release 页面。"""
        if getattr(self, "_plugin_checking", False):
            return
        self._plugin_checking = True
        self._plugin_failed = False
        self._refresh_plugin_label()
        source = self.cfg.get("update_source", "github")

        def work():
            try:
                info = update.fetch_latest_plugin(source=source)
            except Exception:  # noqa: BLE001
                info = None

            def done():
                self._plugin_checking = False
                if not self.alive():
                    return
                if info:
                    self._plugin_latest = info
                    self._plugin_url = (info.get("page")
                                        or update.plugin_page(info.get("version")))
                else:
                    self._plugin_failed = True
                self._refresh_plugin_label()

            try:
                self.app._ui(done)
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------ 课程
    def _refresh_ci_label(self):
        try:
            text = lesson.describe()
            st = lesson.plugin_settings()
        except Exception:
            text = "无法读取 ClassIsland 状态"
            st = {"excluded": [], "auto_time": ""}
        if not self.v_lesson.get():
            text = "已关闭（开启后才会读取课程）"
        self.lbl_ci.configure(text=text)
        extra = []
        if st.get("excluded"):
            extra.append("不启用课程归档的课：%s" % "、".join(st["excluded"]))
        if st.get("auto_time"):
            extra.append("每天 %s 自动一键归档" % st["auto_time"])
        if extra:
            self.lbl_ci_extra.configure(text="插件设置：" + "；".join(extra))
        else:
            self.lbl_ci_extra.configure(
                text="插件设置（不启用哪些课程、定时一键归档）请在 ClassIsland 的"
                     "插件设置页里修改。")

    # ------------------------------------------------------------ 科目
    def _reload_subjects(self):
        self.lst.delete(0, "end")
        root = config.subject_root(self.cfg)
        for s in self.cfg.get("subjects", []):
            exists = os.path.isdir(os.path.join(root, s.get("name", "")))
            kws = "、".join(s.get("keywords", [])[:4])
            self.lst.insert("end", "  %s  %s   [%s]" % (
                "[已有]" if exists else "[待建]", s.get("name", ""), kws))

    def _selected(self):
        sel = self.lst.curselection()
        if not sel:
            return None, None
        return sel[0], self.cfg["subjects"][sel[0]]

    def _add_subject(self):
        name = simpledialog.askstring("添加科目", "科目文件夹名称：",
                                      parent=self.win)
        if not name or not name.strip():
            return
        name = name.strip()
        if name in config.subject_names(self.cfg):
            messagebox.showwarning("重复", "「%s」已经存在了。" % name,
                                   parent=self.win)
            return
        kws = simpledialog.askstring(
            "关键词", "用于识别文件的关键词（用逗号分隔，可留空）：",
            parent=self.win) or ""
        entry = config.normalize_subject(name)
        for k in kws.replace("，", ",").split(","):
            k = k.strip()
            if k and k not in entry["keywords"]:
                entry["keywords"].append(k)
        self.cfg["subjects"].append(entry)
        self._reload_subjects()

    def _edit_subject(self):
        idx, entry = self._selected()
        if entry is None:
            messagebox.showinfo("提示", "请先在列表里选择一个科目。",
                                parent=self.win)
            return
        name = simpledialog.askstring("编辑科目", "科目文件夹名称：",
                                      initialvalue=entry.get("name", ""),
                                      parent=self.win)
        if name is None:
            return
        kws = simpledialog.askstring(
            "关键词", "关键词（用逗号分隔）：",
            initialvalue=",".join(entry.get("keywords", [])),
            parent=self.win)
        if kws is None:
            return
        new = config.normalize_subject(name.strip())
        for k in kws.replace("，", ",").split(","):
            k = k.strip()
            if k and k not in new["keywords"]:
                new["keywords"].append(k)
        self.cfg["subjects"][idx] = new
        self._reload_subjects()

    def _del_subject(self):
        idx, entry = self._selected()
        if entry is None:
            messagebox.showinfo("提示", "请先在列表里选择一个科目。",
                                parent=self.win)
            return
        if messagebox.askyesno("删除", "确定不再监控「%s」吗？（不会删除文件夹）"
                               % entry.get("name", ""), parent=self.win):
            self.cfg["subjects"].pop(idx)
            self._reload_subjects()

    def _import_subjects(self):
        root = config.subject_root(self.cfg)
        try:
            found = [e for e in sorted(os.listdir(root))
                     if os.path.isdir(os.path.join(root, e))
                     and not e.startswith(".") and not e.startswith("$")]
        except Exception as e:  # noqa: BLE001
            messagebox.showerror(
                "失败",
                "读取科目文件夹位置失败：%s\n可以点「更改…」重新选择一个文件夹。"
                % e, parent=self.win)
            return
        have = set(config.subject_names(self.cfg))
        added = 0
        for name in found:
            if name in have:
                continue
            self.cfg["subjects"].append(config.normalize_subject(name))
            added += 1
        self._reload_subjects()
        messagebox.showinfo("完成", "从科目文件夹位置新增了 %d 个科目文件夹。" % added,
                            parent=self.win)

    # ------------------------------------------------------------ 预览
    def _preview(self):
        cid = self.v_character.get()
        spec = {
            "title": "老师好呀，发现一个新文件",
            "body": ["《第三单元数学测试卷.docx》",
                     "大小 128.5 KB · 来自 U 盘 E:\\", ""],
            "hint": "建议归档到「数学」文件夹 · 文件名包含「数学」",
            "buttons": [
                {"id": "move", "text": "移动到「数学」", "kind": "primary"},
                {"id": "other", "text": "放置在其他文件夹", "kind": "ghost"},
                {"id": "dismiss", "text": "稍后处理", "kind": "ghost"},
            ],
            "accent": "#2F855A",
        }
        old = (self.app.cfg.get("character"), self.app.cfg.get("corner"))
        self.app.cfg["character"] = cid
        self.app.cfg["corner"] = self.v_corner.get()
        self.app._show(spec, duration=max(8, int(self.v_duration.get())))
        self.app.cfg["character"], self.app.cfg["corner"] = old[0], old[1]

    # ------------------------------------------------------------ 恢复默认
    def _reset(self):
        if not messagebox.askyesno("恢复默认", "确定把所有设置恢复为默认值吗？",
                                   parent=self.win):
            return
        self.cfg = copy.deepcopy(config.DEFAULTS)
        self.cfg["subjects"] = config.build_default_subjects(
            config.subject_root(self.cfg))
        self.v_autostart.set(False)
        self.v_start_min.set(True)
        self.v_close_tray.set(True)
        self.v_sound.set(True)
        self.v_move.set(True)
        self.v_open.set(True)
        self.v_character.set("teacher_f")
        self.v_corner.set("br")
        self.v_mode.set("smart")
        self.v_duration.set(14)
        self.v_paused.set(False)
        self.v_ask.set(True)
        self.v_force.set(False)
        self.v_downloads.set(False)
        self.cfg["downloads_path"] = ""
        self.v_lesson.set(False)
        self.v_lesson_auto.set(False)
        self.v_update.set(True)
        self.v_source.set("github")
        self.v_clean.set("0")
        self._refresh_ci_label()
        self._refresh_dl_label()
        self._refresh_clean_label()
        self._refresh_root_label()
        for k, _l in config.AUTO_KIND_CHOICES:
            self.v_kinds[k].set(k in config.DEFAULTS["auto_kinds"])
        self._reload_subjects()

    # ------------------------------------------------------------ 保存
    def save(self):
        cfg = self.app.cfg
        cfg["autostart"] = bool(self.v_autostart.get())
        cfg["start_minimized"] = bool(self.v_start_min.get())
        cfg["close_to_tray"] = bool(self.v_close_tray.get())
        cfg["sound"] = bool(self.v_sound.get())
        cfg["show_move_button"] = bool(self.v_move.get())
        cfg["show_open_button"] = bool(self.v_open.get())
        cfg["character"] = self.v_character.get()
        cfg["corner"] = self.v_corner.get()
        cfg["detect_mode"] = self.v_mode.get()
        cfg["duration"] = int(self.v_duration.get())
        cfg["paused"] = bool(self.v_paused.get())
        cfg["ask_unknown"] = bool(self.v_ask.get())
        cfg["force_archive"] = bool(self.v_force.get())
        cfg["auto_kinds"] = [k for k, _l in config.AUTO_KIND_CHOICES
                             if self.v_kinds[k].get()]
        cfg["watch_downloads"] = bool(self.v_downloads.get())
        cfg["downloads_path"] = str(self.cfg.get("downloads_path") or "").strip()
        cfg["subjects_root"] = str(self.cfg.get("subjects_root") or "").strip()
        cfg["classisland_enabled"] = bool(self.v_lesson.get())
        cfg["classisland_auto"] = bool(self.v_lesson_auto.get())
        cfg["update_notify"] = bool(self.v_update.get())
        cfg["update_source"] = self.v_source.get()
        cfg["auto_clean_days"] = int(self.v_clean.get() or 0)
        cfg["subjects"] = self.cfg.get("subjects", [])
        cfg["first_run"] = False
        ok, err = config.save(cfg)
        if not ok:
            messagebox.showerror("保存失败", err, parent=self.win)
            return
        self.app.apply_config(cfg)
        self.app._show({
            "title": "设置已保存",
            "body": ["开机自启动：%s" % ("已开启" if cfg["autostart"] else "已关闭"),
                     "科目文件夹位置：%s" % (
                         short_path(cfg["subjects_root"], 30)
                         if cfg["subjects_root"] else "跟随桌面"),
                     "下载文件夹监视：%s" % ("已开启" if cfg["watch_downloads"] else "已关闭"),
                     "自动清理：%s" % ("保留 %d 天" % cfg["auto_clean_days"]
                                       if cfg["auto_clean_days"] else "关闭"),
                     "更新源：%s" % ("GitHub 直连" if cfg["update_source"] == "github"
                                     else "GitHub 镜像")],
            "hint": "随时可以在托盘菜单里重新打开设置",
            "buttons": [{"id": "dismiss", "text": "好的", "kind": "primary"}],
            "accent": "#2B6CB0",
        }, duration=6)
        self.close()
