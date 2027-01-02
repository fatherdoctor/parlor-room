"""The parts of `codex_read_bridge.py` that hold no state: the size limit of a snapshot line, and the small checks.

They were moved out of `codex_read_bridge.py` unchanged, and that module still gives every name of this one. Like
that module, this one imports no room file: it is a part of the owner's bridge and of the read link.
"""

import json
import os
import socket
import stat
import time
from bisect import bisect_right
from pathlib import Path

from .codex_adapter import TOO_LARGE_ID
from .local_socket import peer_identity
from .masking import mask_text
from .onboard import member_files
from .snapshot import SHORTENED


SIZE_NOTICE = {"id": "history-size-limit", "kind": "notice", "role": "system",
               "text": "Older turns trimmed (size limit)"}
CUT_MARK = f"\n{SHORTENED}"


def wire_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def stamped_since(event, cutoff):
    stamp = event.get("timestamp")
    return isinstance(stamp, (float, int)) and stamp >= cutoff


def stamped_before(event, cutoff):
    """True when the row has a usable time and it is before `cutoff`. A row with no usable time is not before it:
    Codex sends such rows when it does not know the turn's start, and the adapter pages from them by their ID."""
    stamp = event.get("timestamp")
    return isinstance(stamp, (float, int)) and stamp < cutoff


def recent_rows(events, sizes, budget, now):
    """The items of the last two hours, or their newest whole turns; `(notice, indexes)`.

    A row without a usable time is no recent one, so the selection can leave a hole between two kept turns.
    `snapshot_bytes` takes the contiguous tail then."""
    recent = [i for i, event in enumerate(events) if stamped_since(event, now - 7200)]
    if sum(sizes[i] for i in recent) <= budget:
        return [], recent
    budget -= len(wire_json(SIZE_NOTICE)) + 1
    # Notifications can interleave. Charge the entire turn before keeping any item.
    turns = {}
    for i in recent:
        key = events[i].get("turn_id") or i
        turns[key] = turns.get(key, 0) + sizes[i]
    selected = set()
    for key, size in reversed(turns.items()):
        if size > budget:
            break
        selected.add(key)
        budget -= size
    return [SIZE_NOTICE], [i for i in recent if (events[i].get("turn_id") or i) in selected]


def cut_text(event, room):
    """The event with its text cut so that its JSON takes at most `room` bytes, or None if no cut is enough."""
    text = event.get("text")
    if not isinstance(text, str):
        return None

    def shortened(length):
        return dict(event, text=text[:length] + CUT_MARK)

    # A character takes one byte or more, so no longer cut can fit. Escapes and UTF-8 make the size of a cut
    # differ from its length, but a longer cut is never smaller.
    lengths = range(min(len(text), max(room, 0)) + 1)
    fitting = bisect_right(lengths, room, key=lambda length: len(wire_json(shortened(length))))
    return shortened(fitting - 1) if fitting else None


def snapshot_bytes(data, limit, page=False):
    """The line of a snapshot or a history page, in at most `limit` bytes when the envelope itself fits.

    A snapshot over the limit keeps its recent whole turns when the newest item is one of them and no row
    between two of them is left out. Otherwise, and always for a page, the newest items that fit stay without
    a gap: a page cursor can reach only items that are older than the oldest kept one.
    """
    events = data["events"]
    envelope_size = len(wire_json(dict(data, events=[]))) + 1
    # Charge each row one separator. The first row has no leading comma.
    budget = limit - envelope_size + 1
    sizes = [len(wire_json(event)) + 1 for event in events]
    if not events or sum(sizes) <= budget:
        return wire_json(data) + b"\n"

    # A truncated snapshot pages from its oldest visible item. Reserve room for its ID.
    cursor_sizes = [len(wire_json({"earlier": event["id"]})) for event in events
                    if isinstance(event.get("id"), str)]
    budget -= max(cursor_sizes, default=0)
    now = time.time()
    newest = len(events) - 1
    notice, rows = ([], []) if page else recent_rows(events, sizes, budget, now)
    kept = [events[i] for i in rows]
    # The recent selection can leave a hole: a row without a time drops out between two kept turns. A cursor
    # reaches only items older than the oldest kept one, so a hole is no place the page can fill. Then take the
    # contiguous tail, which keeps the rows in between when they fit.
    if newest not in rows or rows != list(range(rows[0], newest + 1)):
        notice = [SIZE_NOTICE]
        budget -= len(wire_json(SIZE_NOTICE)) + 1
        room, start = budget, len(events)
        while start and sizes[start - 1] <= room:
            start -= 1
            room -= sizes[start]
        rows, kept = range(start, len(events)), events[start:]
        if not kept:
            short = cut_text(events[newest], budget - 1)
            if short is not None:
                rows, kept = [newest], [short]
            elif budget < 0:
                notice = []
    trimmed = dict(data, events=notice + kept)
    # With no older item dropped, the adapter's own cursor is still the right one. The line of an item whose ID is not
    # known is no position the adapter can page from, so the cursor is then the oldest kept item that is one. A row
    # with no time of its own is still a position to page from. The adapter walks from the newest row and stops at
    # the first one older than a week, so with such a row among the kept ones it does not reach the cursor.
    if rows and rows[0] > 0:
        first = next((events[i] for i in rows if not str(events[i].get("id")).startswith(TOO_LARGE_ID)), None)
        reachable = page or not any(stamped_before(events[i], now - 7 * 86400) for i in rows)
        if first is not None and isinstance(first.get("id"), str) and reachable:
            trimmed["earlier"] = first["id"]
    return wire_json(trimmed) + b"\n"


def check_endpoint(path, uid):
    if not Path(path).is_absolute() or type(uid) is not int or uid <= 0:
        raise ValueError("Configure an absolute endpoint and an unprivileged peer UID")


def server_at(path):
    """`(whether something answers at this socket path, its process)`. The process is None when it is not known."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
        probe.settimeout(1)
        try:
            probe.connect(path)
            pid, _ = peer_identity(probe)
        except (BlockingIOError, TimeoutError):
            return True, None  # It listens, and its queue of callers is full.
        except (OSError, ValueError):
            return False, None
    seen = member_files.read_stat(pid)
    return True, None if seen is None else {"pid": pid, "start_ticks": seen[1]}


def checked_events(events):
    """The entries that are objects with a text `id`, `kind`, `role` and `text`; every other entry is left out. The text
    of each tool step is masked, because a bridge from before does not mask."""
    return [dict(event, text=mask_text(event["text"])) if event["kind"] == "tool" else event
            for event in events
            if isinstance(event, dict)
            and all(isinstance(event.get(key), str) for key in ("id", "kind", "role", "text"))]


def input_enabled(path):
    if path is None:
        return False
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        with os.fdopen(os.open(path, flags), "rb") as switch:
            info = os.fstat(switch.fileno())
            return (stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                    and stat.S_IMODE(info.st_mode) == 0o600 and switch.read(9) == b"enabled\n")
    except OSError:
        return False
