"""The wake controller over the real store in a temporary folder, with a simulated clock and a fake endpoint.

The store, the rate counter, the fanout, the triggers, the wake ledger, the pipeline and the controller are the
real modules. The policy, the members, the mutes, the handoff call and the endpoint are stand-ins that
a test sets, so these tests hold while those modules are stubs and after they are built. A test makes each pass
itself (`tick`), except the tests of the thread. Only the test of `reachable` opens a socket, in its own folder.
All members, rooms and messages are invented.
"""

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room.room import (endpoint, fanout, images, members, mentions, mutes, pipeline, policy, store,
                              triggers, wake, wake_ledger)
from parlor_room.room.endpoint import Answer
from parlor_room.room.pipeline import Decision, PostContext, Principal, Refusal
from parlor_room.site_config import RoomConfig, RoomMember

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = json.loads((ROOT / "tests" / "fixtures" / "room_snapshot.json").read_text())

NOW = 1797724800.0
OPERATOR = Principal("operator", "operator")
OWNER_UID = 4242
REPEAT, STOP = wake.REPEAT_AFTER, wake.STOP_AFTER

SOCKETS = {"claude-a": "/nonexistent/claude-a.sock", "runner-7": "/nonexistent/runner.sock",
           "codex-c": "/nonexistent/codex-c.sock"}
# Four members: the room cap is 6 + 4 automatic wakes in 600 seconds. The last one has no wake socket.
ROSTER = (RoomMember("claude-a", "claude-a", "ab" * 32, SOCKETS["claude-a"]),
          RoomMember(None, "planner-b", "cd" * 32, SOCKETS["runner-7"], member_id="runner-7", kind="runner"),
          RoomMember("codex-c", "codex-c", "ef" * 32, SOCKETS["codex-c"]),
          RoomMember("gemini-d", "gemini-d", "0a" * 32))
CAP = 10
ROOM_IDS = ("desk", "den", "mail")

ACCEPTED = Answer("accepted", written=True)
BUSY = Answer("refused", "busy", written=True)
OFF = Answer("refused", "off", written=True)
UNCONFIRMED = Answer("refused", "unconfirmed", written=True)
NO_ANSWER = Answer("no_answer", written=True)


def automation(state="on", reason=None):
    """The key of the snapshot while nobody sleeps. These tests serve no socket."""
    return {"state": state, "reason": reason, "asleep": [], "reachable": False}


class Crash(BaseException):
    """The room stops here: nothing after the request runs."""


class WakeCase(unittest.TestCase):
    threaded = False  # the test runs the thread of the controller

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="room-wake-test-")
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        state = root / "state"
        state.mkdir(mode=0o700)
        self.ledger = state / "wake-ledger.jsonl"
        self.now = NOW
        self.count = 0
        self.active = {member.member_id for member in ROSTER}
        self.hidden = set()  # the members that a mute hides every message from
        self.paused = set()  # the members that the policy does not wake
        self.window_opens = 0  # the policy allows no wake before this time
        self.on_decide = None  # runs inside the gates of an attempt
        self.reply_answer = Decision(True)
        self.reply_asked = []
        self.handoffs = 0
        self.answer = ACCEPTED  # what the endpoint answers; a callable is called
        self.asked = []  # one dict for each request that reached the endpoint
        self.signals = []  # (room ID, member ID or None), as the controller was signalled
        self.order = []
        self.gates = pipeline.real_gates()
        wake.Controller.stop()
        nothing = lambda *args: None
        expire = triggers.expire
        stand_ins = [
            (store, "CLOCK", lambda: self.now),
            (pipeline, "CLOCK", lambda: self.now),
            (wake, "MONOTONIC", lambda: self.now),
            (members, "roster", lambda tx: tx.room.members),
            (members, "active", lambda tx, member_id: member_id in self.active),
            (members, "owner_uid", lambda tx, member_id: OWNER_UID),
            (mentions, "parse", lambda body, roster: [
                member.member_id for member in roster if "@" + member.handle in body]),
            (mentions, "whole_room", lambda body: "@everyone" in body),
            (images, "describe", lambda tx, seqs: {}),
            (mutes, "healthy", lambda tx: True),
            (mutes, "hides", self.hides),
            (mutes, "blocks_post", lambda tx, ctx: False),
            (policy, "healthy", lambda tx: True),
            (policy, "gate_pause", nothing),
            (policy, "gate_window", nothing),
            (policy, "gate_budget", nothing),
            (policy, "allows_handoff", lambda tx, ctx: self.handoffs),
            (policy, "summary", lambda tx: {"preset": "mentions", "paused": False, "working_life": 4 * 3600}),
            (policy, "allows_wake", self.allows_wake),
            (policy, "reply_allowed", self.reply_allowed),
            (triggers, "handoff", self.handoff),
            (triggers, "expire", lambda tx: self.order.append("expire") or expire(tx)),
            (endpoint, "ask", self.endpoint),
            (wake_ledger, "LEDGER", wake_ledger.Ledger()),
        ]
        if not self.threaded:
            stand_ins.append((wake.Controller, "signal", staticmethod(self.signalled)))
        for target, name, value in stand_ins:
            stand_in = patch.object(target, name, value)
            stand_in.start()
            self.addCleanup(stand_in.stop)
        wake_ledger.configure(str(self.ledger))
        self.addCleanup(store.configure, ())
        store.configure(tuple(
            RoomConfig(room_id, room_id.title(), str(root / "rooms" / f"{room_id}.sqlite3"),
                       f"/nonexistent/{room_id}.sock", ROSTER, waker="outside" if room_id == "mail" else "room")
            for room_id in ROOM_IDS))
        # Last, so that it runs first: no thread outlives the stand-ins or the folder.
        self.addCleanup(wake.Controller.stop)

    # The stand-ins.

    def signalled(self, room_id, member_id=None):
        self.signals.append((room_id, member_id))

    def hides(self, tx, member_id, message):
        self.order.append("hides")
        return member_id in self.hidden

    def allows_wake(self, tx, ctx):
        if ctx.member_id in self.paused:
            return Decision(False, "member_paused")
        if tx.now < self.window_opens:
            return Decision(False, "window", self.window_opens - tx.now)
        if self.on_decide is not None:
            self.on_decide(tx, ctx)
        return Decision(True)

    def reply_allowed(self, tx, member_id, source):
        self.reply_asked.append((member_id, source))
        return self.reply_answer

    def handoff(self, tx, consumed_trigger_id, stored, deliveries):
        """As design task 43 will: one handoff trigger for each member that the reply names."""
        sender = store.get(tx, stored.seq)["sender_id"]
        opened = (triggers.open(tx, delivery.member_id, stored.seq, sender, "handoff")
                  for delivery in deliveries if delivery.mentioned)
        return [trigger_id for trigger_id in opened if trigger_id]

    def endpoint(self, socket_path, owner_uid, word, request_id, cause=None, wake_id=None):
        """The fake endpoint. It notes the rows that another connection sees as `sending` for this request: they
        are committed, and no transaction of the room is open."""
        self.order.append("ask")
        self.asked.append({"at": self.now, "socket": socket_path, "uid": owner_uid, "word": word,
                           "id": request_id, "cause": cause, "wake": wake_id,
                           "sending": self.in_flight(request_id)})
        return self.answer() if callable(self.answer) else self.answer

    # What a test does and reads.

    def rows(self, sql, params=(), room="desk"):
        with store.transaction(room) as tx:
            return [dict(row) for row in tx.execute(sql, params)]

    def in_flight(self, attempt_id):
        found = []
        for room in ROOM_IDS:
            found += [row["trigger_id"] for row in self.rows(
                "SELECT trigger_id FROM wake_state WHERE state = 'sending' AND attempt_id = ?", (attempt_id,),
                room)]
        return found

    def say(self, body, room="desk"):
        """One operator message through the operator pipeline; return its `seq`."""
        self.count += 1
        # A device owner of its own for each message: the five posts a minute are not what these tests are about.
        ctx = PostContext(room, OPERATOR, f"{self.count:032x}", body, device_owner=f"device-{self.count}")
        return pipeline.operator_post(self.gates, ctx).seq

    def trigger_at(self, member_id, seq, room="desk"):
        found = self.rows("SELECT trigger_id FROM reply_triggers WHERE member_id = ? AND trigger_seq = ?",
                          (member_id, seq), room)
        return found[0]["trigger_id"] if found else None

    def ask(self, body="@claude-a please review the plan", member_id="claude-a", room="desk"):
        """An operator message; return the ID of the trigger that it opened for the member."""
        return self.trigger_at(member_id, self.say(body, room), room)

    def reply(self, trigger_id, member_id="claude-a", body="Reviewed.", room="desk"):
        """The socket verb `post`, through the member pipeline; return the `seq` of the reply."""
        self.count += 1
        ctx = PostContext(room, Principal(member_id, "agent"), f"{self.count:032x}", body, trigger_id=trigger_id)
        return pipeline.member_post(self.gates, ctx).seq

    def hand_to(self, member_id="codex-c", room="desk"):
        """`claude-a` is asked, woken, and names another member in its reply, with handoffs on. Return the handoff
        trigger of that member. No pass has looked at it yet."""
        self.handoffs = 5
        asked = self.ask(room=room)
        self.tick(room=room)
        seq = self.reply(asked, body=f"@{member_id} what do you think?", room=room)
        return self.trigger_at(member_id, seq, room)

    def read(self, member_id="claude-a", room="desk"):
        with store.transaction(room) as tx:
            return fanout.feed(tx, member_id, None, 20)

    def acknowledge(self, through, member_id="claude-a", room="desk"):
        with store.transaction(room) as tx:
            return fanout.ack(tx, member_id, through)

    def tick(self, seconds=0, room="desk", nudged=()):
        """Let `seconds` pass, then one pass of the controller of the room."""
        self.now += seconds
        wake.Controller.run(room, nudged)

    def states(self, room="desk"):
        return {row["trigger_id"]: row["state"] for row in self.rows("SELECT trigger_id, state FROM wake_state",
                                                                     room=room)}

    def row(self, trigger_id, room="desk"):
        return self.rows("SELECT * FROM wake_state WHERE trigger_id = ?", (trigger_id,), room)[0]

    def trigger(self, trigger_id, room="desk"):
        return self.rows("SELECT * FROM reply_triggers WHERE trigger_id = ?", (trigger_id,), room)[0]

    def times(self, member_id=None, since=NOW):
        """When the endpoint was asked, in seconds after `since`; for one member when it is named."""
        return [asked["at"] - since for asked in self.asked
                if member_id is None or asked["socket"] == SOCKETS[member_id]]

    def causes(self):
        return [asked["cause"] for asked in self.asked]

    def notices(self, room="desk"):
        return [row["body"] for row in self.rows("SELECT body FROM messages WHERE kind = 'notice' ORDER BY seq",
                                                 room=room)]

    def cap(self, room="desk"):
        """The automatic wakes that are charged to the room cap."""
        return self.rows("SELECT COUNT(*) AS charged FROM rate_buckets WHERE bucket = ?", (f"room_wake:{room}",),
                         room)[0]["charged"]

    def fill_cap(self, room="desk"):
        with store.transaction(room) as tx:
            for number in range(CAP):
                tx.execute("INSERT INTO rate_buckets (bucket, action_id, at) VALUES (?, ?, ?)",
                           (f"room_wake:{room}", f"{number:032x}", tx.now))

    def ledger_lines(self):
        return [json.loads(line) for line in self.ledger.read_text().splitlines()] if self.ledger.exists() else []

    def ledger_add(self, member_id, after=0, cause="auto", action="f0" * 16):
        """A line as another wake source of the account writes it, `after` seconds from now."""
        lines = self.ledger_lines() + [{"member": member_id, "action": action, "at": self.now + after,
                                        "cause": cause, "kind": "live", "source": "mailbox"}]
        self.ledger.write_text("".join(json.dumps(line) + "\n" for line in lines))
        self.ledger.chmod(0o600)

    def summary(self, room="desk"):
        with store.transaction(room) as tx:
            return wake.summary(tx)


class AttemptTests(WakeCase):
    def test_the_module_is_built(self):
        self.assertIs(wake.BUILT, True)

    def test_an_operator_mention_of_an_idle_member_is_sent_at_once(self):
        trigger_id = self.ask()
        # The post only signalled the controller.
        self.assertEqual((self.signals, self.asked), ([("desk", None)], []))
        self.tick()
        self.assertEqual(len(self.asked), 1)
        request = self.asked[0]
        self.assertEqual((request["socket"], request["uid"], request["word"], request["cause"], request["wake"]),
                         (SOCKETS["claude-a"], OWNER_UID, "wake", "operator", None))
        row = self.row(trigger_id)
        self.assertEqual((row["state"], row["attempt_id"], row["member_id"], row["borrowed"]),
                         ("sent", request["id"], "claude-a", 0))

    def test_sending_is_committed_before_the_endpoint_is_asked(self):
        trigger_id = self.ask()
        self.tick()
        self.assertEqual(self.asked[0]["sending"], [trigger_id])

    def test_a_second_mention_is_sent_10_seconds_after_the_first_wake(self):
        self.ask()
        self.tick()
        self.read()
        self.now += 4
        second = self.ask()
        self.tick()
        row = self.row(second)
        self.assertEqual((len(self.asked), row["state"], row["reason"], row["earliest"]),
                         (1, "deferred", "floor", NOW + 10))
        self.tick(5)
        self.assertEqual(len(self.asked), 1)
        self.tick(1)
        self.assertEqual((self.times(), self.causes()), ([0, 10], ["operator", "operator"]))
        self.assertEqual(self.row(second)["state"], "sent")

    def test_an_operator_caused_wake_leaves_the_room_cap_untouched(self):
        self.fill_cap()
        self.ask()
        self.tick()
        self.assertEqual((len(self.asked), self.cap()), (1, CAP))

    def test_a_trigger_that_opens_while_a_wake_is_open_causes_no_request(self):
        self.ask()
        self.tick()
        self.now += 3
        second = self.ask()
        self.tick()
        row = self.row(second)
        self.assertEqual((len(self.asked), row["state"], row["borrowed"], row["attempt_id"]),
                         (1, "sent", 1, self.asked[0]["id"]))
        # After 60 seconds the wake is no longer open, read or not.
        self.now += 60
        third = self.ask()
        self.tick()
        self.assertEqual((len(self.asked), self.row(third)["borrowed"]), (2, 0))

    def test_a_member_without_a_wake_socket_is_not_asked_and_keeps_its_place(self):
        trigger_id = self.ask("@gemini-d please look", "gemini-d")
        self.tick()
        row = self.row(trigger_id)
        self.assertEqual((self.asked, row["state"], row["reason"], row["earliest"]),
                         ([], "deferred", "unavailable", NOW + 15))
        self.assertEqual(self.ledger_lines(), [])

    def test_an_agents_post_wakes_only_for_a_trigger_that_a_handoff_opened(self):
        asked = self.ask()
        self.tick()
        self.signals.clear()
        # Handoffs are off: the name is text.
        self.reply(asked, body="@codex-c what do you think?")
        self.assertEqual(self.signals, [("desk", None)])
        self.tick()
        self.tick(60)
        self.assertEqual(len(self.asked), 1)
        # With handoffs on, the reply opens a trigger, and that trigger gets an automatic wake.
        handed = self.hand_to()
        self.tick()
        self.assertEqual(self.times("codex-c", self.now), [0])
        self.assertEqual((self.causes()[-1], self.row(handed)["state"], self.cap()), ("auto", "sent", 1))
        self.assertEqual(self.reply_asked[-1], ("codex-c", "handoff"))

    def test_a_pass_cancels_for_a_break_then_expires_then_asks(self):
        self.ask()
        self.order.clear()
        self.tick()
        order = self.order
        self.assertLess(order.index("hides"), order.index("expire"))
        self.assertLess(order.index("expire"), order.index("ask"))

    def test_everyone_asks_eight_members_in_one_pass_whatever_one_of_them_answers(self):
        roster = tuple(RoomMember(f"agent-{number}", f"agent-{number}", f"{number:064x}",
                                  f"/nonexistent/agent-{number}.sock") for number in range(8))
        database = self.ledger.parent.parent / "rooms" / "hall.sqlite3"
        store.configure((*(entry.room for entry in store.Database.configured.values()),
                         RoomConfig("hall", "Hall", str(database), "/nonexistent/hall.sock", roster)))
        self.active |= {member.member_id for member in roster}
        answers = iter([BUSY] + [ACCEPTED] * 7)
        self.answer = lambda: next(answers)
        seq = self.say("@everyone please answer", "hall")
        self.assertEqual((self.signals, self.asked), ([("hall", None)], []))
        self.tick(room="hall")
        # Nobody has read or replied, and the first member is busy: each of the others is asked all the same.
        self.assertEqual([asked["socket"] for asked in self.asked], [member.wake_socket for member in roster])
        self.assertEqual((self.times(), set(self.causes())), ([0] * 8, {"operator"}))
        self.assertEqual([self.row(self.trigger_at(member.member_id, seq, "hall"), "hall")["state"]
                          for member in roster], ["deferred"] + ["sent"] * 7)
        # The floor of each member was charged once, and the room cap not at all.
        self.assertEqual([line["member"] for line in self.ledger_lines()],
                         [member.member_id for member in roster[1:]])
        self.assertEqual(self.cap("hall"), 0)

    def test_an_active_planned_break_cancels_open_triggers_before_waking(self):
        trigger_id = self.ask()
        self.hidden.add("claude-a")
        self.tick()
        found = self.trigger(trigger_id)
        self.assertEqual((self.asked, found["state"], found["reason"]), ([], "cancelled", "muted"))
        self.assertEqual(self.ledger_lines(), [])

    def test_a_paused_member_is_not_woken_while_the_others_are(self):
        self.paused.add("claude-a")
        seq = self.say("@claude-a and @codex-c please look")
        self.tick()
        self.assertEqual([asked["socket"] for asked in self.asked], [SOCKETS["codex-c"]])
        row = self.row(self.trigger_at("claude-a", seq))
        self.assertEqual((row["state"], row["reason"], row["earliest"]),
                         ("deferred", "member_paused", NOW + wake.DEFAULT_LOOK))

    def test_the_end_of_a_window_sends_one_wake_for_all_triggers_of_a_member(self):
        self.window_opens = NOW + 600
        first = self.ask()
        self.tick()
        self.now += 5
        second = self.ask()
        self.tick()
        self.assertEqual((self.asked, self.ledger_lines()), ([], []))
        self.assertEqual([self.row(trigger_id)["earliest"] for trigger_id in (first, second)], [NOW + 600] * 2)
        self.assertEqual(self.row(first)["reason"], "window")
        self.tick(594)
        self.assertEqual(self.asked, [])
        self.tick(1)
        self.tick(30)
        self.assertEqual(self.times(), [600])
        self.assertEqual(self.states(), {first: "sent", second: "sent"})
        self.assertEqual(self.row(first)["attempt_id"], self.row(second)["attempt_id"])

    def test_a_wake_for_a_member_without_a_reply_left_waits_for_the_next_permitted_reply(self):
        self.reply_answer = Decision(False, "reply_limit", 40.0)
        trigger_id = self.ask()
        self.tick()
        row = self.row(trigger_id)
        self.assertEqual((self.asked, row["state"], row["reason"], row["earliest"]),
                         ([], "deferred", "reply_limit", NOW + 40))
        self.assertEqual((self.reply_asked, self.ledger_lines()), ([("claude-a", "mention")], []))
        self.reply_answer = Decision(True)
        self.tick(39)
        self.assertEqual(self.asked, [])
        self.tick(1)
        self.assertEqual(self.times(), [40])

    def test_no_attempt_is_made_for_a_trigger_that_is_cancelled_inside_the_gates(self):
        self.ask()
        self.on_decide = lambda tx, ctx: triggers.cancel(tx, {"member": ctx.member_id}, "stopped")
        self.tick()
        # Nobody was asked, nothing is `sending`, and the charge of the attempt was given back.
        self.assertEqual((self.asked, self.states(), self.ledger_lines()), ([], {}, []))


class LimitTests(WakeCase):
    def test_the_members_wake_limit_holds_across_two_wake_sources(self):
        self.ledger_add("claude-a", after=-4)
        trigger_id = self.ask()
        self.tick()
        row = self.row(trigger_id)
        self.assertEqual((self.asked, row["state"], row["reason"], row["earliest"]),
                         ([], "deferred", "floor", NOW + 6))
        self.tick(6)
        self.assertEqual(self.times(), [6])
        self.assertEqual([line["source"] for line in self.ledger_lines()], ["mailbox", "room:desk"])

    def test_a_handoff_waits_for_the_300_second_rule_and_an_operator_mention_does_not(self):
        handed = self.hand_to()
        for seconds in (100, 50):
            self.ledger_add("codex-c", after=-seconds, action=f"{seconds:032x}")
        self.tick()
        row = self.row(handed)
        self.assertEqual((len(self.asked), row["state"], row["reason"], row["earliest"]),
                         (1, "deferred", "floor", self.now + 200))
        self.assertEqual(self.cap(), 0)
        mention = self.ask("@codex-c please look", "codex-c")
        self.tick()
        self.assertEqual((self.times("codex-c"), self.causes()[-1]), ([0], "operator"))
        self.assertEqual((self.row(handed)["state"], self.row(mention)["state"], self.cap()), ("sent", "sent", 0))

    def test_a_full_room_cap_defers_an_automatic_wake_and_gives_the_floor_back(self):
        handed = self.hand_to()
        self.fill_cap()
        self.tick()
        row = self.row(handed)
        self.assertEqual((len(self.asked), row["state"], row["reason"], row["earliest"]),
                         (1, "deferred", "room_cap", NOW + 600))
        self.assertNotIn("codex-c", [line["member"] for line in self.ledger_lines()])
        # A wake that the operator causes has no room cap.
        self.ask("@planner-b please plan", "runner-7")
        self.tick()
        self.assertEqual((len(self.asked), self.causes()[-1]), (2, "operator"))
        self.tick(600)
        self.assertEqual((self.times("codex-c"), self.causes()[-1], self.row(handed)["state"]),
                         ([600], "auto", "sent"))

    def test_two_rooms_keep_separate_caps_and_share_one_member_limit(self):
        self.ask()
        self.tick()
        self.read()
        self.now += 3
        second = self.ask(room="den")
        self.tick(room="den")
        row = self.row(second, "den")
        self.assertEqual((len(self.asked), row["reason"], row["earliest"]), (1, "floor", NOW + 10))
        self.tick(7, room="den")
        self.assertEqual(self.times(), [0, 10])
        # The cap of one room is full; an automatic wake in the other room goes.
        self.fill_cap("desk")
        self.now += 60
        handed = self.hand_to(room="den")
        self.tick(room="den")
        self.assertEqual((self.row(handed, "den")["state"], self.causes()[-1]), ("sent", "auto"))
        self.assertEqual((self.cap("desk"), self.cap("den")), (CAP, 1))

    def test_a_ledger_time_in_the_future_delays_by_one_window_and_no_more(self):
        self.ledger_add("claude-a", after=3600)
        trigger_id = self.ask()
        self.tick()
        row = self.row(trigger_id)
        self.assertEqual((self.asked, row["reason"], row["earliest"]), ([], "floor", NOW + 10))
        self.tick(10)
        self.assertEqual(self.times(), [10])

    def test_a_clock_that_was_set_back_delays_the_repeat_by_one_window_and_no_more(self):
        trigger_id = self.ask()
        self.tick()
        self.now -= 3600
        self.tick()
        self.tick(REPEAT - 1)
        self.assertEqual(len(self.asked), 1)
        # The ledger corrects its own line at this look, which costs the 10 seconds of the floor.
        self.tick(1)
        self.tick(10)
        self.assertEqual((len(self.asked), self.row(trigger_id)["state"]), (2, "repeated"))


class AnswerTests(WakeCase):
    def test_after_busy_the_looks_come_after_5_10_20_and_30_seconds(self):
        self.answer = BUSY
        trigger_id = self.ask()
        for _ in range(71):
            self.tick()
            self.now += 1
        self.assertEqual(self.times(), [0, 5, 15, 35, 65])
        self.assertEqual(set(self.causes()), {"operator"})
        row = self.row(trigger_id)
        self.assertEqual((row["state"], row["reason"]), ("deferred", "busy"))
        # A wake that came back `busy` used no place in any limit.
        self.assertEqual(self.ledger_lines(), [])

    def test_after_busy_an_idle_note_causes_the_attempt_in_the_same_second(self):
        self.answer = BUSY
        trigger_id = self.ask()
        self.tick()
        self.answer = ACCEPTED
        self.signals.clear()
        wake.nudge("desk", "claude-a")
        self.assertEqual(self.signals, [("desk", "claude-a")])
        self.tick(nudged=("claude-a",))
        self.assertEqual((self.times(), self.row(trigger_id)["state"]), ([0, 0], "sent"))
        # A second note inside 5 seconds causes no pass of its own, and the next pass of the timer has it.
        wake.nudge("desk", "claude-a")
        self.assertEqual((len(self.signals), wake.Controller.of("desk").nudged), (1, {"claude-a"}))
        self.now += 5
        wake.nudge("desk", "claude-a")
        self.assertEqual(len(self.signals), 2)

    def test_a_note_with_no_waiting_wake_does_nothing(self):
        self.ask()
        self.tick()
        self.tick(nudged=("claude-a", "codex-c"))
        self.assertEqual(len(self.asked), 1)

    def test_a_busy_automatic_wake_is_asked_again_no_sooner_than_30_seconds_later(self):
        handed = self.hand_to()
        self.answer = BUSY
        start = self.now
        for _ in range(301):
            self.tick()
            self.now += 1
        # Eleven clean "no" answers: each gave the floor and the cap back.
        self.assertEqual(self.times("codex-c", start), list(range(0, 301, 30)))
        self.assertEqual(set(self.causes()[1:]), {"auto"})
        self.assertEqual(self.cap(), 0)
        self.assertEqual([line["member"] for line in self.ledger_lines()], ["claude-a"])
        self.answer = ACCEPTED
        self.tick(29)
        self.assertEqual((self.row(handed)["state"], self.cap()), ("sent", 1))

    def test_a_clean_no_never_clears_the_line_of_a_newer_wake(self):
        self.hand_to()

        def busy_while_another_source_wakes():
            self.ledger_add("codex-c")
            return BUSY

        self.answer = busy_while_another_source_wakes
        self.tick()
        self.assertEqual([(line["member"], line["source"]) for line in self.ledger_lines()],
                         [("claude-a", "room:desk"), ("codex-c", "mailbox")])

    def test_after_off_for_an_ask_of_everyone_the_looks_come_every_15_seconds(self):
        self.active = {"claude-a"}
        trigger_id = self.ask("@everyone please answer")
        self.answer = OFF
        for _ in range(101):
            self.tick()
            self.now += 1
        self.assertEqual(self.times(), [0, 15, 30, 45, 60])
        self.assertEqual(set(self.causes()), {"operator"})
        row = self.row(trigger_id)
        self.assertEqual((row["state"], row["reason"], row["earliest"]), ("deferred", "off", NOW + 360))

    def test_uncertain_is_never_sent_again_and_a_new_mention_gets_its_own_wake(self):
        self.answer = UNCONFIRMED
        first = self.ask()
        self.tick()
        self.assertEqual(self.row(first)["state"], "uncertain")
        # The charge stays.
        self.assertEqual(len(self.ledger_lines()), 1)
        self.answer = ACCEPTED
        for seconds in (5, 30, 300, REPEAT):
            self.tick(seconds)
            self.tick(nudged=("claude-a",))
        self.assertEqual(len(self.asked), 1)
        second = self.ask()
        self.tick()
        self.assertEqual((len(self.asked), self.states()), (2, {first: "uncertain", second: "sent"}))
        self.assertNotEqual(self.asked[0]["id"], self.asked[1]["id"])

    def test_a_request_with_no_answer_keeps_its_charges(self):
        handed = self.hand_to()
        self.answer = NO_ANSWER
        self.tick()
        self.assertEqual((self.row(handed)["state"], self.cap()), ("uncertain", 1))
        self.assertIn("codex-c", [line["member"] for line in self.ledger_lines()])
        self.answer = ACCEPTED
        self.tick(600)
        self.assertEqual(len(self.times("codex-c")), 1)


class NudgeTests(WakeCase):
    """The operator's press, `wake.nudge(..., by_operator=True)`."""

    def press(self, member_id="claude-a"):
        return wake.nudge("desk", member_id, by_operator=True)

    def refused(self, member_id="claude-a"):
        with self.assertRaises(Refusal) as caught:
            self.press(member_id)
        return caught.exception.code, caught.exception.error

    def test_a_press_makes_one_fresh_attempt_after_a_wake_that_nobody_read(self):
        for answer, state in ((ACCEPTED, "sent"), (UNCONFIRMED, "uncertain")):
            with self.subTest(state=state):
                self.asked.clear()
                self.answer = answer
                trigger_id = self.ask("@codex-c please look", "codex-c")
                self.tick()
                self.assertEqual(self.row(trigger_id)["state"], state)
                self.now += wake.OPEN_SECONDS
                self.answer = ACCEPTED
                self.assertEqual([self.press("codex-c"), self.press("codex-c")], [{"state": "sent"}] * 2)
                self.tick()
                self.tick()
                self.assertEqual((len(self.asked), self.causes()[-1]), (2, "operator"))
                self.assertEqual(self.press("codex-c"), {"state": "later", "retry_after": wake.OPEN_SECONDS})
                self.read("codex-c")
                self.now += wake.OPEN_SECONDS

    def test_a_draft_or_a_running_turn_is_busy_and_the_wake_still_comes(self):
        self.answer = BUSY
        trigger_id = self.ask()
        self.tick()
        self.assertEqual(self.press(), {"state": "busy"})
        self.assertEqual(self.signals[-1], ("desk", "claude-a"))
        self.answer = ACCEPTED
        self.tick(nudged=("claude-a",))
        self.assertEqual((len(self.asked), self.row(trigger_id)["state"]), (2, "sent"))
        self.now += wake.OPEN_SECONDS
        with patch.object(members, "summary", lambda tx: [{"id": "claude-a", "running": True}]):
            self.assertEqual(self.press(), {"state": "busy"})

    def test_the_floor_and_a_closed_window_answer_later(self):
        self.ledger_add("claude-a", after=-4)
        self.ask()
        self.assertEqual(self.press(), {"state": "later", "retry_after": 6})
        self.window_opens = self.now + 600
        self.assertEqual(self.press(), {"state": "later", "retry_after": 600})
        self.assertEqual(self.asked, [])

    def test_without_an_unread_ask_there_is_nothing_to_wake_for(self):
        self.assertEqual(self.press(), {"state": "nothing"})
        self.say("Good morning.")
        self.assertEqual(self.press(), {"state": "nothing"})
        self.ask()
        self.read()
        self.signals.clear()
        self.assertEqual((self.press(), self.signals), ({"state": "nothing"}, []))

    def test_a_member_that_may_not_or_cannot_be_woken_is_refused(self):
        self.say("@everyone please answer")
        self.signals.clear()
        self.hidden.add("claude-a")
        self.paused.add("codex-c")
        self.assertEqual({member_id: self.refused(member_id) for member_id in (
            "claude-a", "codex-c", "gemini-d", "nobody-z")}, {
            "claude-a": (409, "muted"), "codex-c": (409, "member_paused"), "gemini-d": (503, "unavailable"),
            "nobody-z": (404, "unknown_member")})
        self.assertEqual(self.signals, [])


class ReminderTests(WakeCase):
    def test_one_repeat_at_30_minutes_then_a_notice_and_stopped_15_minutes_later(self):
        trigger_id = self.ask()
        self.tick()
        self.tick(REPEAT - 1)
        self.assertEqual(len(self.asked), 1)
        self.tick(1)
        self.assertEqual((self.times(), self.causes()), ([0, REPEAT], ["operator", "auto"]))
        self.assertEqual((self.row(trigger_id)["state"], self.cap()), ("repeated", 1))
        self.tick(STOP - 1)
        self.assertEqual((self.row(trigger_id)["state"], self.notices()), ("repeated", []))
        self.assertEqual(self.summary()["automation"], automation())
        self.tick(1)
        self.assertEqual(self.row(trigger_id)["state"], "stopped")
        self.assertEqual(self.notices(), ["Wakes stopped for @claude-a: no response."])
        self.assertEqual(self.summary()["automation"], automation("stopped", "no_response"))
        self.tick(60)
        self.tick(nudged=("claude-a",))
        self.assertEqual((len(self.asked), len(self.notices())), (2, 1))

    def test_a_read_alone_does_not_stop_the_repeat(self):
        self.ask()
        self.tick()
        self.read()
        self.tick(REPEAT)
        self.assertEqual(len(self.asked), 2)

    def test_an_ack_that_covers_the_trigger_stops_the_repeat(self):
        seq = self.say("@claude-a please review the plan")
        trigger_id = self.trigger_at("claude-a", seq)
        self.tick()
        self.read()
        self.assertEqual(self.acknowledge(seq)["acked_through"], seq)
        self.tick(REPEAT)
        self.tick(STOP)
        self.assertEqual((len(self.asked), self.row(trigger_id)["state"], self.notices()), (1, "sent", []))

    def test_an_earlier_ack_keeps_the_reminder(self):
        earlier = self.say("Good morning.")
        self.ask()
        self.tick()
        self.read()
        self.assertEqual(self.acknowledge(earlier)["acked_through"], earlier)
        self.tick(REPEAT)
        self.assertEqual(len(self.asked), 2)

    def test_a_runner_member_gets_no_repeat(self):
        trigger_id = self.ask("@planner-b please plan", "runner-7")
        self.tick()
        self.assertEqual((self.asked[0]["socket"], self.ledger_lines()[0]["kind"]), (SOCKETS["runner-7"], "runner"))
        self.tick(REPEAT - 1)
        self.assertEqual(self.row(trigger_id)["state"], "sent")
        self.tick(1)
        self.assertEqual((len(self.asked), self.row(trigger_id)["state"]), (1, "stopped"))
        self.assertEqual(self.notices(), ["Wakes stopped for @planner-b: no response."])

    def test_a_stopped_member_gets_no_automatic_wake_until_the_operator_mentions_it(self):
        stopped = self.ask("@codex-c please look", "codex-c")
        self.tick()
        self.tick(REPEAT)
        self.tick(STOP)
        self.assertEqual((len(self.asked), self.row(stopped)["state"]), (2, "stopped"))
        handed = self.hand_to()
        self.tick()
        row = self.row(handed)
        self.assertEqual((len(self.asked), row["state"], row["reason"]), (3, "deferred", "stopped"))
        mention = self.ask("@codex-c are you there?", "codex-c")
        self.tick()
        self.assertEqual((len(self.asked), self.causes()[-1]), (4, "operator"))
        self.assertEqual(self.states()[handed], "sent")
        self.assertEqual(self.states()[mention], "sent")
        self.assertEqual(self.summary()["automation"], automation())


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


OFFER = endpoint.Offered("refused", "busy", None, True)
UNKNOWN = Answer("refused", "unknown", written=True)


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
