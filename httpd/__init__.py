"""httpd — a from-scratch HTTP/1.1 web server in pure Python.

Raw sockets only: no ``http.server``, ``socketserver``, ``asyncio``, or
third-party frameworks. Standard library only.
"""
from .app import App
from .config import ServerConfig
from .errors import (
    BadRequest,
    Forbidden,
    HTTPError,
    InternalServerError,
    MethodNotAllowed,
    NotFound,
    PayloadTooLarge,
    RangeNotSatisfiable,
)
from .http.headers import Headers
from .http.request import Request
from .http.response import Response
from .router import Router
from .static import StaticFiles

__version__ = "1.0.0"

__all__ = [
    "App",
    "Router",
    "Request",
    "Response",
    "Headers",
    "StaticFiles",
    "ServerConfig",
    "HTTPError",
    "BadRequest",
    "Forbidden",
    "NotFound",
    "MethodNotAllowed",
    "PayloadTooLarge",
    "RangeNotSatisfiable",
    "InternalServerError",
    "__version__",
]
