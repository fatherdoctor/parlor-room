"""The page files the server answers with: a table built once at start from the packaged web folder.

A request path is only ever a key of `TABLE`; no request text is joined to a file path. Adding a page file to
`web/` (or to one folder below it, such as `web/core/`) is enough to serve it.
"""

import os
import re
from pathlib import Path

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
