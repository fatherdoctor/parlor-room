"""The client of the owner's read bridge: the adapter that the sessions, the read link and the Windows link hold to
read the owner's thread over the owner's socket, to send and to stop, to carry pictures and files to it, and to
change one queued send by its name. It was split out of `codex_read_bridge.py` so that each file stays at most 600
working lines; every name of this file still imports from `parlor_room.codex_read_bridge` as well."""

import json
import socket
import uuid
from collections import OrderedDict

from . import files, pictures
from .codex_read_bridge_parts import check_endpoint, checked_events, wire_json
from .messages import MessageError, validate_message
from .questions import entry_problem
from .snapshot import DecisionRefused, Snapshot, session_context

MAX_HANDLES = 64  # Retained handle answers per generation; the oldest drops first.


MAX_PENDING = 8
MAX_ENTRY = 16 * 1024


def fits(entry):
    try:
        return len(wire_json(entry)) <= MAX_ENTRY
    except (ValueError, RecursionError):
        return False


def approval_entries(rows, answered=False):
    if not isinstance(rows, list):
        return []
    kept = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        entry = row
        if answered:
            if (set(row) - {"id", "summary", "parts", "word", "short", "at", "by"}
                    or row.get("word") not in ("allowed", "denied", "answered", "declined", "terminal", "unsure")
                    or type(row.get("at")) is not int or not isinstance(row.get("short"), str)
                    or not isinstance(row.get("by", ""), str) or "parts" not in row):
                continue
            entry = {key: row.get(key) for key in ("id", "summary", "parts")}
        elif not fits(row):
            continue
        try:
            problem = entry_problem(entry)
        except (ValueError, RecursionError):
            continue
        if problem or any(
                not isinstance(part, dict) or not isinstance(part.get("name"), str)
                or not isinstance(part.get("text"), str) for part in entry.get("parts", ())):
            continue
        kept.append(row)
        if not answered and len(kept) == MAX_PENDING:
            break
    return kept


def decision_reply(adapter, request):
    """Called with the adapter locked so a reconnect cannot change the generation under a decision."""
    required = {"type", "generation", "id", "decision"}
    if (not required <= request.keys() <= required | {"values", "by"}
            or not request["generation"] or request["generation"] != adapter._generation
            or not isinstance(request.get("by", ""), str) or len(request.get("by", "")) > 256):
        return {"accepted": False, "reason": "closed"}
    try:
        adapter.decide(request["id"], request["decision"], values=request.get("values"), by=request.get("by"))
    except DecisionRefused as refusal:
        return {"accepted": False, "reason": refusal.word}
    except MessageError as error:
        return {"accepted": False, "problem": str(error)}
    except ValueError:
        return {"accepted": False, "reason": "closed"}
    return {"accepted": True}


# The pictures of the items of a Codex chat, for `Session.decorate_pictures`. A picture that Codex made has a row of its
# own; one that Codex showed with `parlor-room show` belongs to the step of that command.


def is_step(event):
    """True for a command or another tool step. The live row of a picture that Codex made is a tool row too, but it
    has no `summary`."""
    return event.get("kind") == "tool" and bool(event.get("summary"))


def codex_items(events, generated):
    """The person's messages, and the items that can have a picture with the receipt of the bridge. Every step is among
    these, with None when the bridge names none: the server can keep its picture from before."""
    users, calls = {}, {}
    for event in events:
        value = event.get("id")
        if event.get("role") == "user":
            users[value] = value
        elif value in generated or is_step(event):
            calls[value] = (value, generated.get(value))
    return users, calls


def item_receipt(session, item):
    """The receipt of the server's own row for an item: the same one after every restart."""
    return pictures.digest(json.dumps([session, item]))[:32]


def keep_item(store, session, event, receipt, data, caption):
    """Keep the picture that the bridge gave for this item. A later picture that Codex made takes the place of the
    first one and has no caption; a step has one picture for good."""
    item = event["id"]
    if is_step(event):
        return store.save_shown(session, item, item_receipt(session, item), data, caption)
    return store.replace_generated(session, item, receipt, data)


def picture_row(event, caption):
    """Make this row the one of its picture: the text is the caption. The row of a Codex command keeps its title in
    `summary` and its words in `step`, so that the page still shows the command there."""
    title = event.pop("summary", None)
    if title and event["kind"] == "tool" and not event.get("tool_result"):
        event.update(summary=title, step=event["text"])
    event.update(kind="picture", text=caption)


class CodexBridgeAdapter:
    multiline = True
    queued_input = True
    supports_approvals = False  # The pipe does not call the socket constructor.
    names_answer = True
    # Whether this link can carry pictures and files to the owner's account.
    carries_files = True
    supports_settings = False
    # Whether the last snapshot offered the change of a queued send, and the generation that offer stands for.
    # Class defaults: neither the base __init__ nor the pipe subclass sets them, so a change or a question before
    # the first snapshot stays refused instead of raising.
    edits = False
    _edit_generation = None
    _handles = None
    _no_handles = None

    def __init__(self, path, owner_uid, allow_approvals=False):
        check_endpoint(path, owner_uid)
        self.path = str(path)
        self.owner_uid = owner_uid
        self.supports_approvals = allow_approvals is True
        self._approval_generation = None
        self.pictures = self.files = False
        self.picture_evidence = {}
        self.generated = {}

    def round_trip(self, request, limit):
        """Send one request and return at most `limit` bytes of the reply line."""
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
            channel.settimeout(10)
            channel.connect(self.path)
            if codex_read_bridge.peer_uid(channel) != self.owner_uid:
                raise RuntimeError("The Codex snapshot socket belongs to a different user")
            channel.sendall(request)
            with channel.makefile("rb") as stream:
                return stream.readline(limit)

    def exchange(self, request, limit):
        raw = self.round_trip(request, limit + 1)
        if len(raw) > limit or not raw.endswith(b"\n"):
            raise RuntimeError("The Codex connection did not confirm its response")
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError) as exc:
            raise RuntimeError("The Codex connection returned an invalid response") from exc
        if not isinstance(data, dict):
            raise RuntimeError("The Codex connection returned an invalid response")
        return data

    def snapshot(self) -> Snapshot:
        self.pictures = self.files = False
        data = self.exchange(codex_read_bridge.REQUEST, codex_read_bridge.MAX_SNAPSHOT)
        if (not isinstance(data.get("events"), list)
                or not isinstance(data.get("status"), str)
                or (data.get("generation") is not None and not isinstance(data["generation"], str))):
            raise ValueError("The Codex snapshot is invalid")
        # The status passes on as it is, and the too-long sentence is one of them: the helper under the agent
        # account did the size check. An older helper sends no such status, and its read stays as it is.
        result = Snapshot(events=checked_events(data["events"]), pending=[], status=data["status"],
                          send=data.get("send") is True, generation=data.get("generation"), delivery=None)
        if self.supports_approvals:
            self._approval_generation = result["generation"]
            result["pending"] = approval_entries(data.get("pending"))
            if "answered" in data:
                result["answered"] = approval_entries(data["answered"], answered=True)
        self.pictures = data.get("pictures") is True and result["send"] and self.carries_files
        if self.pictures:
            result["pictures"] = True
        # A bridge from before sends no `files`.
        self.files = data.get("files") is True and result["send"] and self.carries_files
        if self.files:
            result["files"] = files.capability("codex")
        # A bridge from before offers no change of a queued send; its offer stands for its generation alone.
        previous = self._edit_generation
        self.edits = data.get("edits") is True and result["send"] and bool(result["generation"])
        self._edit_generation = result["generation"] if self.edits else None
        if not self.edits or self._edit_generation != previous:
            self._handles = None
            self._no_handles = None
        self.read_pictures(data)
        if isinstance(data.get("earlier"), str):
            result["earlier"] = data["earlier"]
        if type(data.get("turn_started_at")) is int and data["turn_started_at"] > 0:
            result["turn_started_at"] = data["turn_started_at"]
        if isinstance(data.get("controls"), dict):
            result["controls"] = data["controls"]
        # A bridge from before sends none.
        if context := session_context(data.get("context")):
            result["context"] = context
        return result

    def earlier_page(self, generation, before):
        request = {"type": "history", "generation": generation, "before": before}
        page = self.exchange(wire_json(request) + b"\n", codex_read_bridge.MAX_SNAPSHOT)
        if not isinstance(page.get("events"), list):
            raise ValueError("History unavailable")
        page["events"] = checked_events(page["events"])
        self.read_pictures(page)
        return page

    def read_pictures(self, data):
        self.picture_evidence = data.pop("picture_evidence", {})
        self.generated = data.pop("generated", {})
        if not isinstance(self.picture_evidence, dict) or not isinstance(self.generated, dict):
            raise ValueError
        self.generated = {k: v for k, v in self.generated.items() if pictures.is_id(v)}

    def picture(self, receipt, call):
        value = uuid.uuid4().hex
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
            channel.settimeout(3)
            channel.connect(self.path)
            if codex_read_bridge.peer_uid(channel) != self.owner_uid:
                raise ValueError
            channel.sendall(wire_json({"type": "picture", "id": value, "picture": receipt, "call": call}) + b"\n")
            reply = pictures.read_reply(channel, value)
            return reply["data"], reply["caption"]

    def send_pictures(self, message, generation, submission, records):
        if not self.pictures:
            return {"state": "unsent"}
        headers, body = pictures.packet(records)
        request = {"type": "send_pictures", "generation": generation, "text": message,
                   "submission": submission, "pictures": headers}
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
            channel.settimeout(10)
            try:
                channel.connect(self.path)
                if codex_read_bridge.peer_uid(channel) != self.owner_uid:
                    return {"state": "unsent"}
            except OSError:
                return {"state": "unsent"}
            channel.sendall(wire_json(request) + b"\n" + body)
            channel.shutdown(socket.SHUT_WR)
            with channel.makefile("rb") as stream:
                reply = json.loads(stream.readline(1024))
            return reply if isinstance(reply, dict) else {"state": "unsure"}

    def put_file(self, generation, record, data):
        """Give the bridge the bytes of one file, and return the path that it kept them at."""
        if not self.files:
            raise ValueError("This session takes no file")
        request = {"type": "put_file", "generation": generation, "file": files.packet(record)}
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
            channel.settimeout(10)
            channel.connect(self.path)
            if codex_read_bridge.peer_uid(channel) != self.owner_uid:
                raise RuntimeError("The Codex snapshot socket belongs to a different user")
            channel.sendall(wire_json(request) + b"\n" + data)
            channel.shutdown(socket.SHUT_WR)
            with channel.makefile("rb") as stream:
                reply = json.loads(stream.readline(codex_read_bridge.MAX_FILE_REPLY))
        if not isinstance(reply, dict) or reply.get("accepted") is not True or not isinstance(reply.get("path"), str):
            raise ValueError("The file was not kept")
        return reply["path"]

    def send(self, message, generation, message_id=None, edit_reference=None):
        """The word of `CodexAdapter.send`. An older bridge does not say that a message waits, so its word is "turn".

        With `edit_reference`, on a bridge whose last snapshot offered the change for this same generation, the
        packet carries that name and the client retains whether the adapter registered a handle for that
        generation; the words stay "queue" and "turn", and the packet to an older helper stays the existing one."""
        validate_message(message, multiline=self.multiline)
        request = {"type": "send", "text": message, "generation": generation}
        negotiated = edit_reference is not None and self._offered(generation)
        if negotiated:
            request[codex_read_bridge.EDIT_KEY] = edit_reference
        try:
            data = self.submit(request)
        except RuntimeError:
            if negotiated:
                self._record_handle(edit_reference, generation, None)
            raise
        if negotiated:
            self._record_handle(edit_reference, generation, data.get("handle") is True)
        return "queue" if data.get("queued") is True else "turn"

    def _offered(self, generation):
        """True while the last snapshot offered the change of a queued send for this generation."""
        return self.edits is True and bool(generation) and self._edit_generation == generation

    def _record_handle(self, reference, generation, kept):
        """Retain whether `reference` has a handle for `generation`: True, False, or None to forget it."""
        if not self._offered(generation) or not codex_read_bridge.is_reference(reference):
            return
        if self._handles is None:
            self._handles = OrderedDict()
        if self._no_handles is None:
            self._no_handles = OrderedDict()
        target, other = (self._handles, self._no_handles) if kept is True else (self._no_handles, self._handles)
        other.pop(reference, None)
        if kept is None:
            target.pop(reference, None)
            return
        target[reference] = kept
        target.move_to_end(reference)
        while len(target) > MAX_HANDLES:
            target.popitem(last=False)

    # The three methods below are the bridge's own packets for the internal methods of the Codex adapter in
    # `codex_adapter_third.py`: the same question of a handle and the same change of the one row, over the socket.
    # Source: https://github.com/fatherdoctor/ha_codex, codex-cli-worker/server.py
    # Revision: c2d381147c03
    # License: MIT, its full text is in NOTICE.
    # Copyright (c) 2026 Yoav Mor
    # Copyright (c) 2026 The Backshop
    # Changed: the wire code is Parlor's; a bridge from before answers no such packet, and a refusal writes
    # nothing here, also not for a second request.

    def queued_handle(self, reference, generation):
        """True while the send with this reference has an ID to change it by. False when this generation holds no
        offered change, as with a helper from before; a bridge that refuses the question answers with a ValueError."""
        if not self._offered(generation) or not codex_read_bridge.is_reference(reference):
            return False
        if self._handles is not None and reference in self._handles:
            return True
        if self._no_handles is not None and reference in self._no_handles:
            return False
        kept = self.submit({"type": "queued_handle", "reference": reference,
                            "generation": generation}).get("handle") is True
        self._record_handle(reference, generation, kept)
        return kept

    def edit_queued(self, reference, generation, text):
        """Give a queued send another text: "edited", or a word of the bridge's answer. A text that no send takes
        is a MessageError; a bridge that refuses the change answers with a ValueError, and nothing is written."""
        validate_message(text, multiline=self.multiline)
        return self._change("edit_queued", reference, generation, text=text)

    def remove_queued(self, reference, generation):
        """Take a queued send out of the queue: "removed", or a word of the bridge's answer."""
        return self._change("remove_queued", reference, generation)

    def _change(self, kind, reference, generation, **more):
        if not self._offered(generation):
            raise ValueError("This bridge cannot change a queued send")
        try:
            word = self.submit({"type": kind, "reference": reference, "generation": generation, **more}).get("result")
        except (OSError, RuntimeError):
            word = "uncertain"
        if word not in ("edited" if kind == "edit_queued" else "removed", "gone", "refused"):
            word = "uncertain"
        if word in ("removed", "gone"):
            self._record_handle(reference, generation, False)
        elif word == "uncertain":
            self._record_handle(reference, generation, None)
        return word

    def control(self, action, token, generation, message=None):
        if action != "stop" or message is not None:
            raise ValueError("Codex has no such control")
        self.submit({"type": action, "token": token, "generation": generation})

    def submit(self, request):
        data = self.exchange(json.dumps(request).encode() + b"\n", 1024)
        if request.get("type") == "decide":
            if isinstance(data.get("problem"), str):
                raise MessageError(data["problem"])
            if data.get("accepted") is not True:
                reason = data.get("reason")
                raise DecisionRefused(reason if reason in ("closed", "disabled") else "unsure")
        if data.get("unconfirmed") is True:
            raise RuntimeError("Codex delivery is unconfirmed")
        if data.get("accepted") is not True:
            raise ValueError("Codex did not accept this message")
        return data

    def decide(self, approval_id, decision, values=None, by=None):
        if not self.supports_approvals:
            raise ValueError("Answer in the terminal")
        if not self._approval_generation:
            raise DecisionRefused("closed")
        request = {"type": "decide", "id": approval_id, "decision": decision,
                   "generation": self._approval_generation}
        if values is not None:
            request["values"] = values
        if by is not None:
            request["by"] = by
        try:
            self.submit(request)
        except (OSError, RuntimeError) as error:
            raise DecisionRefused("unsure") from error


# At the end: codex_read_bridge.py imports the names above, so this module can also be the first of the two to be
# imported. Tests replace `peer_uid` and `MAX_SNAPSHOT` on codex_read_bridge.py, so the names of that module are read
# there at each call, and a replacement reaches this code as it reached it before the split. They cannot be taken at
# import time: that module defines them below the import of this one, so a copy made here would be missing them.
# `python -m parlor_room.codex_read_bridge` runs that module again under its own name through this line; it holds
# nothing but definitions, so the second copy changes no value and starts no server of its own.
from . import codex_read_bridge  # noqa: E402
