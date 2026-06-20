"""Access logging (Common Log Format) and a structured server logger."""
from __future__ import annotations

import logging
import os
import sys
from datetime import datetime, timezone

__all__ = ["get_server_logger", "get_access_logger", "access_line"]

# Set HTTPD_QUIET=1 to silence access/server output (used by the test suite).
_QUIET = os.environ.get("HTTPD_QUIET", "") not in ("", "0", "false", "False")


def _make_logger(name: str, fmt: str) -> logging.Logger:
    logger = logging.getLogger(name)
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter(fmt))
        logger.addHandler(handler)
        logger.setLevel(logging.WARNING if _QUIET else logging.INFO)
        logger.propagate = False
    return logger


def get_server_logger() -> logging.Logger:
    return _make_logger("httpd.server", "%(asctime)s [%(levelname)s] %(message)s")


def get_access_logger() -> logging.Logger:
    return _make_logger("httpd.access", "%(message)s")


def access_line(
    remote_addr: tuple[str, int],
    method: str,
    target: str,
    version: str,
    status: int,
    length: int,
) -> str:
    """Format one Common Log Format line."""
    ip = remote_addr[0] if remote_addr else "-"
    now = datetime.now(timezone.utc).strftime("%d/%b/%Y:%H:%M:%S +0000")
    size = str(length) if length else "-"
    return f'{ip} - - [{now}] "{method} {target} {version}" {status} {size}'
