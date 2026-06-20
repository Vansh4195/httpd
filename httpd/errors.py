"""HTTP error hierarchy.

Every error path in the server funnels through :class:`HTTPError`. The parser,
router, static handler, and user handlers all raise these; the connection layer
catches them and renders a response. This is the single mechanism guaranteeing
"never crash a worker, always send a response".
"""
from __future__ import annotations

from typing import Sequence

from .http.status import reason_phrase

__all__ = [
    "HTTPError",
    "BadRequest",
    "NotFound",
    "Forbidden",
    "MethodNotAllowed",
    "LengthRequired",
    "PayloadTooLarge",
    "RangeNotSatisfiable",
    "RequestHeaderFieldsTooLarge",
    "RequestTimeout",
    "NotImplementedError501",
    "VersionNotSupported",
    "InternalServerError",
]


class HTTPError(Exception):
    """Base class for all HTTP-level errors.

    ``status`` is the HTTP status code. ``message`` is human-readable text shown
    in the default error page. ``headers`` are extra response headers (e.g. an
    ``Allow`` header on a 405).
    """

    status: int = 500

    def __init__(self, message: str | None = None, *, headers: dict | None = None):
        self.message = message or reason_phrase(self.status)
        self.headers = headers or {}
        super().__init__(f"{self.status} {self.message}")


class BadRequest(HTTPError):
    status = 400


class Forbidden(HTTPError):
    status = 403


class NotFound(HTTPError):
    status = 404


class MethodNotAllowed(HTTPError):
    status = 405

    def __init__(self, allow: Sequence[str], message: str | None = None):
        allow_value = ", ".join(sorted(set(allow)))
        super().__init__(message, headers={"Allow": allow_value})
        self.allow = list(allow)


class LengthRequired(HTTPError):
    status = 411


class PayloadTooLarge(HTTPError):
    status = 413


class RangeNotSatisfiable(HTTPError):
    status = 416

    def __init__(self, size: int, message: str | None = None):
        super().__init__(message, headers={"Content-Range": f"bytes */{size}"})
        self.size = size


class RequestHeaderFieldsTooLarge(HTTPError):
    status = 431


class RequestTimeout(HTTPError):
    status = 408


class NotImplementedError501(HTTPError):
    status = 501


class VersionNotSupported(HTTPError):
    status = 505


class InternalServerError(HTTPError):
    status = 500
