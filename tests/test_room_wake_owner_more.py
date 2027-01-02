"""The `WakeTests` and `WatchTests` of test_room_wake_owner.py, split so that each file stays under 600 working
lines.

The base case, the fakes and the clock stay in the first file; only names without tests cross into this one, so
discovery runs no test twice. Every session, member and path is invented, and no test runs a tmux command.
"""

import inspect
import json
import os
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import test_room_wake_owner as owner_tests
from parlor_room.claude_terminal import ClaudeGate
from parlor_room.room import wake_owner
from parlor_room.room.wake_owner import WakeConfig
from parlor_room.room.wake_paste import WAKE_LINE, Pasted
from parlor_room.room.wake_stamp import Limits, Taken
from parlor_room.terminal_owner import RegisteredGate

# The base case holds no test of its own: a class with tests under a name here would run twice, and this name
# has none.
WakeCase = owner_tests.WakeCase
NOW = owner_tests.NOW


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
