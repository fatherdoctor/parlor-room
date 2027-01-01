"""The search over one agent session with no transcript file: the walk from the newest page to the older ones."""

import json
import time

from .match import Hit, MAX_HITS
from .. import files


MAX_PAGES = 25   # each page makes the app-server walk from the newest item again, so the cost grows with each one
# What a read of an older page may raise when the walk ends: a lost connection, a slow provider, a page that is
# gone. The read of the newest page raises to its caller instead.
ENDED = (OSError, RuntimeError, ValueError)


def search_pages(session, query, deadline):
    """The newest hits of a session, at most MAX_HITS, newest first, and whether all was read. No older page is started
    after `deadline`, the share of this chat."""
    page = json.loads(session.snapshot())  # This read takes the lock of the session itself.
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
            # An empty text can still have a file: the newest page holds a line with no question that way.
            if event.get("kind") != "message" or not isinstance(text, str):
                continue
            # A line that names a file: the search takes its name beside its question, and never its path or its ID.
            # An older page holds that line as the adapter wrote it. The newest page has already had the line taken
            # out of it (`Session.decorate_files`), so there the name comes from the file that the event names.
            name = None
            if event.get("role") == "user":
                found = files.shown(text)
                if found is None:
                    file = event.get("file")
                    name = file.get("name") if isinstance(file, dict) else None
                else:
                    text, name = found[0], found[2]
            if name:
                text = f"{text}\n{name}"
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
            with session.lock:  # one page per hold: the matching runs with the lock of the session free
                page = session.adapter.earlier_page(generation, own)
        except ENDED:
            return (hits, False)
        pages += 1
        below = page.get("earlier")
    return (hits, whole)
