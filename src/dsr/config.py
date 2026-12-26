# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""配置读写与科目建议算法。"""
from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
import uuid

from . import paths

_LOCK = threading.RLock()
_LOAD_NOTICE = None          # 最近一次 load() 发现配置损坏时的提示信息（供界面取出展示）
_PROTECTED_CONFIG = None     # 损坏且备份失败的原配置文件：备份前拒绝任何写入以免覆盖原件

# 常见科目及其关键词（用于从文件名猜科目）
DEFAULT_KEYWORDS = {
    "语文": ["语文", "作文", "周记", "日记", "阅读", "古诗", "生字", "听写", "拼音", "文学", "课文"],
    "数学": ["数学", "口算", "计算", "几何", "代数", "方程", "奥数", "应用题"],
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

# 「试卷、作业、课件、文件」这类通用词不能单独决定科目：它们可能出现在任何学科的
# 文件名里（例如「英语试卷」「语文作业」）。只有命中具体科目名/关键词才算数；
# 只命中通用词时交给老师来选。这里同时覆盖旧配置里可能已保存的关键词。
GENERIC_WORDS = {
    "试卷",
    "作业", "练习", "习题",
    "课件", "教案", "教学设计", "说课", "反思",
    "通知", "公告", "文件", "方案", "计划", "总结",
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


def _notice_log(msg):
    """把配置损坏/备份这类需要留痕的信息追加到 app.log（失败也不影响启动）。"""
    try:
        p = paths.log_path()
        folder = os.path.dirname(p)
        if folder:
            os.makedirs(folder, exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write("[%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


def _backup_corrupt_config(path):
    """把损坏的 config.json 另存为 config.json.corrupt-<时间>.bak。

    先复制（原文件保持不动）；复制失败再尝试改名保留；两者都失败时返回 None，
    并把该路径登记为「受保护」，后续 save() 拒绝覆盖它。
    已有同名备份时自动加序号，不覆盖以前的备份。
    """
    global _PROTECTED_CONFIG
    stamp = time.strftime("%Y%m%d-%H%M%S")
    base = "%s.corrupt-%s" % (path, stamp)

    def _unique():
        cand = base + ".bak"
        n = 1
        while os.path.exists(cand):
            n += 1
            cand = "%s-%d.bak" % (base, n)
        return cand

    try:
        backup = _unique()
        shutil.copy2(path, backup)
        _PROTECTED_CONFIG = None
        return backup
    except Exception:
        pass
    try:
        backup = _unique()
        os.replace(path, backup)
        _PROTECTED_CONFIG = None
        return backup
    except Exception:
        pass
    _PROTECTED_CONFIG = path
    return None


def pop_load_notice():
    """取出并清空最近一次 load() 的配置损坏提示；没有则返回 None。"""
    global _LOAD_NOTICE
    with _LOCK:
        notice = _LOAD_NOTICE
        _LOAD_NOTICE = None
        return notice


def load():
    global _LOAD_NOTICE
    with _LOCK:
        path = paths.config_path()
        data = {}
        notice = None
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if not isinstance(data, dict):
                    raise ValueError("配置文件的顶层不是 JSON 对象")
            except Exception as exc:  # noqa: BLE001
                data = {}
                backup = _backup_corrupt_config(path)
                notice = {"kind": "corrupt", "path": path,
                          "backup": backup or "", "error": str(exc),
                          "protected": backup is None}
                if backup:
                    _notice_log("配置文件损坏，已备份到 %s 并恢复默认设置（原因：%s）"
                                % (backup, exc))
                else:
                    _notice_log("配置文件损坏且备份失败，未覆盖原文件（原因：%s）"
                                % (exc,))
        _LOAD_NOTICE = notice
        # 老版本（v2.0.0 之前）的配置里没有 oobe_done；
        # 这种情况属于「升级」而不是「第一次装」，不应再弹首次引导。
        if data and "oobe_done" not in data:
            data = dict(data)
            data["oobe_done"] = True
        cfg = _merge_defaults(data)
        if not cfg.get("subjects"):
            cfg["subjects"] = build_default_subjects(subject_root(cfg))
        if notice is not None and notice.get("backup"):
            # 原件已安全备份：把恢复后的默认配置写回，重置是明确的而不是悄悄发生
            try:
                _atomic_write_json(path, cfg, indent=2)
                notice["saved"] = True
            except Exception as e:  # noqa: BLE001
                notice["saved"] = False
                notice["save_error"] = str(e)
                _notice_log("配置恢复后写入默认配置失败：%s" % (e,))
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
        path = paths.config_path()
        if (_PROTECTED_CONFIG
                and os.path.abspath(_PROTECTED_CONFIG) == os.path.abspath(path)
                and os.path.exists(path)):
            return False, ("配置文件损坏且未能备份，为避免覆盖原文件已停止写入；"
                           "请先手动备份 %s" % path)
        try:
            _atomic_write_json(path, cfg, indent=2)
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
    """默认科目只采用科目位置里「已知科目名或常见别名」的文件夹。

    例如桌面上有 English / Math / PE 文件夹时，它们分别是英语 / 数学 / 体育的别名，
    会带着该科目的内置关键词加入；而「游戏」「资料」这类无关文件夹不再被当成科目。
    一个已知科目文件夹都没找到时，退回内置默认科目列表。
    """
    lookup = _known_subject_lookup()
    d = desktop_path or paths_os_desktop()
    found = []          # (文件夹名, 对应内置科目名)
    seen = set()
    try:
        for entry in sorted(os.listdir(d)):
            full = os.path.join(d, entry)
            if not os.path.isdir(full) or entry.startswith(".") \
                    or entry.startswith("$") or entry.lower() == "desktop.ini":
                continue
            canon = lookup.get(entry.strip().lower())
            if not canon or canon in seen:
                continue
            seen.add(canon)
            found.append((entry, canon))
    except Exception:
        pass
    if not found:
        return [normalize_subject(n) for n in DEFAULT_SUBJECTS]
    out = []
    for folder, canon in found:
        base = normalize_subject(canon)
        kws = list(base["keywords"])
        if folder.lower() not in {str(k).lower() for k in kws}:
            kws.insert(0, folder)
        out.append({"name": folder, "keywords": kws})
    return out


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


def _known_subject_lookup():
    """小写别名/科目名 -> 规范科目名（仅内置已知的科目名与常见别名）。"""
    lookup = {}
    for n in DEFAULT_SUBJECTS:
        lookup.setdefault(n.lower(), n)
    for n in DEFAULT_KEYWORDS:
        lookup.setdefault(n.lower(), n)
    for canon, aliases in SUBJECT_ALIASES.items():
        lookup.setdefault(canon.lower(), canon)
        for a in aliases:
            lookup.setdefault(a.lower(), canon)
    return lookup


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
        # 只对含中文的片段再按 2 字滑窗切；英文按整词比较，避免 unit 被切成 un/ni/it
        if _CJK.search(p):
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


def _is_ascii_word_char(ch):
    return bool(ch) and ch.isascii() and (ch.isalnum() or ch == "_")


def _keyword_match(k, lower):
    """关键词是否命中（k 已转小写）。

    中文关键词按子串匹配；英文/数字关键词按单词边界匹配，
    即两侧不能紧挨英文字母、数字或下划线（paper 不会命中 pe）。
    """
    if not k:
        return False
    if _CJK.search(k):
        return k in lower
    start = 0
    while True:
        i = lower.find(k, start)
        if i < 0:
            return False
        before = lower[i - 1] if i > 0 else ""
        after = lower[i + len(k)] if i + len(k) < len(lower) else ""
        if not _is_ascii_word_char(before) and not _is_ascii_word_char(after):
            return True
        start = i + 1


def _keyword_decision(filename, cfg):
    """只看关键词的判定：返回 (status, 科目名, 得分, 理由)。

    status：
      "hit"       明确命中唯一最高分的具体科目；
      "uncertain" 多个科目并列最高分，或只命中了通用词 —— 应交由老师选择；
      "none"      没有命中任何关键词。
    """
    lower = filename.lower()
    names = set(subject_names(cfg))
    hits = {}            # 科目名 -> (得分, 关键词)
    generic_hit = False
    for s in cfg.get("subjects", []):
        sname = str(s.get("name", "")).strip()
        if not sname or sname not in names:
            continue
        for kw in s.get("keywords", []):
            k = str(kw).strip()
            if not k:
                continue
            kl = k.lower()
            if not _keyword_match(kl, lower):
                continue
            if kl in GENERIC_WORDS:
                generic_hit = True
                continue
            score = 60 + 12 * len(k)
            if score > hits.get(sname, (0, ""))[0]:
                hits[sname] = (score, k)
    if hits:
        top = max(sc for sc, _k in hits.values())
        best = [sn for sn, (sc, _k) in hits.items() if sc == top]
        if len(best) > 1:
            return "uncertain", "", top, "多个科目并列命中"
        sn = best[0]
        return "hit", sn, top, "文件名包含「%s」" % hits[sn][1]
    if generic_hit:
        return "uncertain", "", 0, "只命中通用词"
    return "none", "", 0, ""


def keyword_hit(filename, cfg):
    """只按科目关键词匹配，返回 (科目名, 得分)；并列或只命中通用词时返回 ("", 0)。"""
    status, subject, score, _reason = _keyword_decision(filename, cfg)
    if status == "hit":
        return subject, score
    return "", 0


def _meaningful_history_overlap(inter):
    """历史相似度门槛：至少 2 个中文二字片段重合，或至少 2 个长度≥3 的完整英文词重合。

    只重合一个二字片段（如「单元」）或一个英文单词（如 lesson）不算相似。
    """
    cjk_bigrams = {t for t in inter if len(t) == 2 and _CJK.search(t)}
    if len(cjk_bigrams) >= 2:
        return True
    strong_tokens = {t for t in inter if t not in cjk_bigrams and len(t) >= 3}
    return len(strong_tokens) >= 2


def suggest_subject(filename, cfg, history=None):
    """返回 (科目名 or '', 理由)。"""
    names = subject_names(cfg)
    if not names:
        return "", ""
    lower = filename.lower()
    best = ("", 0, "")

    # 1) 科目关键词判定：并列或只命中通用词时视为不确定，直接走询问流程
    status, ksubject, kscore, kreason = _keyword_decision(filename, cfg)
    if status == "uncertain":
        return "", ""
    if status == "hit":
        best = (ksubject, kscore, kreason)

    # 2) 历史记录：老师以前把类似名字的文件放进了哪个科目（需达到相似度门槛）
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
            if not _meaningful_history_overlap(inter):
                continue
            score = 40 + 6 * len(inter)
            if rn.lower() == lower:
                score += 120
            if score > best[1]:
                best = (sub, score, "与历史记录「%s」相似" % rn)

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
