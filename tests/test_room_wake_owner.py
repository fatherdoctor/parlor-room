"""The owner-side wake endpoint: its exact request, the peer check, the wake switch, the pinned transcript,
`wake()` under the lock, and the answers.

The stamp, the idle check with the paste, and the watch are fakes here; their own tests are those of
`wake_stamp`, `wake_paste` and `wake_watch`. Every session, member and path is invented. Each file and each
socket lies in the test's own temporary folder, and no test runs a tmux command.
"""

import contextlib
import fcntl
import inspect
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

from parlor_room.claude_terminal import ClaudeGate
from parlor_room.local_socket import unix_server
from parlor_room.messages import MAX_JSON
from parlor_room.room import wake_owner
from parlor_room.room.wake_owner import WakeConfig, WakeHandler
from parlor_room.room.wake_paste import WAKE_LINE, Pasted
from parlor_room.room.wake_stamp import Limits, Taken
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
        for error in (OSError("invented"), ValueError("invented"), RuntimeError("invented")):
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
            raise RuntimeError("invented")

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


if __name__ == "__main__":
    unittest.main()
