"""The agents that can sit in a room, and the word that the page shows for each session (design rooms-from-the-page.md,
section 2).

An agent is linked by a member row of the configuration, or by its own registration: `parlor-room link ... --room`. Every
other module asks only `linked` and `state`.
"""

from dataclasses import replace
from types import SimpleNamespace

from . import members, wake


LINES = {
    "ready": None,
    "no_wake": "Reads only when its owner asks. To wake it, its owner creates the wake switch.",
    "not_running": "Its session is not running.",
    "not_linked": "Not linked. Its owner runs `parlor-room link … --room` once.",
}
# The answers of a wake endpoint that say that nobody can be woken there now.
NO_WAKE = ("off", "unavailable")
# The line of `no_wake` for an agent whose endpoint answers but cannot read the idle screen of its session.
NOT_RECOGNIZED = "Cannot be woken: its screen is not recognized."


HANDLE_TAKEN = "Its @ name belongs to another agent. Its owner links it again with another --handle."
NO_HANDLE = "It has no @ name yet. Its owner runs link once with --handle."
# For an agent that the person at the page took back (design first-install.md, section 4.3).
TAKEN_BACK = "Not allowed now. Allow it under Add another agent."


def look():
    """The `Look` of the stored answers of the site (`onboard.powers`), or None for a site without them."""
    held = getattr(members.Site.settings, "powers", None)
    return None if held is None else held.look()


def linked():
    """The linked agents as `RoomMember` records by their ID: the handle, the token hash and the wake socket of each. A row
    of the configuration comes before a registration, and the row of the group room before one of a direct room.

    The handle is the default of the agent, and None for one that linked itself and never got one. The catalog hears of a new
    one here, because every look at the agents comes this way. So no caller has a transaction open.

    An agent whose link asks to join is here only when the person at the page allowed it, with the handle that the person
    gave it. Its record has no wake socket while "The room can wake it" is off."""
    from . import catalog
    settings = members.Site.settings
    found = {}
    for room in sorted(getattr(settings, "rooms", None) or (), key=lambda room: room.form == "direct"):
        for member in room.members:
            found.setdefault(member.member_id, member)
    registry = getattr(settings, "registry", None)
    seen = look()
    if seen is not None:
        for member_id, member in seen.links.items():
            tap = seen.taps.get(member_id)
            if tap is not None:
                if tap.state != "allowed":
                    continue
                member = replace(member, handle=tap.handle, wake_socket=member.wake_socket if tap.wake else None)
            found.setdefault(member_id, member)
    elif registry is not None:
        for member_id, member in registry.linked().items():
            found.setdefault(member_id, member)
    owner = catalog.usable(settings)
    if owner is not None:
        owner.follow(found)
    return found


def taken():
    """The agents whose registration has the handle of another one. They are not linked, and the socket tells them why."""
    registry = getattr(members.Site.settings, "registry", None)
    return {} if registry is None else registry.taken


def asking():
    """The agents whose link asks to join, as their records by ID, whatever the answer is. The member socket knows them by
    these, so that each can ask for its own answer with the verb `powers`."""
    seen = look()
    if seen is None:
        return {}
    return {member_id: member for member_id, member in seen.links.items()
            if member_id in seen.taps and seen.taps[member_id].asks is not None}


def state(session):
    """`{"state", "line"}` of a session: `ready`, `no_wake`, `not_running` or `not_linked`.

    `no_wake` has a line of its own after three `unknown` answers in a row of the wake endpoint while the session
    did not work: the wake switch is there, and the screen is not recognized. The next other answer ends it.

    `not_running` has the sentence of `link_health` as its line when a look at a helper of the session failed."""
    member = linked().get(session.id)
    unrecognized = False
    if member is None or member.kind != "live" or member.handle is None:
        word = "not_linked"
    elif not members.Roster.is_active(SimpleNamespace(members=(member,)), session.id):
        word = "not_running"
    elif not member.wake_socket or wake.Controller.answers.get(session.id) in NO_WAKE:
        word = "no_wake"
    elif wake.Controller.unrecognized(session.id):
        word, unrecognized = "no_wake", True
    else:
        word = "ready"
    line = NOT_RECOGNIZED if unrecognized else LINES[word]
    if word == "not_running":
        # The word stays. Its line is the sentence of the look of the server at the helpers, when that has one.
        health = getattr(members.Site.settings, "health", None)
        found = None if health is None else health.line(session.id)
        line = found if isinstance(found, str) else line
    seen = look()
    if word == "not_linked" and seen is not None and getattr(seen.taps.get(session.id), "state", None) == "taken_back":
        line = TAKEN_BACK
    elif word == "not_linked" and member is not None and member.handle is None:
        line = NO_HANDLE
    elif word == "not_linked" and session.id in taken():
        line = HANDLE_TAKEN
    return {"state": word, "line": line}
