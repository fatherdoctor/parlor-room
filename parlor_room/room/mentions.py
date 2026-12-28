"""The mention parser, two pure functions: the member IDs a message names, and whether it asks the whole room.

A mention is `@` and the present or a former handle of a roster member, matched without regard to case. Text in code or in a block
quote and an escaped `\\@handle` name nobody. Code and escapes are read as the page draws them (web/markdown.js).
`@everyone` and `@all` follow the same rules and ask every member; they name no single one.

In a room that two sites share, both sites may have a member with the same handle (exchange design, section 3.7).
A bare `@handle` names a member of the sender's own site and no other. `@site/handle` names the member of the site
with that slug, and only for a caller that puts the two slugs into the roster as a `Sites` record. The slugs come
from the room's configuration and from the pairing, never from a text.
"""

# Adapted from Zulip, zerver/lib/mention.py (the mention pattern and the name lookup).
# Source: https://github.com/zulip/zulip/blob/571b0ad197af/zerver/lib/mention.py
# License: Apache-2.0. Copyright lines and the list of changes: notices/room-mentions.txt.

import re
from bisect import bisect_left
from dataclasses import dataclass

from ..exchange.records import MEMBER_SITES
from ..site_config import RoomMember


MAX_MENTIONS = 8
LOCAL, OUTSIDE = MEMBER_SITES

# The words that ask every member, in lower case. The configuration refuses both as handles.
WHOLE_ROOM = frozenset({"everyone", "all"})

# The handle rule of site_config.ROOM_HANDLE in either case. The letters are spelled out, because IGNORECASE would
# also match a few letters outside ASCII. What stands before and after keeps an email address, a path and a longer
# name plain text.
MENTION = re.compile(r"(?<![^\s'\"({\[<,:;*])@([A-Za-z0-9-]{2,24})(?![\w@\\-]|[./]\w)")
# `@site/handle`: a site slug of 2 to 20 characters, one slash and a handle, with the same text before and after.
ADDRESSED = re.compile(r"(?<![^\s'\"({\[<,:;*])@([A-Za-z0-9-]{2,20})/([A-Za-z0-9-]{2,24})(?![\w@\\-]|[./]\w)")
TOKEN = re.compile(r"[\\`@]")
TICKS = re.compile(r"`+")
FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")
QUOTE = re.compile(r"[ \t]*(?:(?:[-+*]|[0-9]+[.)])[ \t]+)*>")
# A heading or a list item: a block of one line.
ONE_LINE = re.compile(r" {0,3}#{1,6}\s| *(?:[-+*]|[0-9]+[.)])\s+\S")


def parse(body, roster):
    """The member IDs a message names, each once, in the order of the text, at most MAX_MENTIONS.

    `roster` holds the `RoomMember` records the sender can name: the caller leaves the sender's own record out, so
    a member's own handle is plain text like any name that is not on the roster. An offline member stays on the
    roster and is named. An entry that is not a member record, or that has no ID, names nobody. A whole-room word
    is never a member.

    A present handle comes before a former one. That a former handle names only the member that held it last, and nobody
    while anybody has it, is the work of `members.Handles`, which also knows the members that the caller left out.

    A bare `@handle` names a member of the sender's own site only. Without a `Sites` record on the roster the
    sender is of this site while the roster holds a member of this site; a roster of outside members alone is the
    one that a sender of the other site can name. `@site/handle` names a member only with a `Sites` record whose
    two slugs differ, and then exactly the member of that site: `@north/review`, `@south/review` and a bare
    `@review` are three different texts. A slug that is neither of the two names nobody.
    """
    known = [member for member in roster if isinstance(member, RoomMember) and isinstance(member.handle, str)]
    sites = next((entry for entry in roster if isinstance(entry, Sites)), None)
    if sites is not None:
        own = sites.sender
    else:
        own = LOCAL if any(member.site == LOCAL for member in known) else OUTSIDE
    slugs = sites.slugs() if sites is not None else {}
    bare, addressed = {}, {}
    # The former handles first, so that a present one replaces them.
    for member, handle in ([(member, former) for member in known for former in member.former]
                           + [(member, member.handle) for member in known]):
        word = handle.lower()
        if member.site == own:
            bare[word] = member.member_id
        if member.site in slugs:
            addressed[slugs[member.site], word] = member.member_id
    named = []
    for block in Block.split(body):
        for handle in block.handles():
            slug, slash, word = handle.lower().rpartition("/")
            if word in WHOLE_ROOM:
                member_id = None
            else:
                member_id = addressed.get((slug, word)) if slash else bare.get(word)
            if not member_id or member_id in named:
                continue
            named.append(member_id)
            if len(named) == MAX_MENTIONS:
                return named
    return named


def whole_room(body):
    """The text asks every member: it holds `@everyone` or `@all` where `parse` would read a mention.

    Only the text is read. That the words count from the operator alone is the rule of `fanout.stage`.
    """
    return any(handle.lower() in WHOLE_ROOM for block in Block.split(body) for handle in block.handles())


@dataclass(frozen=True)
class Sites:
    """The slugs of the two sites of a shared room, and the site of the sender: `local` or `outside`.

    A caller puts one such record into the roster that it gives to `parse`. It takes `local` from the room's
    `exchange.site_slug`, `outside` from the pairing, and `sender` from the connection of the sender. No value
    comes from a message.
    """

    local: str
    outside: str | None
    sender: str = LOCAL

    def slugs(self):
        """Site -> its slug in lower case. Nothing while a slug is missing or the two are the same: a text
        `@site/handle` then names nobody, never the member of the wrong site."""
        pair = (self.local, self.outside)
        if not all(isinstance(slug, str) and slug for slug in pair) or pair[0].lower() == pair[1].lower():
            return {}
        return {site: slug.lower() for site, slug in zip(MEMBER_SITES, pair)}


class Block:
    """One paragraph, heading or list item of a message.

    The helpers are methods, because every function of a room module is part of its interface: each one needs a
    fake in tests/room_fakes.py.
    """

    def __init__(self, text):
        self.text = text
        self.runs = {}  # length of a run of backticks -> where the runs of that length start
        for run in TICKS.finditer(text):
            self.runs.setdefault(len(run[0]), []).append(run.start())

    @classmethod
    def split(cls, body):
        """The blocks of a message without its fenced code and its quoted lines. A code span ends with its block."""
        paragraph, fence = [], None
        for line in re.sub(r"\r\n?", "\n", body).split("\n"):
            mark = FENCE.match(line)
            if fence:
                if mark and mark[1][0] == fence[0] and len(mark[1]) >= len(fence) and not mark[2].strip():
                    fence = None
                continue
            quoted, alone = QUOTE.match(line), ONE_LINE.match(line)
            if not (mark or quoted or alone) and line.strip():
                paragraph.append(line)
                continue
            if paragraph:
                yield cls("\n".join(paragraph))
                paragraph = []
            if mark:
                fence = mark[1]
            elif alone and not quoted:
                yield cls(line)
        if paragraph:
            yield cls("\n".join(paragraph))

    def handles(self):
        """Every `@handle` that is not in a code span and not escaped, on the roster or not. A `@site/handle` comes
        as `site/handle`, which is no handle and no whole-room word."""
        position = 0
        while token := TOKEN.search(self.text, position):
            start = token.start()
            if token[0] == "\\":
                position = start + 2
            elif token[0] == "`":
                position = self.after_code(start)
            elif match := ADDRESSED.match(self.text, start):
                yield f"{match[1]}/{match[2]}"
                position = match.end()
            elif match := MENTION.match(self.text, start):
                yield match[1]
                position = match.end()
            else:
                position = start + 1

    def after_code(self, start):
        """Where the code span that opens at `start` ends, or the end of the backticks when nothing closes them.

        As on the page, the closing run is as long as the opening one, or else the next shorter length that closes.
        The lookup keeps a message full of backticks cheap; one regular expression for it would not be.
        """
        end = TICKS.match(self.text, start).end()
        for length in range(end - start, 0, -1):
            starts = self.runs.get(length, [])
            index = bisect_left(starts, end)
            if index < len(starts):
                return starts[index] + length
        return end
