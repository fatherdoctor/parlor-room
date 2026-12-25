"""The tap of the person at the page: `GET /api/agents` and the four changes `allow`, `not-now`, `powers` and
`take-back` below `/api/agents/` (design first-install.md, sections 4.1 to 4.3).

Only a signed-in device reaches these routes: `server.py` checks the origin and the cookie of each request, and a
change asks the device again under the access lock. No verb of the member socket and no command comes here, so no
agent gives itself a power. The role for all five is owner; this version has one role, and every signed-in device
has it.

A change is one transaction of `onboard.powers`. It leaves one audit record with the ID of the agent and, as
`code`, what counts after it (`write_wake`, `write`, `wake` or `none`) or the word of the refusal. No handle, no
label and no folder goes there. The ID of a request that names no agent of the site is free text, and stays out.

An agent of another account has the powers that its own owner gave it with its link. The page takes one away, and
`409 owner_says_no` is the answer to a switch that would give one.
"""

from dataclasses import replace

from .. import terminal_owner
from ..registry import suggestion
from ..room import catalog
from ..room.api import refusal_response
from ..room.pipeline import Refusal
from ..routes import Response, Route
from ..site_config import chosen_handle, numbered_handle
from . import powers
from .powers import No, Row


SIGN_IN = "Open a one-time Parlor Room link"
SWITCHES = ("write", "wake")


def running(session):
    """Whether the process of the agent lives. One without a pinned process, as every Codex session, counts as running
    while it is linked."""
    try:
        uid, process = session.owner()
    except Exception:
        return False
    if uid is None:
        return False
    if process is None:
        return True
    identity = terminal_owner.process_identity(process["pid"], uid)
    return identity is not None and identity[1] == process["start_ticks"]


def holders(settings, held, look, handle):
    """The IDs of the agents that have this handle: of the configuration, linked, with an answer here, or kept in the
    catalog of the rooms for one that is away."""
    registry = settings.registry
    found = {registry.handles.get(handle)}
    found.update(member.member_id for room in settings.rooms for member in room.members if member.handle == handle)
    found.update(member_id for links in (look.links, look.taken) for member_id, member in links.items()
                 if member.handle == handle)
    found.update(agent_id for agent_id, row in held.rows.items() if row.handle == handle)
    found.update(agent_id for agent_id, kept in registry.kept.items() if kept == handle)
    return found - {None}


def is_taken(settings, held, look, handle, agent_id):
    return bool(holders(settings, held, look, handle) - {agent_id})


def proposed(settings, held, look, tap, label):
    """The handle that the card shows before an answer: the first free one from the link's suggestion, else from the
    label, with a number when another agent has it. None: the person must type one."""
    wanted = suggestion(tap.suggested, label)
    if wanted is None:
        return None

    def taken(handle):
        return is_taken(settings, held, look, handle, tap.agent_id)

    return numbered_handle(wanted, taken) if taken(wanted) else wanted


def described(settings, held, look, tap):
    """The row of section 4.1."""
    session = look.sessions.get(tap.agent_id)
    label = getattr(session, "label", None) or tap.agent_id
    named = tap.state in ("allowed", "taken_back")
    return {"id": tap.agent_id, "label": label, "program": tap.asks["program"], "folder": tap.asks["folder"],
            "handle": tap.handle if named else proposed(settings, held, look, tap, label), "state": tap.state,
            "running": session is not None and running(session), "can_write": tap.can_write, "can_wake": tap.can_wake,
            "why": tap.why, "write": tap.write, "wake": tap.wake, "since": int(tap.since)}


def need(look):
    if look.trouble is not None:
        raise No(503, "agents_off", line=look.trouble)


def list_agents(request):
    """Every agent whose link asks and is there now: those that ask first, the oldest first, then the others by label."""
    held = request.settings.powers
    try:
        with held.lock:
            look = held.look()
            need(look)
            rows = [described(request.settings, held, look, tap) for tap in look.taps.values() if tap.asks is not None]
    except Refusal as refusal:
        return refusal_response(refusal)
    rows.sort(key=lambda row: (0, row["since"], row["id"]) if row["state"] == "asks"
              else (1, row["label"].casefold(), row["id"]))
    return Response(200, {"agents": rows})


def counted(tap):
    """The audit word for what counts now."""
    return "_".join(key for key in SWITCHES if getattr(tap, key)) or "none"


def switch(body, key):
    if type(body.get(key)) is not bool:
        raise Refusal(422, "invalid_setting")
    return body[key]


def possible(tap, write, wake):
    """Refuse a power that the agent's owner or its terminal does not give: the page takes away, and never adds."""
    if (write and not tap.can_write) or (wake and not tap.can_wake):
        raise Refusal(409, tap.why or "owner_says_no")


def answered(settings, held, look, tap):
    """Another device was first, or the state does not take this change. The page shows the row."""
    return No(409, "answered", agent=described(settings, held, look, tap))


def allow(request, held, look, tap):
    body = request.body
    write, wake = switch(body, "write"), switch(body, "wake")
    try:
        handle = chosen_handle(body.get("handle"))
    except ValueError:
        raise Refusal(422, "invalid_handle") from None
    if tap.state == "allowed":
        raise answered(request.settings, held, look, tap)
    if is_taken(request.settings, held, look, handle, tap.agent_id):
        raise Refusal(409, "handle_taken")
    possible(tap, write, wake)
    now = powers.CLOCK()
    return Row(tap.agent_id, tap.token_sha256, tap.owner_uid, "allowed", handle, write, wake, now, now)


def not_now(request, held, look, tap):
    if tap.state == "allowed":
        raise answered(request.settings, held, look, tap)
    if tap.state != "asks":
        return None
    now = powers.CLOCK()
    return Row(tap.agent_id, tap.token_sha256, tap.owner_uid, "not_now", None, False, False, now, now)


def set_powers(request, held, look, tap):
    body = request.body
    named = {key: switch(body, key) for key in SWITCHES if key in body}
    if not named:
        raise Refusal(422, "invalid_setting")
    if tap.state != "allowed":
        raise answered(request.settings, held, look, tap)
    possible(tap, named.get("write", False), named.get("wake", False))
    row = held.rows[tap.agent_id]
    # What is not named stays.
    return replace(row, write=named.get("write", row.write), wake=named.get("wake", row.wake), last_seen=powers.CLOCK())


def take_back(request, held, look, tap):
    if tap.state == "taken_back":
        return None
    if tap.state != "allowed":
        raise answered(request.settings, held, look, tap)
    now = powers.CLOCK()
    # Its handle stays in the row: a new "Allow" brings the agent back to its rooms with it.
    return replace(held.rows[tap.agent_id], state="taken_back", since=now, last_seen=now)


def renew_rooms(settings, agent_id):
    """The rooms of the agent take its record as it is now: with or without it, and with or without its wake socket."""
    owner = catalog.usable(settings)
    if owner is None:
        return
    with owner.lock:
        for row in list(owner.rows.values()):
            if row.state == "open" and any(agent_id == other for other, _ in row.agents):
                try:
                    owner.renew(row.id)
                except (KeyError, Refusal):
                    # A room that cannot be read now takes it at its next change.
                    continue


def change(act):
    """The route of one change. `act(request, held, look, tap)` gives the row to store, or None when nothing changes."""
    def handler(request):
        settings, held, audit = request.settings, request.settings.powers, {}
        try:
            # As for a send: the device can be revoked while the request waits, and nothing changes then.
            with settings.access.locked():
                if not request.device.allowed():
                    return Response(401, {"error": SIGN_IN}, audit=audit)
                with held.lock:
                    look = held.look()
                    need(look)
                    agent_id = request.body.get("agent")
                    tap = look.taps.get(agent_id) if isinstance(agent_id, str) else None
                    if tap is None or tap.asks is None:
                        raise Refusal(404, "unknown_agent")
                    # Only now: the name of an unknown agent is free text, and the audit record holds none.
                    audit["member_id"] = agent_id
                    row = act(request, held, look, tap)
                    if row is not None:
                        held.put(row)
                        look = held.look()
                        tap = look.taps.get(agent_id)
                        if tap is None or tap.asks is None:
                            raise Refusal(404, "unknown_agent")
                    audit["code"] = counted(tap)
                    answer = {"agent": described(settings, held, look, tap)}
                if row is not None:
                    # After the lock of the answers: the catalog asks for them itself.
                    renew_rooms(settings, agent_id)
        except Refusal as refusal:
            response = refusal_response(refusal)
            return replace(response, audit={**audit, **response.audit})
        return Response(200, answer, audit=audit)
    return handler


ROUTES = {
    ("GET", "/api/agents"): Route(handler=list_agents),
    ("POST", "/api/agents/allow"): Route(handler=change(allow), action="agent_allow"),
    ("POST", "/api/agents/not-now"): Route(handler=change(not_now), action="agent_not_now"),
    ("POST", "/api/agents/powers"): Route(handler=change(set_powers), action="agent_powers"),
    ("POST", "/api/agents/take-back"): Route(handler=change(take_back), action="agent_take_back"),
}
