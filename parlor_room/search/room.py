"""The search over one shared room: the newest hits of a query, each with the page of history that holds it."""

import time
from collections import deque

from ..room import store
from .match import Hit, MAX_HITS


ROWS = 500       # the rows of one transaction: a transaction keeps every writer of the room out
AFTER_ROWS = 20  # the lines after a hit that its page of history shows too


def search_room(room_id, query, deadline):
    """The newest hits of a room, at most MAX_HITS, newest first, and whether every line was read."""
    hits = []
    recent = deque()  # the seqs of the AFTER_ROWS rows just above the current one, in walk order
    newest = 0        # the newest seq of the room's rows, for the `at` of a hit near the newest line
    seq = None        # the walk cursor: the oldest seq read so far, None for the whole room
    while True:
        with store.transaction(room_id) as tx:
            rows = store.Row.before(tx, seq, ROWS)
            if seq is None:
                # The room's newest seq, which the walk itself may never read: a `working` or `notice` line can be
                # newer than the newest message or note.
                newest = tx.execute("SELECT MAX(seq) FROM messages").fetchone()[0] or 0
        # The transaction ended; the matching runs on the rows it left, and the room is free for its writers.
        read = len(rows)  # how many rows of this step the walk looked at, for the report below
        for index, row in enumerate(rows):
            found = query.find(row["body"])
            if found is not None:
                hits.append(_hit(row, found, recent, newest))
                if len(hits) >= MAX_HITS:
                    read = index + 1  # the rows after this one were not looked at
                    break
            recent.append(row["seq"])
            if len(recent) > AFTER_ROWS:
                recent.popleft()
        if len(hits) >= MAX_HITS:
            # The walk stopped at MAX_HITS. Every line was read only when this was the last step and the step was
            # read to its end; otherwise older lines may be left.
            return (hits, len(rows) < ROWS and read == len(rows))
        if len(rows) < ROWS:
            # The last step and under MAX_HITS: every line of the room was read.
            return (hits, True)
        if time.monotonic() >= deadline:
            return (hits, False)
        seq = rows[-1]["seq"]


def _hit(row, found, recent, newest):
    """One hit of the walk. `at` is the text of the `before` of the page of history that holds this line."""
    if row["kind"] == "note":
        # A page holds a limited number of notes and the newest below `before` come first, so the page of the
        # note's own seq + 1 holds it.
        at = str(row["seq"] + 1)
    elif len(recent) >= AFTER_ROWS:
        # The page shows the lines below its `before` and no more, so the `before` that holds the hit and AFTER_ROWS
        # lines after it is one more than the seq of the row AFTER_ROWS places newer in this walk.
        at = str(recent[0] + 1)
    else:
        # Fewer lines are newer than the hit: the newest page shows what came after it too.
        at = str(newest + 1)
    role = "user" if row["sender_role"] == "operator" else "assistant"
    return Hit(row["msg_id"], at, role, found, row["created_at"], row["sender_id"])
