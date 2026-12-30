"""The client of the owner's read bridge: the adapter that the sessions, the read link and the Windows link hold to
read the owner's thread over the owner's socket, to send and to stop, and to carry pictures and files to it. It was
split out of `codex_read_bridge.py` so that each file stays at most 600 working lines; every name of this file still
imports from `parlor_room.codex_read_bridge` as well."""

import json
import socket
import uuid

from . import files, pictures
from .codex_read_bridge_parts import check_endpoint, checked_events, wire_json
from .messages import validate_message
from .snapshot import Snapshot, session_context


class CodexBridgeAdapter:
    multiline = True
    queued_input = True
    supports_approvals = False
    # Whether this link can carry pictures and files to the owner's account.
    carries_files = True
    supports_settings = False

    def __init__(self, path, owner_uid):
        check_endpoint(path, owner_uid)
        self.path = str(path)
        self.owner_uid = owner_uid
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
        self.pictures = data.get("pictures") is True and result["send"] and self.carries_files
        if self.pictures:
            result["pictures"] = True
        # A bridge from before sends no `files`.
        self.files = data.get("files") is True and result["send"] and self.carries_files
        if self.files:
            result["files"] = files.capability("codex")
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

    def send(self, message, generation, message_id=None):
        """The word of `CodexAdapter.send`. An older bridge does not say that a message waits, so its word is "turn"."""
        validate_message(message, multiline=self.multiline)
        data = self.submit({"type": "send", "text": message, "generation": generation})
        return "queue" if data.get("queued") is True else "turn"

    def control(self, action, token, generation, message=None):
        if action != "stop" or message is not None:
            raise ValueError("Codex has no such control")
        self.submit({"type": action, "token": token, "generation": generation})

    def submit(self, request):
        data = self.exchange(json.dumps(request).encode() + b"\n", 1024)
        if data.get("unconfirmed") is True:
            raise RuntimeError("Codex delivery is unconfirmed")
        if data.get("accepted") is not True:
            raise ValueError("Codex did not accept this message")
        return data

    def decide(self, approval_id, decision):
        raise ValueError("Answer in the terminal")


# At the end: codex_read_bridge.py imports the names above, so this module can also be the first of the two to be
# imported. Tests replace `peer_uid` and `MAX_SNAPSHOT` on codex_read_bridge.py, so the names of that module are read
# there at each call, and a replacement reaches this code as it reached it before the split. They cannot be taken at
# import time: that module defines them below the import of this one, so a copy made here would be missing them.
# `python -m parlor_room.codex_read_bridge` runs that module again under its own name through this line; it holds
# nothing but definitions, so the second copy changes no value and starts no server of its own.
from . import codex_read_bridge  # noqa: E402
