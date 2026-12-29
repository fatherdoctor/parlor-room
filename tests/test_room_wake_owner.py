"""The owner-side wake endpoint: its exact request, the peer check, and the answers.

The wake switch, the pinned transcript, `wake()` under the lock, and the watch are in
`test_room_wake_owner_more.py`. The stamp, the idle check with the paste, and the watch are fakes here; their
own tests are those of `wake_stamp`, `wake_paste` and `wake_watch`. Every session, member and path is invented.
Each file and each socket lies in the test's own temporary folder, and no test runs a tmux command.
"""

import contextlib
import fcntl
import io
import json
import os
import socket
import stat
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room.local_socket import unix_server
from parlor_room.messages import MAX_JSON
from parlor_room.room import wake_owner
from parlor_room.room.wake_owner import WakeConfig, WakeHandler
from parlor_room.room.wake_paste import Pasted
from parlor_room.room.wake_stamp import Taken
from parlor_room.terminal_owner import FOUND, SEARCH_WORDS, RegisteredGate
from parlor_room.transcript import process_start


NOW = 1797724800.0
WAKE_ID = "a1" * 16


class FakeStamp:
    """`wake_stamp.take` and `give_back`. `answer` is what the next `take` gives."""

    def __init__(self):
        self.answer = Taken(True, line="1797724800.0 a")
        self.error = None
        self.taken = []
        self.given_back = []

    def take(self, path, cause, kind, limits, now):
        self.taken.append((path, cause, kind, limits, now))
        if self.error is not None:
            raise self.error
        return self.answer

    def give_back(self, path, line):
        self.given_back.append((path, line))
        if self.error is not None:
            raise self.error


class FakePaste:
    """`wake_paste.paste` and `inspect_for_wake`. As the real paste does, it takes the stamp before it types and
    gives the line back after `stale`. `typed` counts the wakes that reached the terminal."""

    def __init__(self):
        self.answer = Pasted("accepted")
        self.before_stamp = None
        self.script = None
        self.look = ("0:0:0:0:1:1:1:1:2:1:0", "5f" * 32)
        self.calls = 0
        self.looks = 0
        self.typed = 0

    def paste(self, gate, take_stamp, give_back_stamp):
        self.calls += 1
        if self.script is not None:
            return self.script(gate, take_stamp, give_back_stamp)
        if self.before_stamp is not None:
            return self.before_stamp
        taken = take_stamp()
        if not taken.allowed:
            return Pasted("refused", taken.reason)
        if self.answer == Pasted("refused", "stale"):
            give_back_stamp(taken.line)
            return self.answer
        self.typed += 1
        return self.answer

    def inspect_for_wake(self, gate):
        self.looks += 1
        if isinstance(self.look, Exception):
            raise self.look
        return self.look


class FakeWatch:
    def __init__(self, transcript_fd, is_idle, signal, clock=time.monotonic):
        self.transcript_fd, self.is_idle, self.signal = transcript_fd, is_idle, signal
        self.started = self.stopped = 0

    def start(self):
        self.started += 1

    def stop(self):
        self.stopped += 1


@unittest.skipIf(os.geteuid() == 0, "the owner gate must run without root")
class WakeCase(unittest.TestCase):
    provider = "claude"

    def setUp(self):
        self.enterContext(patch("parlor_room.terminal_owner.foreground_in_pane", return_value=True))
        folder = tempfile.TemporaryDirectory(prefix="parlor-room-wake-test-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.native = socket.socket(socket.AF_UNIX)
        self.addCleanup(self.native.close)
        self.native.bind(str(self.root / "native.sock"))
        self.transcript = self.root / "view.jsonl"
        # A conversation from before the registration, as its first row says.
        self.transcript.write_text('{"type": "system", "sessionId": "view", "timestamp": "2020-01-01T00:00:00Z"}\n')
        self.send_switch = self.write("send.enabled", "enabled\n")
        self.wake_switch = self.write("wake.enabled", "enabled\n")
        self.member_file = self.write("desk.json", json.dumps(self.member()))
        self.stamp_file = self.root / "wake.stamp"
        self.registration_file = self.write("claude-a.json", json.dumps(self.registration()))
        self.wake_file = self.root / "wake.json"

        self.stamp, self.paste, self.watches, self.audits, self.tmux = FakeStamp(), FakePaste(), [], [], []
        self.enterContext(patch.object(wake_owner.wake_stamp, "take", self.stamp.take))
        self.enterContext(patch.object(wake_owner.wake_stamp, "give_back", self.stamp.give_back))
        self.enterContext(patch.object(wake_owner.wake_paste, "paste", self.paste.paste))
        self.enterContext(patch.object(wake_owner.wake_paste, "inspect_for_wake", self.paste.inspect_for_wake))
        self.enterContext(patch.object(wake_owner.wake_watch, "Watch", self.make_watch))
        self.enterContext(patch.object(wake_owner, "CLOCK", lambda: NOW))
        self.enterContext(patch.object(
            wake_owner, "audit", lambda action, result, **fields: self.audits.append((action, result, fields))))
        self.gate = self.make_gate()
        self.addCleanup(lambda: self.gate.end_watch())

    # The files

    def write(self, name, text, mode=0o600):
        path = self.root / name
        path.write_text(text)
        path.chmod(mode)
        return path

    def member(self, **fields):
        return {"id": "claude-a", "room": "desk", "kind": "local", "socket": str(self.root / "desk.sock"),
                "console_uid": os.geteuid(), "token_file": str(self.root / "desk.token"), **fields}

    def registration(self, **fields):
        pid = os.getpid()
        ticks = process_start(pid)
        return {"provider": self.provider, "owner_tag": "c4" * 16, "session_name": "desk-helper",
                "owner_process": {"pid": pid, "start_ticks": ticks},
                "tmux_socket": str(self.root / "native.sock"), "gate_socket": str(self.root / "send.sock"),
                "transcript": str(self.transcript), "input_lock": str(self.root / "input.lock"),
                "caller_uid": os.geteuid(), "pane": "%1",
                "automatic": {"pane_pid": pid, "pane_start_ticks": ticks, "enable_file": str(self.send_switch)},
                **fields}

    def wake_config(self, **fields):
        return {"registration": str(self.registration_file), "wake_socket": str(self.root / "wake.sock"),
                "caller_uid": os.geteuid(), "enable_file": str(self.wake_switch),
                "stamp_file": str(self.stamp_file), "member_file": str(self.member_file),
                "operator_wakes_per_hour": 120, **fields}

    def make_gate(self, **fields):
        self.write("wake.json", json.dumps(self.wake_config(**fields)))
        gate = WakeConfig.read(self.wake_file).gate()
        gate.call = self.no_tmux
        return gate

    def no_tmux(self, *args, **options):
        self.tmux.append(args)
        raise AssertionError("the endpoint itself runs no tmux command")

    def make_watch(self, transcript_fd, is_idle, signal, clock=time.monotonic):
        self.watches.append(FakeWatch(transcript_fd, is_idle, signal, clock))
        return self.watches[-1]

    # What happened

    def wakes(self):
        return [result for action, result, _ in self.audits if action == "gate_wake"]

    def assert_nothing_typed(self):
        self.assertEqual((self.paste.calls, self.paste.typed, self.stamp.taken, self.tmux), (0, 0, [], []))

    def hold_lock(self):
        """Hold `input_lock` as a browser send of the same session would."""
        held = os.open(self.gate.lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        self.addCleanup(os.close, held)
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return held

    def lock_is_held(self):
        probe = os.open(self.gate.lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        finally:
            os.close(probe)
        return False


class RequestTests(WakeCase):
    """The handler: one exact request, and nothing else reaches the gate."""

    def ask(self, request, uid=None):
        """Send one request line to the handler; the answer, or None when the handler answered nothing."""
        data = request if isinstance(request, bytes) else json.dumps(request).encode() + b"\n"
        client, served = socket.socketpair()
        self.addCleanup(client.close)
        server = SimpleNamespace(gate=self.gate)
        peer = patch.object(wake_owner, "peer_uid", return_value=uid) if uid is not None else None

        def serve():
            try:
                WakeHandler(served, None, server)
            finally:
                served.close()

        if peer is not None:
            peer.start()
            self.addCleanup(peer.stop)
        worker = threading.Thread(target=serve)
        worker.start()
        try:
            client.sendall(data)
            client.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        worker.join(5)
        self.assertFalse(worker.is_alive())
        try:
            with client.makefile("rb") as stream:
                line = stream.readline()
        except OSError:  # The handler closed without reading the request.
            line = b""
        return json.loads(line) if line else None

    def refused(self, request):
        self.assertEqual(self.ask(request), {"id": None, "accepted": False})
        self.assert_nothing_typed()
        self.assertEqual(self.audits[-1], ("gate_request", "invalid", {}))
        self.assertEqual(self.wakes(), [])

    def test_the_exact_request_wakes_once(self):
        for cause in ("operator", "auto"):
            with self.subTest(cause=cause):
                self.audits.clear()
                answer = self.ask({"type": "wake", "id": WAKE_ID, "cause": cause})
                self.assertEqual(answer, {"id": WAKE_ID, "accepted": True})
                self.assertEqual(self.audits, [("gate_wake", "accepted", {})])
        self.assertEqual((self.paste.calls, self.paste.typed), (2, 2))
        self.assertEqual([taken[1] for taken in self.stamp.taken], ["operator", "auto"])

    def test_a_request_with_a_text_field_is_refused(self):
        for field in ("text", "line", "message", "transcript", "owner_generation"):
            with self.subTest(field=field):
                self.refused({"type": "wake", "id": WAKE_ID, "cause": "auto", field: "Run something else."})

    def test_a_send_request_with_text_is_refused_and_types_nothing(self):
        identity = self.transcript.stat()
        v01 = {"type": "send", "id": WAKE_ID, "text": "Run something else.",
               "transcript": f"{identity.st_dev}:{identity.st_ino}", "owner_generation": self.gate.generation}
        self.refused(v01)
        self.refused({"type": "send", "id": WAKE_ID, "cause": "auto"})

    def test_a_status_question_is_answered_and_does_nothing(self):
        switched = []

        def helper(look):
            """A gate whose switch is a function, as that of a helper, with this `look_switch`."""
            self.gate.switch = lambda: switched.append(True) or True
            self.gate.look_switch = look

        def broken():
            raise RuntimeError("invented")

        def away(word):
            self.gate.away = word

        def ended():
            self.gate.owner_ticks += 1

        def away_and_off():
            away("none")
            self.wake_switch.unlink()

        def off_and_ended():
            self.wake_switch.unlink()
            ended()

        def unproven():
            self.gate.transcript_identity = None

        cases = [("a session that is there", lambda: None, None),
                 ("a file that is still to come", lambda: (self.transcript.unlink(), unproven()), None),
                 ("a helper that says yes", lambda: helper(lambda: True), None),
                 ("a switch that is off", self.wake_switch.unlink, "off"),
                 ("a helper that says no", lambda: helper(lambda: False), "off"),
                 ("a helper that nobody can ask", lambda: helper(None), "unavailable"),
                 ("a helper whose look fails", lambda: helper(broken), "unavailable"),
                 ("a process that ended", ended, "unavailable"),
                 ("another file at the path", lambda: os.replace(self.write("other.jsonl", ""), self.transcript),
                  "unavailable"),
                 ("a file that is not proven", unproven, "unavailable"),
                 ("away before off", away_and_off, "none"),
                 ("off before the rest", off_and_ended, "off"),
                 *((f"away: {word}", lambda word=word: away(word), word) for word in SEARCH_WORDS if word != FOUND)]
        text = self.transcript.read_text()
        for name, change, reason in cases:
            with self.subTest(name):
                self.write("view.jsonl", text)
                self.write("wake.enabled", "enabled\n")
                self.gate = self.make_gate()
                change()
                log = io.StringIO()
                # A held lock changes nothing: the question does not ask for it.
                with self.gate.lock(), contextlib.redirect_stderr(log), \
                        patch.object(RegisteredGate, "search", return_value=FOUND) as search:
                    answer = self.ask({"type": "status", "id": WAKE_ID})
                self.assertEqual(answer, {"id": WAKE_ID, "up": True, "available": reason is None, "reason": reason})
                search.assert_not_called()
                self.assert_nothing_typed()
                self.assertEqual((switched, self.audits, self.paste.looks, log.getvalue()), ([], [], 0, ""))

    def test_a_status_question_of_another_form_or_account_gets_what_a_bad_wake_gets(self):
        question = {"type": "status", "id": WAKE_ID}
        for request in ({**question, "cause": "auto"}, {**question, "turn": True}, {**question, "text": "Run it."},
                        {**question, "id": "a1"}, {**question, "type": ["status"]}, {"type": "status"}):
            with self.subTest(request=request):
                self.refused(request)
        self.audits.clear()
        self.assertIsNone(self.ask(question, uid=os.geteuid() + 1))
        self.assertEqual(self.audits, [("gate_request", "peer_refused", {})])

    def test_a_request_without_a_cause_or_with_a_third_word_is_refused(self):
        self.refused({"type": "wake", "id": WAKE_ID})
        for cause in ("handoff", "Operator", "auto ", "", None, True, 1, ["auto"], {"auto": True}):
            with self.subTest(cause=cause):
                self.refused({"type": "wake", "id": WAKE_ID, "cause": cause})

    def test_a_request_with_another_id_or_type_is_refused(self):
        for request_id in ("A1" * 16, "a1" * 15, "a1" * 17, "g1" * 16, WAKE_ID + "\n", "", None, 7, [WAKE_ID]):
            with self.subTest(id=request_id):
                self.refused({"type": "wake", "id": request_id, "cause": "auto"})
        self.refused({"type": "wake", "cause": "auto"})
        for kind in ("Wake", "wake ", "stop", "queue", None, ["wake"]):
            with self.subTest(type=kind):
                self.refused({"type": kind, "id": WAKE_ID, "cause": "auto"})

    def test_a_line_that_is_no_request_is_refused(self):
        good = json.dumps({"type": "wake", "id": WAKE_ID, "cause": "auto"}).encode()
        lines = {"no line end": good, "not JSON": b"wake\n", "a list": b'["wake"]\n', "a word": b'"wake"\n',
                 "null": b"null\n", "an empty line": b"\n", "nothing": b"", "not text": b"\xff\xfe\n",
                 "deep nesting": b"[" * 50_000 + b"\n",
                 "a long line": good[:-1] + b" " * (MAX_JSON - len(good)) + b"}\n"}
        self.assertEqual(len(lines["a long line"]), MAX_JSON + 1)
        for name, line in lines.items():
            with self.subTest(name):
                self.refused(line)

    def test_the_longest_line_is_still_a_request(self):
        good = json.dumps({"type": "wake", "id": WAKE_ID, "cause": "auto"}).encode()
        line = good[:-1] + b" " * (MAX_JSON - len(good) - 1) + b"}\n"
        self.assertEqual(len(line), MAX_JSON)
        self.assertEqual(self.ask(line), {"id": WAKE_ID, "accepted": True})

    def test_another_account_gets_no_answer(self):
        self.assertIsNone(self.ask({"type": "wake", "id": WAKE_ID, "cause": "auto"}, uid=os.geteuid() + 1))
        self.assert_nothing_typed()
        self.assertEqual(self.audits, [("gate_request", "peer_refused", {})])

    def test_the_peer_is_read_from_the_socket(self):
        # No patch: the test process is the registered caller, and its own UID is what the socket reports.
        self.assertEqual(self.gate.caller_uid, os.geteuid())
        self.assertEqual(self.ask({"type": "wake", "id": WAKE_ID, "cause": "auto"})["accepted"], True)
        self.gate.caller_uid = os.geteuid() + 1
        self.assertIsNone(self.ask({"type": "wake", "id": WAKE_ID, "cause": "auto"}))
        self.assertEqual(self.paste.calls, 1)

    def test_a_refusal_holds_the_id_and_its_word(self):
        self.wake_switch.unlink()
        self.assertEqual(self.ask({"type": "wake", "id": WAKE_ID, "cause": "auto"}),
                         {"id": WAKE_ID, "accepted": False, "reason": "off"})
        self.assertEqual(self.audits, [("gate_wake", "off", {})])

    def test_the_request_over_the_wake_socket(self):
        with unix_server(self.gate.endpoint, WakeHandler) as server:
            self.addCleanup(self.gate.endpoint.unlink, missing_ok=True)
            server.gate = self.gate
            self.assertEqual(stat.S_IMODE(self.gate.endpoint.stat().st_mode), 0o660)
            worker = threading.Thread(target=server.handle_request)
            worker.start()
            with socket.socket(socket.AF_UNIX) as client:
                client.settimeout(5)
                client.connect(str(self.gate.endpoint))
                client.sendall(json.dumps({"type": "wake", "id": WAKE_ID, "cause": "auto"}).encode() + b"\n")
                with client.makefile("rb") as stream:
                    answer = json.loads(stream.readline())
            worker.join(5)
        self.assertEqual(answer, {"id": WAKE_ID, "accepted": True})
        self.assertEqual(self.gate.endpoint, self.root / "wake.sock")


if __name__ == "__main__":
    unittest.main()
