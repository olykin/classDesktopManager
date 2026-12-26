# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""应用控制器：把监视、识别、气泡提醒、托盘和 tkinter 界面串起来。

线程约定
--------
* 主线程            —— tkinter（Tk 只能住在主线程）
* ``UiThread``      —— Win32 消息线程，托盘图标与气泡窗口都归它
* ``DesktopWatcher``—— 轮询桌面目录
* 若干 worker       —— 文件移动、U 盘扫描等耗时操作
"""
from __future__ import annotations

import os
import queue
import sys
import threading
import time
import traceback

from . import config, fsmove, lesson, paths, update, usbscan, winapi
from .desktopwatch import DesktopWatcher
from .tray import TrayIcon
from .uithread import UiThread

CORNERS = {"br": "右下角", "bl": "左下角", "tr": "右上角", "tl": "左上角"}

_LOG_LOCK = threading.Lock()
EXIT_MOVE_TIMEOUT = 10.0   # 退出/更新前等待当前移动完成的最长秒数；超时则提示并继续运行


class _SourceGone(Exception):
    """待归档的源文件在开始处理前就已经不存在。"""


def _log(msg):
    try:
        line = "[%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
        with _LOG_LOCK:
            with open(paths.log_path(), "a", encoding="utf-8") as f:
                f.write(line)
    except Exception:
        pass
    try:
        print(msg)
    except Exception:
        pass


class App:
    def __init__(self, root, cfg):
        self.root = root
        self.cfg = cfg
        self.desktop = cfg.get("desktop_path") or winapi.get_desktop_path()
        cfg["desktop_path"] = self.desktop

        self.ui_thread = None
        self.tray = None
        self.bubbles = None
        self.watcher = None
        self.dl_watcher = None
        self.downloads = ""

        self.main_window = None
        self.settings_window = None
        self.picker_window = None

        self._ui_q = queue.Queue()
        self._detect_q = queue.Queue()
        self._workers = []
        self._closing = False
        self._last_alert = 0.0
        self._recent = {}          # path -> 提醒时间，避免重复打扰
        self._char_rot = 0         # 多立绘形象的轮换计数
        self._update_info = None   # 最近一次查到的新版本
        self._update_busy = False
        self._last_clean = 0.0     # 上次自动清理时间
        self._ci_auto_day = ""     # ClassIsland 自动归档已触发的日期
        # 归档并发控制：正在归档的源文件登记表 + 条件变量（退出前等待归档安全结束）
        self._archive_cond = threading.Condition(threading.RLock())
        self._archiving = {}       # normcase(源路径) -> {"event": Event}
        self._pump_stopped = False # UI 泵是否因进入退出流程而停止自续

    # =============================================================== 启动
    def start(self):
        _log("启动：桌面目录 = %s" % self.desktop)
        try:
            self._cleanup_stale_parts()
        except Exception as e:  # noqa: BLE001
            _log("清理遗留临时文件失败：%r" % (e,))
        self._start_ui_thread()
        self._start_watcher()
        self._sync_downloads_watcher()
        self._start_detect_worker()
        self._sync_autostart()
        self.root.after(120, self._pump_ui)
        self.root.after(4000, lambda: self.check_updates(False))
        self.root.after(12000, self._periodic_tick)

    def _start_ui_thread(self):
        def setup(thread):
            tray = TrayIcon(paths.asset_path("app.ico"),
                            "classDesktopManager", on_command=self._on_tray_command)
            tray.create()
            tray.set_paused(bool(self.cfg.get("paused")))
            self.tray = tray
            # 气泡管理器（连同 Pillow 渲染库）改成第一次要弹气泡时再创建，
            # 托盘常驻、从不弹气泡时就不用白白占着这几 MB 内存。
            return {"tray": tray}

        def on_error(exc):
            _log("UI 线程异常：%r" % (exc,))
            _log(traceback.format_exc())

        self.ui_thread = UiThread(setup=setup, on_error=on_error)
        self.ui_thread.start()
        self.ui_thread.ready.wait(5.0)

    def _start_watcher(self):
        self.watcher = DesktopWatcher(
            self.desktop,
            interval=float(self.cfg.get("watch_interval") or 1.0),
            on_new_file=self._on_new_file,
            on_error=lambda e: _log("监视出错：%r" % (e,)))
        self.watcher.set_paused(bool(self.cfg.get("paused")))
        self.watcher.start()

    # ------------------------------------------------------- 下载文件夹
    def downloads_enabled(self):
        return bool(self.cfg.get("watch_downloads"))

    def resolve_downloads_path(self):
        """定位下载目录。

        设置里手动指定了目录就优先用它；否则交给 Windows 已知文件夹接口，
        这样老师把下载位置改到别的盘也能找到。
        """
        custom = str(self.cfg.get("downloads_path") or "").strip()
        if custom:
            if os.path.isdir(custom):
                return custom
            _log("设置的下载目录不可用：%s" % custom)
        try:
            path = winapi.get_downloads_path()
        except Exception:
            path = ""
        if path and os.path.isdir(path):
            return path
        return ""

    def _sync_downloads_watcher(self):
        """按配置启动 / 停止 / 更新下载文件夹监视。返回实际监视的目录。"""
        if not self.downloads_enabled():
            if self.dl_watcher:
                self.dl_watcher.stop()
                self.dl_watcher = None
            self.downloads = ""
            return ""
        path = self.resolve_downloads_path()
        self.downloads = path
        if not path:
            _log("找不到下载文件夹，已跳过监视")
            if self.dl_watcher:
                self.dl_watcher.stop()
                self.dl_watcher = None
            return ""
        if self.dl_watcher and self.dl_watcher.desktop_path == path:
            self.dl_watcher.set_paused(bool(self.cfg.get("paused")))
            self.dl_watcher.set_interval(float(self.cfg.get("watch_interval") or 1.0))
            return path
        if self.dl_watcher:
            self.dl_watcher.stop()
        self.dl_watcher = DesktopWatcher(
            path,
            interval=float(self.cfg.get("watch_interval") or 1.0),
            on_new_file=lambda p, s, m: self._on_new_file(p, s, m, "下载"),
            on_error=lambda e: _log("监视下载文件夹出错：%r" % (e,)))
        self.dl_watcher.set_paused(bool(self.cfg.get("paused")))
        self.dl_watcher.start()
        _log("启动：同时监视下载文件夹 = %s" % path)
        return path

    def _start_detect_worker(self):
        t = threading.Thread(target=self._detect_loop, name="dsr-detect",
                             daemon=True)
        t.start()
        self._workers.append(t)

    def _sync_autostart(self):
        """让注册表状态与配置一致。"""
        want = bool(self.cfg.get("autostart"))
        cur = winapi.get_autostart_command()
        if want and not cur:
            ok, err = winapi.set_autostart(True)
            if not ok:
                _log("设置开机自启动失败：%s" % err)
        elif not want and cur:
            winapi.set_autostart(False)

    # =============================================================== 关闭
    def _resume_after_exit_abort(self):
        """退出/更新等待超时后恢复：重新接单，并确保 UI 泵继续运行。"""
        with self._archive_cond:
            self._closing = False
        if getattr(self, "_pump_stopped", False) and self.root is not None:
            self._pump_stopped = False
            try:
                self.root.after(120, self._pump_ui)
            except Exception:
                pass

    def _show_exit_busy(self, for_update=False):
        if for_update:
            title = "还有文件正在移动，暂时不能更新"
            hint = "没有打断它；等这次移动完成后再点「立即重启并更新」就好"
        else:
            title = "还有文件正在移动，先不退出"
            hint = "没有打断它；等这次移动完成后再退出就好"
        self._show({
            "title": title,
            "body": ["正在安全地复制、校验并移动文件。",
                     "现在退出或更新可能会中断这次移动。"],
            "hint": hint,
            "buttons": [{"id": "dismiss", "text": "知道了", "kind": "primary"}],
            "accent": "#B7791F",
        }, duration=12)

    def _prepare_exit(self, timeout):
        """停止接新归档任务并等待正在进行的移动结束；超时返回 False（保持运行）。"""
        with self._archive_cond:
            self._closing = True
        if self._wait_archives_done(timeout):
            return True
        self._resume_after_exit_abort()
        return False

    def _exit_now(self):
        """真正结束进程（调用前必须已通过 _prepare_exit 且已停止接单）。"""
        _log("退出")
        try:
            if self.watcher:
                self.watcher.stop()
            if self.dl_watcher:
                self.dl_watcher.stop()
        except Exception:
            pass
        try:
            if self.ui_thread and self.ui_thread.ready.is_set():
                if self.bubbles is not None:
                    self.ui_thread.call(lambda: self.bubbles.close_all(), 2.0)
                self.ui_thread.call(lambda: self.tray.destroy(), 2.0)
                self.ui_thread.stop(2.0)
        except Exception:
            pass
        try:
            self.root.quit()
            self.root.destroy()
        except Exception:
            pass
        os._exit(0)

    def shutdown(self, timeout=None):
        """安全退出：拒绝新归档任务，等当前移动结束；超时则提示并继续运行。"""
        if self._closing:
            return False
        timeout = EXIT_MOVE_TIMEOUT if timeout is None else timeout
        if not self._prepare_exit(timeout):
            _log("退出等待超时：仍有文件正在移动，取消退出并提示")
            self._show_exit_busy(for_update=False)
            return False
        self._exit_now()
        return True

    # ============================================================ 线程桥
    def _ui(self, fn):
        """把 fn 丢到 tkinter 主线程执行。"""
        self._ui_q.put(fn)

    def _pump_ui(self):
        while True:
            try:
                fn = self._ui_q.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception:
                _log(traceback.format_exc())
        if not self._closing:
            self.root.after(120, self._pump_ui)
        else:
            self._pump_stopped = True

    def _spawn(self, fn, *a, **kw):
        t = threading.Thread(target=self._guard, args=(fn, a, kw), daemon=True)
        t.start()
        return t

    def _guard(self, fn, a, kw):
        try:
            fn(*a, **kw)
        except Exception:
            _log(traceback.format_exc())

    # ============================================================ 归档协调
    def _cleanup_stale_parts(self):
        """启动时清理归档目录里残留的 .cdmpart 临时分片。

        单实例保护下，启动时本进程还没有任何写入者，上次异常退出留下的分片
        无论多新都是残留，一律清掉（本进程正在写的活动分片由 fsmove 自己保护）。
        """
        root = self.subject_root()
        dirs = [root]
        for entry in (self.cfg.get("subjects") or []):
            name = entry.get("name") if isinstance(entry, dict) else entry
            if name:
                dirs.append(os.path.join(root, str(name)))
        removed = fsmove.cleanup_stale_parts(dirs, min_age=0.0, log=_log)
        if removed:
            _log("启动清理：删除 %d 个遗留临时文件" % removed)
        return removed

    def _claim_source(self, src):
        """登记「该源文件正在归档」。返回 (登记项, 归一化键)；已有人在处理则登记项为 None。"""
        key = os.path.normcase(os.path.abspath(src))
        with self._archive_cond:
            if self._closing or key in self._archiving:
                return None, key
            entry = {"event": threading.Event()}
            self._archiving[key] = entry
            return entry, key

    def _release_source(self, key, entry):
        with self._archive_cond:
            if self._archiving.get(key) is entry:
                self._archiving.pop(key, None)
            entry["event"].set()
            self._archive_cond.notify_all()

    def _is_archiving(self, src):
        key = os.path.normcase(os.path.abspath(src))
        with self._archive_cond:
            return key in self._archiving

    def _wait_archives_done(self, timeout=10.0):
        """等待所有正在进行的归档结束；超时返回 False。"""
        deadline = time.time() + float(timeout)
        with self._archive_cond:
            while self._archiving:
                remaining = deadline - time.time()
                if remaining <= 0:
                    return False
                self._archive_cond.wait(min(remaining, 0.2))
        return True

    def _acknowledge_source(self, src):
        """告知来源目录的监视器：这个文件已经归档处理过，只影响这一个文件。"""
        name = os.path.basename(src)
        src_dir = os.path.dirname(os.path.abspath(src))
        for w in (self.watcher, self.dl_watcher):
            if not w:
                continue
            try:
                w_dir = os.path.abspath(w.desktop_path or "")
                if os.path.normcase(src_dir) == os.path.normcase(w_dir):
                    w.acknowledge(name)
            except Exception as e:  # noqa: BLE001
                _log("登记已处理文件失败：%r" % (e,))

    def _archive_one(self, src, subject):
        """无界面副作用的安全归档入口（供单文件 / 批量 / 手动检测共用）。

        返回 (ok, target, error, gone)：gone=True 表示源文件一开始就不存在。
        这里不加锁登记；调用方必须先用 :meth:`_claim_source` 认领该源文件。
        """
        src = os.path.abspath(src)
        if not os.path.lexists(src):
            return False, None, _SourceGone(os.path.basename(src)), True
        try:
            dst_dir = os.path.join(self.subject_root(), subject)
            target = fsmove.archive_to(src, dst_dir, os.path.basename(src), log=_log)
        except Exception as e:  # noqa: BLE001
            gone = isinstance(e, fsmove.MoveError) and getattr(e, "kind", "") == "missing"
            _log("归档失败：%s -> %s：%r" % (src, subject, e))
            return False, None, e, gone
        try:
            # 历史里记录真正发布后的完整路径 + 大小 + mtime；自动清理只认这三个指纹
            # 全部吻合的文件，避免把同名但并非归档产物的原有文件删掉。
            st = os.stat(target)
            config.append_history(os.path.basename(target), subject,
                                  target=os.path.abspath(target),
                                  size=st.st_size, mtime=st.st_mtime)
        except Exception as e:  # noqa: BLE001
            _log("写归档历史失败（文件已归档成功）：%r" % (e,))
        _log("已移动：%s -> %s" % (src, target))
        self._acknowledge_source(src)
        return True, target, None, False

    # ============================================================ 托盘命令
    def _on_tray_command(self, cmd):
        if cmd == winapi.IDM_SHOW:
            self._ui(self.open_main)
        elif cmd == winapi.IDM_SETTINGS:
            self._ui(self.open_settings)
        elif cmd == winapi.IDM_EXIT:
            self._ui(self.shutdown)
        elif cmd == winapi.IDM_OPEN_DESKTOP:
            self.open_desktop()
        elif cmd == winapi.IDM_CHECK:
            self._spawn(self.archive_now)
        elif cmd == winapi.IDM_PAUSE:
            self._ui(self.toggle_pause)

    # ============================================================ 状态切换
    def set_paused(self, paused):
        self.cfg["paused"] = bool(paused)
        config.save(self.cfg)
        if self.watcher:
            self.watcher.set_paused(paused)
        if self.dl_watcher:
            self.dl_watcher.set_paused(paused)
        if self.tray:
            self.ui_thread.post(lambda: self.tray.set_paused(paused))
        self.refresh_main()

    def toggle_pause(self):
        self.set_paused(not self.cfg.get("paused"))

    def open_desktop(self):
        try:
            os.startfile(self.desktop)          # noqa: S606
        except Exception as e:  # noqa: BLE001
            _log("打开桌面失败：%r" % (e,))

    def open_downloads(self):
        p = self.downloads or self.resolve_downloads_path()
        if not p:
            self.open_desktop()
            return
        try:
            os.startfile(p)                     # noqa: S606
        except Exception as e:  # noqa: BLE001
            _log("打开下载文件夹失败：%r" % (e,))

    def subject_root(self):
        """科目文件夹所在的根目录（设置里自定义的位置，没设置时就是桌面）。"""
        return config.subject_root(self.cfg)

    def open_subject_folder(self, subject):
        d = os.path.join(self.subject_root(), subject)
        try:
            os.makedirs(d, exist_ok=True)
            os.startfile(d)                     # noqa: S606
        except Exception as e:  # noqa: BLE001
            _log("打开科目文件夹失败：%r" % (e,))

    def open_subjects_root(self):
        """打开科目文件夹所在的根目录（自定义位置或桌面）。"""
        d = self.subject_root()
        try:
            os.makedirs(d, exist_ok=True)
            os.startfile(d)                     # noqa: S606
        except Exception as e:  # noqa: BLE001
            _log("打开科目文件夹位置失败：%r" % (e,))

    # ============================================================ 主界面
    def open_main(self):
        from .ui_main import MainWindow
        if self.main_window and self.main_window.alive():
            self.main_window.show()
            return
        self.main_window = MainWindow(self)
        self.main_window.show()

    def open_settings(self):
        from .ui_settings import SettingsWindow
        if self.settings_window and self.settings_window.alive():
            self.settings_window.show()
            return
        self.settings_window = SettingsWindow(self)
        self.settings_window.show()

    def refresh_main(self):
        if self.main_window and self.main_window.alive():
            try:
                self.main_window.refresh()
            except Exception:
                pass

    def apply_config(self, new_cfg):
        """设置界面保存后调用。"""
        old_desktop = self.desktop
        old_interval = self.watcher.interval if self.watcher else 1.0
        self.cfg.update(new_cfg)
        config.save(self.cfg)
        self.desktop = self.cfg.get("desktop_path") or winapi.get_desktop_path()
        if self.watcher:
            self.watcher.set_paused(bool(self.cfg.get("paused")))
            if abs(float(self.cfg.get("watch_interval") or 1.0) - old_interval) > 1e-6:
                self.watcher.set_interval(float(self.cfg["watch_interval"]))
            if self.desktop != old_desktop:
                self.watcher.set_desktop(self.desktop)
            if self.dl_watcher:
                self.dl_watcher.set_interval(float(self.cfg.get("watch_interval") or 1.0))
        self._sync_downloads_watcher()
        self._sync_autostart()
        if self.tray:
            self.ui_thread.post(
                lambda: self.tray.set_paused(bool(self.cfg.get("paused"))))
        self.refresh_main()

    # ============================================================ 自动清理
    @staticmethod
    def _cleanup_fingerprint_matches(rec, path):
        """记录里的 size / mtime 是否与磁盘上的文件完全吻合（篡改/替换/更新过都不吻合）。"""
        try:
            size = int(rec.get("size"))
            mtime = float(rec.get("mtime"))
        except (TypeError, ValueError):
            return False
        try:
            st = os.stat(path)
        except OSError:
            return False
        return st.st_size == size and abs(st.st_mtime - mtime) < 1e-6

    def cleanup_history(self, force=False):
        """按保留天数回收旧归档文件，并同步清理历史。

        安全规则：
        - 只回收记录里 target + size + mtime 三者都与磁盘吻合的普通文件；
          没有 target 的旧记录、缺字段的记录、文件已被改动/替换/移走的，一概不删；
        - 所在驱动器没有可靠回收站（U 盘、网络盘等）时跳过并提示，避免永久删除；
        - 整个读-改-写过程持有历史锁，历史文件以临时文件 + os.replace 原子写回。
        返回 (已回收数, 失败数)。
        """
        days = int(self.cfg.get("auto_clean_days") or 0)
        if days <= 0:
            return 0, 0
        cutoff = time.time() - days * 86400
        result = {"removed": 0, "failed": 0, "skipped": []}

        def work(records):
            kept = []
            to_recycle = []
            for rec in records:
                if not isinstance(rec, dict):
                    kept.append(rec)              # 异常记录原样保留，不动
                    continue
                try:
                    ts = float(rec.get("ts"))
                except (TypeError, ValueError):
                    kept.append(rec)              # 老记录没有时间，保留
                    continue
                if ts >= cutoff:
                    kept.append(rec)
                    continue
                target = rec.get("target")
                if not target or "size" not in rec or "mtime" not in rec:
                    kept.append(rec)              # 没有 target 的旧记录：一律不删
                    continue
                path = str(target)
                try:
                    if not os.path.isabs(path) or os.path.islink(path) or not os.path.isfile(path):
                        # 归档产物已经不在了（被手动移走/删除），没有可回收的文件
                        _log("自动清理：记录指向的文件不存在，仅清理历史：%s" % path)
                        continue
                except OSError:
                    kept.append(rec)
                    continue
                if not self._cleanup_fingerprint_matches(rec, path):
                    _log("自动清理：文件与归档记录的大小/mtime 不符，跳过不动：%s" % path)
                    kept.append(rec)
                    continue
                try:
                    recyclable = winapi.can_recycle(path)
                except Exception:  # noqa: BLE001
                    recyclable = False
                if not recyclable:
                    result["skipped"].append(path)
                    kept.append(rec)              # 跳过：保留记录，下次仍可处理
                    _log("自动清理：跳过（所在磁盘可能没有回收站，删除会变成永久删除）：%s" % path)
                    continue
                to_recycle.append((rec, path))
            if to_recycle:
                try:
                    winapi.recycle([p for _, p in to_recycle])
                except Exception as e:  # noqa: BLE001
                    _log("自动清理：调用回收站失败：%r" % (e,))
                for rec, path in to_recycle:
                    try:
                        exists = os.path.exists(path)
                    except OSError:
                        exists = True
                    if exists:
                        result["failed"] += 1
                        kept.append(rec)          # 没删成功，记录保留，下次再试
                    else:
                        result["removed"] += 1
            records[:] = kept

        try:
            config.transaction_history(work)
        except Exception as e:  # noqa: BLE001
            _log("自动清理：写回历史失败：%r" % (e,))
            return 0, 0
        removed, failed, skipped = result["removed"], result["failed"], result["skipped"]
        self._last_cleanup = {"removed": removed, "failed": failed,
                              "skipped": list(skipped), "days": days}
        if failed:
            _log("自动清理：%d 个文件没能删除" % failed)
        if skipped:
            _log("自动清理：跳过 %d 个文件（可能没有回收站）" % len(skipped))
            self._show_cleanup_skipped_bubble(skipped)
        if removed or skipped:
            _log("自动清理：回收 %d 个超过 %d 天的归档文件，跳过 %d 个"
                 % (removed, days, len(skipped)))
            winapi.empty_working_set()
        return removed, failed

    def _show_cleanup_skipped_bubble(self, skipped):
        names = [os.path.basename(p) for p in skipped[:3]]
        body = ["这 %d 个旧归档在 U 盘、网络盘等位置：" % len(skipped)]
        body.extend("《%s》" % config.short_name(n, 30) for n in names)
        if len(skipped) > len(names):
            body.append("……等共 %d 个" % len(skipped))
        body.append("这些位置可能没有回收站，删除会变成永久删除，")
        body.append("所以这次没有动它们，文件都还在。")
        self._show({
            "title": "自动清理跳过了 %d 个旧文件" % len(skipped),
            "body": body,
            "hint": "想清理的话，请先手动把它们移到本机磁盘或自行处理",
            "buttons": [{"id": "dismiss", "text": "知道了", "kind": "primary"}],
            "accent": "#B7791F",
        }, duration=20)

    def _periodic_tick(self):
        """低频巡检：自动清理 + ClassIsland 定时一键归档。"""
        if self._closing:
            return
        try:
            now = time.time()
            if now - self._last_clean > 1800:
                self._last_clean = now
                if int(self.cfg.get("auto_clean_days") or 0) > 0:
                    self._spawn(self.cleanup_history)
            if self.cfg.get("classisland_enabled"):
                st = lesson.plugin_settings()
                hhmm = st.get("auto_time") or ""
                today = time.strftime("%Y-%m-%d")
                if hhmm and time.strftime("%H:%M") == hhmm \
                        and self._ci_auto_day != today:
                    self._ci_auto_day = today
                    _log("ClassIsland 定时触发一键归档：%s" % hhmm)
                    self._spawn(self.archive_now)
        except Exception as e:  # noqa: BLE001
            _log("巡检异常：%r" % (e,))
        finally:
            try:
                self.root.after(20000, self._periodic_tick)
            except Exception:
                pass

    # ============================================================ 内置更新
    def open_url(self, url):
        try:
            os.startfile(url)                   # noqa: S606
        except Exception as e:  # noqa: BLE001
            _log("打开链接失败：%r" % (e,))

    def check_updates(self, manual=True):
        """检查新版本。manual=False 时遵守「不再提醒」设置。"""
        if self._closing or self._update_busy:
            return
        if not manual and not self.cfg.get("update_notify", True):
            return
        self._update_busy = True

        def work():
            source = self.cfg.get("update_source", "github")
            try:
                info = update.fetch_latest(source=source)
            except Exception:  # noqa: BLE001
                info = None
            # 同时看看 ClassIsland 联动插件有没有新版本
            try:
                plugin = update.fetch_latest_plugin(source=source)
            except Exception:  # noqa: BLE001
                plugin = None
            try:
                installed = lesson.installed_plugin_version()
            except Exception:  # noqa: BLE001
                installed = ""
            plugin_new = bool(
                plugin and installed
                and update.is_newer_plugin(plugin["version"], installed))
            self._update_busy = False
            cur = paths.APP_VERSION
            if info and update.is_newer(info["version"], cur):
                self._update_info = info
                self._ui(lambda: self._show_update_bubble(
                    info, plugin if plugin_new else None, installed))
            elif plugin_new:
                self._ui(lambda: self._show_plugin_update(plugin, installed))
            elif manual:
                self._ui(lambda: self._show_no_update(bool(info)))
            # 查更新时的 JSON / 字符串缓冲用完就还给系统
            winapi.empty_working_set()

        threading.Thread(target=work, daemon=True).start()

    def _show_no_update(self, ok):
        if ok:
            self._show({
                "title": "已经是最新版本啦",
                "body": ["当前版本 v%s" % paths.APP_VERSION],
                "hint": "有新版本时我会第一时间提醒您",
                "buttons": [{"id": "dismiss", "text": "好的", "kind": "primary"}],
                "accent": "#2F855A",
            }, duration=8)
        else:
            self._show({
                "title": "暂时检查不到更新",
                "body": ["网络好像不太通顺……"],
                "hint": "过一会儿再试试，或到软件仓库的 Releases 页面看看",
                "buttons": [
                    {"id": "page", "text": "打开下载页", "kind": "primary"},
                    {"id": "dismiss", "text": "知道了", "kind": "ghost"},
                ],
                "accent": "#B7791F",
            }, duration=10, on_action=lambda aid, win: (
                win.begin_close(), self.open_url(update.RELEASE_PAGE))
                if aid == "page" else None)

    def _show_plugin_update(self, info, installed):
        """提醒用户更新 ClassIsland 联动插件：点「去更新」打开最新 Release 页面。"""
        latest = str(info.get("version") or "").strip().lstrip("vV")
        page = info.get("page") or update.plugin_page(latest)
        spec = {
            "title": "联动插件有新版本 v%s" % latest,
            "body": ["已安装插件 v%s" % (installed.lstrip("vV") or "未知"),
                     "最新插件 v%s" % latest],
            "hint": "插件更新不会影响已归档的文件，点「去更新」打开最新下载页",
            "buttons": [
                {"id": "update", "text": "去更新", "kind": "primary"},
                {"id": "later", "text": "以后再说", "kind": "ghost"},
            ],
            "accent": "#2F855A",
        }

        def action(aid, win):
            if aid == "update":
                win.begin_close()
                self.open_url(page)
            elif aid == "later":
                win.begin_close()

        self._show(spec, duration=self._archive_duration(20), on_action=action)

    def _show_update_bubble(self, info, plugin=None, installed=""):
        notes = [ln.strip() for ln in (info.get("notes") or "").splitlines()
                 if ln.strip()]
        bullet = ""
        for ln in notes:
            if ln.startswith("#"):
                continue
            bullet = ln.lstrip("-*• ").strip()
            if bullet:
                break
        body = ["当前版本 v%s" % paths.APP_VERSION,
                "最新版本 v%s" % info["version"]]
        if bullet:
            body.append(config.short_name(bullet, 40))
        if plugin:
            body.append("配套插件也有新版本：v%s → v%s"
                        % (installed, plugin.get("version", "")))
        spec = {
            "title": "发现新版本 v%s" % info["version"],
            "body": body,
            "hint": "点「立即更新」会下载新版本并自动替换，不用重新安装",
            "buttons": [
                {"id": "update", "text": "立即更新", "kind": "primary"},
                {"id": "later", "text": "以后再说", "kind": "ghost"},
                {"id": "never", "text": "不再提醒", "kind": "ghost"},
            ],
            "accent": "#2B6CB0",
        }

        def action(aid, win):
            if aid == "update":
                win.begin_close()
                self._spawn(self._start_update, info)
            elif aid == "later":
                win.begin_close()
                if plugin:
                    # 软件更新先放一边的话，接着提醒插件更新
                    try:
                        self.root.after(
                            600, lambda: self._show_plugin_update(plugin, installed))
                    except Exception:
                        pass
            elif aid == "never":
                win.begin_close()
                self.cfg["update_notify"] = False
                config.save(self.cfg)
                self._show({
                    "title": "好的，不再提醒更新",
                    "body": ["以后不会主动检查新版本。"],
                    "hint": "需要时可以到设置里重新打开「自动检查更新」",
                    "buttons": [{"id": "dismiss", "text": "知道了", "kind": "primary"}],
                    "accent": "#6B7280",
                }, duration=8)
                self.refresh_main()

        self._show(spec, duration=self._archive_duration(20), on_action=action)

    def _start_update(self, info):
        if not update.can_self_update():
            self._ui(lambda: self.open_url(info.get("page") or update.RELEASE_PAGE))
            return
        self._show({
            "title": "正在下载新版本……",
            "body": ["v%s" % info["version"]],
            "hint": "下载完成后会提示您重启更新，请稍等一下",
            "buttons": [{"id": "dismiss", "text": "知道了", "kind": "ghost"}],
            "accent": "#2B6CB0",
        }, duration=6)
        dest = os.path.join(update.download_dir(),
                            "classDesktopManager-%s.exe" % info["version"])
        ok, err = update.download(info.get("asset_url") or "", dest,
                                  source=self.cfg.get("update_source", "github"))
        if not ok:
            _log("更新下载失败：%s" % err)
            self._show({
                "title": "更新下载失败",
                "body": ["%s" % config.short_name(err, 60)],
                "hint": "可以稍后再试，或到 Release 页面手动下载",
                "buttons": [
                    {"id": "page", "text": "打开下载页", "kind": "primary"},
                    {"id": "dismiss", "text": "知道了", "kind": "ghost"},
                ],
                "accent": "#C53030",
            }, duration=14, on_action=lambda aid, win: (
                win.begin_close(), self.open_url(info.get("page") or update.RELEASE_PAGE))
                if aid == "page" else None)
            return
        # 只信任用内置公钥验证过清单签名、且 SHA-256 与清单一致的安装包
        v_ok, v_reason = update.verify_downloaded_exe(dest, info.get("tag") or info.get("version") or "")
        if not v_ok:
            try:
                if os.path.exists(dest):
                    os.remove(dest)
            except OSError:
                pass
            _log("更新校验失败，已删除下载的安装包：%s" % v_reason)
            self._show({
                "title": "更新未通过安全校验",
                "body": ["%s" % config.short_name(v_reason, 60),
                         "下载的安装包已删除，没有执行它。"],
                "hint": "可以稍后再试，或到 Release 页面手动下载",
                "buttons": [
                    {"id": "page", "text": "打开下载页", "kind": "primary"},
                    {"id": "dismiss", "text": "知道了", "kind": "ghost"},
                ],
                "accent": "#C53030",
            }, duration=16, on_action=lambda aid, win: (
                win.begin_close(), self.open_url(info.get("page") or update.RELEASE_PAGE))
                if aid == "page" else None)
            return
        self._ui(lambda: self._show_update_ready(dest, info))

    def _show_update_ready(self, dest, info):
        spec = {
            "title": "更新已经下载好了",
            "body": ["版本 v%s" % info["version"],
                     "现在重启会自动替换成新版本。"],
            "hint": "重启前请保存正在编辑的文件",
            "buttons": [
                {"id": "restart", "text": "立即重启并更新", "kind": "primary"},
                {"id": "later", "text": "稍后", "kind": "ghost"},
            ],
            "accent": "#2F855A",
        }

        def action(aid, win):
            if aid == "restart":
                win.begin_close()
                self._apply_and_exit(dest)
            elif aid == "later":
                win.begin_close()

        self._show(spec, duration=self._archive_duration(30), on_action=action)

    def _apply_and_exit(self, new_exe):
        target = sys.executable if paths.is_frozen() else ""
        if not target:
            self.open_url(update.RELEASE_PAGE)
            return
        # 更新替换前同样先停止接新任务并等当前移动结束；超时则放弃本次更新、保持运行
        if not self._prepare_exit(EXIT_MOVE_TIMEOUT):
            _log("更新等待超时：仍有文件正在移动，暂不替换并提示")
            self._show_exit_busy(for_update=True)
            return
        if update.apply_update(new_exe, target):
            _log("应用更新：%s -> %s" % (new_exe, target))
            self._exit_now()
        else:
            self._resume_after_exit_abort()
            self._show({
                "title": "没能自动替换",
                "body": ["新版本已经下载到：", config.short_name(new_exe, 60)],
                "hint": "可以退出软件后手动用它覆盖旧文件",
                "buttons": [{"id": "dismiss", "text": "知道了", "kind": "primary"}],
                "accent": "#C53030",
            }, duration=16)

    # ============================================================ 新文件
    def _on_new_file(self, path, size, mtime, origin="桌面"):
        if self._closing:
            return
        now = time.time()
        with self._archive_cond:
            if now - self._recent.get(path, 0) < 30:
                return
            self._recent[path] = now
            if len(self._recent) > 200:
                for k in sorted(self._recent, key=self._recent.get)[:100]:
                    self._recent.pop(k, None)
        self._detect_q.put((path, size, mtime, origin))

    def _detect_loop(self):
        while True:
            item = self._detect_q.get()
            if item is None:
                return
            try:
                self._handle_new_file(*item)
            except Exception:
                _log(traceback.format_exc())

    def _handle_new_file(self, path, size, mtime, source="桌面"):
        if self._closing:
            return   # 正在退出/更新：不再接新任务
        if self.cfg.get("paused"):
            return
        name = os.path.basename(path)
        mode = self.cfg.get("detect_mode", "smart")

        # 快捷方式、临时文件一律不打扰
        if config.is_shortcut(name):
            _log("忽略（快捷方式）：%s" % name)
            return

        kind = config.file_kind(name)
        scoped = config.in_scope(name, self.cfg)

        src_drive = None
        if source == "桌面" and mode in ("smart", "usb"):
            found = usbscan.find_source(name, size, mtime)
            src_drive = found[0] if found else None
        from_usb = bool(src_drive)

        subject, reason = config.suggest_subject(name, self.cfg)
        kw_subject, kw_score = config.keyword_hit(name, self.cfg)

        # ClassIsland 联动：正在上的课优先于文件名推断
        lesson_subject = None
        if self.cfg.get("classisland_enabled"):
            info = lesson.current()
            if info:
                excluded = lesson.plugin_settings().get("excluded") or []
                if info["subject"] not in excluded:
                    lesson_subject = info["subject"]
                    subject = lesson_subject
                    reason = "来自 ClassIsland 当前课程"

        # 桌面已有同名/别名文件夹时优先用它（例如英语课优先归到 English）
        if subject:
            subject = config.resolve_subject_folder(self.cfg, subject)

        # 认不出科目时，是否值得开口问老师
        ask = (not subject) and scoped and bool(self.cfg.get("ask_unknown", True))

        if mode == "usb":
            if not from_usb:
                _log("忽略（非 U 盘来源）：%s" % name)
                return
        elif mode == "smart":
            if not (from_usb or subject or ask):
                _log("忽略（无明确科目特征，且「%s」不在关注类型内）：%s"
                     % (config.kind_label(kind), name))
                return
        elif mode == "off":
            return

        origin = ("U 盘 %s" % src_drive.rstrip("\\")) if from_usb else source
        if (lesson_subject and scoped
                and self.cfg.get("classisland_auto")):
            _log("自动归档：%s（来源 %s）→ %s（ClassIsland 当前课程）"
                 % (name, origin, subject))
            self._spawn(self._move_file, path, subject, origin)
            return
        if subject:
            _log("提醒：%s（来源 %s，建议 %s）" % (name, origin, subject))
            self._show_file_bubble(path, size, subject, reason, origin, kind)
        elif ask:
            _log("询问：%s（来源 %s，%s，未认出科目）"
                 % (name, origin, config.kind_label(kind)))
            self._show_ask_bubble(path, size, origin, kind)
        else:
            _log("忽略（无明确科目特征）：%s" % name)

    # ============================================================ 气泡
    def _character_path(self):
        """取当前形象的立绘；配了多张时每调一次换一张（用于气泡轮换）。"""
        cid = self.cfg.get("character") or "teacher_f"
        files = paths.character_files(cid)
        if not files:
            try:
                files = [paths.builtin_characters()[0][2]]
            except Exception:
                return None
        idx = self._char_rot % len(files)
        self._char_rot += 1
        return files[idx]

    def _play_sound(self):
        if not self.cfg.get("sound", True):
            return
        try:
            import winsound
            winsound.PlaySound("SystemAsterisk",
                               winsound.SND_ALIAS | winsound.SND_ASYNC)
        except Exception:
            pass

    def _ensure_bubbles_ui(self):
        """在 Win32 UI 线程上按需创建气泡管理器（首次调用时才导入 Pillow）。"""
        if self.bubbles is None:
            from .bubble import BubbleManager
            self.bubbles = BubbleManager(scale=winapi.dpi_scale())
        return self.bubbles

    def _show(self, spec, duration=None, on_action=None):
        corner = self.cfg.get("corner", "br")
        spec = dict(spec)
        spec.setdefault("accent", "#2F855A")
        spec["character_path"] = self._character_path()
        spec["flip"] = corner in ("bl", "tl")
        dur = float(duration if duration is not None
                    else (self.cfg.get("duration") or 14))
        self._play_sound()

        def wrapped(aid, win):
            # 气泡动作是异步走 Win32 窗口消息过来的，出错不会冒泡到屏幕，
            # 先落一行日志，方便离线排查「点了没反应」
            _log("气泡动作：%s" % aid)
            if on_action is not None:
                on_action(aid, win)

        def do():
            try:
                self._ensure_bubbles_ui().show(
                    spec, corner=corner, duration=dur,
                    on_action=wrapped if on_action else None)
            except Exception:
                _log(traceback.format_exc())

        if self.ui_thread and self.ui_thread.ready.is_set():
            self.ui_thread.post(do)
        else:
            _log("气泡未显示：UI 线程未就绪（ready=%s）"
                 % (self.ui_thread.ready.is_set() if self.ui_thread else None))

    # ---------------------------------------------------- 强制归档
    def force_archive(self):
        return bool(self.cfg.get("force_archive"))

    def _archive_spec(self, spec):
        """强制归档模式：去掉「稍后处理」，并隐藏右上角关闭键。"""
        if not self.force_archive():
            return spec
        spec = dict(spec)
        buttons = [b for b in (spec.get("buttons") or [])
                   if b.get("id") != "dismiss"]
        if not buttons:
            # 设置里把两枚按钮都关掉时，至少留一个出口，避免气泡锁死
            buttons = [{"id": "other", "text": "放置在其他文件夹",
                        "kind": "primary"}]
        spec["buttons"] = buttons
        spec["closable"] = False
        return spec

    def _archive_duration(self, duration=None):
        """强制归档时气泡不自动消失，必须由老师处理。"""
        return 0 if self.force_archive() else duration

    def _show_file_bubble(self, path, size, subject, reason, origin, kind=""):
        name = os.path.basename(path)
        body = ["《%s》" % config.short_name(name, 34),
                "大小 %s · 来自 %s" % (config.human_size(size), origin)]
        buttons = []
        exists = config.subject_exists(self.cfg, subject) if subject else False
        if subject and self.cfg.get("show_move_button", True):
            label = ("移动到「%s」" % subject) if exists else ("新建「%s」并移入" % subject)
            buttons.append({"id": "move", "text": label, "kind": "primary"})
        if self.cfg.get("show_open_button", True):
            buttons.append({"id": "other", "text": "放置在其他文件夹", "kind": "ghost"})
        buttons.append({"id": "dismiss", "text": "稍后处理", "kind": "ghost"})

        if subject:
            hint = ("建议归档到「%s」文件夹 · %s" % (subject, reason)) if reason \
                else ("建议归档到「%s」文件夹" % subject)
            title = "老师好呀，发现一个新文件"
        else:
            hint = "暂时没认出科目，可在设置里补充关键词"
            title = "老师好呀，这个文件放哪儿呢"
        body.append("")

        spec = {
            "title": title,
            "body": body,
            "hint": hint,
            "buttons": buttons,
            "accent": "#2F855A" if subject else "#B7791F",
        }

        def action(aid, win):
            if aid == "move" and subject:
                win.begin_close()
                self._spawn(self._move_file, path, subject, origin)
            elif aid == "other":
                win.begin_close()
                self._ui(lambda: self.open_picker(path, size, origin, kind))

        self._show(self._archive_spec(spec),
                   duration=self._archive_duration(), on_action=action)

    # ---------------------------------------------------- 认不出科目时询问
    def _show_ask_bubble(self, path, size, origin, kind):
        """认不出科目：问老师这个文件该放进哪个文件夹。"""
        name = os.path.basename(path)
        body = ["《%s》" % config.short_name(name, 34),
                "大小 %s · 来自 %s · %s"
                % (config.human_size(size), origin, config.kind_label(kind)),
                ""]
        buttons = [{"id": "pick", "text": "选择文件夹…", "kind": "primary"},
                   {"id": "open", "text": "打开桌面", "kind": "ghost"},
                   {"id": "dismiss", "text": "稍后处理", "kind": "ghost"}]
        spec = {
            "title": "老师，这个文件放在哪儿呢？",
            "body": body,
            "hint": "我没认出它属于哪一科，帮我选一个文件夹吧",
            "buttons": buttons,
            "accent": "#B7791F",
        }

        def action(aid, win):
            if aid == "pick":
                win.begin_close()
                self._ui(lambda: self.open_picker(path, size, origin, kind))
            elif aid == "open":
                win.begin_close()
                self.open_desktop()

        self._show(self._archive_spec(spec),
                   duration=self._archive_duration(), on_action=action)

    def open_picker(self, path, size=0, origin="", kind="", on_done=None):
        """打开「选择归档文件夹」窗口（必须在 tkinter 主线程调用）。"""
        from .ui_pick import FolderPicker
        if self.picker_window and self.picker_window.alive():
            self.picker_window.set_file(path, size, origin, kind, on_done)
            self.picker_window.show()
            return
        try:
            self.picker_window = FolderPicker(self, path, size, origin, kind,
                                              on_done)
        except Exception:
            _log(traceback.format_exc())
            return
        self.picker_window.show()

    def place_file(self, src, subject, origin="", remember_ext=False):
        """老师选好文件夹后：记下选择（可选）并把文件移过去。"""
        if self._closing:
            _log("正在退出，忽略新的归档请求：%s" % os.path.basename(src))
            return
        if remember_ext and subject:
            if config.remember_ext_subject(self.cfg, src, subject):
                config.save(self.cfg)
                _log("记住类型映射：%s -> %s"
                     % (config.file_ext(src) or "?", subject))
        self._spawn(self._move_file, src, subject, origin)

    def _unique_target(self, dst_dir, filename):
        """返回第一个不冲突的候选目标路径（只做查询；发布由 fsmove 原子完成）。"""
        return fsmove.unique_target(dst_dir, filename)

    @staticmethod
    def _short_reason(err, limit=120):
        text = str(err) or err.__class__.__name__
        if len(text) > limit:
            text = text[:limit - 1] + "…"
        return text

    def _show_source_gone_bubble(self, src, origin=""):
        where = "下载文件夹" if origin == "下载" else "桌面"
        self._show({
            "title": "咦，文件不见了",
            "body": ["《%s》已经不在%s里了。" % (config.short_name(
                os.path.basename(src)), where)],
            "hint": "可能已经被移动或删除",
            "buttons": [{"id": "dismiss", "text": "知道了", "kind": "primary"}],
            "accent": "#B7791F",
        }, duration=8)

    def _show_move_error_bubble(self, src, subject, err):
        kind = getattr(err, "kind", "") if isinstance(err, fsmove.MoveError) else ""
        busy = isinstance(err, fsmove.MoveError) and (
            kind == "busy" or "被其他程序占用" in str(err) or "正被其他程序占用" in str(err))
        if busy:
            hint = "文件还开着，关掉后再点一次就好"
        elif kind == "disk_full":
            hint = "目标磁盘空间不足，清理后再点一次就好"
        elif kind == "exists":
            hint = "目标位置已有同名文件，已拒绝覆盖，原文件没有动"
        elif kind == "changed":
            hint = "文件刚被改动，等它保存完再点一次就好"
        else:
            hint = "原文件已保留，排除原因后再试一次就好"
        custom = bool(config.custom_subject_root(self.cfg))
        self._show({
            "title": "没能移过去",
            "body": ["《%s》" % config.short_name(os.path.basename(src)),
                     "目标：%s" % subject,
                     "原因：%s" % self._short_reason(err)],
            "hint": hint,
            "buttons": [
                {"id": "open",
                 "text": "打开科目位置" if custom else "打开桌面",
                 "kind": "primary"},
                {"id": "dismiss", "text": "知道了", "kind": "ghost"},
            ],
            "accent": "#C53030",
        }, duration=16, on_action=lambda aid, win: (
            win.begin_close(), self.open_subjects_root())
            if aid == "open" else None)

    def _show_move_done_bubble(self, src, target, subject):
        final_name = os.path.basename(target)
        self._show({
            "title": "搞定啦！",
            "body": ["《%s》" % config.short_name(final_name),
                     "已经放进「%s」文件夹。" % subject],
            "hint": "点下面的按钮可以打开看看",
            "buttons": [
                {"id": "open", "text": "打开「%s」" % subject, "kind": "primary"},
                {"id": "dismiss", "text": "好", "kind": "ghost"},
            ],
            "accent": "#2F855A",
        }, duration=9, on_action=lambda aid, win: (
            win.begin_close(), self.open_subject_folder(subject))
            if aid == "open" else None)

    def _move_file(self, src, subject, origin=""):
        """单文件归档：同一源文件同一时刻只允许一个线程处理，重复触发直接跳过。"""
        entry, key = self._claim_source(src)
        if entry is None:
            _log("归档进行中，跳过重复触发：%s" % src)
            return
        try:
            ok, target, err, gone = self._archive_one(src, subject)
        finally:
            self._release_source(key, entry)
        if ok:
            self._show_move_done_bubble(src, target, subject)
        elif gone:
            self._show_source_gone_bubble(src, origin)
        else:
            self._show_move_error_bubble(src, subject, err)

    # ============================================================ 立即检测
    def _paused_bubble(self):
        self._show({
            "title": "现在是暂停状态哦",
            "body": ["提醒已经被暂停了。"],
            "hint": "可以在托盘菜单或主界面里继续提醒",
            "buttons": [{"id": "dismiss", "text": "知道了", "kind": "primary"}],
            "accent": "#B7791F",
        }, duration=8)

    def _tidy_bubble(self):
        self._show({
            "title": "文件夹很整洁",
            "body": ["没有发现需要归档的文件。"],
            "hint": "把 U 盘里的文件复制到桌面，或下载新文件，我会立刻提醒您",
            "buttons": [{"id": "dismiss", "text": "好的", "kind": "primary"}],
            "accent": "#2F855A",
        }, duration=10)

    def _scan_pending(self):
        """扫描桌面 / 下载文件夹，返回 (可自动归档, 需要指定的)。"""
        items = []      # (full, name, subject, 来源)
        unknown = []    # (full, 来源)
        folders = [(self.desktop, "桌面")]
        if self.downloads_enabled():
            dl = self.downloads or self.resolve_downloads_path()
            if dl and dl != self.desktop:
                folders.append((dl, "下载"))
        for folder, source in folders:
            try:
                for entry in sorted(os.listdir(folder)):
                    full = os.path.join(folder, entry)
                    if not os.path.isfile(full):
                        continue
                    if entry.startswith(".") or entry.startswith("~"):
                        continue
                    if entry.lower() in ("desktop.ini", "thumbs.db"):
                        continue
                    if config.is_shortcut(entry):
                        continue
                    # 批量 / 定时归档只处理老师关注的文件类型（auto_kinds 里的 in_scope），
                    # 绝不把桌面上的程序、安装包、脚本等顺手移走
                    if not config.in_scope(entry, self.cfg):
                        continue
                    subject, _reason = config.suggest_subject(entry, self.cfg)
                    if subject:
                        subject = config.resolve_subject_folder(self.cfg, subject)
                        items.append((full, entry, subject, source))
                    elif self.cfg.get("ask_unknown", True):
                        unknown.append((full, source))
            except Exception:
                _log(traceback.format_exc())
        return items, unknown

    def _pick_unknown(self, queue, on_done=None):
        """逐个弹出文件夹选择窗口；中途取消就停止追问。"""
        queue = list(queue)
        state = {"first": True}

        def step(subject=None):
            if not state["first"] and not subject:
                if on_done:
                    on_done()
                return          # 老师按了取消，不再追问下一个
            state["first"] = False
            while queue:
                nxt, src_origin = queue.pop(0)
                if not os.path.exists(nxt):
                    continue
                try:
                    size = os.path.getsize(nxt)
                except OSError:
                    size = 0
                self.open_picker(
                    nxt, size, src_origin,
                    config.file_kind(os.path.basename(nxt)),
                    on_done=step)
                return
            if on_done:
                on_done()

        step()

    def check_now(self):
        if self._closing:
            return
        if self.cfg.get("paused"):
            self._paused_bubble()
            return
        items, unknown = self._scan_pending()
        if not items and not unknown:
            self._tidy_bubble()
            return
        buttons = []
        if items:
            buttons.append({"id": "archive", "text": "全部归档", "kind": "primary"})
        if unknown:
            buttons.append({"id": "pick", "text": "逐个选择…", "kind": "primary"})
        buttons.append({"id": "dismiss", "text": "稍后", "kind": "ghost"})

        names = ["《%s》→「%s」" % (config.short_name(n, 22), s)
                 for _f, n, s, _o in items[:4]]
        if len(items) > 4:
            names.append("…还有 %d 个" % (len(items) - 4))
        for full, _src in unknown[:3]:
            names.append("《%s》→ 需要您指定文件夹"
                         % config.short_name(os.path.basename(full), 22))
        if len(unknown) > 3:
            names.append("…还有 %d 个需要指定" % (len(unknown) - 3))
        title = "发现 %d 个文件还没归档" % (len(items) + len(unknown))
        spec = {
            "title": title,
            "body": names,
            "hint": ("需要我一次性把它们放进对应科目文件夹吗"
                     if not unknown else "认不出的文件需要您帮我选一下文件夹"),
            "buttons": buttons,
            "accent": "#B7791F",
        }

        def action(aid, win):
            if aid == "archive":
                win.begin_close()
                # 认得出的先批量归档，认不出的接着逐个问
                self._spawn(self._archive_all, items, unknown, self._pick_unknown)
            elif aid == "pick":
                win.begin_close()
                self._ui(lambda: self._pick_unknown(unknown))

        self._show(self._archive_spec(spec),
                   duration=self._archive_duration(20), on_action=action)

    def archive_now(self):
        """托盘「一键归档未归档文件」：认出科目的直接归档，认不出的再问。"""
        if self._closing:
            return
        if self.cfg.get("paused"):
            self._paused_bubble()
            return
        items, unknown = self._scan_pending()
        if not items and not unknown:
            self._tidy_bubble()
            return
        self._spawn(self._archive_all, items, unknown, self._pick_unknown)

    def _archive_all(self, items, unknown=None, then_pick=None):
        done = 0
        fail = 0
        skipped = 0
        for full, name, subject, _origin in items:
            entry, key = self._claim_source(full)
            if entry is None:
                skipped += 1
                _log("归档进行中，跳过重复触发：%s" % full)
                continue
            try:
                ok, _target, _err, gone = self._archive_one(full, subject)
            finally:
                self._release_source(key, entry)
            if ok:
                done += 1
            elif gone:
                skipped += 1
            else:
                fail += 1
        if unknown and then_pick:
            # 还有认不出的文件：交给「选择文件夹」流程继续收尾
            self._ui(lambda: then_pick(
                unknown,
                on_done=lambda: self._archive_summary(done, fail, skipped)))
            return
        self._archive_summary(done, fail, skipped)

    def _archive_summary(self, done, fail, skipped=0):
        if done:
            body = ["成功归档 %d 个文件" % done]
        else:
            body = ["没有可以自动归档的文件"]
        if fail:
            body.append("有 %d 个没能移动" % fail)
        if skipped:
            body.append("有 %d 个已处理过或已不在，自动跳过" % skipped)
        custom = bool(config.custom_subject_root(self.cfg))
        self._show({
            "title": "批量归档完成",
            "body": body,
            "hint": ("打开科目文件夹位置可以检查一下" if custom
                     else "打开桌面可以检查一下"),
            "buttons": [
                {"id": "open",
                 "text": "打开科目位置" if custom else "打开桌面",
                 "kind": "primary"},
                {"id": "dismiss", "text": "好", "kind": "ghost"},
            ],
            "accent": "#2F855A",
        }, duration=12, on_action=lambda aid, win: (
            win.begin_close(), self.open_subjects_root())
            if aid == "open" else None)

    # ============================================================ 首启动
    def notify_config_notice(self, notice):
        """config.json 损坏时告知老师备份位置与当前状态（不要静默重置）。"""
        if not notice:
            return
        backup = str(notice.get("backup") or "")
        if backup:
            body = ["配置文件 config.json 损坏了，读不出来。",
                    "已把原文件备份到：",
                    backup,
                    "软件已按默认设置继续运行，",
                    "需要找回原来的设置可从备份里手动恢复。"]
        else:
            body = ["配置文件 config.json 损坏了，读不出来，",
                    "而且备份也失败了。",
                    "为避免覆盖原文件，本次不会写入配置；",
                    "请先手动备份或删除原来的 config.json。"]
        self._show({
            "title": "配置文件损坏了",
            "body": body,
            "hint": "详情已记录在日志 app.log",
            "accent": "#B7791F",
            "buttons": [{"id": "dismiss", "text": "知道了", "kind": "primary"}],
        }, duration=24)

    def first_run_greeting(self):
        self._show({
            "title": "老师您好，我是提醒小助手",
            "body": ["以后您把 U 盘里的文件复制到桌面，",
                     "我就会跳出来提醒您归档到对应的科目文件夹。"],
            "hint": "单击右下角托盘图标可以打开主界面或退出",
            "buttons": [
                {"id": "main", "text": "打开主界面", "kind": "primary"},
                {"id": "dismiss", "text": "知道啦", "kind": "ghost"},
            ],
            "accent": "#2B6CB0",
        }, duration=18, on_action=lambda aid, win: (
            win.begin_close(), self._ui(self.open_main))
            if aid == "main" else None)
