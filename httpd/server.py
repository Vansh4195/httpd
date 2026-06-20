"""TCP server: socket lifecycle, accept loop, graceful shutdown.

The accept loop uses ``selectors`` plus a self-pipe so a blocking ``accept`` can
be interrupted cleanly on shutdown — no SIGINT-in-accept races, no busy polling.
"""
from __future__ import annotations

import os
import selectors
import socket
import threading
from typing import Callable

from .config import ServerConfig
from .connection import Connection
from .errors import HTTPError
from .http.request import Request
from .http.response import Response
from .log import get_server_logger
from .pool import ThreadPool

__all__ = ["TCPServer"]

Dispatcher = Callable[[Request], Response]
ErrorRenderer = Callable[[HTTPError, "Request | None"], Response]


class TCPServer:
    def __init__(
        self,
        config: ServerConfig,
        dispatch: Dispatcher,
        render_error: ErrorRenderer,
    ):
        self.config = config
        self.dispatch = dispatch
        self.render_error = render_error
        self._log = get_server_logger()

        self._listen_sock: socket.socket | None = None
        self._selector: selectors.BaseSelector | None = None
        self._wake_r: int = -1
        self._wake_w: int = -1
        self._pool = ThreadPool(config.workers, config.queue_factor)
        self._draining = threading.Event()
        self._stopped = threading.Event()
        self._actual_port: int | None = None

    # ----- lifecycle -----

    def _make_listen_socket(self) -> socket.socket:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((self.config.host, self.config.port))
        sock.listen(self.config.backlog)
        sock.setblocking(False)
        self._actual_port = sock.getsockname()[1]
        return sock

    @property
    def port(self) -> int:
        """The bound port (resolves ephemeral ``port=0`` after start)."""
        if self._actual_port is None:
            return self.config.port
        return self._actual_port

    def is_draining(self) -> bool:
        return self._draining.is_set()

    def serve_forever(self) -> None:
        """Bind, accept, and dispatch connections until :meth:`shutdown`."""
        self._pool.start()
        self._listen_sock = self._make_listen_socket()
        self._selector = selectors.DefaultSelector()
        self._wake_r, self._wake_w = os.pipe()
        os.set_blocking(self._wake_r, False)

        self._selector.register(self._listen_sock, selectors.EVENT_READ, data="listen")
        self._selector.register(self._wake_r, selectors.EVENT_READ, data="wake")

        self._log.info(
            "httpd serving on http://%s:%d (workers=%d)",
            self.config.host,
            self.port,
            self.config.workers,
        )

        try:
            while not self._draining.is_set():
                events = self._selector.select(timeout=1.0)
                for key, _mask in events:
                    if key.data == "wake":
                        self._drain_wake_pipe()
                        # Shutdown requested.
                        self._draining.set()
                        break
                    if key.data == "listen":
                        self._accept_ready()
                if self._draining.is_set():
                    break
        finally:
            self._teardown()

    def _accept_ready(self) -> None:
        assert self._listen_sock is not None
        while True:
            try:
                conn, addr = self._listen_sock.accept()
            except BlockingIOError:
                return  # no more pending connections
            except OSError:
                return
            conn.setblocking(True)
            job = self._make_job(conn, addr)
            # Block briefly so transient bursts are absorbed rather than reset;
            # only refuse when the pool stays saturated past the grace window.
            if not self._pool.submit(job, timeout=self.config.accept_submit_timeout):
                # Queue saturated: refuse this connection (backpressure).
                self._reject_overloaded(conn, addr)

    def _make_job(self, conn: socket.socket, addr: tuple[str, int]) -> Callable[[], None]:
        def job() -> None:
            Connection(
                conn,
                addr,
                self.config,
                self.dispatch,
                self.render_error,
                self.is_draining,
            ).handle()

        return job

    def _reject_overloaded(self, conn: socket.socket, addr: tuple[str, int]) -> None:
        body = b"503 Service Unavailable\n"
        try:
            conn.sendall(
                b"HTTP/1.1 503 Service Unavailable\r\n"
                b"Connection: close\r\n"
                b"Content-Type: text/plain; charset=utf-8\r\n"
                b"Content-Length: %d\r\n\r\n" % len(body)
                + body
            )
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def _drain_wake_pipe(self) -> None:
        try:
            while True:
                data = os.read(self._wake_r, 4096)
                if not data:
                    break
        except (BlockingIOError, OSError):
            pass

    def shutdown(self) -> None:
        """Signal the accept loop to stop (safe to call from any thread/signal)."""
        self._draining.set()
        if self._wake_w != -1:
            try:
                os.write(self._wake_w, b"x")
            except OSError:
                pass

    def _teardown(self) -> None:
        if self._stopped.is_set():
            return
        self._stopped.set()
        self._log.info("draining: closing listener, finishing in-flight requests")

        if self._selector is not None:
            try:
                self._selector.close()
            except Exception:  # noqa: BLE001
                pass
        if self._listen_sock is not None:
            try:
                self._listen_sock.close()
            except OSError:
                pass

        # Let in-flight connections finish their current response, then stop.
        self._pool.shutdown(wait=True, timeout=self.config.shutdown_grace)

        for fd in (self._wake_r, self._wake_w):
            if fd != -1:
                try:
                    os.close(fd)
                except OSError:
                    pass
        self._log.info("httpd stopped")
