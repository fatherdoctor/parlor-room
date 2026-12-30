"""The page files the server answers with: a table built once at start from the packaged web folder, and the payload
helper that serves them from a bounded cache, in a gzip form for the static text kinds, under a versioned ETag.

A request path is only ever a key of `TABLE`; no request text is joined to a file path. Adding a page file to
`web/` (or to one folder below it, such as `web/core/`) is enough to serve it.
"""

import gzip
import hashlib
import os
import re
import threading
from pathlib import Path

from .version import version

WEB = Path(__file__).with_name("web")

# The only file kinds the page is made of. Anything else in the folder (a `.py` file, notes) is never served.
TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".webmanifest": "application/manifest+json",
    ".png": "image/png",
    ".woff2": "font/woff2",
}
# One path part: a plain name that cannot be a dot file, a parent reference or need quoting in a URL.
NAME = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]*")
# `web/` itself and one folder level below it.
DEPTH = 2


def scan(folder, depth=DEPTH):
    """Return {route: (path relative to folder, content type)} for the page files in folder.

    A link (to a file or a folder), a dot file or folder, a name outside [A-Za-z0-9._-] and a file of another kind
    is left out, so a stray file or a link out of the package never becomes reachable.
    """
    table = {}

    def walk(directory, prefix, level):
        with os.scandir(directory) as entries:
            for entry in sorted(entries, key=lambda item: item.name):
                if not NAME.fullmatch(entry.name) or entry.is_symlink():
                    continue
                relative = prefix + entry.name
                if entry.is_dir(follow_symlinks=False):
                    if level < depth:
                        walk(entry.path, relative + "/", level + 1)
                elif entry.is_file(follow_symlinks=False):
                    kind = TYPES.get(os.path.splitext(entry.name)[1])
                    if kind:
                        table["/" + relative] = (relative, kind)

    walk(folder, "", 1)
    if "/index.html" in table:
        table["/"] = table["/index.html"]
    return table


TABLE = scan(WEB)

# The static text kinds gzip may compress. The images and the fonts are already compressed in their own format,
# so the rule leaves them plain.
GZIPPABLE = {".html", ".js", ".css", ".webmanifest"}
# The payload cache is bounded: a new entry past CACHE_LIMIT clears the whole cache first, so memory stays bounded.
CACHE_LIMIT = 512
CACHE = {}
CACHE_LOCK = threading.Lock()
VERSION = version()


def accepts_gzip(accept_encoding):
    """Whether `Accept-Encoding` allows gzip: a `gzip` part whose `q` is above 0, or a `*` part whose `q` is above
    0. An explicit `gzip` part answers for gzip itself, so `gzip;q=0` refuses even beside a `*`."""
    star = False
    gzip_allowed = None
    for part in accept_encoding.split(","):
        tokens = [token.strip() for token in part.split(";")]
        coding = tokens[0].lower()
        quality = 1.0
        for token in tokens[1:]:
            name, _, value = token.partition("=")
            if name.strip().lower() == "q":
                try:
                    quality = float(value.strip())
                except ValueError:
                    quality = 0.0
        if coding == "gzip":
            if not quality > 0:
                return False
            gzip_allowed = True
        if coding == "*" and quality > 0:
            star = True
    return gzip_allowed if gzip_allowed is not None else star


def matches_etag(if_none_match, etag):
    """Whether the `If-None-Match` header holds for `etag`: `*` matches any current form, and a list matches when
    one of its tags equals `etag` under weak comparison."""
    return if_none_match.strip() == "*" or any(
        token.strip().removeprefix("W/") == etag for token in if_none_match.split(",")
    )


def payload(path, accept_encoding=""):
    """`(body, etag, gzipped)` for the file at `path`, raising `FileNotFoundError` when it is gone.

    `(raw, gz, sha256[:16])` is cached under `(str(path), st_mtime_ns, st_size)`, so an edit is served fresh at
    once; the cache clears when it reaches `CACHE_LIMIT` entries, so memory stays bounded. `gz` exists only for
    the static text kinds of `GZIPPABLE`, and `body` is the gzip form when `accept_encoding` allows it. The `etag`
    carries the package version and the content digest, with a `-gz` suffix when the body is gzipped, so the two
    encodings never collide.
    """
    stamp = path.stat()
    key = (str(path), stamp.st_mtime_ns, stamp.st_size)
    with CACHE_LOCK:
        entry = CACHE.get(key)
    if entry is None:
        raw = path.read_bytes()
        # Keep the compressed bytes stable across cache misses for the same strong ETag.
        gz = gzip.compress(raw, mtime=0) if path.suffix in GZIPPABLE else None
        entry = (raw, gz, hashlib.sha256(raw).hexdigest()[:16])
        with CACHE_LOCK:
            if len(CACHE) >= CACHE_LIMIT:
                CACHE.clear()
            CACHE[key] = entry
    raw, gz, digest = entry
    gzipped = gz is not None and accepts_gzip(accept_encoding)
    tag = f"{VERSION}-{digest}" + ("-gz" if gzipped else "")
    return (gz if gzipped else raw), f'"{tag}"', gzipped
