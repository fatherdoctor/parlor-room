"""The routes of the one-to-one sessions: the chat list, the stream, earlier pages, send, stop and the change of a
message that waits."""

import json
import re
import time
from contextlib import suppress
from dataclasses import replace

from . import files, pictures
from .masking import mask_text
from .sessions import listed_remote
from .transcript import BOX_VERBS
from .room.api import refusing
from .room.pipeline import Refusal
from .onboard.powers import under_tap
from .person import read_person
from .room.catalog import open_rooms
from .routes import Response, Route, Stream, on_session, permitted
from .settings_api import chat_group, described, kept_order, ordered_rows, read_hidden, read_links
from .trophies_api import shown as trophies_of


# What a viewer gets of a session, by key (docs/designs/card-172.md, section 5.3). A key that is not named here does
# not reach a viewer: one that a session or an adapter adds later is shown only when it is added here too.
# Left out of a snapshot: `controls`, and what is about a message of the page (`delivery`, `delivery_id`, `taken_back`,
# `sent_as`, `hold`). Left out of a summary: `pending`.
VIEWER_ROW = ("id", "label", "provider", "send", "approvals", "multiline", "kind", "given", "summary", "trophies", "host")
VIEWER_SUMMARY = ("status", "working", "lastActivity", "lastReply", "newReplies")
VIEWER_SNAPSHOT = ("events", "pending", "status", "send", "generation", "earlier", "last_activity", "turn_started_at",
                   "phase", "context", "last_reply")
# `earlier` is the position of the page before this one: without it the page cannot ask for the next one.
# `week` says when the history ended at the seven days and not at the start of the conversation.
VIEWER_PAGE = ("events", "earlier", "week")
# The values that a viewer always gets, whatever the session says.
VIEWER_ROW_FIXED = {"send": False, "approvals": False}
VIEWER_SNAPSHOT_FIXED = {"send": False, "pending": []}


def sees_all(request):
    """Whether the device of the request gets the answer as the session gives it: an operator or an owner, at the
    time of the request. A viewer does not, and neither does a role of None (a cookie that is gone), an unknown role
    or a request without a device: they get the form with the least."""
    return permitted(getattr(getattr(request, "device", None), "role", None), "operator")


def chosen(data, keys, fixed=None):
    """The `keys` of `data` that it has, in the order of `keys`, with the values of `fixed` in place of its own."""
    if not isinstance(data, dict):
        return {}
    return {key: (fixed or {}).get(key, data[key]) for key in keys if key in data}


def viewer_row(row):
    shown = chosen(row, VIEWER_ROW, VIEWER_ROW_FIXED)
    if "host" in shown:
        shown["host"] = chosen(shown["host"], ("label", "state"))
    if "summary" in shown:
        shown["summary"] = chosen(shown["summary"], VIEWER_SUMMARY)
    return shown


def viewer_snapshot(raw):
    """The bytes of a snapshot for a viewer, from the bytes of the session: also its slow and its unavailable form."""
    shown = chosen(json.loads(raw), VIEWER_SNAPSHOT, VIEWER_SNAPSHOT_FIXED)
    return json.dumps(shown, ensure_ascii=True, separators=(",", ":")).encode()


def seen_marks(values):
    """The `seen` marks of a device by chat, from JSON arrays `[chat, id, at]`. One that is not well formed is left out,
    so one bad mark on a device costs that chat its count and not the whole list."""
    marks = {}
    for value in values:
        try:
            chat, message_id, at = json.loads(value)
        except (ValueError, TypeError, RecursionError):
            continue
        if isinstance(chat, str) and isinstance(message_id, str) and type(at) is int and at >= 0:
            marks[chat] = (message_id, at)
    return marks


def hidden_ids(chats, hidden):
    """The IDs of `chats` that the chat list hides: a chat that the person hid goes out of the list, and a group room
    stays whatever the hidden file says. Each chat is `(ID, group)`. The search over the chats of the list runs the
    same filter over its rooms and its sessions."""
    return {identifier for identifier, group in chats if identifier in hidden and not group}


def list_sessions(request):
    include_summary = request.query.get("summary") == ["1"]
    whole = sees_all(request)
    color, given, members = described(request.settings)
    seen = seen_marks(request.query.get("seen", []))
    trophies = trophies_of(request.settings)
    rows = []
    local = request.settings.sessions
    rooms = tuple(open_rooms(request.settings))
    remote = browser_remote(request.settings, local, rooms)
    for item in (*local.values(), *remote.values()):
        # `kind` tells the page which view an entry of the chat list opens.
        try:
            row = {**item.description(), "kind": "session"}
            # What the person chose for the list. The label stays the one of the configuration.
            if item.id in given:
                row["given"] = given[item.id]
            if item.id in trophies:
                row["trophies"] = trophies[item.id]
            if include_summary:
                row["summary"] = item.summary(seen.get(item.id))
        except (OSError, ValueError, RuntimeError):
            if item.id in remote:
                continue
            raise
        rows.append(row if whole else viewer_row(row))
    # `kind` is the kind of the entry here, so the kind of the room has a name of its own. The page reads the newest
    # message of a room from `/api/room/summary`.
    # `given` of a group room has only a `face`, its picture in the list.
    # `members` has their colors and faces, so that the list draws each agent as its room does.
    rows.extend({"id": room.id, "label": room.label, "kind": "room", "form": room.form, "room_kind": room.kind,
                 **({"given": given[room.id]} if room.id in given else {}),
                 **({"trophies": trophies[room.id]} if room.id in trophies else {}),
                 **({"members": members[room.id]} if room.id in members else {})}
                for room in rooms)
    rows = ordered_rows(rows, kept_order(request.settings, rows))
    site = request.settings.site.description()
    hidden = read_hidden(request.settings.access)
    if hidden:
        gone = hidden_ids(((row["id"], chat_group(row)) for row in rows), hidden)
        hidden_rows = {row["id"]: row for row in rows if row["id"] in gone}
        rows = [row for row in rows if row["id"] not in gone]
        if permitted(getattr(getattr(request, "device", None), "role", None), "owner"):
            names = [{"id": chat, "label": hidden_rows[chat].get("given", {}).get("name", hidden_rows[chat]["label"])}
                     for chat in hidden if chat in hidden_rows]
            if names:
                site["hidden"] = names
    # Only a choice that was made: a site without one answers as it always did.
    if color:
        site["color"] = color
    if links := read_links(request.settings.access):
        site["quickLinks"] = links
    if any((person := read_person(request.settings.access)).values()):
        site["person"] = person
    return Response(200, {"sessions": rows, "site": site})


def named_session(request):
    return request.settings.sessions.get(request.query.get("session", [""])[0])


def browser_remote(settings, local=None, rooms=None):
    if getattr(settings, "remote_service", None) is None:
        return {}
    return listed_remote(settings, settings.sessions if local is None else local,
                         tuple(open_rooms(settings)) if rooms is None else rooms)


def browser_sessions(settings):
    local = settings.sessions
    if getattr(settings, "remote_service", None) is None:
        return local
    return {**browser_remote(settings, local), **local}


def snapshots(session, listed=None, whole=True):
    """The snapshots of a session. With `listed`, which gives the sessions of now, the stream ends when the session is
    not among them any more: an agent that the person took back is in no stream.

    With `whole` they are the bytes of the session, not encoded again. Without it each one is the viewer's form."""
    raw = shown = None
    while listed is None or listed().get(session.id) is session:
        try:
            now = session.snapshot()
        except (OSError, ValueError, RuntimeError):
            if getattr(session, "binding", None) is not None:
                return
            raise
        if whole:
            yield now
            continue
        # The session gives the same bytes for a second, and the same content for much longer.
        if now != raw:
            raw, shown = now, viewer_snapshot(now)
        yield shown


def events(request):
    session = browser_sessions(request.settings).get(request.query.get("session", [""])[0])
    if not session:
        return Response(404, {"error": "Unknown session"})
    # The role of the start holds for the whole stream: server.py ends a stream whose role changed.
    return Stream(snapshots(session, lambda: browser_sessions(request.settings), sees_all(request)))


class WriteOff(Exception):
    """The person at the page turned "You can write to it" off for this agent, or its owner never gave that power."""


def writing(request, act):
    """`on_session` for a send or a stop. For an agent under the tap whose `write` is off the answer is `409 write_off`,
    and its gate is not asked. An agent that never asked has no switch, and nothing changes for it."""
    def checked(session):
        tap = under_tap(request.settings, session.id)
        if tap is not None and not tap.write:
            raise WriteOff
        return act(session)

    try:
        return on_session(request, checked)
    except WriteOff:
        return Response(409, {"error": "write_off"}, audit={"code": "write_off"})


def history(request):
    session = named_session(request)
    if not session:
        return Response(404, {"error": "Unknown session"})
    try:
        with session.lock:
            page = session.adapter.earlier_page(request.query.get("generation", [""])[0],
                                                request.query.get("before", [""])[0])
            if hasattr(session, "decorate"):
                session.decorate(page, history=True)
    except (ValueError, OSError, RuntimeError):
        return Response(409, {"error": "Refresh the conversation"})
    return Response(200, page if sees_all(request) else chosen(page, VIEWER_PAGE))


def _upload_owner(device):
    """The owner of a waiting upload: the stable public ID of the device, falling back to its cookie digest only when
    `device_id` is None."""
    # A passkey touch rotates the cookie, so its digest would leave waiting uploads without an owner.
    device_id = getattr(device, "device_id", None)
    return device.id if device_id is None else device_id


@refusing
def send(request):
    def act(session):
        message, generation = request.body.get("text"), request.body.get("generation")
        if not isinstance(generation, str) or len(generation) != 32:
            raise ValueError("The draft needs a current session")
        if "file" in request.body:
            if set(request.body) - {"again"} != {"session", "text", "generation", "submission", "file"}:
                raise Refusal(422, "invalid_message")
            return session.send_file(files.of(request.settings.access), _upload_owner(request.device), message,
                                     generation, request.body["submission"], request.body["file"],
                                     request.body.get("again"))
        if "pictures" in request.body:
            return session.send_pictures(pictures.of(request.settings.access), _upload_owner(request.device), message,
                                         generation, request.body.get("submission"), request.body["pictures"],
                                         request.body.get("again"))
        message_id = request.body.get("id")
        if not isinstance(message_id, str) or not re.fullmatch(r"[a-f0-9]{32}", message_id):
            message_id = None
        # "confirmed" when the agent has the message, "pending" while its record does not show it yet. Codex keeps a message
        # from its answer on, also one that waits in its queue for the next turn.
        word = session.send(message, generation, message_id, device=_upload_owner(request.device))
        delivery = "confirmed" if word in ("turn", "queue") else word
        # `on_session` holds the lock of the session, so this is the reference of this send.
        edit = session.sent_edit if word == "queue" else None
        return {**({"delivery": delivery} if delivery else {}), **({"queued": True} if word == "queue" else {}),
                **({"edit": edit} if edit else {})}

    return writing(request, act)


def change_setting(request):
    body = request.body
    keys = ("session", "field", "offer", "choice")
    if (set(body) != {*keys, "confirmed"} or type(body["confirmed"]) is not bool
            or any(not isinstance(body[key], str) or not body[key].strip() for key in keys)
            or body["field"] not in ("model", "permission_mode") or not re.fullmatch(r"[a-f0-9]{32}", body["offer"])
            or len(body["choice"]) > 120 or not body["choice"].isprintable()):
        raise ValueError("Invalid setting change")
    # From here, before the locks. The page waits 15 seconds, and the change itself can take five.
    deadline = time.monotonic() + 9

    def act(session):
        adapter = session.adapter
        if not session.send_enabled or not getattr(adapter, "supports_settings", False):
            return {"result": "refused"}
        session.check_send_health()
        word = adapter.change_setting(body["field"], body["offer"], body["choice"], deadline, body["confirmed"])
        session.refreshed = 0
        return {"result": word}

    response = writing(request, act)
    if response.code != 200:
        return response
    word = response.data["result"]
    fields = {"code": word}
    # Only a name that Codex listed: before that it is a text of the request.
    if body["field"] == "permission_mode" and word in ("sent", "uncertain"):
        fields["permissions"] = body["choice"]
    return replace(response, audit=fields)


def change_queued(request):
    """Edit or remove a message that waits in the queue of Codex, for the device that sent it. `edit` is the reference
    from the receipt of the send. Every answer but a done change names its reason: 409 when nothing was changed, and 503
    `uncertain` when it may have been, so the page waits for the transcript and does not ask again."""
    body, action = request.body, request.body["action"]
    keys = {"session", "action", "edit", "generation"} | ({"text"} if action == "edit" else set())
    if set(body) != keys or any(not isinstance(body[key], str) or not re.fullmatch(r"[a-f0-9]{32}", body[key])
                                for key in ("edit", "generation")):
        raise ValueError("Invalid change of a queued message")

    def act(session):
        return {"result": session.change_queued(action, body["edit"], body["generation"], _upload_owner(request.device),
                                                body.get("text"))}

    response = writing(request, act)
    if response.code != 200:
        return response
    word = response.data["result"]
    if word in ("edited", "removed"):
        return replace(response, audit={"code": word})
    return Response(503 if word == "uncertain" else 409, {"error": word}, audit={"code": word})


# What stands in the box of the agent (`AgentBox.box` in claude_terminal_parts.py). The words of a refusal of the gate
# that the page gets as they are; every other word is `unknown`. `unconfirmed` is not among them: a key may have left then.
BOX_REFUSALS = ("busy", "menu", "unreadable", "stale", "empty", "draft", "aside", "narrow", "off")
BOX_ID = re.compile(r"[a-f0-9]{32}")


def box_shown(session, answer):
    """What the page gets of a look, from the answer of the gate, which another account wrote: only the keys and the
    forms that are known. None for an answer that has another form.

    The text goes out only when the masking of tokens would leave it as it is. A text that it would change is not
    shown, also not in part, and the page hears `masked`: the person can still clear the box, and cannot take it over.
    The submission is named only when the list of this session has it. The page then asks its own outbox for the
    pictures: only the tab that sent them has them."""
    text, count, mark = (answer.get(key) for key in ("text", "pictures", "fingerprint"))
    flags = [answer.get(key) for key in ("aside", "clear", "restore")]
    if (not isinstance(text, str) or type(count) is not int or not 0 <= count <= 999 or not isinstance(mark, str)
            or not BOX_ID.fullmatch(mark) or any(type(flag) is not bool for flag in flags)):
        return None
    shown = {"fingerprint": mark, "pictures": count, "aside": flags[0], "clear": flags[1], "restore": flags[2]}
    if answer.get("reason") in ("narrow", "unreadable"):
        shown["reason"] = answer["reason"]
    joined = "".join(row.strip(" \t") for row in text.split("\n"))
    if mask_text(text) != text or mask_text(joined) != joined:
        shown["masked"] = True
    else:
        shown["text"] = text
    submission = answer.get("submission")
    store = getattr(session, "picture_store", None)
    if count and "text" in shown and store is not None and pictures.is_id(submission):
        with suppress(pictures.Refusal):
            if any(row["id"] == submission for row in store.visible(session.id, ())[0]):
                shown["submission"] = submission
    return shown


def box(request):
    """Look at what stands in the box of the agent, clear it, or put back the draft that Claude Code saved: the three
    fixed verbs of `/api/control`, for an operator and a session that takes writing, as a stop.

    `token` is a value of the page for a look, and the fingerprint of that look for a clear or a restore. A look
    answers `{"ok": True, "box": {...}}` (`box_shown`); a clear and a restore answer the new fingerprint. A refusal of
    the gate is `409` with its word, and nothing was pressed. `503 unconfirmed`: a key may have left, and the box may
    hold all or a part of what it held. The draft is in this answer alone: the audit record has the verb or the word."""
    body = request.body
    action, token, generation = (body.get(key) for key in ("action", "token", "generation"))
    if set(body) != {"session", "action", "token", "generation"} or any(
            not isinstance(field, str) or not BOX_ID.fullmatch(field) for field in (token, generation)):
        raise ValueError("Invalid box request")

    def act(session):
        answer = session.control(action, token, generation)
        if not isinstance(answer, dict) or answer.get("accepted") is not True:
            reason = answer.get("reason") if isinstance(answer, dict) else None
            return {"refused": reason if reason in BOX_REFUSALS or reason == "unconfirmed" else "unknown"}
        if action == "box_look":
            return {"box": box_shown(session, answer)}
        mark = answer.get("fingerprint")
        return {"box": {"fingerprint": mark, "aside": answer.get("aside") is True}
                if isinstance(mark, str) and BOX_ID.fullmatch(mark) else None}

    response = writing(request, act)
    if response.code != 200:
        return response
    word = response.data.get("refused")
    if word is None and response.data["box"] is None:
        # The answer has a form that nobody knows. After a key it proves nothing.
        word = "unknown" if action == "box_look" else "unconfirmed"
    if word is not None:
        return Response(503 if word == "unconfirmed" else 409, {"error": word}, audit={"code": word})
    return replace(response, audit={"code": action})


def control(request):
    if request.body.get("action") in ("edit", "remove"):
        return change_queued(request)
    if request.body.get("action") in BOX_VERBS:
        return box(request)

    def act(session):
        action, token, generation = (request.body.get(key) for key in ("action", "token", "generation"))
        if (action != "stop" or
                any(not isinstance(field, str) or len(field) != 32 for field in (token, generation))):
            raise ValueError("Invalid turn control")
        session.control(action, token, generation)

    return writing(request, act)


ROUTES = {
    ("GET", "/api/sessions"): Route(handler=list_sessions),
    ("GET", "/api/events"): Route(handler=events),
    ("GET", "/api/history"): Route(handler=history),
    ("POST", "/api/send"): Route(handler=send, action="send"),
    ("POST", "/api/control"): Route(handler=control, action="turn_control"),
    ("POST", "/api/session-setting"): Route(handler=change_setting, action="session_setting"),
}
