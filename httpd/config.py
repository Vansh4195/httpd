"""Server configuration.

A single dataclass holding every tunable. After ``App.run()`` starts this is
treated as read-only, so the hot request path needs no locks to read it.
"""
from __future__ import annotations

from dataclasses import dataclass

__all__ = ["ServerConfig"]


@dataclass
class ServerConfig:
    """Tunables for the server. All sizes are in bytes, all times in seconds."""

    host: str = "127.0.0.1"
    port: int = 8000

    # Concurrency
    workers: int = 16
    backlog: int = 128
    queue_factor: int = 4  # job-queue maxsize = workers * queue_factor
    accept_submit_timeout: float = 5.0  # block this long before refusing (503)

    # Keep-alive
    keep_alive_timeout: float = 5.0  # idle socket read timeout between requests
    max_requests_per_conn: int = 100  # cap requests served on one connection

    # Slow-loris / abuse guards
    header_read_timeout: float = 10.0  # max wall time to receive one request's head
    max_header_line: int = 8 * 1024  # 8 KiB per header line
    max_headers: int = 100  # max number of header fields
    max_header_total: int = 64 * 1024  # 64 KiB for the whole header block
    max_request_line: int = 8 * 1024  # 8 KiB for "METHOD TARGET VERSION"
    max_body: int = 16 * 1024 * 1024  # 16 MiB request body cap

    # I/O block sizes
    recv_size: int = 64 * 1024
    file_block: int = 64 * 1024

    # Shutdown
    shutdown_grace: float = 10.0  # seconds to let in-flight requests finish

    # Behaviour
    server_name: str = "httpd"
