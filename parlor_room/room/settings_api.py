"""The operator's routes for one member: `POST /api/room/mute`, `/nudge`, `/remove`, `/add` and `/profile`.

Each takes `{"room": ID, "member": ID}`, and `mute` also `"muted": true or false`. The checks are those of
`/api/room/send`: `server.py` checks the origin and the cookie, and the device is asked again under the access lock.
Each request leaves one audit record with the room and the member. The rules are those of `mutes.py`, `wake.py` and
`members.py`; the same call twice gives the same answer and changes nothing.

`profile` also takes `name`, `look` and `face`: how the member is shown. All three must be there, and null gives the
value of the configuration back. A refusal names its field: `422 invalid_name`, `invalid_look` or `invalid_face`, and
`409 name_taken`. It works in every room, so it is no word of `api.offers`.

`GET` and `POST /api/room/settings` (sections, preview, apply with a revision check) are not built yet.
"""

import re
from dataclasses import replace

from ..routes import Response, Route
from ..site_config import LOOKS, MAX_CHAT_NAME, RESERVED_CHAT_NAMES, chat_name_key, room_text
from . import pipeline
from .api import configured_room, offers, refusal_response, refusing
from .pipeline import Refusal


BUILT = True

# The names of the person and of the whole room, and the empty key of a name that is only "@".
NO_MEMBER_NAMES = RESERVED_CHAT_NAMES | {"everyone", "all", ""}
FACE = re.compile(r"[a-z]{2,16}")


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
    try:
        # The rule of a chat name in the configuration. A bidi mark or another invisible character is not printable.
        if body["name"] is not None and chat_name_key(
                room_text(body["name"], "A chat name", MAX_CHAT_NAME)) in NO_MEMBER_NAMES:
            raise ValueError("This name is no member's")
    except (KeyError, ValueError):
        raise Refusal(422, "invalid_name") from None
    if "look" not in body or body["look"] not in (None, *LOOKS):
        raise Refusal(422, "invalid_look")
    face = body.get("face")
    if "face" not in body or not (face is None or isinstance(face, str) and FACE.fullmatch(face)):
        raise Refusal(422, "invalid_face")
    with gates.store.transaction(room_id) as tx:
        return {"profile": gates.members.set_profile(tx, member_id, body["name"], body["look"], face)}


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
                answer = act(pipeline.real_gates(), room.id, member_id, request.body)
        except Refusal as refusal:
            response = refusal_response(refusal)
            return replace(response, audit={**audit, **response.audit})
        return Response(200, answer, audit=audit)

    return Route(handler=handler, action=f"room_{word}")


ROUTES = {("POST", f"/api/room/{act.__name__}"): member_route(act.__name__, act)
          for act in (mute, nudge, remove, add, profile)}
