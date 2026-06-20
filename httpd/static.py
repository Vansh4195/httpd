"""Static-file serving: path resolution, MIME, conditional GET, byte ranges.

This is the most correctness-dense area. Path traversal is guarded twice
(``normpath`` plus a ``commonpath`` containment check). Range support covers a
single range (``bytes=START-END`` / open-ended / suffix); multipart byteranges
are explicitly unsupported.
"""
from __future__ import annotations

import mimetypes
import os
from email.utils import formatdate, parsedate_to_datetime
from typing import Iterator

from .config import ServerConfig
from .errors import Forbidden, NotFound, RangeNotSatisfiable
from .http.request import Request
from .http.response import Response

__all__ = ["StaticFiles"]

mimetypes.init()


class StaticFiles:
    """Serve files from a directory, with MIME, ranges, and conditional GET."""

    def __init__(self, directory: str, index: str = "index.html", config: ServerConfig | None = None):
        self.root = os.path.realpath(directory)
        self.index = index
        self.config = config or ServerConfig()

    # ----- resolution -----

    def resolve(self, rel_path: str) -> str:
        """Map a request path (relative to the mount) to a safe absolute file.

        Raises :class:`NotFound` for traversal attempts or missing files, and
        :class:`Forbidden` for non-regular files.
        """
        if "\x00" in rel_path:
            raise NotFound("null byte in path")
        rel_path = rel_path.lstrip("/")
        # Reject absolute or drive-style paths defensively.
        candidate = os.path.normpath(os.path.join(self.root, rel_path))
        # Containment check: realpath must live under root.
        real = os.path.realpath(candidate)
        if real != self.root and not real.startswith(self.root + os.sep):
            raise NotFound("path escapes static root")

        if os.path.isdir(real):
            real = os.path.join(real, self.index)
            if real != self.root and not os.path.realpath(real).startswith(self.root + os.sep):
                raise NotFound("index path escapes static root")

        if not os.path.exists(real):
            raise NotFound("file not found")
        if not os.path.isfile(real):
            raise Forbidden("not a regular file")
        return real

    # ----- response building -----

    def serve(self, request: Request, rel_path: str) -> Response:
        path = self.resolve(rel_path)
        st = os.stat(path)
        size = st.st_size

        etag = '"%x-%x"' % (int(st.st_mtime_ns), size)
        last_modified = formatdate(st.st_mtime, usegmt=True)
        content_type = mimetypes.guess_type(path)[0] or "application/octet-stream"

        base_headers = {
            "Content-Type": content_type,
            "Accept-Ranges": "bytes",
            "ETag": etag,
            "Last-Modified": last_modified,
        }

        # Conditional GET: 304 if the client's cached copy is still valid.
        if self._not_modified(request, etag, st.st_mtime):
            return Response(304, b"", base_headers)

        # Range request handling (single range).
        range_header = request.headers.get("Range")
        if range_header and self._range_applies(request, etag, last_modified):
            start, end = self._parse_range(range_header, size)
            length = end - start + 1
            headers = dict(base_headers)
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
            headers["Content-Length"] = str(length)
            body = self._file_window(path, start, length)
            return Response(206, body, headers)

        # Full file. Streaming body with explicit Content-Length -> raw framing.
        headers = dict(base_headers)
        headers["Content-Length"] = str(size)
        body = self._file_window(path, 0, size)
        return Response(200, body, headers)

    # ----- helpers -----

    def _not_modified(self, request: Request, etag: str, mtime: float) -> bool:
        inm = request.headers.get("If-None-Match")
        if inm is not None:
            tags = {t.strip() for t in inm.split(",")}
            if etag in tags or "*" in tags:
                return True
            return False  # If-None-Match present but no match -> serve normally
        ims = request.headers.get("If-Modified-Since")
        if ims is not None:
            since = self._parse_http_date(ims)
            if since is not None and int(mtime) <= int(since):
                return True
        return False

    def _range_applies(self, request: Request, etag: str, last_modified: str) -> bool:
        """Honour If-Range: only apply the range if the validator still matches."""
        if_range = request.headers.get("If-Range")
        if if_range is None:
            return True
        if_range = if_range.strip()
        if if_range.startswith('"') or if_range.startswith('W/'):
            return if_range == etag
        # Otherwise it's an HTTP-date; range applies if resource unchanged.
        when = self._parse_http_date(if_range)
        lm = self._parse_http_date(last_modified)
        if when is None or lm is None:
            return False
        return int(lm) <= int(when)

    @staticmethod
    def _parse_http_date(value: str) -> float | None:
        try:
            dt = parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
        if dt is None:
            return None
        return dt.timestamp()

    @staticmethod
    def _parse_range(header: str, size: int) -> tuple[int, int]:
        """Parse a single byte range. Raises RangeNotSatisfiable when invalid."""
        header = header.strip()
        if not header.startswith("bytes="):
            raise RangeNotSatisfiable(size, "unsupported range unit")
        spec = header[len("bytes=") :].strip()
        if "," in spec:
            # Multiple ranges unsupported; take only the first.
            spec = spec.split(",", 1)[0].strip()
        if "-" not in spec:
            raise RangeNotSatisfiable(size, "malformed range")
        start_s, end_s = spec.split("-", 1)
        start_s, end_s = start_s.strip(), end_s.strip()

        if start_s == "" and end_s == "":
            raise RangeNotSatisfiable(size, "empty range")

        if start_s == "":
            # Suffix range: last N bytes.
            try:
                suffix = int(end_s)
            except ValueError as exc:
                raise RangeNotSatisfiable(size, "bad suffix length") from exc
            if suffix <= 0:
                raise RangeNotSatisfiable(size, "bad suffix length")
            if suffix >= size:
                start, end = 0, size - 1
            else:
                start, end = size - suffix, size - 1
        else:
            try:
                start = int(start_s)
            except ValueError as exc:
                raise RangeNotSatisfiable(size, "bad range start") from exc
            if start >= size or start < 0:
                raise RangeNotSatisfiable(size, "range start out of bounds")
            if end_s == "":
                end = size - 1
            else:
                try:
                    end = int(end_s)
                except ValueError as exc:
                    raise RangeNotSatisfiable(size, "bad range end") from exc
                if end < start:
                    raise RangeNotSatisfiable(size, "range end before start")
                end = min(end, size - 1)
        return start, end

    def _file_window(self, path: str, start: int, length: int) -> Iterator[bytes]:
        """Yield ``length`` bytes from ``path`` starting at ``start``."""
        block = self.config.file_block

        def generator() -> Iterator[bytes]:
            remaining = length
            with open(path, "rb") as fh:
                if start:
                    fh.seek(start)
                while remaining > 0:
                    chunk = fh.read(min(block, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    yield chunk

        return generator()
