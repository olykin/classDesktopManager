# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""轻量 UI 组件：圆角按钮、开关、复选、分段选择、滑块、触摸滚动区。

设计约束（性能优先）：
* 只用 tkinter Canvas 矢量绘制，不引入第三方依赖；
* 动画只在交互发生时跑 5–8 帧（约 80–130 ms），空闲时没有任何定时器；
* 所有可点区域 ≥ 44 逻辑像素，方便触屏。
"""
from __future__ import annotations

import math
import tkinter as tk
from tkinter import font as tkfont

from .uishared import font as _font, px

# ------------------------------------------------------------------ 配色
BG = "#F2F5FA"
SURFACE = "#FFFFFF"
INK = "#1C2940"
SUB = "#52627A"
LINE = "#D9E2EE"
BRAND = "#3D6FE0"
BRAND_D = "#2F59B8"
VIOLET = "#7C5CFF"
OK = "#2FA36B"
WARN = "#DE8A29"
DANGER = "#D2554F"
SOFT = "#F6F9FF"
CHIP = "#EDF3FE"


def _mix(c1, c2, t):
    """两个 #rrggbb 颜色按 t 混合。"""
    t = max(0.0, min(1.0, float(t)))
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#%02X%02X%02X" % tuple(
        int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))


def round_rect(cv, x1, y1, x2, y2, r, **kw):
    """用平滑多边形画圆角矩形，避免 arc 锯齿和接缝。"""
    r = max(0, min(r, (x2 - x1) / 2.0, (y2 - y1) / 2.0))
    pts = []
    steps = 12
    corners = ((x2 - r, y1 + r, -90), (x2 - r, y2 - r, 0),
               (x1 + r, y2 - r, 90), (x1 + r, y1 + r, 180))
    for cx, cy, start in corners:
        for i in range(steps + 1):
            ang = math.radians(start + 90.0 * i / steps)
            pts.extend((cx + r * math.cos(ang), cy + r * math.sin(ang)))
    return cv.create_polygon(pts, smooth=False, **kw)


def _text_w(text, font):
    f = tkfont.Font(font=font)
    return f.measure(text)


class AnimButton(tk.Canvas):
    """圆角按钮，悬停/按下有短促的颜色过渡。"""

    KINDS = {
        "primary": (BRAND, "#FFFFFF", BRAND_D),
        "soft": (CHIP, BRAND_D, "#DFE9FB"),
        "ghost": (SURFACE, INK, "#F1F5FC"),
        "danger": ("#FDEDEC", DANGER, "#FADCDA"),
        "dark": (INK, "#FFFFFF", "#2C3B54"),
    }

    def __init__(self, master, text, command=None, kind="ghost",
                 width=None, height=44, radius=14, icon=None, **kw):
        bg = master.cget("bg") if "bg" not in kw else kw.pop("bg")
        super().__init__(master, bg=bg, highlightthickness=0, bd=0,
                         takefocus=0, **kw)
        self._text = text
        self._cmd = command
        self._kind = kind
        self._radius = radius
        self._icon = icon
        self._enabled = True
        self._hover = False
        self._press = False
        self._anim = None
        w = width or (_text_w(text, _font(10, True)) + px(44))
        h = px(height) if height < 200 else height
        self.configure(width=w, height=h)
        self._base, self._fg, self._active = self.KINDS.get(kind, self.KINDS["ghost"])
        self._cur = self._base
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<Button-1>", self._on_down)
        self.bind("<ButtonRelease-1>", self._on_up)
        self._draw()

    # -------------------------------------------------- 状态
    def set_enabled(self, flag):
        self._enabled = bool(flag)
        self._draw()

    def set_text(self, text):
        self._text = text
        self._draw()

    def set_kind(self, kind):
        self._kind = kind
        self._base, self._fg, self._active = self.KINDS.get(kind, self.KINDS["ghost"])
        self._cur = self._base
        self._draw()

    def _on_enter(self, _e):
        if not self._enabled:
            return
        self._hover = True
        self._tween(self._active)

    def _on_leave(self, _e):
        self._hover = False
        self._press = False
        self._tween(self._base)

    def _on_down(self, _e):
        if not self._enabled:
            return
        self._press = True
        self._tween(self._active)

    def _on_up(self, _e):
        if not self._enabled or not self._press:
            return
        self._press = False
        self._tween(self._active if self._hover else self._base)
        if scroll_gesture_active():      # 这一下是在滑页面，不算点击
            return
        if self._cmd:
            self.after(10, self._cmd)

    def _tween(self, target, frames=5):
        if self._anim:
            try:
                self.after_cancel(self._anim)
            except Exception:
                pass
            self._anim = None
        src = self._cur
        if src == target:
            self._draw()
            return
        step = [0]

        def tick():
            step[0] += 1
            t = step[0] / float(frames)
            self._cur = _mix(src, target, t)
            self._draw()
            if step[0] < frames:
                self._anim = self.after(16, tick)
            else:
                self._anim = None
                self._cur = target

        self._anim = self.after(16, tick)

    # -------------------------------------------------- 绘制
    def _draw(self):
        self.delete("all")
        w = max(1, self.winfo_width() if self.winfo_width() > 1
                else int(self.cget("width")))
        h = max(1, self.winfo_height() if self.winfo_height() > 1
                else int(self.cget("height")))
        fill = self._cur if self._enabled else "#EDF1F7"
        fg = self._fg if self._enabled else "#A9B5C6"
        if self._kind in ("ghost", "danger") and self._enabled:
            round_rect(self, 1, 1, w - 1, h - 1, self._radius,
                       fill=fill, outline=LINE if self._kind == "ghost" else "#F3D3D1",
                       width=1)
        elif self._kind == "primary" and self._enabled:
            round_rect(self, 1, 3, w - 1, h - 1, self._radius,
                       fill="#D8E3F8", outline="")
            round_rect(self, 1, 1, w - 1, h - 3, self._radius, fill=fill, outline="")
        else:
            round_rect(self, 1, 1, w - 1, h - 1, self._radius,
                       fill=fill, outline="")
        dy = 1 if self._press else 0
        text = self._text
        if text:
            self.create_text(w / 2.0, h / 2.0 + dy, text=text, fill=fg,
                             font=_font(10, self._kind in ("primary", "dark")))


class Switch(tk.Canvas):
    """50×28 的拨动开关，点一下有 6 帧过渡。"""

    def __init__(self, master, variable, bg=SURFACE, width=52, height=30,
                 command=None):
        super().__init__(master, bg=bg, width=px(width), height=px(height),
                         highlightthickness=0, bd=0, takefocus=0)
        self.var = variable
        self._command = command
        self._pos = 1.0 if variable.get() else 0.0
        self._anim = None
        self._pressed = False
        # 在抬起时才切换：这样「按住往上一滑」是滚页面，而不是顺手把开关拨了
        self.bind("<Button-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)
        variable.trace_add("write", lambda *a: self._sync())
        self._draw()

    def _sync(self):
        target = 1.0 if self.var.get() else 0.0
        self._tween(target)

    def _on_press(self, _e=None):
        self._pressed = True

    def _on_release(self, _e=None):
        if not self._pressed:
            return
        self._pressed = False
        if scroll_gesture_active():
            return
        self._toggle()

    def _toggle(self, _e=None):
        self.var.set(not self.var.get())
        if self._command:
            self._command(self.var.get())

    def _tween(self, target):
        if self._anim:
            try:
                self.after_cancel(self._anim)
            except Exception:
                pass
        src = self._pos
        step = [0]
        frames = 6

        def tick():
            step[0] += 1
            self._pos = src + (target - src) * step[0] / float(frames)
            self._draw()
            if step[0] < frames:
                self._anim = self.after(16, tick)
            else:
                self._anim = None
                self._pos = target

        self._anim = self.after(16, tick)

    def _draw(self):
        self.delete("all")
        w = int(self.cget("width"))
        h = int(self.cget("height"))
        r = h / 2.0
        track = _mix("#D5DEEB", BRAND, self._pos)
        round_rect(self, 1, 1, w - 1, h - 1, r, fill=track, outline="")
        kx = r + (w - 2 * r) * self._pos
        self.create_oval(kx - r + 3, 3, kx + r - 3, h - 3,
                         fill="#FFFFFF", outline="")


class CheckRow(tk.Frame):
    """整行可点的复选项：自绘方框 + 标题 + 可选说明。"""

    def __init__(self, master, text, variable, note="", bg=SURFACE,
                 command=None):
        super().__init__(master, bg=bg)
        self.var = variable
        self._command = command
        self._bg = bg
        self._box = tk.Canvas(self, width=px(22), height=px(22), bg=bg,
                              highlightthickness=0, bd=0, takefocus=0)
        self._box.pack(side="left", pady=(px(2), 0))
        wrap = tk.Frame(self, bg=bg)
        wrap.pack(side="left", fill="x", expand=True, padx=(px(10), 0))
        self._lbl = tk.Label(wrap, text=text, bg=bg, fg=INK,
                             font=_font(10), anchor="w", justify="left")
        self._lbl.pack(anchor="w")
        self._note = None
        if note:
            self._note = tk.Label(wrap, text=note, bg=bg, fg=SUB,
                                  font=_font(8), anchor="w", justify="left")
            self._note.pack(anchor="w", pady=(px(1), 0))
        self._pressed = False
        for w in (self, self._box, wrap, self._lbl) + (
                (self._note,) if self._note else ()):
            w.bind("<Button-1>", self._on_press)
            w.bind("<ButtonRelease-1>", self._on_release)
            try:
                w.bind("<Enter>", self._enter)
                w.bind("<Leave>", self._leave)
            except Exception:
                pass
        variable.trace_add("write", lambda *a: self._draw())
        self._draw()

    def _on_press(self, _e=None):
        self._pressed = True

    def _on_release(self, _e=None):
        if not self._pressed:
            return
        self._pressed = False
        if scroll_gesture_active():
            return
        self._toggle()

    def _toggle(self, _e=None):
        self.var.set(not self.var.get())
        if self._command:
            self._command(self.var.get())

    def _enter(self, _e=None):
        self.configure(bg=SOFT)
        for w in (self._box, self._lbl, self._note):
            if w is not None:
                w.configure(bg=SOFT)

    def _leave(self, _e=None):
        self.configure(bg=self._bg)
        for w in (self._box, self._lbl, self._note):
            if w is not None:
                w.configure(bg=self._bg)

    def _draw(self):
        c = self._box
        c.delete("all")
        s = px(22)
        if self.var.get():
            round_rect(c, 1, 1, s - 1, s - 1, px(7), fill=BRAND, outline="")
            c.create_line(s * 0.28, s * 0.52, s * 0.45, s * 0.69,
                          s * 0.74, s * 0.34, fill="#FFFFFF", width=max(2, px(2)),
                          capstyle="round", joinstyle="round")
        else:
            round_rect(c, 1, 1, s - 1, s - 1, px(7), fill=SURFACE,
                       outline="#C6D3E4", width=1)


class Segmented(tk.Canvas):
    """分段选择器（触摸友好），选中块平滑滑动。"""

    def __init__(self, master, options, variable, bg=SURFACE, height=44,
                 command=None):
        self._opts = list(options)
        self.var = variable
        self._command = command
        self._height = px(height)
        w = px(8) + sum(_text_w(t, _font(9, True)) + px(30)
                        for _v, t in self._opts)
        super().__init__(master, bg=bg, width=w, height=self._height,
                         highlightthickness=0, bd=0, takefocus=0)
        self._rects = []
        self._gap = px(4)
        x = px(4)
        for val, text in self._opts:
            cw = _text_w(text, _font(9, True)) + px(30)
            self._rects.append((val, x, x + cw))
            x += cw + self._gap
        self._offset = 0.0
        self._target = 0
        self._anim = None
        # 抬起时再选中：滑动页面经过分段选择器时不会顺手改掉选项
        self.bind("<ButtonRelease-1>", self._click)
        variable.trace_add("write", lambda *a: self._sync())
        self._sync(animate=False)
        self._draw()

    def _index(self):
        cur = self.var.get()
        for i, (val, _x1, _x2) in enumerate(self._rects):
            if val == cur:
                return i
        return 0

    def _sync(self, animate=True):
        idx = self._index()
        self._target = float(idx)
        if not animate:
            self._offset = self._target
            self._draw()
            return
        self._tween()

    def _tween(self):
        if self._anim:
            try:
                self.after_cancel(self._anim)
            except Exception:
                pass
        src = self._offset
        step = [0]

        def tick():
            step[0] += 1
            t = min(1.0, step[0] / 7.0)
            self._offset = src + (self._target - src) * t
            self._draw()
            if step[0] < 7:
                self._anim = self.after(16, tick)
            else:
                self._anim = None
                self._offset = self._target

        self._anim = self.after(16, tick)

    def _click(self, e):
        if scroll_gesture_active():
            return
        for val, x1, x2 in self._rects:
            if x1 <= e.x <= x2:
                if self.var.get() != val:
                    self.var.set(val)
                    if self._command:
                        self._command(val)
                break

    def _draw(self):
        self.delete("all")
        h = self._height
        round_rect(self, 1, 1, self.winfo_reqwidth() - 1, h - 1, px(12),
                   fill="#ECF1F9", outline="")
        # 滑动指示块
        i = int(round(self._offset))
        f = self._offset - i
        if 0 <= i < len(self._rects):
            v1, a1, b1 = self._rects[i]
            if i + 1 < len(self._rects) and f > 0:
                _v2, a2, b2 = self._rects[i + 1]
                a = a1 + (a2 - a1) * f
                b = b1 + (b2 - b1) * f
            else:
                a, b = a1, b1
            round_rect(self, a, px(5), b, h - px(5), px(9),
                       fill=SURFACE, outline="#DCE6F5")
        for val, x1, x2 in self._rects:
            active = val == self.var.get()
            self.create_text((x1 + x2) / 2.0, h / 2.0, text=dict(self._opts)[val],
                             fill=INK if active else SUB,
                             font=_font(9, True) if active else _font(9))


class Slider(tk.Canvas):
    """横向滑块，拖动时实时回调。"""

    def __init__(self, master, variable, lo=5, hi=60, bg=SURFACE,
                 width=360, height=40, step=1, command=None):
        super().__init__(master, bg=bg, width=px(width), height=px(height),
                         highlightthickness=0, bd=0, takefocus=0)
        self.var = variable
        self.lo, self.hi, self.step = lo, hi, step
        self._command = command
        self._drag = False
        # 滑块自己负责拖动，告诉自己所在的滚动区别抢手势
        self._cdm_no_scroll = True
        self.bind("<Button-1>", self._down)
        self.bind("<B1-Motion>", self._move)
        self.bind("<ButtonRelease-1>", self._up)
        variable.trace_add("write", lambda *a: self._draw())
        self._draw()

    def _val_from_x(self, x):
        w = self.winfo_width() if self.winfo_width() > 1 else px(360)
        pad = px(14)
        ratio = max(0.0, min(1.0, (x - pad) / float(max(1, w - 2 * pad))))
        val = self.lo + ratio * (self.hi - self.lo)
        val = int(round(val / float(self.step)) * self.step)
        return max(self.lo, min(self.hi, val))

    def _down(self, e):
        self._drag = True
        self._set(self._val_from_x(e.x))

    def _move(self, e):
        if self._drag:
            self._set(self._val_from_x(e.x))

    def _up(self, _e):
        self._drag = False

    def _set(self, val):
        if val != self.var.get():
            self.var.set(val)
            if self._command:
                self._command(val)

    def _draw(self):
        self.delete("all")
        w = self.winfo_width() if self.winfo_width() > 1 else px(360)
        h = int(self.cget("height"))
        pad = px(14)
        y = h / 2.0
        ratio = (float(self.var.get()) - self.lo) / float(self.hi - self.lo)
        kx = pad + (w - 2 * pad) * max(0.0, min(1.0, ratio))
        round_rect(self, pad, y - px(3), w - pad, y + px(3), px(3),
                   fill="#E1E8F3", outline="")
        round_rect(self, pad, y - px(3), kx, y + px(3), px(3),
                   fill=BRAND, outline="")
        self.create_oval(kx - px(10), y - px(10), kx + px(10), y + px(10),
                         fill="#FFFFFF", outline=BRAND, width=max(2, px(2)))


# ---------------------------------------------------------------- 触摸滚动
# 内容控件整个盖在 canvas 上面，只给 canvas 绑事件在真实界面上永远收不到
# （点到的都是 Label / Frame 这些子控件）。所以手势统一在窗口（toplevel）
# 上跟踪，再按坐标分派给指针下面的那个 ScrollArea。控件用
# scroll_gesture_active() 区分「这一下是滑动」还是「点一下」，滑动时不再
# 触发开关/按钮，避免翻页时误改设置。
_SCROLLING = {"active": False}


def scroll_gesture_active():
    """当前是否正在用拖动滚动页面（供可点控件在释放时判断）。"""
    return bool(_SCROLLING["active"])


def _scroll_areas(ev):
    try:
        top = ev.widget.winfo_toplevel()
    except Exception:
        return ()
    return tuple(getattr(top, "_cdm_scroll_areas", ()) or ())


def _area_at(ev):
    for area in reversed(_scroll_areas(ev)):
        try:
            if area.contains_pointer(ev):
                return area
        except Exception:
            continue
    return None


def _on_wheel(ev):
    area = _area_at(ev)
    if area is not None:
        area.handle_wheel(ev)


def _on_press(ev):
    area = _area_at(ev)
    if area is not None:
        area.handle_press(ev)


def _on_motion(ev):
    for area in reversed(_scroll_areas(ev)):
        if area.gesture_origin is not None:
            area.handle_motion(ev)
            return


def _on_release(ev):
    for area in reversed(_scroll_areas(ev)):
        if area.gesture_origin is not None:
            area.handle_release(ev)
            return


class ScrollArea(tk.Frame):
    """可触控滚动的区域：鼠标滚轮 + 按住拖动（覆盖到内部所有控件）。"""

    #: 手指/鼠标移动超过这个距离才算「滑动」，否则仍按点击处理
    DRAG_SLOP = 8

    def __init__(self, master, bg=BG):
        super().__init__(master, bg=bg)
        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0, bd=0,
                                takefocus=0)
        self.canvas.pack(fill="both", expand=True)
        self.body = tk.Frame(self.canvas, bg=bg)
        self._win = self.canvas.create_window((0, 0), window=self.body,
                                              anchor="nw")
        self.body.bind("<Configure>", self._on_body)
        self.canvas.bind("<Configure>", self._on_canvas)
        self.gesture_origin = None      # (x_root, y_root, canvasy)
        self._scrolling = False
        self._wheel_acc = 0.0
        self._top = 0
        self._max = 0
        self._thumb = self.canvas.create_rectangle(0, 0, 0, 0,
                                                   fill="#C9D6E8", outline="")
        self.canvas.tag_raise(self._thumb)
        self._bind_window()

    # -------------------------------------------------- 窗口级手势分派
    def _bind_window(self):
        top = self.winfo_toplevel()
        areas = getattr(top, "_cdm_scroll_areas", None)
        if areas is None:
            areas = []
            top._cdm_scroll_areas = areas
        if self not in areas:
            areas.append(self)
        if not getattr(top, "_cdm_scroll_bound", False):
            top._cdm_scroll_bound = True
            top.bind("<MouseWheel>", _on_wheel, add="+")
            top.bind("<Button-1>", _on_press, add="+")
            top.bind("<B1-Motion>", _on_motion, add="+")
            top.bind("<ButtonRelease-1>", _on_release, add="+")

    def contains_pointer(self, ev):
        try:
            if not self.winfo_ismapped():
                return False
            x, y = ev.x_root, ev.y_root
            x0, y0 = self.winfo_rootx(), self.winfo_rooty()
            return (x0 <= x < x0 + self.winfo_width()
                    and y0 <= y < y0 + self.winfo_height())
        except Exception:
            return False

    # -------------------------------------------------- 滚动实现
    def _on_body(self, _e=None):
        self.canvas.configure(scrollregion=(0, 0,
                                            self.body.winfo_reqwidth(),
                                            self.body.winfo_reqheight()))
        self._max = max(0, self.body.winfo_reqheight()
                        - self.canvas.winfo_height())
        self._update_thumb()

    def _on_canvas(self, e):
        self.canvas.itemconfigure(self._win, width=e.width)
        self._on_body()

    def handle_wheel(self, ev):
        try:
            delta = float(ev.delta)
        except Exception:
            return
        # 触控板一次只有几十，先攒够一格再滚，滚轮则一格 = 3 行
        self._wheel_acc += (-delta / 120.0) * 3.0
        step = int(self._wheel_acc)
        if not step:
            return
        self._wheel_acc -= step
        self.canvas.yview_scroll(step, "units")
        self._update_thumb()

    def handle_press(self, ev):
        if getattr(ev.widget, "_cdm_no_scroll", False):
            return
        # 自带拖动语义的输入控件交给它们自己处理（选文字、选行）
        if isinstance(ev.widget, (tk.Entry, tk.Text, tk.Spinbox, tk.Listbox)):
            return
        self.gesture_origin = (ev.x_root, ev.y_root,
                               self.canvas.canvasy(0))
        self._scrolling = False
        _SCROLLING["active"] = False

    def handle_motion(self, ev):
        if self.gesture_origin is None:
            return
        x0, y0, top = self.gesture_origin
        dx = ev.x_root - x0
        dy = ev.y_root - y0
        if not self._scrolling:
            if abs(dy) < px(self.DRAG_SLOP) or abs(dy) <= abs(dx):
                return
            self._scrolling = True
            _SCROLLING["active"] = True
            try:
                self.canvas.configure(cursor="fleur")
            except Exception:
                pass
        # yview_moveto 的比例是相对整个内容高度，不是相对可滚动的余量，
        # 所以这里用内容高度做分母，再按余量夹住，拖多少就走多少
        content = float(max(1, self.body.winfo_reqheight()))
        max_off = max(0.0, content - self.canvas.winfo_height())
        if max_off <= 0:
            return
        y = max(0.0, min(max_off, top - dy))
        self.canvas.yview_moveto(y / content)
        self._update_thumb()

    def handle_release(self, _ev=None):
        self.gesture_origin = None
        self._scrolling = False
        _SCROLLING["active"] = False
        try:
            self.canvas.configure(cursor="")
        except Exception:
            pass

    def _update_thumb(self):
        try:
            h = self.canvas.winfo_height()
            total = max(1, self.body.winfo_reqheight())
            if total <= h + 2:
                self.canvas.itemconfigure(self._thumb, state="hidden")
                return
            first, last = self.canvas.yview()
            y1 = int(first * h) + 3
            y2 = max(y1 + 16, int(last * h) - 3)
            x2 = self.canvas.winfo_width() - 3
            self.canvas.coords(self._thumb, x2 - 4, y1, x2, y2)
            self.canvas.itemconfigure(self._thumb, state="normal")
            self.canvas.tag_raise(self._thumb)
        except Exception:
            pass

    def to_top(self):
        self.canvas.yview_moveto(0)
        self._update_thumb()


class PageStack(tk.Frame):
    """页面容器：切换时做一次 180 ms 的横向滑动 + 淡入。"""

    def __init__(self, master, bg=BG):
        super().__init__(master, bg=bg)
        self._pages = []
        self._index = 0
        self._anim = None

    def add(self, page):
        self._pages.append(page)
        page.place_forget()

    def show(self, index, animate=True):
        if not self._pages:
            return
        if self.winfo_width() <= 1:
            self.after_idle(lambda: self.show(index, animate=animate))
            return
        index = max(0, min(len(self._pages) - 1, index))
        if index == self._index and self._pages and \
                self._pages[index].winfo_ismapped():
            return
        old = self._pages[self._index] if self._pages else None
        new = self._pages[index]
        w = self.winfo_width() or 1
        h = self.winfo_height() or 1
        if not animate or old is None:
            if old is not None:
                old.place_forget()
            new.place(x=0, y=0, width=w, height=h)
            self._index = index
            return
        direction = 1 if index > self._index else -1
        new.place(x=direction * w, y=0, width=w, height=h)
        self._index = index
        step = [0]
        frames = 11

        def tick():
            step[0] += 1
            t = 1 - (1 - step[0] / float(frames)) ** 3
            new.place(x=int(direction * w * (1 - t)), y=0, width=w, height=h)
            old.place(x=int(-direction * w * t * 0.55), y=0, width=w, height=h)
            if step[0] < frames:
                self._anim = self.after(16, tick)
            else:
                self._anim = None
                old.place_forget()

        self._anim = self.after(16, tick)


class NavItem(tk.Canvas):
    """左侧导航项：小图标 + 文字，选中时高亮。"""

    def __init__(self, master, text, command, bg=SURFACE, icon="dot"):
        super().__init__(master, bg=bg, width=px(168), height=px(46),
                         highlightthickness=0, bd=0, takefocus=0)
        self._text = text
        self._icon = icon
        self._cmd = command
        self._active = False
        self._hover = False
        self.bind("<Enter>", lambda e: self._set_hover(True))
        self.bind("<Leave>", lambda e: self._set_hover(False))
        self.bind("<Button-1>", lambda e: self._on_press())
        self.bind("<ButtonRelease-1>", lambda e: self._on_release())
        self._pressed = False
        self._draw()

    def _on_press(self):
        self._pressed = True

    def _on_release(self):
        if not self._pressed:
            return
        self._pressed = False
        if scroll_gesture_active():
            return
        self._cmd()

    def set_active(self, flag):
        self._active = bool(flag)
        self._draw()

    def _set_hover(self, flag):
        self._hover = flag
        self._draw()

    def _draw(self):
        self.delete("all")
        w, h = int(self.cget("width")), int(self.cget("height"))
        if self._active:
            round_rect(self, px(6), px(4), w - px(6), h - px(4), px(12),
                       fill="#EDF3FE", outline="")
            self.create_rectangle(px(6), px(12), px(9), h - px(12),
                                  fill=BRAND, outline="")
        elif self._hover:
            round_rect(self, px(6), px(4), w - px(6), h - px(4), px(12),
                       fill=SOFT, outline="")
        col = BRAND if self._active else (INK if self._hover else SUB)
        cx, cy = px(26), h / 2.0
        if self._icon == "grid":
            for dx in (-4, 4):
                for dy in (-4, 4):
                    self.create_rectangle(cx + px(dx) - px(3), cy + px(dy) - px(3),
                                          cx + px(dx) + px(3), cy + px(dy) + px(3),
                                          outline=col, width=max(1, px(1)))
        elif self._icon == "bell":
            self.create_arc(cx - px(6), cy - px(7), cx + px(6), cy + px(5),
                            start=0, extent=180, style="arc", outline=col,
                            width=max(2, px(2)))
            self.create_line(cx - px(6), cy + px(1), cx - px(6), cy + px(4),
                             cx + px(6), cy + px(4), cx + px(6), cy + px(1),
                             fill=col, width=max(2, px(2)))
        elif self._icon == "folder":
            self.create_line(cx - px(7), cy - px(4), cx - px(1), cy - px(4),
                             fill=col, width=max(2, px(2)))
            self.create_rectangle(cx - px(7), cy - px(3), cx + px(7), cy + px(5),
                                  outline=col, width=max(2, px(1)))
        elif self._icon == "refresh":
            self.create_arc(cx - px(6), cy - px(6), cx + px(6), cy + px(6),
                            start=40, extent=280, style="arc", outline=col,
                            width=max(2, px(2)))
        else:
            self.create_oval(cx - px(3), cy - px(3), cx + px(3), cy + px(3),
                             fill=col, outline="")
        self.create_text(px(44), h / 2.0, text=self._text, anchor="w",
                         fill=col, font=_font(10, self._active))


def divider(parent, pad=0):
    f = tk.Frame(parent, bg=LINE, height=1)
    f.pack(fill="x", padx=pad)
    return f
