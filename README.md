# httpd

A from-scratch **HTTP/1.1 web server in pure Python** — raw sockets only. No
`http.server`, no `socketserver`, no `asyncio`, no frameworks. Standard library
only, Python 3.9+.

It actually serves real traffic: every feature below is verified with `curl` and
an automated test suite that spins up a real server on a real socket — **107
passing tests** plus a 16-check `curl` smoke run, all green.

```text
$ python3 -m httpd
[INFO] httpd serving on http://127.0.0.1:8000 (workers=16)
```

## Why this is interesting

Most "build a web server" projects stop at `socket.accept()` + `b"HTTP/1.1 200
OK"`. This one goes all the way down to the parts that are genuinely hard and
where real servers get exploited:

- An **incremental, byte-accurate parser** that survives requests dribbled one
  byte per `recv()`, bare-`\n` line endings, and pipelined requests.
- **Request-smuggling defense** baked into framing: rejects `Content-Length` +
  `Transfer-Encoding` together, conflicting/duplicate `Content-Length`, multiple
  `Host` headers, and lenient integer parsing (`Content-Length: +5`, Unicode
  digits, underscores) that Python's `int()` would silently accept.
- **HTTP response-splitting (CWE-113) protection**: header serialization refuses
  to emit CR/LF/NUL/control bytes and falls back to a hard-coded `500` rather
  than letting attacker-controlled bytes reach the wire.
- **Double-guarded path traversal** protection on the static file server
  (`normpath` + `realpath` containment), plus full conditional-GET and byte-range
  semantics (`304`/`206`/`416`).
- A **graceful, race-free shutdown** using `selectors` + a self-pipe so a
  blocking `accept()` can be interrupted cleanly on `SIGINT`/`SIGTERM`.

## Features

- **Raw-socket TCP server** with a `selectors`-based, interruptible accept loop.
- **Incremental HTTP/1.1 request parser** — handles requests split across
  `recv()` calls, tolerates bare `\n`, enforces abuse limits, and frames bodies
  via `Content-Length` *or* chunked transfer-encoding.
- **Response builder** with three body shapes: bytes/str (fixed length), dict
  (JSON), and generators (streamed). Auto `Date`/`Server`/`Content-Length`.
- **Routing** with a Flask-style decorator API, a segment trie, path params
  (`/users/{uid}`), automatic `HEAD`/`OPTIONS`, and `405` with an `Allow` header.
- **Static-file serving** with correct MIME, `ETag`/`Last-Modified`, conditional
  GET (`If-None-Match` / `If-Modified-Since` → `304`), and **byte ranges**
  (`206 Partial Content`, suffix ranges, `416` + `Content-Range: bytes */size`).
- **Keep-alive** persistent connections with an idle read timeout, a
  max-requests cap, and request pipelining served in order.
- **Chunked transfer-encoding** for streaming responses of unknown length.
- **Bounded thread pool** for concurrency with a bounded job queue (backpressure
  → `503` when saturated past the grace window).
- **Graceful shutdown** on `SIGINT`/`SIGTERM`: stop accepting, finish in-flight
  requests, free the port immediately (`SO_REUSEADDR`).
- **Security**: request-smuggling defense (rejects `Content-Length` +
  `Transfer-Encoding` together), double-guarded path-traversal protection, and
  header/body size limits.

## Install

No runtime dependencies. Clone and run:

```bash
python3 -m httpd                 # serve the demo app on http://127.0.0.1:8000
python3 -m httpd --port 8080 --workers 32
python3 -m httpd --static ./public   # serve any directory as a static site
```

To run the tests you need `pytest`:

```bash
make venv     # creates .venv and installs pytest
make test
```

## Quick API

```python
from httpd import App, Response

app = App()

@app.route("/")
def index(req):
    return "<h1>hello from httpd</h1>"          # str -> 200 text/html

@app.route("/api/echo", methods=["POST"])
def echo(req):
    return Response(200, req.body)               # raw bytes back

@app.route("/users/{uid}")
def user(req):
    return {"id": req.params["uid"]}             # dict -> 200 application/json

@app.route("/stream")
def stream(req):
    def gen():
        for i in range(5):
            yield f"line {i}\n".encode()
    return Response(200, gen())                   # generator -> chunked

app.static("/assets", directory="public")        # MIME + range-capable

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=8000, workers=16)
```

## Verify it serves real requests

```bash
make smoke        # starts a server, hits every feature with curl, prints PASS/FAIL
```

Manual curl examples (against `python3 -m httpd`):

```bash
B=http://127.0.0.1:8000
curl -sS -D- $B/                                   # 200 + Date/Server/Content-Length
curl -sS -o /dev/null -w '%{http_code}\n' $B/nope  # 404
curl -sS -I $B/assets/index.html                   # HEAD: headers, no body
curl -sS -D- -o /dev/null -r 0-99 $B/assets/big.bin   # 206 + Content-Range
curl -sS -D- -o /dev/null -H 'Range: bytes=9e9-' $B/assets/big.bin  # 416
curl -sS -v $B/a $B/b 2>&1 | grep -i 'Re-using'    # keep-alive reuse
curl -sS -D- $B/stream | grep -i chunked           # Transfer-Encoding: chunked
seq 200 | xargs -P50 -I{} curl -sS -o /dev/null -w '%{http_code}\n' $B/health | sort | uniq -c
```

## Real demo output

Captured live against `python3 -m httpd` (every byte below is produced by this
server, not mocked):

```http
# GET /health — auto Date/Server/Content-Length + keep-alive negotiation
HTTP/1.1 200 OK
Content-Type: text/plain; charset=utf-8
Connection: keep-alive
Keep-Alive: timeout=5, max=100
Date: Sat, 20 Jun 2026 09:56:20 GMT
Server: httpd
Content-Length: 3

# GET /api/info — handler returns a dict, coerced to JSON
{"server": "httpd", "method": "GET", "path": "/api/info", "query": {}, "remote": ["127.0.0.1", 53327]}

# GET /assets/big.bin  (Range: bytes=0-99) — 206 Partial Content
HTTP/1.1 206 Partial Content
Accept-Ranges: bytes
Content-Range: bytes 0-99/262144
Content-Length: 100

# GET /assets/big.bin  (Range: bytes=99999999-) — unsatisfiable
HTTP/1.1 416 Range Not Satisfiable
Content-Range: bytes */262144

# DELETE /health — method not allowed, with the correct Allow set
HTTP/1.1 405 Method Not Allowed
Allow: GET, HEAD, OPTIONS

# GET /stream — generator handler streamed without a known length
HTTP/1.1 200 OK
Transfer-Encoding: chunked
```

100 concurrent requests, 25 in flight at once — all served:

```text
$ seq 100 | xargs -P25 -I{} curl -sS -o /dev/null -w '%{http_code}\n' :8000/health | sort | uniq -c
 100 200
```

Test + smoke run:

```text
$ make test
107 passed in 0.97s

$ make smoke
================ RESULT: 16 passed, 0 failed ================
```

## Architecture

```
httpd/
├── server.py       TCPServer: socket lifecycle, accept loop, graceful shutdown
├── pool.py         ThreadPool: bounded workers + bounded job queue (backpressure)
├── connection.py   Connection: the per-socket keep-alive request/response FSM
├── app.py          App: routing decorators, static mounts, run/serve/shutdown
├── router.py       Router: trie matching, path params, 404/405/OPTIONS
├── static.py       StaticFiles: resolution, MIME, ranges, conditional GET
├── errors.py       HTTPError hierarchy (the single "always respond" funnel)
├── config.py       ServerConfig dataclass (all tunables)
├── log.py          access log (Common Log Format) + server log
├── http/
│   ├── parser.py   incremental, byte-accurate request parser
│   ├── request.py  parsed request value object
│   ├── response.py status/headers/body builder + chunked serialization
│   ├── headers.py  case-insensitive multidict
│   └── status.py   reason phrases
└── demo/           the demo app + static assets
```

The three hard parts are isolated and individually testable: the **parser**
(pure bytes→Request), the **connection FSM** (keep-alive/chunked), and the
**accept loop** (selectors + self-pipe for clean shutdown).

### Design notes & known limits

- Thread pool, not async: HTTP serving is I/O-bound (socket and file I/O release
  the GIL), so threads scale well here. CPU-bound handlers won't scale past one
  core — an explicit non-goal. `pool.py` is the seam to swap later.
- Single byte-range only; `multipart/byteranges` is intentionally unsupported.
- No TLS/HTTP/2/compression — out of scope by design.
- Slow-loris is mitigated (header read deadline, idle timeout, bounded buffers)
  but this is not a hardened public-internet edge server.

## Tests

~2,200 lines of server, **107 tests** across seven files — each spins up a real
server on a real socket or drives the parser/router/response directly:

| File | What it covers |
| --- | --- |
| `test_parser.py` | incremental reads, split headers, bare LF, chunked decode |
| `test_hardening.py` | smuggling, response-splitting, control chars, abuse limits |
| `test_router.py` | trie matching, path params, literal-vs-param precedence, 405 |
| `test_static.py` | MIME, ETag/Last-Modified, conditional GET, ranges, traversal |
| `test_response.py` | body coercion, chunked framing, Content-Length invariants |
| `test_e2e_curl.py` | real `curl` round-trips against a live server |
| `test_concurrency.py` | thread-pool parallelism, keep-alive, backpressure |

```bash
make venv && make test     # 107 passed
make smoke                 # 16/16 curl checks PASS
```

## License

MIT © Vansh Singh
