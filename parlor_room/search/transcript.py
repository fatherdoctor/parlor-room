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
        # The place of the oldest record that the view shows; the end of the file when it shows none.
        shown = adapter.before.rows
        oldest = shown[0][0] if shown else info.st_size
    # The lock ends here: the walk reads the file it opened itself, while a stream and a send need the lock.
    hits, recent = [], deque()  # `recent` holds the places of the AFTER_LINES records just above the current one
    seen = set()  # The event IDs already found: one record written twice gives one hit, as the page shows one.
    left = False  # True when older records may still be there, so the answer is not whole
    newest = 0  # The place of the newest record the walk has read, which is the first one it yields
    week = time.time() - HISTORY_SECONDS
    old = False  # True when the last record whose time was read is older than the seven days
    scan = transcript.HistoryScan(MAX_SCAN)
    block = None  # The block of MAX_TAIL bytes that the last walked line stood in
    with source:
        for offset, stop, line in transcript.complete_lines_backwards(source, info.st_size, scan):
            if len(hits) >= MAX_HITS:
                # This record is older than the newest hit, so older records may still be there.
                left = True
                break
            if not newest:
                newest = stop + 1  # A record whose newline is not there yet is never yielded.
            matched = query.may_match(line)
            key = offset // transcript.MAX_TAIL
            # A line that can hold no match costs no read, but the first line of each block of MAX_TAIL bytes is read
            # for its time too, so that a long old file ends the walk near the end of the file.
            if matched or key != block:
                block = key
                try:
                    row = json.loads(line)
                except (ValueError, RecursionError):
                    row = None
                if isinstance(row, dict):
                    # The search wants messages and the page masks a tool row only, so it reads the record itself
                    # and asks the format for its rows: no tool text is masked on the way.
                    recorded = recorded_time(row.get(adapter.format.timestamp_key))
                    # A record with no time shows on no page, so the walk skips it.
                    if recorded is not None:
                        old = recorded < week
                        # No page of history shows an old record, so it counts only when the view shows it.
                        if matched and (not old or offset >= oldest):
                            # The page of a hit ends at the AFTER_LINES records after it, or at the newest record of
                            # the walk when fewer come after it.
                            at = str(recent[0] if len(recent) >= AFTER_LINES else newest)
                            hits.extend(_hits(query, adapter.format.display(row), info,
                                              adapter.format.step(row, offset), at, int(recorded),
                                              MAX_HITS - len(hits), seen))
            if old and 0 < oldest and offset <= oldest:
                # Every record below is older still and not in the view. With `oldest` at 0 there is none below.
                return (hits, WEEK)
            # Every record counts for the place of the hits above it, even one that holds no message at all.
            recent.append(stop + 1)
            if len(recent) > AFTER_LINES:
                recent.popleft()
            if time.monotonic() > deadline:
                left = True
                break
    return (hits, not left and scan.earlier is None)


def _hits(query, rows, info, step, at, recorded, room, seen):
    """Up to `room` hits of one record, newest first, each on the page `at`. Every row counts for its place in the
    record, and so do the ones that are not messages; an ID already found gives no second hit."""
    found = []
    for index in range(len(rows) - 1, -1, -1):
        if len(found) >= room:
            break
        row = rows[index]
        if row.kind != "message" or not row.text:
            continue
        # The line that names a file, with its path, is no text to find.
        named = row.role == "user" and files.shown(row.text)
        preview = query.find(named[0] if named else row.text)
        if preview is None:
            continue
        identifier = event_id(info, step, index)
        if identifier in seen:
            continue
        seen.add(identifier)
        found.append(Hit(identifier, at, row.role, preview, recorded))
    return found
