"""Per-connection lifecycle: the keep-alive request/response FSM.

One :class:`Connection` runs on a pool worker for the life of one TCP socket.
It reads requests, dispatches them, writes responses, and decides whether to
keep the connection alive. Every error funnels through the renderer so a worker
never dies and a client always gets a response.
"""
from __future__ import annotations

import html
import socket
from typing import Callable

from .config import ServerConfig
from .errors import HTTPError, InternalServerError
from .http.parser import read_request
from .http.request import Request
from .http.response import Response
from .log import access_line, get_access_logger, get_server_logger

__all__ = ["Connection"]

Dispatcher = Callable[[Request], Response]
ErrorRenderer = Callable[[HTTPError, "Request | None"], Response]


class Connection:
    def __init__(
        self,
        sock: socket.socket,
        addr: tuple[str, int],
        config: ServerConfig,
        dispatch: Dispatcher,
        render_error: ErrorRenderer,
        is_draining: Callable[[], bool],
    ):
        self.sock = sock
        self.addr = addr
        self.config = config
        self.dispatch = dispatch
        self.render_error = render_error
        self.is_draining = is_draining
        self._access = get_access_logger()
        self._log = get_server_logger()

    def handle(self) -> None:
        sock = self.sock
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        sock.settimeout(self.config.keep_alive_timeout)

        buffer = bytearray()
        served = 0
        try:
            while True:
                request: Request | None
                try:
                    request = read_request(
                        sock,
                        buffer,
                        self.config,
                        self.addr,
                        on_continue=self._send_100_continue,
                    )
                except socket.timeout:
                    break  # idle keep-alive expiry
                except (ConnectionError, OSError):
                    break
                except HTTPError as exc:
                    # Framing-level error: respond then close (buffer is suspect).
                    self._write_error(exc, None)
                    break

                if request is None:
                    break  # clean EOF, nothing buffered

                keep = self._decide_keep_alive(request, served)
                response = self._produce_response(request)

                response.headers.set("Connection", "keep-alive" if keep else "close")
                if keep:
                    response.headers.set(
                        "Keep-Alive",
                        f"timeout={int(self.config.keep_alive_timeout)}, "
                        f"max={self.config.max_requests_per_conn}",
                    )

                ok = self._write_response(response, head_only=(request.method == "HEAD"))
                served += 1
                self._log_access(request, response)

                if not keep or not ok:
                    break
        finally:
            self._close()

    # ----- decisions -----

    def _decide_keep_alive(self, request: Request, served: int) -> bool:
        if self.is_draining():
            return False
        if served + 1 >= self.config.max_requests_per_conn:
            return False
        return request.keep_alive

    # ----- response production -----

    def _produce_response(self, request: Request) -> Response:
        try:
            return self.dispatch(request)
        except HTTPError as exc:
            return self.render_error(exc, request)
        except Exception:  # noqa: BLE001 - convert any handler crash to a 500
            self._log.exception("handler raised for %s %s", request.method, request.target)
            return self.render_error(InternalServerError(), request)

    # ----- I/O -----

    def _send_100_continue(self) -> None:
        try:
            self.sock.sendall(b"HTTP/1.1 100 Continue\r\n\r\n")
        except OSError:
            pass

    # A last-resort response used only when a response cannot even be serialized
    # (e.g. a handler smuggled CR/LF into a header). Sent before any other bytes.
    _HARD_500 = (
        b"HTTP/1.1 500 Internal Server Error\r\n"
        b"Connection: close\r\n"
        b"Content-Type: text/plain; charset=utf-8\r\n"
        b"Content-Length: 25\r\n\r\n"
        b"500 Internal Server Error"
    )

    def _write_response(self, response: Response, head_only: bool) -> bool:
        """Serialize and send a response. Return False if the client vanished."""
        # Serialize the head first. If this raises (illegal header bytes, e.g. a
        # CR/LF injection attempt), we have sent nothing yet and can safely fall
        # back to a hard-coded 500 rather than splitting the response.
        try:
            head = response.serialize_head(self.config.server_name)
        except ValueError:
            self._log.error("refusing to serialize response with illegal headers")
            try:
                self.sock.sendall(self._HARD_500)
            except OSError:
                pass
            return False  # close the connection; the response is untrustworthy
        try:
            self.sock.sendall(head)
            if not head_only:
                for chunk in response.iter_wire_body():
                    self.sock.sendall(chunk)
            return True
        except (BrokenPipeError, ConnectionResetError):
            return False  # client hung up mid-response; abandon, do not crash
        except OSError:
            return False

    def _write_error(self, exc: HTTPError, request: Request | None) -> None:
        response = self.render_error(exc, request)
        response.headers.set("Connection", "close")
        self._write_response(response, head_only=False)
        if request is not None:
            self._log_access(request, response)

    def _log_access(self, request: Request, response: Response) -> None:
        length = 0
        cl = response.headers.get("Content-Length")
        if cl is not None:
            try:
                length = int(cl)
            except ValueError:
                length = 0
        line = access_line(
            self.addr,
            request.method,
            request.target,
            request.version,
            response.status,
            length,
        )
        self._access.info(line)

    def _close(self) -> None:
        try:
            self.sock.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


def default_error_response(exc: HTTPError, request: Request | None) -> Response:
    """Render a default HTML error page for an HTTPError."""
    from .http.status import reason_phrase

    reason = reason_phrase(exc.status)
    message = html.escape(exc.message or reason)
    body = (
        "<!doctype html><html><head><meta charset='utf-8'>"
        f"<title>{exc.status} {reason}</title></head>"
        "<body style='font-family:system-ui,sans-serif;margin:3rem'>"
        f"<h1>{exc.status} {html.escape(reason)}</h1>"
        f"<p>{message}</p><hr><p><small>httpd</small></p>"
        "</body></html>"
    ).encode("utf-8")
    headers = dict(exc.headers)
    headers["Content-Type"] = "text/html; charset=utf-8"
    return Response(exc.status, body, headers)
