"""One wake for every room: an agent that sits in two rooms is woken once, and the other room waits for its read.

The rooms are real; each pass of a wake controller runs in the test, on a clock of the test. Every name is invented.
"""

import json
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from parlor_room.room import agents, endpoint, members, pipeline, store, wake, wake_ledger
from parlor_room.room.endpoint import Answer
from test_room_catalog import RoomsCase

ACCEPTED = Answer("accepted", written=True)


class WakesCase(RoomsCase):
    def setUp(self):
        super().setUp()
        self.now = 1797724800.0
        self.answer, self.asked = ACCEPTED, []
        for owner, name, value in ((store, "CLOCK", lambda: self.now), (pipeline, "CLOCK", lambda: self.now),
                                   (wake, "MONOTONIC", lambda: self.now), (endpoint, "ask", self.endpoint),
                                   (wake.Controller, "signal", staticmethod(lambda *args: None)),
                                   (wake_ledger, "LEDGER", wake_ledger.Ledger())):
            self.enterContext(patch.object(owner, name, value))
        wake.Controller.stop()
        self.addCleanup(wake.Controller.stop)
        self.open()
        self.garden, self.orchard = (self.rooms.create(label, ["rivet", "moss"]).id for label in ("Garden", "Orchard"))
        self.ledger = self.data / "wake-ledger.jsonl"
        wake_ledger.configure(str(self.ledger))

    def endpoint(self, socket_path, *_):
        self.asked.append(Path(socket_path).stem)
        return self.answer

    def look(self, *rooms, seconds=0):
        self.now += seconds
        for room_id in rooms or (self.garden, self.orchard):
            wake.Controller.run(room_id)

    def read(self, room_id, name="rivet"):
        with store.transaction(room_id) as tx:
            return pipeline.real_gates().fanout.feed(tx, name, None, 20)

    def rows(self, room_id):
        return self.query(room_id, "SELECT state, reason, earliest - ? FROM wake_state WHERE member_id = 'rivet'", self.now)

    def charged(self):
        return [json.loads(line)["source"] for line in self.ledger.read_text().splitlines()] if self.ledger.exists() else []


class OneWakeTests(WakesCase):
    def test_an_ask_in_each_room_is_one_wake_and_the_read_frees_the_other(self):
        for room_id in (self.garden, self.orchard):
            self.say(room_id, "@rivet please look")
        self.look()
        self.assertEqual(self.asked, ["rivet"])
        self.assertEqual(self.charged(), [f"room:{self.garden}"], "the room that waits is not charged")
        self.assertEqual(self.rows(self.orchard), [("deferred", "busy", 5.0)])
        # The times of the next look are those of a busy agent.
        for seconds, delay in ((5, 10.0), (10, 20.0), (20, 30.0)):
            self.look(self.orchard, seconds=seconds)
            self.assertEqual(self.rows(self.orchard), [("deferred", "busy", delay)])
        self.assertEqual(self.asked, ["rivet"])
        self.read(self.garden)
        self.look(self.orchard, seconds=20)
        self.assertEqual(self.asked, ["rivet"], "its time did not come yet")
        # The idle note of the agent reaches every room.
        wake.Controller.run(self.orchard, {"rivet"})
        self.assertEqual(self.asked, ["rivet", "rivet"])
        self.assertEqual(self.rows(self.orchard)[0][0], "sent")

    def test_a_wake_that_nobody_reads_is_open_for_a_minute(self):
        self.say(self.garden, "@rivet please look")
        self.look(self.garden)
        self.say(self.orchard, "@rivet please look")
        self.look(self.orchard, seconds=59)
        self.assertEqual(self.asked, ["rivet"])
        self.look(self.orchard, seconds=30)
        self.assertEqual(self.asked, ["rivet", "rivet"])

    def test_another_agent_does_not_wait(self):
        self.say(self.garden, "@rivet please look")
        self.look(self.garden)
        self.say(self.orchard, "@moss please look")
        self.look(self.orchard)
        self.assertEqual(self.asked, ["rivet", "moss"])

    def test_a_clean_no_leaves_nothing_open_and_an_unclear_answer_does(self):
        self.answer = Answer("refused", "off", written=True)
        self.say(self.garden, "@rivet please look")
        self.say(self.orchard, "@rivet please look")
        self.look()
        self.assertEqual(self.asked, ["rivet", "rivet"])
        self.answer = Answer("no_answer", written=True)
        self.look(seconds=300)
        self.assertEqual(self.asked, ["rivet"] * 3)
        self.assertEqual(self.rows(self.orchard)[0][:2], ("deferred", "busy"))

    def test_a_deleted_room_and_a_stop_leave_nothing_open(self):
        self.say(self.garden, "@rivet please look")
        self.look(self.garden)
        self.assertIn("rivet", wake.Controller.opened)
        self.rooms.delete(self.garden, 1, False)
        self.say(self.orchard, "@rivet please look")
        self.look(self.orchard, seconds=10)
        self.assertEqual(self.asked, ["rivet", "rivet"])
        wake.Controller.stop()
        self.assertEqual((wake.Controller.opened, wake.Controller.answers), ({}, {}))

    def test_a_runner_is_no_part_of_it(self):
        ctx = pipeline.WakeContext(self.orchard, "rivet", "a" * 32, kind="runner")
        wake.Controller.opened["rivet"] = (self.garden, 1, self.now)
        gates = pipeline.real_gates()
        self.say(self.garden, "@rivet please look")
        self.assertIs(wake.Controller.open_elsewhere(gates, ctx), False)
        self.assertIs(wake.Controller.open_elsewhere(gates, replace(ctx, kind="live")), True)
        self.assertIs(wake.Controller.open_elsewhere(gates, replace(ctx, kind="live", room_id=self.garden)), False)
        wake.Controller.answered(replace(ctx, messages=({"seq": 9},)), pipeline.WakeAnswer("accepted"), self.now)
        self.assertEqual(wake.Controller.opened["rivet"], (self.garden, 1, self.now))

    def test_the_word_of_a_session_follows_the_last_answer(self):
        session = self.settings.sessions["rivet"]
        with patch.object(members.Roster, "is_active", return_value=True):
            for answer, word in ((ACCEPTED, "ready"), (Answer("refused", "off", written=True), "no_wake"),
                                 (Answer("refused", "busy", written=True), "ready"),
                                 (Answer("refused", "unavailable", written=True), "no_wake"), (ACCEPTED, "ready")):
                with self.subTest(answer=answer):
                    self.answer = answer
                    self.say(self.garden, "@rivet please look")
                    self.look(self.garden, seconds=600)
                    self.assertEqual(agents.state(session)["state"], word)
                    with store.transaction(self.garden) as tx:
                        pipeline.real_gates().triggers.cancel(tx, {"all": True}, "stopped")
            self.links["rivet"] = replace(self.links["rivet"], wake_socket=None)
            self.assertEqual(agents.state(session), {"state": "no_wake", "line": agents.LINES["no_wake"]})
        with patch.object(members.Roster, "is_active", return_value=False):
            self.assertEqual(agents.state(session)["state"], "not_running")


del RoomsCase


if __name__ == "__main__":
    unittest.main()
