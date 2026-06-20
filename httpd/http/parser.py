"""Incremental, byte-accurate HTTP/1.1 request parser.

The parser is fed bytes from a socket and reconstructs whole requests. It must
cope with headers split across ``recv()`` calls, tolerate bare ``\\n`` line
endings, enforce abuse limits, and frame the message body per RFC 7230 §3.3.3.

Design: a connection owns a ``bytearray`` read buffer. ``read_request`` pulls
from the socket as needed and returns one :class:`Request`, leaving any extra
bytes (the start of the next pipelined request) in the buffer.
"""
from __future__ import annotations

import socket
import time
from typing import Callable

from ..config import ServerConfig
from ..errors import (
    BadRequest,
    NotImplementedError501,
    PayloadTooLarge,
    RequestHeaderFieldsTooLarge,
    RequestTimeout,
    VersionNotSupported,
)
from .headers import Headers
from .request import Request

__all__ = ["read_request"]

_KNOWN_METHODS = {
    "GET",
    "HEAD",
    "POST",
    "PUT",
    "DELETE",
    "PATCH",
    "OPTIONS",
    "TRACE",
    "CONNECT",
}
_SUPPORTED_VERSIONS = {"HTTP/1.0", "HTTP/1.1"}
_HEADER_TERMINATORS = (b"\r\n\r\n", b"\n\n")

_DIGITS = frozenset("0123456789")
_HEXDIGITS = frozenset("0123456789abcdefABCDEF")

# RFC 7230 §3.2: a header field-name is a "token" (visible ASCII minus
# separators). A field-value may not contain C0 controls except HTAB. Rejecting
# these on the way in stops log-injection and downstream response-splitting.
_TCHAR = frozenset(
    "!#$%&'*+-.^_`|~"
    "0123456789"
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    "abcdefghijklmnopqrstuvwxyz"
)
_FORBIDDEN_VALUE_CHARS = frozenset(chr(c) for c in range(0x20) if c != 0x09) | {"\x7f"}


def _parse_strict_int(token: str, *, allowed: frozenset, base: int, what: str) -> int:
    """Parse an integer accepting only ``allowed`` ASCII characters.

    Python's ``int()`` is dangerously lenient here: it accepts a leading sign,
    surrounding whitespace, digit-grouping underscores, and even non-ASCII
    Unicode digits. A strict front-end proxy plus this lenient backend is a
    classic request-smuggling desync (e.g. ``Content-Length: +5`` framing a
    different number of bytes on each hop). We require pure ASCII digits.
    """
    if not token or any(c not in allowed for c in token):
        raise BadRequest(f"invalid {what}")
    return int(token, base)


def _recv_into_buffer(
    sock: socket.socket, buffer: bytearray, recv_size: int
) -> bool:
    """Read more bytes into ``buffer``. Return False on clean EOF."""
    chunk = sock.recv(recv_size)
    if not chunk:
        return False
    buffer.extend(chunk)
    return True


def _find_header_end(buffer: bytes) -> tuple[int, int] | None:
    """Locate the end of the header block.

    Returns ``(split_index, terminator_len)`` where ``split_index`` is the
    offset of the first terminator byte, or ``None`` if not yet present.
    """
    best: tuple[int, int] | None = None
    for term in _HEADER_TERMINATORS:
        idx = buffer.find(term)
        if idx != -1 and (best is None or idx < best[0]):
            best = (idx, len(term))
    return best


def _split_lines(block: bytes) -> list[bytes]:
    """Split a header block into lines, tolerating CRLF or bare LF."""
    # Normalise CRLF to LF, then split. Trailing empty from terminator dropped.
    normalised = block.replace(b"\r\n", b"\n")
    lines = normalised.split(b"\n")
    return lines


def _parse_request_line(line: bytes) -> tuple[str, str, str]:
    try:
        text = line.decode("ascii")
    except UnicodeDecodeError as exc:
        raise BadRequest("request line is not valid ASCII") from exc
    if "\x00" in text:
        raise BadRequest("NUL in request line")
    parts = text.split(" ")
    if len(parts) != 3:
        raise BadRequest("malformed request line")
    method, target, version = parts
    if method not in _KNOWN_METHODS:
        raise BadRequest(f"unsupported method: {method!r}")
    if version not in _SUPPORTED_VERSIONS:
        raise VersionNotSupported(f"unsupported HTTP version: {version!r}")
    if not target:
        raise BadRequest("empty request target")
    if "\x00" in target:
        raise BadRequest("NUL in request target")
    return method, target, version


def _parse_headers(lines: list[bytes], config: ServerConfig) -> Headers:
    headers = Headers()
    count = 0
    for raw in lines:
        if raw == b"":
            continue
        if len(raw) > config.max_header_line:
            raise RequestHeaderFieldsTooLarge("header line too long")
        # Obsolete line folding (leading whitespace continuation) is rejected
        # per RFC 7230 §3.2.4 to avoid ambiguity.
        if raw[:1] in (b" ", b"\t"):
            raise BadRequest("obsolete header line folding is not supported")
        try:
            text = raw.decode("latin-1")
        except UnicodeDecodeError as exc:
            raise BadRequest("header is not valid latin-1") from exc
        colon = text.find(":")
        if colon <= 0:
            raise BadRequest(f"malformed header line: {text!r}")
        # RFC 7230 forbids whitespace between the field-name and the colon, so
        # the name must already be a bare token (no stripping).
        name = text[:colon]
        # Check the *raw* value for control chars BEFORE trimming. Python's
        # str.strip() would otherwise silently drop trailing CR/LF and other C0
        # controls (\x1c-\x1f) from the ends, hiding an injection attempt; so we
        # validate first, then trim only the RFC-defined OWS (SP and HTAB).
        raw_value = text[colon + 1 :]
        if not name or any(c not in _TCHAR for c in name):
            raise BadRequest(f"invalid header name: {name!r}")
        if any(c in _FORBIDDEN_VALUE_CHARS for c in raw_value):
            raise BadRequest(f"control character in header value for {name!r}")
        value = raw_value.strip(" \t")
        count += 1
        if count > config.max_headers:
            raise RequestHeaderFieldsTooLarge("too many header fields")
        headers.add(name, value)
    return headers


def _read_chunked_body(
    sock: socket.socket,
    buffer: bytearray,
    config: ServerConfig,
    deadline: float,
) -> bytes:
    """Decode a chunked request body (RFC 7230 §4.1)."""
    body = bytearray()
    while True:
        # Read the chunk-size line.
        while b"\r\n" not in buffer and b"\n" not in buffer:
            _check_deadline(deadline)
            if not _recv_into_buffer(sock, buffer, config.recv_size):
                raise BadRequest("connection closed mid-chunk")
        nl = buffer.find(b"\n")
        size_line = bytes(buffer[:nl]).rstrip(b"\r")
        del buffer[: nl + 1]
        # Strip any chunk extensions after ';'.
        size_token = size_line.split(b";", 1)[0].strip()
        try:
            token = size_token.decode("ascii")
        except UnicodeDecodeError as exc:
            raise BadRequest("invalid chunk size") from exc
        # Strict HEXDIG only: no sign, no whitespace, no "0x", no underscores.
        size = _parse_strict_int(
            token, allowed=_HEXDIGITS, base=16, what="chunk size"
        )
        if size == 0:
            # Consume optional trailer headers up to the final blank line.
            _consume_trailers(sock, buffer, config, deadline)
            break
        if len(body) + size > config.max_body:
            raise PayloadTooLarge("chunked body exceeds limit")
        # Ensure we have size + 2 (trailing CRLF) bytes.
        need = size + 2
        while len(buffer) < need:
            _check_deadline(deadline)
            if not _recv_into_buffer(sock, buffer, config.recv_size):
                raise BadRequest("connection closed mid-chunk-data")
        body.extend(buffer[:size])
        del buffer[:need]  # drop the chunk data plus its trailing CRLF
    return bytes(body)


def _consume_trailers(
    sock: socket.socket,
    buffer: bytearray,
    config: ServerConfig,
    deadline: float,
) -> None:
    """Consume and discard trailer headers after the last chunk."""
    while True:
        while b"\n" not in buffer:
            _check_deadline(deadline)
            if not _recv_into_buffer(sock, buffer, config.recv_size):
                return
        nl = buffer.find(b"\n")
        line = bytes(buffer[:nl]).rstrip(b"\r")
        del buffer[: nl + 1]
        if line == b"":
            return


def _check_deadline(deadline: float) -> None:
    if time.monotonic() > deadline:
        raise RequestTimeout("timed out reading request")


def _resolve_chunked(headers: Headers) -> bool:
    """Decide message framing from Transfer-Encoding, rejecting smuggle vectors.

    Returns True iff the body is chunked. Enforces RFC 7230 §3.3.1/§3.3.3:

    * the only transfer coding this server can decode is ``chunked``;
    * ``chunked`` must be the *final* coding (otherwise the body length is
      undefined — a smuggling hole if treated as length 0);
    * any other / unknown coding is unsupported -> ``501``.

    Multiple Transfer-Encoding header fields are combined as a comma list.
    """
    raw = headers.get_all("Transfer-Encoding")
    if not raw:
        return False
    codings = [c.strip().lower() for field in raw for c in field.split(",")]
    codings = [c for c in codings if c != ""]
    if not codings:
        return False
    # "identity" alone means no transfer coding at all.
    if codings == ["identity"]:
        return False
    if "chunked" not in codings:
        # Some coding(s) present but none is chunked -> we cannot frame/decode.
        raise NotImplementedError501(
            f"unsupported transfer-encoding: {','.join(codings)}"
        )
    if codings.count("chunked") != 1 or codings[-1] != "chunked":
        # chunked must appear exactly once, as the last coding.
        raise BadRequest("chunked must be the final transfer-coding")
    # Any non-chunked coding stacked before chunked (e.g. gzip) we cannot decode.
    if any(c != "chunked" for c in codings):
        raise NotImplementedError501(
            f"unsupported transfer-encoding stack: {','.join(codings)}"
        )
    return True


def read_request(
    sock: socket.socket,
    buffer: bytearray,
    config: ServerConfig,
    remote_addr: tuple[str, int],
    on_continue: Callable[[], None] | None = None,
) -> Request | None:
    """Read exactly one request from ``sock``, reusing/leaving ``buffer``.

    Returns a :class:`Request`, or ``None`` on a clean EOF before any bytes of a
    new request arrive. Raises :class:`HTTPError` subclasses on protocol errors;
    raises ``socket.timeout`` if the socket's idle timeout fires before the
    request line starts (used by keep-alive to close idle connections).
    """
    deadline = time.monotonic() + config.header_read_timeout

    # Wait for the header block terminator, pulling from the socket as needed.
    while True:
        found = _find_header_end(buffer)
        if found is not None:
            break
        if len(buffer) > config.max_header_total:
            raise RequestHeaderFieldsTooLarge("header block too large")
        # Only enforce the header-read deadline once we've started a request.
        if buffer:
            _check_deadline(deadline)
        got = _recv_into_buffer(sock, buffer, config.recv_size)
        if not got:
            if not buffer:
                return None  # clean idle close, nothing buffered
            raise BadRequest("connection closed before headers complete")

    split_index, term_len = found
    head = bytes(buffer[:split_index])
    del buffer[: split_index + term_len]  # consume head + terminator

    lines = _split_lines(head)
    # Tolerate leading blank lines before the request line (RFC 7230 §3.5).
    while lines and lines[0] == b"":
        lines.pop(0)
    if not lines:
        raise BadRequest("empty request")

    request_line = lines[0]
    if len(request_line) > config.max_request_line:
        raise RequestHeaderFieldsTooLarge("request line too long")
    method, target, version = _parse_request_line(request_line)
    headers = _parse_headers(lines[1:], config)

    # HTTP/1.1 requires exactly one Host header. Zero is a 400; more than one is
    # a routing-ambiguity / smuggling vector (RFC 7230 §5.4) and is rejected.
    host_count = len(headers.get_all("Host"))
    if version == "HTTP/1.1" and host_count == 0:
        raise BadRequest("HTTP/1.1 request missing Host header")
    if host_count > 1:
        raise BadRequest("multiple Host headers")

    # Body framing. Transfer-Encoding takes precedence over Content-Length;
    # both present together is a smuggling vector and is rejected.
    is_chunked = _resolve_chunked(headers)
    has_cl = "Content-Length" in headers

    if is_chunked and has_cl:
        raise BadRequest("Transfer-Encoding and Content-Length both present")

    # Honour Expect: 100-continue before reading the body.
    expect = (headers.get("Expect") or "").lower()
    if "100-continue" in expect and on_continue is not None:
        on_continue()

    if is_chunked:
        body = _read_chunked_body(sock, buffer, config, deadline)
    elif has_cl:
        raw_cl = headers.get_all("Content-Length")
        # Multiple differing Content-Length values are an error.
        distinct = {v.strip() for v in raw_cl}
        if len(distinct) != 1:
            raise BadRequest("conflicting Content-Length headers")
        # Strict ASCII-digit parse: no sign, whitespace, underscores, or Unicode
        # digits (all of which Python's int() would silently accept).
        length = _parse_strict_int(
            distinct.pop(), allowed=_DIGITS, base=10, what="Content-Length"
        )
        if length > config.max_body:
            raise PayloadTooLarge("request body exceeds limit")
        while len(buffer) < length:
            _check_deadline(deadline)
            if not _recv_into_buffer(sock, buffer, config.recv_size):
                raise BadRequest("connection closed mid-body")
        body = bytes(buffer[:length])
        del buffer[:length]
    else:
        body = b""

    return Request(method, target, version, headers, body, remote_addr)
