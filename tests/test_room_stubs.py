"""The interfaces of the design, section 4.7, written down as stubs, records and fakes.

Every function of every room module exists with its parameter names. Each stub refuses, gives its neutral value
or raises, and a room does not start while a mark is false. A test of a stub's behavior is skipped when the
module it tests has `BUILT` true, so the task that builds a module edits nothing here.

All members, rooms and messages are invented. No test opens a file, a socket or a database.
"""

import dataclasses
import inspect
import json
import tempfile
import time
import unittest
from contextlib import ExitStack
from importlib import import_module
from pathlib import Path
from unittest.mock import patch

from parlor_room import room
from parlor_room.room import (api_images, api_turn, endpoint, fanout, image_check, images, members, mentions,
                              pipeline, policy, runner, runner_cli, runner_proc, store, triggers, turns, wake,
                              wake_ledger, wake_paste, wake_stamp, wake_watch)
from parlor_room.room.pipeline import (Decision, Delivery, Message, PostContext, Principal, Refusal, Stored,
                                       WakeAnswer, WakeContext)
from parlor_room.sessions import Settings
from parlor_room.site_config import RoomConfig

from room_fakes import AGENT_A, FAKES, NOW, OPERATOR, FakeRoom, FakeTransaction

ROOT = Path(__file__).resolve().parents[1]

MODULES = ("pipeline", "store", "image_check", "images", "rate", "members", "api", "api_images", "fanout",
           "triggers", "wake_owner", "wake_stamp", "wake_watch", "wake_paste", "cli", "runner", "runner_proc",
           "runner_cli", "mentions", "endpoint", "wake", "turns", "api_turn", "wake_ledger", "policy",
           "settings_api", "mutes")
GATE_MODULES = ("store", "rate", "members", "mentions", "fanout", "triggers", "policy", "mutes", "wake",
                "wake_ledger", "images", "turns")
NEW_FILES = ("images", "image_check", "turns", "runner", "runner_proc", "runner_cli", "endpoint", "wake_stamp",
             "wake_watch", "wake_paste", "api_images", "api_turn")

# Every function of each gate module, as the table of section 4.7 has it. A gate module has exactly these, and
# `ensure_schema(tx)` and `summary(tx)` where the lists below name it.
GATES = {
    "store": {"configure": "(rooms)", "transaction": "(room_id)",
              "find_duplicate": "(tx, sender_id, client_msg_id, body)", "append": "(tx, message)",
              "get": "(tx, seq)", "page": "(tx, before_seq, limit)", "latest": "(tx, limit)", "prune": "(tx)"},
    "rate": {"healthy": "(tx)", "charge": "(tx, bucket, action_id, limit, window_s)",
             "release": "(tx, bucket, action_id)", "retry_after": "(tx, bucket, limit, window_s)"},
    "members": {"principal": "(connection)", "active": "(tx, member_id)", "roster": "(tx)",
                "owner_uid": "(tx, member_id)", "serve": "(room_id)",
                "refusal_answer": "(request_id, refusal)"},
    "mentions": {"parse": "(body, roster)", "whole_room": "(body)"},
    "fanout": {"stage": "(tx, stored, sender)", "feed": "(tx, member_id, after_seq, limit)",
               "ack": "(tx, member_id, through_seq)", "receipts": "(tx, since_seq)",
               "prune": "(tx, below_seq)"},
    "triggers": {"healthy": "(tx)",
                 "open": "(tx, member_id, trigger_seq, source_sender_id, source='mention')",
                 "handoff": "(tx, consumed_trigger_id, stored, deliveries)",
                 "consume": "(tx, trigger_id, member_id, client_msg_id)",
                 "working": "(tx, trigger_id, member_id)",
                 "decline": "(tx, trigger_id, member_id, reason, outcome=None, outcome_key=None)",
                 "cancel": "(tx, where, reason)", "pending": "(tx)", "expire": "(tx)",
                 "prune": "(tx, below_seq)"},
    "policy": {"healthy": "(tx)", "gate_pause": "(tx, ctx)", "gate_window": "(tx, ctx)",
               "gate_budget": "(tx, ctx)", "allows_wake": "(tx, ctx)", "allows_handoff": "(tx, ctx)",
               "reply_allowed": "(tx, member_id, source)"},
    "mutes": {"healthy": "(tx)", "hides": "(tx, member_id, message)", "blocks_post": "(tx, ctx)"},
    "wake": {"consider": "(room_id, seq)", "nudge": "(room_id, member_id)", "record": "(tx, ctx, decision)",
             "ask": "(ctx)", "settle": "(tx, ctx, answer)", "prune": "(tx, below_seq)"},
    "wake_ledger": {"configure": "(path)", "charge": "(member_id, action_id, cause, kind, source, now)",
                    "void": "(action_id)", "next_allowed": "(member_id, cause, kind, now)"},
    "images": {"healthy": "(tx)", "save": "(tx, uploader, client_msg_id, image, data)",
               "attach": "(tx, image_id, stored, sender)", "describe": "(tx, seqs)",
               "open_for_member": "(tx, member_id, seq)", "sweep": "(tx)", "prune": "(tx, below_seq)"},
    "turns": {"healthy": "(tx)", "open": "(tx, stored, deliveries)", "advance": "(tx, trigger_id)",
              "extend": "(tx, trigger_id)", "tick": "(tx)", "skip": "(tx, turn_id)", "stop": "(tx, turn_id)",
              "prune": "(tx, below_seq)"},
}
# The modules with a table. The merged `rate.py` has no `summary` and the merged `members.py` has one and no
# table; neither file changes in this step, so the lists follow the code.
WITH_SCHEMA = ("store", "rate", "fanout", "triggers", "policy", "mutes", "wake", "images", "turns")
WITH_SUMMARY = ("store", "members", "fanout", "triggers", "policy", "mutes", "wake", "images", "turns")

# "The other files" of section 4.7. `cli.py` is the merged stub; design task 12 adds its other calls.
OTHERS = {
    "image_check": {"inspect": "(data)", "clean": "(data)"},
    "endpoint": {"ask": "(socket_path, owner_uid, word, request_id, cause=None, wake_id=None)"},
    "wake_stamp": {"take": "(path, cause, kind, limits, now)", "give_back": "(path, line)"},
    "wake_paste": {"inspect_for_wake": "(gate)", "paste": "(gate, take_stamp, give_back_stamp)"},
    "wake_owner": {"main": "(argv=None)"},
    "cli": {"add_arguments": "(commands)", "run": "(args)"},
    "runner": {"main": "(argv=None)"},
    "runner_proc": {"start": "(call, folder, time_limit)", "wait": "(running, poll=0.5)", "stop": "(running)",
                    "end_recorded": "(folder)", "main": "(argv=None)"},
    "runner_cli": {"prompt": "(rendered_feed, state_text, triggers, voice_text=None)",
                   "command": "(config, prompt_path, schema_path, out_path, images)",
                   "result": "(config, stdout_path, out_path)", "version": "(config)",
                   "proven": "(config, version)"},
}

NEEDED = dataclasses.MISSING
# Every record: its fields in order, each with its default. NEEDED marks a field without one.
RECORDS = {
    (pipeline, "Principal"): [("member_id", NEEDED), ("role", NEEDED), ("site", "local"), ("kind", None)],
    (pipeline, "Message"): [("sender_id", NEEDED), ("sender_role", NEEDED), ("client_msg_id", NEEDED),
                            ("body", NEEDED), ("kind", "message"), ("trigger_id", None), ("standing", None),
                            ("outcome", None), ("outcome_key", None), ("for_seq", None), ("ref_kind", None),
                            ("ref_id", None)],
    (pipeline, "Stored"): [("seq", NEEDED), ("msg_id", NEEDED)],
    (pipeline, "Decision"): [("allowed", NEEDED), ("reason", None), ("earliest", None)],
    (pipeline, "Delivery"): [("member_id", NEEDED), ("state", NEEDED), ("offline", False), ("mentioned", False)],
    (pipeline, "PostContext"): [("room_id", NEEDED), ("sender", NEEDED), ("client_msg_id", NEEDED),
                                ("body", NEEDED), ("trigger_id", None), ("device_owner", None), ("image", None),
                                ("outcome", None), ("outcome_key", None), ("ref_kind", None), ("ref_id", None),
                                ("reason", None)],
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


def wake_ctx(**fields):
    return WakeContext("desk", "claude-a", "a1" * 16, messages=("message 412",), **fields)


class StubCase(unittest.TestCase):
    def is_stub(self, *modules):
        """Skip a test of a stub's behavior when a module it tests is built."""
        for tested in modules:
            if tested.BUILT is True:
                self.skipTest(f"{tested.__name__.rpartition('.')[2]} is built")

    def assert_refuses(self, code, error, call, *args):
        with self.assertRaises(Refusal) as caught:
            call(*args)
        self.assertEqual((caught.exception.code, caught.exception.error), (code, error))

    def assert_not_built(self, call, *args):
        with self.assertRaises(RuntimeError) as caught:
            call(*args)
        self.assertEqual(str(caught.exception), "not built")


class InterfaceTests(unittest.TestCase):
    """These hold for a stub and for the built module alike."""

    def test_the_modules_and_their_order(self):
        self.assertEqual(room.MODULES, MODULES)
        self.assertEqual(pipeline.GATE_MODULES, GATE_MODULES)
        self.assertEqual(set(GATES), set(GATE_MODULES))
        self.assertEqual(tuple(fake.name for fake in FAKES), GATE_MODULES)

    def test_every_new_file_is_a_module_with_a_mark(self):
        for name in NEW_FILES:
            with self.subTest(module=name):
                self.assertIn(name, room.MODULES)
                self.assertTrue((ROOT / "parlor_room" / "room" / f"{name}.py").is_file())
                self.assertIs(type(module(name).BUILT), bool)

    def test_a_gate_module_has_exactly_the_functions_of_the_design(self):
        for name in GATE_MODULES:
            expected = dict(GATES[name])
            if name in WITH_SCHEMA:
                expected["ensure_schema"] = "(tx)"
            if name in WITH_SUMMARY:
                expected["summary"] = "(tx)"
            found = own_functions(name)
            with self.subTest(module=name):
                self.assertEqual(sorted(found), sorted(expected))
            for call, function in found.items():
                with self.subTest(module=name, call=call):
                    self.assertEqual(str(inspect.signature(function)), expected.get(call))

    def test_every_other_file_has_the_calls_of_the_design(self):
        for name, calls in OTHERS.items():
            found = own_functions(name)
            for call, signature in calls.items():
                with self.subTest(module=name, call=call):
                    self.assertIn(call, found)
                    self.assertEqual(str(inspect.signature(found[call])), signature)

    def test_the_watch_has_the_calls_of_the_design(self):
        parameters = inspect.signature(wake_watch.Watch).parameters
        self.assertEqual(list(parameters), ["transcript_fd", "is_idle", "signal", "clock"])
        self.assertIs(parameters["clock"].default, time.monotonic)
        for call in ("step", "start", "stop"):
            with self.subTest(call=call):
                self.assertEqual(str(inspect.signature(getattr(wake_watch.Watch, call))), "(self)")

    def test_a_route_file_has_a_table(self):
        for routes in (api_images, api_turn):
            with self.subTest(module=routes.__name__):
                self.assertIsInstance(routes.ROUTES, dict)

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


class GateStubTests(StubCase):
    """The new calls of the gate modules, each with the stub body of the table."""

    def test_the_store_keeps_nothing(self):
        self.is_stub(store)
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / "desk.sqlite3"
            rooms = (RoomConfig("desk", "Desk", str(database), str(Path(folder) / "desk.sock"), ()),)
            self.assertIsNone(store.configure(rooms))
            self.assert_refuses(503, "policy_unavailable", store.transaction, "desk")
            self.assertEqual(list(Path(folder).iterdir()), [])
        self.assertIsNone(store.get(None, 412))
        self.assertIsNone(store.prune(None))

    def test_the_roster_is_empty_and_the_socket_is_not_served(self):
        self.is_stub(members)
        self.assertEqual(members.roster(None), ())
        self.assertIsNone(members.owner_uid(None, "claude-a"))
        with self.assertRaises(RuntimeError):
            members.serve("desk")

    def test_no_text_asks_for_a_whole_room_turn(self):
        self.is_stub(mentions)
        for body in ("@everyone please answer", "@all", "", "@claude-a please review the plan"):
            with self.subTest(body=body):
                self.assertIs(mentions.whole_room(body), False)

    def test_the_fanout_prunes_nothing(self):
        self.is_stub(fanout)
        self.assertIsNone(fanout.prune(None, 380))

    def test_no_trigger_of_any_source_opens(self):
        self.is_stub(triggers)
        for source in ("mention", "turn", "handoff"):
            with self.subTest(source=source):
                self.assertIsNone(triggers.open(None, "claude-a", 412, "operator", source))
        self.assertEqual(triggers.handoff(None, "t" * 32, Stored(414, "m" * 32),
                                          [Delivery("planner-b", "staged", mentioned=True)]), [])
        self.assertEqual(triggers.pending(None), [])

    def test_an_acknowledgement_and_a_decline_are_refused(self):
        self.is_stub(triggers)
        self.assert_refuses(503, "policy_unavailable", triggers.working, None, "t" * 32, "claude-a")
        self.assert_refuses(503, "policy_unavailable", triggers.decline, None, "t" * 32, "claude-a", "failed")
        self.assert_refuses(503, "policy_unavailable", triggers.decline, None, "t" * 32, "claude-a", "failed",
                            "uncertain", "k-" + "c" * 32)

    def test_a_cancel_finds_no_trigger(self):
        self.is_stub(triggers)
        for where in ({"trigger": "t" * 32}, {"member": "claude-a"}, {"root": 412}, {"all": True}):
            with self.subTest(where=where):
                self.assertEqual(triggers.cancel(None, where, "paused"), [])
        self.assertIsNone(triggers.expire(None))
        self.assertIsNone(triggers.prune(None, 380))

    def test_the_policy_allows_no_handoff_and_no_reply(self):
        self.is_stub(policy)
        handoffs = policy.allows_handoff(None, post_ctx())
        self.assertEqual((type(handoffs), handoffs), (int, 0))
        for source in ("mention", "turn", "handoff"):
            with self.subTest(source=source):
                self.assertEqual(policy.reply_allowed(None, "claude-a", source),
                                 Decision(False, "policy_unavailable"))
        for cause in ("operator", "auto"):
            with self.subTest(cause=cause):
                self.assertEqual(policy.allows_wake(None, wake_ctx(cause=cause)),
                                 Decision(False, "policy_unavailable"))

    def test_the_wake_controller_does_nothing(self):
        self.is_stub(wake)
        self.assertIsNone(wake.consider("desk", 412))
        self.assertIsNone(wake.consider("desk", None))
        self.assertIsNone(wake.nudge("desk", "claude-a"))
        self.assertEqual(wake.ask(wake_ctx(cause="operator")), WakeAnswer("refused", "unavailable"))
        self.assertIsNone(wake.prune(None, 380))

    def test_the_wake_ledger_allows_no_wake_of_any_cause_or_kind(self):
        self.is_stub(wake_ledger)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "wake-ledger.jsonl"
            self.assertIsNone(wake_ledger.configure(str(path)))
            for cause in ("operator", "auto"):
                for kind in ("live", "runner"):
                    with self.subTest(cause=cause, kind=kind):
                        self.assertEqual(wake_ledger.charge("claude-a", "a1" * 16, cause, kind, "room:desk", NOW),
                                         Decision(False, "unavailable"))
                        self.assertEqual(wake_ledger.next_allowed("claude-a", cause, kind, NOW), 0)
            self.assertIsNone(wake_ledger.void("a1" * 16))
            self.assertFalse(path.exists())

    def test_no_image_is_stored_attached_or_given_out(self):
        self.is_stub(images)
        image = image_check.Image("image/png", 1280, 720)
        self.assert_refuses(503, "policy_unavailable", images.save, None, OPERATOR, "c1" * 16, image, b"\x89PNG")
        self.assert_refuses(503, "policy_unavailable", images.attach, None, "5f" * 16, Stored(412, "m" * 32),
                            OPERATOR)
        self.assert_refuses(404, "no_image", images.open_for_member, None, "claude-a", 412)
        self.assertEqual(images.describe(None, [412, 413]), {})

    def test_the_image_module_holds_nothing(self):
        self.is_stub(images)
        self.assertIs(images.healthy(None), True)
        for call, args in ((images.ensure_schema, (None,)), (images.sweep, (None,)), (images.prune, (None, 380)),
                           (images.summary, (None,))):
            with self.subTest(call=call.__name__):
                self.assertIsNone(call(*args))

    def test_no_whole_room_turn_opens(self):
        self.is_stub(turns)
        deliveries = [Delivery("claude-a", "staged"), Delivery("planner-b", "staged")]
        self.assert_refuses(503, "policy_unavailable", turns.open, None, Stored(412, "m" * 32), deliveries)
        self.assertEqual(turns.stop(None, "u" * 32), [])

    def test_the_turn_module_holds_nothing(self):
        self.is_stub(turns)
        self.assertIs(turns.healthy(None), True)
        for call, args in ((turns.ensure_schema, (None,)), (turns.advance, (None, "t" * 32)),
                           (turns.extend, (None, "t" * 32)), (turns.tick, (None,)), (turns.skip, (None, "u" * 32)),
                           (turns.prune, (None, 380)), (turns.summary, (None,))):
            with self.subTest(call=call.__name__):
                self.assertIsNone(call(*args))

    def test_an_automatic_wake_is_denied_over_the_real_stubs(self):
        gates = pipeline.real_gates()
        self.is_stub(*(getattr(gates, name) for name in GATE_MODULES))
        fakes = FakeRoom()
        gates.store = fakes.store
        for cause in ("operator", "auto"):
            for kind in ("live", "runner"):
                with self.subTest(cause=cause, kind=kind):
                    ctx = wake_ctx(cause=cause, kind=kind)
                    self.assertEqual(pipeline.wake_attempt(gates, ctx), Decision(False, "policy_unavailable"))
                    # A policy that allows everything: the ledger stub still denies.
                    gates.policy = fakes.policy
                    self.assertEqual(pipeline.wake_attempt(gates, ctx), Decision(False, "unavailable"))
                    gates.policy = policy
        self.assertEqual(fakes.store.messages, [])


class OtherStubTests(StubCase):
    """The files of the owner's side and of the runner: each call raises, and nothing is sent, typed or started."""

    def test_no_image_is_read(self):
        self.is_stub(image_check)
        self.assert_not_built(image_check.inspect, b"\x89PNG\r\n\x1a\n")
        self.assert_not_built(image_check.clean, b"\x89PNG\r\n\x1a\n")

    def test_there_are_no_image_and_no_turn_routes(self):
        for routes in (api_images, api_turn):
            with self.subTest(module=routes.__name__):
                self.is_stub(routes)
                self.assertEqual(routes.ROUTES, {})

    def test_no_request_goes_to_an_endpoint(self):
        self.is_stub(endpoint)
        with patch("socket.socket") as opened:
            self.assert_not_built(endpoint.ask, "/nonexistent/wake.sock", 4242, "wake", "a1" * 16, "auto")
            self.assert_not_built(endpoint.ask, "/nonexistent/runner.sock", 4242, "stop", "a2" * 16, None,
                                  "a1" * 16)
        opened.assert_not_called()

    def test_no_stamp_is_taken(self):
        self.is_stub(wake_stamp)
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "wake.stamp")
            self.assert_not_built(wake_stamp.take, path, "auto", "live", wake_stamp.Limits(), NOW)
            self.assert_not_built(wake_stamp.give_back, path, "a line")
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_the_watch_looks_at_nothing_and_signals_nothing(self):
        self.is_stub(wake_watch)
        asked = []
        watch = wake_watch.Watch(None, lambda: asked.append("idle") or True, lambda: asked.append("signal"))
        for call in (watch.step, watch.start, watch.stop):
            with self.subTest(call=call.__name__):
                self.assert_not_built(call)
        self.assertEqual(asked, [])

    def test_nothing_is_pasted(self):
        self.is_stub(wake_paste)
        stamps = []
        self.assert_not_built(wake_paste.inspect_for_wake, object())
        self.assert_not_built(wake_paste.paste, object(), lambda: stamps.append("take"),
                              lambda line: stamps.append("give back"))
        self.assertEqual(stamps, [])

    def test_the_runner_does_not_start(self):
        self.is_stub(runner)
        with self.assertRaises(SystemExit) as caught:
            runner.main(["/nonexistent/runner.json"])
        self.assertIn("not built", str(caught.exception.code))

    def test_no_process_starts_and_none_is_signalled(self):
        self.is_stub(runner_proc)
        call = runner_proc.Call(("/nonexistent/agent-cli",), None, {}, "/nonexistent/work")
        running = runner_proc.Running(4711, 8812345)
        with patch("subprocess.Popen") as started, patch("os.kill") as killed, \
                patch("os.killpg", create=True) as group:
            self.assert_not_built(runner_proc.start, call, "/nonexistent/state", 600)
            self.assert_not_built(runner_proc.wait, running)
            self.assert_not_built(runner_proc.stop, running)
            self.assert_not_built(runner_proc.end_recorded, "/nonexistent/state")
            with self.assertRaises(SystemExit) as caught:
                runner_proc.main([])
        self.assertIn("not built", str(caught.exception.code))
        for used in (started, killed, group):
            used.assert_not_called()

    def test_no_prompt_and_no_command_is_built(self):
        self.is_stub(runner_cli)
        config = runner.Config("/nonexistent/desk.json", "/nonexistent/runner.sock", 4200,
                               "/nonexistent/runner.enabled", "/nonexistent/state", "codex",
                               "/nonexistent/agent-cli")
        self.assert_not_built(runner_cli.prompt, "feed", "notes", ["t" * 32])
        self.assert_not_built(runner_cli.command, config, "/nonexistent/turn.md", "/nonexistent/schema.json",
                              "/nonexistent/call.last", [])
        self.assert_not_built(runner_cli.result, config, "/nonexistent/call.out", "/nonexistent/call.last")
        self.assert_not_built(runner_cli.version, config)
        self.assert_not_built(runner_cli.proven, config, "0.0.0")

    def test_no_version_is_proven_read_only(self):
        self.is_stub(runner_cli)
        self.assertEqual(runner_cli.READ_ONLY_PROVEN, {"claude": (), "codex": (), "gemini": ()})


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

    def test_a_missing_mark_counts_as_false(self):
        with ExitStack() as stack:
            self.mark_all(stack)
            stack.enter_context(patch.object(turns, "BUILT", None))
            with self.assertRaisesRegex(ValueError, r"unfinished: turns\)"):
                room.start_check()

    def test_this_version_refuses_a_room_block_while_it_has_a_stub(self):
        unfinished = room.stubs()
        if not unfinished:
            self.skipTest("every module is built")
        self.assertIs(room.ALLOW_STUBS, False)
        with self.assertRaises(ValueError) as caught:
            room.start_check()
        self.assertIn("unfinished: " + ", ".join(unfinished) + ")", str(caught.exception))
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        config = {"bind": "127.0.0.1", "port": 0, "hosts": ["parlor-room.test"], "clients": ["127.0.0.1/32"],
                  "access_file": str(Path(folder.name) / "access.json"),
                  "sessions": [{"id": "claude-a", "provider": "claude", "label": "Helper",
                                "transcript": "/nonexistent/claude-a.jsonl", "owner_uid": 4242}],
                  "room": {"id": "desk", "label": "Desk", "database": "/nonexistent/desk.sqlite3",
                           "member_socket": "/nonexistent/desk.sock",
                           "members": [{"session": "claude-a", "handle": "claude-a", "token_sha256": "ab" * 32}]}}
        with self.assertRaisesRegex(ValueError, "The room is not built yet"):
            Settings(config)
        # The same configuration without the room block loads.
        del config["room"]
        self.assertIsNone(Settings(config).room)


class FakeTests(unittest.TestCase):
    """The fakes of tests/room_fakes.py, which the tests of every later room task run over."""

    def setUp(self):
        self.room = FakeRoom()

    def test_one_fake_for_each_gate_module_with_every_call(self):
        for name in GATE_MODULES:
            fake = getattr(self.room, name)
            self.assertEqual(fake.name, name)
            for call in own_functions(name):
                with self.subTest(module=name, call=call):
                    self.assertTrue(callable(getattr(fake, call, None)))
                    self.assertEqual(list(inspect.signature(getattr(fake, call)).parameters),
                                     list(inspect.signature(own_functions(name)[call]).parameters))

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
                "turns.healthy": room_.turns.healthy(tx),
                "turns.advance": room_.turns.advance(tx, "t" * 32),
                "turns.extend": room_.turns.extend(tx, "t" * 32),
                "turns.tick": room_.turns.tick(tx),
                "turns.skip": room_.turns.skip(tx, "u" * 32),
                "turns.stop": room_.turns.stop(tx, "u" * 32),
                "turns.prune": room_.turns.prune(tx, 380),
            }
        self.assertEqual(room_.calls, ["store.begin", *answers, "store.commit"])
        self.assertEqual(answers, {
            "store.get": None, "store.prune": None, "members.roster": (), "members.owner_uid": None,
            "mentions.whole_room": False, "fanout.prune": None, "triggers.handoff": [], "triggers.cancel": [],
            "triggers.pending": [], "triggers.expire": None, "triggers.prune": None, "policy.allows_handoff": 0,
            "wake.prune": None, "wake_ledger.next_allowed": 0, "images.healthy": True, "images.describe": {},
            "images.sweep": None, "images.prune": None, "turns.healthy": True, "turns.advance": None,
            "turns.extend": None, "turns.tick": None, "turns.skip": None, "turns.stop": [], "turns.prune": None})
        self.assertEqual(dict(room_.log)["wake_ledger.next_allowed"], ("claude-a", "auto", "live", NOW))
        self.assertEqual(dict(room_.log)["turns.skip"], ("u" * 32,))

    def test_a_test_sets_an_attribute_to_change_an_answer(self):
        room_ = self.room
        room_.policy.handoffs = 2
        room_.policy.reply = Decision(False, "reply_limit", 40.0)
        room_.mentions.whole = True
        room_.members.owner_uids["claude-a"] = 4242
        room_.wake_ledger.next = 140
        room_.turns.stopped = [("t" * 32, "claude-a")]
        room_.images.described = {412: {"image_id": "5f" * 16}}
        with room_.store.transaction("desk") as tx:
            self.assertEqual(room_.policy.allows_handoff(tx, post_ctx()), 2)
            self.assertEqual(room_.policy.reply_allowed(tx, "claude-a", "handoff"),
                             Decision(False, "reply_limit", 40.0))
            self.assertIs(room_.mentions.whole_room("@everyone"), True)
            self.assertEqual(room_.members.owner_uid(tx, "claude-a"), 4242)
            self.assertEqual(room_.turns.stop(tx, "u" * 32), [("t" * 32, "claude-a")])
            self.assertEqual(room_.images.describe(tx, [412]), {412: {"image_id": "5f" * 16}})
            self.assertEqual(room_.wake_ledger.next_allowed("claude-a", "auto", "live", NOW), 140)

    def test_a_test_makes_a_new_call_refuse(self):
        room_ = self.room
        room_.turns.refuse["open"] = Refusal(409, "turn_running")
        room_.images.refuse["attach"] = Refusal(422, "invalid_image")
        stored = Stored(412, "m" * 32)
        for call, args, error in ((room_.turns.open, (stored, []), "turn_running"),
                                  (room_.images.attach, ("5f" * 16, stored, OPERATOR), "invalid_image")):
            with self.subTest(error=error), self.assertRaises(Refusal) as caught:
                with room_.store.transaction("desk") as tx:
                    call(tx, *args)
            self.assertEqual(caught.exception.error, error)
        self.assertEqual(room_.calls, ["store.begin", "turns.open", "store.rollback",
                                       "store.begin", "images.attach", "store.rollback"])
        self.assertEqual((room_.turns.opened, room_.images.attached), ([], []))

    def test_a_turn_and_an_image_roll_back_with_their_transaction(self):
        room_ = self.room
        stored = Stored(412, "m" * 32)
        with self.assertRaises(Refusal):
            with room_.store.transaction("desk") as tx:
                room_.images.attach(tx, "5f" * 16, stored, OPERATOR)
                room_.turns.open(tx, stored, [Delivery("claude-a", "staged")])
                self.assertEqual((room_.turns.opened, len(room_.images.attached)), ([412], 1))
                raise Refusal(409, "outside_active_window")
        self.assertEqual((room_.turns.opened, room_.images.attached), ([], []))
        with room_.store.transaction("desk") as tx:
            room_.images.attach(tx, "5f" * 16, stored, OPERATOR)
            self.assertIsNone(room_.turns.open(tx, stored, []))
        self.assertEqual((room_.turns.opened, room_.images.attached), ([412], [("5f" * 16, 412, "operator")]))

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
            trigger_id = room_.triggers.open(tx, "claude-a", 412, "operator", "turn")
            self.assertEqual(room_.triggers.pending(tx), [
                {"trigger_id": trigger_id, "member_id": "claude-a", "trigger_seq": 412, "source": "turn",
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

    def test_a_call_with_a_transaction_needs_the_open_one(self):
        room_ = self.room
        for call, args in ((room_.turns.tick, ()), (room_.images.sweep, ()), (room_.members.roster, ()),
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
