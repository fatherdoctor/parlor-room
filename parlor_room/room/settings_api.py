"""The operator's routes for one member: `POST /api/room/mute`, `/nudge`, `/remove`, `/add` and `/profile`.

Each takes `{"room": ID, "member": ID}`, and `mute` also `"muted": true or false`. The checks are those of
`/api/room/send`: `server.py` checks the origin and the cookie, and the device is asked again under the access lock.
Each request leaves one audit record with the room and the member. The rules are those of `mutes.py`, `wake.py` and
`members.py`; the same call twice gives the same answer and changes nothing.

`profile` also takes `name`, `look` and `face`: how the member is shown. All three must be there, and null gives the
value of the configuration back. A refusal names its field: `422 invalid_name`, `invalid_look` or `invalid_face`, and
`409 name_taken`. It works in every room, so it is no word of `api.offers`.

`POST /api/room/person` takes the same three values for the person who runs the rooms, and no room and no member
(`person.py`). Two chat names in the rooms never look like one: a member cannot get the person's name either.

`GET` and `POST /api/room/settings` (sections, preview, apply with a revision check) are not built yet.
"""

from dataclasses import replace

from ..person import KEYS, read_person, write_person, wrong_field
from ..routes import Response, Route
from ..site_config import chat_name_key
from . import members, pipeline
from .api import configured_room, offers, refusal_response, refusing
from .pipeline import Refusal


BUILT = True


def mute(gates, room_id, member_id, body):
    muted = body.get("muted")
    if type(muted) is not bool:
        raise Refusal(422, "invalid_setting")
    with gates.store.transaction(room_id) as tx:
        gates.mutes.set_muted(tx, member_id, muted)
    return {"muted": muted}


def nudge(gates, room_id, member_id, body):
    return gates.wake.nudge(room_id, member_id, by_operator=True)


def remove(gates, room_id, member_id, body):
    with gates.store.transaction(room_id) as tx:
        gates.members.set_in_room(tx, member_id, False)
    return {"in_room": False}


def add(gates, room_id, member_id, body):
    with gates.store.transaction(room_id) as tx:
        gates.members.set_in_room(tx, member_id, True)
    return {"in_room": True}


def profile(gates, room_id, member_id, body):
    if wrong := wrong_field(body):
        raise Refusal(422, f"invalid_{wrong}")
    with gates.store.transaction(room_id) as tx:
        return {"profile": gates.members.set_profile(tx, member_id, *(body[key] for key in KEYS))}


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
            for room in request.settings.rooms:
                with gates.store.transaction(room.id) as tx:
                    if gates.members.has_name(tx, values["name"]):
                        raise Refusal(409, "name_taken")
        write_person(access, values)
    return Response(200, {"person": values})


def icons(room):
    """The members of a room with their colors and faces for the chat list, or None when the room cannot be read: the
    list then shows the rest."""
    try:
        with pipeline.real_gates().store.transaction(room.id) as tx:
            return members.icons(tx)
    except Refusal:
        return None


def set_icon(rooms, member_id, look, face):
    """Give an agent one color and one face in every one of these rooms."""
    for room in rooms:
        with pipeline.real_gates().store.transaction(room.id) as tx:
            members.set_icon(tx, member_id, look, face)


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
            if all(member.member_id != member_id for member in room.members):
                raise Refusal(404, "unknown_member")
            # Only now: the name of an unknown member is free text, and the audit record holds none.
            audit["member_id"] = member_id
            if word != "profile" and word not in offers(room):
                raise Refusal(409, "not_offered")
            # As for a send: the device can be revoked while the request waits, and nothing changes then.
            with request.settings.access.locked():
                if not request.device.allowed():
                    return Response(401, {"error": "Open a one-time Parlor Room link"}, audit=audit)
                if word == "profile" and same_name(request.body.get("name"), read_person(request.settings.access)["name"]):
                    raise Refusal(409, "name_taken")
                answer = act(pipeline.real_gates(), room.id, member_id, request.body)
        except Refusal as refusal:
            response = refusal_response(refusal)
            return replace(response, audit={**audit, **response.audit})
        return Response(200, answer, audit=audit)

    return Route(handler=handler, action=f"room_{word}")


ROUTES = {("POST", f"/api/room/{act.__name__}"): member_route(act.__name__, act)
          for act in (mute, nudge, remove, add, profile)}
ROUTES["POST", "/api/room/person"] = Route(handler=person, action="room_person")
