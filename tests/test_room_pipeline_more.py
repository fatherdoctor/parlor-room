"""The ExternalPostTests, WakeTests, RefusalTests and ModuleTests of test_room_pipeline.py, split so that each
file stays under 600 working lines.

Every pipeline runs over the fakes of tests/room_fakes.py. All sessions, members and messages are invented, and
no test opens a database, a member socket or a wake endpoint.
"""

import dataclasses
import inspect
import unittest
from importlib import import_module
from unittest.mock import patch

from parlor_room import room
from parlor_room.room import api, members, pipeline
from parlor_room.room.pipeline import Decision, Message, Principal, Refusal, WakeAnswer, WakeContext
from parlor_room.site_config import RoomMember

from room_fakes import AGENT_A, FAKES, NOW, OPERATOR, Fake, FakeRoom, RoomRecord

from test_room_pipeline import ROOT, TOKEN

# A message of the other site's operator that asks one local member. The transaction is that of the inbox.
EXTERNAL_ORDER = ["store.begin", "store.find_duplicate", "store.append", "fanout.stage", "exchange.asks",
                  "triggers.open", "store.commit", "wake.consider"]
# What the order of an external message never has.
NEVER_EXTERNAL = {"rate.charge", "images.attach", "triggers.consume", "triggers.handoff", "policy.allows_handoff"}
WAKE_DECISION_ORDER = ["store.begin", "policy.allows_wake", "policy.reply_allowed", "mutes.hides",
                       "wake_ledger.charge", "members.roster", "rate.charge", "wake.record", "store.commit"]
# An operator-caused wake has no room cap.
OPERATOR_WAKE_ORDER = [call for call in WAKE_DECISION_ORDER if call not in ("members.roster", "rate.charge")]

# Invented members of the other site, as the inbox names them from its own roster.
OUTSIDE_OPERATOR = Principal("out." + "c4" * 6, "operator", "outside")
OUTSIDE_AGENT = Principal("out." + "d5" * 6, "agent", "outside")


@dataclasses.dataclass(frozen=True)
class SharedRecord(RoomRecord):
    """A room record with the `exchange` block of a shared room."""

    exchange: object = None


class FakeAsks(Fake):
    """The exchange gate of `external_post`: the local members that an outside operator's message may ask."""

    name = "exchange"

    def __init__(self, room):
        super().__init__(room)
        self.answer = ["claude-a"]

    def asks(self, tx, stored, sender, sent):
        self.called("asks", stored, sender, sent, tx=tx)
        return self.answer


# An invented time for the clock of the pipeline.
CLOCK_NOW = 1797724860.0


def wake_ctx(member_id="claude-a", attempt_id="a1" * 16, **fields):
    return WakeContext("desk", member_id, attempt_id, messages=("message 412",), **fields)


class ExternalPostTests(unittest.TestCase):
    """`pipeline.external_post`: one message of the other site, inside the transaction of the inbox."""

    def setUp(self):
        self.fakes = FakeRoom()
        self.gate = FakeAsks(self.fakes)
        self.fakes.exchange_asks = self.gate.asks
        self.fakes.store.configure((
            SharedRecord("exchange", "North and South", "/nonexistent/exchange.sqlite3",
                         "/nonexistent/exchange.sock", (), kind="shared", exchange={"site_slug": "north"}),
            RoomRecord("desk", "Desk", "/nonexistent/desk.sqlite3", "/nonexistent/desk.sock", ())))
        # Everything that a local order would use is ready, so its absence is the order's and not the room's.
        self.fakes.policy.handoffs = 5
        self.fakes.clear()

    def ctx(self, sender=OUTSIDE_OPERATOR, room_id="exchange", body="@north/claude-a please look", **fields):
        fields.setdefault("sent", NOW - 60)
        return pipeline.ExternalContext(room_id, sender, "e1" * 16, body, **fields)

    def take(self, ctx):
        """As the inbox does: the order in its transaction, and the wake signal after its commit."""
        with self.fakes.store.transaction(ctx.room_id) as tx:
            stored = pipeline.external_post(self.fakes, tx, ctx)
        pipeline.external_wake(self.fakes, ctx, stored)
        return stored

    def test_the_gates_run_in_the_fixed_order(self):
        ctx = self.ctx(ref_kind="record", ref_id="t-4821a")
        stored = self.take(ctx)
        self.assertEqual(self.fakes.calls, EXTERNAL_ORDER)
        self.assertEqual(self.fakes.store.messages, [(stored, Message(
            OUTSIDE_OPERATOR.member_id, "operator", ctx.msg_id, ctx.body, ref_kind="record", ref_id="t-4821a"))])
        log = dict(self.fakes.log)
        self.assertEqual(log["fanout.stage"], (stored, OUTSIDE_OPERATOR))
        self.assertEqual(log["exchange.asks"], (stored, OUTSIDE_OPERATOR, ctx.sent))
        self.assertEqual(log["triggers.open"], ("claude-a", stored.seq, OUTSIDE_OPERATOR.member_id, "external"))
        self.assertEqual(self.fakes.wake.considered, [("exchange", stored.seq)])

    def test_it_charges_attaches_consumes_and_hands_off_nothing(self):
        for sender, kind in ((OUTSIDE_OPERATOR, "message"), (OUTSIDE_AGENT, "message"), (OUTSIDE_AGENT, "working")):
            with self.subTest(sender=sender.role, kind=kind):
                self.setUp()
                self.take(self.ctx(sender, kind=kind, body="@claude-a and @everyone, see the image."))
                self.assertEqual(NEVER_EXTERNAL & set(self.fakes.calls), set())
                self.assertEqual((self.fakes.rate.charges, self.fakes.images.attached), ({}, []))
                message = self.fakes.store.messages[0][1]
                # Information only: no standing, no trigger, and the sender that the inbox named.
                self.assertEqual((message.sender_id, message.sender_role, message.kind, message.standing,
                                  message.trigger_id), (sender.member_id, sender.role, kind, None, None))

    def test_a_message_that_may_not_ask_is_text(self):
        cases = {
            "an outside agent": {"sender": OUTSIDE_AGENT},
            "an acknowledgement": {"kind": "working"},
            "sent too long ago": {"sent": NOW - 16 * 60},
            "sent ahead of this clock": {"sent": NOW + 16 * 60},
            "no time": {"sent": None},
            "a time that is no number": {"sent": True},
            "a time that compares with nothing": {"sent": float("nan")},
            "a time beyond every clock": {"sent": 10 ** 400},
            "no gate": {"gate": None},
            "a gate that names nobody": {"answer": []},
            "a gate with an unclear answer": {"answer": "claude-a"},
            "a gate with no answer": {"answer": None},
            "a member of the other site": {"answer": [OUTSIDE_AGENT.member_id, None]},
        }
        for name, case in cases.items():
            with self.subTest(name):
                self.setUp()
                if "gate" in case:
                    del self.fakes.exchange_asks
                self.gate.answer = case.get("answer", ["claude-a"])
                fields = {key: value for key, value in case.items() if key in ("sender", "kind", "sent")}
                stored = self.take(self.ctx(**fields))
                self.assertNotIn("triggers.open", self.fakes.calls)
                self.assertEqual(self.fakes.triggers.states, {})
                # The message is stored and delivered all the same.
                self.assertEqual((len(self.fakes.store.messages), self.fakes.fanout.staged),
                                 (1, [(stored.seq, fields.get("sender", OUTSIDE_OPERATOR).member_id)]))

    def test_a_member_is_asked_once_however_often_the_gate_names_it(self):
        self.gate.answer = ["claude-a", "gemini-b", "claude-a"]
        self.take(self.ctx())
        self.assertEqual([args[0] for name, args in self.fakes.log if name == "triggers.open"],
                         ["claude-a", "gemini-b"])
        self.assertEqual(set(self.fakes.triggers.sources.values()), {"external"})

    def test_only_a_member_of_the_other_site_enters_and_only_a_room_with_an_exchange(self):
        cases = {
            "the local operator": {"sender": OPERATOR},
            "a local agent": {"sender": AGENT_A},
            "an outside ID with a local site": {"sender": Principal(OUTSIDE_AGENT.member_id, "agent")},
            "a local ID with the outside site": {"sender": Principal("claude-a", "agent", "outside")},
            "the room itself": {"sender": Principal("out.room", "system", "outside")},
            "a notice": {"kind": "notice"},
            "a note": {"kind": "note"},
            "a local room": {"room_id": "desk"},
        }
        for name, case in cases.items():
            with self.subTest(name):
                self.setUp()
                ctx = self.ctx(**case)
                with self.assertRaises(Refusal) as caught, self.fakes.store.transaction(ctx.room_id) as tx:
                    pipeline.external_post(self.fakes, tx, ctx)
                self.assertEqual((caught.exception.code, caught.exception.error), (403, "member_auth_refused"))
                # Refused before any gate: nothing was read and nothing is left.
                self.assertEqual(self.fakes.calls, ["store.begin", "store.rollback"])
                self.assertEqual(self.fakes.store.messages, [])

    def test_a_failure_takes_the_message_its_deliveries_and_its_trigger_back(self):
        for module, call in (("fanout", "stage"), ("triggers", "open")):
            with self.subTest(call=f"{module}.{call}"):
                self.setUp()
                getattr(self.fakes, module).refuse[call] = Refusal(503, "policy_unavailable")
                with self.assertRaises(Refusal), self.fakes.store.transaction("exchange") as tx:
                    pipeline.external_post(self.fakes, tx, self.ctx())
                self.assertEqual(self.fakes.calls[-2:], [f"{module}.{call}", "store.rollback"])
                self.assertEqual((self.fakes.store.messages, self.fakes.fanout.staged, self.fakes.triggers.states,
                                  self.fakes.wake.considered), ([], [], {}, []))

    def test_a_repeat_returns_the_stored_message_and_stops(self):
        first = self.take(self.ctx())
        self.fakes.clear()
        with self.fakes.store.transaction("exchange") as tx:
            self.assertEqual(pipeline.external_post(self.fakes, tx, self.ctx()), first)
        self.assertEqual(self.fakes.calls, ["store.begin", "store.find_duplicate", "store.commit"])
        self.assertEqual((len(self.fakes.store.messages), len(self.fakes.triggers.states)), (1, 1))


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


class ModuleTests(unittest.TestCase):
    """The module files of the room and their fakes."""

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

    def test_each_fake_matches_the_signatures_of_its_module(self):
        fakes = FakeRoom()
        self.assertEqual(tuple(fake.name for fake in FAKES), pipeline.GATE_MODULES)
        for name in pipeline.GATE_MODULES:
            module = import_module(f"parlor_room.room.{name}")
            for call, function in inspect.getmembers(module, inspect.isfunction):
                fake = getattr(getattr(fakes, name), call, None)
                # A function that no fake has is no error.
                if function.__module__ != module.__name__ or not callable(fake):
                    continue
                with self.subTest(module=name, call=call):
                    self.assertEqual(list(inspect.signature(fake).parameters),
                                     list(inspect.signature(function).parameters))


if __name__ == "__main__":
    unittest.main()
