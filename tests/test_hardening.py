"""Adversarial / hardening regression tests.

Each test here pins a real bug found while adversarially probing the server, so
a regression re-breaks the suite:

* router backtracking past a handler-less literal prefix node;
* HTTP response header CRLF injection (response splitting, CWE-113);
* request smuggling via lenient Content-Length / chunk-size integer parsing,
  duplicate Host headers, and unsupported/non-final Transfer-Encoding;
* control characters and bad tokens in request headers.
"""
from __future__ import annotations

import socket
import threading
import time

import pytest

from httpd import App, ServerConfig
from httpd.config import ServerConfig as Cfg
from httpd.errors import BadRequest, NotImplementedError501
from httpd.http.parser import read_request
from httpd.http.response import Response
from httpd.router import Router


# --------------------------------------------------------------------------- #
# Parser helpers (no real socket)                                             #
# --------------------------------------------------------------------------- #
class _FakeSocket:
    def __init__(self, chunks):
        self._chunks = list(chunks)

    def recv(self, _n):
        return self._chunks.pop(0) if self._chunks else b""

    def settimeout(self, _t):
        pass


def _parse(data, config=None):
    sock = _FakeSocket([data])
    buf = bytearray()
    req = read_request(sock, buf, config or Cfg(), ("127.0.0.1", 1234))
    return req, buf


# --------------------------------------------------------------------------- #
# Router backtracking                                                          #
# --------------------------------------------------------------------------- #
def _h(name):
    def handler(req):
        return name

    handler.__name__ = name
    return handler


def test_router_param_fallback_past_handlerless_prefix():
    """A literal prefix node with no handler must not shadow a param route.

    With ``/files/{name}`` and ``/files/special/info`` registered, requesting
    ``/files/special`` previously hit the handler-less ``special`` prefix node
    and 404'd. It must fall through to ``/files/{name}``.
    """
    r = Router()
    r.add("/files/{name}", _h("file"))
    r.add("/files/special/info", _h("info"))

    handler, params = r.match("GET", "/files/special")
    assert handler.__name__ == "file"
    assert params == {"name": "special"}

    handler, params = r.match("GET", "/files/special/info")
    assert handler.__name__ == "info"
    assert params == {}


def test_router_backtracks_literal_to_param_for_deeper_route():
    r = Router()
    r.add("/a/{x}/c", _h("axc"))
    r.add("/a/b/d", _h("abd"))
    # /a/b/c: literal 'b' has no '/c' child -> must backtrack to {x}=b.
    handler, params = r.match("GET", "/a/b/c")
    assert handler.__name__ == "axc"
    assert params == {"x": "b"}
    # /a/b/d still resolves via the literal branch.
    handler, params = r.match("GET", "/a/b/d")
    assert handler.__name__ == "abd"


def test_router_method_not_allowed_on_param_leaf():
    """Backtracking must not turn a 405 into a 404 on a real leaf."""
    from httpd.errors import MethodNotAllowed

    r = Router()
    r.add("/p/{id}", _h("p"), methods=("GET",))
    with pytest.raises(MethodNotAllowed):
        r.match("DELETE", "/p/5")


# --------------------------------------------------------------------------- #
# Response header injection                                                    #
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "value",
    [
        "ok\r\nSet-Cookie: pwned=1",
        "line1\nInjected: yes",
        "carriage\rreturn",
        "nul\x00byte",
    ],
)
def test_response_rejects_crlf_in_header_value(value):
    resp = Response(200, "x", {"X-Test": value})
    with pytest.raises(ValueError):
        resp.serialize_head("httpd")


@pytest.mark.parametrize(
    "name",
    ["X-Evil\r\nInjected", "X Space", "X:Colon", ""],
)
def test_response_rejects_bad_header_name(name):
    resp = Response(200, "x", {name: "v"})
    with pytest.raises(ValueError):
        resp.serialize_head("httpd")


def test_response_allows_tab_and_latin1_value():
    # HTAB inside a value and a legitimate latin-1 char must still serialize.
    resp = Response(200, "x", {"X-Tab": "a\tb", "X-Name": "caf\xe9"})
    head = resp.serialize_head("httpd")
    assert b"X-Tab: a\tb" in head
    assert "X-Name: caf\xe9".encode("latin-1") in head


def test_redirect_with_injection_does_not_split(redir_server):
    """End-to-end: a redirect Location built from user input cannot inject."""
    _base, send = redir_server
    out = send(
        b"GET /redir?next=/ok%0d%0aSet-Cookie:+pwned=1 HTTP/1.1\r\n"
        b"Host: x\r\nConnection: close\r\n\r\n"
    )
    # No injected header reaches the wire; server falls back to a clean 500.
    assert b"Set-Cookie" not in out
    assert out.split(b"\r\n", 1)[0] == b"HTTP/1.1 500 Internal Server Error"


def test_safe_redirect_still_works(redir_server):
    _base, send = redir_server
    out = send(
        b"GET /redir?next=/dashboard HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n"
    )
    assert out.split(b"\r\n", 1)[0] == b"HTTP/1.1 302 Found"
    assert b"Location: /dashboard\r\n" in out


def test_server_survives_injection_attempt(redir_server):
    _base, send = redir_server
    send(b"GET /redir?next=%0d%0aX:y HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
    out = send(b"GET /h HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
    assert b"HTTP/1.1 200" in out
    assert b"ok\n" in out


# --------------------------------------------------------------------------- #
# Request smuggling: strict integer parsing                                   #
# --------------------------------------------------------------------------- #
_BASE = b"POST /e HTTP/1.1\r\nHost: a\r\n"


@pytest.mark.parametrize("cl", [b"+5", b"1_0", b"0x5", b"-5"])
def test_content_length_lenient_int_rejected(cl):
    with pytest.raises(BadRequest):
        _parse(_BASE + b"Content-Length: " + cl + b"\r\n\r\n0123456789")


def test_content_length_plain_digits_ok():
    req, buf = _parse(_BASE + b"Content-Length: 5\r\n\r\nhelloEXTRA")
    assert req.body == b"hello"
    assert bytes(buf) == b"EXTRA"


@pytest.mark.parametrize("size", [b"0x5", b"+5", b"5_0"])
def test_chunk_size_lenient_int_rejected(size):
    data = (
        _BASE + b"Transfer-Encoding: chunked\r\n\r\n"
        + size + b"\r\nhello\r\n0\r\n\r\n"
    )
    with pytest.raises(BadRequest):
        _parse(data)


def test_chunk_size_hexdigits_ok():
    data = _BASE + b"Transfer-Encoding: chunked\r\n\r\nA\r\n0123456789\r\n0\r\n\r\n"
    req, _ = _parse(data)
    assert req.body == b"0123456789"


# --------------------------------------------------------------------------- #
# Request smuggling: duplicate Host                                            #
# --------------------------------------------------------------------------- #
def test_duplicate_host_rejected():
    with pytest.raises(BadRequest):
        _parse(b"GET / HTTP/1.1\r\nHost: a.com\r\nHost: b.com\r\n\r\n")


# --------------------------------------------------------------------------- #
# Request smuggling: Transfer-Encoding validation                             #
# --------------------------------------------------------------------------- #
def test_te_unknown_coding_501():
    with pytest.raises(NotImplementedError501):
        _parse(_BASE + b"Transfer-Encoding: gzip\r\n\r\nGET /x HTTP/1.1\r\n\r\n")


def test_te_gzip_then_chunked_unsupported_501():
    data = (
        _BASE + b"Transfer-Encoding: gzip, chunked\r\n\r\n5\r\nhello\r\n0\r\n\r\n"
    )
    with pytest.raises(NotImplementedError501):
        _parse(data)


def test_te_chunked_not_final_rejected():
    data = (
        _BASE + b"Transfer-Encoding: chunked, gzip\r\n\r\n5\r\nhello\r\n0\r\n\r\n"
    )
    with pytest.raises(BadRequest):
        _parse(data)


def test_te_double_chunked_rejected():
    data = (
        _BASE + b"Transfer-Encoding: chunked, chunked\r\n\r\n5\r\nhello\r\n0\r\n\r\n"
    )
    with pytest.raises(BadRequest):
        _parse(data)


def test_te_plain_chunked_ok():
    data = _BASE + b"Transfer-Encoding: chunked\r\n\r\n5\r\nhello\r\n0\r\n\r\n"
    req, _ = _parse(data)
    assert req.body == b"hello"


# --------------------------------------------------------------------------- #
# Request headers: control chars + bad tokens                                 #
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("payload", [b"bad\x01value", b"del\x7fhere", b"v\x1f"])
def test_control_char_in_header_value_rejected(payload):
    with pytest.raises(BadRequest):
        _parse(b"GET / HTTP/1.1\r\nHost: a\r\nX: " + payload + b"\r\n\r\n")


def test_whitespace_before_colon_rejected():
    # "Host : a" -> a smuggling-relevant ambiguity; reject.
    with pytest.raises(BadRequest):
        _parse(b"GET / HTTP/1.1\r\nHost : a\r\n\r\n")


def test_tab_in_value_allowed():
    req, _ = _parse(b"GET / HTTP/1.1\r\nHost: a\r\nX: a\tb\r\n\r\n")
    assert req.headers.get("X") == "a\tb"


# --------------------------------------------------------------------------- #
# Static mount at root ("/")                                                   #
# --------------------------------------------------------------------------- #
def _make_request(path):
    from httpd.http.headers import Headers
    from httpd.http.request import Request

    return Request("GET", path, "HTTP/1.1", Headers())


def test_static_root_mount_serves_files(tmp_path):
    """``app.static('/', dir)`` (the ``--static`` CLI) must serve nested files.

    Previously the root mount computed a ``//`` prefix and matched nothing but
    the bare ``/`` path, 404ing every real file.
    """
    (tmp_path / "index.html").write_text("<h1>root</h1>")
    (tmp_path / "style.css").write_text("body{}")
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "p.txt").write_text("nested")

    app = App(config=ServerConfig())
    app.static("/", str(tmp_path))

    for path, needle in [
        ("/", b"<h1>root</h1>"),       # directory -> index.html
        ("/index.html", b"<h1>root</h1>"),
        ("/style.css", b"body{}"),
        ("/sub/p.txt", b"nested"),
    ]:
        resp = app.dispatch(_make_request(path))
        assert resp.status == 200, path
        assert b"".join(resp.iter_body()) == needle, path


def test_static_root_mount_404_and_traversal(tmp_path):
    (tmp_path / "index.html").write_text("hi")
    app = App(config=ServerConfig())
    app.static("/", str(tmp_path))

    from httpd.errors import NotFound

    with pytest.raises(NotFound):
        app.dispatch(_make_request("/missing.txt"))
    with pytest.raises(NotFound):
        app.dispatch(_make_request("/../conftest.py"))


def test_static_prefix_boundary_not_greedy(tmp_path):
    """Mounting ``/assets`` must not capture ``/assets-extra``."""
    (tmp_path / "index.html").write_text("asset")
    app = App(config=ServerConfig())
    app.static("/assets", str(tmp_path))

    @app.route("/assets-extra/info")
    def info(req):  # noqa: ANN001
        return "route"

    resp = app.dispatch(_make_request("/assets-extra/info"))
    assert b"".join(resp.iter_body()) == b"route"
    resp2 = app.dispatch(_make_request("/assets/index.html"))
    assert resp2.status == 200


# --------------------------------------------------------------------------- #
# Live fixture for the injection e2e tests                                     #
# --------------------------------------------------------------------------- #
@pytest.fixture(scope="module")
def redir_server():
    app = App(config=ServerConfig(host="127.0.0.1", port=0, workers=4))

    @app.route("/redir")
    def redir(req):  # noqa: ANN001
        return Response.redirect(req.query_value("next", "/"))

    @app.route("/h")
    def health(req):  # noqa: ANN001
        return "ok\n"

    thread = threading.Thread(target=app.serve_forever, daemon=True)
    thread.start()
    deadline = time.time() + 5
    while time.time() < deadline:
        if app._server is not None and app._server.port:
            break
        time.sleep(0.01)
    port = app.port
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
            break
        except OSError:
            time.sleep(0.02)

    def send(payload, timeout=3.0):
        s = socket.create_connection(("127.0.0.1", port), timeout=timeout)
        s.sendall(payload)
        s.settimeout(timeout)
        data = b""
        try:
            while True:
                chunk = s.recv(4096)
                if not chunk:
                    break
                data += chunk
        except socket.timeout:
            pass
        s.close()
        return data

    yield f"http://127.0.0.1:{port}", send

    app.shutdown()
    thread.join(timeout=5)
