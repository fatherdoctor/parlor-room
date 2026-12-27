"""The search over one agent session with no transcript file: the walk from the newest page to the older ones."""

import contextlib
import json
import math
import threading
import time

from ..sessions import SNAPSHOT_WAIT_SECONDS
from .match import Hit, MAX_HITS


MAX_PAGES = 25   # each page makes the app-server walk from the newest item again, so the cost grows with each one
# What a read of an older page may raise when the walk ends: a lost connection, a slow provider, a page that is
# gone. The read of the newest page raises to its caller instead.
ENDED = (OSError, RuntimeError, ValueError)


@contextlib.contextmanager
def held(session, limit):
    """The lock of the session. The wait for it ends at `limit`, and never takes longer than any other caller's."""
    left = min(SNAPSHOT_WAIT_SECONDS, limit - time.monotonic())
    if left <= 0 or not session.lock.acquire(timeout=left):
        raise RuntimeError("The provider is slow")
    try:
        yield
    finally:
        session.lock.release()


def within(limit, read):
    """What `read()` gives or raises, or RuntimeError at `limit`.

    An adapter takes no time limit from its caller, so the read runs on a thread of its own. One that is late ends
    at the adapter's own limit, and its answer is dropped."""
    left = limit - time.monotonic()
    if left <= 0:
        raise RuntimeError("The provider is slow")
    answer, done = [], threading.Event()

    def run():
        try:
            answer.append((read(), None))
        except BaseException as error:
            # For the caller that waits. A traceback of this thread could print a private path.
            answer.append((None, error))
        finally:
            done.set()

    threading.Thread(target=run, daemon=True).start()
    if not done.wait(min(left, threading.TIMEOUT_MAX)):
        raise RuntimeError("The provider is slow")
    value, error = answer[0]
    if error is not None:
        raise error
    return value


def _older(session, generation, before, limit):
    """The page below `before`, read under the lock of the session."""
    with held(session, limit):  # one page per hold: the matching runs with the lock of the session free
        return session.adapter.earlier_page(generation, before)


def search_pages(session, query, deadline, limit=math.inf):
    """The newest hits of a session, at most MAX_HITS, newest first, and whether all was read. No older page is started
    after `deadline`, the share of this chat, and no read is waited for after `limit`, the end of the whole answer."""
    page = json.loads(within(limit, session.snapshot))  # This read takes the lock of the session itself.
    generation = page.get("generation")
    if generation is None:
        raise ValueError("The session cannot be read now")
    hits, seen = [], set()       # `seen` holds the event IDs found: one event on two pages gives one hit
    whole = True                 # False as soon as the walk left an event of a page or a whole page unread
    below = page.get("earlier")  # the `before` of the page below this one; None when there is none
    above = None                 # the `before` of the page above this one: the same one below ends the walk
    own = None                   # the text this page was read with; None for the newest page
    newer = None                 # the text the page above was read with: the `at` of the hits of this page
    pages = 0                    # the older pages the walk has read
    while True:
        for event in reversed(page["events"]):  # a page holds its events oldest first
            if len(hits) >= MAX_HITS:
                whole = False  # the events below this one were not looked at
                break
            text = event.get("text")
            if event.get("kind") != "message" or not isinstance(text, str) or not text:
                continue
            preview = query.find(text)
            if preview is None:
                continue
            identifier = event.get("id")
            if identifier in seen:
                continue
            seen.add(identifier)
            stamp = event.get("timestamp")
            hits.append(Hit(identifier, newer, event.get("role", ""), preview,
                            stamp if type(stamp) is int else None))
        else:
            whole = below is None  # every event of this page was looked at, and no page is below it
        if len(hits) >= MAX_HITS or whole or below == above:
            break
        # The deadline and MAX_PAGES stop the walk with the pages below unread, so `whole` stays False.
        if time.monotonic() > deadline or pages >= MAX_PAGES:
            break
        # The page below is read with this page's `before`. Its hits take the text this page was read with, so
        # `newer` steps down to it, `above` keeps this page's `before`, and `own` becomes the read of the page below.
        above, newer, own = below, own, str(below)
        try:
            page = within(limit, lambda: _older(session, generation, own, limit))
        except ENDED:
            return (hits, False)
        pages += 1
        below = page.get("earlier")
    return (hits, whole)
