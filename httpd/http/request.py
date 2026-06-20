"""Parsed HTTP request value object."""
from __future__ import annotations

from typing import Mapping
from urllib.parse import parse_qs, unquote, urlsplit

from .headers import Headers

__all__ = ["Request"]


class Request:
    """An immutable-ish view of one parsed HTTP request.

    ``params`` is populated by the router after a successful match; everything
    else is filled by the parser.
    """

    __slots__ = (
        "method",
        "target",
        "version",
        "headers",
        "body",
        "path",
        "query",
        "params",
        "remote_addr",
    )

    def __init__(
        self,
        method: str,
        target: str,
        version: str,
        headers: Headers,
        body: bytes = b"",
        remote_addr: tuple[str, int] | None = None,
    ):
        self.method = method
        self.target = target
        self.version = version
        self.headers = headers
        self.body = body
        self.remote_addr = remote_addr or ("", 0)
        self.params: dict[str, str] = {}

        # Split target into a percent-decoded path and a parsed query string.
        split = urlsplit(target)
        # urlsplit keeps the path percent-encoded; decode it for routing/lookup.
        self.path = unquote(split.path) or "/"
        self.query: dict[str, list[str]] = parse_qs(split.query, keep_blank_values=True)

    # ----- convenience -----

    def header(self, name: str, default: str | None = None) -> str | None:
        return self.headers.get(name, default)

    @property
    def content_length(self) -> int:
        raw = self.headers.get("Content-Length")
        if raw is None:
            return 0
        try:
            return int(raw)
        except ValueError:
            return 0

    @property
    def keep_alive(self) -> bool:
        """Whether the *client* asked to keep the connection alive.

        HTTP/1.1 defaults to keep-alive unless ``Connection: close``; HTTP/1.0
        defaults to close unless ``Connection: keep-alive``.
        """
        conn = (self.headers.get("Connection") or "").lower()
        tokens = {t.strip() for t in conn.split(",")}
        if self.version == "HTTP/1.1":
            return "close" not in tokens
        return "keep-alive" in tokens

    def query_value(self, name: str, default: str | None = None) -> str | None:
        """Return the first query value for ``name``."""
        values = self.query.get(name)
        return values[0] if values else default

    def __repr__(self) -> str:
        return f"<Request {self.method} {self.target} {self.version}>"
