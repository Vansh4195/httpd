"""Unit tests for the request parser — pure byte fixtures, no real sockets."""
from __future__ import annotations

import pytest

from httpd.config import ServerConfig
from httpd.errors import (
    BadRequest,
    PayloadTooLarge,
    RequestHeaderFieldsTooLarge,
    VersionNotSupported,
)
from httpd.http.parser import read_request


class FakeSocket:
    """A socket stub that yields preset byte chunks across recv() calls."""

    def __init__(self, chunks: list[bytes]):
        self._chunks = list(chunks)

    def recv(self, _n: int) -> bytes:
        if self._chunks:
            return self._chunks.pop(0)
        return b""  # EOF

    def settimeout(self, _t):
        pass


def parse(data, *, chunks=None, config=None):
    cfg = config or ServerConfig()
    sock = FakeSocket(chunks if chunks is not None else [data])
    buf = bytearray()
    return read_request(sock, buf, cfg, ("127.0.0.1", 1234)), buf


def test_simple_get():
    req, buf = parse(b"GET /hello?x=1 HTTP/1.1\r\nHost: a\r\n\r\n")
    assert req.method == "GET"
    assert req.path == "/hello"
    assert req.query == {"x": ["1"]}
    assert req.version == "HTTP/1.1"
    assert req.headers.get("Host") == "a"
    assert req.body == b""
    assert buf == b""


def test_headers_split_across_recv():
    chunks = [b"GET / HTTP/1.1\r\n", b"Host: a\r\n", b"X-Test: v", b"alue\r\n\r\n"]
    req, _ = parse(None, chunks=chunks)
    assert req.headers.get("X-Test") == "value"


def test_body_content_length():
    req, buf = parse(b"POST /e HTTP/1.1\r\nHost: a\r\nContent-Length: 5\r\n\r\nhello")
    assert req.body == b"hello"
    assert buf == b""


def test_chunked_body_decoded():
    data = (
        b"POST /e HTTP/1.1\r\nHost: a\r\nTransfer-Encoding: chunked\r\n\r\n"
        b"5\r\nhello\r\n6\r\n world\r\n0\r\n\r\n"
    )
    req, _ = parse(data)
    assert req.body == b"hello world"


def test_leftover_bytes_kept_for_next_request():
    data = b"GET /a HTTP/1.1\r\nHost: x\r\n\r\nGET /b HTTP/1.1\r\nHost: x\r\n\r\n"
    req, buf = parse(data)
    assert req.path == "/a"
    assert buf.startswith(b"GET /b")


def test_clean_eof_returns_none():
    req, _ = parse(b"")
    assert req is None


def test_missing_host_http11_rejected():
    with pytest.raises(BadRequest):
        parse(b"GET / HTTP/1.1\r\n\r\n")


def test_http10_no_host_ok():
    req, _ = parse(b"GET / HTTP/1.0\r\n\r\n")
    assert req.version == "HTTP/1.0"


def test_smuggling_cl_and_te_rejected():
    with pytest.raises(BadRequest):
        parse(
            b"POST /e HTTP/1.1\r\nHost: a\r\nContent-Length: 3\r\n"
            b"Transfer-Encoding: chunked\r\n\r\nabc"
        )


def test_unsupported_version():
    with pytest.raises(VersionNotSupported):
        parse(b"GET / HTTP/2.0\r\nHost: a\r\n\r\n")


def test_malformed_request_line():
    with pytest.raises(BadRequest):
        parse(b"GARBAGE\r\n\r\n")


def test_unknown_method():
    with pytest.raises(BadRequest):
        parse(b"FROBNICATE / HTTP/1.1\r\nHost: a\r\n\r\n")


def test_too_many_headers():
    cfg = ServerConfig(max_headers=3)
    head = b"GET / HTTP/1.1\r\nHost: a\r\n"
    head += b"".join(b"X-%d: v\r\n" % i for i in range(10))
    head += b"\r\n"
    with pytest.raises(RequestHeaderFieldsTooLarge):
        parse(head, config=cfg)


def test_body_too_large():
    cfg = ServerConfig(max_body=4)
    with pytest.raises(PayloadTooLarge):
        parse(b"POST /e HTTP/1.1\r\nHost: a\r\nContent-Length: 10\r\n\r\n0123456789", config=cfg)


def test_bare_lf_tolerated():
    req, _ = parse(b"GET / HTTP/1.0\nHost: a\n\n")
    assert req.method == "GET"


def test_conflicting_content_length():
    with pytest.raises(BadRequest):
        parse(b"POST /e HTTP/1.1\r\nHost: a\r\nContent-Length: 3\r\nContent-Length: 4\r\n\r\nabc")


def test_obsolete_folding_rejected():
    with pytest.raises(BadRequest):
        parse(b"GET / HTTP/1.1\r\nHost: a\r\nX: one\r\n  two\r\n\r\n")


def test_percent_decoded_path():
    req, _ = parse(b"GET /a%20b HTTP/1.1\r\nHost: a\r\n\r\n")
    assert req.path == "/a b"
