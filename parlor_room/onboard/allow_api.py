"""The tap of the person at the page: `GET /api/agents` and the four changes `allow`, `not-now`, `powers` and
`take-back` below `/api/agents/` (design first-install.md, sections 4.1 to 4.3).

Only a signed-in device reaches these routes: `server.py` checks the origin and the cookie of each request, and a
change asks the device again under the access lock. No verb of the member socket and no command comes here, so no
agent gives itself a power. The role for all five is owner; this version has one role, and every signed-in device
has it.

A change is one transaction of `onboard.powers`; "Allow" may name several agents, and then it is all of them or none.
It leaves one audit record for each agent with its ID and, as `code`, what counts after it (`write_wake`, `write`,
`wake` or `none`), or one record with the word of the refusal. No handle, no label and no folder goes there. The ID of
a request that names no agent of the site is free text, and stays out.

In passkey mode "Allow" and a power turned on need a touch first (design sign-in.md, section 8). Taking away is free.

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
from . import powers, repair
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
    """The handle that the card shows before an answer: the handle of the link as it is -- one that a person gave with
    --handle keeps its "-" -- else the one that the screen name folds to (`default_handle`), with the first free number
    when another agent of the site has it. None: the person must type one."""
    try:
        wanted = chosen_handle(tap.suggested) if tap.suggested else None
    except ValueError:
        wanted = None
    # Older links can lack a usable suggestion. Try the screen label before falling back to the registration ID.
    wanted = wanted or suggestion(label, tap.agent_id)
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
    guidance = (tap.state == "asks" and tap.owner_uid != powers.own_account()
                and tap.asks["program"] in ("claude", "agy"))
    return {**({"permission_guide": True} if guidance else {}),
            **({"can_repair": False} if tap.state == "allowed" else {}),
            "id": tap.agent_id, "label": label, "program": tap.asks["program"], "folder": tap.asks["folder"],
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
    repair.describe(request, rows)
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


def renew_rooms(settings, agent_ids):
    """The rooms of these agents take their records as they are now: with or without each, and with or without its wake
    socket."""
    owner = catalog.usable(settings)
    if owner is None:
        return
    with owner.lock:
        for row in list(owner.rows.values()):
            if row.state == "open" and any(other in agent_ids for other, _ in row.agents):
                try:
                    owner.renew(row.id)
                except (KeyError, Refusal):
                    # A room that cannot be read now takes it at its next change.
                    continue


def entries(body):
    """The agents of one "Allow" for several, each in the form of the request for one."""
    listed = body["agents"]
    if (set(body) != {"agents"} or not isinstance(listed, list) or not listed
            or not all(isinstance(entry, dict) for entry in listed)):
        raise Refusal(422, "invalid_setting")
    return listed


def change(act, several=False):
    """The route of one change. `act(request, held, look, tap)` gives the row to store, or None when nothing changes.
    With `several` the body may name a list of agents as `agents`: each is judged as one, before anything is stored."""
    def handler(request):
        settings, held, audit = request.settings, request.settings.powers, {}
        listed = several and "agents" in request.body
        try:
            if "repair" in request.body:
                if act is not set_powers:
                    raise Refusal(422, "invalid_setting")
                return repair.begin(request)
            # As for a send: the device can be revoked while the request waits, and nothing changes then.
            with settings.access.locked():
                if not request.device.allowed():
                    return Response(401, {"error": SIGN_IN}, audit=audit)
                with held.lock:
                    look = held.look()
                    need(look)
                    named, rows, handles = [], [], set()
                    for body in entries(request.body) if listed else [request.body]:
                        audit.clear()
                        agent_id = body.get("agent")
                        tap = look.taps.get(agent_id) if isinstance(agent_id, str) else None
                        if tap is None or tap.asks is None:
                            raise Refusal(404, "unknown_agent")
                        # Only now: the name of an unknown agent is free text, and the audit record holds none.
                        audit["member_id"] = agent_id
                        if agent_id in named:
                            raise Refusal(422, "invalid_setting")
                        named.append(agent_id)
                        row = act(replace(request, body=body), held, look, tap)
                        if row is not None:
                            # Nothing is stored yet, so the look does not show what an earlier entry takes.
                            if row.handle is not None and row.handle in handles:
                                raise Refusal(409, "handle_taken")
                            handles.add(row.handle)
                            rows.append(row)
                    if listed:
                        audit.clear()  # A failure of the store is about no one agent.
                    if rows:
                        held.put(*rows)
                        if act is take_back:
                            for row in rows:
                                repair.cancel(held, row.agent_id)
                        look = held.look()
                    records, answers = [], []
                    for agent_id in named:
                        tap = look.taps.get(agent_id)
                        if tap is None or tap.asks is None:
                            raise Refusal(404, "unknown_agent")
                        records.append({"member_id": agent_id, "code": counted(tap)})
                        answers.append(described(settings, held, look, tap))
                if rows:
                    # After the lock of the answers: the catalog asks for them itself.
                    renew_rooms(settings, {row.agent_id for row in rows})
        except Refusal as refusal:
            response = refusal_response(refusal)
            if listed and "member_id" in audit:
                response = replace(response, data={**response.data, "refused": audit["member_id"]})
            return replace(response, audit={**audit, **response.audit})
        if listed:
            return Response(200, {"agents": answers}, audit=tuple(records))
        return Response(200, {"agent": answers[0]}, audit=records[0])
    return handler


def gives_power(request):
    """Every repair and every switch turned on needs a touch."""
    return "repair" in request.body or any(request.body.get(key) is True for key in SWITCHES)


ROUTES = {
    ("GET", "/api/agents"): Route(handler=list_agents),
    ("POST", "/api/agents/allow"): Route(handler=change(allow, several=True), action="agent_allow"),
    ("POST", "/api/agents/not-now"): Route(handler=change(not_now), action="agent_not_now"),
    ("POST", "/api/agents/powers"): Route(handler=change(set_powers), action="agent_powers", touch=gives_power),
    ("POST", "/api/agents/take-back"): Route(handler=change(take_back), action="agent_take_back"),
}
