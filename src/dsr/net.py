# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""轻量 HTTP(S) 客户端：走 Windows 自带的 WinHTTP，省掉 urllib/ssl 的常驻内存。

只用标准库 ctypes。WinHTTP 不可用或请求出错时，自动退回 urllib.request
（那时才导入 urllib/ssl，平时不占内存）。同一套接口供更新检查、插件信息、
更新公告和安装包下载使用。
"""
from __future__ import annotations

import ctypes
import re
from ctypes import wintypes

_UA = "classDesktopManager-updater/1.0"

_WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY = 4      # Win8.1+：跟随系统代理设置
_WINHTTP_ACCESS_TYPE_DEFAULT_PROXY = 0
_WINHTTP_FLAG_SECURE = 0x00800000
_WINHTTP_QUERY_STATUS_CODE = 19
_WINHTTP_QUERY_FLAG_NUMBER = 0x20000000
_WINHTTP_OPTION_URL = 111
_WINHTTP_QUERY_LOCATION = 33
_WINHTTP_OPTION_DISABLE_FEATURE = 63
_WINHTTP_DISABLE_REDIRECTS = 0x00000002
_WINHTTP_MAX_REDIRECTS = 6

_winhttp = None
_api_ready = False


def _api():
    """按需加载 winhttp.dll 并绑定函数原型（只做一次）。"""
    global _winhttp, _api_ready
    if _api_ready:
        return _winhttp
    _api_ready = True
    try:
        w = ctypes.WinDLL("winhttp", use_last_error=True)
        w.WinHttpOpen.restype = wintypes.HANDLE
        w.WinHttpOpen.argtypes = [wintypes.LPCWSTR, wintypes.DWORD,
                                  wintypes.LPCWSTR, wintypes.LPCWSTR,
                                  wintypes.DWORD]
        w.WinHttpConnect.restype = wintypes.HANDLE
        w.WinHttpConnect.argtypes = [wintypes.HANDLE, wintypes.LPCWSTR,
                                     wintypes.WORD, wintypes.DWORD]
        w.WinHttpOpenRequest.restype = wintypes.HANDLE
        w.WinHttpOpenRequest.argtypes = [
            wintypes.HANDLE, wintypes.LPCWSTR, wintypes.LPCWSTR,
            wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p,
            wintypes.DWORD]
        w.WinHttpSendRequest.argtypes = [wintypes.HANDLE, wintypes.LPCWSTR,
                                         wintypes.DWORD, ctypes.c_void_p,
                                         wintypes.DWORD, wintypes.DWORD,
                                         ctypes.c_void_p]
        w.WinHttpSendRequest.restype = wintypes.BOOL
        w.WinHttpReceiveResponse.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
        w.WinHttpReceiveResponse.restype = wintypes.BOOL
        w.WinHttpQueryHeaders.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                          wintypes.LPCWSTR, ctypes.c_void_p,
                                          ctypes.POINTER(wintypes.DWORD),
                                          ctypes.c_void_p]
        w.WinHttpQueryHeaders.restype = wintypes.BOOL
        w.WinHttpReadData.argtypes = [wintypes.HANDLE, ctypes.c_void_p,
                                      wintypes.DWORD,
                                      ctypes.POINTER(wintypes.DWORD)]
        w.WinHttpReadData.restype = wintypes.BOOL
        w.WinHttpSetTimeouts.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                         ctypes.c_int, ctypes.c_int,
                                         ctypes.c_int]
        w.WinHttpSetTimeouts.restype = wintypes.BOOL
        w.WinHttpQueryOption.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                         ctypes.c_void_p,
                                         ctypes.POINTER(wintypes.DWORD)]
        w.WinHttpQueryOption.restype = wintypes.BOOL
        w.WinHttpSetOption.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                       ctypes.c_void_p, wintypes.DWORD]
        w.WinHttpSetOption.restype = wintypes.BOOL
        w.WinHttpCloseHandle.argtypes = [wintypes.HANDLE]
        w.WinHttpCloseHandle.restype = wintypes.BOOL
        # 关闭 WinHTTP 的自动重定向，自己逐跳跟随，这样才能拿到最终地址
        _api.disable = ctypes.c_ulong(_WINHTTP_DISABLE_REDIRECTS)
        _winhttp = w
    except Exception:
        _winhttp = None
    return _winhttp


def _split_url(url):
    """拆出 (scheme, host, port, path_with_query)，不依赖 urllib.parse。"""
    m = _URL_RE.match(str(url or "").strip())
    if not m:
        raise ValueError("不支持的地址：%r" % (url,))
    scheme = m.group("scheme").lower()
    host = m.group("host")
    port = int(m.group("port") or (443 if scheme == "https" else 80))
    path = m.group("path") or "/"
    query = m.group("query")
    if query:
        path = path + "?" + query
    return scheme, host, port, path


_URL_RE = re.compile(
    r"^(?P<scheme>https?)://(?P<host>[A-Za-z0-9.\-]+)(?::(?P<port>\d+))?"
    r"(?P<path>/[^?#]*)?(?:\?(?P<query>[^#]*))?(?:#.*)?$")


def _redirect_target(current, location):
    """把 Location 解析成绝对地址（只处理常见的绝对/根路径/相对路径）。"""
    if not location:
        return None
    loc = location.strip()
    if loc.startswith(("http://", "https://")):
        return loc
    scheme, host, port, _path = _split_url(current)
    default_port = 443 if scheme == "https" else 80
    origin = "%s://%s%s" % (scheme, host, "" if port == default_port else ":%d" % port)
    if loc.startswith("//"):
        return scheme + ":" + loc
    if loc.startswith("/"):
        return origin + loc
    base = current.split("#", 1)[0]
    if "?" in base:
        base = base.split("?", 1)[0]
    return base.rsplit("/", 1)[0] + "/" + loc


def _query_location(w, req):
    try:
        buf = ctypes.create_unicode_buffer(4096)
        n = wintypes.DWORD(4096)
        if w.WinHttpQueryHeaders(req, _WINHTTP_QUERY_LOCATION, None, buf,
                                 ctypes.byref(n), None):
            return buf.value
    except Exception:
        pass
    return ""


def _winhttp_get(url, headers, timeout, sink, max_bytes):
    w = _api()
    if w is None:
        raise OSError("WinHTTP 不可用")
    scheme, host, port, path = _split_url(url)
    session = w.WinHttpOpen(_UA, _WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY,
                            None, None, 0)
    if not session:
        session = w.WinHttpOpen(_UA, _WINHTTP_ACCESS_TYPE_DEFAULT_PROXY,
                                None, None, 0)
    if not session:
        raise OSError("WinHttpOpen 失败")
    conn_key = None
    conn = req = None
    try:
        ms = max(1, int(timeout * 1000))
        w.WinHttpSetTimeouts(session, ms, ms, ms, ms)
        hdr = "".join("%s: %s\r\n" % (k, v) for k, v in (headers or {}).items())
        final = url
        for _hop in range(_WINHTTP_MAX_REDIRECTS + 1):
            scheme, host, port, path = _split_url(final)
            key = (scheme, host.lower(), port)
            if key != conn_key:
                if conn:
                    w.WinHttpCloseHandle(conn)
                    conn = None
                conn = w.WinHttpConnect(session, host, port, 0)
                if not conn:
                    raise OSError("WinHttpConnect 失败")
                if conn_key is not None and conn_key[1] != host.lower():
                    hdr = ""      # 跨域重定向时不带自定义头
                conn_key = key
            flags = _WINHTTP_FLAG_SECURE if scheme == "https" else 0
            req = w.WinHttpOpenRequest(conn, "GET", path, None, None, None, flags)
            if not req:
                raise OSError("WinHttpOpenRequest 失败")
            try:
                w.WinHttpSetOption(req, _WINHTTP_OPTION_DISABLE_FEATURE,
                                   ctypes.byref(_api.disable),
                                   ctypes.sizeof(_api.disable))
            except Exception:
                pass
            if not w.WinHttpSendRequest(req, hdr or None, len(hdr), None, 0, 0, 0):
                raise OSError("WinHttpSendRequest 失败：%s" % ctypes.get_last_error())
            if not w.WinHttpReceiveResponse(req, None):
                raise OSError("WinHttpReceiveResponse 失败：%s" % ctypes.get_last_error())
            status = wintypes.DWORD(0)
            slen = wintypes.DWORD(4)
            w.WinHttpQueryHeaders(req, _WINHTTP_QUERY_STATUS_CODE
                                  | _WINHTTP_QUERY_FLAG_NUMBER, None,
                                  ctypes.byref(status), ctypes.byref(slen), None)
            if int(status.value) in (301, 302, 303, 307, 308):
                nxt = _redirect_target(final, _query_location(w, req))
                w.WinHttpCloseHandle(req)
                req = None
                if not nxt or nxt == final:
                    raise OSError("重定向地址无效")
                final = nxt
                continue
            chunks = []
            total = 0
            buf = ctypes.create_string_buffer(256 * 1024)
            while True:
                got = wintypes.DWORD(0)
                if not w.WinHttpReadData(req, buf, len(buf), ctypes.byref(got)):
                    raise OSError("WinHttpReadData 失败：%s" % ctypes.get_last_error())
                if got.value == 0:
                    break
                total += got.value
                if total > max_bytes:
                    raise OSError("响应过大")
                piece = buf.raw[:got.value]
                if sink is not None:
                    sink.write(piece)
                else:
                    chunks.append(piece)
            body = None if sink is not None else b"".join(chunks)
            return int(status.value), body, final
        raise OSError("重定向次数过多")
        hdr = "".join("%s: %s\r\n" % (k, v) for k, v in (headers or {}).items())
        final = url
        for _hop in range(_WINHTTP_MAX_REDIRECTS + 1):
            scheme, host, port, path = _split_url(final)
            flags = _WINHTTP_FLAG_SECURE if scheme == "https" else 0
            req = w.WinHttpOpenRequest(conn, "GET", path, None, None, None, flags)
            if not req:
                raise OSError("WinHttpOpenRequest 失败")
            try:
                w.WinHttpSetOption(req, _WINHTTP_OPTION_DISABLE_FEATURE,
                                   ctypes.byref(_api.disable),
                                   ctypes.sizeof(_api.disable))
            except Exception:
                pass
            if not w.WinHttpSendRequest(req, hdr or None, len(hdr), None, 0, 0, 0):
                raise OSError("WinHttpSendRequest 失败：%s" % ctypes.get_last_error())
            if not w.WinHttpReceiveResponse(req, None):
                raise OSError("WinHttpReceiveResponse 失败：%s" % ctypes.get_last_error())
            status = wintypes.DWORD(0)
            slen = wintypes.DWORD(4)
            w.WinHttpQueryHeaders(req, _WINHTTP_QUERY_STATUS_CODE
                                  | _WINHTTP_QUERY_FLAG_NUMBER, None,
                                  ctypes.byref(status), ctypes.byref(slen), None)
            if int(status.value) in (301, 302, 303, 307, 308):
                nxt = _redirect_target(final, _query_location(w, req))
                w.WinHttpCloseHandle(req)
                req = None
                if not nxt or nxt == final:
                    raise OSError("重定向地址无效")
                final = nxt
                if host.lower() != _split_url(final)[1].lower():
                    # 跨域重定向（如 Release 资源跳到 objects.githubusercontent.com）：
                    # 重新建连接；跨域时不带自定义头，和浏览器的做法一致
                    w.WinHttpCloseHandle(conn)
                    conn = None
                    _s2, host2, port2, _p2 = _split_url(final)
                    conn = w.WinHttpConnect(session, host2, port2, 0)
                    if not conn:
                        raise OSError("WinHttpConnect 失败")
                    hdr = ""
                continue
            chunks = []
            total = 0
            buf = ctypes.create_string_buffer(256 * 1024)
            while True:
                got = wintypes.DWORD(0)
                if not w.WinHttpReadData(req, buf, len(buf), ctypes.byref(got)):
                    raise OSError("WinHttpReadData 失败：%s" % ctypes.get_last_error())
                if got.value == 0:
                    break
                total += got.value
                if total > max_bytes:
                    raise OSError("响应过大")
                piece = buf.raw[:got.value]
                if sink is not None:
                    sink.write(piece)
                else:
                    chunks.append(piece)
            body = None if sink is not None else b"".join(chunks)
            return int(status.value), body, final
        raise OSError("重定向次数过多")
    finally:
        for h in (req, conn, session):
            if h:
                try:
                    w.WinHttpCloseHandle(h)
                except Exception:
                    pass


def _urllib_get(url, headers, timeout, sink, max_bytes):
    """兜底：urllib.request（只在 WinHTTP 这条路走不通时才导入 ssl/http 等）。"""
    import urllib.request
    r = urllib.request.Request(url, headers=dict(headers or {}))
    with urllib.request.urlopen(r, timeout=timeout) as resp:
        status = int(getattr(resp, "status", 200) or 200)
        final = resp.geturl() or url
        if sink is not None:
            while True:
                piece = resp.read(256 * 1024)
                if not piece:
                    break
                sink.write(piece)
            return status, None, final
        data = resp.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise OSError("响应过大")
        return status, data, final


def http_get(url, headers=None, timeout=15, sink=None,
             max_bytes=8 * 1024 * 1024):
    """GET 一个地址，返回 (状态码, 响应体 bytes 或 None(写进了 sink), 最终地址)。

    非 2xx 不抛异常，由调用方判断；连接/超时/协议错误才抛 OSError。
    WinHTTP 失败时自动改用 urllib.request 重试一次。
    """
    if not headers:
        headers = {"User-Agent": _UA}
    try:
        return _winhttp_get(url, headers, timeout, sink, max_bytes)
    except Exception:
        pass
    if sink is not None:
        # 兜底前把已经写入的部分清掉，避免追加成半个文件
        try:
            sink.seek(0)
            sink.truncate(0)
        except Exception:
            pass
    return _urllib_get(url, headers, timeout, sink, max_bytes)
