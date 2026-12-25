"""The search over the chats that the page lists: one chat, or every chat of the list, in one answer.

Each of the three searches of this package reads one chat and says whether it read all of it. This module gives each
chat its share of the time of one answer, leaves out a chat that a person can take back or delete while the search
runs, and puts the hits of every chat into one order for the page.
"""

import time
from functools import partial

from ..room.catalog import open_rooms
from ..room.pipeline import Refusal
from ..transcript import TranscriptAdapter
from .match import MAX_HITS
from .pages import ENDED, search_pages
from .room import search_room
from .transcript import search_transcript


SECONDS = 5   # the time of one answer, shared by its chats


def search_chats(settings, query, chat=None):
    """The answer of a search as the page gets it: in one chat, or in every chat of the list. KeyError: no such chat."""
    chats = _chats(settings, chat)
    end = time.monotonic() + SECONDS
    read = []  # `(ID, hits, whether all was read)` of every chat that was searched, in the order of `chats`
    for place, (identifier, search) in enumerate(chats, 1):
        # Each chat gets what is left of the time, divided by the chats that are not searched yet, so a chat that
        # takes less leaves its share to the ones after it. A deadline is never before now.
        now = time.monotonic()
        deadline = max(now, now + (end - now) / (len(chats) - place + 1))
        try:
            found, whole = search(query, deadline)
        except (*ENDED, Refusal):
            read.append((identifier, (), False))  # a chat that cannot be read gives no hit and stays unread
            continue
        read.append((identifier, found, whole))
    # An agent can be taken back and a room deleted while the search runs, so both places are read again and every
    # hit and every ID of a chat that is not there any more goes out of the answer.
    here = _listed(settings)
    kept = [item for item in read if item[0] in here]
    rows = [_row(where, hit) for where, found, _ in kept for hit in found]
    rows.sort(key=_newest)
    more, unread = len(rows) > MAX_HITS, []
    for where, found, whole in kept:
        if whole:
            continue
        if len(found) >= MAX_HITS:
            more = True  # the chat stopped at MAX_HITS with older messages unread
        else:
            unread.append(where)  # the page can ask this chat again for the messages that are left
    return {"results": rows[:MAX_HITS], "more": more, "unread": unread}


def _chats(settings, chat=None):
    """The chats to search, each as `(ID, search)`: the rooms first, since they are quick, and then the sessions of
    the list. With `chat`, that one alone, and `KeyError` when the list holds no such chat."""
    rooms = [room for room in open_rooms(settings) if chat is None or room.id == chat]
    sessions = [(key, session) for key, session in settings.sessions.items() if chat is None or key == chat]
    if chat is not None and not rooms and not sessions:
        raise KeyError(chat)
    return ([(room.id, partial(search_room, room.id)) for room in rooms]
            + [(key, partial(_search_of(session), session)) for key, session in sessions])


def _search_of(session):
    """The search of one session: its transcript when its adapter is a `TranscriptAdapter`, its pages otherwise."""
    return search_transcript if isinstance(session.adapter, TranscriptAdapter) else search_pages


def _listed(settings):
    """The IDs that the list holds now: the sessions of `settings.sessions` and the open rooms. Nothing else."""
    return {room.id for room in open_rooms(settings)} | set(settings.sessions)


def _newest(row):
    """The order of the answer: the newest first and the hits with no time last. `sort` is stable, so the hits of one
    chat with the same time keep the order their search gave them."""
    stamp = row["timestamp"]
    return (stamp is None, -(stamp if stamp is not None else 0))


def _row(chat, hit):
    """One hit as the page gets it. `sender` stands only when the hit has one: the member of a room."""
    return {"chat": chat, "id": hit.id, "at": hit.at, "role": hit.role, "before": hit.preview.before,
            "match": hit.preview.match, "after": hit.preview.after, "timestamp": hit.timestamp,
            **({"sender": hit.sender} if hit.sender is not None else {})}
