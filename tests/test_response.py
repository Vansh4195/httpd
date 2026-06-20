"""Unit tests for response serialization and the chunked-vs-CL invariant."""
from __future__ import annotations

from httpd.http.response import Response


def test_str_body_gets_content_length():
    r = Response(200, "hello")
    head = r.serialize_head("httpd")
    assert b"Content-Length: 5" in head
    assert b"Transfer-Encoding" not in head
    assert b"".join(r.iter_wire_body()) == b"hello"


def test_bytes_body_content_length():
    r = Response(200, b"\x00\x01\x02")
    head = r.serialize_head("httpd")
    assert b"Content-Length: 3" in head


def test_dict_body_is_json():
    r = Response(200, {"a": 1})
    head = r.serialize_head("httpd")
    assert b"application/json" in head
    assert b"".join(r.iter_wire_body()) == b'{"a": 1}'


def test_generator_body_is_chunked():
    def gen():
        yield b"ab"
        yield b"cde"

    r = Response(200, gen(), {"Content-Type": "text/plain"})
    assert r.uses_chunked is True
    head = r.serialize_head("httpd")
    assert b"Transfer-Encoding: chunked" in head
    assert b"Content-Length" not in head
    wire = b"".join(r.iter_wire_body())
    assert wire == b"2\r\nab\r\n3\r\ncde\r\n0\r\n\r\n"


def test_generator_with_content_length_not_chunked():
    def gen():
        yield b"abcde"

    r = Response(200, gen(), {"Content-Length": "5"})
    assert r.uses_chunked is False
    head = r.serialize_head("httpd")
    assert b"Transfer-Encoding" not in head
    assert b"Content-Length: 5" in head
    assert b"".join(r.iter_wire_body()) == b"abcde"


def test_standard_headers_injected():
    r = Response(200, "x")
    head = r.serialize_head("httpd/test")
    assert b"Date:" in head
    assert b"Server: httpd/test" in head


def test_mutual_exclusion_enforced():
    # If both somehow set, Content-Length is dropped for a streaming chunked body.
    def gen():
        yield b"x"

    r = Response(200, gen())
    r.headers.set("Transfer-Encoding", "chunked")
    head = r.serialize_head("httpd")
    assert b"Content-Length" not in head


def test_status_line():
    r = Response(404, "nope")
    head = r.serialize_head("httpd")
    assert head.startswith(b"HTTP/1.1 404 Not Found\r\n")
