"""The room skeleton: the gate order of each pipeline, every stub, the `room` block and the start check.

Every pipeline runs over the fakes of tests/room_fakes.py. All sessions, members and messages are invented, and
no test opens a database, a member socket or a wake endpoint.
"""

import contextlib
import inspect
import io
import json
import re
import tempfile
import tomllib
import unittest
from contextlib import ExitStack
from importlib import import_module
from pathlib import Path
from unittest.mock import patch

from parlor_room import config_store, room, sessions
from parlor_room.room import (api, cli, fanout, members, mentions, mutes, pipeline, policy, rate, settings_api,
                              store, triggers, wake, wake_ledger, wake_owner)
from parlor_room.room.pipeline import (Decision, Message, PostContext, Principal, Refusal, Stored, WakeAnswer,
                                       WakeContext)
from parlor_room.server import Server, main
from parlor_room.sessions import Session, Settings
from parlor_room.site_config import RoomConfig, RoomMember, load_site_config, parse_room

from room_fakes import AGENT_A, AGENT_B, FAKES, OPERATOR, FakeRoom, RoomRecord

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "ab" * 32
IMAGE = "5f" * 16
ACTION_KEY = "k-" + "ca" * 16

OPERATOR_ORDER = ["store.begin", "store.find_duplicate", "rate.charge", "store.append", "fanout.stage",
                  "store.commit", "wake.consider"]
# The same with an image, in a message that asks both members with `@everyone`.
OPERATOR_FULL_ORDER = ["store.begin", "store.find_duplicate", "rate.charge", "store.append", "images.attach",
                       "fanout.stage", "triggers.open", "triggers.open", "store.commit", "wake.consider"]
MEMBER_ORDER = ["store.begin", "store.find_duplicate", "policy.healthy", "mutes.healthy", "triggers.healthy",
                "rate.healthy", "members.active", "policy.gate_pause", "mutes.blocks_post", "policy.gate_window",
                "triggers.consume", "policy.gate_budget", "store.append", "fanout.stage",
                "policy.allows_handoff", "store.commit", "wake.consider"]
WORKING_ORDER = ["store.begin", "store.find_duplicate", "members.active", "policy.gate_pause", "policy.gate_window",
                 "triggers.working", "store.append", "fanout.stage", "store.commit"]
DECLINE_ORDER = ["store.begin", "members.active", "triggers.decline", "store.commit", "wake.consider"]
WAKE_DECISION_ORDER = ["store.begin", "policy.allows_wake", "policy.reply_allowed", "mutes.hides",
                       "wake_ledger.charge", "members.roster", "rate.charge", "wake.record", "store.commit"]
# An operator-caused wake has no room cap.
OPERATOR_WAKE_ORDER = [call for call in WAKE_DECISION_ORDER if call not in ("members.roster", "rate.charge")]


# An invented time for the clock of the pipeline.
CLOCK_NOW = 1797724860.0


def operator_ctx(client_msg_id="c1" * 16, body="@claude-a please review the plan", sender=OPERATOR, **fields):
    return PostContext("desk", sender, client_msg_id, body, device_owner="device-1", **fields)


def member_ctx(fakes, client_msg_id="c2" * 16, body="Reviewed. Two notes follow.", sender=AGENT_A, **fields):
    """A reply of an agent to a trigger that is open for it, opened by message 412."""
    return PostContext("desk", sender, client_msg_id, body, trigger_id=fakes.triggers.add(sender.member_id, 412),
                       **fields)


def wake_ctx(member_id="claude-a", attempt_id="a1" * 16, **fields):
    return WakeContext("desk", member_id, attempt_id, messages=("message 412",), **fields)


def is_stub(test, *modules):
    """Skip a test of a stub's behavior when a module it tests is built: its own tests then say what it does."""
    for module in modules:
        if module.BUILT is True:
            test.skipTest(f"{module.__name__.rpartition('.')[2]} is built")


class OperatorPostTests(unittest.TestCase):
    def setUp(self):
        self.fakes = FakeRoom()

    def test_the_gates_run_in_the_fixed_order(self):
        stored = pipeline.operator_post(self.fakes, operator_ctx())
        self.assertEqual(self.fakes.calls, OPERATOR_ORDER)
        self.assertEqual(stored, Stored(1, f"{1:032x}"))
        # The transaction and the wake signal are those of the room of the post.
        self.assertEqual(self.fakes.log[0], ("store.begin", ("desk",)))
        self.assertEqual(self.fakes.log[-1], ("wake.consider", ("desk", 1)))
        self.assertEqual(self.fakes.wake.considered, [("desk", 1)])
        message = self.fakes.store.messages[0][1]
        self.assertEqual((message.sender_id, message.sender_role, message.kind, message.trigger_id),
                         ("operator", "operator", "message", None))

    def test_the_charge_is_five_per_minute_for_the_device_owner(self):
        for number in range(5):
            pipeline.operator_post(self.fakes, operator_ctx(client_msg_id=f"{number:032x}"))
        charges = [args for name, args in self.fakes.log if name == "rate.charge"]
        self.assertEqual(charges[0], ("human_post:device-1", f"{0:032x}", 5, 60))
        self.fakes.clear()
        with self.assertRaises(Refusal) as caught:
            pipeline.operator_post(self.fakes, operator_ctx(client_msg_id=f"{5:032x}"))
        refusal = caught.exception
        self.assertEqual((refusal.code, refusal.error, refusal.retry_after), (429, "rate_limited", 7))
        # Nothing after the full window ran: no message, no delivery, no wake.
        self.assertEqual(self.fakes.calls, ["store.begin", "store.find_duplicate", "rate.charge",
                                            "rate.retry_after", "store.rollback"])
        self.assertEqual(len(self.fakes.store.messages), 5)
        self.assertEqual(len(self.fakes.wake.considered), 5)

    def test_a_repeat_returns_the_stored_message_and_stops(self):
        first = pipeline.operator_post(self.fakes, operator_ctx())
        self.fakes.clear()
        self.assertEqual(pipeline.operator_post(self.fakes, operator_ctx()), first)
        self.assertEqual(self.fakes.calls, ["store.begin", "store.find_duplicate", "store.commit"])
        self.assertEqual(len(self.fakes.store.messages), 1)
        self.assertEqual(self.fakes.wake.considered, [("desk", 1)])

    def test_the_wake_is_considered_only_after_the_commit(self):
        # FakeWake.consider fails the test when a transaction is open.
        pipeline.operator_post(self.fakes, operator_ctx())
        calls = self.fakes.calls
        self.assertLess(calls.index("store.commit"), calls.index("wake.consider"))

    def test_an_operator_mention_opens_its_trigger_inside_the_transaction(self):
        self.fakes.fanout.mentioned = ["claude-a"]
        pipeline.operator_post(self.fakes, operator_ctx())
        calls = self.fakes.calls
        self.assertLess(calls.index("fanout.stage"), calls.index("triggers.open"))
        self.assertLess(calls.index("triggers.open"), calls.index("store.commit"))
        self.assertEqual(list(self.fakes.triggers.states.values()), ["open"])

    def test_a_refused_message_stores_nothing_and_wakes_nobody(self):
        self.fakes.store.refuse["append"] = Refusal(422, "invalid_message")
        with self.assertRaises(Refusal) as caught:
            pipeline.operator_post(self.fakes, operator_ctx(body="\x00"))
        self.assertEqual((caught.exception.code, caught.exception.error), (422, "invalid_message"))
        self.assertEqual(self.fakes.calls[-1], "store.rollback")
        self.assertNotIn("wake.consider", self.fakes.calls)
        # The charge of the refused post rolled back with it.
        self.assertEqual(self.fakes.rate.charges["human_post:device-1"], [])

    def test_a_failing_wake_signal_does_not_fail_the_stored_post(self):
        self.fakes.wake.refuse["consider"] = RuntimeError("invented")
        self.assertEqual(pipeline.operator_post(self.fakes, operator_ctx()).seq, 1)
        self.assertEqual(len(self.fakes.store.messages), 1)

    def test_an_image_and_everyone_have_their_places_in_the_order(self):
        self.fakes.mentions.whole = True
        ctx = operator_ctx(body="@everyone please answer", image=IMAGE)
        stored = pipeline.operator_post(self.fakes, ctx)
        self.assertEqual(self.fakes.calls, OPERATOR_FULL_ORDER)
        self.assertEqual(dict(self.fakes.log)["images.attach"], (IMAGE, stored, OPERATOR))
        # Each member is asked by a mention, and one signal follows for all of them.
        self.assertEqual([args for name, args in self.fakes.log if name == "triggers.open"],
                         [(member_id, stored.seq, "operator", "mention") for member_id in ("claude-a", "gemini-b")])
        # A repeat of the post opens nothing.
        self.fakes.clear()
        self.assertEqual(pipeline.operator_post(self.fakes, ctx), stored)
        self.assertEqual(self.fakes.calls, ["store.begin", "store.find_duplicate", "store.commit"])
        self.assertEqual(len(self.fakes.triggers.states), 2)

    def test_the_standing_is_the_kind_of_the_room(self):
        for kind in ("local", "shared"):
            with self.subTest(kind=kind):
                fakes = FakeRoom()
                fakes.store.configure((RoomRecord("desk", "Desk", "/nonexistent/desk.sqlite3",
                                                  "/nonexistent/desk.sock", (), kind=kind),))
                pipeline.operator_post(fakes, operator_ctx())
                self.assertEqual(fakes.store.messages[0][1].standing, kind)

    def test_a_refused_image_delivery_or_trigger_rolls_the_post_back(self):
        for module, call, refusal in (("images", "attach", Refusal(422, "invalid_image")),
                                      ("fanout", "stage", Refusal(503, "policy_unavailable")),
                                      ("triggers", "open", Refusal(503, "policy_unavailable"))):
            with self.subTest(call=f"{module}.{call}"):
                fakes = FakeRoom()
                fakes.mentions.whole = True
                fakes.fanout.mentioned = ["claude-a"]
                getattr(fakes, module).refuse[call] = refusal
                with self.assertRaises(Refusal) as caught:
                    pipeline.operator_post(fakes, operator_ctx(image=IMAGE))
                self.assertIs(caught.exception, refusal)
                self.assertEqual(fakes.calls[-2:], [f"{module}.{call}", "store.rollback"])
                # Nothing is left: no message, image, delivery, trigger or charge, and no wake.
                self.assertEqual((fakes.store.messages, fakes.images.attached, fakes.fanout.staged,
                                  fakes.triggers.states, fakes.wake.considered), ([], [], [], {}, []))
                self.assertEqual(fakes.rate.charges["human_post:device-1"], [])

    def test_only_an_operator_enters(self):
        for sender in (AGENT_A, Principal("operator", "agent"), Principal("claude-a", "")):
            with self.subTest(sender=sender), self.assertRaises(Refusal) as caught:
                pipeline.operator_post(self.fakes, operator_ctx(sender=sender))
            self.assertEqual((caught.exception.code, caught.exception.error), (403, "member_auth_refused"))
        self.assertEqual(self.fakes.calls, [])


class MemberPostTests(unittest.TestCase):
    def setUp(self):
        self.fakes = FakeRoom()

    def refused(self, ctx, code, error, last_gate, retry_after=None):
        """The post is refused at `last_gate`: no later gate ran and the transaction rolled back."""
        with self.assertRaises(Refusal) as caught:
            pipeline.member_post(self.fakes, ctx)
        refusal = caught.exception
        self.assertEqual((refusal.code, refusal.error, refusal.retry_after), (code, error, retry_after))
        self.assertEqual(self.fakes.calls,
                         MEMBER_ORDER[:MEMBER_ORDER.index(last_gate) + 1] + ["store.rollback"])
        self.assertEqual(self.fakes.store.messages, [])
        self.assertEqual(self.fakes.fanout.staged, [])
        self.assertEqual(self.fakes.wake.considered, [])

    def test_the_gates_run_in_the_fixed_order(self):
        ctx = member_ctx(self.fakes)
        stored = pipeline.member_post(self.fakes, ctx)
        self.assertEqual(self.fakes.calls, MEMBER_ORDER)
        self.assertEqual(self.fakes.log[0], ("store.begin", ("desk",)))
        self.assertEqual(stored.seq, 1)
        message = self.fakes.store.messages[0][1]
        self.assertEqual((message.sender_id, message.sender_role, message.trigger_id),
                         ("claude-a", "agent", ctx.trigger_id))
        self.assertEqual(self.fakes.triggers.states[ctx.trigger_id], "consumed")

    def test_with_handoffs_off_a_member_post_opens_no_trigger(self):
        # Even when the reply names another agent. An unclear answer of the policy counts as off.
        for handoffs in (0, -1, None, True, "2"):
            with self.subTest(handoffs=handoffs):
                self.fakes = FakeRoom()
                self.fakes.policy.handoffs = handoffs
                self.fakes.fanout.mentioned = ["gemini-b"]
                pipeline.member_post(self.fakes, member_ctx(self.fakes, body="@gemini-b what do you think?"))
                self.assertEqual(self.fakes.calls, MEMBER_ORDER)
                staged = next(args for name, args in self.fakes.log if name == "fanout.stage")
                self.assertEqual(staged[1].role, "agent")
                self.assertEqual(list(self.fakes.triggers.states.values()), ["consumed"])

    def test_with_handoffs_on_the_reply_is_handed_to_the_triggers(self):
        self.fakes.policy.handoffs = 2
        ctx = member_ctx(self.fakes, body="@gemini-b what do you think?")
        stored = pipeline.member_post(self.fakes, ctx)
        place = MEMBER_ORDER.index("policy.allows_handoff") + 1
        self.assertEqual(self.fakes.calls, MEMBER_ORDER[:place] + ["triggers.handoff"] + MEMBER_ORDER[place:])
        trigger_id, handed, deliveries = dict(self.fakes.log)["triggers.handoff"]
        self.assertEqual((trigger_id, handed), (ctx.trigger_id, stored))
        self.assertEqual([delivery.member_id for delivery in deliveries], ["gemini-b"])

    def test_the_wake_is_considered_only_after_the_commit(self):
        pipeline.member_post(self.fakes, member_ctx(self.fakes))
        self.assertEqual(self.fakes.calls.count("wake.consider"), 1)
        self.assertEqual(self.fakes.calls[-2:], ["store.commit", "wake.consider"])
        self.assertEqual(self.fakes.wake.considered, [("desk", 1)])

    def test_a_failing_wake_signal_does_not_fail_the_stored_reply(self):
        self.fakes.wake.refuse["consider"] = RuntimeError("invented")
        self.assertEqual(pipeline.member_post(self.fakes, member_ctx(self.fakes)).seq, 1)
        self.assertEqual(len(self.fakes.store.messages), 1)

    def test_everyone_from_an_agent_is_text(self):
        self.fakes.mentions.whole = True
        self.fakes.policy.handoffs = 5
        ctx = member_ctx(self.fakes, body="@everyone please answer")
        pipeline.member_post(self.fakes, ctx)
        self.assertNotIn("mentions.whole_room", self.fakes.calls)
        self.assertNotIn("triggers.open", self.fakes.calls)
        # The handoff gets the delivery records of the fanout: nobody is named in them.
        _, _, deliveries = dict(self.fakes.log)["triggers.handoff"]
        self.assertEqual([delivery.mentioned for delivery in deliveries], [False])
        self.assertEqual(self.fakes.triggers.states, {ctx.trigger_id: "consumed"})

    def test_the_reply_keeps_its_outcome_and_its_reference(self):
        ctx = member_ctx(self.fakes, outcome="uncertain", outcome_key=ACTION_KEY, ref_kind="mail", ref_id="t-4821a")
        pipeline.member_post(self.fakes, ctx)
        message = self.fakes.store.messages[0][1]
        self.assertEqual((message.kind, message.outcome, message.outcome_key, message.ref_kind, message.ref_id),
                         ("message", "uncertain", ACTION_KEY, "mail", "t-4821a"))
        # An agent's message never has a standing.
        self.assertIsNone(message.standing)

    def test_a_failure_after_the_reply_is_stored_rolls_it_back(self):
        self.fakes.policy.handoffs = 1
        for module, call in (("fanout", "stage"), ("policy", "allows_handoff"), ("triggers", "handoff")):
            with self.subTest(call=call):
                fake = getattr(self.fakes, module)
                fake.refuse[call] = Refusal(503, "policy_unavailable")
                ctx = member_ctx(self.fakes)
                with self.assertRaises(Refusal):
                    pipeline.member_post(self.fakes, ctx)
                self.assertEqual(self.fakes.calls[-2:], [f"{module}.{call}", "store.rollback"])
                self.assertEqual((self.fakes.store.messages, self.fakes.wake.considered), ([], []))
                self.assertEqual(self.fakes.triggers.states[ctx.trigger_id], "open")
                fake.refuse.clear()

    def test_a_check_that_cannot_run_refuses(self):
        for name in ("policy", "mutes", "triggers", "rate"):
            for value in (False, None, "yes"):
                with self.subTest(module=name, healthy=value):
                    self.fakes = FakeRoom()
                    getattr(self.fakes, name).healthy_value = value
                    self.refused(member_ctx(self.fakes), 503, "policy_unavailable", f"{name}.healthy")

    def test_a_health_check_that_fails_refuses(self):
        self.fakes.triggers.refuse["healthy"] = RuntimeError("invented")
        self.refused(member_ctx(self.fakes), 503, "policy_unavailable", "triggers.healthy")

    def test_an_offline_or_removed_member_is_refused(self):
        self.fakes.members.active_ids = {"gemini-b"}
        self.refused(member_ctx(self.fakes), 403, "member_not_active", "members.active")

    def test_an_unclear_answer_about_the_member_refuses(self):
        self.fakes.members.active = lambda tx, member_id: None
        with self.assertRaises(Refusal) as caught:
            pipeline.member_post(self.fakes, member_ctx(self.fakes))
        self.assertEqual((caught.exception.code, caught.exception.error), (403, "member_not_active"))
        self.assertEqual(self.fakes.store.messages, [])

    def test_a_paused_room_refuses(self):
        self.fakes.policy.paused = True
        self.refused(member_ctx(self.fakes), 409, "room_paused", "policy.gate_pause")

    def test_a_muted_member_is_refused(self):
        self.fakes.mutes.muted_senders = {"claude-a"}
        self.refused(member_ctx(self.fakes), 403, "muted", "mutes.blocks_post")

    def test_a_mute_that_answers_true_refuses(self):
        self.fakes.mutes.blocks_post = lambda tx, ctx: True
        with self.assertRaises(Refusal) as caught:
            pipeline.member_post(self.fakes, member_ctx(self.fakes))
        self.assertEqual((caught.exception.code, caught.exception.error), (403, "muted"))
        self.assertEqual(self.fakes.store.messages, [])

    def test_a_post_outside_the_window_is_refused(self):
        self.fakes.policy.in_window = False
        self.refused(member_ctx(self.fakes), 409, "outside_active_window", "policy.gate_window")

    def test_a_used_trigger_is_refused(self):
        ctx = member_ctx(self.fakes)
        self.fakes.triggers.states[ctx.trigger_id] = "consumed"
        self.refused(ctx, 409, "trigger_consumed", "triggers.consume")

    def test_a_trigger_of_another_member_is_refused(self):
        ctx = member_ctx(self.fakes, sender=AGENT_B)
        other = PostContext("desk", AGENT_A, ctx.client_msg_id, ctx.body, trigger_id=ctx.trigger_id)
        self.refused(other, 409, "trigger_consumed", "triggers.consume")
        self.assertEqual(self.fakes.triggers.states[ctx.trigger_id], "open")

    def test_a_budget_refusal_leaves_the_trigger_unused(self):
        self.fakes.policy.budget_wait = 42
        ctx = member_ctx(self.fakes)
        self.refused(ctx, 429, "reply_rate_limited", "policy.gate_budget", retry_after=42)
        self.assertEqual(self.fakes.triggers.states[ctx.trigger_id], "open")
        # The same reply passes once the budget has room.
        self.fakes.policy.budget_wait = None
        self.fakes.clear()
        self.assertEqual(pipeline.member_post(self.fakes, ctx).seq, 1)
        self.assertEqual(self.fakes.triggers.states[ctx.trigger_id], "consumed")

    def test_a_refused_message_leaves_the_trigger_unused(self):
        self.fakes.store.refuse["append"] = Refusal(422, "invalid_message")
        ctx = member_ctx(self.fakes)
        self.refused(ctx, 422, "invalid_message", "store.append")
        self.assertEqual(self.fakes.triggers.states[ctx.trigger_id], "open")

    def test_a_repeat_returns_the_stored_reply_before_any_gate(self):
        ctx = member_ctx(self.fakes)
        first = pipeline.member_post(self.fakes, ctx)
        # Every later gate would now refuse; the repeat still gets the stored reply.
        self.fakes.policy.paused = True
        self.fakes.policy.healthy_value = False
        self.fakes.clear()
        self.assertEqual(pipeline.member_post(self.fakes, ctx), first)
        self.assertEqual(self.fakes.calls, ["store.begin", "store.find_duplicate", "store.commit"])
        self.assertEqual(len(self.fakes.store.messages), 1)

    def test_a_repeat_with_another_body_is_refused(self):
        ctx = member_ctx(self.fakes)
        pipeline.member_post(self.fakes, ctx)
        changed = PostContext("desk", AGENT_A, ctx.client_msg_id, "Another text.", trigger_id=ctx.trigger_id)
        with self.assertRaises(Refusal) as caught:
            pipeline.member_post(self.fakes, changed)
        self.assertEqual((caught.exception.code, caught.exception.error), (409, "trigger_consumed"))
        self.assertEqual(len(self.fakes.store.messages), 1)

    def test_only_an_agent_enters(self):
        for sender in (OPERATOR, Principal("claude-a", "operator"), Principal("claude-a", "")):
            with self.subTest(sender=sender), self.assertRaises(Refusal) as caught:
                pipeline.member_post(self.fakes, PostContext("desk", sender, "c3" * 16, "Hello.", trigger_id="t"))
            self.assertEqual((caught.exception.code, caught.exception.error), (403, "member_auth_refused"))
        self.assertEqual(self.fakes.calls, [])


class MemberWorkingTests(unittest.TestCase):
    def setUp(self):
        self.fakes = FakeRoom()

    def refused(self, ctx, code, error, last_gate):
        """The acknowledgement is refused at `last_gate`: no later gate ran and nothing is left of it."""
        with self.assertRaises(Refusal) as caught:
            pipeline.member_working(self.fakes, ctx)
        self.assertEqual((caught.exception.code, caught.exception.error), (code, error))
        self.assertEqual(self.fakes.calls,
                         WORKING_ORDER[:WORKING_ORDER.index(last_gate) + 1] + ["store.rollback"])
        self.assertEqual((self.fakes.store.messages, self.fakes.fanout.staged, self.fakes.triggers.acknowledged),
                         ([], [], []))

    def test_the_gates_run_in_the_fixed_order(self):
        ctx = member_ctx(self.fakes, body="On it.", ref_kind="mail", ref_id="t-4821a")
        stored = pipeline.member_working(self.fakes, ctx)
        self.assertEqual(self.fakes.calls, WORKING_ORDER)
        self.assertEqual(self.fakes.log[0], ("store.begin", ("desk",)))
        self.assertEqual(self.fakes.store.messages, [(stored, Message(
            "claude-a", "agent", ctx.client_msg_id, "On it.", kind="working", for_seq=412, ref_kind="mail",
            ref_id="t-4821a"))])

    def test_it_consumes_nothing_and_opens_nothing(self):
        # With handoffs on, a text that names a member and the whole room, and a budget with no room.
        self.fakes.policy.handoffs = 5
        self.fakes.policy.budget_wait = 42
        self.fakes.mentions.whole = True
        self.fakes.fanout.mentioned = ["gemini-b"]
        ctx = member_ctx(self.fakes, body="On it, @gemini-b and @everyone.")
        pipeline.member_working(self.fakes, ctx)
        self.assertEqual(self.fakes.calls, WORKING_ORDER)
        self.assertEqual(self.fakes.triggers.states, {ctx.trigger_id: "open"})
        self.assertEqual(self.fakes.wake.considered, [])
        # The final reply still uses the trigger.
        self.fakes.policy.budget_wait = None
        reply = PostContext("desk", AGENT_A, "c4" * 16, "Done.", trigger_id=ctx.trigger_id)
        self.assertEqual(pipeline.member_post(self.fakes, reply).seq, 2)
        self.assertEqual(self.fakes.triggers.states, {ctx.trigger_id: "consumed"})

    def test_a_repeat_returns_the_first_acknowledgement(self):
        ctx = member_ctx(self.fakes, body="On it.")
        first = pipeline.member_working(self.fakes, ctx)
        self.fakes.clear()
        self.assertEqual(pipeline.member_working(self.fakes, ctx), first)
        self.assertEqual(self.fakes.calls, ["store.begin", "store.find_duplicate", "store.commit"])
        self.assertEqual(len(self.fakes.store.messages), 1)

    def test_a_member_that_is_not_active_is_refused(self):
        self.fakes.members.active_ids = {"gemini-b"}
        self.refused(member_ctx(self.fakes), 403, "member_not_active", "members.active")

    def test_a_paused_room_refuses(self):
        self.fakes.policy.paused = True
        self.refused(member_ctx(self.fakes), 409, "room_paused", "policy.gate_pause")

    def test_outside_the_window_it_is_refused(self):
        self.fakes.policy.in_window = False
        self.refused(member_ctx(self.fakes), 409, "outside_active_window", "policy.gate_window")

    def test_a_used_trigger_and_one_of_another_member_are_refused(self):
        used = member_ctx(self.fakes)
        self.fakes.triggers.states[used.trigger_id] = "consumed"
        self.refused(used, 409, "trigger_consumed", "triggers.working")
        self.fakes.clear()
        other = PostContext("desk", AGENT_A, "c5" * 16, "On it.",
                            trigger_id=self.fakes.triggers.add(AGENT_B.member_id, 412))
        self.refused(other, 409, "trigger_consumed", "triggers.working")

    def test_a_refused_message_leaves_the_trigger_unmarked(self):
        self.fakes.store.refuse["append"] = Refusal(422, "invalid_message")
        self.refused(member_ctx(self.fakes), 422, "invalid_message", "store.append")

    def test_only_an_agent_enters(self):
        for sender in (OPERATOR, Principal("claude-a", "operator"), Principal("claude-a", "")):
            with self.subTest(sender=sender), self.assertRaises(Refusal) as caught:
                pipeline.member_working(self.fakes, PostContext("desk", sender, "c3" * 16, "On it.", trigger_id="t"))
            self.assertEqual((caught.exception.code, caught.exception.error), (403, "member_auth_refused"))
        self.assertEqual(self.fakes.calls, [])


class MemberDeclineTests(unittest.TestCase):
    def setUp(self):
        self.fakes = FakeRoom()

    def test_the_gates_run_in_the_fixed_order(self):
        # No budget gate: a budget with no room and a paused room do not stop a decline.
        self.fakes.policy.budget_wait = 42
        self.fakes.policy.paused = True
        ctx = member_ctx(self.fakes, body="", reason="failed", outcome="uncertain", outcome_key=ACTION_KEY)
        self.assertEqual(pipeline.member_decline(self.fakes, ctx), "cancelled")
        self.assertEqual(self.fakes.calls, DECLINE_ORDER)
        self.assertEqual(self.fakes.log, [
            ("store.begin", ("desk",)), ("members.active", ("claude-a",)),
            ("triggers.decline", (ctx.trigger_id, "claude-a", "failed", "uncertain", ACTION_KEY)),
            ("store.commit", ()), ("wake.consider", ("desk", None))])
        self.assertEqual(self.fakes.triggers.reasons, {ctx.trigger_id: "failed"})
        self.assertEqual(self.fakes.store.messages, [])

    def test_the_state_word_is_the_one_of_the_triggers(self):
        self.fakes.triggers.decline = lambda tx, *args: "invented"
        self.assertEqual(pipeline.member_decline(self.fakes, member_ctx(self.fakes, reason="declined")), "invented")

    def test_a_failing_wake_signal_does_not_fail_the_decline(self):
        self.fakes.wake.refuse["consider"] = RuntimeError("invented")
        ctx = member_ctx(self.fakes, reason="declined")
        self.assertEqual(pipeline.member_decline(self.fakes, ctx), "cancelled")
        self.assertEqual(self.fakes.triggers.states[ctx.trigger_id], "cancelled")

    def test_a_member_that_is_not_active_is_refused(self):
        self.fakes.members.active_ids = {"gemini-b"}
        ctx = member_ctx(self.fakes, reason="declined")
        with self.assertRaises(Refusal) as caught:
            pipeline.member_decline(self.fakes, ctx)
        self.assertEqual((caught.exception.code, caught.exception.error), (403, "member_not_active"))
        self.assertEqual(self.fakes.calls, ["store.begin", "members.active", "store.rollback"])
        self.assertEqual(self.fakes.triggers.states[ctx.trigger_id], "open")

    def test_a_trigger_of_another_member_is_refused(self):
        trigger_id = self.fakes.triggers.add(AGENT_B.member_id, 412)
        ctx = PostContext("desk", AGENT_A, "c5" * 16, "", trigger_id=trigger_id, reason="declined")
        with self.assertRaises(Refusal) as caught:
            pipeline.member_decline(self.fakes, ctx)
        self.assertEqual((caught.exception.code, caught.exception.error), (409, "trigger_consumed"))
        self.assertEqual(self.fakes.calls, ["store.begin", "members.active", "triggers.decline", "store.rollback"])
        self.assertEqual(self.fakes.triggers.states[trigger_id], "open")

    def test_a_failure_after_the_trigger_ended_rolls_the_decline_back(self):
        decline = self.fakes.triggers.decline

        def end_and_fail(tx, *args):
            decline(tx, *args)
            raise Refusal(503, "policy_unavailable")

        self.fakes.triggers.decline = end_and_fail
        ctx = member_ctx(self.fakes, reason="declined")
        with self.assertRaises(Refusal):
            pipeline.member_decline(self.fakes, ctx)
        self.assertEqual(self.fakes.calls[-1], "store.rollback")
        self.assertEqual(self.fakes.triggers.states[ctx.trigger_id], "open")
        self.assertEqual(self.fakes.wake.considered, [])

    def test_only_an_agent_enters(self):
        for sender in (OPERATOR, Principal("claude-a", "operator"), Principal("claude-a", "")):
            with self.subTest(sender=sender), self.assertRaises(Refusal) as caught:
                pipeline.member_decline(self.fakes, PostContext("desk", sender, "c3" * 16, "", trigger_id="t",
                                                                reason="declined"))
            self.assertEqual((caught.exception.code, caught.exception.error), (403, "member_auth_refused"))
        self.assertEqual(self.fakes.calls, [])


class WakeTests(unittest.TestCase):
    def setUp(self):
        self.fakes = FakeRoom()
        self.ctx = wake_ctx()
        self.bucket = "room_wake:desk"
        clock = patch.object(pipeline, "CLOCK", lambda: CLOCK_NOW)
        clock.start()
        self.addCleanup(clock.stop)

    def denied(self, reason, last_gate, earliest=None):
        """Step 1 said no at `last_gate`: the row is deferred and nobody is asked."""
        decision = pipeline.wake_attempt(self.fakes, self.ctx)
        self.assertEqual(decision, Decision(False, reason, earliest))
        order = WAKE_DECISION_ORDER[:WAKE_DECISION_ORDER.index(last_gate) + 1]
        self.assertEqual(self.fakes.calls[:len(order)], order)
        self.assertEqual(self.fakes.calls[-2:], ["wake.record", "store.commit"])
        self.assertNotIn("wake.ask", self.fakes.calls)
        self.assertEqual(self.fakes.wake.rows, {self.ctx.attempt_id: "deferred"})
        self.assertEqual(self.fakes.wake.asked, [])

    def test_the_gates_run_in_the_fixed_order_and_the_record_commits_before_the_request(self):
        decision = pipeline.wake_attempt(self.fakes, self.ctx)
        self.assertEqual(decision, Decision(True))
        # FakeWake.ask fails the test unless the `sending` row is committed and no transaction is open.
        self.assertEqual(self.fakes.calls, WAKE_DECISION_ORDER + ["wake.ask", "store.begin", "wake.settle",
                                                                 "store.commit"])
        charge = next(args for name, args in self.fakes.log if name == "rate.charge")
        self.assertEqual(charge, (self.bucket, self.ctx.attempt_id, 6, 600))
        # The ledger gets the cause and the kind of the attempt, the room as the source, and the clock.
        floor = next(args for name, args in self.fakes.log if name == "wake_ledger.charge")
        self.assertEqual(floor, ("claude-a", self.ctx.attempt_id, "auto", "live", "room:desk", CLOCK_NOW))
        # Both transactions are those of the room of the attempt.
        self.assertEqual([args for name, args in self.fakes.log if name == "store.begin"], [("desk",), ("desk",)])
        self.assertEqual(self.fakes.wake.rows, {self.ctx.attempt_id: "sent"})
        # A wake that was sent keeps its charges.
        self.assertEqual(self.fakes.rate.charges[self.bucket], [self.ctx.attempt_id])
        self.assertEqual(self.fakes.wake_ledger.floors, {"claude-a": self.ctx.attempt_id})

    def test_the_ledger_gets_the_cause_and_the_kind_of_the_attempt(self):
        self.ctx = wake_ctx(member_id="planner-b", cause="operator", kind="runner")
        pipeline.wake_attempt(self.fakes, self.ctx)
        floor = next(args for name, args in self.fakes.log if name == "wake_ledger.charge")
        self.assertEqual(floor, ("planner-b", self.ctx.attempt_id, "operator", "runner", "room:desk", CLOCK_NOW))

    def test_a_policy_no_stops_before_every_charge(self):
        self.fakes.policy.wake = Decision(False, "room_paused", 99.0)
        self.denied("room_paused", "policy.allows_wake", 99.0)
        self.assertEqual(self.fakes.calls, ["store.begin", "policy.allows_wake", "wake.record", "store.commit"])
        self.assertEqual((self.fakes.rate.charges, self.fakes.wake_ledger.floors), ({}, {}))

    def test_a_policy_answer_that_is_not_a_decision_denies(self):
        for answer in (None, True, "yes"):
            with self.subTest(answer=answer):
                self.fakes = FakeRoom()
                self.fakes.policy.wake = answer
                self.denied("policy_unavailable", "policy.allows_wake")

    def test_a_reply_that_would_be_refused_stops_before_every_charge(self):
        for cause, source in (("auto", "handoff"), ("operator", "mention"), ("invented", "handoff")):
            with self.subTest(cause=cause):
                self.fakes = FakeRoom()
                self.ctx = wake_ctx(cause=cause)
                self.fakes.policy.reply = Decision(False, "reply_limit", 40.0)
                self.denied("reply_limit", "policy.reply_allowed", 40.0)
                self.assertEqual(self.fakes.calls, ["store.begin", "policy.allows_wake", "policy.reply_allowed",
                                                    "wake.record", "store.commit"])
                self.assertEqual(dict(self.fakes.log)["policy.reply_allowed"], ("claude-a", source))
                self.assertEqual((self.fakes.rate.charges, self.fakes.wake_ledger.floors), ({}, {}))

    def test_a_reply_answer_that_is_not_a_decision_denies(self):
        for answer in (None, True, "yes"):
            with self.subTest(answer=answer):
                self.fakes = FakeRoom()
                self.fakes.policy.reply = answer
                self.denied("policy_unavailable", "policy.reply_allowed")

    def test_an_operator_caused_wake_is_not_charged_to_the_room_cap(self):
        self.ctx = wake_ctx(cause="operator")
        full = [f"{number:032x}" for number in range(6)]
        self.fakes.rate.charges[self.bucket] = list(full)
        self.assertEqual(pipeline.wake_attempt(self.fakes, self.ctx), Decision(True))
        self.assertEqual(self.fakes.calls[:len(OPERATOR_WAKE_ORDER)], OPERATOR_WAKE_ORDER)
        self.assertNotIn("rate.charge", self.fakes.calls)
        self.assertEqual(self.fakes.rate.charges[self.bucket], full)
        # The rules of the member still hold.
        self.assertEqual(self.fakes.wake_ledger.floors, {"claude-a": self.ctx.attempt_id})

    def test_the_room_cap_grows_with_the_roster(self):
        self.fakes.members.records = tuple(RoomMember(name, name, TOKEN) for name in ("claude-a", "gemini-b", "agy-c"))
        self.fakes.rate.charges[self.bucket] = [f"{number:032x}" for number in range(8)]
        self.assertEqual(pipeline.wake_attempt(self.fakes, self.ctx), Decision(True))
        self.assertEqual(dict(self.fakes.log)["rate.charge"], (self.bucket, self.ctx.attempt_id, 9, 600))
        # The ninth was the last one.
        self.fakes.clear()
        self.ctx = wake_ctx(member_id="gemini-b", attempt_id="a2" * 16)
        self.assertEqual(pipeline.wake_attempt(self.fakes, self.ctx), Decision(False, "room_cap", 7))
        self.assertEqual(dict(self.fakes.log)["rate.retry_after"], (self.bucket, 9, 600))
        self.assertNotIn("gemini-b", self.fakes.wake_ledger.floors)

    def test_a_cause_that_is_not_known_counts_as_automatic(self):
        self.ctx = wake_ctx(cause="invented")
        pipeline.wake_attempt(self.fakes, self.ctx)
        self.assertEqual(self.fakes.rate.charges[self.bucket], [self.ctx.attempt_id])

    def test_a_room_cap_that_fails_gives_the_floor_back(self):
        for module, call in (("members", "roster"), ("rate", "charge")):
            with self.subTest(call=call):
                self.fakes = FakeRoom()
                getattr(self.fakes, module).refuse[call] = Refusal(503, "policy_unavailable")
                with self.assertRaises(Refusal):
                    pipeline.wake_attempt(self.fakes, self.ctx)
                self.assertEqual(self.fakes.calls[-2:], ["wake_ledger.void", "store.rollback"])
                self.assertEqual((self.fakes.wake_ledger.floors, self.fakes.wake.asked), ({}, []))

    def test_a_muted_member_is_not_woken(self):
        self.fakes.mutes.hidden_from = {"claude-a"}
        self.denied("muted", "mutes.hides")
        self.assertEqual((self.fakes.rate.charges, self.fakes.wake_ledger.floors), ({}, {}))

    def test_an_unclear_mute_answer_denies(self):
        self.fakes.mutes.hides = lambda tx, member_id, message: None
        self.assertEqual(pipeline.wake_attempt(self.fakes, self.ctx), Decision(False, "muted"))
        self.assertEqual(self.fakes.wake.asked, [])

    def test_the_floor_stops_before_the_room_cap(self):
        self.fakes.wake_ledger.floors["claude-a"] = "b2" * 16
        self.denied("floor", "wake_ledger.charge", 300.0)
        self.assertEqual(self.fakes.rate.charges, {})

    def test_a_full_room_cap_gives_the_floor_back(self):
        self.fakes.rate.charges[self.bucket] = [f"{number:032x}" for number in range(6)]
        self.denied("room_cap", "rate.charge", 7)
        self.assertEqual(self.fakes.wake_ledger.floors, {})
        self.assertEqual(len(self.fakes.rate.charges[self.bucket]), 6)

    def test_a_clean_no_gives_both_charges_back(self):
        self.fakes.wake.answer = WakeAnswer("refused", "busy")
        pipeline.wake_attempt(self.fakes, self.ctx)
        self.assertEqual(self.fakes.calls[len(WAKE_DECISION_ORDER):],
                         ["wake.ask", "store.begin", "rate.release", "wake_ledger.void", "wake.settle",
                          "store.commit"])
        self.assertEqual(self.fakes.wake.rows, {self.ctx.attempt_id: "deferred"})
        self.assertEqual((self.fakes.rate.charges[self.bucket], self.fakes.wake_ledger.floors), ([], {}))

    def test_an_unclear_outcome_is_uncertain_keeps_its_charges_and_is_asked_once(self):
        cases = {"an uncertain answer": WakeAnswer("uncertain", "unconfirmed"), "no answer": None,
                 "an unknown word": WakeAnswer("sent"), "another shape": {"accepted": True},
                 "an error": RuntimeError("invented")}
        for name, answer in cases.items():
            with self.subTest(name):
                self.fakes = FakeRoom()
                if isinstance(answer, Exception):
                    self.fakes.wake.refuse["ask"] = answer
                self.fakes.wake.answer = answer
                pipeline.wake_attempt(self.fakes, self.ctx)
                self.assertEqual(self.fakes.wake.rows, {self.ctx.attempt_id: "uncertain"})
                self.assertEqual(self.fakes.calls.count("wake.ask"), 1)
                self.assertNotIn("rate.release", self.fakes.calls)
                self.assertNotIn("wake_ledger.void", self.fakes.calls)
                self.assertEqual(self.fakes.rate.charges[self.bucket], [self.ctx.attempt_id])
                self.assertEqual(self.fakes.wake_ledger.floors, {"claude-a": self.ctx.attempt_id})


class RefusalTests(unittest.TestCase):
    def test_a_refusal_holds_its_code_word_and_wait(self):
        refusal = Refusal(409, "trigger_consumed")
        self.assertIsInstance(refusal, Exception)
        self.assertEqual((refusal.code, refusal.error, refusal.retry_after), (409, "trigger_consumed", None))
        self.assertEqual(Refusal(429, "reply_rate_limited", 30).retry_after, 30)

    def test_the_socket_answer_of_a_refusal(self):
        self.assertEqual(members.refusal_answer("r1", Refusal(409, "trigger_consumed")),
                         {"id": "r1", "ok": False, "code": 409, "error": "trigger_consumed", "retry_after": None})

    def test_the_http_answer_of_a_refusal(self):
        response = api.refusal_response(Refusal(429, "rate_limited", 12))
        self.assertEqual((response.code, response.data, response.audit),
                         (429, {"error": "rate_limited", "retry_after": 12}, {"code": "rate_limited"}))


class StubTests(unittest.TestCase):
    """Until its own step merges, a module refuses or does nothing."""

    def assert_refuses(self, code, error, call, *args):
        with self.assertRaises(Refusal) as caught:
            call(*args)
        self.assertEqual((caught.exception.code, caught.exception.error), (code, error))

    def gate_stubs(self):
        """The real gate modules, for a test that needs every one of them to be a stub."""
        gates = pipeline.real_gates()
        is_stub(self, *(getattr(gates, name) for name in pipeline.GATE_MODULES))
        return gates

    def test_the_marks_decide_what_is_built(self):
        marks = {}
        for name in room.MODULES:
            with self.subTest(module=name):
                marks[name] = import_module(f"parlor_room.room.{name}").BUILT
                self.assertIs(type(marks[name]), bool)
        self.assertEqual(room.BUILT, tuple(name for name in room.MODULES if marks[name] is True))
        self.assertEqual(room.stubs(), tuple(name for name in room.MODULES if marks[name] is not True))
        self.assertEqual(room.built(), room.BUILT)
        # The pipeline was complete at the first skeleton step.
        self.assertIn("pipeline", room.BUILT)

    def test_every_module_file_of_the_design_exists(self):
        folder = ROOT / "parlor_room" / "room"
        self.assertEqual(len(set(room.MODULES)), len(room.MODULES))
        for name in room.MODULES:
            with self.subTest(module=name):
                self.assertTrue((folder / f"{name}.py").is_file())
        files = {path.stem for path in folder.glob("*.py")} - {"__init__"}
        self.assertEqual(files - set(room.MODULES), set())

    def test_every_gate_module_is_a_module_of_the_room(self):
        self.assertEqual(len(set(pipeline.GATE_MODULES)), len(pipeline.GATE_MODULES))
        self.assertEqual(set(pipeline.GATE_MODULES) - set(room.MODULES), set())

    def test_the_store_opens_nothing_and_writes_nothing(self):
        is_stub(self, store)
        self.assert_refuses(503, "policy_unavailable", store.transaction, "desk")
        self.assert_refuses(503, "policy_unavailable", store.append, None, None)
        self.assertIsNone(store.find_duplicate(None, "operator", "c1" * 16, "Hello."))
        self.assertEqual((store.page(None, 10, 5), store.latest(None, 5)), ([], []))
        self.assertIsNone(store.ensure_schema(None))

    def test_the_rate_counter_is_always_full(self):
        is_stub(self, rate)
        self.assertIs(rate.charge(None, "human_post:device-1", "c1" * 16, 5, 60), False)
        self.assertEqual(rate.retry_after(None, "human_post:device-1", 5, 60), 60)
        self.assertIsNone(rate.release(None, "room_wake:desk", "a1" * 16))

    def test_no_caller_is_a_member(self):
        is_stub(self, members)
        self.assert_refuses(403, "member_auth_refused", members.principal, object())
        self.assertIs(members.active(None, "claude-a"), False)

    def test_there_are_no_room_routes(self):
        for module in (api, settings_api):
            with self.subTest(module=module.__name__):
                is_stub(self, module)
                self.assertEqual(module.ROUTES, {})

    def test_nothing_is_delivered(self):
        is_stub(self, fanout)
        self.assertEqual(fanout.stage(None, Stored(1, "m" * 32), OPERATOR), [])
        self.assertEqual(fanout.feed(None, "claude-a", None, 20), [])
        self.assertIsNone(fanout.ack(None, "claude-a", 1))
        self.assertEqual(fanout.receipts(None, 0), {})

    def test_no_trigger_opens_and_none_is_used(self):
        is_stub(self, triggers)
        self.assertIsNone(triggers.open(None, "claude-a", 1, "operator"))
        self.assert_refuses(503, "policy_unavailable", triggers.consume, None, "t" * 32, "claude-a", "c1" * 16)
        self.assertEqual(triggers.cancel(None, {"member": "claude-a"}, "paused"), [])

    def test_a_message_names_nobody(self):
        is_stub(self, mentions)
        self.assertEqual(mentions.parse("@claude-a please review the plan", {"claude-a": "claude-a"}), [])

    def test_nothing_wakes(self):
        is_stub(self, wake)
        self.assertIsNone(wake.consider("desk", 1))
        self.assertIsNone(wake.record(None, wake_ctx(), Decision(True)))
        self.assertEqual(wake.ask(wake_ctx()).result, "refused")
        self.assertIsNone(wake.settle(None, wake_ctx(), WakeAnswer("refused")))

    def test_the_wake_ledger_allows_no_wake(self):
        is_stub(self, wake_ledger)
        for cause in ("operator", "auto"):
            with self.subTest(cause=cause):
                decision = wake_ledger.charge("claude-a", "a1" * 16, cause, "live", "room:desk", CLOCK_NOW)
                self.assertEqual(decision, Decision(False, "unavailable"))
        self.assertIsNone(wake_ledger.void("a1" * 16))

    def test_the_policy_allows_no_wake(self):
        is_stub(self, policy)
        self.assertIs(policy.allows_wake(None, wake_ctx()).allowed, False)

    def test_every_policy_gate_refuses(self):
        is_stub(self, policy)
        for gate in (policy.gate_pause, policy.gate_window, policy.gate_budget):
            with self.subTest(gate=gate.__name__):
                self.assert_refuses(503, "policy_unavailable", gate, None, operator_ctx())

    def test_no_mute_exists(self):
        is_stub(self, mutes)
        self.assertIs(mutes.hides(None, "claude-a", "message 412"), False)
        self.assertIsNone(mutes.blocks_post(None, operator_ctx()))

    def test_a_stub_with_no_table_is_healthy(self):
        for module in (policy, mutes, triggers, rate):
            with self.subTest(module=module.__name__):
                is_stub(self, module)
                self.assertIs(module.healthy(None), True)

    def test_every_summary_and_section_is_none(self):
        for module in (store, members, fanout, triggers, wake, policy, mutes):
            with self.subTest(module=module.__name__):
                is_stub(self, module)
                self.assertIsNone(module.summary(None))
        for module in (members, policy, mutes):
            with self.subTest(module=module.__name__, section=True):
                is_stub(self, module)
                self.assertIsNone(module.SECTION)

    def test_the_wake_endpoint_does_not_start(self):
        is_stub(self, wake_owner)
        with self.assertRaises(SystemExit) as caught:
            wake_owner.main([])
        self.assertIn("not built", str(caught.exception.code))

    def test_the_real_stubs_refuse_every_pipeline(self):
        gates = self.gate_stubs()
        for call, ctx in ((pipeline.operator_post, operator_ctx()),
                          (pipeline.member_post, PostContext("desk", AGENT_A, "c2" * 16, "Hello.", "t" * 32)),
                          (pipeline.member_working, PostContext("desk", AGENT_A, "c2" * 16, "On it.", "t" * 32)),
                          (pipeline.member_decline, PostContext("desk", AGENT_A, "c2" * 16, "", "t" * 32,
                                                                reason="declined")),
                          (pipeline.wake_attempt, wake_ctx())):
            with self.subTest(pipeline=call.__name__):
                self.assert_refuses(503, "policy_unavailable", call, gates, ctx)

    def test_the_stubs_refuse_even_over_a_working_store(self):
        fakes = FakeRoom()
        gates = self.gate_stubs()
        gates.store = fakes.store
        with self.assertRaises(Refusal) as caught:
            pipeline.operator_post(gates, operator_ctx())
        self.assertEqual((caught.exception.code, caught.exception.error, caught.exception.retry_after),
                         (429, "rate_limited", 60))
        ctx = member_ctx(fakes)
        self.assert_refuses(403, "member_not_active", pipeline.member_post, gates, ctx)
        gates.members = fakes.members
        self.assert_refuses(503, "policy_unavailable", pipeline.member_post, gates, ctx)
        # With a policy that allows everything, the trigger stub still refuses the reply.
        gates.policy = fakes.policy
        self.assert_refuses(503, "policy_unavailable", pipeline.member_post, gates, ctx)
        self.assertIn("policy.gate_window", fakes.calls)
        self.assertEqual(fakes.store.messages, [])
        # A wake: the policy stub denies, and with a policy that allows, the ledger stub denies.
        gates.policy = policy
        self.assertEqual(pipeline.wake_attempt(gates, wake_ctx()), Decision(False, "policy_unavailable"))
        gates.policy = fakes.policy
        self.assertEqual(pipeline.wake_attempt(gates, wake_ctx()), Decision(False, "unavailable"))

    def test_each_fake_matches_the_signatures_of_its_module(self):
        fakes = FakeRoom()
        self.assertEqual(tuple(fake.name for fake in FAKES), pipeline.GATE_MODULES)
        for name in pipeline.GATE_MODULES:
            module = import_module(f"parlor_room.room.{name}")
            for call, function in inspect.getmembers(module, inspect.isfunction):
                if function.__module__ != module.__name__:
                    continue
                with self.subTest(module=name, call=call):
                    fake = getattr(getattr(fakes, name), call)
                    self.assertEqual(list(inspect.signature(fake).parameters),
                                     list(inspect.signature(function).parameters))


def run(*argv):
    """Run the command line; return its exit code, standard output and standard error."""
    out, err = io.StringIO(), io.StringIO()
    code = 0
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            main(list(map(str, argv)))
        except SystemExit as exc:
            code = exc.code
    return code, out.getvalue(), err.getvalue()


def session_row(identifier="claude-a", **fields):
    return {"id": identifier, "provider": "claude", "label": f"Helper {identifier}",
            "transcript": f"/nonexistent/{identifier}.jsonl", "owner_uid": 4242, **fields}


def member_row(session="claude-a", **fields):
    return {"session": session, "handle": session, "wake_socket": f"/srv/parlor-links/{session}/wake.sock",
            "token_sha256": TOKEN, **fields}


def room_block(**fields):
    return {"id": "room", "label": "Room", "database": "/var/lib/parlor-room/room.sqlite3",
            "member_socket": "/run/parlor-room/members.sock", "members": [member_row()], **fields}


class ConfiguredRoomCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        # The Windows refusal has its own test; the others must not depend on the host that runs them.
        host = patch.object(room, "WINDOWS", False)
        host.start()
        self.addCleanup(host.stop)

    def config(self, *rows, **fields):
        return {"bind": "127.0.0.1", "port": 0, "hosts": ["parlor-room.test"], "clients": ["127.0.0.1/32"],
                "access_file": str(self.folder / "access.json"), "sessions": list(rows or [session_row()]),
                **fields}

    def build_all(self, stack, unfinished=()):
        """Mark every module finished, except the named ones."""
        for name in room.MODULES:
            module = import_module(f"parlor_room.room.{name}")
            stack.enter_context(patch.object(module, "BUILT", name not in unfinished))

    def half_built(self):
        """Mark one module a stub for the rest of the test, whatever the marks of this version say. So a test of
        the refusal holds after the last module is built."""
        mark = patch.object(mutes, "BUILT", False)
        mark.start()
        self.addCleanup(mark.stop)


class StartCheckTests(ConfiguredRoomCase):
    def test_a_configuration_without_a_room_runs_as_before(self):
        with patch.object(room, "start_check") as check:
            settings = Settings(self.config())
        check.assert_not_called()
        self.assertIsNone(settings.room)
        self.assertEqual(list(settings.sessions), ["claude-a"])
        path = self.folder / "config.json"
        path.write_text(json.dumps(self.config()))
        with patch.object(Server, "serve_forever") as serve:
            self.assertEqual(run("serve", path), (0, "", ""))
        serve.assert_called_once()

    def test_a_room_block_refuses_to_start_while_the_room_is_half_built(self):
        self.half_built()
        # The refusal names every module whose mark is not true, in the order of MODULES.
        self.assertIn("mutes", room.stubs())
        unfinished = "unfinished: " + ", ".join(room.stubs()) + ")"
        with self.assertRaisesRegex(ValueError, "not built yet.*" + re.escape(unfinished)):
            Settings(self.config(room=room_block()))
        path = self.folder / "config.json"
        path.write_text(json.dumps(self.config(room=room_block())))
        with patch.object(Server, "serve_forever") as serve:
            code, _, err = run("serve", path)
        self.assertEqual(code, 1)
        self.assertIn("Refused: The room is not built yet", err)
        serve.assert_not_called()

    def test_one_stub_is_enough_to_refuse(self):
        for name in room.MODULES:
            with self.subTest(stub=name), ExitStack() as stack:
                self.build_all(stack, unfinished=(name,))
                with self.assertRaisesRegex(ValueError, rf"unfinished: {name}\)"):
                    Settings(self.config(room=room_block()))

    def test_a_module_is_finished_only_when_it_says_true(self):
        for value in (1, "yes", None):
            with self.subTest(value=value), ExitStack() as stack:
                self.build_all(stack)
                stack.enter_context(patch.object(mutes, "BUILT", value))
                with self.assertRaisesRegex(ValueError, "unfinished: mutes"):
                    Settings(self.config(room=room_block()))

    def test_a_finished_room_starts(self):
        with ExitStack() as stack:
            self.build_all(stack)
            self.assertEqual(room.BUILT, room.MODULES)
            settings = Settings(self.config(room=room_block()))
        self.assertEqual(settings.room.members[0], RoomMember("claude-a", "claude-a", TOKEN,
                                                             "/srv/parlor-links/claude-a/wake.sock"))

    def test_a_room_block_refuses_to_start_on_windows(self):
        # Neither a finished room nor the test flag lifts this.
        with ExitStack() as stack:
            self.build_all(stack)
            stack.enter_context(patch.object(room, "ALLOW_STUBS", True))
            stack.enter_context(patch.object(room, "WINDOWS", True))
            with self.assertRaisesRegex(ValueError, "Windows host"):
                Settings(self.config(room=room_block()))
            # Without a room block the same host loads as before.
            self.assertIsNone(Settings(self.config()).room)

    def test_the_test_flag_runs_a_half_built_room_and_is_off_by_default(self):
        self.half_built()
        self.assertIs(room.ALLOW_STUBS, False)
        with patch.object(room, "ALLOW_STUBS", True):
            self.assertEqual(Settings(self.config(room=room_block())).room.id, "room")

    def test_a_save_with_a_room_block_is_refused_and_the_file_stays(self):
        self.half_built()
        path = self.folder / "config.json"
        path.write_text(json.dumps(self.config()))
        before = path.read_text()
        with self.assertRaisesRegex(config_store.ConfigError, "not built yet"):
            config_store.save_config(path, self.config(room=room_block()), Settings)
        self.assertEqual(path.read_text(), before)

    def test_the_check_command_refuses_a_room_block(self):
        self.half_built()
        path = self.folder / "config.json"
        path.write_text(json.dumps(self.config(room=room_block())))
        code, _, err = run("check", path)
        self.assertEqual(code, 1)
        self.assertIn("The room is not built yet", err)


class RoomMemberSessionTests(ConfiguredRoomCase):
    """Which sessions a room block may name. The test flag stands in for the modules that are not built."""

    def setUp(self):
        super().setUp()
        flag = patch.object(room, "ALLOW_STUBS", True)
        flag.start()
        self.addCleanup(flag.stop)

    def test_a_member_must_name_a_configured_session(self):
        with self.assertRaisesRegex(ValueError, "not configured"):
            Settings(self.config(room=room_block(members=[member_row("claude-z")])))

    def test_a_member_may_name_a_session_an_owner_links_later(self):
        grant = {"uid": 4242, "dir": "/nonexistent/links", "providers": ["claude"], "roots": ["/nonexistent"]}
        settings = Settings(self.config(room=room_block(members=[member_row("claude-z")]),
                                        registrations=[grant]))
        self.assertEqual(settings.room.members[0].session, "claude-z")

    def test_a_member_session_needs_one_owner_uid(self):
        rows = {"no owner": session_row(owner_uid=None),
                "two owners": session_row(send=True, input_socket="/nonexistent/in", input_uid=4243)}
        for name, row in rows.items():
            with self.subTest(name), self.assertRaisesRegex(ValueError, "owner UID"):
                Settings(self.config(row, room=room_block()))
        # The same sessions load without a room block.
        for row in rows.values():
            self.assertIsNone(Settings(self.config(row)).room)

    def test_a_raw_codex_socket_is_not_a_member(self):
        row = {"id": "codex-a", "provider": "codex", "label": "Codex", "socket": "/nonexistent/codex.sock",
               "thread": "thread-a", "owner_uid": 4242}
        with self.assertRaisesRegex(ValueError, "owner read socket"):
            Settings(self.config(row, room=room_block(members=[member_row("codex-a")])))
        self.assertEqual(Session(row).owner(), (4242, None))

    def test_the_room_id_is_not_a_session_id(self):
        with self.assertRaisesRegex(ValueError, "repeats a session ID"):
            Settings(self.config(room=room_block(id="claude-a")))


class RoomBlockTests(unittest.TestCase):
    def test_the_block_of_the_design_parses(self):
        parsed = parse_room(room_block(members=[member_row(), {"session": "gemini-b", "handle": "gemini-b",
                                                              "token_sha256": "cd" * 32}]))
        self.assertEqual(parsed, RoomConfig(
            "room", "Room", "/var/lib/parlor-room/room.sqlite3", "/run/parlor-room/members.sock",
            (RoomMember("claude-a", "claude-a", TOKEN, "/srv/parlor-links/claude-a/wake.sock"),
             RoomMember("gemini-b", "gemini-b", "cd" * 32, None))))

    def many(self, count):
        return [{"session": f"agent-{number}", "handle": f"agent-{number}", "token_sha256": f"{number:064x}"}
                for number in range(count)]

    def test_at_most_eight_members(self):
        self.assertEqual(len(parse_room(room_block(members=self.many(8))).members), 8)
        self.assertEqual(parse_room(room_block(members=[])).members, ())
        with self.assertRaisesRegex(ValueError, "at most 8"):
            parse_room(room_block(members=self.many(9)))

    def test_a_bad_block_is_refused(self):
        second = {"session": "gemini-b", "handle": "gemini-b", "token_sha256": "cd" * 32}
        without_label = room_block()
        del without_label["label"]
        without_token = member_row()
        del without_token["token_sha256"]
        bad = {
            "not an object": [], "null": None, "a missing field": without_label,
            "an unknown field": room_block(allow_stubs=True),
            "an empty ID": room_block(id=""), "a padded ID": room_block(id=" room"), "a numeric ID": room_block(id=7),
            "an empty label": room_block(label=""), "a long label": room_block(label="x" * 61),
            "a label with a line break": room_block(label="Room\nTwo"),
            "a relative database": room_block(database="room.sqlite3"),
            "a database that is no text": room_block(database=None),
            "a relative member socket": room_block(member_socket="members.sock"),
            "one path for both": room_block(member_socket="/var/lib/parlor-room/room.sqlite3"),
            "members that are no list": room_block(members={"claude-a": member_row()}),
            "a member that is no object": room_block(members=["claude-a"]),
            "a member without a token": room_block(members=[without_token]),
            "a member with an unknown field": room_block(members=[member_row(role="operator")]),
            "a member session that is no text": room_block(members=[member_row(session=["claude-a"])]),
            "a padded member session": room_block(members=[member_row(session="claude-a ")]),
            "a one-letter handle": room_block(members=[member_row(handle="a")]),
            "a long handle": room_block(members=[member_row(handle="a" * 25)]),
            "an upper-case handle": room_block(members=[member_row(handle="Claude-A")]),
            "a handle with a space": room_block(members=[member_row(handle="claude a")]),
            "a handle with a line break": room_block(members=[member_row(handle="claude-a\n")]),
            "a handle that is no text": room_block(members=[member_row(handle=7)]),
            "a short token hash": room_block(members=[member_row(token_sha256="ab" * 31)]),
            "an upper-case token hash": room_block(members=[member_row(token_sha256="AB" * 32)]),
            "a token hash that is not hex": room_block(members=[member_row(token_sha256="zz" * 32)]),
            "a token hash that is no text": room_block(members=[member_row(token_sha256=7)]),
            "a relative wake socket": room_block(members=[member_row(wake_socket="wake.sock")]),
            "a null wake socket": room_block(members=[member_row(wake_socket=None)]),
            "a session named twice": room_block(members=[member_row(), {**second, "session": "claude-a"}]),
            "a handle used twice": room_block(members=[member_row(), {**second, "handle": "claude-a"}]),
            "a token used twice": room_block(members=[member_row(), {**second, "token_sha256": TOKEN}]),
            "a wake socket used twice": room_block(members=[
                member_row(), {**second, "wake_socket": "/srv/parlor-links/claude-a/wake.sock"}]),
        }
        for name, block in bad.items():
            with self.subTest(name), self.assertRaises(ValueError):
                parse_room(block)

    def test_every_configuration_passes_the_room_rules(self):
        config = {"sessions": [session_row()]}
        self.assertNotIn("room", load_site_config(config)[0])
        self.assertEqual(load_site_config({**config, "room": room_block()})[0]["room"], room_block())
        for block in (None, room_block(label=""), room_block(id="claude-a")):
            with self.subTest(block=block), self.assertRaises(ValueError):
                load_site_config({**config, "room": block})


class PlainAdapter:
    multiline = False
    supports_approvals = False


class SessionOwnerTests(unittest.TestCase):
    def owner(self, **fields):
        row = {"id": "demo", "provider": "plain", "label": "Demo", **fields}
        with patch.dict(sessions.ADAPTERS, {"plain": lambda config: PlainAdapter()}):
            return Session(row).owner()

    def test_the_owner_is_the_configured_uid(self):
        self.assertEqual(self.owner(owner_uid=4242), (4242, None))
        self.assertEqual(self.owner(input_uid=4243), (4243, None))
        self.assertEqual(self.owner(owner_uid=4242, input_uid=4242), (4242, None))

    def test_a_session_without_one_plain_owner_has_none(self):
        for fields in ({}, {"owner_uid": 4242, "input_uid": 4243}, {"owner_uid": 0}, {"owner_uid": -1},
                       {"owner_uid": True}, {"owner_uid": "4242"}, {"owner_uid": 4242.0}, {"owner_uid": [4242]}):
            with self.subTest(fields=fields):
                self.assertEqual(self.owner(**fields), (None, None))

    def test_the_owner_process_is_returned_as_a_copy(self):
        process = {"pid": 4321, "start_ticks": 99}
        owner = self.owner(owner_uid=4242, owner_process=process)
        self.assertEqual(owner, (4242, process))
        self.assertIsNot(owner[1], process)

    def test_a_malformed_owner_process_is_never_read_as_none(self):
        for process in ({"pid": 4321}, {"pid": True, "start_ticks": 99}, {"pid": 0, "start_ticks": 99},
                        "4321", [4321, 99]):
            with self.subTest(process=process):
                self.assertEqual(self.owner(owner_uid=4242, owner_process=process), (None, None))

    def test_a_transcript_session_reports_the_process_its_adapter_holds_now(self):
        session = Session(session_row(owner_process={"pid": 4321, "start_ticks": 99}))
        self.assertEqual(session.owner(), (4242, {"pid": 4321, "start_ticks": 99}))
        # The adapter adopts a restarted owner process from its gate.
        session.adapter.owner_process = {"pid": 4400, "start_ticks": 120}
        self.assertEqual(session.owner(), (4242, {"pid": 4400, "start_ticks": 120}))
        self.assertEqual(Session(session_row()).owner(), (4242, None))


class MemberCommandTests(unittest.TestCase):
    def test_the_member_command_refuses_until_it_is_built(self):
        is_stub(self, cli)
        code, out, err = run("member", "read")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("not built", err)

    def test_the_server_hands_the_member_command_to_the_room(self):
        with patch.object(cli, "run", return_value=0) as member:
            self.assertEqual(run("member", "read"), (0, "", ""))
        self.assertEqual(member.call_args.args[0].command, "member")
        with patch.object(cli, "run", return_value=3):
            self.assertEqual(run("member", "read")[0], 3)


class PackagingTests(unittest.TestCase):
    def test_the_room_package_and_the_notices_are_packaged(self):
        setuptools = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["setuptools"]
        self.assertIn("parlor_room.room", setuptools["packages"])
        self.assertIn(["notices/*.txt"], setuptools["data-files"].values())

    def test_the_notice_points_to_the_folder_of_module_notices(self):
        self.assertIn("see notices/", (ROOT / "NOTICE").read_text())
        self.assertTrue((ROOT / "notices" / "core.txt").is_file())


if __name__ == "__main__":
    unittest.main()
