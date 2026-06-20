"""HTTP response builder and wire serialization.

Bodies are normalised to an iterator of ``bytes`` via :meth:`Response.iter_body`.
The single most important invariant lives here: a response uses chunked
transfer-encoding **iff** its body is an iterator/generator *and* no
``Content-Length`` header is set. Everything else uses ``Content-Length``.
"""
from __future__ import annotations

import json
from email.utils import formatdate
from typing import Iterable, Iterator, Mapping

from .headers import Headers
from .status import reason_phrase

__all__ = ["Response"]

_CRLF = b"\r\n"

# Characters that must never appear in a serialized header value. CR/LF would
# split the response (HTTP response splitting, CWE-113); NUL and other C0
# controls are illegal in field content (RFC 7230 §3.2) and are common
# smuggling/log-injection vectors. HTAB (\x09) is the one control allowed.
_FORBIDDEN_VALUE_CHARS = frozenset(chr(c) for c in range(0x20) if c != 0x09) | {"\x7f"}
# A valid header field-name is an RFC 7230 "token": these visible-ASCII chars.
_TCHAR = frozenset(
    "!#$%&'*+-.^_`|~"
    "0123456789"
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    "abcdefghijklmnopqrstuvwxyz"
)


def _validate_header_name(name: str) -> None:
    if not name or any(ch not in _TCHAR for ch in name):
        raise ValueError(f"illegal character in header name: {name!r}")


def _validate_header_value(name: str, value: str) -> None:
    if any(ch in _FORBIDDEN_VALUE_CHARS for ch in value):
        raise ValueError(f"illegal control character in header value for {name!r}")


def _is_byte_iterator(obj: object) -> bool:
    """True for a streaming body (generator/iterator of bytes), not bytes/str."""
    if isinstance(obj, (bytes, bytearray, str)):
        return False
    return hasattr(obj, "__iter__") or hasattr(obj, "__next__")


class Response:
    """An HTTP response: status, headers, and a body of several shapes.

    Body may be ``bytes``/``str`` (fixed length), ``dict`` (JSON), or an
    iterator/generator yielding ``bytes`` (streamed). A streamed body with no
    explicit ``Content-Length`` is sent chunked; with one, it is sent as raw
    framed bytes (used for static-file windows).
    """

    __slots__ = ("status", "headers", "body")

    def __init__(
        self,
        status: int = 200,
        body: object = b"",
        headers: Mapping[str, str] | Headers | None = None,
    ):
        self.status = status
        if isinstance(headers, Headers):
            self.headers = headers
        else:
            self.headers = Headers(headers)

        # Normalise simple body shapes eagerly; leave iterators lazy.
        if isinstance(body, str):
            self.body: object = body.encode("utf-8")
            self.headers.setdefault("Content-Type", "text/html; charset=utf-8")
        elif isinstance(body, (bytes, bytearray)):
            self.body = bytes(body)
        elif isinstance(body, dict):
            self.body = json.dumps(body).encode("utf-8")
            self.headers.setdefault("Content-Type", "application/json")
        else:
            # Assume an iterable/iterator of bytes (validated at write time).
            self.body = body

    # ----- constructors -----

    @classmethod
    def json(cls, obj: object, status: int = 200) -> "Response":
        return cls(
            status,
            json.dumps(obj).encode("utf-8"),
            {"Content-Type": "application/json"},
        )

    @classmethod
    def text(cls, text: str, status: int = 200) -> "Response":
        return cls(status, text.encode("utf-8"), {"Content-Type": "text/plain; charset=utf-8"})

    @classmethod
    def redirect(cls, location: str, status: int = 302) -> "Response":
        return cls(status, b"", {"Location": location})

    # ----- framing decisions -----

    @property
    def is_streaming(self) -> bool:
        return _is_byte_iterator(self.body)

    @property
    def uses_chunked(self) -> bool:
        """Chunked iff streaming body and no explicit Content-Length."""
        return self.is_streaming and "Content-Length" not in self.headers

    # ----- serialization -----

    def _inject_standard_headers(self, server_name: str) -> None:
        self.headers.setdefault("Date", formatdate(usegmt=True))
        self.headers.setdefault("Server", server_name)

        if self.uses_chunked:
            # Streaming, unknown length -> chunked. Drop any stray CL.
            self.headers.remove("Content-Length")
            self.headers.set("Transfer-Encoding", "chunked")
        elif not self.is_streaming:
            # Fixed-length body: compute Content-Length, never chunked.
            self.headers.remove("Transfer-Encoding")
            self.headers.setdefault("Content-Length", str(len(self.body)))
        else:
            # Streaming body with an explicit Content-Length (e.g. file window):
            # raw framed bytes, definitely not chunked.
            self.headers.remove("Transfer-Encoding")

        # Enforce mutual exclusion as a final safety net.
        if "Transfer-Encoding" in self.headers and "Content-Length" in self.headers:
            self.headers.remove("Content-Length")

    def serialize_head(self, server_name: str, http_version: str = "HTTP/1.1") -> bytes:
        """Return the status line + headers + terminating CRLF CRLF."""
        self._inject_standard_headers(server_name)
        reason = reason_phrase(self.status)
        lines = [f"{http_version} {self.status} {reason}".encode("latin-1")]
        for name, value in self.headers.items():
            # Refuse to emit a header that could split or corrupt the response.
            # Raises ValueError, which the connection layer converts to a 500 —
            # far safer than letting attacker-controlled CR/LF reach the wire.
            _validate_header_name(name)
            _validate_header_value(name, value)
            lines.append(f"{name}: {value}".encode("latin-1"))
        return _CRLF.join(lines) + _CRLF + _CRLF

    def iter_body(self) -> Iterator[bytes]:
        """Yield the body as a sequence of byte chunks (raw, not chunk-framed)."""
        body = self.body
        if isinstance(body, (bytes, bytearray)):
            if body:
                yield bytes(body)
        elif _is_byte_iterator(body):
            for chunk in body:  # type: ignore[union-attr]
                if not isinstance(chunk, (bytes, bytearray)):
                    raise TypeError(
                        f"streaming body must yield bytes, got {type(chunk).__name__}"
                    )
                if chunk:
                    yield bytes(chunk)
        else:
            raise TypeError(f"unsupported body type: {type(body).__name__}")

    def iter_wire_body(self) -> Iterator[bytes]:
        """Yield body bytes ready for the wire (chunk-framed if chunked)."""
        if self.uses_chunked:
            for chunk in self.iter_body():
                yield b"%x\r\n" % len(chunk) + chunk + _CRLF
            yield b"0\r\n\r\n"
        else:
            yield from self.iter_body()

    def __repr__(self) -> str:
        return f"<Response {self.status} {reason_phrase(self.status)}>"
