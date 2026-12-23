"""The owner-side wake endpoint, continued: its own file and gate, the request for a turn, and `main()`.

The fakes and the base case are those of `test_room_wake_owner`.
"""

import inspect
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

import test_room_wake_owner as owner_tests
from parlor_room.claude_terminal import ClaudeGate
from parlor_room.gemini_terminal import GeminiGate
from parlor_room.messages import validate_message
from parlor_room.room import wake_owner
from parlor_room.room.wake_owner import (ClaudeWakeGate, GeminiWakeGate, WakeConfig, WakeGate)
from parlor_room.room.wake_paste import WAKE_LINE, Pasted
from parlor_room.room.wake_stamp import Limits
from parlor_room.terminal_owner import RegisteredGate


WAKE_ID = owner_tests.WAKE_ID
WakeCase = owner_tests.WakeCase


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

    ask = owner_tests.RequestTests.ask
    refused = owner_tests.RequestTests.refused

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
    def test_main_is_the_one_function_of_the_module(self):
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
