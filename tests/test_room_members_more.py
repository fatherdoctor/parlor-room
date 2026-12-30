"""Request, read, and post tests for the member socket."""

import json
import secrets
import socket
import unittest
from unittest.mock import patch

from parlor_room.messages import MAX_MESSAGE
from parlor_room.room import cli, members, store
from parlor_room.room.pipeline import Decision

from room_fakes import NOW
from test_room_members import ACTION_KEY, MemberCase, READ, TOKEN_B, refused


class RequestTests(MemberCase):
    def test_a_request_for_another_room_is_refused(self):
        for name in ("attic", "Desk", "", None, 7, ["desk"]):
            with self.subTest(room=name):
                request_id = secrets.token_hex(16)
                self.assert_invalid(self.line("read", request_id=request_id, room=name), request_id)

    def test_a_missing_or_malformed_field_is_refused_before_any_gate(self):
        trigger = self.trigger()
        post = {"trigger": trigger, "client_msg_id": cli.reply_id(trigger), "body": "Reviewed."}
        bad = {
            "an unknown verb": ("shout", {}),
            "a verb that is no text": (["read"], {}),
            "a limit of 0": ("read", {"limit": 0}), "a limit of 51": ("read", {"limit": 51}),
            "a limit that is no number": ("read", {"limit": "20"}), "a limit that is true": ("read", {"limit": True}),
            "a null limit": ("read", {"limit": None}), "a cursor below 0": ("read", {"after": -1}),
            "a cursor that is no whole number": ("read", {"after": 4.5}),
            "a read with a field of a post": ("read", {"body": "Reviewed."}),
            "an ack without a number": ("ack", {}), "an ack with text": ("ack", {"through": "413"}),
            "an ack with a number too large": ("ack", {"through": 10 ** 19}),
            "a post without a body": ("post", {**post, "body": None}),
            "a post with a body that is no text": ("post", {**post, "body": ["Reviewed."]}),
            "a post with a body over the limit": ("post", {**post, "body": "x" * (MAX_MESSAGE + 1)}),
            "a post without a trigger": ("post", {key: post[key] for key in ("client_msg_id", "body")}),
            "a post with a trigger in upper case": ("post", {**post, "trigger": trigger.upper() + "AB"}),
            "a post with a short message ID": ("post", {**post, "client_msg_id": "c2" * 15}),
            "a post that names its sender": ("post", {**post, "sender_id": "operator"}),
            "a post that names its standing": ("post", {**post, "standing": "local"}),
            "a post that names its role": ("post", {**post, "role": "operator"}),
            "a working line with a line break": ("working", {"trigger": trigger, "body": "On it.\nAnd more."}),
            "a working line of 201 characters": ("working", {"trigger": trigger, "body": "x" * 201}),
            "an empty working line": ("working", {"trigger": trigger, "body": ""}),
            "a blank working line": ("working", {"trigger": trigger, "body": "   "}),
            "a working line with a message ID of its own": ("working", {"trigger": trigger,
                                                                         "client_msg_id": "c2" * 16}),
            "a working line with an outcome": ("working", {"trigger": trigger, "outcome": "uncertain",
                                                            "outcome_key": ACTION_KEY}),
            "a decline without a reason": ("decline", {"trigger": trigger}),
            "a decline with a reason of its own": ("decline", {"trigger": trigger, "reason": "paused"}),
            "a decline with a reason that is no text": ("decline", {"trigger": trigger, "reason": ["failed"]}),
            "a decline with a body": ("decline", {"trigger": trigger, "reason": "declined", "body": "No."}),
            "an idle note with text": ("idle", {"body": "Idle."}),
        }
        for name, (verb, fields) in bad.items():
            with self.subTest(name):
                request_id = secrets.token_hex(16)
                self.assert_invalid(self.line(verb, request_id=request_id, **fields), request_id)
        self.assertEqual(self.gates.triggers.states[trigger], "open")

    def test_a_request_without_a_well_formed_id_gets_no_id_back(self):
        for request_id in ("r1", "C2" * 16, 7, ["c2" * 16]):
            with self.subTest(request_id=request_id):
                request = {**json.loads(self.line("read")), "id": request_id}
                self.assert_invalid(json.dumps(request).encode() + b"\n")
        request = json.loads(self.line("read"))
        del request["id"]
        self.assert_invalid(json.dumps(request).encode() + b"\n")

    def test_a_reference_outside_the_links_of_the_room_or_with_a_bad_id_is_refused(self):
        trigger = self.trigger()
        bad = {"a kind outside the links": {"kind": "wiki", "id": "t-4821a"},
               "an ID with a slash": {"kind": "mail", "id": "t/4821a"},
               "an ID of dots": {"kind": "mail", "id": ".."},
               "an empty ID": {"kind": "mail", "id": ""}, "an ID that is no text": {"kind": "mail", "id": 4821},
               "a kind that is no text": {"kind": ["mail"], "id": "t-4821a"},
               "a third key": {"kind": "mail", "id": "t-4821a", "url": "https://other.example.org/"},
               "no ID": {"kind": "mail"}, "no object": "mail:t-4821a", "null": None}
        for verb, fields in (("post", {"client_msg_id": cli.reply_id(trigger), "body": "Reviewed."}),
                             ("working", {})):
            for name, ref in bad.items():
                with self.subTest(verb=verb, ref=name):
                    request_id = secrets.token_hex(16)
                    self.assert_invalid(self.line(verb, request_id=request_id, trigger=trigger, ref=ref, **fields),
                                        request_id)
        self.assertEqual(self.gates.triggers.states[trigger], "open")

    def test_an_action_key_of_another_form_is_refused(self):
        trigger = self.trigger()
        bad = {"upper case": {"outcome": "uncertain", "outcome_key": "k-" + "CA" * 16},
               "no prefix": {"outcome": "uncertain", "outcome_key": "ca" * 16},
               "too short": {"outcome": "uncertain", "outcome_key": "k-" + "ca" * 15},
               "with a line break": {"outcome": "uncertain", "outcome_key": ACTION_KEY + "\n"},
               "no text": {"outcome": "uncertain", "outcome_key": 7},
               "an outcome without a key": {"outcome": "uncertain"},
               "a key without an outcome": {"outcome_key": ACTION_KEY},
               "another outcome": {"outcome": "done", "outcome_key": ACTION_KEY}}
        for verb, fields in (("post", {"client_msg_id": cli.reply_id(trigger), "body": "Reviewed."}),
                             ("decline", {"reason": "failed"})):
            for name, outcome in bad.items():
                with self.subTest(verb=verb, key=name):
                    request_id = secrets.token_hex(16)
                    self.assert_invalid(self.line(verb, request_id=request_id, trigger=trigger, **outcome, **fields),
                                        request_id)
        self.assertEqual((self.gates.triggers.states[trigger], self.gates.triggers.reasons), ("open", {}))

    def test_the_requests_of_one_member_are_counted_before_the_verb_runs(self):
        self.enterContext(patch.object(members, "REQUEST_LIMIT", 3))
        for _ in range(3):
            self.assertIs(self.call("read")["ok"], True)
        self.reset()
        self.assertEqual(self.call("read"), refused(429, "rate_limited", 60))
        self.assertEqual(self.gates.calls, [])
        self.assertEqual(self.charges(), [("member_req:claude-a", 3)])
        self.assertEqual([(row["action"], row["result"], row["member_id"]) for row in self.records()],
                         [("member_read", "rate_limited", "claude-a")])
        # The count is one member's.
        self.as_runner()
        self.assertIs(self.call("read", token=TOKEN_B)["ok"], True)

    def test_a_repeated_request_id_does_not_count_once(self):
        self.enterContext(patch.object(members, "REQUEST_LIMIT", 3))
        same = "c2" * 16
        answers = [self.call("read", request_id=same)["ok"] for _ in range(4)]
        self.assertEqual(answers, [True, True, True, False])

    def test_a_refused_verb_is_still_counted(self):
        self.gates.members.active_ids = set()
        self.assertEqual(self.call("read"), refused(403, "member_not_active"))
        self.assertEqual(self.charges(), [("member_req:claude-a", 1)])

    def test_a_fifth_connection_at_once_is_closed(self):
        self.enterContext(patch.object(members, "READ_SECONDS", 3))

        def free():
            if not self.listener.slots.acquire(blocking=False):
                return False
            self.listener.slots.release()
            return True

        held = [socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) for _ in range(4)]
        for channel in held:
            self.addCleanup(channel.close)
            channel.connect(str(self.socket_path))
        self.wait_for(lambda: not free())
        self.assertEqual(self.send(self.line("read")), b"")
        self.assertEqual(self.gates.calls, [])
        for channel in held:
            channel.close()
        self.wait_for(free)
        self.assertIs(self.call("read")["ok"], True)


class ReadTests(MemberCase):
    def generation(self):
        with store.transaction("desk") as tx:
            return store.summary(tx)["room_generation"]

    def test_the_read_answer_has_the_shape_of_the_fixture(self):
        self.as_runner()
        self.gates.policy.summary = lambda tx: {"preset": "mentions", "paused": False}
        answer = self.call("read", token=TOKEN_B, after=None, limit=20)
        self.assertEqual(answer, {**READ, "ok": True, "room_generation": self.generation()})
        self.assertEqual(answer["room"], {"id": "desk", "label": "Desk", "kind": "local", "form": "group"})
        self.assertRegex(answer["room_generation"], r"\A[0-9a-f]{32}\Z")
        self.assertEqual(self.gates.log, [("members.active", ("planner-b",)), ("fanout.feed", ("planner-b", None, 20)),
                                          ("policy.reply_allowed", ("planner-b", "mention"))])
        # The member command prints it.
        self.assertIn('Room "Desk" (local room).', cli.render(answer))

    def test_the_cursor_and_the_limit_reach_the_feed(self):
        for fields, expected in (({}, (None, 20)), ({"after": None}, (None, 20)), ({"after": 0, "limit": 1}, (0, 1)),
                                 ({"after": 400, "limit": 50}, (400, 50))):
            with self.subTest(fields=fields):
                self.reset()
                self.assertIs(self.call("read", **fields)["ok"], True)
                self.assertEqual(dict(self.gates.log)["fanout.feed"], ("claude-a", *expected))

    def test_a_waiting_reply_shows_its_reason_and_its_earliest_time(self):
        self.gates.policy.reply = Decision(False, "reply_limit", 40.0)
        self.assertEqual(self.call("read")["policy"],
                         {"preset": None, "may_reply": False, "reason": "reply_limit", "earliest": NOW + 40.0})
        for answer in (None, True, Decision(False), Decision("yes")):
            with self.subTest(answer=answer):
                self.gates.policy.reply = answer
                self.assertEqual(self.call("read")["policy"], {"preset": None, "may_reply": False,
                                                               "reason": "policy_unavailable", "earliest": None})

    def test_a_member_that_only_an_agent_asked_is_told_the_limit_of_a_handoff_reply(self):
        for asks, expected in ((("handoff",), "handoff"), (("handoff", "external"), "handoff"),
                               (("handoff", "turn"), "handoff"), ((), "handoff"),
                               (("handoff", "mention"), "mention")):
            with self.subTest(asks=asks):
                self.fed["triggers"] = [{**READ["triggers"][0], "ask": ask} for ask in asks]
                self.reset()
                self.call("read")
                self.assertEqual(dict(self.gates.log)["policy.reply_allowed"], ("claude-a", expected))

    def test_a_member_that_is_not_active_reads_nothing(self):
        self.gates.members.active_ids = {"planner-b"}
        for verb, fields in (("read", {}), ("ack", {"through": 413})):
            with self.subTest(verb=verb):
                self.reset()
                self.assertEqual(self.call(verb, **fields), refused(403, "member_not_active"))
                self.assertEqual(self.gates.calls, ["members.active"])

    def test_a_feed_that_is_no_feed_is_refused(self):
        for feed in ([], None, {"items": []}):
            with self.subTest(feed=feed):
                self.gates.fanout.feed = lambda tx, member_id, after_seq, limit, feed=feed: feed
                self.assertEqual(self.call("read"), refused(503, "policy_unavailable"))

    def test_a_verb_that_fails_says_no_and_nothing_of_the_failure(self):
        def fail(tx, member_id, after_seq, limit):
            raise RuntimeError("an invented failure")

        self.gates.fanout.feed = fail
        self.assertEqual(self.call("read"), refused(503, "policy_unavailable"))
        self.assertEqual([(row["action"], row["result"]) for row in self.records()], [("member_read", "error")])
        self.assertNotIn("invented", self.log.getvalue())

    def test_an_ack_goes_to_the_fanout(self):
        self.assertEqual(self.call("ack", through=413), {"ok": True, "acked_through": 413, "unread": 0})
        self.assertEqual(self.gates.log, [("members.active", ("claude-a",)), ("fanout.ack", ("claude-a", 413))])
        self.gates.fanout.ack = lambda tx, member_id, through_seq: None
        self.assertEqual(self.call("ack", through=413), refused(503, "policy_unavailable"))


class PostTests(MemberCase):
    def post(self, trigger, body="Reviewed. Two points.", **fields):
        fields.setdefault("client_msg_id", cli.reply_id(trigger))
        return self.call("post", trigger=trigger, body=body, **fields)

    def test_a_post_is_one_reply_of_the_member_that_the_socket_named(self):
        trigger = self.trigger()
        answer = self.post(trigger, outcome="uncertain", outcome_key=ACTION_KEY,
                           ref={"kind": "mail", "id": "t-4821a"})
        (message,) = self.messages()
        self.assertEqual(answer, {"ok": True, "seq": message["seq"], "msg_id": message["msg_id"]})
        self.assertEqual({key: message[key] for key in (
            "sender_id", "sender_role", "kind", "body", "trigger_id", "standing", "outcome", "outcome_key",
            "ref_kind", "ref_id")}, {
            "sender_id": "claude-a", "sender_role": "agent", "kind": "message", "body": "Reviewed. Two points.",
            "trigger_id": trigger, "standing": None, "outcome": "uncertain", "outcome_key": ACTION_KEY,
            "ref_kind": "mail", "ref_id": "t-4821a"})
        self.assertEqual(self.gates.triggers.states[trigger], "consumed")
        self.assertEqual(self.gates.wake.considered, [("desk", message["seq"])])
        self.assertEqual(self.records(), [{"action": "member_post", "result": "accepted", "room_id": "desk",
                                           "member_id": "claude-a", "correlation_id": message["msg_id"]}])

    def test_a_repeated_post_returns_the_stored_reply_and_another_text_is_refused(self):
        trigger = self.trigger()
        first = self.post(trigger)
        self.assertEqual(self.post(trigger), first)
        self.assertEqual(self.post(trigger, body="Another text."), refused(409, "trigger_consumed"))
        self.assertEqual(self.post(trigger, client_msg_id="c9" * 16), refused(409, "trigger_consumed"))
        self.assertEqual(len(self.messages()), 1)

    def test_a_post_to_the_trigger_of_another_member_is_refused(self):
        trigger = self.trigger("planner-b")
        self.assertEqual(self.post(trigger), refused(409, "trigger_consumed"))
        self.assertEqual((self.gates.triggers.states[trigger], self.messages()), ("open", []))
        self.assertEqual([(row["action"], row["result"], row["member_id"]) for row in self.records()],
                         [("member_post", "trigger_consumed", "claude-a")])

    def test_a_body_that_the_store_refuses_leaves_the_trigger_open(self):
        trigger = self.trigger()
        for body in ("\x00", "   ", "A bell: \x07"):
            with self.subTest(body=body):
                self.assertEqual(self.post(trigger, body=body), refused(422, "invalid_message"))
        self.assertEqual((self.gates.triggers.states[trigger], self.messages()), ("open", []))

    def test_the_refusal_of_a_gate_is_the_answer(self):
        trigger = self.trigger()
        self.gates.policy.budget_wait = 41
        self.assertEqual(self.post(trigger), refused(429, "reply_rate_limited", 41))
        self.gates.policy.budget_wait = None
        self.gates.policy.paused = True
        self.assertEqual(self.post(trigger), refused(409, "room_paused"))
        self.assertEqual((self.gates.triggers.states[trigger], self.messages()), ("open", []))

    def test_working_twice_stores_one_line_and_leaves_the_trigger_open(self):
        trigger = self.trigger()
        first = self.call("working", trigger=trigger)
        # The member command sends the ID that the room makes itself.
        second = self.call("working", trigger=trigger, client_msg_id=cli.reply_id(trigger, "working"))
        (message,) = self.messages()
        self.assertEqual(first, {"ok": True, "seq": message["seq"], "msg_id": message["msg_id"]})
        self.assertEqual(second, first)
        self.assertEqual({key: message[key] for key in ("sender_id", "kind", "body", "for_seq", "trigger_id",
                                                        "client_msg_id")},
                         {"sender_id": "claude-a", "kind": "working", "body": "On it.", "for_seq": 412,
                          "trigger_id": None, "client_msg_id": cli.reply_id(trigger, "working")})
        self.assertEqual(self.gates.triggers.states[trigger], "open")
        self.assertEqual(self.gates.wake.considered, [])
        # The final reply still uses the trigger.
        self.assertIs(self.post(trigger)["ok"], True)
        self.assertEqual(self.gates.triggers.states[trigger], "consumed")

    def test_working_after_the_final_reply_is_409(self):
        trigger = self.trigger()
        self.assertIs(self.post(trigger)["ok"], True)
        self.assertEqual(self.call("working", trigger=trigger), refused(409, "trigger_consumed"))
        self.assertEqual([message["kind"] for message in self.messages()], ["message"])

    def test_a_working_line_of_its_own_and_its_reference_are_stored(self):
        trigger = self.trigger()
        answer = self.call("working", trigger=trigger, body="Reading the plan first.",
                           ref={"kind": "mail", "id": "t-4821a"})
        (message,) = self.messages()
        self.assertEqual((answer["seq"], message["body"], message["ref_kind"], message["ref_id"]),
                         (message["seq"], "Reading the plan first.", "mail", "t-4821a"))

    def test_working_for_the_trigger_of_another_member_is_refused(self):
        trigger = self.trigger("planner-b")
        self.assertEqual(self.call("working", trigger=trigger), refused(409, "trigger_consumed"))
        self.assertEqual((self.gates.triggers.acknowledged, self.messages()), ([], []))


if __name__ == "__main__":
    unittest.main()
