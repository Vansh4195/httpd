#!/usr/bin/env bash
# Smoke test: start httpd, hit every feature with curl, report pass/fail.
# Usage: scripts/smoke.sh   (starts its own server on an ephemeral-ish port)
set -u

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BIG="${ROOT}/httpd/demo/static/big.bin"
PYTHON="${PYTHON:-python3}"

# Pick a free TCP port (avoid colliding with anything already listening).
PORT="${PORT:-$("$PYTHON" -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()')}"
B="http://127.0.0.1:${PORT}"

PASS=0
FAIL=0

ok()   { echo "  PASS: $1"; PASS=$((PASS+1)); }
bad()  { echo "  FAIL: $1"; FAIL=$((FAIL+1)); }

check() { # check "name" expected actual
  if [ "$2" = "$3" ]; then ok "$1 ($3)"; else bad "$1 (expected $2, got $3)"; fi
}

contains() { # contains "name" needle haystack
  case "$3" in *"$2"*) ok "$1";; *) bad "$1 (missing: $2)";; esac
}

echo "Starting httpd on :${PORT} ..."
HTTPD_QUIET=1 "$PYTHON" -m httpd --port "$PORT" >/tmp/httpd_smoke.log 2>&1 &
SERVER_PID=$!
trap 'kill -TERM "$SERVER_PID" 2>/dev/null' EXIT

for _ in $(seq 1 40); do
  curl -s -o /dev/null "$B/health" 2>/dev/null && break
  sleep 0.2
done

# Guard against a foreign server squatting on the port: it must be ours.
SRV="$(curl -sSI "$B/health" | awk -F': ' 'tolower($1)=="server"{print $2}' | tr -d '\r')"
if [ "$SRV" != "httpd" ]; then
  echo "ERROR: server on :${PORT} is not httpd (Server: '${SRV}'). Aborting." >&2
  cat /tmp/httpd_smoke.log >&2
  exit 2
fi

echo "Running checks..."

check "GET /health"          "ok" "$(curl -sS "$B/health" | tr -d '\n' | sed 's/[[:space:]]//g')"
check "404 unknown route"    "404" "$(curl -sS -o /dev/null -w '%{http_code}' "$B/nope")"
check "JSON path param"      "200" "$(curl -sS -o /dev/null -w '%{http_code}' "$B/users/7")"
check "POST echo status"     "200" "$(curl -sS -o /dev/null -w '%{http_code}' -X POST --data 'hi' "$B/api/echo")"

H_HEAD="$(curl -sS -I "$B/assets/index.html")"
contains "HEAD has Content-Length" "Content-Length:" "$H_HEAD"

H_405="$(curl -sS -D- -o /dev/null -X DELETE "$B/health")"
contains "405 has Allow header" "Allow:" "$H_405"

H_RANGE="$(curl -sS -D- -o /dev/null -r 0-99 "$B/assets/big.bin")"
contains "206 Partial Content" "206 Partial Content" "$H_RANGE"
contains "Content-Range correct" "Content-Range: bytes 0-99/262144" "$H_RANGE"

H_416="$(curl -sS -D- -o /dev/null -H 'Range: bytes=99999999-' "$B/assets/big.bin")"
contains "416 unsatisfiable" "416" "$H_416"
contains "416 Content-Range */size" "bytes */262144" "$H_416"

H_CHUNK="$(curl -sS -D- "$B/stream")"
contains "Transfer-Encoding chunked" "chunked" "$H_CHUNK"

KA="$(curl -sS -v "$B/health" "$B/health" 2>&1)"
contains "keep-alive connection reuse" "Re-using existing connection" "$KA"

ET="$(curl -sSI "$B/assets/index.html" | awk -F': ' 'tolower($1)=="etag"{print $2}' | tr -d '\r')"
check "304 If-None-Match" "304" "$(curl -sS -o /dev/null -w '%{http_code}' -H "If-None-Match: $ET" "$B/assets/index.html")"

# Byte-exact range + echo round-trips.
curl -sS -r 100-109 "$B/assets/big.bin" > /tmp/smoke_range.bin
"$PYTHON" - "$BIG" <<'PY'
import sys
expect = bytes((i % 256) for i in range(100, 110))
with open("/tmp/smoke_range.bin","rb") as f: got = f.read()
sys.exit(0 if got == expect else 1)
PY
check "range payload byte-exact" "0" "$?"

curl -sS -X POST --data-binary @"$BIG" "$B/api/echo" > /tmp/smoke_echo.bin
cmp -s /tmp/smoke_echo.bin "$BIG"
check "POST echo byte-exact" "0" "$?"

# Concurrency: 100 requests, 25 parallel.
CODES="$(seq 100 | xargs -P25 -I{} curl -sS -o /dev/null -w '%{http_code}\n' "$B/health" | sort -u)"
check "100 concurrent all 200" "200" "$CODES"

echo
echo "================ RESULT: ${PASS} passed, ${FAIL} failed ================"
[ "$FAIL" -eq 0 ]
