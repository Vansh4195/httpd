"""The httpd demo application.

Exercises every feature: text/html/json responses, path params, POST echo,
a chunked streaming route, custom error pages, and a static mount with MIME +
byte-range support.
"""
from __future__ import annotations

import os
import time

from .. import App, Response

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(HERE, "static")

app = App()


@app.route("/")
def index(req):
    return (
        "<!doctype html><html><head><meta charset='utf-8'><title>httpd</title></head>"
        "<body style='font-family:system-ui;margin:3rem'>"
        "<h1>httpd</h1>"
        "<p>A from-scratch HTTP/1.1 server in pure Python.</p>"
        "<ul>"
        "<li><a href='/health'>/health</a></li>"
        "<li><a href='/api/info'>/api/info</a> (JSON)</li>"
        "<li><a href='/users/42'>/users/42</a> (path param)</li>"
        "<li><a href='/stream'>/stream</a> (chunked)</li>"
        "<li><a href='/assets/index.html'>/assets/index.html</a> (static)</li>"
        "<li><a href='/assets/big.bin'>/assets/big.bin</a> (range-capable)</li>"
        "</ul></body></html>"
    )


@app.route("/health")
def health(req):
    return Response(200, "ok\n", {"Content-Type": "text/plain; charset=utf-8"})


@app.route("/api/info")
def info(req):
    return {
        "server": "httpd",
        "method": req.method,
        "path": req.path,
        "query": {k: v for k, v in req.query.items()},
        "remote": list(req.remote_addr),
    }


@app.route("/users/{uid}")
def user(req):
    return {"id": req.params["uid"], "kind": "user"}


@app.route("/api/echo", methods=["POST", "PUT"])
def echo(req):
    ctype = req.headers.get("Content-Type", "application/octet-stream")
    return Response(200, req.body, {"Content-Type": ctype})


@app.route("/stream")
def stream(req):
    def gen():
        for i in range(5):
            yield f"line {i}\n".encode("utf-8")
            time.sleep(0.01)

    return Response(200, gen(), {"Content-Type": "text/plain; charset=utf-8"})


@app.route("/slow")
def slow(req):
    # Used by the concurrency test to prove pool parallelism.
    delay = float(req.query_value("ms", "200")) / 1000.0
    time.sleep(delay)
    return Response(200, "done\n", {"Content-Type": "text/plain; charset=utf-8"})


@app.error_handler(404)
def not_found(req, exc):
    return Response(
        404,
        "<h1>404</h1><p>Nothing here. Try <a href='/'>home</a>.</p>",
        {"Content-Type": "text/html; charset=utf-8"},
    )


app.static("/assets", STATIC_DIR)
