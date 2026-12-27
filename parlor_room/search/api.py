"""The address of the search: `GET /api/search`, one answer for every chat of the list or for the one chat of `chat`.

The route is a read: no action word, no audit record, and the text of the query stays in this one call. A search reads
much, so this process runs two at once, and a third one is told to come back instead of waiting.
"""

import threading

from ..messages import MessageError
from ..routes import Response, Route
from .chats import search_chats
from .match import Query


SEARCHES_AT_ONCE = 2   # the searches this process runs at one time
RETRY_AFTER = 1        # the seconds of the Retry-After header of a 429
PLACES = threading.BoundedSemaphore(SEARCHES_AT_ONCE)


def one(query, name):
    """The first value of `name` in the query, or None when the query holds none."""
    values = query.get(name)
    return values[0] if values else None


def search(request):
    """`GET /api/search?q=TEXT` over every chat of the list, and with `&chat=ID` over that one chat."""
    # The text is checked before a place is taken: a text that cannot be searched costs no search.
    try:
        query = Query(one(request.query, "q"))
    except MessageError as error:
        return Response(422, {"error": str(error)})
    chat = one(request.query, "chat")
    if not PLACES.acquire(blocking=False):
        return Response(429, {"error": "search_busy", "retry_after": RETRY_AFTER}, retry_after=RETRY_AFTER)
    try:
        return Response(200, search_chats(request.settings, query, chat))
    except KeyError:
        # The list of the person holds no such chat.
        return Response(404, {"error": "Unknown chat"})
    finally:
        # The place goes back on every way out, also when the search raises.
        PLACES.release()


ROUTES = {("GET", "/api/search"): Route(handler=search)}
