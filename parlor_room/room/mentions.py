"""The mention parser, two pure functions: the member IDs a message names, and whether it asks the whole room.

A mention is `@` and the present or a former handle of a roster member, matched without regard to case. Text in code or in a block
quote and an escaped `\\@handle` name nobody. Code and escapes are read as the page draws them (web/markdown.js).
`@everyone` and `@all` follow the same rules and ask every member; they name no single one.

In a room that two sites share, each member has one short `@` name across both sites. `@handle` names the member with
that handle on either site and for a sender of either site.
"""

# Adapted from Zulip, zerver/lib/mention.py (the mention pattern and the name lookup).
# Source: https://github.com/zulip/zulip/blob/571b0ad197af/zerver/lib/mention.py
# License: Apache-2.0. Copyright lines and the list of changes: notices/room-mentions.txt.

import re
from bisect import bisect_left

from ..site_config import RoomMember


MAX_MENTIONS = 8

# The words that ask every member, in lower case. The configuration refuses both as handles.
WHOLE_ROOM = frozenset({"everyone", "all"})

# The handle rule of site_config.ROOM_HANDLE in either case. The letters are spelled out, because IGNORECASE would
# also match a few letters outside ASCII. What stands before and after keeps an email address, a path and a longer
# name plain text.
MENTION = re.compile(r"(?<![^\s'\"({\[<,:;*])@([A-Za-z0-9-]{2,24})(?![\w@\\-]|[./]\w)")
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
    """
    known = [member for member in roster if isinstance(member, RoomMember) and isinstance(member.handle, str)]
    handles = {}
    # The former handles first, so that a present one replaces them.
    for member, handle in ([(member, former) for member in known for former in member.former]
                           + [(member, member.handle) for member in known]):
        handles[handle.lower()] = member.member_id
    named = []
    for block in Block.split(body):
        for handle in block.handles():
            word = handle.lower()
            member_id = None if word in WHOLE_ROOM else handles.get(word)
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
        """Every `@handle` that is not in a code span and not escaped, on the roster or not."""
        position = 0
        while token := TOKEN.search(self.text, position):
            start = token.start()
            if token[0] == "\\":
                position = start + 2
            elif token[0] == "`":
                position = self.after_code(start)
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
