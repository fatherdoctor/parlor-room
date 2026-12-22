"""The operator's routes for one member: `POST /api/room/mute`, `/nudge`, `/remove` and `/add`.

Each takes `{"room": ID, "member": ID}`, and `mute` also `"muted": true or false`. The checks are those of
`/api/room/send`: `server.py` checks the origin and the cookie, and the device is asked again under the access lock.
Each request leaves one audit record with the room and the member. The rules are those of `mutes.py`, `wake.py` and
`members.py`; the same call twice gives the same answer and changes nothing.

`GET` and `POST /api/room/settings` (sections, preview, apply with a revision check) are not built yet.
"""

from dataclasses import replace

from ..routes import Response, Route
from . import pipeline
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


def member_route(word, act):
    """The route of one word of `api.offers`."""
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
            if word not in offers(room):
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
          for act in (mute, nudge, remove, add)}
