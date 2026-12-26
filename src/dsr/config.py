# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""配置读写与科目建议算法。"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid

from . import paths

_LOCK = threading.RLock()

# 常见科目及其关键词（用于从文件名猜科目）
DEFAULT_KEYWORDS = {
    "语文": ["语文", "作文", "周记", "日记", "阅读", "古诗", "生字", "听写", "拼音", "文学", "课文"],
    "数学": ["数学", "口算", "计算", "几何", "代数", "方程", "奥数", "应用题", "试卷"],
    "英语": ["英语", "english", "单词", "听力", "语法", "reading", "phonics", "音标"],
    "物理": ["物理", "力学", "电学"],
    "化学": ["化学", "方程式"],
    "生物": ["生物", "细胞"],
    "道德与法治": ["道法", "道德", "法治", "政治"],
    "历史": ["历史"],
    "地理": ["地理"],
    "科学": ["科学", "实验"],
    "音乐": ["音乐", "歌曲", "儿歌", "合唱", "乐谱"],
    "美术": ["美术", "画画", "绘画", "手工", "书法"],
    "体育": ["体育", "运动", "体操", "广播操"],
    "信息技术": ["信息技术", "信息", "编程", "电脑", "课件"],
    "课件教案": ["课件", "教案", "教学设计", "说课", "反思"],
    "作业": ["作业", "练习", "习题"],
    "通知文件": ["通知", "公告", "文件", "方案", "计划", "总结"],
    "照片": ["照片", "图片", "合影", "相册"],
}

# 扩展名兜底建议（仅在对应文件夹存在时生效）
EXT_SUBJECT = {
    ".mp3": "音乐", ".wav": "音乐", ".flac": "音乐", ".m4a": "音乐", ".wma": "音乐",
    ".mp4": "视频", ".avi": "视频", ".mkv": "视频", ".mov": "视频", ".wmv": "视频",
    ".jpg": "照片", ".jpeg": "照片", ".png": "照片", ".bmp": "照片", ".gif": "照片",
}

# ------------------------------------------------------------------ 文件分类
# 「快捷方式」永远不提醒：老师桌面上一定有大量 .lnk，提醒它们纯属打扰。
SHORTCUT_EXT = {
    ".lnk", ".url", ".pif", ".website", ".desktop", ".scf", ".job",
    ".appref-ms", ".msc", ".webloc", ".xnk", ".lnk2",
}

# 办公文档：软件的主要关注对象
OFFICE_EXT = {
    ".doc", ".docx", ".docm", ".dot", ".dotx", ".rtf", ".txt", ".md",
    ".xls", ".xlsx", ".xlsm", ".xlsb", ".xlt", ".xltx", ".csv", ".tsv",
    ".ppt", ".pptx", ".pptm", ".pot", ".potx", ".pps", ".ppsx",
    ".pdf", ".odt", ".ods", ".odp", ".odg", ".wps", ".et", ".dps",
    ".one", ".vsd", ".vsdx", ".pub", ".mpp", ".xmind", ".mm", ".wpd",
    ".pages", ".numbers", ".key", ".hwp", ".caj", ".epub", ".mobi",
}

# 图片：软件的另一个主要关注对象
IMAGE_EXT = {
    ".jpg", ".jpeg", ".jpe", ".jfif", ".png", ".bmp", ".gif", ".webp",
    ".tif", ".tiff", ".heic", ".heif", ".avif", ".ico", ".svg", ".raw",
    ".cr2", ".cr3", ".nef", ".arw", ".dng", ".orf", ".rw2", ".psd",
    ".ai", ".cdr", ".wmf", ".emf", ".xcf", ".sketch", ".fig",
}

MEDIA_EXT = {
    ".mp3", ".wav", ".flac", ".m4a", ".wma", ".aac", ".ogg", ".ape",
    ".mid", ".midi", ".amr", ".opus",
    ".mp4", ".avi", ".mkv", ".mov", ".wmv", ".flv", ".webm", ".m4v",
    ".mpg", ".mpeg", ".rmvb", ".rm", ".ts", ".3gp", ".vob", ".f4v",
}

ARCHIVE_EXT = {
    ".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".zst",
    ".iso", ".cab", ".lzh", ".arj", ".jar", ".apk", ".dmg",
}

# 文件大类 -> 显示名
KIND_LABELS = {
    "shortcut": "快捷方式",
    "office": "办公文档",
    "image": "图片",
    "media": "音视频",
    "archive": "压缩包",
    "program": "程序/安装包",
    "other": "其他",
}

PROGRAM_EXT = {
    ".exe", ".msi", ".bat", ".cmd", ".com", ".scr", ".ps1", ".vbs",
    ".reg", ".dll", ".sys", ".inf", ".msu", ".appx", ".msix",
}

# 设置界面里可勾选的「关注的文件类型」（快捷方式永远不关注，故不在列表里）
AUTO_KIND_CHOICES = [
    ("office", "办公文档（Word / Excel / PPT / PDF / 文本）"),
    ("image", "图片（照片 / 截图 / 扫描件）"),
    ("media", "音视频（录音 / 录像）"),
    ("archive", "压缩包"),
    ("program", "程序与安装包"),
    ("other", "其他文件"),
]

DEFAULT_SUBJECTS = ["语文", "数学", "英语", "科学", "道德与法治", "音乐", "美术", "体育"]

DEFAULTS = {
    "version": 1,
    "autostart": False,
    "start_minimized": True,
    "close_to_tray": True,
    "sound": True,
    "character": "teacher_f",
    "corner": "br",              # br / bl / tr / tl
    "duration": 14,              # 气泡停留秒数
    "detect_mode": "smart",      # usb / smart / all
    "show_move_button": True,    # 是否显示"移动到"按钮
    "show_open_button": True,
    "watch_interval": 1.0,
    "paused": False,
    "subjects": [],              # [{"name": "...", "keywords": [...]}]
    "auto_kinds": ["office", "image"],   # 自动关注的文件大类
    "ask_unknown": True,         # 认不出科目时弹气泡询问放哪个文件夹
    "ext_subjects": {},          # {".xlsx": "数学"} 老师亲自指定过的类型映射
    "first_run": True,
    "desktop_path": "",          # 留空表示自动检测
    "subjects_root": "",         # 科目文件夹所在位置；留空表示跟随桌面
    "watch_downloads": False,    # 是否同时监视下载文件夹（默认关闭）
    "downloads_path": "",        # 留空表示自动检测（含用户改过下载位置的情况）
    "classisland_enabled": False,   # 是否按 ClassIsland 当前课程辅助分类
    "classisland_auto": False,      # 上课时是否直接归档（不弹提醒）
    "force_archive": False,         # 强制归档：去掉「稍后处理」和关闭键
    "update_notify": True,          # 有新版本时提醒（关闭后永不检查更新）
    "oobe_done": False,
    "desktop_shortcut": True,       # OOBE 里选择的桌面快捷方式
    "update_source": "github",      # 更新源：github / gitproxy
    "auto_clean_days": 0,           # 自动删除已归档文件的保留天数（0=不删除）
    "ci_excluded": [],              # ClassIsland 里不启用课程归档的科目名
    "ci_auto_time": "",             # ClassIsland 自动一键归档时间 "HH:mm"（空=关闭）
}

_CJK = re.compile(r"[\u3000-\u9fff\uf900-\ufaff]")


# ------------------------------------------------------------------ 读写
def _merge_defaults(data):
    cfg = dict(DEFAULTS)
    if isinstance(data, dict):
        for k, v in data.items():
            if k in DEFAULTS:
                cfg[k] = v
        # 保留未知键，避免升级时丢数据
        for k, v in data.items():
            cfg.setdefault(k, v)
    return cfg


def load():
    with _LOCK:
        path = paths.config_path()
        data = {}
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                data = {}
        # 老版本（v2.0.0 之前）的配置里没有 oobe_done；
        # 这种情况属于「升级」而不是「第一次装」，不应再弹首次引导。
        if data and "oobe_done" not in data:
            data = dict(data)
            data["oobe_done"] = True
        cfg = _merge_defaults(data)
        if not cfg.get("subjects"):
            cfg["subjects"] = build_default_subjects(subject_root(cfg))
        return cfg


REPLACE_RETRY_TIMES = 25   # os.replace 遇到瞬时占用（WinError 5/32/33）时的最多尝试次数（退避总计约 1.2 秒）


def _atomic_write_json(path, data, indent=None):
    """原子写 JSON：先写同目录下本线程独有的临时文件并落盘，再 os.replace 整体替换。

    读方（主界面、其他线程、异常退出后重启）永远只会看到完整的旧文件或完整的新文件，
    不会读到写了一半的配置 / 历史记录。失败时清理临时文件并抛出原异常。

    Windows 上如果恰好有别的进程（或另一个程序实例、备份/杀毒工具）正打开着目标文件，
    os.replace 会短暂报「拒绝访问 / 正在使用」。这里对这类瞬时占用做几次退避重试；
    仍然失败才抛出，旧文件保持原样。
    """
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    tmp = "%s.tmp-%d-%d-%s" % (path, os.getpid(), threading.get_ident(),
                               uuid.uuid4().hex[:8])
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=indent)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        for attempt in range(REPLACE_RETRY_TIMES):
            try:
                os.replace(tmp, path)
                break
            except OSError as exc:
                transient = getattr(exc, "winerror", None) in (5, 32, 33)
                if not transient or attempt == REPLACE_RETRY_TIMES - 1:
                    raise
                time.sleep(0.004 * (attempt + 1))
    except BaseException:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        raise


def save(cfg):
    with _LOCK:
        try:
            _atomic_write_json(paths.config_path(), cfg, indent=2)
            return True, ""
        except Exception as e:  # noqa: BLE001
            return False, str(e)


# --------------------------------------------------------------- 科目列表
def normalize_subject(entry):
    """把字符串或 dict 统一成 {"name":..., "keywords":[...]}。"""
    if isinstance(entry, str):
        name = entry.strip()
        kws = list(DEFAULT_KEYWORDS.get(name, []))
        if name and name not in kws:
            kws.insert(0, name)
        return {"name": name, "keywords": kws}
    name = str(entry.get("name", "")).strip()
    kws = [str(k).strip() for k in entry.get("keywords", []) if str(k).strip()]
    if name and name not in kws:
        kws.insert(0, name)
    return {"name": name, "keywords": kws}


def build_default_subjects(desktop_path=None):
    """优先采用科目文件夹位置里真实存在的子文件夹作为科目文件夹。"""
    names = []
    d = desktop_path or paths_os_desktop()
    try:
        for entry in sorted(os.listdir(d)):
            full = os.path.join(d, entry)
            if os.path.isdir(full) and not entry.startswith(".") \
                    and not entry.startswith("$") and entry.lower() != "desktop.ini":
                names.append(entry)
    except Exception:
        pass
    if not names:
        names = list(DEFAULT_SUBJECTS)
    return [normalize_subject(n) for n in names]


def paths_os_desktop():
    from . import winapi
    return winapi.get_desktop_path()


def desktop_dir(cfg):
    """被监视的桌面目录（desktop_path 留空时自动检测）。"""
    return str((cfg or {}).get("desktop_path") or "").strip() or paths_os_desktop()


def custom_subject_root(cfg):
    """用户在设置里自选的科目文件夹位置；没设置（或只填了空白）时返回 ""。"""
    raw = str((cfg or {}).get("subjects_root") or "").strip()
    if not raw:
        return ""
    return os.path.normpath(os.path.expanduser(raw))


def subject_root(cfg):
    """科目文件夹所在的根目录。

    设置里选了自定义位置就用它；留空则跟随桌面（与旧版本行为一致）。
    自定义目录暂时不存在时仍然返回它，归档时会自动创建（或给出失败提示），
    不会悄悄把文件放到别处。
    """
    return custom_subject_root(cfg) or desktop_dir(cfg)


def subject_names(cfg):
    return [s["name"] for s in cfg.get("subjects", []) if s.get("name")]


def subject_exists(cfg, name):
    if not name:
        return False
    return os.path.isdir(os.path.join(subject_root(cfg), name))


# 中文科目名 -> 桌面上可能已经存在的英文文件夹名（老师自己建的）
SUBJECT_ALIASES = {
    "语文": ["chinese", "yuwen"],
    "数学": ["math", "maths", "mathematics"],
    "英语": ["english", "en"],
    "物理": ["physics"],
    "化学": ["chemistry"],
    "生物": ["biology"],
    "历史": ["history"],
    "地理": ["geography"],
    "科学": ["science"],
    "音乐": ["music"],
    "美术": ["art"],
    "体育": ["pe", "sports"],
    "信息技术": ["it", "computer", "ict"],
    "道德与法治": ["politics"],
}


def resolve_subject_folder(cfg, subject):
    """把建议的科目名落到科目文件夹位置里真实存在的文件夹。

    优先级：完全同名 > 大小写不同但同名 > 常见英文别名（如 英语 -> English）。
    都找不到时原样返回，归档流程会新建同名文件夹。
    """
    subject = str(subject or "").strip()
    if not subject:
        return subject
    root = subject_root(cfg)
    exact = os.path.join(root, subject)
    if os.path.isdir(exact):
        return subject
    try:
        entries = sorted(os.listdir(root))
    except Exception:
        return subject
    lower = subject.lower()
    for entry in entries:
        if entry.lower() == lower and os.path.isdir(os.path.join(root, entry)):
            return entry
    want = list(SUBJECT_ALIASES.get(subject, []))
    # 反过来：科目名本身是英文（English），科目文件夹位置里可能只有「英语」文件夹
    for cn, aliases in SUBJECT_ALIASES.items():
        if lower in aliases and cn not in want:
            want.append(cn)
    if not want:
        return subject
    for entry in entries:
        if not os.path.isdir(os.path.join(root, entry)):
            continue
        el = entry.lower()
        if el in {w.lower() for w in want}:
            return entry
    return subject



# --------------------------------------------------------------- 文件分类
def file_ext(filename):
    return os.path.splitext(filename or "")[1].lower()


def is_shortcut(filename):
    """快捷方式（.lnk / .url / …）——永远不提醒。"""
    return file_ext(filename) in SHORTCUT_EXT


def file_kind(filename):
    """把文件归入一个大类：office / image / media / archive / program /
    shortcut / other。"""
    ext = file_ext(filename)
    if ext in SHORTCUT_EXT:
        return "shortcut"
    if ext in OFFICE_EXT:
        return "office"
    if ext in IMAGE_EXT:
        return "image"
    if ext in MEDIA_EXT:
        return "media"
    if ext in ARCHIVE_EXT:
        return "archive"
    if ext in PROGRAM_EXT:
        return "program"
    return "other"


def kind_label(kind):
    return KIND_LABELS.get(kind, kind or "其他")


def auto_kinds(cfg):
    """当前关注的文件大类。"""
    kinds = cfg.get("auto_kinds")
    if not isinstance(kinds, list):
        return list(DEFAULTS["auto_kinds"])
    out = [k for k in kinds if k in KIND_LABELS and k != "shortcut"]
    return out


def in_scope(filename, cfg):
    """这个文件是否属于老师希望自动关注的范围。"""
    return file_kind(filename) in auto_kinds(cfg)


def remember_ext_subject(cfg, filename, subject):
    """记住「这种扩展名的文件以后都放这里」。"""
    ext = file_ext(filename)
    if not ext or not subject:
        return False
    mapping = cfg.get("ext_subjects")
    if not isinstance(mapping, dict):
        mapping = {}
    mapping[ext] = subject
    cfg["ext_subjects"] = mapping
    return True


def ext_subject_for(filename, cfg):
    mapping = cfg.get("ext_subjects")
    if not isinstance(mapping, dict):
        return ""
    return str(mapping.get(file_ext(filename), "") or "")


# --------------------------------------------------------------- 建议算法
def _tokens(name):
    """把文件名切成可用于相似度比较的片段。"""
    base = os.path.splitext(name)[0].lower()
    parts = re.split(r"[\s_\-—()（）\[\]【】.,，。;；:：+&@#]+", base)
    out = []
    for p in parts:
        if not p:
            continue
        out.append(p)
        # 中文再按 2 字滑窗切
        for i in range(len(p) - 1):
            out.append(p[i:i + 2])
    return set(x for x in out if x)


def _load_history_unlocked():
    """读取历史（调用方必须已持有 _LOCK）。文件不存在或损坏时返回空列表。"""
    p = paths.history_path()
    if not os.path.isfile(p):
        return []
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def load_history():
    with _LOCK:
        return _load_history_unlocked()


def _is_cleanup_tracked(rec):
    """带 target 的记录是自动清理的追踪对象，不能因为条数上限被裁掉。"""
    return isinstance(rec, dict) and bool(rec.get("target"))


def append_history(name, subject, limit=300, ts=None, target=None, size=None, mtime=None):
    """追加一条归档历史。

    target / size / mtime 是自动清理时用来确认「这份文件确实是归档产物」的指纹；
    只有三者都提供时才会写入（记录里没有 target 的旧记录永远不参与删除）。
    裁剪到 limit 条时只淘汰不带 target 的旧记录，待清理记录不会被上限挤掉。
    """
    with _LOCK:
        hist = _load_history_unlocked()
        rec = {"name": name, "subject": subject,
               "ts": float(ts if ts is not None else time.time())}
        if target is not None and size is not None and mtime is not None:
            rec["target"] = str(target)
            rec["size"] = int(size)
            rec["mtime"] = float(mtime)
        hist.append(rec)
        if limit and len(hist) > limit:
            excess = len(hist) - limit
            trimmed = []
            for r in hist:
                if excess > 0 and not _is_cleanup_tracked(r):
                    excess -= 1
                    continue
                trimmed.append(r)
            hist = trimmed
        try:
            _atomic_write_json(paths.history_path(), hist, indent=1)
        except Exception:  # noqa: BLE001
            pass


def rewrite_history(records):
    """整体写回历史记录（清理旧文件后使用）。"""
    with _LOCK:
        try:
            _atomic_write_json(paths.history_path(), list(records), indent=1)
            return True
        except Exception:
            return False


def transaction_history(mutator):
    """在一次持锁的「读-改-写」事务里更新 history.json。

    mutator(records) 拿到当前记录列表，可原地修改（或整体替换 records[:]），返回值原样返回。
    整个读改写期间持有历史锁，其他线程的 append_history / rewrite_history 会等事务结束后
    再基于最新结果操作，不会丢失更新；写盘走临时文件 + os.replace 的原子替换。
    """
    with _LOCK:
        records = _load_history_unlocked()
        result = mutator(records)
        _atomic_write_json(paths.history_path(), list(records), indent=1)
        return result


def keyword_hit(filename, cfg):
    """只按科目关键词匹配，返回 (科目名, 得分)。"""
    lower = filename.lower()
    best = ("", 0)
    for s in cfg.get("subjects", []):
        sname = s.get("name", "")
        if not sname:
            continue
        for kw in s.get("keywords", []):
            k = str(kw).strip()
            if not k:
                continue
            if k.lower() in lower:
                score = 60 + 12 * len(k)
                if score > best[1]:
                    best = (sname, score)
    return best


def suggest_subject(filename, cfg, history=None):
    """返回 (科目名 or '', 理由)。"""
    names = subject_names(cfg)
    if not names:
        return "", ""
    lower = filename.lower()
    best = ("", 0, "")

    # 1) 历史记录：老师以前把类似名字的文件放进了哪个科目
    hist = history if history is not None else load_history()
    ftoks = _tokens(filename)
    if ftoks:
        for rec in reversed(hist[-250:]):
            rn = rec.get("name", "")
            sub = rec.get("subject", "")
            if sub not in names:
                continue
            rtoks = _tokens(rn)
            if not rtoks:
                continue
            inter = ftoks & rtoks
            if not inter:
                continue
            score = 40 + 6 * len(inter)
            if rn.lower() == lower:
                score += 120
            if score > best[1]:
                best = (sub, score, "与历史记录「%s」相似" % rn)

    # 2) 科目关键词命中
    for s in cfg.get("subjects", []):
        sname = s.get("name", "")
        if not sname or sname not in names:
            continue
        for kw in s.get("keywords", []):
            k = str(kw).strip()
            if not k:
                continue
            if k.lower() in lower:
                score = 60 + 12 * len(k)
                if score > best[1]:
                    best = (sname, score, "文件名包含「%s」" % k)

    # 3) 老师亲自指定过的扩展名映射（比"按类型兜底"可信，但弱于文件名关键词）
    ext = os.path.splitext(filename)[1].lower()
    chosen = ext_subject_for(filename, cfg)
    if chosen and chosen in names and 58 > best[1]:
        best = (chosen, 58, "您之前指定过「%s」放这里" % ext)

    # 4) 扩展名兜底
    if ext in EXT_SUBJECT:
        cand = EXT_SUBJECT[ext]
        for s in cfg.get("subjects", []):
            if s.get("name") == cand and 30 > best[1]:
                best = (cand, 30, "按文件类型推测")
            # 名称里带"视频"的文件夹
            if "视频" in s.get("name", "") and ext in (".mp4", ".avi", ".mkv", ".mov", ".wmv") \
                    and 30 > best[1]:
                best = (s["name"], 30, "按文件类型推测")

    return best[0], best[2]


# ------------------------------------------------------------ 辅助
def human_size(n):
    try:
        n = float(n)
    except Exception:
        return ""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            if unit == "B":
                return "%d B" % int(n)
            return "%.1f %s" % (n, unit)
        n /= 1024.0
    return ""


def short_name(name, limit=42):
    if len(name) <= limit:
        return name
    keep = limit - 1
    head = int(keep * 0.6)
    return name[:head] + "…" + name[-(keep - head):]
