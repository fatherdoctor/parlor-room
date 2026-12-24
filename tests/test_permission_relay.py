import contextlib
import json
import os
import secrets
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import claude_terminal, gemini_terminal, permission_relay, transcript
from parlor_room.local_socket import unix_server


CONTEXT = "Run a synthetic command in the current folder?"
CHOICES = [{"id": "once", "label": "Allow once", "scope": "This command"},
           {"id": "deny", "label": "Deny"}]


class PermissionRelayTest(unittest.TestCase):
    def server(self, stack, path, handler, **settings):
        server = stack.enter_context(unix_server(path, handler))
        for key, value in settings.items():
            setattr(server, key, value)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        stack.callback(thread.join)
        stack.callback(server.shutdown)

    def connect(self, stack, path):
        sock = stack.enter_context(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM))
        sock.settimeout(4)
        sock.connect(str(path))
        return sock, stack.enter_context(sock.makefile("rb"))

    @staticmethod
    def write(sock, message):
        sock.sendall(json.dumps(message).encode() + b"\n")

    @staticmethod
    def read(stream):
        line = stream.readline()
        return json.loads(line) if line else None

    @staticmethod
    def fake_gate():
        gate = SimpleNamespace(uid=1001, caller_uid=1002, owner_pid=os.getpid(), owner_ticks=10,
                               generation="generation", write=True, lock=contextlib.nullcontext)
        gate.owner_current = lambda: True
        gate.enabled = lambda: gate.write
        gate.status = lambda: {"generation": gate.generation, "available": True}
        return gate

    def test_only_the_pinned_process_attaches_and_only_once(self):
        gate = self.fake_gate()
        relay = permission_relay.PermissionRelay(gate)
        first, second = socket.socketpair()
        with first, second:
            for label, pid, uid, caller, current in (
                    ("another process", gate.owner_pid + 1, 1001, 1002, True),
                    ("the server account", gate.owner_pid, 1002, 1002, True),
                    ("one account for both", gate.owner_pid, 1001, 1001, True),
                    ("root server account", gate.owner_pid, 1001, 0, True),
                    ("the owner is gone", gate.owner_pid, 1001, 1002, False)):
                with self.subTest(label):
                    gate.caller_uid, gate.owner_current = caller, lambda current=current: current
                    self.assertFalse(relay.attach(first, pid, uid))
            gate.owner_current = lambda: True
            self.assertTrue(relay.attach(first, gate.owner_pid, gate.uid))
            self.assertFalse(relay.attach(second, gate.owner_pid, gate.uid))
            relay.close()
            self.assertFalse(relay.attach(second, gate.owner_pid, gate.uid))

    def test_count_and_lifetime_are_bounded(self):
        gate = self.fake_gate()
        relay = permission_relay.PermissionRelay(gate)
        ours, theirs = socket.socketpair()
        with ours, theirs, theirs.makefile("rb") as stream:
            theirs.settimeout(4)
            self.assertTrue(relay.attach(ours, gate.owner_pid, gate.uid))
            replies = []
            for number in range(permission_relay.MAX_ENTRIES + 1):
                self.assertTrue(relay.producer_message(ours, {"type": "open", "provider_request": str(number),
                                                              "context": CONTEXT, "choices": CHOICES}))
                replies.append(self.read(stream))
            self.assertEqual([reply["state"] for reply in replies],
                             ["live"] * permission_relay.MAX_ENTRIES + ["unavailable"])
            listed = relay.request({"type": "permission_list"}, gate.caller_uid)["entries"]
            self.assertEqual([entry["id"] for entry in listed], [reply["permission_id"] for reply in replies[:-1]])
            later = permission_relay.time.monotonic() + permission_relay.LIFETIME
            with patch.object(permission_relay, "time", SimpleNamespace(monotonic=lambda: later)):
                self.assertEqual(relay.request({"type": "permission_list"}, gate.caller_uid)["entries"], [])

    def attached(self, stack, relay):
        """A producer on a stream of its own, with one opening: the relay's end, the producer's reader, the ID."""
        ours, theirs = map(stack.enter_context, socket.socketpair())
        theirs.settimeout(4)
        stream = stack.enter_context(theirs.makefile("rb"))
        self.assertTrue(relay.attach(ours, relay.gate.owner_pid, relay.gate.uid))
        self.assertTrue(relay.producer_message(ours, {"type": "open", "provider_request": "native",
                                                      "context": CONTEXT, "choices": CHOICES}))
        # The first line on a new stream is this reply: no earlier answer was sent again.
        reply = self.read(stream)
        self.assertEqual(reply.get("state"), "live")
        return ours, stream, reply["permission_id"]

    def test_an_answer_tells_only_what_the_provider_confirmed(self):
        # What happens to the opening, whether its answer is on its way then, the state of that answer, and the
        # state of a later answer to the same ID.
        for event, in_flight, first, later in (
                ("lifetime ends", True, "applied", "gone"),
                ("switch goes off", True, "applied", "gone"),
                ("disconnect", True, "uncertain", "uncertain"),
                ("lifetime ends", False, None, "unavailable"),
                ("switch goes off", False, None, "unavailable"),
                ("disconnect", False, None, "unavailable")):
            with self.subTest(event, in_flight=in_flight), contextlib.ExitStack() as stack:
                gate = self.fake_gate()
                relay = permission_relay.PermissionRelay(gate)
                ours, stream, permission_id = self.attached(stack, relay)
                answer = {"type": "permission_answer", "permission_id": permission_id, "choice_id": "once",
                          "owner_generation": gate.generation}
                states = []

                def decide(relay=relay, answer=answer, uid=gate.caller_uid, states=states):
                    states.append(relay.request(answer, uid)["state"])

                thread = threading.Thread(target=decide)
                if in_flight:
                    thread.start()
                    stack.callback(thread.join)
                    self.assertEqual(self.read(stream)["type"], "resolve")
                if event == "disconnect":
                    relay.detach(ours)
                elif event == "lifetime ends":
                    end = permission_relay.time.monotonic() + permission_relay.LIFETIME
                    with patch.object(permission_relay, "time", SimpleNamespace(monotonic=lambda end=end: end)):
                        relay.refresh()
                else:
                    gate.write = False
                    relay.refresh()
                if in_flight:
                    if event != "disconnect":
                        self.assertTrue(relay.producer_message(ours, {
                            "type": "receipt", "permission_id": permission_id, "choice_id": "once",
                            "state": "applied"}))
                    thread.join()
                    self.assertEqual(states, [first])
                gate.write = True
                if event == "disconnect":
                    self.attached(stack, relay)
                self.assertEqual(relay.request(answer, gate.caller_uid)["state"], later)

    def test_the_capability_keeps_the_gemini_status_within_its_bound(self):
        with contextlib.ExitStack() as stack:
            root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
            gate = self.fake_gate()
            status = {**gate.status(), "context": {"model": ""}}
            free = gemini_terminal.MAX_REPLY - 2 - len(json.dumps({"id": "0" * 32, **status}))
            status["context"]["model"] = "x" * free
            gate.status = lambda: dict(status)
            relay = permission_relay.PermissionRelay(gate)
            self.server(stack, root / "gate", gemini_terminal.GeminiHandler, gate=gate, permission_relay=relay)
            stack.enter_context(patch.object(gemini_terminal, "peer_uid", return_value=gate.caller_uid))
            ours, _ = map(stack.enter_context, socket.socketpair())
            for attached in (False, True):
                with self.subTest(attached=attached):
                    if attached:
                        self.assertTrue(relay.attach(ours, gate.owner_pid, gate.uid))
                    sock, stream = self.connect(stack, root / "gate")
                    self.write(sock, {"id": secrets.token_hex(16), "type": "status"})
                    line = stream.readline()
                    self.assertLessEqual(len(line), gemini_terminal.MAX_REPLY)
                    reply = json.loads(line)
                    self.assertEqual(("permission_relay" in reply, "context" in reply), (attached, not attached))

    def test_gate_and_producer_lifetimes(self):
        cases = {
            "live": "applied", "terminal-first": "gone", "duplicate": "gone",
            "unoffered": "unavailable", "wrong-generation": "unavailable",
            "peer": None, "write-off": "unavailable", "disconnect": "uncertain",
            "unknown-receipt": "uncertain", "changed-context": "gone",
            "generation-change": "unavailable", "reconnect": "unavailable",
            "incomplete-update": "gone", "oversized-update": "gone",
            "cancel-in-flight": "gone", "shutdown": "uncertain",
            "update-in-flight": "applied", "same-account": "unavailable",
            "full-list": None,
        }
        for handler in (claude_terminal.ClaudeHandler, gemini_terminal.GeminiHandler):
            for case, expected in cases.items():
                with self.subTest(handler=handler.__name__, case=case), contextlib.ExitStack() as stack:
                    self.exercise(stack, handler, case, expected)

    def exercise(self, stack, handler, case, expected):
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        gate = self.fake_gate()
        relay = permission_relay.PermissionRelay(gate)
        self.server(stack, root / "gate", handler, gate=gate, permission_relay=relay)
        self.server(stack, root / "producer", permission_relay.ProducerHandler, relay=relay)
        stack.callback(relay.close)
        stack.enter_context(patch.object(permission_relay, "peer_identity", return_value=(gate.owner_pid, gate.uid)))

        def caller(*_):
            return gate.caller_uid

        gate_peer = stack.enter_context(patch.object(claude_terminal, "peer_identity",
                                                     side_effect=lambda sock: (0, caller(sock))))
        gemini_peer = stack.enter_context(patch.object(gemini_terminal, "peer_uid", side_effect=caller))

        def ask(kind, **fields):
            with contextlib.ExitStack() as connection:
                sock, stream = self.connect(connection, root / "gate")
                try:
                    self.write(sock, {"id": secrets.token_hex(16), "type": kind, **fields})
                    return self.read(stream)
                except (BrokenPipeError, ConnectionResetError):
                    if case != "peer":
                        raise
                    return None

        self.assertEqual(set(ask("status")), {"id", "generation", "available"})
        producer, stream = self.connect(stack, root / "producer")
        opening = {"type": "open", "provider_request": "native", "context": CONTEXT, "choices": CHOICES}
        self.write(producer, opening)
        permission_id = self.read(stream)["permission_id"]
        self.assertTrue(ask("status")["permission_relay"])
        listing = ask("permission_list")
        self.assertEqual(listing["owner_generation"], gate.generation)
        self.assertEqual(listing["entries"], [{"id": permission_id, "context": CONTEXT, "choices": CHOICES}])
        answer = {"permission_id": permission_id, "choice_id": "once", "owner_generation": gate.generation}

        if case == "full-list":
            self.write(producer, {"type": "close", "permission_id": permission_id})
            entry = {"id": permission_id, "context": "", "choices": CHOICES}
            context = "x" * (permission_relay.MAX_ENTRY - len(permission_relay.encoded(entry)))
            entries = []
            for number in range(4):
                self.write(producer, {**opening, "provider_request": str(number), "context": context})
                entries.append({**entry, "context": context, "id": self.read(stream)["permission_id"]})
            client = transcript.TranscriptAdapter(root / "transcript", str(root / "gate"), input_uid=gate.uid)
            with patch.object(transcript, "peer_uid", return_value=gate.uid):
                listing = client.exchange({"type": "permission_list"}, timeout=4)
            self.assertEqual(listing["entries"], entries)
            return

        if case == "terminal-first":
            self.write(producer, {"type": "close", "permission_id": permission_id})
            # The next producer reply proves the earlier close has been processed.
            self.write(producer, opening)
            self.assertNotEqual(self.read(stream)["permission_id"], permission_id)
        elif case in ("changed-context", "incomplete-update", "oversized-update"):
            update = {**opening, "type": "update", "permission_id": permission_id, "context": "Changed question"}
            if case == "incomplete-update":
                update["choices"] = []
            elif case == "oversized-update":
                update["context"] = "x" * permission_relay.MAX_ENTRY
            self.write(producer, update)
            result = self.read(stream)
            if case == "changed-context":
                self.assertNotEqual(result["permission_id"], permission_id)
            else:
                self.assertEqual(result["state"], "unavailable")
                self.assertEqual(ask("permission_list")["entries"], [])
        elif case == "reconnect":
            producer.shutdown(socket.SHUT_WR)
            self.assertIsNone(self.read(stream))
            producer, stream = self.connect(stack, root / "producer")
            self.write(producer, opening)
            self.assertNotEqual(self.read(stream)["permission_id"], permission_id)
        elif case == "unoffered":
            answer["choice_id"] = "unknown"
        elif case == "wrong-generation":
            answer["owner_generation"] = "stale"
        elif case == "peer":
            gate_peer.side_effect = None
            gate_peer.return_value = (gate.owner_pid, gate.uid)
            gemini_peer.side_effect = None
            gemini_peer.return_value = gate.uid
            self.assertIsNone(ask("permission_list"))
        elif case == "write-off":
            gate.write = False
            self.assertEqual(ask("permission_list")["state"], "unavailable")
            gate.write = True
            self.assertEqual(ask("permission_list")["entries"], [])
            gate.write = False
        elif case == "generation-change":
            gate.generation = "new-generation"
        elif case == "same-account":
            gate.caller_uid = gate.uid

        if case in ("live", "duplicate", "disconnect", "unknown-receipt", "cancel-in-flight", "shutdown",
                    "update-in-flight"):
            sock, browser = self.connect(stack, root / "gate")
            self.write(sock, {"id": secrets.token_hex(16), "type": "permission_answer", **answer})
            decision = self.read(stream)
            self.assertEqual(decision, {"type": "resolve", "permission_id": permission_id,
                                        "provider_request": "native", "choice_id": "once"})
            if case == "duplicate":
                other, duplicate = self.connect(stack, root / "gate")
                self.write(other, {"id": secrets.token_hex(16), "type": "permission_answer", **answer})
                if handler is claude_terminal.ClaudeHandler:
                    self.assertEqual(self.read(duplicate)["state"], "unavailable")
            if case == "disconnect":
                producer.shutdown(socket.SHUT_RDWR)
            elif case == "shutdown":
                relay.close()
            elif case == "cancel-in-flight":
                self.write(producer, {"type": "close", "permission_id": permission_id})
            else:
                if case == "update-in-flight":
                    self.write(producer, {**opening, "type": "update", "permission_id": permission_id,
                                          "context": "Changed question"})
                    self.assertEqual(self.read(stream)["state"], "unavailable")
                    self.write(producer, opening)
                    self.assertEqual(self.read(stream)["state"], "unavailable")
                receipt = "unknown" if case == "unknown-receipt" else "applied"
                self.write(producer, {"type": "receipt", "permission_id": permission_id,
                                      "choice_id": "once", "state": receipt})
            first = self.read(browser)["state"]
            if case == "update-in-flight":
                self.assertEqual(ask("permission_answer", **answer)["state"], "gone")
                self.write(producer, opening)
                reopened = self.read(stream)
                self.assertEqual(reopened["state"], "live")
                self.assertNotEqual(reopened["permission_id"], permission_id)
                self.write(producer, {"type": "close", "permission_id": reopened["permission_id"]})
                self.write(producer, {**opening, "choices": []})
                self.assertEqual(self.read(stream)["state"], "unavailable")
            if case != "duplicate":
                self.assertEqual(first, expected)
                self.assertFalse(ask("permission_list").get("entries"))
                return
            self.assertEqual(first, "applied")
            if handler is gemini_terminal.GeminiHandler:
                self.assertEqual(self.read(duplicate)["state"], "gone")
        result = ask("permission_answer", **answer)
        self.assertEqual(result and result["state"], expected)
