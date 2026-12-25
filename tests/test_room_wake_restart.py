"""The wake controller: restarts, stops, outside wakers, housekeeping, running turns, sleep and the thread.

The setup, the stand-ins and the constants are those of `test_room_wake.py`. A test makes each pass itself (`tick`),
except the tests of the thread. Only the test of `reachable` opens a socket, in its own folder.
All members, rooms and messages are invented.
"""

import json
import threading
import time
import unittest
from unittest.mock import patch

from parlor_room.room import members, store, triggers, wake
from parlor_room.room.endpoint import Answer
from parlor_room.room.pipeline import Decision
from parlor_room.site_config import RoomConfig

try:
    from . import test_room_wake as base
except ImportError:
    import test_room_wake as base

# Only names without tests: a class with tests under a name here would run twice.
WakeCase, Crash, automation = base.WakeCase, base.Crash, base.automation
FIXTURE, NOW, REPEAT = base.FIXTURE, base.NOW, base.REPEAT
SOCKETS, ROSTER, CAP = base.SOCKETS, base.ROSTER, base.CAP
ACCEPTED, BUSY, OFF, UNCONFIRMED, NO_ANSWER = base.ACCEPTED, base.BUSY, base.OFF, base.UNCONFIRMED, base.NO_ANSWER
OFFER, UNKNOWN = base.OFFER, base.UNKNOWN


class RestartTests(WakeCase):
    def crash(self):
        raise Crash()

    def test_a_room_stopped_after_the_request_records_uncertain_and_asks_nobody(self):
        self.answer = self.crash
        trigger_id = self.ask()
        with self.assertRaises(Crash):
            self.tick()
        self.assertEqual(self.states(), {trigger_id: "sending"})
        # The room starts again.
        wake.Controller.stop()
        self.answer = ACCEPTED
        self.tick()
        self.assertEqual(self.states(), {trigger_id: "uncertain"})
        for seconds in (5, 60, REPEAT):
            self.tick(seconds)
        self.assertEqual(len(self.asked), 1)

    def test_a_sending_row_with_no_attempt_behind_it_becomes_uncertain_without_a_restart(self):
        self.answer = self.crash
        trigger_id = self.ask()
        with self.assertRaises(Crash):
            self.tick()
        self.answer = ACCEPTED
        self.tick(wake.OPEN_SECONDS - 1)
        self.assertEqual(self.states(), {trigger_id: "sending"})
        self.tick(1)
        self.assertEqual((self.states(), len(self.asked)), ({trigger_id: "uncertain"}, 1))

    def test_a_row_that_borrowed_an_attempt_goes_back_to_no_row_when_it_ends_uncertain(self):
        self.answer = self.crash
        first = self.ask()
        with self.assertRaises(Crash):
            self.tick()
        self.answer = ACCEPTED
        self.now += 2
        second = self.ask()
        self.tick()
        row = self.row(second)
        self.assertEqual((len(self.asked), row["state"], row["borrowed"], row["attempt_id"]),
                         (1, "sent", 1, self.asked[0]["id"]))
        # The room starts again: the attempt is unclear, and the second trigger waits for the floor.
        wake.Controller.stop()
        self.tick()
        self.assertEqual(self.states(), {first: "uncertain", second: "deferred"})
        self.assertEqual((self.row(second)["reason"], self.row(second)["earliest"]), ("floor", NOW + 10))
        self.tick(7)
        self.assertEqual(len(self.asked), 1)
        self.tick(1)
        self.assertEqual((self.times(), self.states()), ([0, 10], {first: "uncertain", second: "sent"}))
        self.assertEqual(self.row(second)["borrowed"], 0)

    def test_a_room_stopped_before_the_signal_still_wakes_on_the_next_timer_pass(self):
        with patch.object(wake, "consider", side_effect=RuntimeError("the room stopped here")):
            trigger_id = self.ask()
        self.assertEqual(self.signals, [])
        self.tick()
        self.assertEqual((len(self.asked), self.row(trigger_id)["state"]), (1, "sent"))

    def test_after_a_restart_the_repeat_still_comes_at_its_time(self):
        trigger_id = self.ask()
        self.tick()
        wake.Controller.stop()
        self.tick(REPEAT - 1)
        self.assertEqual(len(self.asked), 1)
        self.tick(1)
        self.assertEqual((self.times(), self.row(trigger_id)["state"]), ([0, REPEAT], "repeated"))


class StopTests(WakeCase):
    def test_a_stop_that_cancels_a_deferred_trigger_leaves_nothing_to_send(self):
        self.answer = BUSY
        trigger_id = self.ask()
        self.tick()
        self.assertEqual(self.states(), {trigger_id: "deferred"})
        with store.transaction("desk") as tx:
            triggers.cancel(tx, {"member": "claude-a"}, "stopped")
        self.assertEqual(self.states(), {trigger_id: "cancelled"})
        self.answer = ACCEPTED
        for seconds in (5, 30, 300):
            self.tick(seconds)
        self.tick(nudged=("claude-a",))
        self.assertEqual(len(self.asked), 1)

    def test_a_stop_is_never_sent_by_the_controller(self):
        trigger_id = self.ask("@planner-b please plan", "runner-7")
        self.tick()
        with store.transaction("desk") as tx:
            triggers.cancel(tx, {"member": "runner-7"}, "stopped")
        self.tick()
        self.tick(60)
        self.assertEqual(self.states(), {trigger_id: "cancelled"})
        self.assertEqual([(asked["word"], asked["wake"]) for asked in self.asked], [("wake", None)])


class OutsideTests(WakeCase):
    """A room whose waker is a mailbox outside Parlor Room."""

    def test_a_handoff_gets_the_row_outside_and_no_request_no_repeat_and_no_charge(self):
        handed = self.hand_to(room="mail")
        self.tick(room="mail")
        self.assertEqual((self.row(handed, "mail")["state"], len(self.asked)), ("outside", 1))
        for seconds in (30, REPEAT):
            self.tick(seconds, room="mail")
        self.assertEqual((len(self.asked), self.cap("mail")), (1, 0))
        self.assertEqual([line["member"] for line in self.ledger_lines()], ["claude-a"])

    def test_an_operator_mention_in_the_same_room_is_sent_at_once(self):
        handed = self.hand_to(room="mail")
        self.tick(room="mail")
        mention = self.ask("@codex-c please look", "codex-c", room="mail")
        self.tick(room="mail")
        self.assertEqual((self.times("codex-c"), self.causes()[-1]), ([0], "operator"))
        self.assertEqual(self.states("mail")[handed], "outside")
        self.assertEqual(self.states("mail")[mention], "sent")

    def test_an_outside_row_whose_trigger_expires_shows_no_response_and_causes_no_request(self):
        handed = self.hand_to(room="mail")
        self.tick(room="mail")
        self.tick(triggers.CHAT_LIFE, room="mail")
        self.assertEqual((self.trigger(handed, "mail")["state"], self.row(handed, "mail")["state"]),
                         ("expired", "cancelled"))
        self.tick(60, room="mail")
        self.assertEqual(len(self.asked), 1)


class HousekeepingTests(WakeCase):
    def test_the_summary_has_the_word_of_an_endpoint_that_cannot_wake(self):
        asked = self.ask()
        self.tick()

        def words(state, reason):
            with store.transaction("desk") as tx:
                tx.execute("UPDATE wake_state SET state = ?, reason = ? WHERE trigger_id = ?", (state, reason, asked))
            return {member: record["refused"] for member, record in self.summary()["allowance"]["members"].items()
                    if "refused" in record}

        for reason in ("unavailable", "off", "unknown"):
            self.assertEqual(words("deferred", reason), {"claude-a": reason})
        for reason in ("busy", "floor", "member_paused"):
            self.assertEqual(words("deferred", reason), {})
        self.assertEqual(words("sent", None), {})

    def test_the_summary_has_the_shape_of_the_keys_allowance_and_automation(self):
        self.hand_to()
        self.tick()
        found = self.summary()
        waits = {"operator_in": 10, "auto_in": 10}
        nothing = {"operator_in": 0, "auto_in": 0}
        self.assertEqual(found, {
            "allowance": {"room_auto_left": CAP - 1, "members": {
                "claude-a": waits, "runner-7": nothing, "codex-c": waits, "gemini-d": nothing}},
            "automation": automation()})
        # The shape is that of the fixture of the page.
        self.assertEqual(sorted(found), ["allowance", "automation"])
        for key in found:
            self.assertEqual(sorted(found[key]), sorted(FIXTURE[key]))
        for record in found["allowance"]["members"].values():
            self.assertEqual(sorted(record), sorted(FIXTURE["allowance"]["members"]["claude-a"]))
            self.assertEqual({type(value) for value in record.values()}, {int})
        self.assertEqual(json.loads(json.dumps(found)), found)

    def test_the_timer_prunes_the_store_once_an_hour(self):
        pruned = []
        prune = store.prune
        with patch.object(store, "prune", lambda tx: pruned.append(tx.room.id) or prune(tx)):
            self.tick()
            self.tick(wake.PRUNE_SECONDS - 1)
            self.assertEqual(pruned, [])
            self.tick(1)
            self.tick(5)
            self.assertEqual(pruned, ["desk"])
            self.tick(wake.PRUNE_SECONDS)
            self.assertEqual(pruned, ["desk", "desk"])

    def test_the_rows_of_pruned_messages_are_deleted(self):
        trigger_id = self.ask()
        kept = self.ask("@codex-c please look", "codex-c")
        self.tick()
        self.assertEqual(sorted(self.states()), sorted([trigger_id, kept]))
        # Read first: `row` opens a transaction of its own, and the store admits one writer at a time.
        below = self.row(kept)["trigger_seq"]
        with store.transaction("desk") as tx:
            wake.prune(tx, below)
        self.assertEqual(self.states(), {kept: "sent"})

    def test_the_table_has_the_columns_that_the_triggers_and_the_fanout_use(self):
        columns = {row["name"] for row in self.rows("PRAGMA table_info(wake_state)")}
        self.assertLessEqual({"trigger_id", "state", "reason", "earliest"}, columns)
        # `triggers.py` writes a row by these two columns alone.
        self.rows("INSERT INTO wake_state (trigger_id, state) VALUES (?, 'cancelled')", ("0f" * 16,))
        self.tick()
        self.assertEqual(self.states(), {"0f" * 16: "cancelled"})


class TurnTests(WakeCase):
    """The session works, and its endpoint says that the line can go into the running turn (`OFFER`). The
    controller asks for that with a second request, for a message of the operator and once for each message."""

    def setUp(self):
        super().setUp()
        self.answer = OFFER
        self.turn_answer = ACCEPTED  # what the endpoint answers to a request with `turn`
        self.turns = []  # for each request, whether it had `turn`

    def endpoint(self, socket_path, owner_uid, word, request_id, cause=None, wake_id=None, turn=False):
        plain = super().endpoint(socket_path, owner_uid, word, request_id, cause, wake_id)
        self.turns.append(turn)
        return self.turn_answer if turn else plain

    def test_an_operator_message_goes_into_the_turn_with_a_second_request_of_the_same_attempt(self):
        trigger_id = self.ask()
        self.tick()
        self.assertEqual(self.turns, [False, True])
        first, second = self.asked
        self.assertEqual((first["id"], first["cause"], first["socket"], first["sending"]),
                         (second["id"], "operator", second["socket"], [trigger_id]))
        self.assertEqual((second["cause"], second["sending"]), ("operator", [trigger_id]))
        self.assertEqual(self.row(trigger_id)["state"], "sent")
        # One attempt, charged once.
        self.assertEqual(len(self.ledger_lines()), 1)

    def test_an_endpoint_that_offers_nothing_never_gets_the_key(self):
        self.answer = BUSY
        trigger_id = self.ask()
        for _ in range(4):
            self.tick(30)
        self.assertEqual((self.turns, self.row(trigger_id)["reason"]), ([False] * 4, "busy"))

    def assert_plain_only(self):
        self.asked.clear()
        self.turns.clear()
        self.tick()
        self.assertEqual((self.turns, len(self.asked)), ([False], 1))
        return self.asked[0]

    def test_a_handoff_types_nothing_into_a_turn(self):
        self.answer = ACCEPTED
        handed = self.hand_to()
        self.answer = OFFER
        request = self.assert_plain_only()
        self.assertEqual((request["socket"], request["cause"]), (SOCKETS["codex-c"], "auto"))
        row = self.row(handed)
        self.assertEqual((row["state"], row["reason"]), ("deferred", "busy"))

    def test_the_repeat_types_nothing_into_a_turn(self):
        self.answer = ACCEPTED
        self.ask()
        self.tick()
        self.answer = OFFER
        self.now += REPEAT
        self.assertEqual(self.assert_plain_only()["cause"], "auto")

    def test_a_runner_gets_no_request_for_a_turn(self):
        self.ask("@planner-b please plan", "runner-7")
        self.assertEqual(self.assert_plain_only()["socket"], SOCKETS["runner-7"])

    def test_one_message_is_sent_for_a_turn_once_whatever_the_answer_and_however_often_nudge_is_pressed(self):
        for name, answer, state in (("the endpoint found the screen closed", BUSY, "deferred"),
                                    ("the endpoint does not know", UNCONFIRMED, "uncertain"),
                                    ("no answer", NO_ANSWER, "uncertain")):
            with self.subTest(name):
                wake.Controller.stop()
                self.read()
                self.now += wake.OPEN_SECONDS
                self.asked.clear()
                self.turns.clear()
                self.turn_answer = answer
                trigger_id = self.ask()
                self.tick()
                self.assertEqual((self.turns, self.row(trigger_id)["state"]), ([False, True], state))
                # The timer and the operator's press ask again as before, and never again for the turn.
                for seconds in (5, 10, wake.OPEN_SECONDS):
                    self.tick(seconds)
                    wake.nudge("desk", "claude-a", by_operator=True)
                    self.tick(nudged=("claude-a",))
                self.assertGreater(len(self.turns), 2)
                self.assertEqual(self.turns[2:], [False] * (len(self.turns) - 2))
                # The member reads and acknowledges: the next case starts with no wake work left.
                self.read()
                self.acknowledge(self.rows("SELECT MAX(seq) AS last FROM messages")[0]["last"])

    def test_a_new_message_of_the_operator_is_sent_for_the_turn_once_more(self):
        self.turn_answer = BUSY
        self.ask()
        self.tick()
        self.now += 1
        second = self.ask()
        self.turn_answer = ACCEPTED
        self.tick()
        self.assertEqual((self.turns, self.row(second)["state"]), ([False, True, False, True], "sent"))


class UnknownTests(WakeCase):
    """Three `unknown` answers in a row while the session does not work: its screen is not recognized."""

    ANSWERS = {"u": UNKNOWN, "U": UNKNOWN, "b": BUSY, "o": OFF}

    def answers(self, letters):
        """One look for each letter; with `U` the session works when it answers `unknown`."""
        for letter in letters:
            self.answer = self.ANSWERS[letter]
            working = [{"id": "claude-a", "running": letter == "U"}]
            with patch.object(members, "summary", lambda tx: working):
                self.tick(30)

    def test_only_three_in_a_row_from_a_session_that_does_not_work_count(self):
        for letters, expected in (("uuu", True), ("uu", False), ("uUuu", False), ("Uuuu", True), ("ubuu", False),
                                  ("uuob", False), ("uuub", False), ("uuuU", False), ("UUU", False)):
            with self.subTest(letters):
                wake.Controller.stop()
                self.asked.clear()
                self.ask()
                self.answers(letters)
                self.assertEqual(len(self.asked), len(letters))
                self.assertIs(wake.Controller.unrecognized("claude-a"), expected)
                self.assertIs(wake.Controller.unrecognized("codex-c"), False)

    def test_an_accepted_wake_starts_the_count_again(self):
        self.ask()
        self.answers("uu")
        self.answer = ACCEPTED
        self.tick(30)
        self.read()
        self.now += wake.OPEN_SECONDS
        self.ask()
        self.answers("uu")
        self.assertIs(wake.Controller.unrecognized("claude-a"), False)
        self.answers("u")
        self.assertIs(wake.Controller.unrecognized("claude-a"), True)


class AsleepTests(WakeCase):
    """The key `asleep`: the members that only their owner can make wakeable again."""

    def asleep(self, room="desk"):
        return self.summary(room)["automation"]["asleep"]

    def end_ask(self):
        with store.transaction("desk") as tx:
            triggers.cancel(tx, {"member": "claude-a"}, "stopped")

    def test_only_a_no_that_the_owner_has_to_change_is_sleep_and_it_goes_with_the_ask(self):
        nothing = lambda: None
        cases = (
            ("the switch is off", OFF, nothing, ["claude-a"]),
            ("no endpoint runs", Answer("refused", "unavailable", written=True), nothing, ["claude-a"]),
            ("busy", BUSY, nothing, []),
            ("the wake arrives", ACCEPTED, nothing, []),
            ("nobody knows", UNCONFIRMED, nothing, []),
            ("paused", OFF, lambda: self.paused.add("claude-a"), []),
            ("muted", OFF, lambda: self.hidden.add("claude-a"), []),
            ("outside the window", OFF, lambda: setattr(self, "window_opens", self.now + 600), []),
            ("no reply left", OFF, lambda: setattr(self, "reply_answer", Decision(False, "reply_limit", 40.0)), []),
        )
        for name, answer, before, expected in cases:
            with self.subTest(name):
                wake.Controller.stop()
                self.paused.clear()
                self.hidden.clear()
                self.window_opens, self.reply_answer, self.answer = 0, Decision(True), answer
                self.now += wake.OPEN_SECONDS
                self.ask()
                before()
                self.tick()
                self.assertEqual(self.asleep(), expected)
                self.end_ask()
                self.assertEqual(self.asleep(), [])

    def test_the_next_wake_that_arrives_ends_it(self):
        self.answer = OFF
        self.ask()
        self.tick()
        self.assertEqual(self.asleep(), ["claude-a"])
        self.answer = ACCEPTED
        self.tick(wake.OFF_FIRST_LOOK)
        self.assertEqual(self.asleep(), [])

    def test_a_member_that_was_not_asked_here_is_not_asleep(self):
        self.answer = OFF
        self.ask(room="den")
        self.tick(room="den")
        self.assertEqual((self.asleep("den"), self.asleep("desk")), (["claude-a"], []))

    def test_a_member_without_a_wake_socket_sleeps_while_it_has_an_ask(self):
        self.assertEqual(self.asleep(), [])
        seq = self.say("@gemini-d please look")
        self.tick()
        self.assertEqual(self.asleep(), ["gemini-d"])
        self.read("gemini-d")
        self.acknowledge(seq, "gemini-d")
        self.assertEqual(self.asleep(), [])


class ReachableTests(WakeCase):
    """The key `reachable`, with the real member sockets in the folder of the test."""

    def serve(self, listener):
        thread = threading.Thread(target=listener.run, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 10)
        self.assertTrue(ThreadTests.wait_for(lambda: listener.key in members.Listener.serving))
        # Runs before the join. A listener that has ended returns from `stop` at once.
        self.addCleanup(listener.stop)
        return thread

    def test_it_is_false_from_the_end_of_the_socket_of_the_room_to_its_next_start(self):
        folder = self.ledger.parent
        solo = RoomConfig("solo", "Solo", str(folder.parent / "rooms" / "solo.sqlite3"), str(folder / "solo.sock"),
                          ROSTER[:1], form="direct")
        store.configure((*(entry.room for entry in store.Database.configured.values()), solo))
        reachable = lambda: {room: self.summary(room)["automation"]["reachable"] for room in ("desk", "solo")}
        self.assertEqual(reachable(), {"desk": False, "solo": False})
        for make, room in ((lambda: members.SiteListener(str(folder / "site.sock")), "desk"),
                           (lambda: members.Listener(solo), "solo")):
            with self.subTest(room):
                for _ in range(2):
                    listener = make()
                    thread = self.serve(listener)
                    self.assertEqual(reachable(), {"desk": room == "desk", "solo": room == "solo"})
                    listener.stop()
                    thread.join(10)
                    self.assertEqual(reachable(), {"desk": False, "solo": False})


class ThreadTests(WakeCase):
    """The real thread of the controller. The clock of the room stands still."""

    threaded = True

    @staticmethod
    def wait_for(done, seconds=10):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if done():
                return True
            time.sleep(0.01)
        return done()

    def test_consider_signals_the_controller_and_never_waits_for_the_endpoint(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def held():
            entered.set()
            release.wait(10)
            return ACCEPTED

        self.answer = held
        # The post returns while the endpoint has not answered.
        trigger_id = self.ask()
        self.assertTrue(entered.wait(10))
        self.assertFalse(release.is_set())
        self.assertEqual(self.states(), {trigger_id: "sending"})
        release.set()
        self.assertTrue(self.wait_for(lambda: self.states() == {trigger_id: "sent"}))
        self.assertEqual(len(self.asked), 1)

    def test_the_timer_finds_a_trigger_that_no_signal_announced(self):
        with patch.object(wake, "TIMER_SECONDS", 0.05):
            wake.Controller.start("desk")
            with patch.object(wake, "consider", side_effect=RuntimeError("the room stopped here")):
                trigger_id = self.ask()
            self.assertTrue(self.wait_for(lambda: self.states() == {trigger_id: "sent"}))
            wake.Controller.stop()
        self.assertEqual(len(self.asked), 1)


if __name__ == "__main__":
    unittest.main()
