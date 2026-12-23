"""The interfaces of the design, section 4.7, written down as records and fakes.

Every record has its fields and defaults, every fake has the parameter names of its module, and a room does not
start while a mark is false. No test lists the functions of a module, so a new function edits nothing here.

All members, rooms and messages are invented. No test opens a file, a socket or a database.
"""

import dataclasses
import inspect
import json
import re
import time
import unittest
from contextlib import ExitStack
from importlib import import_module
from pathlib import Path
from unittest.mock import patch

from parlor_room import room
from parlor_room.room import (api_images, endpoint, image_check, pipeline, runner, runner_cli, runner_proc, store,
                              wake_ledger, wake_paste, wake_stamp, wake_watch)
from parlor_room.room.pipeline import (Decision, Delivery, Message, PostContext, Principal, Refusal, Stored,
                                       WakeContext)
from parlor_room.site_config import RoomConfig

from room_fakes import AGENT_A, FAKES, NOW, OPERATOR, FakeRoom, FakeTransaction

ROOT = Path(__file__).resolve().parents[1]

MODULES = ("pipeline", "store", "image_check", "images", "rate", "members", "api", "api_images", "fanout",
           "triggers", "in_order", "wake_owner", "wake_stamp", "wake_watch", "wake_paste", "wake_first", "cli", "runner", "runner_proc",
           "runner_cli", "mentions", "endpoint", "wake", "wake_ledger", "policy", "settings_api", "mutes",
           "service", "agents", "catalog", "rooms_api")
GATE_MODULES = ("store", "rate", "members", "mentions", "fanout", "triggers", "policy", "mutes", "wake",
                "wake_ledger", "images")
NEW_FILES = ("images", "image_check", "runner", "runner_proc", "runner_cli", "endpoint", "wake_stamp",
             "wake_watch", "wake_paste", "api_images")
# A use of the modules of the whole-room turn, which are gone. "turns" alone is also a common English word.
TURN_MODULES = re.compile(r"""\bturns\.\w|["'`]turns\b|import\b[^\n]*\bturns\b|room/turns""")
TURN_NAMES = re.compile(r"api_turn|turn_running")

NEEDED = dataclasses.MISSING
# Every record: its fields in order, each with its default. NEEDED marks a field without one.
RECORDS = {
    (pipeline, "Principal"): [("member_id", NEEDED), ("role", NEEDED), ("site", "local"), ("kind", None)],
    (pipeline, "Message"): [("sender_id", NEEDED), ("sender_role", NEEDED), ("client_msg_id", NEEDED),
                            ("body", NEEDED), ("kind", "message"), ("trigger_id", None), ("standing", None),
                            ("outcome", None), ("outcome_key", None), ("for_seq", None), ("ref_kind", None),
                            ("ref_id", None), ("to", None)],
    (pipeline, "Stored"): [("seq", NEEDED), ("msg_id", NEEDED)],
    (pipeline, "Decision"): [("allowed", NEEDED), ("reason", None), ("earliest", None)],
    (pipeline, "Delivery"): [("member_id", NEEDED), ("state", NEEDED), ("offline", False), ("mentioned", False)],
    (pipeline, "PostContext"): [("room_id", NEEDED), ("sender", NEEDED), ("client_msg_id", NEEDED),
                                ("body", NEEDED), ("trigger_id", None), ("device_owner", None), ("image", None),
                                ("outcome", None), ("outcome_key", None), ("ref_kind", None), ("ref_id", None),
                                ("reason", None), ("to", None)],
    (pipeline, "WakeContext"): [("room_id", NEEDED), ("member_id", NEEDED), ("attempt_id", NEEDED),
                                ("messages", ()), ("cause", "auto"), ("kind", "live")],
    (pipeline, "WakeAnswer"): [("result", NEEDED), ("reason", None), ("retry_after", None)],
    (image_check, "Image"): [("type", NEEDED), ("width", NEEDED), ("height", NEEDED)],
    (endpoint, "Answer"): [("result", NEEDED), ("reason", None), ("retry_after", None), ("written", False)],
    (wake_stamp, "Limits"): [("operator_per_hour", 120), ("auto_per_hour", None), ("total_per_hour", None)],
    (wake_stamp, "Taken"): [("allowed", NEEDED), ("reason", None), ("retry_after", None), ("line", None)],
    (wake_paste, "Pasted"): [("result", NEEDED), ("reason", None)],
    (runner_proc, "Call"): [("argv", NEEDED), ("stdin_path", NEEDED), ("env", NEEDED), ("cwd", NEEDED)],
    (runner_proc, "Running"): [("pid", NEEDED), ("ticks", NEEDED)],
    (runner_proc, "Ended"): [("code", NEEDED), ("reason", NEEDED)],
    # One field for each key of the runner's file, with the defaults of the example of section 4.6.
    (runner, "Config"): [("member_file", NEEDED), ("endpoint", NEEDED), ("caller_uid", NEEDED),
                         ("enable_file", NEEDED), ("state_dir", NEEDED), ("provider", NEEDED),
                         ("command", NEEDED), ("access", "read-only"), ("extra_args", ()), ("time_limit", 600),
                         ("calls_per_hour", 60), ("automatic_calls_per_hour", 30), ("acknowledge_after", 30),
                         ("secret_files", ()), ("voice_file", None), ("stamp_file", None), ("lock_file", None),
                         ("model", None)],
}

SCHEMA = {"type": "object", "additionalProperties": False, "required": ["replies", "state"],
          "properties": {"replies": {"type": "array", "maxItems": 8, "items": {
              "type": "object", "additionalProperties": False, "required": ["trigger", "body"],
              "properties": {"trigger": {"type": "string", "pattern": "^[a-f0-9]{32}$"},
                             "body": {"type": "string"}}}},
              "state": {"type": ["string", "null"]}}}


def module(name):
    return import_module(f"parlor_room.room.{name}")


def own_functions(name):
    """The top-level functions that a module file defines itself."""
    return {call: function for call, function in inspect.getmembers(module(name), inspect.isfunction)
            if function.__module__ == module(name).__name__}


def post_ctx():
    return PostContext("desk", AGENT_A, "c2" * 16, "Reviewed. Two notes follow.", trigger_id="t" * 32)


def wake_ctx():
    return WakeContext("desk", "claude-a", "a1" * 16, messages=("message 412",))


class InterfaceTests(unittest.TestCase):
    def test_the_modules_and_their_order(self):
        self.assertEqual(room.MODULES, MODULES)
        self.assertEqual(pipeline.GATE_MODULES, GATE_MODULES)
        self.assertEqual(tuple(fake.name for fake in FAKES), GATE_MODULES)

    def test_every_new_file_is_a_module_with_a_mark(self):
        for name in NEW_FILES:
            with self.subTest(module=name):
                self.assertIn(name, room.MODULES)
                self.assertTrue((ROOT / "parlor_room" / "room" / f"{name}.py").is_file())
                self.assertIs(type(module(name).BUILT), bool)

    def test_the_watch_has_the_calls_of_the_design(self):
        parameters = inspect.signature(wake_watch.Watch).parameters
        self.assertEqual(list(parameters), ["transcript_fd", "is_idle", "signal", "clock"])
        self.assertIs(parameters["clock"].default, time.monotonic)
        for call in ("step", "start", "stop"):
            with self.subTest(call=call):
                self.assertEqual(str(inspect.signature(getattr(wake_watch.Watch, call))), "(self)")

    def test_a_route_file_has_a_table(self):
        self.assertIsInstance(api_images.ROUTES, dict)

    def test_no_name_of_the_whole_room_turn_is_left(self):
        package = ROOT / "parlor_room"
        files = sorted(package.rglob("*.py"))
        self.assertIn(package / "room" / "pipeline.py", files)
        for path in files:
            text = path.read_text(encoding="utf-8")
            with self.subTest(file=str(path.relative_to(ROOT))):
                self.assertNotIn(path.stem, ("turns", "api_turn"))
                self.assertIsNone(TURN_NAMES.search(text))
                # Outside the room, a Codex thread has turns of its own.
                if path.parent.name == "room" or path.name == "routes.py":
                    self.assertIsNone(TURN_MODULES.search(text))
        # The pattern finds each form that the modules were used in.
        for used in ("gates.turns.tick(tx)", '"images", "turns")', "`turns.open`", "from . import store, turns"):
            with self.subTest(used=used):
                self.assertIsNotNone(TURN_MODULES.search(used))

    def test_every_record_is_frozen_and_has_the_fields_of_the_design(self):
        for (owner, name), expected in RECORDS.items():
            with self.subTest(record=f"{owner.__name__}.{name}"):
                record = getattr(owner, name)
                self.assertTrue(dataclasses.is_dataclass(record))
                self.assertIs(record.__dataclass_params__.frozen, True)
                self.assertEqual([(field.name, field.default) for field in dataclasses.fields(record)], expected)

    def test_a_record_built_by_position_as_before_still_works(self):
        self.assertEqual(Principal("claude-a", "agent", "local"), Principal("claude-a", "agent"))
        message = Message("claude-a", "agent", "c2" * 16, "Hello.", "message", "t" * 32)
        self.assertEqual((message.trigger_id, message.standing, message.for_seq), ("t" * 32, None, None))
        ctx = PostContext("desk", AGENT_A, "c2" * 16, "Hello.", "t" * 32, None)
        self.assertEqual((ctx.trigger_id, ctx.image, ctx.reason), ("t" * 32, None, None))
        self.assertEqual(WakeContext("desk", "claude-a", "a1" * 16, ("message 412",)), wake_ctx())
        with self.assertRaises(dataclasses.FrozenInstanceError):
            wake_ctx().cause = "operator"

    def test_the_earliest_time_of_a_decision_is_a_delay(self):
        self.assertIn("seconds from now", Decision.__doc__)

    def test_the_clock_of_the_pipeline(self):
        self.assertIs(pipeline.CLOCK, time.time)
        self.assertFalse(hasattr(pipeline, "WAKE_FLOOR_SECONDS"))

    def test_the_wake_line(self):
        self.assertEqual(wake_paste.WAKE_LINE, 'Run "parlor-room member read" now and answer in the room.')
        self.assertEqual(len(wake_paste.WAKE_LINE), 57)

    def test_the_schema_of_the_last_message(self):
        self.assertIsInstance(runner_cli.SCHEMA, str)
        self.assertEqual(json.loads(runner_cli.SCHEMA), SCHEMA)
        self.assertTrue(runner_cli.SCHEMA.startswith('{"type": "object", "additionalProperties": false,'))
        self.assertTrue(runner_cli.SCHEMA.endswith('"state": {"type": ["string", "null"]}}}'))

    def test_the_list_of_proven_versions_has_the_three_providers(self):
        self.assertEqual(sorted(runner_cli.READ_ONLY_PROVEN), ["claude", "codex", "gemini"])
        for provider, versions in runner_cli.READ_ONLY_PROVEN.items():
            with self.subTest(provider=provider):
                self.assertIsInstance(versions, tuple)

    def test_configure_gives_the_rooms_to_the_store_and_the_path_to_the_ledger(self):
        rooms = (RoomConfig("desk", "Desk", "/nonexistent/desk.sqlite3", "/nonexistent/desk.sock", ()),)
        with patch.object(store, "configure") as keep, patch.object(wake_ledger, "configure") as name:
            self.assertIsNone(room.configure(rooms, "/nonexistent/wake-ledger.jsonl"))
        keep.assert_called_once_with(rooms)
        name.assert_called_once_with("/nonexistent/wake-ledger.jsonl")
        self.assertEqual(str(inspect.signature(room.configure)), "(rooms, wake_ledger_path)")


class StartCheckTests(unittest.TestCase):
    def setUp(self):
        # The Windows refusal has its own test; these must not depend on the host that runs them.
        host = patch.object(room, "WINDOWS", False)
        host.start()
        self.addCleanup(host.stop)

    def mark_all(self, stack, false=()):
        for name in room.MODULES:
            stack.enter_context(patch.object(module(name), "BUILT", name not in false))

    def test_a_room_does_not_start_while_one_mark_is_false(self):
        for name in room.MODULES:
            with self.subTest(stub=name), ExitStack() as stack:
                self.mark_all(stack, false=(name,))
                self.assertEqual(room.stubs(), (name,))
                with self.assertRaisesRegex(ValueError, rf"not built yet.*unfinished: {name}\)"):
                    room.start_check()

    def test_a_room_starts_when_every_mark_is_true(self):
        with ExitStack() as stack:
            self.mark_all(stack)
            self.assertEqual(room.stubs(), ())
            self.assertIsNone(room.start_check())


class FakeTests(unittest.TestCase):
    """The fakes of tests/room_fakes.py, which the tests of every later room task run over."""

    def setUp(self):
        self.room = FakeRoom()

    def test_one_fake_for_each_gate_module_with_every_call(self):
        for name in GATE_MODULES:
            fake = getattr(self.room, name)
            self.assertEqual(fake.name, name)
            for call, function in own_functions(name).items():
                # A function that no fake has is no error.
                if not callable(getattr(fake, call, None)):
                    continue
                with self.subTest(module=name, call=call):
                    self.assertEqual(list(inspect.signature(getattr(fake, call)).parameters),
                                     list(inspect.signature(function).parameters))

    def test_a_transaction_holds_its_room_and_the_clock(self):
        self.assertEqual((FakeTransaction().room, FakeTransaction().now), (None, NOW))
        desk = RoomConfig("desk", "Desk", "/nonexistent/desk.sqlite3", "/nonexistent/desk.sock", ())
        self.room.store.configure((desk,))
        self.room.store.now = NOW + 60
        with self.room.store.transaction("desk") as tx:
            self.assertIs(tx.room, desk)
            self.assertEqual(tx.now, NOW + 60)
        # A room that no test configured has an invented record with its ID.
        with self.room.store.transaction("other") as tx:
            self.assertEqual(tx.room.id, "other")
        self.assertEqual([entry for entry in self.room.log if entry[0] in ("store.configure", "store.begin")],
                         [("store.configure", ((desk,),)), ("store.begin", ("desk",)), ("store.begin", ("other",))])

    def test_a_new_fake_call_logs_itself_and_gives_what_the_stub_gives(self):
        room_ = self.room
        stored = Stored(412, "m" * 32)
        with room_.store.transaction("desk") as tx:
            answers = {
                "store.get": room_.store.get(tx, 412),
                "store.prune": room_.store.prune(tx),
                "members.roster": room_.members.roster(tx),
                "members.owner_uid": room_.members.owner_uid(tx, "claude-a"),
                "mentions.whole_room": room_.mentions.whole_room("@everyone please answer"),
                "fanout.prune": room_.fanout.prune(tx, 380),
                "triggers.handoff": room_.triggers.handoff(tx, "t" * 32, stored, []),
                "triggers.cancel": room_.triggers.cancel(tx, {"all": True}, "paused"),
                "triggers.pending": room_.triggers.pending(tx),
                "triggers.expire": room_.triggers.expire(tx),
                "triggers.prune": room_.triggers.prune(tx, 380),
                "policy.allows_handoff": room_.policy.allows_handoff(tx, post_ctx()),
                "wake.prune": room_.wake.prune(tx, 380),
                "wake_ledger.next_allowed": room_.wake_ledger.next_allowed("claude-a", "auto", "live", NOW),
                "images.healthy": room_.images.healthy(tx),
                "images.describe": room_.images.describe(tx, [412]),
                "images.sweep": room_.images.sweep(tx),
                "images.prune": room_.images.prune(tx, 380),
            }
        self.assertEqual(room_.calls, ["store.begin", *answers, "store.commit"])
        self.assertEqual(answers, {
            "store.get": None, "store.prune": None, "members.roster": (), "members.owner_uid": None,
            "mentions.whole_room": False, "fanout.prune": None, "triggers.handoff": [], "triggers.cancel": [],
            "triggers.pending": [], "triggers.expire": None, "triggers.prune": None, "policy.allows_handoff": 0,
            "wake.prune": None, "wake_ledger.next_allowed": 0, "images.healthy": True, "images.describe": {},
            "images.sweep": None, "images.prune": None})
        self.assertEqual(dict(room_.log)["wake_ledger.next_allowed"], ("claude-a", "auto", "live", NOW))
        self.assertEqual(dict(room_.log)["images.prune"], (380,))

    def test_a_test_sets_an_attribute_to_change_an_answer(self):
        room_ = self.room
        room_.policy.handoffs = 2
        room_.policy.reply = Decision(False, "reply_limit", 40.0)
        room_.mentions.whole = True
        room_.members.owner_uids["claude-a"] = 4242
        room_.wake_ledger.next = 140
        room_.images.described = {412: {"image_id": "5f" * 16}}
        with room_.store.transaction("desk") as tx:
            self.assertEqual(room_.policy.allows_handoff(tx, post_ctx()), 2)
            self.assertEqual(room_.policy.reply_allowed(tx, "claude-a", "handoff"),
                             Decision(False, "reply_limit", 40.0))
            self.assertIs(room_.mentions.whole_room("@everyone"), True)
            self.assertEqual(room_.members.owner_uid(tx, "claude-a"), 4242)
            self.assertEqual(room_.images.describe(tx, [412]), {412: {"image_id": "5f" * 16}})
            self.assertEqual(room_.wake_ledger.next_allowed("claude-a", "auto", "live", NOW), 140)

    def test_a_test_makes_a_new_call_refuse(self):
        room_ = self.room
        room_.triggers.refuse["open"] = Refusal(503, "policy_unavailable")
        room_.images.refuse["attach"] = Refusal(422, "invalid_image")
        stored = Stored(412, "m" * 32)
        for call, args, error in ((room_.triggers.open, ("claude-a", 412, "operator"), "policy_unavailable"),
                                  (room_.images.attach, ("5f" * 16, stored, OPERATOR), "invalid_image")):
            with self.subTest(error=error), self.assertRaises(Refusal) as caught:
                with room_.store.transaction("desk") as tx:
                    call(tx, *args)
            self.assertEqual(caught.exception.error, error)
        self.assertEqual(room_.calls, ["store.begin", "triggers.open", "store.rollback",
                                       "store.begin", "images.attach", "store.rollback"])
        self.assertEqual((room_.triggers.states, room_.images.attached), ({}, []))

    def test_a_trigger_and_an_image_roll_back_with_their_transaction(self):
        room_ = self.room
        stored = Stored(412, "m" * 32)
        with self.assertRaises(Refusal):
            with room_.store.transaction("desk") as tx:
                room_.images.attach(tx, "5f" * 16, stored, OPERATOR)
                room_.triggers.open(tx, "claude-a", 412, "operator")
                self.assertEqual((len(room_.triggers.states), len(room_.images.attached)), (1, 1))
                raise Refusal(409, "outside_active_window")
        self.assertEqual((room_.triggers.states, room_.images.attached), ({}, []))
        with room_.store.transaction("desk") as tx:
            room_.images.attach(tx, "5f" * 16, stored, OPERATOR)
            trigger_id = room_.triggers.open(tx, "claude-a", 412, "operator")
        self.assertEqual((room_.triggers.states, room_.images.attached),
                         ({trigger_id: "open"}, [("5f" * 16, 412, "operator")]))

    def test_an_image_that_no_test_gave_is_not_there(self):
        room_ = self.room
        room_.images.files[("claude-a", 412)] = ({"type": "image/png"}, "/nonexistent/412.png")
        with room_.store.transaction("desk") as tx:
            self.assertEqual(room_.images.open_for_member(tx, "claude-a", 412),
                             ({"type": "image/png"}, "/nonexistent/412.png"))
            with self.assertRaises(Refusal) as caught:
                room_.images.open_for_member(tx, "planner-b", 412)
        self.assertEqual((caught.exception.code, caught.exception.error), (404, "no_image"))

    def test_an_acknowledgement_uses_nothing_and_a_decline_ends_the_trigger(self):
        room_ = self.room
        with room_.store.transaction("desk") as tx:
            trigger_id = room_.triggers.open(tx, "claude-a", 412, "operator")
            self.assertEqual(room_.triggers.pending(tx), [
                {"trigger_id": trigger_id, "member_id": "claude-a", "trigger_seq": 412, "source": "mention",
                 "root_seq": 412}])
            self.assertEqual(room_.triggers.working(tx, trigger_id, "claude-a"), 412)
            self.assertEqual(room_.triggers.states[trigger_id], "open")
            # Another member's trigger is refused, as a use of it is.
            for call, args in ((room_.triggers.working, ()), (room_.triggers.decline, ("failed",))):
                with self.subTest(call=call.__name__), self.assertRaises(Refusal) as caught:
                    call(tx, trigger_id, "planner-b", *args)
                self.assertEqual((caught.exception.code, caught.exception.error), (409, "trigger_consumed"))
            self.assertEqual(room_.triggers.decline(tx, trigger_id, "claude-a", "failed"), "cancelled")
            self.assertEqual(room_.triggers.reasons[trigger_id], "failed")
            self.assertEqual(room_.triggers.pending(tx), [])

    def test_a_cancel_takes_one_key_and_gives_what_it_cancelled(self):
        room_ = self.room
        first, second = room_.triggers.add("claude-a", 412), room_.triggers.add("planner-b", 413)
        with room_.store.transaction("desk") as tx:
            self.assertEqual(room_.triggers.cancel(tx, {"member": "planner-b"}, "muted"), [(second, "planner-b")])
            self.assertEqual(room_.triggers.cancel(tx, {"root": 412}, "stopped"), [(first, "claude-a")])
            self.assertEqual(room_.triggers.cancel(tx, {"all": True}, "paused"), [])
            for where in ({}, {"member": "claude-a", "all": True}, {"member_id": "claude-a"}, "claude-a"):
                with self.subTest(where=where), self.assertRaises(AssertionError):
                    room_.triggers.cancel(tx, where, "paused")
        self.assertEqual(room_.triggers.reasons, {second: "muted", first: "stopped"})

    def test_a_cancel_rolls_back_with_its_transaction(self):
        room_ = self.room
        trigger_id = room_.triggers.add("claude-a", 412)
        with self.assertRaises(Refusal):
            with room_.store.transaction("desk") as tx:
                self.assertEqual(room_.triggers.cancel(tx, {"trigger": trigger_id}, "paused"),
                                 [(trigger_id, "claude-a")])
                raise Refusal(503, "policy_unavailable")
        self.assertEqual((room_.triggers.states[trigger_id], room_.triggers.reasons), ("open", {}))

    def test_the_fanout_gives_delivery_records(self):
        room_ = self.room
        room_.fanout.mentioned = ["claude-a"]
        with room_.store.transaction("desk") as tx:
            deliveries = room_.fanout.stage(tx, Stored(412, "m" * 32), OPERATOR)
        self.assertEqual(deliveries, [Delivery("claude-a", "staged", mentioned=True),
                                      Delivery("gemini-b", "staged")])
        # `@everyone` names each member in an operator's message, and nobody in an agent's.
        room_.mentions.whole = True
        with room_.store.transaction("desk") as tx:
            for sender, mentioned in ((OPERATOR, [True, True]), (AGENT_A, [False])):
                room_.fanout.mentioned = []
                deliveries = room_.fanout.stage(tx, Stored(413, "n" * 32), sender)
                self.assertEqual([delivery.mentioned for delivery in deliveries], mentioned)

    def test_a_call_with_a_transaction_needs_the_open_one(self):
        room_ = self.room
        for call, args in ((room_.triggers.expire, ()), (room_.images.sweep, ()), (room_.members.roster, ()),
                           (room_.store.get, (412,)), (room_.triggers.pending, ()),
                           (room_.policy.reply_allowed, ("claude-a", "mention"))):
            with self.subTest(call=call.__qualname__), self.assertRaises(AssertionError):
                call(None, *args)
        self.assertEqual(room_.calls, [])

    def test_a_signal_to_the_wake_controller_runs_outside_a_transaction(self):
        room_ = self.room
        room_.wake.nudge("desk", "claude-a")
        room_.members.serve("desk")
        self.assertEqual((room_.wake.nudged, room_.members.served), ([("desk", "claude-a")], ["desk"]))
        with room_.store.transaction("desk"):
            for call, args in ((room_.wake.nudge, ("desk", "claude-a")), (room_.wake.consider, ("desk", 412)),
                               (room_.members.serve, ("desk",))):
                with self.subTest(call=call.__qualname__), self.assertRaises(AssertionError):
                    call(*args)

    def test_the_ledger_fake_takes_the_cause_and_the_kind(self):
        room_ = self.room
        room_.wake_ledger.configure("/nonexistent/wake-ledger.jsonl")
        self.assertEqual(room_.wake_ledger.path, "/nonexistent/wake-ledger.jsonl")
        first = room_.wake_ledger.charge("claude-a", "a1" * 16, "operator", "live", "room:desk", NOW)
        second = room_.wake_ledger.charge("claude-a", "a2" * 16, "auto", "live", "room:desk", NOW + 1)
        self.assertEqual((first, second), (Decision(True), Decision(False, "floor", 300.0)))
        self.assertEqual(room_.log[1], ("wake_ledger.charge",
                                        ("claude-a", "a1" * 16, "operator", "live", "room:desk", NOW)))
        room_.wake_ledger.void("a1" * 16)
        self.assertEqual(room_.wake_ledger.floors, {})


if __name__ == "__main__":
    unittest.main()
