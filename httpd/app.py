"""The public ``App``: decorator routing, static mounts, run/serve/shutdown."""
from __future__ import annotations

import signal
import threading
from typing import Callable

from .config import ServerConfig
from .connection import default_error_response
from .errors import HTTPError, NotFound
from .http.request import Request
from .http.response import Response
from .router import Router
from .server import TCPServer
from .static import StaticFiles

__all__ = ["App"]

Handler = Callable[..., object]


class App:
    """A small HTTP application with Flask-shaped routing over hand-rolled HTTP."""

    def __init__(self, *, config: ServerConfig | None = None):
        self.config = config or ServerConfig()
        self._router = Router()
        self._static_mounts: list[tuple[str, StaticFiles]] = []
        self._error_handlers: dict[int, Callable[[Request | None, HTTPError], object]] = {}
        self._server: TCPServer | None = None

    # ----- routing API -----

    def route(self, path: str, methods: list[str] | tuple[str, ...] = ("GET",)) -> Callable[[Handler], Handler]:
        """Decorator: register ``func`` as the handler for ``path``."""
        def decorator(func: Handler) -> Handler:
            self.add_route(path, func, tuple(methods))
            return func

        return decorator

    def add_route(self, path: str, handler: Handler, methods: tuple[str, ...] = ("GET",)) -> None:
        self._router.add(path, handler, tuple(methods))

    def static(self, mount: str, directory: str, *, index: str = "index.html") -> None:
        """Mount a directory of static files at the URL prefix ``mount``."""
        mount = "/" + mount.strip("/")
        files = StaticFiles(directory, index=index, config=self.config)
        self._static_mounts.append((mount, files))

    def error_handler(self, status: int) -> Callable[[Callable], Callable]:
        """Decorator: register a custom error page for ``status``."""
        def decorator(func: Callable[[Request | None, HTTPError], object]) -> Callable:
            self._error_handlers[status] = func
            return func

        return decorator

    # ----- request dispatch -----

    def dispatch(self, request: Request) -> Response:
        """Route a request to a handler or static mount and coerce the result."""
        # Static mounts take precedence on their prefixes. The root mount ("/")
        # is a special case: it matches every path, with the whole path as the
        # file-relative portion. Otherwise we require an exact match or a true
        # "/"-delimited prefix so that mounting "/assets" never also captures
        # "/assets-extra" (the "+ '/'" guards that boundary).
        for mount, files in self._static_mounts:
            if mount == "/":
                rel = request.path
            elif request.path == mount or request.path.startswith(mount + "/"):
                rel = request.path[len(mount) :]
            else:
                continue
            return files.serve(request, rel)

        handler, params = self._router.match(request.method, request.path)
        request.params = params
        result = handler(request)
        return self._coerce(result)

    @staticmethod
    def _coerce(result: object) -> Response:
        """Turn a handler return value into a Response."""
        if isinstance(result, Response):
            return result
        if isinstance(result, (bytes, bytearray)):
            return Response(200, bytes(result))
        if isinstance(result, str):
            return Response(200, result)
        if isinstance(result, dict):
            return Response.json(result)
        if isinstance(result, tuple) and len(result) == 2:
            status, body = result
            return Response(int(status), body)
        if result is None:
            return Response(204, b"")
        # Fallback: stringify.
        return Response(200, str(result))

    def render_error(self, exc: HTTPError, request: Request | None) -> Response:
        """Render an error using a registered handler or the default page."""
        custom = self._error_handlers.get(exc.status)
        if custom is not None:
            try:
                result = custom(request, exc)
                response = self._coerce(result)
                # Preserve mandatory error headers (e.g. Allow on 405).
                for name, value in exc.headers.items():
                    response.headers.setdefault(name, value)
                if response.status == 200:
                    response.status = exc.status
                return response
            except Exception:  # noqa: BLE001 - fall back if the custom page fails
                pass
        return default_error_response(exc, request)

    # ----- lifecycle -----

    def serve_forever(self) -> None:
        self._server = TCPServer(self.config, self.dispatch, self.render_error)
        self._server.serve_forever()

    @property
    def port(self) -> int:
        return self._server.port if self._server else self.config.port

    def run(
        self,
        host: str | None = None,
        port: int | None = None,
        *,
        workers: int | None = None,
        backlog: int | None = None,
    ) -> None:
        """Bind and serve until SIGINT/SIGTERM, then shut down gracefully."""
        if host is not None:
            self.config.host = host
        if port is not None:
            self.config.port = port
        if workers is not None:
            self.config.workers = workers
        if backlog is not None:
            self.config.backlog = backlog

        self._server = TCPServer(self.config, self.dispatch, self.render_error)

        installed = self._install_signal_handlers()
        try:
            self._server.serve_forever()
        finally:
            if installed:
                self._restore_signal_handlers(installed)

    def _install_signal_handlers(self):
        if threading.current_thread() is not threading.main_thread():
            return None  # signals can only be installed on the main thread
        previous = {}

        def handler(_signum, _frame):
            if self._server is not None:
                self._server.shutdown()

        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                previous[sig] = signal.signal(sig, handler)
            except (ValueError, OSError):
                pass
        return previous

    @staticmethod
    def _restore_signal_handlers(previous) -> None:
        for sig, prev in previous.items():
            try:
                signal.signal(sig, prev)
            except (ValueError, OSError):
                pass

    def shutdown(self) -> None:
        if self._server is not None:
            self._server.shutdown()
