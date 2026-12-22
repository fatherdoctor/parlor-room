"""The agents that can sit in a room, and the word that the page shows for each session (design rooms-from-the-page.md,
section 2).

An agent is linked when a member row of the configuration names it. Every other module asks only `linked` and `state`,
so another kind of link needs no change there.
"""

from types import SimpleNamespace

from . import members


BUILT = True

LINES = {
    "ready": None,
    "not_running": "Its session is not running.",
    "not_linked": "Not linked. Its owner runs `parlor-room link … --room` once.",
}


def linked():
    """The linked agents as `RoomMember` records by their ID: the handle, the token hash and the wake socket of each. A
    member of the group room counts with that row, any other with the one of its direct room."""
    rooms = getattr(members.Site.settings, "rooms", None) or ()
    found = {}
    for room in sorted(rooms, key=lambda room: room.form == "direct"):
        for member in room.members:
            found.setdefault(member.member_id, member)
    return found


def state(session):
    """`{"state", "line"}` of a session: `ready`, `not_running` or `not_linked`."""
    member = linked().get(session.id)
    if member is None or member.kind != "live":
        word = "not_linked"
    else:
        active = members.Roster.is_active(SimpleNamespace(members=(member,)), session.id)
        word = "ready" if active else "not_running"
    return {"state": word, "line": LINES[word]}
