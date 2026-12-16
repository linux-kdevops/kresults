#!/usr/bin/env python3
# SPDX-License-Identifier: copyleft-next-0.3.1
"""Threaded static HTTP server with on-the-fly gzip compression for kresults."""

from __future__ import annotations

import argparse
import functools
import gzip
import io
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import BinaryIO

_COMPRESSIBLE_SUFFIXES: frozenset[str] = frozenset(
    {".html", ".css", ".js", ".json", ".svg", ".txt"}
)
_MIN_GZIP_BYTES = 1024
_GZIP_LEVEL = 6
_MAX_CACHE_ENTRIES = 64

_GZIP_CACHE: dict[tuple[str, int, int], bytes] = {}


def _get_gzipped(path: Path, st_mtime_ns: int, st_size: int) -> bytes:
    """Return gzip-compressed bytes for path, cached by (path, mtime_ns, size)."""
    key = (str(path), st_mtime_ns, st_size)
    cached = _GZIP_CACHE.get(key)
    if cached is not None:
        return cached
    compressed = gzip.compress(path.read_bytes(), compresslevel=_GZIP_LEVEL)
    if len(_GZIP_CACHE) >= _MAX_CACHE_ENTRIES:
        _GZIP_CACHE.clear()
    _GZIP_CACHE[key] = compressed
    return compressed


def _resolve_gzip_target(raw_path: str) -> tuple[Path, int, int, float] | None:
    """Return (path, mtime_ns, size, mtime) when raw_path is eligible for gzip."""
    fs_path = Path(raw_path)
    if fs_path.is_dir():
        fs_path = fs_path / "index.html"
    if not fs_path.is_file() or fs_path.suffix.lower() not in _COMPRESSIBLE_SUFFIXES:
        return None
    try:
        st = fs_path.stat()
    except OSError:
        return None
    if st.st_size < _MIN_GZIP_BYTES:
        return None
    return (fs_path, st.st_mtime_ns, st.st_size, st.st_mtime)


class GzipHTTPRequestHandler(SimpleHTTPRequestHandler):
    """Static file handler that serves gzip-compressed text assets when accepted."""

    def send_head(self) -> BinaryIO | None:
        """Send response headers and return an open binary stream (or None)."""
        if "gzip" not in self.headers.get("Accept-Encoding", "").lower():
            return super().send_head()
        target = _resolve_gzip_target(self.translate_path(self.path))
        if target is None:
            return super().send_head()
        fs_path, mtime_ns, size, mtime = target
        try:
            body = _get_gzipped(fs_path, mtime_ns, size)
        except OSError:
            return super().send_head()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", self.guess_type(str(fs_path)))
        self.send_header("Content-Encoding", "gzip")
        self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Last-Modified", self.date_time_string(mtime))
        self.end_headers()
        return io.BytesIO(body)


def main() -> int:
    """Parse CLI arguments and serve the static kresults site."""
    parser = argparse.ArgumentParser(
        description="Serve rendered kresults static HTML with gzip compression."
    )
    parser.add_argument("--bind", default="127.0.0.1", help="Bind address.")
    parser.add_argument("--directory", default=".", help="Root directory to serve.")
    parser.add_argument("port", type=int, nargs="?", default=8002, help="Listen port.")
    args = parser.parse_args()
    handler = functools.partial(GzipHTTPRequestHandler, directory=args.directory)
    with ThreadingHTTPServer((args.bind, args.port), handler) as httpd:
        httpd.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
