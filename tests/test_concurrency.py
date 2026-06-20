"""Concurrency tests: parallel clients + pool-parallelism timing + keep-alive."""
from __future__ import annotations

import socket
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse
from urllib.request import urlopen


def _host_port(base_url):
    p = urlparse(base_url)
    return p.hostname, p.port


def test_many_concurrent_requests(base_url):
    """50 parallel clients all get 200; none error or hang."""
    def one(_i):
        with urlopen(f"{base_url}/health", timeout=10) as resp:
            return resp.status, resp.read()

    with ThreadPoolExecutor(max_workers=50) as pool:
        results = list(pool.map(one, range(200)))

    assert all(status == 200 for status, _ in results)
    assert all(body == b"ok\n" for _, body in results)


def test_pool_parallelism(base_url):
    """8 simultaneous slow handlers finish far faster than serialized."""
    def slow(_i):
        with urlopen(f"{base_url}/slow?ms=300", timeout=15) as resp:
            return resp.status

    start = time.monotonic()
    with ThreadPoolExecutor(max_workers=8) as pool:
        statuses = list(pool.map(slow, range(8)))
    elapsed = time.monotonic() - start

    assert all(s == 200 for s in statuses)
    # Serial would be ~8 * 0.3 = 2.4s. Parallel should be well under that.
    assert elapsed < 1.5, f"expected parallelism, took {elapsed:.2f}s"


def test_keep_alive_multiple_requests_one_socket(base_url):
    """Two requests on a single raw socket; both answered, connection reused."""
    host, port = _host_port(base_url)
    s = socket.create_connection((host, port), timeout=10)
    try:
        s.sendall(b"GET /health HTTP/1.1\r\nHost: x\r\n\r\n")
        data = _read_one_response(s)
        assert b"200" in data.split(b"\r\n", 1)[0]
        assert b"ok\n" in data

        # Same socket, second request.
        s.sendall(b"GET /users/9 HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
        data2 = _read_until_close(s)
        assert b'"id": "9"' in data2
    finally:
        s.close()


def _read_one_response(sock):
    """Read headers + a Content-Length body from a keep-alive socket."""
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            break
        buf += chunk
    head, _, rest = buf.partition(b"\r\n\r\n")
    length = 0
    for line in head.split(b"\r\n"):
        if line.lower().startswith(b"content-length:"):
            length = int(line.split(b":", 1)[1].strip())
    while len(rest) < length:
        chunk = sock.recv(4096)
        if not chunk:
            break
        rest += chunk
    return head + b"\r\n\r\n" + rest


def _read_until_close(sock):
    data = b""
    while True:
        chunk = sock.recv(4096)
        if not chunk:
            break
        data += chunk
    return data
