# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""安全归档：加锁复制 → 全量 SHA-256 校验 → 原子发布 → 按句柄删除源文件。

不可妥协的原则：
1. 只要不能确认目标文件已经完整、安全地保存，就绝不删除原文件；
2. 绝不覆盖已经存在的归档文件（发布使用「不带 REPLACE_EXISTING」的改名，
   由文件系统原子判定是否重名）；
3. 校验失败或发布后任何一步失败，都撤销本次生成的临时/目标文件，原文件原样保留。

流程（不再使用任何「采样校验」）：
* 用 Win32 句柄打开原文件：请求 READ + DELETE + WRITE_ATTRIBUTES，只共享读，
  在工作期间挡住其他程序对原文件的写入与删除，也避免「检查后被替换」；
* 把内容复制到目标目录里名字唯一的临时文件（UUID + CREATE_NEW），边复制边算 SHA-256；
* 读回临时文件做全量 SHA-256，与复制时源文件的摘要比对；
* 重新读取源文件做第二遍全量 SHA-256，并核对句柄记录的大小 / 修改时间 / 文件身份；
* 用 MoveFileExW（flags=0，不覆盖）把临时文件原子改名为正式文件；若重名则
  按「名字.pdf → 名字 (2).pdf → 名字 (3).pdf …」顺延，直到发布成功或达到上限；
* 重新打开正式目标文件做全量 SHA-256 校验；
* 再次核对源文件大小、修改时间、文件身份和 SHA-256；全部一致后，才在同一个
  源句柄上标记删除（独立步骤）；
* 删除失败（被占用 / 无权限等）时撤销刚发布的目标文件，保留原文件并报错。

``move(src, target)``：归档到指定的精确路径，目标已存在时抛 :class:`TargetExistsError`。
``archive_to(src, dst_dir, filename)``：自动挑选不冲突的文件名并原子发布，返回最终路径。
"""
from __future__ import annotations

import ctypes
import errno
import hashlib
import os
import threading
import time
import uuid
from ctypes import wintypes
from dataclasses import dataclass

CHUNK = 1024 * 1024
HIDE_DELAY = 0.35          # 删除原文件失败后的首次重试等待（秒），仅为兼容旧参数名
RETRIES = 6
PART_SUFFIX = ".cdmpart"
MAX_NAME_ATTEMPTS = 999     # 同名候选上限：原文件名 + 「(2)」…「(999)」
TEMP_NAME_ATTEMPTS = 8      # 临时文件重名时的最大尝试次数
STALE_PART_AGE = 1800.0     # 启动清理时，只清理这么早以前遗留的临时分片（秒）

# ---------------------------------------------------------------- Win32 常量
_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_DELETE = 0x00010000
_FILE_WRITE_ATTRIBUTES = 0x0100
_FILE_SHARE_READ = 0x00000001
_FILE_SHARE_WRITE = 0x00000002
_FILE_SHARE_DELETE = 0x00000004
_CREATE_NEW = 1
_OPEN_EXISTING = 3
_FILE_ATTRIBUTE_READONLY = 0x00000001
_FILE_ATTRIBUTE_DIRECTORY = 0x00000010
_FILE_ATTRIBUTE_NORMAL = 0x00000080
_FILE_DISPOSITION_INFO_CLASS = 4
_FILE_DISPOSITION_INFO_EX_CLASS = 21
_FILE_BASIC_INFO_CLASS = 0
_FILE_DISPOSITION_FLAG_DELETE = 0x00000001
_FILE_DISPOSITION_FLAG_IGNORE_READONLY_ATTRIBUTE = 0x00000010

_ERROR_FILE_NOT_FOUND = 2
_ERROR_PATH_NOT_FOUND = 3
_ERROR_ACCESS_DENIED = 5
_ERROR_NOT_ENOUGH_MEMORY = 8
_ERROR_WRITE_PROTECT = 19
_ERROR_NOT_READY = 21
_ERROR_SHARING_VIOLATION = 32
_ERROR_LOCK_VIOLATION = 33
_ERROR_HANDLE_DISK_FULL = 39
_ERROR_UNEXP_NET_ERR = 59
_ERROR_NETNAME_DELETED = 64
_ERROR_NETWORK_ACCESS_DENIED = 65
_ERROR_FILE_EXISTS = 80
_ERROR_INVALID_PARAMETER = 87
_ERROR_INVALID_NAME = 123
_ERROR_DISK_FULL = 112
_ERROR_BAD_PATHNAME = 161
_ERROR_ALREADY_EXISTS = 183
_ERROR_FILENAME_EXCED_RANGE = 206
_ERROR_DIRECTORY = 267
_ERROR_IO_DEVICE = 1117

_EPOCH_AS_FILETIME = 116444736000000000   # 1601-01-01 到 1970-01-01（单位 100ns）
_INVALID_HANDLE = ctypes.c_void_p(-1).value

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)


def _bind(func, argtypes, restype):
    func.argtypes = argtypes
    func.restype = restype
    return func


_bind(_k32.CreateFileW,
      [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE], wintypes.HANDLE)
_bind(_k32.ReadFile,
      [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
       ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p], wintypes.BOOL)
_bind(_k32.WriteFile,
      [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
       ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p], wintypes.BOOL)
_bind(_k32.FlushFileBuffers, [wintypes.HANDLE], wintypes.BOOL)
_bind(_k32.SetFilePointerEx,
      [wintypes.HANDLE, ctypes.c_longlong, ctypes.c_void_p, wintypes.DWORD],
      wintypes.BOOL)
_bind(_k32.GetFileInformationByHandle,
      [wintypes.HANDLE, ctypes.c_void_p], wintypes.BOOL)
_bind(_k32.SetFileInformationByHandle,
      [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD],
      wintypes.BOOL)
_bind(_k32.SetFileTime,
      [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
       ctypes.POINTER(wintypes.FILETIME)], wintypes.BOOL)
_bind(_k32.MoveFileExW, [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD],
      wintypes.BOOL)
_bind(_k32.CloseHandle, [wintypes.HANDLE], wintypes.BOOL)
_bind(_k32.GetVolumePathNameW, [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD],
      wintypes.BOOL)


class _BY_HANDLE_FILE_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("dwFileAttributes", wintypes.DWORD),
        ("ftCreationTime", wintypes.FILETIME),
        ("ftLastAccessTime", wintypes.FILETIME),
        ("ftLastWriteTime", wintypes.FILETIME),
        ("dwVolumeSerialNumber", wintypes.DWORD),
        ("nFileSizeHigh", wintypes.DWORD),
        ("nFileSizeLow", wintypes.DWORD),
        ("nNumberOfLinks", wintypes.DWORD),
        ("nFileIndexHigh", wintypes.DWORD),
        ("nFileIndexLow", wintypes.DWORD),
    ]


class _FILE_DISPOSITION_INFO(ctypes.Structure):
    _fields_ = [("DeleteFile", wintypes.BOOLEAN)]


class _FILE_DISPOSITION_INFO_EX(ctypes.Structure):
    _fields_ = [("Flags", wintypes.DWORD)]


class _FILE_BASIC_INFO(ctypes.Structure):
    _fields_ = [
        ("CreationTime", ctypes.c_longlong),
        ("LastAccessTime", ctypes.c_longlong),
        ("LastWriteTime", ctypes.c_longlong),
        ("ChangeTime", ctypes.c_longlong),
        ("FileAttributes", wintypes.DWORD),
    ]


class Win32Failure(OSError):
    """底层 Win32 调用失败，保留原始 Win32 错误码。"""

    def __init__(self, code):
        code = int(code)
        message = ctypes.FormatError(code).strip() or "Win32 error"
        # 注意：OSError.__init__ 在 Windows 上会把 winerror 重置为 None，
        # 所以必须在 super().__init__ 之后再写回 winerror，否则 _classify 认不出错误码。
        super().__init__(code, message)
        self.winerror = code
        self.strerror = message

    def __str__(self):
        return self.strerror or "Win32 error %d" % self.winerror


@dataclass(frozen=True)
class FileSnapshot:
    """句柄级别记录的文件身份与状态，用于「前后一致」比对。"""

    size: int
    mtime_ns: int
    volume: int
    index: int
    attributes: int

    def same_state(self, other):
        return (self.size == other.size and self.mtime_ns == other.mtime_ns
                and self.volume == other.volume and self.index == other.index)


class MoveError(Exception):
    """归档失败。``target`` 是打算放到的位置；``kind`` 是可判定的失败类别。"""

    def __init__(self, message, target="", kind="error"):
        super().__init__(message)
        self.target = target
        self.kind = kind


class TargetExistsError(MoveError):
    """目标位置已存在同名文件，拒绝覆盖。"""

    def __init__(self, message, target=""):
        super().__init__(message, target, kind="exists")


class TargetNameExhaustedError(MoveError):
    """同名候选文件名全部被占用。"""

    def __init__(self, message, target=""):
        super().__init__(message, target, kind="exists")


# ---------------------------------------------------------------- 并发保护
_ALLOC_LOCK = threading.RLock()
# 全局归档串行锁：同一时刻只允许一个移动/归档操作（跨线程、跨目标），
# 避免同一文件被两个线程同时处理，也让退出时可以明确地等待「当前那次移动」。
_MOVE_LOCK = threading.RLock()
_PENDING_TARGETS = set()   # 正在被某线程预留（已选定但尚未发布完成）的目标路径
_ACTIVE_PARTS = set()      # 正在写入的临时分片路径，清理遗留分片时绝不误删


def _key(path):
    return os.path.normcase(os.path.abspath(path))


# ---------------------------------------------------------------- 公共小工具
def _is_invalid_handle(handle):
    return not handle or handle == _INVALID_HANDLE or handle == -1


def _close(handle):
    if handle and not _is_invalid_handle(handle):
        try:
            _k32.CloseHandle(handle)
        except Exception:  # noqa: BLE001
            pass


def _log_cb(log):
    def _emit(msg):
        if log:
            try:
                log(msg)
            except Exception:  # noqa: BLE001
                pass
    return _emit


def _win_path(path):
    """转成 ``\\\\?\\`` 扩展路径，支持接近 / 超过 MAX_PATH 的长路径。"""
    p = os.path.abspath(path)
    if p.startswith("\\\\?\\"):
        return p
    if p.startswith("\\\\"):
        return "\\\\?\\UNC\\" + p[2:]
    return "\\\\?\\" + p


def _volume_root(path):
    """返回 path 所在卷的根路径（同卷比较用）；路径不存在时向上找到最近的已存在祖先。"""
    cur = os.path.abspath(path)
    while cur and not os.path.exists(cur):
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    buf = ctypes.create_unicode_buffer(1024)
    if not _k32.GetVolumePathNameW(cur, buf, len(buf)):
        return None
    return os.path.normcase(buf.value)


def _same_volume(a, b):
    """a、b 是否位于同一个卷。判断失败时返回 False（走更保守的跨卷复制校验路径）。"""
    try:
        ra, rb = _volume_root(a), _volume_root(b)
        return bool(ra) and ra == rb
    except Exception:  # noqa: BLE001
        return False


def _reason_for_code(code):
    """把 Win32 错误码翻译成 (kind, 中文原因)。"""
    code = int(code)
    if code in (_ERROR_SHARING_VIOLATION, _ERROR_LOCK_VIOLATION):
        return "busy", "文件正被其他程序占用或正在写入，请关掉打开它的程序后再试"
    if code in (_ERROR_DISK_FULL, _ERROR_HANDLE_DISK_FULL):
        return "disk_full", "磁盘空间不足，已取消本次归档，原文件未改动"
    if code == _ERROR_ACCESS_DENIED:
        return "denied", "没有权限访问（可能被安全软件、只读介质或账户权限拦截）"
    if code in (_ERROR_NETWORK_ACCESS_DENIED,):
        return "denied", "没有权限访问网络位置（可能连接已断开或被拒绝）"
    if code in (_ERROR_FILE_NOT_FOUND, _ERROR_PATH_NOT_FOUND, _ERROR_DIRECTORY):
        return "missing", "文件或文件夹不存在（可能已被移动、删除，或 U 盘 / 磁盘被拔出）"
    if code in (_ERROR_NOT_READY, _ERROR_WRITE_PROTECT, _ERROR_IO_DEVICE,
                _ERROR_UNEXP_NET_ERR, _ERROR_NETNAME_DELETED):
        return "device", "所在磁盘或网络位置不可用（可能被拔出、未就绪或处于写保护）"
    if code in (_ERROR_INVALID_NAME, _ERROR_FILENAME_EXCED_RANGE,
                _ERROR_INVALID_PARAMETER, _ERROR_BAD_PATHNAME):
        return "path", "文件名或路径无效或过长"
    if code == _ERROR_NOT_ENOUGH_MEMORY:
        return "memory", "系统内存不足"
    return "error", "Windows 错误 %d：%s" % (code, ctypes.FormatError(code).strip())


def _classify(exc):
    """OSError / Win32Failure / 注入的 errno 异常 → (kind, why)。"""
    code = getattr(exc, "winerror", None)
    if code:
        return _reason_for_code(code)
    err = getattr(exc, "errno", None)
    if err == errno.ENOSPC:
        return "disk_full", "磁盘空间不足，已取消本次归档，原文件未改动"
    if err in (errno.EACCES, errno.EPERM):
        return "denied", "没有权限访问（可能被安全软件或权限设置拦截）"
    if err == errno.ENOENT:
        return "missing", "文件或文件夹不存在"
    if err == errno.EEXIST:
        return "exists", "目标位置已存在同名文件"
    if err == errno.EROFS:
        return "device", "所在磁盘处于写保护状态"
    return "error", str(exc) or repr(exc)


# ---------------------------------------------------------------- 句柄与哈希
def _read_some(handle, buf, n):
    got = wintypes.DWORD(0)
    ok = _k32.ReadFile(handle, buf, n, ctypes.byref(got), None)
    if not ok:
        raise Win32Failure(ctypes.get_last_error())
    return int(got.value)


def _write_all(handle, buf, n):
    """把 ``buf`` 的前 ``n`` 字节全部写入句柄（处理部分写入）。"""
    off = 0
    while off < n:
        wrote = wintypes.DWORD(0)
        ok = _k32.WriteFile(handle, ctypes.byref(buf, off), n - off,
                            ctypes.byref(wrote), None)
        if not ok:
            raise Win32Failure(ctypes.get_last_error())
        if wrote.value == 0:
            raise Win32Failure(_ERROR_DISK_FULL)
        off += int(wrote.value)


def _seek(handle, offset=0):
    if not _k32.SetFilePointerEx(handle, int(offset), None, 0):
        raise Win32Failure(ctypes.get_last_error())


def _flush(handle):
    if not _k32.FlushFileBuffers(handle):
        raise Win32Failure(ctypes.get_last_error())


def _snapshot_handle(handle):
    info = _BY_HANDLE_FILE_INFORMATION()
    if not _k32.GetFileInformationByHandle(handle, ctypes.byref(info)):
        raise Win32Failure(ctypes.get_last_error())
    size = (int(info.nFileSizeHigh) << 32) | int(info.nFileSizeLow)
    ft = info.ftLastWriteTime
    ticks = (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)
    mtime_ns = (ticks - _EPOCH_AS_FILETIME) * 100
    index = (int(info.nFileIndexHigh) << 32) | int(info.nFileIndexLow)
    return FileSnapshot(size=size, mtime_ns=mtime_ns,
                        volume=int(info.dwVolumeSerialNumber), index=index,
                        attributes=int(info.dwFileAttributes))


def _copy_and_hash(src_handle, dst_handle):
    """从源句柄整体复制到目标句柄，返回 (写入字节数, 源内容 SHA-256 十六进制)。"""
    _seek(src_handle, 0)
    h = hashlib.sha256()
    total = 0
    buf = ctypes.create_string_buffer(CHUNK)
    while True:
        n = _read_some(src_handle, buf, CHUNK)
        if n == 0:
            break
        h.update(buf.raw[:n])
        _write_all(dst_handle, buf, n)
        total += n
    return total, h.hexdigest()


def _hash_handle(handle):
    """从头到尾分块读取句柄并计算完整 SHA-256，返回 (字节数, 十六进制摘要)。"""
    _seek(handle, 0)
    h = hashlib.sha256()
    total = 0
    buf = ctypes.create_string_buffer(CHUNK)
    while True:
        n = _read_some(handle, buf, CHUNK)
        if n == 0:
            break
        h.update(buf.raw[:n])
        total += n
    _seek(handle, 0)
    return total, h.hexdigest()


def _set_mtime(handle, mtime_ns):
    ticks = int(mtime_ns) // 100 + _EPOCH_AS_FILETIME
    ft = wintypes.FILETIME()
    ft.dwLowDateTime = ticks & 0xFFFFFFFF
    ft.dwHighDateTime = (ticks >> 32) & 0xFFFFFFFF
    if not _k32.SetFileTime(handle, None, None, ctypes.byref(ft)):
        raise Win32Failure(ctypes.get_last_error())


def _open_read(path, retries=3):
    """以只读共享方式打开文件（用于校验刚发布的目标）。"""
    last = 0
    for i in range(max(1, int(retries))):
        handle = _k32.CreateFileW(_win_path(path), _GENERIC_READ, _FILE_SHARE_READ,
                                  None, _OPEN_EXISTING, 0, None)
        if not _is_invalid_handle(handle):
            return handle
        last = ctypes.get_last_error()
        if last in (_ERROR_SHARING_VIOLATION, _ERROR_LOCK_VIOLATION) and i < retries - 1:
            time.sleep(0.05 * (i + 1))
            continue
        break
    raise Win32Failure(last)


def _open_source(path, share_delete=False):
    """独占写权限地打开原文件，返回 (句柄, FileSnapshot)。

    默认共享模式只有 FILE_SHARE_READ：其他程序无法在归档期间写入或删除它；
    跨卷归档请求 DELETE 访问，是为了稍后能在同一句柄上安全地标记删除。
    同卷改名（share_delete=True）时额外允许 FILE_SHARE_DELETE，否则改名会因
    「另一个程序正在使用此文件」而失败；改名完成后会按文件身份重新核对。
    """
    if os.path.islink(path):
        raise MoveError("不支持归档符号链接，已跳过该文件：%s" % path, kind="unsupported")
    share = _FILE_SHARE_READ | (_FILE_SHARE_DELETE if share_delete else 0)
    handle = _k32.CreateFileW(
        _win_path(path),
        _GENERIC_READ | _DELETE | _FILE_WRITE_ATTRIBUTES,
        share, None, _OPEN_EXISTING, 0, None)
    if _is_invalid_handle(handle):
        raise Win32Failure(ctypes.get_last_error())
    try:
        snap = _snapshot_handle(handle)
        if snap.attributes & _FILE_ATTRIBUTE_DIRECTORY:
            raise MoveError("只能归档文件，不能归档文件夹：%s" % path, kind="invalid")
    except Exception:
        _close(handle)
        raise
    return handle, snap


# ---------------------------------------------------------------- 临时文件
def _part_token():
    """临时文件名里的唯一标记（默认 UUID4；测试可替换以模拟重名）。"""
    return uuid.uuid4().hex


def _create_temp(dst_dir):
    """在目标目录里用 CREATE_NEW 创建 UUID 命名的临时文件，返回 (句柄, 路径)。"""
    last = 0
    for _ in range(max(1, int(TEMP_NAME_ATTEMPTS))):
        path = os.path.join(dst_dir, "cdm-%s%s" % (_part_token(), PART_SUFFIX))
        handle = _k32.CreateFileW(
            _win_path(path),
            _GENERIC_READ | _GENERIC_WRITE | _FILE_WRITE_ATTRIBUTES,
            0, None, _CREATE_NEW, _FILE_ATTRIBUTE_NORMAL, None)
        if not _is_invalid_handle(handle):
            with _ALLOC_LOCK:
                _ACTIVE_PARTS.add(_key(path))
            return handle, path
        last = ctypes.get_last_error()
        if last in (_ERROR_FILE_EXISTS, _ERROR_ALREADY_EXISTS):
            continue
        raise Win32Failure(last)
    raise MoveError("临时文件名连续冲突（已尝试 %d 次），无法在目标文件夹创建临时文件：%s"
                    % (TEMP_NAME_ATTEMPTS, dst_dir), os.path.join(dst_dir, ""), kind="temp_conflict")


def _remove_part(path, log=None):
    """删除临时分片；失败时重试几次并记录，不抛异常。"""
    for i in range(6):
        try:
            os.remove(path)
            return True
        except FileNotFoundError:
            return True
        except OSError as exc:
            if i < 5 and getattr(exc, "winerror", None) in (
                    _ERROR_SHARING_VIOLATION, _ERROR_LOCK_VIOLATION, _ERROR_ACCESS_DENIED):
                time.sleep(0.06 * (i + 1))
                continue
            _log_cb(log)("警告：清理临时文件失败 %s：%s" % (path, exc))
            return False
    return False


# ---------------------------------------------------------------- 文件名分配
def _candidates(filename, limit):
    """依次产出：名字.pdf、名字 (2).pdf、名字 (3).pdf …（共 limit 个候选）。"""
    yield filename
    stem, ext = os.path.splitext(filename)
    for i in range(2, max(1, int(limit)) + 1):
        yield "%s (%d)%s" % (stem, i, ext)


def unique_target(dst_dir, filename, max_attempts=None):
    """返回第一个尚不存在的候选路径；候选全部被占用时抛 :class:`TargetNameExhaustedError`。

    仅做查询（用于界面/自检）；真正发布时 :func:`archive_to` 会重新预留并以
    原子改名判定，绝不覆盖被其他线程/进程抢先创建的同名文件。
    """
    limit = MAX_NAME_ATTEMPTS if max_attempts is None else int(max_attempts)
    dst_dir = os.path.abspath(dst_dir)
    for name in _candidates(filename, limit):
        cand = os.path.join(dst_dir, name)
        if not os.path.lexists(cand):
            return cand
    raise TargetNameExhaustedError(
        "目标文件夹里同名文件太多（已尝试 %d 个文件名），未归档：%s"
        % (limit, os.path.join(dst_dir, filename)),
        os.path.join(dst_dir, filename))


def _reserve_target(dst_dir, filename, max_attempts=None):
    """在进程内预留一个不重名的候选目标；并发线程不会拿到同一个名字。"""
    limit = MAX_NAME_ATTEMPTS if max_attempts is None else int(max_attempts)
    dst_dir = os.path.abspath(dst_dir)
    with _ALLOC_LOCK:
        for name in _candidates(filename, limit):
            cand = os.path.join(dst_dir, name)
            key = _key(cand)
            if key in _PENDING_TARGETS:
                continue
            if os.path.lexists(cand):
                continue
            _PENDING_TARGETS.add(key)
            return cand
    raise TargetNameExhaustedError(
        "目标文件夹里同名文件太多（已尝试 %d 个文件名），未归档：%s"
        % (limit, os.path.join(dst_dir, filename)),
        os.path.join(dst_dir, filename))


def _reserve_exact(target):
    target = os.path.abspath(target)
    key = _key(target)
    with _ALLOC_LOCK:
        if key in _PENDING_TARGETS or os.path.lexists(target):
            raise TargetExistsError("目标位置已存在同名文件，已拒绝覆盖：%s" % target, target)
        _PENDING_TARGETS.add(key)
    return target


def _release_target(target):
    if not target:
        return
    with _ALLOC_LOCK:
        _PENDING_TARGETS.discard(_key(target))


# ---------------------------------------------------------------- 发布与删除
def _publish_no_replace(temp_path, target_path):
    """原子改名发布：目标已存在时失败（FileExistsError），绝不覆盖。"""
    ok = _k32.MoveFileExW(_win_path(temp_path), _win_path(target_path), 0)
    if ok:
        return
    code = ctypes.get_last_error()
    if code in (_ERROR_FILE_EXISTS, _ERROR_ALREADY_EXISTS):
        raise FileExistsError(errno.EEXIST, "目标文件已存在", target_path)
    if code == _ERROR_ACCESS_DENIED and os.path.lexists(target_path):
        raise FileExistsError(errno.EEXIST, "目标文件已存在", target_path)
    raise Win32Failure(code)


def _mark_delete_pending(handle, snap):
    """在源句柄上标记「关闭句柄即删除」。成功返回 0，失败返回 Win32 错误码。"""
    ex = _FILE_DISPOSITION_INFO_EX(
        _FILE_DISPOSITION_FLAG_DELETE | _FILE_DISPOSITION_FLAG_IGNORE_READONLY_ATTRIBUTE)
    if _k32.SetFileInformationByHandle(handle, _FILE_DISPOSITION_INFO_EX_CLASS,
                                       ctypes.byref(ex), ctypes.sizeof(ex)):
        return 0
    basic = _FILE_DISPOSITION_INFO(True)
    if _k32.SetFileInformationByHandle(handle, _FILE_DISPOSITION_INFO_CLASS,
                                       ctypes.byref(basic), ctypes.sizeof(basic)):
        return 0
    return ctypes.get_last_error()


def _set_attributes(handle, attributes):
    info = _FILE_BASIC_INFO(0, 0, 0, 0, int(attributes))
    return bool(_k32.SetFileInformationByHandle(handle, _FILE_BASIC_INFO_CLASS,
                                                ctypes.byref(info), ctypes.sizeof(info)))


def _delete_source_by_handle(handle, snap, delay=HIDE_DELAY, retries=RETRIES):
    """只在已校验通过的源句柄上提交删除；被占用/无权限时返回错误码（源文件保留）。"""
    attempts = max(1, int(retries))
    last = 0
    cleared_readonly = False
    for i in range(attempts):
        code = _mark_delete_pending(handle, snap)
        if code == 0:
            return 0
        last = code
        if (code == _ERROR_ACCESS_DENIED and not cleared_readonly
                and snap.attributes & _FILE_ATTRIBUTE_READONLY):
            # 老系统不支持 FILE_DISPOSITION_INFO_EX 时：临时去掉只读属性再试
            if _set_attributes(handle, snap.attributes & ~_FILE_ATTRIBUTE_READONLY):
                cleared_readonly = True
                continue
        if code not in (_ERROR_SHARING_VIOLATION, _ERROR_LOCK_VIOLATION,
                        _ERROR_ACCESS_DENIED):
            break
        if i < attempts - 1:
            time.sleep(delay if i == 0 and delay > 0 else 0.15 + 0.12 * i)
    if cleared_readonly:
        _set_attributes(handle, snap.attributes)
    return last


def _rollback_target(path, log=None):
    """撤销本次刚发布的目标文件（只删我们自己原子发布的那一个）。"""
    emit = _log_cb(log)
    for i in range(8):
        try:
            os.remove(path)
            return True
        except FileNotFoundError:
            return True
        except OSError as exc:
            if i < 7 and getattr(exc, "winerror", None) in (
                    _ERROR_SHARING_VIOLATION, _ERROR_LOCK_VIOLATION, _ERROR_ACCESS_DENIED):
                time.sleep(0.08 * (i + 1))
                continue
            emit("警告：撤销目标文件失败 %s：%s" % (path, exc))
            return False
    return False


# ---------------------------------------------------------------- 同卷改名
def _verify_renamed_source(published, src_handle, src_snap):
    """改名后核对：发布路径上的文件与打开时记录的源文件是同一个（卷/文件索引/size/mtime）。"""
    try:
        snap = _snapshot_handle(src_handle)
        if not src_snap.same_state(snap):
            return False
        # 源句柄仍以「共享读+删」持有，这里必须同样允许共享写/删，否则打不开
        handle = _k32.CreateFileW(
            _win_path(published), _GENERIC_READ,
            _FILE_SHARE_READ | _FILE_SHARE_WRITE | _FILE_SHARE_DELETE,
            None, _OPEN_EXISTING, 0, None)
        if _is_invalid_handle(handle):
            return False
        try:
            now = _snapshot_handle(handle)
        finally:
            _close(handle)
    except OSError:
        return False
    return (now.volume == src_snap.volume and now.index == src_snap.index
            and now.size == src_snap.size and now.mtime_ns == src_snap.mtime_ns)


def _archive_rename_same_volume(src, dst_dir, filename, exact_target,
                                src_handle, src_snap, emit):
    """同卷归档：用不覆盖目标的 os.rename 直接改名，不复制数据、不产生临时分片。

    os.rename 在 Windows 上目标已存在时抛 FileExistsError，绝不会覆盖；
    重名时按候选名逐个尝试顺延。改名后按文件身份复核，不一致就把文件移回原处。
    """
    if exact_target is not None:
        reserved = _reserve_exact(exact_target)
        try:
            os.rename(src, reserved)
        except FileExistsError as exc:
            raise TargetExistsError("目标位置已存在同名文件，已拒绝覆盖：%s" % exact_target,
                                    exact_target) from exc
        except OSError as exc:
            if os.path.lexists(reserved) and os.path.lexists(src):
                raise TargetExistsError("目标位置已存在同名文件，已拒绝覆盖：%s" % exact_target,
                                        exact_target) from exc
            kind, why = _classify(exc)
            raise MoveError("同盘移动原文件失败：%s，原文件未改动" % why, reserved,
                            kind=kind) from exc
        finally:
            _release_target(reserved)
        published = reserved
    else:
        while True:
            reserved = _reserve_target(dst_dir, filename)
            try:
                os.rename(src, reserved)
            except FileExistsError:
                # 被其他线程/进程抢先占用该名字：让出并顺延下一个候选
                _release_target(reserved)
                continue
            except OSError as exc:
                _release_target(reserved)
                if os.path.lexists(reserved) and os.path.lexists(src):
                    continue
                kind, why = _classify(exc)
                raise MoveError("同盘移动原文件失败：%s，原文件未改动" % why, reserved,
                                kind=kind) from exc
            published = reserved
            _release_target(reserved)
            break

    if not _verify_renamed_source(published, src_handle, src_snap):
        # 改名后核对不一致：撤销本次改名，把文件移回原位置（不覆盖原路径上新出现的文件）
        warning = ""
        try:
            if os.path.isfile(published) and not os.path.lexists(src):
                os.rename(published, src)
            else:
                warning = "；警告：无法自动移回原位置，请手动检查 %s" % published
        except OSError as exc:
            warning = ("；警告：移回原位置失败（%s），请手动把 %s 移回 %s"
                       % (exc, published, src))
        raise MoveError("移动后核对源文件状态不一致，已撤销本次移动" + warning,
                        published, kind="changed")

    emit("归档成功（同盘改名）：%s -> %s｜%d 字节" % (src, published, src_snap.size))
    return published


# ---------------------------------------------------------------- 核心实现
def _archive_impl(src, dst_dir, filename, exact_target=None,
                  delay=HIDE_DELAY, retries=RETRIES, log=None):
    emit = _log_cb(log)
    src = os.path.abspath(src)
    dst_dir = os.path.abspath(dst_dir)
    if not filename:
        filename = os.path.basename(src)
    if filename in (".", "..") or os.path.basename(filename) != filename:
        raise MoveError("非法的目标文件名：%r" % (filename,),
                        exact_target or os.path.join(dst_dir, str(filename)), kind="invalid")
    fallback = os.path.abspath(exact_target) if exact_target else os.path.join(dst_dir, filename)
    exact_target = os.path.abspath(exact_target) if exact_target else None

    src_handle = None
    temp_handle = None
    part = None
    published = None
    reserved = None
    src_snap = None
    same_volume = _same_volume(src, dst_dir)

    try:
        emit("归档开始：%s -> %s" % (src, fallback))
        # 1) 加锁打开源文件（写被挡住，拿到的就是当前最新内容）
        try:
            src_handle, src_snap = _open_source(src, share_delete=same_volume)
        except MoveError as exc:
            exc.target = fallback
            raise
        except OSError as exc:
            kind, why = _classify(exc)
            raise MoveError("无法打开原文件：%s" % why, fallback, kind=kind) from exc

        # 2) 准备目标目录
        try:
            os.makedirs(dst_dir, exist_ok=True)
        except OSError as exc:
            kind, why = _classify(exc)
            raise MoveError("无法创建目标文件夹「%s」：%s，原文件未改动" % (dst_dir, why),
                            fallback, kind=kind) from exc
        if not os.path.isdir(dst_dir):
            raise MoveError("目标位置不是文件夹或无法访问：%s，原文件未改动" % dst_dir,
                            fallback, kind="missing")
        if exact_target is not None and os.path.lexists(exact_target):
            raise TargetExistsError("目标位置已存在同名文件，已拒绝覆盖：%s" % exact_target,
                                    exact_target)

        # 2.5) 同卷：直接原子改名，不复制数据
        if same_volume:
            return _archive_rename_same_volume(src, dst_dir, filename, exact_target,
                                               src_handle, src_snap, emit)

        # 3) 跨卷：目标目录内创建唯一临时文件
        try:
            temp_handle, part = _create_temp(dst_dir)
        except OSError as exc:
            kind, why = _classify(exc)
            raise MoveError("无法在目标文件夹创建临时文件：%s，原文件未改动" % why,
                            fallback, kind=kind) from exc

        # 4) 复制并同时计算源文件 SHA-256
        try:
            copied, sha_src = _copy_and_hash(src_handle, temp_handle)
            if copied != src_snap.size:
                raise MoveError(
                    "复制过程中源文件大小发生变化（应为 %d 字节，实际读到 %d 字节），已取消归档并保留原文件"
                    % (src_snap.size, copied), fallback, kind="changed")
            _flush(temp_handle)
            snap_mid = _snapshot_handle(src_handle)
            if not src_snap.same_state(snap_mid):
                raise MoveError("复制过程中源文件发生变化，已取消归档并保留原文件，请稍后重试",
                                fallback, kind="changed")
            temp_size, sha_temp = _hash_handle(temp_handle)
        except MoveError:
            raise
        except OSError as exc:
            kind, why = _classify(exc)
            raise MoveError("复制到目标位置失败：%s，已撤销临时文件并保留原文件" % why,
                            fallback, kind=kind) from exc

        # 5) 读回临时文件校验
        if temp_size != src_snap.size or sha_temp != sha_src:
            raise MoveError(
                "复制后完整性校验失败（源 %d 字节 / 临时文件 %d 字节，SHA-256 不一致：%s ≠ %s），原文件未改动"
                % (src_snap.size, temp_size, sha_src, sha_temp), fallback, kind="verify")
        emit("归档：复制校验通过｜%s｜%d 字节｜SHA-256 %s" % (src, src_snap.size, sha_src))

        # 保留原修改时间（仅元数据，失败只告警）
        try:
            _set_mtime(temp_handle, src_snap.mtime_ns)
        except Exception as exc:  # noqa: BLE001
            emit("归档：保留修改时间失败（忽略）：%r" % (exc,))
        _close(temp_handle)
        temp_handle = None

        # 6) 原子发布（不覆盖已有文件）
        if exact_target is not None:
            reserved = _reserve_exact(exact_target)
            try:
                _publish_no_replace(part, exact_target)
            except FileExistsError as exc:
                raise TargetExistsError("目标位置已存在同名文件，已拒绝覆盖：%s" % exact_target,
                                        exact_target) from exc
            except OSError as exc:
                if os.path.lexists(exact_target):
                    raise TargetExistsError("目标位置已存在同名文件，已拒绝覆盖：%s" % exact_target,
                                            exact_target) from exc
                kind, why = _classify(exc)
                raise MoveError("发布目标文件失败：%s" % why, exact_target, kind=kind) from exc
            published = exact_target
            _release_target(reserved)
            reserved = None
        else:
            while True:
                reserved = _reserve_target(dst_dir, filename)
                try:
                    _publish_no_replace(part, reserved)
                except FileExistsError:
                    # 被其他进程抢先创建：让出该名字，顺延下一个候选
                    _release_target(reserved)
                    reserved = None
                    continue
                except OSError as exc:
                    if os.path.lexists(reserved):
                        _release_target(reserved)
                        reserved = None
                        continue
                    kind, why = _classify(exc)
                    raise MoveError("发布目标文件失败：%s" % why, reserved, kind=kind) from exc
                published = reserved
                _release_target(reserved)
                reserved = None
                break

        # 7) 发布后重新打开正式目标做全量 SHA-256 校验
        try:
            pub_handle = _open_read(published)
            try:
                pub_size, sha_pub = _hash_handle(pub_handle)
            finally:
                _close(pub_handle)
        except OSError as exc:
            kind, why = _classify(exc)
            raise MoveError("发布后无法重新打开目标文件校验：%s" % why, published,
                            kind="verify") from exc
        if pub_size != src_snap.size or sha_pub != sha_src:
            raise MoveError(
                "发布后目标文件校验失败（源 %d 字节 / 目标 %d 字节，SHA-256 不一致），已撤销目标文件并保留原文件"
                % (src_snap.size, pub_size), published, kind="verify")

        # 8) 删除前再次核对源文件状态与内容（第二遍全量 SHA-256）
        try:
            snap_after = _snapshot_handle(src_handle)
            rsize, sha_src2 = _hash_handle(src_handle)
        except OSError as exc:
            kind, why = _classify(exc)
            raise MoveError("删除前复查源文件失败：%s，已撤销目标文件并保留原文件" % why,
                            published, kind=kind) from exc
        if (not src_snap.same_state(snap_after) or rsize != src_snap.size
                or sha_src2 != sha_src):
            raise MoveError("源文件在复制后被修改（内容或状态与复制时不一致），已撤销目标文件并保留原文件，请稍后重试",
                            published, kind="changed")

        # 9) 独立步骤：在已校验的源句柄上提交删除
        code = _delete_source_by_handle(src_handle, src_snap, delay=delay, retries=retries)
        if code != 0:
            kind, why = _reason_for_code(code)
            if code in (_ERROR_SHARING_VIOLATION, _ERROR_LOCK_VIOLATION):
                kind = "busy"
            raise MoveError("无法删除原文件（%s），已撤销目标文件并保留原文件：%s"
                            % (why, src), published, kind=kind)

        # 删除已提交：从此不再回滚目标文件
        result = published
        published = None
        _close(src_handle)
        src_handle = None
        emit("归档成功：%s -> %s｜%d 字节｜SHA-256 %s" % (src, result, src_snap.size, sha_src))
        if os.path.lexists(src):
            emit("归档：原文件已提交删除（其他程序仍持有其句柄时，会在句柄关闭后自动消失）：%s" % src)
        return result

    except Exception as exc:  # noqa: BLE001
        warning = ""
        if published is not None:
            if not _rollback_target(published, log):
                warning = ("；警告：未能自动撤销目标副本 %s，请手动检查并删除" % published)
        if isinstance(exc, MoveError):
            if warning:
                raise type(exc)(str(exc) + warning, exc.target, kind=exc.kind) from exc
            raise
        kind, why = _classify(exc) if isinstance(exc, OSError) else ("error", repr(exc))
        target = published or reserved or fallback
        raise MoveError("归档过程中出现异常：%s，已撤销临时文件并保留原文件%s"
                        % (why, warning), target, kind=kind) from exc
    finally:
        _close(temp_handle)
        _close(src_handle)
        if part is not None:
            if os.path.lexists(part):
                _remove_part(part, log)
            with _ALLOC_LOCK:
                _ACTIVE_PARTS.discard(_key(part))
        if reserved is not None:
            _release_target(reserved)


# ---------------------------------------------------------------- 对外接口
def move(src, target, delay=HIDE_DELAY, retries=RETRIES, log=None):
    """把 ``src`` 安全归档到精确路径 ``target``。

    目标已存在时抛 :class:`TargetExistsError`，绝不覆盖；任何失败都保留原文件。
    返回实际写入的目标路径。
    """
    target = os.path.abspath(target)
    with _MOVE_LOCK:
        return _archive_impl(src, os.path.dirname(target) or ".", os.path.basename(target),
                             exact_target=target, delay=delay, retries=retries, log=log)


def archive_to(src, dst_dir, filename=None, delay=HIDE_DELAY, retries=RETRIES, log=None):
    """把 ``src`` 安全归档进 ``dst_dir``，自动顺延重名文件，返回最终目标路径。"""
    if filename is None:
        filename = os.path.basename(os.path.abspath(src))
    with _MOVE_LOCK:
        return _archive_impl(src, dst_dir, filename, exact_target=None,
                             delay=delay, retries=retries, log=log)


def cleanup_stale_parts(dirs, min_age=STALE_PART_AGE, log=None):
    """删除上次异常退出遗留的临时分片（只删足够旧、且当前没有线程在写的）。返回删除数量。"""
    emit = _log_cb(log)
    removed = 0
    now = time.time()
    seen = set()
    with _ALLOC_LOCK:
        active = set(_ACTIVE_PARTS)
    for folder in dirs or []:
        try:
            it = os.scandir(folder)
        except OSError:
            continue
        with it:
            for entry in it:
                if not entry.name.endswith(PART_SUFFIX):
                    continue
                try:
                    full = os.path.abspath(entry.path)
                except OSError:
                    continue
                key = _key(full)
                if key in seen or key in active:
                    continue
                seen.add(key)
                try:
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    st = entry.stat(follow_symlinks=False)
                    if now - st.st_mtime < float(min_age):
                        continue
                    os.remove(full)
                    removed += 1
                    emit("清理遗留临时文件：%s" % full)
                except OSError:
                    continue
    return removed
