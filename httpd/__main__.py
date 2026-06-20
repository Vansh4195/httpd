"""``python -m httpd`` — serve the demo app, or a static directory.

Usage:
    python -m httpd                         # serve the demo app on :8000
    python -m httpd --host 0.0.0.0 --port 8080 --workers 32
    python -m httpd --static ./public       # serve a directory as a static site
"""
from __future__ import annotations

import argparse
import sys

from . import App, ServerConfig


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="httpd", description="from-scratch HTTP/1.1 server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--workers", type=int, default=16)
    parser.add_argument("--backlog", type=int, default=128)
    parser.add_argument("--static", metavar="DIR", help="serve DIR as a static site at /")
    args = parser.parse_args(argv)

    config = ServerConfig(host=args.host, port=args.port, workers=args.workers, backlog=args.backlog)

    if args.static:
        app = App(config=config)
        app.static("/", args.static)
    else:
        from .demo.app import app as demo_app

        app = demo_app
        app.config = config

    # The server logs the actual bound address once the socket is listening
    # (see TCPServer.serve_forever), so a bind failure surfaces loudly rather
    # than printing a port we never managed to bind.
    try:
        app.run()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
