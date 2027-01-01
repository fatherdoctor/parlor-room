"""Match a search query against the text of the messages and cut a one-line preview around the match."""

import re
from dataclasses import dataclass
from typing import NamedTuple

from ..messages import MessageError


MIN_QUERY, MAX_QUERY = 2, 100     # characters of the query after its spaces were tidied
MAX_HITS = 50                     # the most hits of one answer
BEFORE, AFTER = 40, 120           # characters of a preview on each side of the match
# In the place of True for "all was read": all of the last seven days was, and the walk ended there with older records
# below it.
WEEK = "week"

_WHITESPACE = re.compile(r"\s+")
_RUN = re.compile(r"[A-Za-z0-9]+")
_TRICKY = re.compile(r"[kKsSiI]")
_ESCAPED = re.compile(rb"\\u00[3-7]")   # the JSON escapes that can stand for a plain letter or digit


class Preview(NamedTuple):
    """One line around the first match: the text before it, the match itself, and the text after it."""

    before: str
    match: str
    after: str


@dataclass(frozen=True)
class Hit:
    """One message of one answer, as the page has it."""

    id: str                 # the ID of the event, as the page has it
    at: str | None          # the `before` of the page of history that holds the message; None: the newest page
    role: str               # "user" or "assistant"
    preview: Preview
    timestamp: int | None   # seconds
    sender: str | None = None   # the member of a room


def _needle(query):
    """The longest run of plain letters and digits of the query, for the quick look at a line of bytes.

    The runs are split at k, s and i (both cases) first: re.IGNORECASE on a str lets those stand for U+212A
    (the Kelvin sign), U+017F (the long s) and U+0130 and U+0131, which no byte run of the line carries, so a
    run that holds them can be missing from the line while the text still matches. None when no piece is left.
    """
    pieces = []
    for run in _RUN.findall(query):
        pieces.extend(piece for piece in _TRICKY.split(run) if piece)
    if not pieces:
        return None
    return max(pieces, key=len)  # max keeps the first of equal lengths


class Query:
    def __init__(self, text):
        if not isinstance(text, str):
            raise MessageError(f"Search for {MIN_QUERY} to {MAX_QUERY} characters.")
        tidied = _WHITESPACE.sub(" ", text).strip()
        if not MIN_QUERY <= len(tidied) <= MAX_QUERY:
            raise MessageError(f"Search for {MIN_QUERY} to {MAX_QUERY} characters.")
        # Every character of the query stands for itself, so each part is escaped; one space in the query is
        # any run of whitespace in the text, a line break included.
        self._pattern = re.compile(r"\s+".join(re.escape(part) for part in tidied.split(" ")), re.IGNORECASE)
        self._needle = _needle(tidied)

    def find(self, text):
        """A Preview of the first match, or None."""
        found = self._pattern.search(text)
        if found is None:
            return None
        start, end = found.span()
        # Slice first and tidy only the slice: the text can be long. A side that was cut gets its "…" at the
        # cut end; the whitespace between a side and the match stays, the whitespace at the outer ends goes.
        before = _WHITESPACE.sub(" ", text[max(0, start - BEFORE):start]).lstrip()
        after = _WHITESPACE.sub(" ", text[end:end + AFTER]).rstrip()
        if start > BEFORE:
            before = "…" + before
        if end + AFTER < len(text):
            after = after + "…"
        return Preview(before, _WHITESPACE.sub(" ", found.group(0)), after)

    def may_match(self, line: bytes):
        """False only when no text inside this JSON line can match: a quick look before the caller parses.

        It never says False for a line that holds a matching text, so it looks only for the needle of plain
        letters and digits, which such a text must carry in some case. JSON can write such a character as an
        escape too, so a line with one of those escapes is left to the caller to decode.
        """
        if self._needle is None:
            return True
        return (re.search(self._needle.encode("ascii"), line, re.IGNORECASE) is not None
                or _ESCAPED.search(line) is not None)
