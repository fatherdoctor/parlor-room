"""The operator's routes for the members: `POST /api/room/mute`, `/nudge`, `/remove`, `/add` and `/profile`.

Each takes `{"room": ID, "member": ID}`, and `mute` also `"muted": true or false`. The checks are those of
`/api/room/send`: `server.py` checks the origin and the cookie, and the device is asked again under the access lock.
Each request leaves one audit record with the room and the member. The rules are those of `mutes.py`, `wake.py` and
`members.py`; the same call twice gives the same answer and changes nothing.

`add` and `remove` write a notice into the room, once for each change, and answer `needs_mention`: whether a message must
name an agent to ask it (`fanout.Audience.unnamed`). `add` takes every linked agent of the site into a room of the
catalog (`catalog.py`), and answers `open_asks`, and `handle` when the agent has another one here than its default. Its
refusals are `409 not_linked` and `limit`.

`profile` also takes `name`, `look` and `face`: how the member is shown. A key that is not there leaves what is
stored, and null gives the value of the configuration back. A refusal names its field: `422 invalid_name`,
`invalid_look` or `invalid_face`, and `409 name_taken`. An agent has one chat name over the site: the request writes every open room the member is in, and a
name or a handle that another member takes in any of them refuses it before it writes any. It works in every room, so
it is no word of `api.offers`.

Three more keys of `profile` are optional. `handle` is the word after the `@`: it is chosen in every room the member
is in; without the key it stays, and null gives the default back. `free` is one old handle of this member that others
may take from now on; a room that never had that handle keeps its own. `list_name` is the formal name of the member in
the chat list: it is kept beside the access file under the same lock, and every open device sees it as `list_name` of
a room snapshot and in `GET /api/rooms`; `422 invalid_list_name` refuses a wrong one, and null gives the label of the
configuration back. The refusals are
`422 invalid_handle` (also for an unknown `free`), `409 handle_taken`, and `409 handle_reserved` with `agent`, `name` and
`until`. All values are written or none: every room is checked before the first write, and only a change of another
writer between a check and its write could part the rooms. The answer to a request with `handle` or `free` has the
`handle` that counts now; one without either is answered as before. A member cannot call this route, and its socket has
no verb for it.

`POST /api/room/person` takes the same three values for the person who runs the rooms, and no room and no member
(`person.py`). Two chat names in the rooms never look like one: a member cannot get the person's name either.

`POST /api/room/order` takes `room`, `revision`, `in_order` (true or false) and `order` (a list of member IDs, or null
for the order of the room), and answers with the `policy` of the snapshot. `409 stale_revision`: another device changed
the policy since `revision`. A one-to-one chat has no order (`409 not_offered`). No agent can reach it.

`POST /api/room/limits` takes `room`, `revision` and at least one of `paused` (true or false), `window` (a window, or
null for none) and `handoffs` (0 to 5), and answers with the `policy` of the snapshot, as `/api/room/order` does. A
key that is not there changes nothing; `paused: false` ends only a pause that holds, and a body with no key left to
change writes nothing and counts no revision. A change of `window` signals the wake controller for each agent of the
room, so a wake that the closed hours deferred comes due at once. The refusals are `422 invalid_setting` for a wrong
value or for no key of the three, `409 stale_revision` and `409 not_offered` for a one-to-one chat.

`POST /api/room/without-name` takes `room`, `revision` and `without_name`, and answers with the `policy` of the
snapshot, as `/api/room/order` does: `409 stale_revision` for another device, `422 invalid_setting` for a value that is
not one of the two words, for null and for a missing key, and `409 not_offered` for a one-to-one chat. The word is
`wait`, the default, which is stored as no row, or `wake_everybody`: what a message of a person that names nobody does
(`fanout.Audience`).
"""

import secrets
from dataclasses import replace

from ..person import KEYS, read_person, write_person, wrong_field
from ..routes import Response, Route
from ..site_config import chat_name_key, chosen_handle
from . import catalog, in_order, members, pipeline, policy, store
from .api import configured_room, offers, refusal_response, refusing
from .pipeline import Message, Principal, Refusal


def mute(gates, room_id, member_id, body):
    muted = body.get("muted")
    if type(muted) is not bool:
        raise Refusal(422, "invalid_setting")
    with gates.store.transaction(room_id) as tx:
        gates.mutes.set_muted(tx, member_id, muted)
    return {"muted": muted}


def nudge(gates, room_id, member_id, body):
    return gates.wake.nudge(room_id, member_id, by_operator=True)


def notice(gates, tx, text):
    """One line of the room itself. The agents that are in the room at this moment get it, and it asks nobody."""
    stored = gates.store.append(tx, Message("room", "system", secrets.token_hex(16), text, kind="notice"))
    gates.fanout.stage(tx, stored, Principal("room", "system"))


def shown_name(gates, tx, member_id):
    """The name that the page shows for a member of the room, also for one that is out."""
    member = next(member for member in tx.room.members if member.member_id == member_id)
    profile = gates.members.Profiles.shown(member, gates.members.Profiles.stored(tx))
    return profile["name"] or gates.members.Roster.names(member)["label"]


def is_out(gates, tx, member_id):
    return any(row["id"] == member_id for row in gates.members.removed(tx))


def remove(gates, room_id, member_id, body):
    with gates.store.transaction(room_id) as tx:
        # The agent is out first, so that the notice is for the others.
        changed = gates.members.set_in_room(tx, member_id, False)
        if changed:
            notice(gates, tx, f"{shown_name(gates, tx, member_id)} left the room.")
        return {"in_room": False, "needs_mention": not gates.fanout.Audience.unnamed(tx)}, changed


def add(gates, room_id, member_id, body):
    """Let an agent in at the newest message. `open_asks` counts the messages that still wait for an answer: the agent
    does not see them."""
    with gates.store.transaction(room_id) as tx:
        changed = is_out(gates, tx, member_id)
        if changed:
            alone = len(gates.members.roster(tx)) == 1
            # Before the agent is in: it starts after these lines, so it has nothing to read.
            notice(gates, tx, f"{shown_name(gates, tx, member_id)} joined. It sees the room from here on.")
            # Where a message that names nobody asks every agent already, there is no need to say how to ask one.
            if alone and not gates.fanout.Audience.everybody(tx):
                notice(gates, tx, "Two agents are here now. Write @name or @everyone to ask.")
            gates.members.set_in_room(tx, member_id, True)
        gates.triggers.expire(tx)
        # No call of `triggers` counts them. One message that asks three agents is one ask here.
        asks = tx.execute("SELECT COUNT(DISTINCT trigger_seq) FROM reply_triggers WHERE state = 'open'"
                          " AND member_id <> ?", (member_id,)).fetchone()[0]
        answer = {"in_room": True, "open_asks": asks, "needs_mention": not gates.fanout.Audience.unnamed(tx)}
        handle = gates.members.Handles(tx).present[member_id]
        if handle != gates.members.Roster.find(tx.room, member_id).handle:
            answer["handle"] = handle
        return answer, changed


def change_roster(act, settings, gates, room_id, member_id, body):
    """`add` or `remove`, one at a time on the site. `add` also takes a linked agent that was never in the room."""
    owner = catalog.usable(settings)
    in_catalog = owner is not None and any(row.id == room_id for row in owner.rows.values())
    with catalog.changing(settings):
        if in_catalog and act is add:
            owner.let_in(room_id, member_id)
        answer, changed = act(gates, room_id, member_id, body)
        if in_catalog and changed:
            owner.changed(room_id)
    return answer


def wanted_handle(tx, member_id, value):
    """The handle `Handles.set` takes for this value in this room. A bad form is `422 invalid_handle`, as there."""
    handles = members.Handles(tx)
    member = members.Roster.find(tx.room, member_id)
    if member is None:
        raise Refusal(404, "unknown_member")
    present = handles.present[member_id]
    if value is None:
        return member.handle
    if isinstance(value, str) and value.isascii() and value.lower() == present:
        return present
    try:
        return chosen_handle(value)
    except ValueError:
        raise Refusal(422, "invalid_handle") from None


def wrong_present(body, keys=KEYS):
    """The first of the present fields that cannot be shown, or None. A missing field leaves what is stored."""
    return wrong_field({**dict.fromkeys(KEYS), **{key: body[key] for key in keys if key in body}})


def refuse_early(gates, room_id, member_id, body):
    """Every refusal this request can meet in one room it would change, before the first write anywhere: a new chat
    name and a wanted handle. One room refusing is enough to leave all of them unchanged."""
    check_name = "name" in body and body["name"] is not None
    if not check_name and "handle" not in body:
        return
    with gates.store.transaction(room_id) as tx:
        if check_name and members.Profiles.clash(tx, member_id, body["name"]):
            raise Refusal(409, "name_taken")
        if "handle" in body:
            refusal = members.Handles(tx).refusal(member_id, wanted_handle(tx, member_id, body["handle"]))
            if refusal is not None:
                raise refusal


def refuse_bad_free(gates, room_id, member_id, body):
    """Check `free` in the target room before the catalog writes anything, accounting for a handle left in the same call."""
    if "free" not in body:
        return
    with gates.store.transaction(room_id) as tx:
        if members.Roster.find(tx.room, member_id) is None:
            raise Refusal(404, "unknown_member")
        handles = members.Handles(tx)
        present = handles.present[member_id]
        wanted = wanted_handle(tx, member_id, body["handle"]) if "handle" in body else present
        word = body["free"].lower() if isinstance(body["free"], str) and body["free"].isascii() else None
        old = [handle for handle in handles.old(member_id) if handle != wanted]
        if wanted != present:
            old.insert(0, present)
        if word not in old:
            raise Refusal(422, "invalid_handle")


def set_agent_profile(rooms, member_id, name, look, face, settings=None, check_name=True):
    """Give an agent one chat name, look and face in every one of these rooms. A new name is checked in all of them
    first, so a name that another member takes in any room writes nothing anywhere."""
    gates = pipeline.real_gates()
    if check_name and name is not None:
        for room in rooms:
            with gates.store.transaction(room.id) as tx:
                if members.Profiles.clash(tx, member_id, name):
                    raise Refusal(409, "name_taken")
    if settings is not None and (owner := catalog.usable(settings)) is not None:
        # Before the rooms, so a room that fails mid-way gets the new profile at the next start and not the old one.
        owner.set_profile(member_id, name, look, face)
    for room in rooms:
        with gates.store.transaction(room.id) as tx:
            # An edit that leaves the name alone keeps None in a room where another member already holds that name.
            room_name = None if not check_name and members.Profiles.clash(tx, member_id, name) else name
            members.set_profile(tx, member_id, room_name, look, face)


def profile(gates, room_id, member_id, body, settings=None):
    if wrong := wrong_present(body):
        raise Refusal(422, f"invalid_{wrong}")
    with gates.store.transaction(room_id) as tx:
        if gates.members.Roster.find(tx.room, member_id) is None:
            raise Refusal(404, "unknown_member")
        stored = gates.members.Profiles.stored(tx).get(member_id, {})
    owner = catalog.usable(settings) if settings is not None else None
    cur = owner.profile_of(member_id) if owner is not None else None
    if cur is None:
        cur = {key: stored.get(key) for key in KEYS}
    merged = {key: body[key] if key in body else cur[key] for key in KEYS}
    check_name = "name" in body
    # The chat name is one for the agent over the site: every open room it is in takes the values of this request.
    others = [room for room in catalog.open_rooms(settings)
              if room.id != room_id and any(member.member_id == member_id for member in room.members)] \
        if settings is not None else []
    # Before the first write: a name or a handle that another member takes in any of them refuses all of them.
    for target in [room_id, *(room.id for room in others)]:
        refuse_early(gates, target, member_id, body)
    refuse_bad_free(gates, room_id, member_id, body)
    if owner is not None:
        # The catalog gets the one profile first, so a room that fails mid-way takes the new one at the next start.
        owner.set_profile(member_id, *(merged[key] for key in KEYS))
    with gates.store.transaction(room_id) as tx:
        if "handle" in body:
            gates.members.set_handle(tx, member_id, body["handle"])
        # After the change, so that one request can leave a handle and free it.
        if "free" in body:
            gates.members.free_handle(tx, member_id, body["free"])
        room_name = (None if not check_name and gates.members.Profiles.clash(tx, member_id, merged["name"])
                     else merged["name"])
        shown = gates.members.set_profile(tx, member_id, room_name, merged["look"], merged["face"])
        answer = {"profile": shown}
        # A request of before these keys gets the answer of before.
        if "handle" in body or "free" in body:
            answer["handle"] = gates.members.Handles(tx).present[member_id]
    for room in others:
        with gates.store.transaction(room.id) as tx:
            if "handle" in body:
                members.set_handle(tx, member_id, body["handle"])
            if "free" in body:
                try:
                    members.free_handle(tx, member_id, body["free"])
                except Refusal as refusal:
                    # A room that never had that old handle keeps its own handles; the request still stands.
                    if (refusal.code, refusal.error) != (422, "invalid_handle"):
                        raise
            room_name = (None if not check_name and members.Profiles.clash(tx, member_id, merged["name"])
                         else merged["name"])
            members.set_profile(tx, member_id, room_name, merged["look"], merged["face"])
    return answer


def same_name(first, second):
    return isinstance(first, str) and second is not None and chat_name_key(first) == chat_name_key(second)


@refusing
def person(request):
    """Keep how the person is shown. A name that a reader can take for a member of any room here is refused."""
    if wrong := wrong_field(request.body):
        raise Refusal(422, f"invalid_{wrong}")
    values = {key: request.body[key] for key in KEYS}
    gates, access = pipeline.real_gates(), request.settings.access
    # As for a send: the device can be revoked while the request waits, and nothing changes then.
    with access.locked():
        if not request.device.allowed():
            return Response(401, {"error": "Open a one-time Parlor Room link"})
        if values["name"] is not None:
            for room in catalog.open_rooms(request.settings):
                with gates.store.transaction(room.id) as tx:
                    if gates.members.has_name(tx, values["name"]):
                        raise Refusal(409, "name_taken")
        write_person(access, values)
    return Response(200, {"person": values})


def order_change(body, tx):
    """The room's change of `/api/room/order`: the answers in order, on or off, and the order of the members. Both of
    its keys must be in the body. The open transaction (`tx`) is no use here; `limits` reads it."""
    # Null and a key that is not there would both take the default, and no page means that.
    if type(body.get("in_order")) is not bool or "order" not in body:
        raise Refusal(422, "invalid_setting")
    return {key: body[key] for key in ("in_order", "order")}


def without_name_change(body, tx):
    """The room's change of `/api/room/without-name`: one of the words of `policy.ROOM_KEYS`, and nothing else."""
    _, words, default = policy.ROOM_KEYS["without_name"]
    value = body.get("without_name")
    if value not in words:
        raise Refusal(422, "invalid_setting")
    # The default is no row: a server that knows no such key reads it as an unknown key and refuses the whole
    # policy with `503 policy_unavailable`.
    return {"without_name": None if value == default else value}


def limits_change(body, tx):
    """The room's change of `/api/room/limits`: the pause, the window and the handoff number, each key optional, and
    a key that is not there changes nothing. The change holds the keys of `policy.ROOM_KEYS`: `paused` is the room's
    `preset`, and the open transaction (`tx`) says which pause holds now."""
    if not {"paused", "window", "handoffs"} & body.keys():
        raise Refusal(422, "invalid_setting")
    change = {}
    if "paused" in body:
        # `type(v) is bool`: a true number is no pause.
        if type(body["paused"]) is not bool:
            raise Refusal(422, "invalid_setting")
        if body["paused"]:
            change["preset"] = "paused"
        elif policy.Rules.read(tx).room["preset"] == "paused":
            # Only a pause that holds ends here; otherwise the preset stays as it is and the change may be empty.
            change["preset"] = None
    if "window" in body:
        # `None` takes the window back, and a window is `policy.Check.window`'s, which `SECTION.apply` runs.
        change["window"] = body["window"]
    if "handoffs" in body:
        # `None` would take the number back to its default, and this route has no such word.
        if body["handoffs"] is None:
            raise Refusal(422, "invalid_setting")
        change["handoffs"] = body["handoffs"]
    return change


def policy_route(word, take):
    """The route of `order`, of `without_name` or of `limits`: the room, the direct room, the lock, the change, the
    answer and the audit are the same in all of them, and `take(body, tx)` only reads the change from the body in the
    room's open transaction and refuses a wrong one."""
    @refusing
    def handler(request):
        room = configured_room(request, request.body.get("room"))
        audit = {"room_id": room.id}
        # The members of the room while its window changes, and no others: a wake that the closed hours deferred
        # holds the old opening time, and only a named signal makes it due before then.
        waking = ()
        try:
            if room.form == "direct":
                raise Refusal(409, "not_offered")
            gates = pipeline.real_gates()
            # As for a send: the device can be revoked while the request waits, and nothing changes then.
            with request.settings.access.locked():
                if not request.device.allowed():
                    return Response(401, {"error": "Open a one-time Parlor Room link"}, audit=audit)
                with gates.store.transaction(room.id) as tx:
                    room_change = take(request.body, tx)
                    revision = request.body.get("revision")
                    if room_change:
                        gates.policy.SECTION.apply(tx, {"room": room_change}, revision)
                        # The room settles the turns now, and not at the next look of the controller: a turn ends with
                        # the switch, also when the switch is on again before the next look.
                        in_order.advance(tx)
                    else:
                        # A change with no key left in it, an unpause of a room that is not paused: the revision is
                        # still checked, and nothing is written and no revision counted.
                        rules = policy.Rules.read(tx)
                        if type(revision) is not int or revision != rules.revision:
                            raise Refusal(409, "stale_revision")
                    if "window" in room_change:
                        # Every agent of the room now. The next pass of the controller checks every gate again, so
                        # it wakes nobody that the new hours do not allow.
                        waking = tuple(member.member_id for member in gates.members.roster(tx))
                    answer = {"policy": gates.policy.summary(tx)}
        except Refusal as refusal:
            response = refusal_response(refusal)
            return replace(response, audit={**audit, **response.audit})
        # After the commit and outside the lock: the controller makes its own pass, so no request waits for an
        # endpoint. A refusal returns above, and a change that was not stored names nobody.
        for member_id in waking:
            gates.wake.Controller.signal(room.id, member_id)
        return Response(200, answer, audit=audit)

    return Route(handler=handler, action=f"room_{word}")


def icons(room):
    """The members of a room with their names, colors and faces for the chat list, or None when the room cannot be
    read: the list then shows the rest."""
    try:
        with pipeline.real_gates().store.transaction(room.id) as tx:
            return members.icons(tx)
    except Refusal:
        return None


def stored_profile(room, member_id):
    """The stored `room_profile` values of a member in one room, with None for any field that is not stored."""
    with pipeline.real_gates().store.transaction(room.id) as tx:
        row = members.Profiles.stored(tx).get(member_id, {})
    return {key: row.get(key) for key in KEYS}


def set_icon(rooms, member_id, look, face):
    """Give an agent one color and one face in every one of these rooms."""
    for room in rooms:
        with pipeline.real_gates().store.transaction(room.id) as tx:
            members.set_icon(tx, member_id, look, face)


def may_be_new(settings, room, member_id):
    """A session or an agent of the site that can come into a room of the catalog. What it needs for that is checked by
    `Catalog.let_in`, which says what is missing."""
    from . import agents
    return room.form == "group" and catalog.usable(settings) is not None and (
        member_id in settings.sessions or member_id in agents.linked())


def member_route(word, act):
    """The route of `profile` or of one word of `api.offers`."""
    @refusing
    def handler(request):
        room = configured_room(request, request.body.get("room"))
        audit = {"room_id": room.id}
        try:
            member_id = request.body.get("member")
            if not isinstance(member_id, str):
                raise Refusal(422, "invalid_setting")
            if (all(member.member_id != member_id for member in room.members)
                    and not (word == "add" and may_be_new(request.settings, room, member_id))):
                raise Refusal(404, "unknown_member")
            # Only now: the name of an unknown member is free text, and the audit record holds none.
            audit["member_id"] = member_id
            if word != "profile" and word not in offers(room):
                raise Refusal(409, "not_offered")
            if act is profile and "list_name" in request.body:
                # Free text like the name above, so it is checked only here; a wrong one changes nothing.
                if wrong_field({**dict.fromkeys(KEYS), "name": request.body["list_name"]}) is not None:
                    raise Refusal(422, "invalid_list_name")
            # As for a send: the device can be revoked while the request waits, and nothing changes then.
            with request.settings.access.locked():
                if not request.device.allowed():
                    return Response(401, {"error": "Open a one-time Parlor Room link"}, audit=audit)
                if (word == "profile" and "name" in request.body and request.body["name"] is not None
                        and same_name(request.body["name"], read_person(request.settings.access)["name"])):
                    raise Refusal(409, "name_taken")
                if act in (add, remove):
                    answer = change_roster(act, request.settings, pipeline.real_gates(), room.id, member_id, request.body)
                elif act is profile:
                    # An add and a new default choose a handle in one transaction and use it in the next. Nobody takes it between.
                    with catalog.changing(request.settings):
                        answer = profile(pipeline.real_gates(), room.id, member_id, request.body, request.settings)
                    # The choices of the chat list live beside the access file, under this same lock. Imported here:
                    # the top package reaches this one through `settings_api`, so a top import is a circle.
                    from .. import settings_api
                    member = next(one for one in room.members if one.member_id == member_id)
                    # The chat of a member is its session as the roster lists it: a member of another site has
                    # none here, also when a session of this site has the same ID, and the snapshot reads none
                    # of its raw ID (`roster.listed_session`, `roster.describe`). A one-to-one chat stands for
                    # its room alone.
                    chat_id = (member.session if members.Roster.listed_session(member) is not None
                               else room.id if room.form == "direct" else None)
                    if chat_id is not None:
                        settings_api.drop_room_name(request.settings, chat_id)
                        if "list_name" in request.body:
                            settings_api.set_formal_name(request.settings, chat_id, request.body["list_name"])
                else:
                    answer = act(pipeline.real_gates(), room.id, member_id, request.body)
        except Refusal as refusal:
            response = refusal_response(refusal)
            return replace(response, audit={**audit, **response.audit})
        except store.DATABASE_ERRORS:
            response = refusal_response(Refusal(503, "room_unavailable"))
            return replace(response, audit={**audit, **response.audit})
        return Response(200, answer, audit=audit)

    return Route(handler=handler, action=f"room_{word}")


ROUTES = {("POST", f"/api/room/{act.__name__}"): member_route(act.__name__, act)
          for act in (mute, nudge, remove, add, profile)}
ROUTES["POST", "/api/room/person"] = Route(handler=person, action="room_person")
ROUTES["POST", "/api/room/order"] = policy_route("order", order_change)
ROUTES["POST", "/api/room/limits"] = policy_route("limits", limits_change)
ROUTES["POST", "/api/room/without-name"] = policy_route("without_name", without_name_change)
