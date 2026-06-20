"""End-to-end tests: real ``curl`` subprocesses against a live server.

This is the proof the server actually serves traffic over a real socket.
"""
from __future__ import annotations

import os
import shutil
import subprocess

import pytest

CURL = shutil.which("curl")
pytestmark = pytest.mark.skipif(CURL is None, reason="curl not installed")

BIG_BIN = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "httpd",
    "demo",
    "static",
    "big.bin",
)


def curl(*args: str, binary: bool = False):
    result = subprocess.run(
        [CURL, "-sS", *args],
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
    return result.stdout if binary else result.stdout.decode("utf-8", "replace")


def status(base, path, *extra):
    out = curl("-o", os.devnull, "-w", "%{http_code}", f"{base}{path}", *extra)
    return out.strip()


def headers(base, path, *extra):
    out = curl("-D", "-", "-o", os.devnull, f"{base}{path}", *extra)
    return out


def test_get_root_200(base_url):
    out = headers(base_url, "/")
    assert "200 OK" in out
    assert "Content-Length:" in out
    assert "Server: httpd" in out
    assert "Date:" in out


def test_health(base_url):
    assert curl(f"{base_url}/health") == "ok\n"


def test_404(base_url):
    assert status(base_url, "/nope") == "404"


def test_json(base_url):
    out = curl(f"{base_url}/api/info?a=1")
    assert '"server": "httpd"' in out
    assert '"a": ["1"]' in out


def test_path_param(base_url):
    out = curl(f"{base_url}/users/123")
    assert '"id": "123"' in out


def test_head_no_body(base_url):
    out = headers(base_url, "/assets/index.html", "-I")
    assert "200 OK" in out
    assert "Content-Length:" in out


def test_method_not_allowed(base_url):
    out = headers(base_url, "/health", "-X", "DELETE")
    assert "405" in out
    assert "Allow:" in out


def test_range_206(base_url):
    out = headers(base_url, "/assets/big.bin", "-r", "0-99")
    assert "206 Partial Content" in out
    assert "Content-Range: bytes 0-99/262144" in out
    assert "Content-Length: 100" in out


def test_range_payload_bytes(base_url):
    body = curl("-r", "100-109", f"{base_url}/assets/big.bin", binary=True)
    assert body == bytes((i % 256) for i in range(100, 110))


def test_suffix_range(base_url):
    body = curl("-r", "-50", f"{base_url}/assets/big.bin", binary=True)
    with open(BIG_BIN, "rb") as f:
        expected = f.read()[-50:]
    assert body == expected


def test_full_file_integrity(base_url):
    body = curl(f"{base_url}/assets/big.bin", binary=True)
    with open(BIG_BIN, "rb") as f:
        assert body == f.read()


def test_range_unsatisfiable_416(base_url):
    out = headers(base_url, "/assets/big.bin", "-H", "Range: bytes=99999999-")
    assert "416" in out
    assert "Content-Range: bytes */262144" in out


def test_chunked_stream(base_url):
    out = headers(base_url, "/stream")
    assert "Transfer-Encoding: chunked" in out
    body = curl(f"{base_url}/stream")
    assert body == "line 0\nline 1\nline 2\nline 3\nline 4\n"


def test_conditional_304(base_url):
    hdr = headers(base_url, "/assets/index.html", "-I")
    etag = None
    for line in hdr.splitlines():
        if line.lower().startswith("etag:"):
            etag = line.split(":", 1)[1].strip()
    assert etag
    assert status(base_url, "/assets/index.html", "-H", f"If-None-Match: {etag}") == "304"


def test_post_echo_roundtrip(base_url):
    out = curl("-X", "POST", "--data-binary", f"@{BIG_BIN}", f"{base_url}/api/echo", binary=True)
    with open(BIG_BIN, "rb") as f:
        assert out == f.read()


def test_options(base_url):
    out = headers(base_url, "/health", "-X", "OPTIONS")
    assert "204" in out
    assert "Allow:" in out


def test_traversal_blocked(base_url):
    assert status(base_url, "/assets/../../app.py", "--path-as-is") == "404"
    assert status(base_url, "/assets/%2e%2e/%2e%2e/app.py", "--path-as-is") == "404"
