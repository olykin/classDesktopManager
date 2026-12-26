# -*- coding: utf-8 -*-
"""第 8 项：net.py 删除 _winhttp_get 中 raise 之后的重复死代码；urllib 兜底写 sink 也限制 max_bytes。"""
import inspect
import io
import urllib.request

import pytest

from dsr import net


def test_winhttp_get_has_no_dead_loop_after_redirect_raise():
    src = inspect.getsource(net._winhttp_get)
    assert src.count("重定向次数过多") == 1
    after_raise = src.split('raise OSError("重定向次数过多")', 1)[1]
    # raise 之后除了 finally 清理，不应再有任何请求/读取逻辑的重复副本
    after_raise_code = after_raise.split("finally:", 1)[0]
    assert "WinHttpOpenRequest" not in after_raise_code
    assert "WinHttpSendRequest" not in after_raise_code
    assert after_raise_code.strip() == ""


class FakeResp:
    def __init__(self, chunks, status=200, url="https://example.test/file.bin"):
        self._chunks = list(chunks)
        self.status = status
        self._url = url

    def read(self, n=-1):
        if not self._chunks:
            return b""
        return self._chunks.pop(0)

    def geturl(self):
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _use_fake_urlopen(monkeypatch, resp):
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: resp)


def test_urllib_fallback_sink_rejects_body_over_max_bytes(monkeypatch):
    _use_fake_urlopen(monkeypatch, FakeResp([b"a" * 6, b"b" * 6, b"c" * 6]))
    sink = io.BytesIO()
    with pytest.raises(OSError):
        net._urllib_get("https://example.test/file.bin", {}, 5, sink, 10)
    # 超限后不能再往 sink 里写更多数据（最多只写到限额以内）
    assert sink.tell() <= 10


def test_urllib_fallback_sink_allows_body_within_limit(monkeypatch):
    _use_fake_urlopen(monkeypatch, FakeResp([b"abc", b"def"]))
    sink = io.BytesIO()
    status, body, final = net._urllib_get("https://example.test/file.bin", {}, 5, sink, 10)
    assert status == 200 and body is None
    assert sink.getvalue() == b"abcdef"
    assert final == "https://example.test/file.bin"
