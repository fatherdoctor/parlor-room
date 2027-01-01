"""The search over one session with a transcript: the newest hits of a query and the page that holds each."""

import json
import time
from collections import deque

from .. import files, transcript
from ..transcript import recorded_time
from ..transcript_file import HISTORY_SECONDS, event_id, open_transcript
from .match import Hit, MAX_HITS, WEEK


MAX_SCAN = 64 * 1024 * 1024   # bytes of one transcript that one search reads
AFTER_LINES = 30              # the records after a hit that its page of history shows too


def search_transcript(session, query, deadline):
    """The newest hits of a session with a transcript, at most MAX_HITS, newest first, and whether all was read: WEEK
    when the walk ended at the seven days. The records that the view of the chat shows are read also when they are
    older. The walk ends at `deadline`, the share of this chat."""
    adapter = session.adapter
    if adapter.generation is None:
        # The first read of a session takes the lock itself, so it runs outside this one.
        session.snapshot()
    with session.lock:
        adapter.adopt()
        if not adapter.owner_current() or adapter.generation is None:
            raise ValueError("The session has no transcript")
        if adapter.generation == transcript.NEW:
            return ([], True)  # A conversation with no file yet holds no message at all.
        source, info = open_transcript(adapter.path, adapter.owner_uid)
        if f"{info.st_dev}:{info.st_ino}" != adapter.generation:
            source.close()
            raise ValueError("The transcript changed")
        # What the open view shows: its oldest record, its event IDs, and whether it already stopped at the seven days
        # or left nothing unread below it.
        shown = adapter.before.rows or ()
        oldest = shown[0][0] if shown else info.st_size
        shown_ids = {event["id"] for _, event in shown}
        view_week = adapter.before.view_week
        view_unread = bool(adapter.before.unread) or not shown
    # The lock ends here: the walk reads the file it opened itself, while a stream and a send need the lock.
    hits, recent = [], deque()  # `recent` holds the places of the AFTER_LINES records just above the current one
    seen = set()  # The event IDs already found: one record written twice gives one hit, as the page shows one.
    left = False  # True when older records may still be there, so the answer is not whole
    newest = 0  # The place of the newest record the walk has read, which is the first one it yields
    week = time.time() - HISTORY_SECONDS
    old = False  # True when the last record whose time was read is older than the seven days
    scan = transcript.HistoryScan(MAX_SCAN)
    block = None  # The block of MAX_TAIL bytes that the last timed line stood in
    first_below = None  # The oldest line read below `oldest`, checked at the end when the walk never saw an old time
    with source:
        for offset, stop, line in transcript.complete_lines_backwards(source, info.st_size, scan):
            if len(hits) >= MAX_HITS:
                # This record is older than the newest hit, so older records may still be there.
                left = True
                break
            if not newest:
                newest = stop + 1  # A record whose newline is not there yet is never yielded.
            if offset < oldest:
                first_below = (offset, stop, line)
            matched = query.may_match(line)
            key = offset // transcript.MAX_TAIL
            # A line that can hold no match costs no read, but the first timed line of each block of MAX_TAIL bytes is
            # read for its time too, so that a long old file ends the walk near the end of the file.
            if matched or key != block:
                try:
                    row = json.loads(line)
                except (ValueError, RecursionError):
                    row = None
                if isinstance(row, dict):
                    # The search wants messages and the page masks a tool row only, so it reads the record itself
                    # and asks the format for its rows: no tool text is masked on the way.
                    recorded = recorded_time(row.get(adapter.format.timestamp_key))
                    if recorded is not None:
                        block = key
                        old = recorded < week
                        if old and offset < oldest and view_unread and adapter.format.display(row):
                            return (hits, WEEK)
                    # A young record is searchable on any page; an old or untimed record counts only when shown.
                    if matched and (recorded is not None and not old or offset >= oldest):
                        allowed = None if recorded is not None and not old else shown_ids
                        # The page of a hit ends at the AFTER_LINES records after it, or at the newest record of
                        # the walk when fewer come after it.
                        at = str(recent[0] if len(recent) >= AFTER_LINES else newest)
                        stamp = int(recorded) if recorded is not None and recorded >= 1 else None
                        found, overflow = _hits(query, adapter.format.display(row), info,
                                                adapter.format.step(row, offset), at, stamp,
                                                MAX_HITS - len(hits), seen, allowed)
                        hits.extend(found)
                        if overflow:
                            left = True
                            break
            if offset <= oldest and not view_unread:
                # The open view already read to the start, or stopped right here at the seven days.
                if view_week:
                    return (hits, WEEK)
                if old:
                    return (hits, True)
            # Every record counts for the place of the hits above it, even one that holds no message at all.
            recent.append(stop + 1)
            if len(recent) > AFTER_LINES:
                recent.popleft()
            if time.monotonic() > deadline:
                left = True
                break
        if not left and scan.earlier is None:
            if view_week:
                return (hits, WEEK)
            if first_below is not None and _older_below(source, first_below, oldest, adapter.format, week):
                return (hits, WEEK)
    return (hits, not left and scan.earlier is None)


def _older_below(source, first_below, oldest, fmt, week):
    """True when a displayable record older than `week` stands at or after `first_below` and below `oldest`."""
    _, stop, line = first_below
    budget = transcript.MAX_TAIL
    while True:
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            row = None
        if isinstance(row, dict):
            recorded = recorded_time(row.get(fmt.timestamp_key))
            if recorded is not None:
                if recorded >= week:
                    return False
                if fmt.display(row):
                    return True
        pos = stop + 1
        if pos >= oldest or budget <= 0:
            return False
        source.seek(pos)
        raw = source.readline(transcript.MAX_TAIL + 1)
        if not raw.endswith(b"\n"):
            return False
        budget -= len(raw)
        stop = pos + len(raw) - 1
        line = transcript.without_pictures(raw[:-1])


def _hits(query, rows, info, step, at, recorded, room, seen, allowed=None):
    """Up to `room` hits of one record, newest first, each on the page `at`, and whether another match of this record
    did not fit. Every row counts for its place in the record, and so do the ones that are not messages; an ID already
    found gives no second hit."""
    found = []
    for index in range(len(rows) - 1, -1, -1):
        row = rows[index]
        if row.kind != "message" or not row.text:
            continue
        identifier = event_id(info, step, index)
        if identifier in seen or (allowed is not None and identifier not in allowed):
            continue
        # The line that names a file, with its path, is no text to find.
        named = row.role == "user" and files.shown(row.text)
        preview = query.find(named[0] if named else row.text)
        if preview is None:
            continue
        if len(found) >= room:
            return found, True
        seen.add(identifier)
        found.append(Hit(identifier, at, row.role, preview, recorded))
    return found, False
