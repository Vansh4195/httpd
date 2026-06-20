"""Unit tests for static-file serving: MIME, range math, conditional GET."""
from __future__ import annotations

import os

import pytest

from httpd.errors import NotFound, RangeNotSatisfiable
from httpd.http.headers import Headers
from httpd.http.request import Request
from httpd.static import StaticFiles


@pytest.fixture
def static_dir(tmp_path):
    (tmp_path / "index.html").write_text("<h1>hi</h1>")
    (tmp_path / "data.bin").write_bytes(bytes(range(256)) * 4)  # 1024 bytes
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "page.txt").write_text("hello")
    return str(tmp_path)


def make_request(path, headers=None):
    return Request("GET", path, "HTTP/1.1", Headers(headers or {}))


def test_mime_html(static_dir):
    sf = StaticFiles(static_dir)
    resp = sf.serve(make_request("/index.html"), "/index.html")
    assert resp.status == 200
    assert resp.headers.get("Content-Type") in ("text/html", "text/html; charset=utf-8")
    assert resp.headers.get("Accept-Ranges") == "bytes"
    assert resp.headers.get("ETag")


def test_directory_serves_index(static_dir):
    sf = StaticFiles(static_dir)
    resp = sf.serve(make_request("/"), "/")
    assert resp.status == 200
    body = b"".join(resp.iter_body())
    assert b"<h1>hi</h1>" in body


def test_octet_stream_default(static_dir):
    sf = StaticFiles(static_dir)
    resp = sf.serve(make_request("/data.bin"), "/data.bin")
    assert resp.headers.get("Content-Type") == "application/octet-stream"
    assert resp.headers.get("Content-Length") == "1024"


def test_traversal_blocked(static_dir):
    sf = StaticFiles(static_dir)
    with pytest.raises(NotFound):
        sf.resolve("../secret")
    with pytest.raises(NotFound):
        sf.resolve("../../etc/passwd")


def test_missing_file(static_dir):
    sf = StaticFiles(static_dir)
    with pytest.raises(NotFound):
        sf.resolve("nope.txt")


def test_range_prefix(static_dir):
    sf = StaticFiles(static_dir)
    resp = sf.serve(make_request("/data.bin", {"Range": "bytes=0-99"}), "/data.bin")
    assert resp.status == 206
    assert resp.headers.get("Content-Range") == "bytes 0-99/1024"
    assert resp.headers.get("Content-Length") == "100"
    body = b"".join(resp.iter_body())
    assert len(body) == 100
    assert body == (bytes(range(256)) * 4)[0:100]


def test_range_suffix(static_dir):
    sf = StaticFiles(static_dir)
    resp = sf.serve(make_request("/data.bin", {"Range": "bytes=-50"}), "/data.bin")
    assert resp.status == 206
    assert resp.headers.get("Content-Range") == "bytes 974-1023/1024"
    body = b"".join(resp.iter_body())
    assert len(body) == 50
    assert body == (bytes(range(256)) * 4)[-50:]


def test_range_open_ended(static_dir):
    sf = StaticFiles(static_dir)
    resp = sf.serve(make_request("/data.bin", {"Range": "bytes=1000-"}), "/data.bin")
    assert resp.status == 206
    assert resp.headers.get("Content-Range") == "bytes 1000-1023/1024"
    assert resp.headers.get("Content-Length") == "24"


def test_range_unsatisfiable(static_dir):
    sf = StaticFiles(static_dir)
    with pytest.raises(RangeNotSatisfiable) as exc:
        sf.serve(make_request("/data.bin", {"Range": "bytes=99999-"}), "/data.bin")
    assert exc.value.headers.get("Content-Range") == "bytes */1024"


def test_conditional_if_none_match(static_dir):
    sf = StaticFiles(static_dir)
    first = sf.serve(make_request("/index.html"), "/index.html")
    etag = first.headers.get("ETag")
    second = sf.serve(make_request("/index.html", {"If-None-Match": etag}), "/index.html")
    assert second.status == 304


def test_conditional_if_modified_since_future(static_dir):
    sf = StaticFiles(static_dir)
    future = "Mon, 01 Jan 2035 00:00:00 GMT"
    resp = sf.serve(make_request("/index.html", {"If-Modified-Since": future}), "/index.html")
    assert resp.status == 304


def test_subdir_file(static_dir):
    sf = StaticFiles(static_dir)
    resp = sf.serve(make_request("/sub/page.txt"), "/sub/page.txt")
    assert resp.status == 200
    body = b"".join(resp.iter_body())
    assert body == b"hello"
