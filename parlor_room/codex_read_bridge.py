"""Share one registered Codex conversation through an owner socket."""

import argparse
import json
import os
import re
import stat
import time
import socket
import socketserver
from pathlib import Path

from .codex_adapter import CodexAdapter, CodexRejected
from .local_socket import peer_uid
from .messages import MAX_JSON, validate_message
from .snapshot import Snapshot


REQUEST = b"snapshot\n"
HEALTH_REQUEST = b"health\n"
MAX_SNAPSHOT = 8 * 1024 * 1024


def wire_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def snapshot_bytes(data, limit):
    events = data["events"]
    envelope_size = len(wire_json(dict(data, events=[]))) + 1
    # Charge each row one separator. The first row has no leading comma.
    budget = limit - envelope_size + 1
    sizes = [len(wire_json(event)) + 1 for event in events]
    if sum(sizes) <= budget:
        return wire_json(data) + b"\n"

    # A truncated snapshot pages from its oldest visible item. Reserve room for its ID.
    cursor_sizes = [len(wire_json({"earlier": event["id"]})) for event in events
                    if isinstance(event.get("id"), str)]
    budget -= max(cursor_sizes, default=0)
    cutoff = time.time() - 7200
    recent = [i for i, event in enumerate(events)
              if isinstance(event.get("timestamp"), (float, int)) and event["timestamp"] >= cutoff]
    if sum(sizes[i] for i in recent) <= budget:
        kept = [events[i] for i in recent]
    else:
        marker = {"id": "history-size-limit", "kind": "notice", "role": "system",
                  "text": "Older turns trimmed (size limit)"}
        budget -= len(wire_json(marker)) + 1
        # Notifications can interleave. Charge the entire turn before keeping any item.
        turns = {}
        for i in recent:
            key = events[i].get("turn_id") or i
            turns[key] = turns.get(key, 0) + sizes[i]
        selected = set()
        for key, size in reversed(turns.items()):
            if size > budget:
                break
            selected.add(key)
            budget -= size
        kept = [marker] + [events[i] for i in recent if (events[i].get("turn_id") or i) in selected]
    trimmed = dict(data, events=kept)
    first = next((row for row in kept if row.get("id") != "history-size-limit"), None)
    if first and isinstance(first.get("id"), str) and first.get("timestamp", 0) >= time.time() - 7 * 86400:
        trimmed["earlier"] = first["id"]
    return wire_json(trimmed) + b"\n"


def check_endpoint(path, uid):
    if not Path(path).is_absolute() or type(uid) is not int or uid <= 0:
        raise ValueError("Configure an absolute endpoint and an unprivileged peer UID")


class HealthCodexAdapter(CodexAdapter):
    def health_available(self):
        """Use the existing metadata read without fetching turns or a snapshot."""
        with self._lock:
            try:
                return self._status() in {"active", "idle"}
            except (OSError, RuntimeError, ValueError, RecursionError):
                self._disconnect()
                return False


class CodexBridgeAdapter:
    multiline = True
    queued_input = True
    supports_approvals = False

    def __init__(self, path, owner_uid):
        check_endpoint(path, owner_uid)
        self.path = str(path)
        self.owner_uid = owner_uid

    def round_trip(self, request, limit):
        """Send one request and return at most `limit` bytes of the reply line."""
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
            channel.settimeout(10)
            channel.connect(self.path)
            if peer_uid(channel) != self.owner_uid:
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
        data = self.exchange(REQUEST, MAX_SNAPSHOT)
        if (not isinstance(data.get("events"), list)
                or not isinstance(data.get("status"), str)
                or (data.get("generation") is not None and not isinstance(data["generation"], str))):
            raise ValueError("The Codex snapshot is invalid")
        result = Snapshot(events=data["events"], pending=[], status=data["status"], send=data.get("send") is True,
                          generation=data.get("generation"), delivery=None)
        if isinstance(data.get("earlier"), str):
            result["earlier"] = data["earlier"]
        if type(data.get("turn_started_at")) is int and data["turn_started_at"] > 0:
            result["turn_started_at"] = data["turn_started_at"]
        if isinstance(data.get("controls"), dict):
            result["controls"] = data["controls"]
        return result

    def earlier_page(self, generation, before):
        request = {"type": "history", "generation": generation, "before": before}
        page = self.exchange(wire_json(request) + b"\n", MAX_SNAPSHOT)
        if not isinstance(page.get("events"), list):
            raise ValueError("History unavailable")
        return page

    def send(self, message, generation):
        validate_message(message, multiline=self.multiline)
        self.submit({"type": "send", "text": message, "generation": generation})

    def control(self, action, token, generation, message=None):
        request = {"type": action, "token": token, "generation": generation}
        if action in ("edit", "steer"):
            validate_message(message, multiline=self.multiline)
            request["text"] = message
        self.submit(request)

    def submit(self, request):
        data = self.exchange(json.dumps(request).encode() + b"\n", 1024)
        if data.get("unconfirmed") is True:
            raise RuntimeError("Codex delivery is unconfirmed")
        if data.get("accepted") is not True:
            raise ValueError("Codex did not accept this message")

    def decide(self, approval_id, decision):
        raise ValueError("Answer in the terminal")


def input_enabled(path):
    if path is None:
        return False
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        with os.fdopen(os.open(path, flags), "rb") as switch:
            info = os.fstat(switch.fileno())
            return (stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                    and stat.S_IMODE(info.st_mode) == 0o600 and switch.read(9) == b"enabled\n")
    except OSError:
        return False


class SnapshotRequest(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(1)
        try:
            caller = peer_uid(self.request)
            if caller not in {0, self.server.caller_uid}:
                return
            with self.request.makefile("rb") as stream:
                request = stream.readline(MAX_JSON + 1 if caller == self.server.caller_uid else len(HEALTH_REQUEST) + 1)
            if request == HEALTH_REQUEST:
                data = self.health_state()
            elif caller != self.server.caller_uid:
                return
            elif request == REQUEST:
                state = self.snapshot_state()
                data = {key: state[key] for key in ("events", "status", "generation")}
                if "earlier" in state:
                    data["earlier"] = state["earlier"]
                if "turn_started_at" in state:
                    data["turn_started_at"] = state["turn_started_at"]
                data["send"] = state["send"] is True and input_enabled(self.server.enable_file)
                if data["send"] and "controls" in state:
                    data["controls"] = state["controls"]
            elif len(request) <= MAX_JSON and request.endswith(b"\n"):
                payload = json.loads(request)
                if isinstance(payload, dict) and payload.get("type") == "history" and set(payload) == {"type", "generation", "before"}:
                    data = self.server.adapter.earlier_page(payload["generation"], payload["before"])
                else:
                    data = self.submit(payload)
            else:
                return
            raw = snapshot_bytes(data, MAX_SNAPSHOT) if request == REQUEST else wire_json(data) + b"\n"
            self.request.sendall(raw)
        except (OSError, RuntimeError, ValueError, RecursionError):
            return

    def health_state(self):
        available = self.server.adapter.health_available()
        if not available:
            self.count_snapshot_error()
        return {"up": True, "codex_available": available,
                "last_event_time": getattr(self.server, "last_event_time", None),
                "error_count": getattr(self.server, "snapshot_errors", 0)}

    def snapshot_state(self):
        try:
            state = self.server.adapter.snapshot()
            if state["status"] == "Codex unavailable":
                self.count_snapshot_error()
            times = (event.get("timestamp") for event in state["events"])
            latest = max((stamp for stamp in times if type(stamp) is int and stamp > 0), default=0)
            previous = getattr(self.server, "last_event_time", 0) or 0
            self.server.last_event_time = max(previous, latest) or None
            return state
        except (OSError, RuntimeError, ValueError, RecursionError):
            self.count_snapshot_error()
            raise

    def count_snapshot_error(self):
        self.server.snapshot_errors = getattr(self.server, "snapshot_errors", 0) + 1

    def submit(self, request):
        if not isinstance(request, dict) or not input_enabled(self.server.enable_file):
            return {"accepted": False}
        action, generation = request.get("type"), request.get("generation")
        if not isinstance(generation, str) or not re.fullmatch(r"[a-f0-9]{32}", generation):
            return {"accepted": False}
        try:
            if action == "send" and set(request) == {"type", "text", "generation"}:
                validate_message(request["text"], multiline=True)
                self.server.adapter.send(request["text"], generation)
            elif action in ("stop", "run", "delete", "edit", "steer"):
                keys = {"type", "token", "generation"}
                token = request.get("token")
                if action in ("edit", "steer"):
                    keys.add("text")
                if set(request) != keys or not isinstance(token, str) or not re.fullmatch(r"[a-f0-9]{32}", token):
                    return {"accepted": False}
                if action in ("edit", "steer"):
                    validate_message(request["text"], multiline=True)
                    self.server.adapter.control(action, token, generation, request["text"])
                else:
                    self.server.adapter.control(action, token, generation)
            else:
                return {"accepted": False}
        except (ValueError, CodexRejected):
            return {"accepted": False}
        except RuntimeError:
            return {"accepted": False, "unconfirmed": True}
        return {"accepted": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    args = parser.parse_args()
    config = json.loads(args.config.read_text(encoding="utf-8"))
    endpoint = Path(config["read_socket"])
    caller = config["caller_uid"]
    check_endpoint(endpoint, caller)
    if os.geteuid() == 0:
        parser.error("Run the bridge under the registered Codex owner")
    enable_file = config.get("send_enable_file")
    if enable_file is not None and not Path(enable_file).is_absolute():
        parser.error("Configure an absolute owner switch path")
    adapter = HealthCodexAdapter(config["app_socket"], config["thread"], allow_send=enable_file is not None, allow_controls=enable_file is not None)
    with socketserver.UnixStreamServer(str(endpoint), SnapshotRequest) as server:
        server.caller_uid = caller
        server.enable_file = enable_file
        server.adapter = adapter
        try:
            endpoint.chmod(0o660)
            server.serve_forever()
        finally:
            adapter.close()
            endpoint.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
