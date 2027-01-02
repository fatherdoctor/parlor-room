"""The operator's room routes: `/api/room/events`, `/history`, `/send` and `/summary`.

Every route names its room, and a room that is not configured is `404 unknown_room`. The snapshot has the keys of
the design, section 9.2, each from the `summary(tx)` of the module that owns it, all read in one transaction. The
image routes are in a file of their own.
"""

import json
import re
from contextlib import ExitStack
from copy import copy
from dataclasses import replace
from functools import wraps

from .. import routes
from ..routes import Response, Route, Stream
from ..site_config import OPERATOR_ID
from . import catalog, pipeline
from .pipeline import PostContext, Principal, Refusal


# The number of messages in one page of `/history`, as in the snapshot.
HISTORY_MESSAGES = 80
CALL_HISTORY_MESSAGES = 200

VIEWER_KEYS = ("room_generation", "room", "messages", "earlier", "images", "members", "removed", "policy",
               "mute", "people", "offers")
# The two keys that only a room with an exchange has, for every role: its state, and the people of both sites.
# `people` is another key, of each room: the names of the writers of the messages.
EXCHANGE_KEY, PERSONS_KEY = "exchange", "persons"

HEX_ID = re.compile(r"[0-9a-f]{32}")
# A `seq`, short enough for an integer of the database.
CURSOR = re.compile(r"[0-9]{1,18}")

# The snapshot keys that are the whole `summary(tx)` of one module: the key, the module, and the empty value for a
# module that has nothing to say. `store` and `wake` give several keys.
SUMMARY_KEYS = (("policy", "policy", dict), ("mute", "mutes", dict), ("members", "members", list),
                ("images", "images", dict))
# What the page gets of an image record, in the snapshot and in a page of `/history` alike.
IMAGE_KEYS = ("image_id", "type", "bytes", "width", "height", "removed")


def refusal_response(refusal):
    """The HTTP answer of a refusal. The page reads `error` and `retry_after`; the audit record gets the word."""
    return Response(refusal.code, {"error": refusal.error, "retry_after": refusal.retry_after, **getattr(refusal, "more", {})},
                    audit={"code": refusal.error})


def refusing(handler):
    """Answer a `Refusal` of the handler: `server.py` knows nothing of it."""
    @wraps(handler)
    def answer(request):
        try:
            return handler(request)
        except Refusal as refusal:
            return refusal_response(refusal)
    return answer


def configured_room(request, room_id):
    for room in catalog.open_rooms(request.settings):
        if room.id == room_id:
            return room
    if catalog.is_deleted(request.settings, room_id):
        raise Refusal(410, "room_deleted")
    raise Refusal(404, "unknown_room")


def queried_room(request):
    return configured_room(request, request.query.get("room", [""])[0])


def describe_room(room):
    return {"id": room.id, "label": room.label, "kind": room.kind, "form": room.form, "waker": room.waker,
            "links": {link.kind: {"label": link.label, "url": link.url} for link in room.links}}


def offers(room, role="owner"):
    """What this role can do with a member of this room. Each word is a route of `settings_api.py`, which refuses
    what is not here. A one-to-one chat is its one member, so nobody leaves it."""
    words = ["nudge", "mute"] if room.form == "direct" else ["nudge", "mute", "remove", "add"]

    return [word for word in words if routes.permitted(role, routes.PERMISSIONS["POST", f"/api/room/{word}"])]


def people(access, messages):
    """Look up just this page's human authors, outside the room transaction to preserve lock order."""
    authors = {message["sender_id"] for message in messages if message["role"] == "user"}
    accounts = getattr(access, "accounts", None)
    if not authors or not callable(accounts):
        return {}
    return {row["id"]: row["label"] for row in accounts()["accounts"] if row["id"] in authors}


def called_members(tx):
    """Member IDs from the latest messages of this site's operators, in message and mention order. A message of
    the other site's operator is not among them: it never speaks for a person of this site."""
    from ..exchange import records
    outside = records.OUTSIDE_PREFIX
    rows = tx.execute("SELECT mentions FROM messages WHERE sender_role = 'operator' AND kind = 'message'"
                      " AND substr(sender_id, 1, ?) <> ? ORDER BY seq DESC LIMIT ?",
                      (len(outside), outside, CALL_HISTORY_MESSAGES))
    return list(dict.fromkeys(member for row in rows for member in json.loads(row["mentions"])))


def exchange_key(gates, tx, locks):
    """The snapshot key `exchange` of a room that has an `exchange` block (exchange design, section 3.12), read in
    the transaction of the snapshot. `exchange/receipts.py` owns it; gates that hold `exchange_snapshot` give their
    own. A local room has no such key, and nothing of the exchange family is read for it. A room whose pairing has
    not started gets the key with the state `unpaired`, so it opens and the page can name the command that starts the
    pairing. A state that cannot be read refuses the snapshot: nothing is assumed about the other site."""
    from .. import exchange
    from ..exchange import records
    from . import store
    word = "exchange_unavailable"
    read = getattr(gates, "exchange_snapshot", None)
    if read is not None:
        value = read(tx) if callable(read) else None
    else:
        try:
            api = exchange.module("api")
            site = api.running(tx.room.id)
            if site is None:
                raise Refusal(records.ERRORS[word], word)
            if api.unpaired(site):
                # No key file stands, so `api.snapshot` has no record to read. The room opens with the state that says
                # the pairing has not started, and the reader of the key decides what it draws.
                return api.unpaired_key(site)
            locks.enter_context(site.keys.locked())
            value = api.snapshot(tx, site.keys.record(), site.reports)
        except (exchange.NotBuilt, *store.DATABASE_ERRORS, RecursionError) as error:
            raise Refusal(records.ERRORS[word], word) from error
    if not isinstance(value, dict):
        raise Refusal(records.ERRORS[word], word)
    return value


def snapshot(gates, room_id, role="owner", access=None):
    """One stream snapshot in bytes."""
    from . import fanout
    with ExitStack() as locks, gates.store.transaction(room_id) as tx:
        writer = routes.permitted(role, "operator")
        # No name is needed where a message that names nobody asks somebody (`fanout.Audience.unnamed`).
        room = {**describe_room(tx.room), "needs_mention": not fanout.Audience.unnamed(tx)}
        data = {**gates.store.summary(tx), "room": room, "removed": gates.members.removed(tx),
                "offers": offers(tx.room, role)}
        if writer:
            wakes = gates.wake.summary(tx) or {}
            data.update(allowance=wakes.get("allowance") or {}, automation=wakes.get("automation") or {},
                        called=called_members(tx))
        for key, module, empty in SUMMARY_KEYS:
            value = getattr(gates, module).summary(tx)
            data[key] = empty() if value is None else value
        # Only a room with an exchange has these keys. They are absent in a local room, never empty.
        shared = getattr(tx.room, "exchange", None) is not None
        if shared:
            from .roster import ExchangeRoster
            data[EXCHANGE_KEY] = exchange_key(gates, tx, locks)
            data[PERSONS_KEY] = ExchangeRoster.persons(tx)
    data["people"] = people(access, data["messages"])
    # The formal name of each member streams here too, so a change of it shows on every open device without a reload.
    # Outside the room transaction, beside `people`, to keep the lock order. Imported here: the top package reaches
    # this one through the room modules, so a top import is a circle. An access that names no file chooses nothing,
    # as a missing file does.
    from ..settings_api import read_chats
    chats = read_chats(access) if getattr(access, "path", None) is not None else {}
    for member in data["members"]:
        if member.get("session"):
            chosen = chats.get(member["session"], {}).get("name")
        elif data["room"].get("form") == "direct":
            chosen = chats.get(room_id, {}).get("name")
        else:
            chosen = None
        member["list_name"] = chosen or member["label"]
    if not writer:
        # A viewer reads the state of the exchange too (`GET /api/exchange/status` is a viewer's route).
        data = {key: data[key] for key in VIEWER_KEYS + ((EXCHANGE_KEY, PERSONS_KEY) if shared else ())}
    return json.dumps(data, ensure_ascii=True, separators=(",", ":")).encode()


def snapshots(gates, room_id, role, access, first):
    yield first
    while True:
        try:
            current = snapshot(gates, room_id, role, access)
        except Refusal:
            # The headers are sent, so no refusal can follow. The page connects again and gets it as an answer.
            return
        yield current


@refusing
def events(request):
    room = queried_room(request)
    gates = pipeline.real_gates()
    # Built before the stream starts, so a room that cannot be read is a refusal and not an empty stream.
    role, access = request.device.role, request.settings.access
    first = snapshot(gates, room.id, role, access)
    return Stream(snapshots(gates, room.id, role, access, first))


@refusing
def history(request):
    """The page of messages before the `seq` in `before`, with their images. `earlier` is the next `before`, or
    None when the page holds the oldest message."""
    room = queried_room(request)
    before = request.query.get("before", [""])[0]
    if not CURSOR.fullmatch(before):
        raise Refusal(422, "invalid_cursor")
    gates = pipeline.real_gates()
    data = {"messages": [], "earlier": None, "images": {}}
    with gates.store.transaction(room.id) as tx:
        rows = gates.store.page(tx, int(before), HISTORY_MESSAGES)
        if rows:
            oldest = rows[0]["seq"]
            names = {row["seq"]: row["msg_id"] for row in rows}
            data["messages"] = gates.store.Row.events(tx, rows)
            if gates.store.Notes.older(tx, oldest):
                data["earlier"] = oldest
            data["images"] = {names[seq]: {key: record[key] for key in IMAGE_KEYS if key in record}
                              for seq, record in gates.images.describe(tx, list(names)).items()}
    data["people"] = people(request.settings.access, data["messages"])
    return Response(200, data)


def post_context(request, room):
    """The operator's post, with the types checked. The sender comes from the route and the standing from the
    room: no other field of the body is read."""
    text, client_msg_id, image = (request.body.get(key) for key in ("text", "client_msg_id", "image"))
    if not isinstance(text, str) or not isinstance(client_msg_id, str) or not HEX_ID.fullmatch(client_msg_id):
        raise Refusal(422, "invalid_message")
    if image is not None and not (isinstance(image, str) and HEX_ID.fullmatch(image)):
        raise Refusal(422, "invalid_image")
    account = request.device.account_id
    return PostContext(room.id, Principal(account, "operator"), client_msg_id, text,
                       device_owner=account, image=image)


@refusing
def send(request):
    """Store one operator message. A repeat with the same `client_msg_id` and text gets the first answer again."""
    room = configured_room(request, request.body.get("room"))
    # Only now: the name of an unknown room is free text, and the audit record holds none.
    audit = {"room_id": room.id, "member_id": OPERATOR_ID}
    try:
        ctx = post_context(request, room)
        # As for a session send: the device can be revoked while the request waits, and nothing is stored then.
        with request.settings.access.locked():
            if not request.device.allowed():
                return Response(401, {"error": "Open a one-time Parlor Room link"}, audit=audit)
            gates = pipeline.real_gates()
            if ctx.image is not None:
                from .api_images import AccountImages
                gates = copy(gates)
                gates.images = AccountImages(gates.images)
            stored = pipeline.operator_post(gates, ctx)
    except Refusal as refusal:
        response = refusal_response(refusal)
        return replace(response, audit={**audit, **response.audit})
    return Response(200, {"ok": True, "seq": stored.seq, "id": stored.msg_id, "client_msg_id": ctx.client_msg_id},
                    audit={**audit, "correlation_id": stored.msg_id})


@refusing
def summary(request):
    """What the room's row in the chat list shows while another chat is open. `last_seq` is the newest line that is no
    note, and `last_note` the newest note; each is 0 when there is none. With `after`, the newest line that the device
    showed, `new` counts the messages after it, and `new_to_person` the lines after it that go to the person, notes to
    the person among them. `last_at` is the time of the newest message, or None: notes do not count."""
    room = queried_room(request)
    after = request.query.get("after", [None])[0]
    if after is not None and not CURSOR.fullmatch(after):
        raise Refusal(422, "invalid_cursor")
    gates = pipeline.real_gates()
    with gates.store.transaction(room.id) as tx:
        # Only this value: the summary of the store reads a page of messages too, and the list asks again and again.
        generation = tx.execute("SELECT value FROM room_meta WHERE key = 'room_generation'").fetchone()["value"]
        policy = gates.policy.summary(tx) or {}
        members = len(gates.members.roster(tx))
        news = gates.store.Notes.news(tx, None if after is None else int(after))
    return Response(200, {"room_generation": generation, **news, "member_count": members,
                          "paused": policy.get("paused") is True})


ROUTES = {
    ("GET", "/api/room/events"): Route(handler=events),
    ("GET", "/api/room/history"): Route(handler=history),
    ("POST", "/api/room/send"): Route(handler=send, action="room_send"),
    ("GET", "/api/room/summary"): Route(handler=summary),
}
