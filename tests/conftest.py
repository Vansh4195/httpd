"""Shared test fixtures: a real httpd server on an ephemeral port in a thread."""
from __future__ import annotations

import os
import socket
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from httpd import App, ServerConfig  # noqa: E402
from httpd.demo.app import app as demo_app  # noqa: E402


def _wait_until_up(port: int, timeout: float = 5.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return
        except OSError:
            time.sleep(0.02)
    raise RuntimeError(f"server on port {port} did not come up")


@pytest.fixture(scope="session")
def server():
    """Start the demo app on an ephemeral port; yield its base URL."""
    config = ServerConfig(host="127.0.0.1", port=0, workers=8)
    demo_app.config = config
    server_obj_holder: dict[str, object] = {}

    def run() -> None:
        demo_app.serve_forever()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()

    # Wait for the underlying TCPServer to bind and expose its port.
    deadline = time.time() + 5.0
    while time.time() < deadline:
        if demo_app._server is not None and demo_app._server.port:  # type: ignore[attr-defined]
            break
        time.sleep(0.02)
    port = demo_app.port
    _wait_until_up(port)

    yield f"http://127.0.0.1:{port}"

    demo_app.shutdown()
    thread.join(timeout=5.0)


@pytest.fixture(scope="session")
def base_url(server) -> str:
    return server
