"""The owner-side wake endpoint: its exact request, the peer check, the wake switch, the pinned transcript,
`wake()` under the lock, and the answers.

The stamp, the idle check with the paste, and the watch are fakes here; their own tests are those of
`wake_stamp`, `wake_paste` and `wake_watch`. Every session, member and path is invented. Each file and each
socket lies in the test's own temporary folder, and no test runs a tmux command.
"""

import fcntl
import inspect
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

from parlor_room.claude_terminal import ClaudeGate
from parlor_room.gemini_terminal import GeminiGate
from parlor_room.local_socket import unix_server
from parlor_room.messages import MAX_JSON, validate_message
from parlor_room.room import wake_owner
from parlor_room.room.wake_owner import (ClaudeWakeGate, GeminiWakeGate, WakeConfig, WakeGate, WakeHandler)
from parlor_room.room.wake_paste import WAKE_LINE, Pasted
from parlor_room.room.wake_stamp import Limits, Taken
from parlor_room.terminal_owner import RegisteredGate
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
        for part in (wake_owner.wake_stamp, wake_owner.wake_watch, wake_owner.wake_paste):
            self.enterContext(patch.object(part, "BUILT", True))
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

    def test_a_status_request_is_refused(self):
        self.refused({"type": "status", "id": WAKE_ID})
        self.refused({"type": "status", "id": WAKE_ID, "cause": "auto"})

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


class WakeTests(WakeCase):
    """`wake()`: the switch, the lock, the pinned transcript, the cause, and the word of each paste answer."""

    def test_send_is_refused_whoever_calls_it(self):
        identity = self.transcript.stat()
        request = {"type": "send", "text": "Run something else.",
                   "transcript": f"{identity.st_dev}:{identity.st_ino}", "owner_generation": self.gate.generation}
        self.assertIs(self.gate.send(request, os.geteuid()), False)
        self.assertIs(self.gate.send({**request, "text": WAKE_LINE}, os.geteuid()), False)
        self.assert_nothing_typed()
        # The text path of the gate classes is not on the wake gate under its own name either.
        self.assertEqual(list(inspect.signature(self.gate.paste).parameters), ["take_stamp", "give_back_stamp"])

    def test_no_enable_file_answers_off(self):
        self.wake_switch.unlink()
        self.assertEqual(self.gate.wake("auto"), {"accepted": False, "reason": "off"})
        self.assert_nothing_typed()
        self.assertEqual(self.watches, [])

    def test_a_wake_switch_that_is_not_the_owners_plain_file_answers_off(self):
        cases = {"another word": lambda: self.write("wake.enabled", "on\n"),
                 "no line end": lambda: self.write("wake.enabled", "enabled"),
                 "a wider mode": lambda: self.write("wake.enabled", "enabled\n", 0o640),
                 "a link to the send switch": lambda: (self.wake_switch.unlink(),
                                                       self.wake_switch.symlink_to(self.send_switch))}
        for name, change in cases.items():
            with self.subTest(name):
                change()
                self.assertEqual(self.gate.wake("auto"), {"accepted": False, "reason": "off"})
        self.assert_nothing_typed()

    def test_the_send_switch_does_not_turn_wakes_on(self):
        self.wake_switch.unlink()
        # The session's send gate, from the same registration, is enabled.
        send_gate = ClaudeGate(self.registration())
        self.assertIs(send_gate.enabled(), True)
        self.assertIs(self.gate.enabled(), False)
        self.assertEqual(self.gate.wake("operator"), {"accepted": False, "reason": "off"})
        self.assert_nothing_typed()

    def test_the_wake_switch_alone_turns_wakes_on(self):
        self.send_switch.unlink()
        self.assertEqual(self.gate.wake("auto"), {"accepted": True})

    def test_the_stamp_is_asked_for_a_live_member_with_the_owners_number(self):
        self.gate = self.make_gate(operator_wakes_per_hour=40)
        self.assertEqual(self.gate.wake("operator"), {"accepted": True})
        self.assertEqual(self.stamp.taken, [(str(self.stamp_file), "operator", "live",
                                             Limits(operator_per_hour=40), NOW)])

    def test_the_default_number_of_operator_wakes(self):
        config = self.wake_config()
        del config["operator_wakes_per_hour"]
        self.assertEqual(WakeConfig(config).limits, Limits(operator_per_hour=120))

    def test_operator_is_honored_only_with_a_member_file_that_pins_local(self):
        other = self.root / "other.json"

        def pinned(kind):
            return lambda: self.write("desk.json", json.dumps(self.member(kind=kind)))

        def linked():
            self.write("other.json", json.dumps(self.member()))
            self.member_file.unlink()
            self.member_file.symlink_to(other)

        cases = {"local": (pinned("local"), "operator"), "shared": (pinned("shared"), "auto"),
                 "another word": (pinned("Local"), "auto"), "no kind": (pinned(None), "auto"),
                 "a list": (lambda: self.write("desk.json", '["local"]'), "auto"),
                 "not JSON": (lambda: self.write("desk.json", '{"kind": "local"'), "auto"),
                 "a wider mode": (lambda: self.write("desk.json", json.dumps(self.member()), 0o644), "auto"),
                 "a link": (linked, "auto"), "no file": (self.member_file.unlink, "auto")}
        for name, (change, counted) in cases.items():
            with self.subTest(name):
                self.stamp.taken.clear()
                change()
                self.assertEqual(self.gate.wake("operator"), {"accepted": True})
                self.assertEqual([taken[1] for taken in self.stamp.taken], [counted])

    def test_operator_counts_as_auto_without_a_member_file(self):
        self.gate = self.make_gate(member_file=None)
        self.assertEqual(self.gate.wake("operator"), {"accepted": True})
        self.assertEqual([taken[1] for taken in self.stamp.taken], ["auto"])

    def test_auto_is_never_raised_to_operator(self):
        for cause in ("auto", "handoff", None):
            with self.subTest(cause=cause):
                self.stamp.taken.clear()
                self.gate.wake(cause)
                self.assertEqual([taken[1] for taken in self.stamp.taken], ["auto"])

    def test_each_answer_of_the_paste_maps_to_its_word(self):
        cases = {
            Pasted("accepted"): {"accepted": True},
            Pasted("refused", "off"): {"accepted": False, "reason": "off"},
            Pasted("refused", "busy"): {"accepted": False, "reason": "busy"},
            Pasted("refused", "stale"): {"accepted": False, "reason": "busy"},
            Pasted("refused", "draft"): {"accepted": False, "reason": "busy"},
            Pasted("refused", "dialog"): {"accepted": False, "reason": "busy"},
            Pasted("refused", "unknown"): {"accepted": False, "reason": "unknown"},
            Pasted("refused", "unavailable"): {"accepted": False, "reason": "unavailable"},
            # A clean "no" with a word that is not of the contract: the pane was not understood.
            Pasted("refused", "narrow"): {"accepted": False, "reason": "unknown"},
            Pasted("refused"): {"accepted": False, "reason": "unknown"},
            Pasted("unconfirmed"): {"accepted": False, "reason": "unconfirmed"},
            Pasted("unconfirmed", "unconfirmed"): {"accepted": False, "reason": "unconfirmed"},
        }
        for pasted, answer in cases.items():
            with self.subTest(pasted=pasted):
                self.audits.clear()
                self.paste.before_stamp = pasted
                self.assertEqual(self.gate.wake("auto"), answer)
                self.assertEqual(self.audits, [("gate_wake", answer.get("reason", "accepted"), {})])
        self.assertEqual(self.tmux, [])

    def test_an_unclear_outcome_answers_unconfirmed_and_is_not_repeated(self):
        cases = {"a word that is no result": Pasted("sent"), "a clean no after typing": Pasted("stale"),
                 "no answer": None, "true": True, "a bare word": "accepted",
                 "another shape": {"result": "accepted"}}
        for name, pasted in cases.items():
            with self.subTest(name):
                self.paste.calls = 0
                self.paste.before_stamp = None
                self.paste.script = lambda gate, take, give, pasted=pasted: pasted
                self.assertEqual(self.gate.wake("auto"), {"accepted": False, "reason": "unconfirmed"})
                self.assertEqual(self.paste.calls, 1)
        for error in (RuntimeError("invented"), TimeoutError("invented"), KeyError("invented"),
                      AssertionError("invented")):
            with self.subTest(error=type(error).__name__):
                self.paste.calls = 0

                def fail(gate, take, give, error=error):
                    take()
                    raise error

                self.paste.script = fail
                self.assertEqual(self.gate.wake("auto"), {"accepted": False, "reason": "unconfirmed"})
                self.assertEqual(self.paste.calls, 1)
                self.assertEqual(self.stamp.given_back, [])
        self.assertEqual(self.watches, [])

    def test_a_floor_of_the_stamp_answers_floor_with_its_wait(self):
        self.stamp.answer = Taken(False, "floor", 212.5)
        self.assertEqual(self.gate.wake("auto"), {"accepted": False, "reason": "floor", "retry_after": 212.5})
        self.assertEqual((self.paste.calls, self.paste.typed), (1, 0))
        self.assertEqual(self.audits, [("gate_wake", "floor", {})])

    def test_an_operator_wake_over_the_hourly_number_answers_floor(self):
        self.stamp.answer = Taken(False, "floor", 1740)
        self.assertEqual(self.gate.wake("operator"), {"accepted": False, "reason": "floor", "retry_after": 1740})
        self.assertEqual(self.stamp.taken[0][1], "operator")
        self.assertEqual(self.paste.typed, 0)

    def test_the_word_of_the_stamp_stands_over_the_word_of_the_paste(self):
        self.stamp.answer = Taken(False, "floor", 8.0)

        def other_word(gate, take, give):
            take()
            return Pasted("refused", "busy")

        self.paste.script = other_word
        self.assertEqual(self.gate.wake("auto"), {"accepted": False, "reason": "floor", "retry_after": 8.0})
        self.assertEqual(self.watches, [])

    def test_a_floor_without_a_usable_wait_gets_the_shortest_one(self):
        for wait in (None, -1, float("nan"), float("inf"), "12", True):
            with self.subTest(wait=wait):
                self.stamp.answer = Taken(False, "floor", wait)
                self.assertEqual(self.gate.wake("auto"),
                                 {"accepted": False, "reason": "floor", "retry_after": 10})

    def test_a_stamp_that_cannot_be_used_answers_unavailable(self):
        self.stamp.answer = Taken(False, "unavailable")
        self.assertEqual(self.gate.wake("auto"), {"accepted": False, "reason": "unavailable"})
        self.stamp.answer = Taken(False, "invented")
        self.assertEqual(self.gate.wake("auto"), {"accepted": False, "reason": "unavailable"})
        self.stamp.answer = None
        self.assertEqual(self.gate.wake("auto"), {"accepted": False, "reason": "unavailable"})
        self.stamp.answer = True
        self.assertEqual(self.gate.wake("auto"), {"accepted": False, "reason": "unavailable"})
        for error in (OSError("invented"), ValueError("invented"), RuntimeError("not built")):
            with self.subTest(error=type(error).__name__):
                self.stamp.error = error
                self.assertEqual(self.gate.wake("auto"), {"accepted": False, "reason": "unavailable"})
        self.assertEqual(self.paste.typed, 0)

    def test_a_stale_paste_gives_the_line_back_to_the_stamp_file(self):
        self.stamp.answer = Taken(True, line="1797724800.0 o")
        self.paste.answer = Pasted("refused", "stale")
        self.assertEqual(self.gate.wake("operator"), {"accepted": False, "reason": "busy"})
        self.assertEqual(self.stamp.given_back, [(str(self.stamp_file), "1797724800.0 o")])
        self.assertEqual(self.paste.typed, 0)

    def test_a_line_that_cannot_be_given_back_keeps_its_place(self):
        self.paste.answer = Pasted("refused", "stale")

        def fail(path, line):
            raise OSError("invented")

        with patch.object(wake_owner.wake_stamp, "give_back", fail):
            self.assertEqual(self.gate.wake("auto"), {"accepted": False, "reason": "busy"})
        self.assertEqual(self.audits, [("wake_stamp", "give_back_failed", {}), ("gate_wake", "busy", {})])

    def test_a_held_input_lock_answers_busy(self):
        self.hold_lock()
        self.assertEqual(self.gate.wake("auto"), {"accepted": False, "reason": "busy"})
        self.assert_nothing_typed()
        self.assertEqual(self.audits, [("gate_wake", "busy", {})])

    def test_a_lock_file_that_cannot_be_opened_answers_unavailable(self):
        self.gate.lock_path.symlink_to(self.root / "elsewhere.lock")
        self.assertEqual(self.gate.wake("auto"), {"accepted": False, "reason": "unavailable"})
        self.assert_nothing_typed()
        self.assertFalse((self.root / "elsewhere.lock").exists())

    def test_the_wake_holds_the_sessions_input_lock_while_it_pastes(self):
        self.assertEqual(self.gate.lock_path, Path(self.registration()["input_lock"]))
        seen = []

        def look(gate, take, give):
            seen.append(self.lock_is_held())
            # The paste may ask for the lock that `wake()` already holds: it gets a handle that releases nothing.
            with gate.lock():
                seen.append(self.lock_is_held())
            seen.append(self.lock_is_held())
            # Another thread, as the watch is, does not get it.
            other = []
            worker = threading.Thread(target=lambda: other.append(gate.idle_now()))
            worker.start()
            worker.join(5)
            seen.append(other)
            return Pasted("accepted")

        self.paste.script = look
        self.assertEqual(self.gate.wake("auto"), {"accepted": True})
        self.assertEqual(seen, [True, True, True, [False]])
        self.assertEqual(self.paste.looks, 0)
        self.assertIs(self.lock_is_held(), False)
        # After the wake the gate's own lock is a real one again.
        with self.gate.lock():
            self.assertIs(self.lock_is_held(), True)
        self.assertIs(self.lock_is_held(), False)

    def test_the_lock_is_free_again_after_a_paste_that_failed(self):
        def fail(gate, take, give):
            raise RuntimeError("invented")

        self.paste.script = fail
        self.assertEqual(self.gate.wake("auto"), {"accepted": False, "reason": "unconfirmed"})
        self.assertIs(self.lock_is_held(), False)
        self.assertIsNone(self.gate.holder)

    def test_the_transcript_is_pinned_at_the_start(self):
        info = self.transcript.stat()
        self.assertEqual(self.gate.transcript_identity, (info.st_dev, info.st_ino))

    def test_a_swapped_transcript_refuses_with_unavailable(self):
        swapped = self.write("other.jsonl", "")
        os.replace(swapped, self.transcript)
        self.assertEqual(self.gate.wake("auto"), {"accepted": False, "reason": "unavailable"})
        self.assert_nothing_typed()
        self.assertEqual(self.audits, [("gate_wake", "unavailable", {})])
        # It stays refused: the pin does not follow the path.
        self.assertEqual(self.gate.wake("operator"), {"accepted": False, "reason": "unavailable"})
        self.assert_nothing_typed()

    def test_a_transcript_that_is_no_plain_file_of_the_owner_refuses(self):
        kept = self.root / "kept.jsonl"

        def linked():
            os.replace(self.transcript, kept)
            self.transcript.symlink_to(kept)

        def folder():
            self.transcript.unlink()
            self.transcript.mkdir()

        for name, change in (("a link to the pinned file", linked), ("a folder", folder),
                             ("no file", self.transcript.rmdir)):
            with self.subTest(name):
                change()
                self.assertEqual(self.gate.wake("auto"), {"accepted": False, "reason": "unavailable"})
        self.assert_nothing_typed()

    def test_a_transcript_of_another_account_refuses(self):
        real = os.fstat

        def other_owner(fd):
            info = real(fd)
            if (info.st_dev, info.st_ino) != self.gate.transcript_identity:
                return info
            return os.stat_result((info.st_mode, info.st_ino, info.st_dev, info.st_nlink, info.st_uid + 1,
                                   info.st_gid, info.st_size, 0, 0, 0))

        with patch.object(wake_owner.os, "fstat", other_owner):
            self.assertEqual(self.gate.wake("auto"), {"accepted": False, "reason": "unavailable"})
        self.assert_nothing_typed()

    def test_the_endpoint_starts_without_a_transcript_only_for_a_first_message(self):
        # What may come where no file is has its tests in test_room_wake_first.py.
        self.transcript.unlink()
        self.assertIsNone(self.make_gate().transcript_identity)
        self.transcript.mkdir()
        with self.assertRaisesRegex(ValueError, "transcript"):
            self.make_gate()

    def test_the_pin_changes_only_when_the_session_is_found_again(self):
        first = self.gate.transcript_identity
        os.replace(self.write("other.jsonl", ""), self.transcript)
        info = self.transcript.stat()
        with patch.object(RegisteredGate, "rediscover", return_value=False):
            self.assertIs(self.gate.rediscover(), False)
        self.assertEqual(self.gate.transcript_identity, first)
        with patch.object(RegisteredGate, "rediscover", return_value=True):
            self.assertIs(self.gate.rediscover(), True)
        self.assertEqual(self.gate.transcript_identity, (info.st_dev, info.st_ino))
        self.assertEqual(self.gate.wake("auto"), {"accepted": True})

    def test_a_session_that_is_gone_answers_unavailable(self):
        with patch.object(self.gate, "owner_current", return_value=False), \
                patch.object(RegisteredGate, "rediscover", return_value=False) as search:
            self.assertEqual(self.gate.wake("auto"), {"accepted": False, "reason": "unavailable"})
        search.assert_called_once()
        self.assert_nothing_typed()

    def test_a_session_that_is_found_again_is_woken(self):
        with patch.object(self.gate, "owner_current", return_value=False), \
                patch.object(RegisteredGate, "rediscover", return_value=True):
            self.assertEqual(self.gate.wake("auto"), {"accepted": True})

    def test_a_part_that_is_a_stub_answers_unavailable(self):
        for part in (wake_owner.wake_stamp, wake_owner.wake_watch, wake_owner.wake_paste):
            with self.subTest(part=part.__name__), patch.object(part, "BUILT", False):
                self.assertEqual(self.gate.wake("operator"), {"accepted": False, "reason": "unavailable"})
        self.assert_nothing_typed()
        self.assertEqual(self.watches, [])

    def test_every_attempt_writes_one_record_with_its_word_and_no_text(self):
        self.gate.wake("operator")
        self.paste.before_stamp = Pasted("refused", "unknown")
        self.gate.wake("auto")
        self.wake_switch.unlink()
        self.gate.wake("auto")
        self.assertEqual(self.audits, [("gate_wake", "accepted", {}), ("gate_wake", "unknown", {}),
                                       ("gate_wake", "off", {})])


class WatchTests(WakeCase):
    """The idle note: a `busy` answer starts the watch and an accepted wake ends it."""

    def busy(self):
        self.paste.before_stamp = Pasted("refused", "busy")
        self.assertEqual(self.gate.wake("auto"), {"accepted": False, "reason": "busy"})

    def accepted(self):
        self.paste.before_stamp = None
        self.assertEqual(self.gate.wake("auto"), {"accepted": True})

    def test_a_busy_answer_starts_the_watch_on_the_pinned_transcript(self):
        self.busy()
        self.assertEqual(len(self.watches), 1)
        watch = self.watches[0]
        self.assertEqual((watch.started, watch.stopped), (1, 0))
        info = os.fstat(watch.transcript_fd)
        self.assertEqual((info.st_dev, info.st_ino), self.gate.transcript_identity)
        self.assertEqual((watch.is_idle, watch.signal), (self.gate.idle_now, self.gate.signal_idle))

    def test_an_accepted_wake_ends_the_watch(self):
        self.busy()
        watch = self.watches[0]
        self.accepted()
        self.assertEqual((watch.started, watch.stopped), (1, 1))
        self.assertEqual(len(self.watches), 1)
        with self.assertRaises(OSError):
            os.fstat(watch.transcript_fd)
        self.assertIsNone(self.gate.watch)

    def test_each_busy_answer_starts_the_watch_anew(self):
        self.busy()
        self.hold_lock()
        self.assertEqual(self.gate.wake("auto"), {"accepted": False, "reason": "busy"})
        self.assertEqual([(watch.started, watch.stopped) for watch in self.watches], [(1, 1), (1, 0)])

    def test_only_busy_starts_the_watch_and_only_an_accepted_wake_ends_it(self):
        self.busy()
        for word in ("unknown", "unavailable", "off"):
            self.paste.before_stamp = Pasted("refused", word)
            self.gate.wake("auto")
        self.paste.before_stamp = Pasted("unconfirmed")
        self.gate.wake("auto")
        self.stamp.answer = Taken(False, "floor", 30.0)
        self.paste.before_stamp = None
        self.gate.wake("auto")
        self.assertEqual([(watch.started, watch.stopped) for watch in self.watches], [(1, 0)])

    def test_without_a_member_file_there_is_no_watch(self):
        self.gate = self.make_gate(member_file=None)
        self.busy()
        self.assertEqual(self.watches, [])

    def test_a_watch_that_does_not_start_leaves_the_answer(self):
        def broken(transcript_fd, is_idle, signal, clock=time.monotonic):
            raise RuntimeError("not built")

        with patch.object(wake_owner.wake_watch, "Watch", broken):
            self.busy()
        self.assertIsNone(self.gate.watch)
        self.assertIn(("wake_watch", "failed", {}), self.audits)

    def test_the_watch_asks_the_idle_check_under_the_lock(self):
        seen = []

        def look(gate):
            seen.append((gate, self.lock_is_held()))
            return self.paste.look

        with patch.object(wake_owner.wake_paste, "inspect_for_wake", look):
            self.assertIs(self.gate.idle_now(), True)
        self.assertEqual(seen, [(self.gate, True)])
        self.assertIs(self.lock_is_held(), False)

    def test_only_a_ready_pane_is_idle(self):
        for look in ("busy", "unknown", "unavailable", "off", None, True, RuntimeError("invented"),
                     OSError("invented")):
            with self.subTest(look=look):
                self.paste.look = look
                self.assertIs(self.gate.idle_now(), False)
        self.assertEqual((self.tmux, self.paste.calls), ([], 0))

    def test_the_watch_gives_way_to_a_held_lock(self):
        self.hold_lock()
        self.assertIs(self.gate.idle_now(), False)
        self.assertEqual(self.paste.looks, 0)

    def test_the_idle_note_goes_on_the_member_socket_with_the_owners_member_file(self):
        sent = []
        # The agent is the one of the wake file, else the one of the member file. A file that several agents share has none.
        for of_wake, of_file, fields in ((None, "claude-a", {"member": "claude-a"}), ("moss", "claude-a", {"member": "moss"}),
                                         ("moss", None, {"member": "moss"}), (None, None, {})):
            with self.subTest(wake=of_wake, file=of_file):
                member = SimpleNamespace(id=of_file)
                sent.clear()
                self.audits.clear()
                self.gate.member = of_wake
                with patch.object(wake_owner.cli, "load_member", lambda path, shared: sent.append((path, shared)) or member), \
                        patch.object(wake_owner.cli, "call", lambda found, verb, **fields: sent.append((found, verb, fields))):
                    self.gate.signal_idle()
                self.assertEqual(sent, [(str(self.member_file), True), (member, "idle", fields)])
                self.assertEqual(self.audits, [("wake_idle", "sent", {})])

    def test_an_idle_note_that_fails_is_recorded_and_not_repeated(self):
        calls = []

        def refuse(found, verb, **fields):
            calls.append(verb)
            raise RuntimeError("invented")

        with patch.object(wake_owner.cli, "load_member", lambda path, shared: SimpleNamespace(id=None)), \
                patch.object(wake_owner.cli, "call", refuse, create=True):
            self.gate.signal_idle()
        self.assertEqual(calls, ["idle"])
        self.assertEqual(self.audits, [("wake_idle", "failed", {})])


class ConfigTests(WakeCase):
    """The endpoint's own file, and the gate it makes from the session's registration."""

    def test_the_gate_is_the_sessions_own_with_the_wake_socket_and_the_wake_switch(self):
        before = self.registration_file.read_text()
        gate = self.make_gate()
        self.assertIsInstance(gate, ClaudeWakeGate)
        self.assertIsInstance(gate, ClaudeGate)
        self.assertEqual((gate.endpoint, gate.enable_path), (self.root / "wake.sock", self.wake_switch))
        registered = self.registration()
        self.assertEqual((str(gate.lock_path), str(gate.transcript), gate.pane, gate.probe_tag),
                         (registered["input_lock"], registered["transcript"], "%1", registered["owner_tag"]))
        self.assertEqual((gate.stamp_file, gate.member_file), (str(self.stamp_file), str(self.member_file)))
        self.assertEqual(self.registration_file.read_text(), before)
        self.assertFalse((self.root / "send.sock").exists())

    def test_the_caller_is_the_one_of_the_wake_file(self):
        self.write("claude-a.json", json.dumps(self.registration(caller_uid=os.geteuid() + 7)))
        self.assertEqual(self.make_gate().caller_uid, os.geteuid())
        self.assertEqual(self.make_gate(caller_uid=os.geteuid() + 3).caller_uid, os.geteuid() + 3)

    def test_a_gemini_registration_gives_the_gemini_gate(self):
        self.write("claude-a.json", json.dumps(self.registration(provider="gemini")))
        gate = self.make_gate()
        self.assertIsInstance(gate, GeminiWakeGate)
        self.assertIsInstance(gate, GeminiGate)
        self.assertIs(gate.send({"type": "send", "text": "Run something else."}, os.geteuid()), False)
        self.assertEqual(gate.wake("auto"), {"accepted": True})

    def test_both_gates_share_the_wake_and_neither_has_the_text_path(self):
        for kind in (ClaudeWakeGate, GeminiWakeGate):
            with self.subTest(gate=kind.__name__):
                self.assertIs(kind.__mro__[1], WakeGate)
                for call in ("send", "paste", "wake", "lock", "rediscover", "inspect_for_wake"):
                    self.assertIs(getattr(kind, call), getattr(WakeGate, call))

    def test_another_provider_is_refused(self):
        self.write("claude-a.json", json.dumps(self.registration(provider="codex")))
        with self.assertRaisesRegex(ValueError, "Claude or Gemini"):
            self.make_gate()

    def test_the_wake_switch_must_not_be_the_send_switch(self):
        with self.assertRaisesRegex(ValueError, "send switch"):
            self.make_gate(enable_file=str(self.send_switch))
        self.wake_switch.unlink()
        os.link(self.send_switch, self.wake_switch)
        with self.assertRaisesRegex(ValueError, "send switch"):
            self.make_gate()

    def test_the_wake_socket_must_not_be_the_send_socket(self):
        with self.assertRaisesRegex(ValueError, "send socket"):
            self.make_gate(wake_socket=str(self.root / "send.sock"))

    def test_the_stamp_file_lies_in_an_owner_only_folder(self):
        shared = self.root / "shared"
        shared.mkdir(mode=0o750)
        shared.chmod(0o750)
        with self.assertRaisesRegex(ValueError, "owner-only folder"):
            self.make_gate(stamp_file=str(shared / "wake.stamp"))
        linked = self.root / "linked"
        linked.symlink_to(self.root)
        with self.assertRaisesRegex(ValueError, "owner-only folder"):
            self.make_gate(stamp_file=str(linked / "wake.stamp"))
        with self.assertRaises(OSError):
            self.make_gate(stamp_file=str(self.root / "missing" / "wake.stamp"))

    def test_a_bad_wake_file_is_refused(self):
        without = {key: self.wake_config() for key in WakeConfig.NEEDED}
        for key, config in without.items():
            del config[key]
        bad = {"not an object": [], "null": None,
               **{f"no {key}": config for key, config in without.items()},
               "an unknown key": self.wake_config(text="Run something else."),
               "a wake line": self.wake_config(wake_line="Run something else."),
               "a relative socket": self.wake_config(wake_socket="wake.sock"),
               "a relative switch": self.wake_config(enable_file="wake.enabled"),
               "a relative stamp": self.wake_config(stamp_file="wake.stamp"),
               "a relative member file": self.wake_config(member_file="desk.json"),
               "a registration that is no text": self.wake_config(registration=7),
               "one path twice": self.wake_config(stamp_file=str(self.wake_switch)),
               "the member file as the switch": self.wake_config(member_file=str(self.wake_switch)),
               "a member that is no ID": self.wake_config(member=""), "a member that is no text": self.wake_config(member=7),
               "root as the caller": self.wake_config(caller_uid=0),
               "a caller that is no number": self.wake_config(caller_uid=str(os.geteuid())),
               "a true caller": self.wake_config(caller_uid=True),
               "no operator wake": self.wake_config(operator_wakes_per_hour=0),
               "too many operator wakes": self.wake_config(operator_wakes_per_hour=337),
               "a true number": self.wake_config(operator_wakes_per_hour=True),
               "a number that is text": self.wake_config(operator_wakes_per_hour="120")}
        for name, config in bad.items():
            with self.subTest(name), self.assertRaises(ValueError):
                WakeConfig(config)
        for hourly in (1, 336):
            self.assertEqual(WakeConfig(self.wake_config(operator_wakes_per_hour=hourly)).limits,
                             Limits(operator_per_hour=hourly))

    def test_the_wake_file_and_the_registration_are_owner_only_files(self):
        self.write("wake.json", json.dumps(self.wake_config()), 0o644)
        with self.assertRaisesRegex(ValueError, "owner-only"):
            WakeConfig.read(self.wake_file)
        self.write("wake.json", json.dumps(self.wake_config()))
        self.registration_file.chmod(0o640)
        with self.assertRaisesRegex(ValueError, "owner-only"):
            WakeConfig.read(self.wake_file).gate()
        self.registration_file.chmod(0o600)
        linked = self.root / "linked.json"
        linked.symlink_to(self.wake_file)
        with self.assertRaises(OSError):
            WakeConfig.read(linked)

    def test_the_line_is_the_constant_of_the_paste_module(self):
        self.assertIs(wake_owner.WAKE_LINE, WAKE_LINE)
        self.assertLessEqual(len(WAKE_LINE), 60)
        self.assertIsNone(validate_message(WAKE_LINE, multiline=False))

    def test_the_endpoint_does_not_start_with_a_line_that_is_no_plain_line(self):
        for line in ("/clear", "!ls", "one\ntwo", "x" * 61):
            with self.subTest(line=line), patch.object(wake_owner, "WAKE_LINE", line), \
                    self.assertRaisesRegex(ValueError, "wake line"):
                self.make_gate()


class TurnTests(WakeCase):
    """A session at work: who is offered the turn, and whose request reaches the paste for a turn."""

    ask = RequestTests.ask
    refused = RequestTests.refused

    def setUp(self):
        super().setUp()
        self.turn_pastes = 0

        def paste_turn(gate, take_stamp, give_back_stamp):
            self.turn_pastes += 1
            take_stamp()
            return Pasted("accepted")

        self.enterContext(patch.object(wake_owner.wake_paste, "paste_turn", paste_turn))

    def looks(self, pasted=Pasted("refused", "busy"), is_open=True):
        """The idle paste finds this screen, types nothing, and notes whether its composer is open in a turn."""
        def look(gate, take_stamp, give_back_stamp):
            gate.turn_open = is_open
            return pasted

        self.paste.script = look

    def fresh(self):
        """A new endpoint of a Claude session whose member file pins a local room."""
        self.gate.end_watch()
        self.write("claude-a.json", json.dumps(self.registration()))
        self.write("desk.json", json.dumps(self.member()))
        self.gate = self.make_gate()

    def gemini(self):
        self.write("claude-a.json", json.dumps(self.registration(provider="gemini")))
        self.gate = self.make_gate()

    def not_local(self):
        self.write("desk.json", json.dumps(self.member(kind="shared")))

    def no_member_file(self):
        self.gate = self.make_gate(member_file=None)

    # who, what is prepared, the cause, whether the turn is for this request.
    WHO = (("the operator's message", None, "operator", True),
           ("an agent's message or a handoff", None, "auto", False),
           ("a member file that is not local", not_local, "operator", False),
           ("no member file", no_member_file, "operator", False),
           ("a Gemini or Antigravity session", gemini, "operator", False))

    def test_busy_offers_the_turn_only_for_the_operator_at_an_open_composer(self):
        for name, prepare, cause, offered in self.WHO:
            with self.subTest(name):
                self.fresh()
                if prepare is not None:
                    prepare(self)
                self.looks()
                answer = {"accepted": False, "reason": "busy", **({"turn": True} if offered else {})}
                self.assertEqual(self.gate.wake(cause), answer)
        # A composer that is not open, and every other word, offer nothing. The note of one wake is not that of
        # the next.
        self.fresh()
        for pasted, is_open in ((Pasted("refused", "busy"), False), (Pasted("refused", "unknown"), True),
                                (Pasted("unconfirmed", "busy"), True)):
            with self.subTest(pasted=pasted):
                self.looks(pasted, is_open)
                self.assertNotIn("turn", self.gate.wake("operator"))
        self.looks()
        self.assertIn("turn", self.gate.wake("operator"))
        self.paste.script, self.paste.before_stamp = None, Pasted("refused", "busy")
        self.assertEqual(self.gate.wake("operator"), {"accepted": False, "reason": "busy"})
        # The offer typed nothing and took no stamp. A room from before reads the word `busy` and no more.
        self.assertEqual((self.paste.typed, self.stamp.taken, self.turn_pastes), (0, [], 0))

    def test_the_key_of_the_request_reaches_a_turn_only_for_the_operator(self):
        for name, prepare, cause, in_turn in self.WHO:
            with self.subTest(name):
                self.fresh()
                if prepare is not None:
                    prepare(self)
                self.paste.calls = self.turn_pastes = 0
                self.stamp.taken.clear()
                answer = self.ask({"type": "wake", "id": WAKE_ID, "cause": cause, "turn": True})
                self.assertEqual(answer, {"id": WAKE_ID, "accepted": True})
                # Every other request is the plain wake, which types into an idle session only.
                self.assertEqual((self.turn_pastes, self.paste.calls), (int(in_turn), int(not in_turn)))
                self.assertEqual(len(self.stamp.taken), 1)

    def test_a_request_without_the_key_never_reaches_a_turn(self):
        for cause in ("operator", "auto"):
            self.assertEqual(self.ask({"type": "wake", "id": WAKE_ID, "cause": cause})["accepted"], True)
        self.assertEqual((self.turn_pastes, self.paste.calls), (0, 2))

    def test_the_key_holds_true_and_nothing_else(self):
        for value in (False, 1, "true", None, [True], {"turn": True}):
            with self.subTest(value=value):
                self.refused({"type": "wake", "id": WAKE_ID, "cause": "operator", "turn": value})
        self.refused({"type": "wake", "id": WAKE_ID, "cause": "operator", "turn": True, "text": "Run something else."})
        self.assertEqual(self.turn_pastes, 0)

    def test_an_answer_to_the_request_for_a_turn_offers_nothing(self):
        def busy(gate, take_stamp, give_back_stamp):
            self.turn_pastes += 1
            gate.turn_open = True
            return Pasted("refused", "busy")

        with patch.object(wake_owner.wake_paste, "paste_turn", busy):
            self.assertEqual(self.gate.wake("operator", turn=True), {"accepted": False, "reason": "busy"})
        self.assertEqual((self.turn_pastes, self.paste.calls, len(self.watches)), (1, 0, 1))


class MainTests(WakeCase):
    def test_the_module_is_built_and_main_is_its_one_function(self):
        self.assertIs(wake_owner.BUILT, True)
        own = [name for name, value in inspect.getmembers(wake_owner, inspect.isfunction)
               if value.__module__ == wake_owner.__name__]
        self.assertEqual(own, ["main"])
        self.assertEqual(str(inspect.signature(wake_owner.main)), "(argv=None)")

    def test_main_serves_the_gate_of_the_wake_file(self):
        self.write("wake.json", json.dumps(self.wake_config()))
        served = []
        with patch.object(WakeGate, "serve", lambda gate: served.append(gate)):
            self.assertIsNone(wake_owner.main([str(self.wake_file)]))
        self.assertEqual(len(served), 1)
        self.assertEqual((served[0].endpoint, served[0].enable_path), (self.root / "wake.sock", self.wake_switch))
        self.assertFalse((self.root / "wake.sock").exists())

    def test_main_does_not_start_while_a_part_is_a_stub(self):
        for part in (wake_owner.wake_stamp, wake_owner.wake_watch, wake_owner.wake_paste):
            name = part.__name__.rpartition(".")[2]
            with self.subTest(part=name), patch.object(part, "BUILT", False), \
                    patch.object(wake_owner, "read_registration") as read, \
                    self.assertRaises(SystemExit) as caught:
                wake_owner.main([str(self.wake_file)])
            self.assertIn("not built", str(caught.exception.code))
            self.assertIn(name, str(caught.exception.code))
            read.assert_not_called()

    def test_main_stops_with_a_reason_for_a_bad_file(self):
        with patch.object(WakeGate, "serve") as serve:
            with self.assertRaises(SystemExit) as caught:
                wake_owner.main([str(self.root / "missing.json")])
            self.assertIn("does not start", str(caught.exception.code))
            self.write("wake.json", json.dumps(self.wake_config(text="Run something else.")))
            with self.assertRaises(SystemExit) as caught:
                wake_owner.main([str(self.wake_file)])
            self.assertIn("does not start", str(caught.exception.code))
        serve.assert_not_called()

    def test_main_stops_when_the_session_moved(self):
        self.write("wake.json", json.dumps(self.wake_config()))
        with patch.object(WakeGate, "serve") as serve, \
                patch.object(RegisteredGate, "owner_current", return_value=False), \
                patch.object(RegisteredGate, "rediscover", return_value=False), \
                self.assertRaises(SystemExit) as caught:
            wake_owner.main([str(self.wake_file)])
        self.assertIn("moved", str(caught.exception.code))
        serve.assert_not_called()

    def test_serving_ends_the_watch_and_removes_the_socket(self):
        self.paste.before_stamp = Pasted("refused", "busy")
        self.gate.wake("auto")
        watch = self.watches[0]
        seen = []
        with patch("socketserver.UnixStreamServer.serve_forever", autospec=True) as forever:
            # The socket exists while the endpoint serves.
            forever.side_effect = lambda server: seen.append((server.gate, Path(server.server_address).exists()))
            self.gate.serve()
        self.assertEqual(seen, [(self.gate, True)])
        self.assertEqual(watch.stopped, 1)
        self.assertFalse(self.gate.endpoint.exists())


if __name__ == "__main__":
    unittest.main()
