"""The CodexAdapterTests of test_codex_adapter.py, split so that each file stays under 600 working lines.

The app-server of these tests names no file of the thread, so every row here comes from a live notification. The
rows of a saved file are in test_codex_rollout.py."""

import base64
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room import pictures
from parlor_room.codex_adapter import CodexAdapter
from parlor_room.masking import MASKED
from parlor_room.snapshot import DecisionRefused
from test_codex_adapter import MOCK_SOCKET, ScriptedWebSocket, THREAD, approval_event, completed, started

from test_pictures import png
from test_transcript_codex import THREAD as SAVED_THREAD, encode, item, meta


def ended(turn):
    return {"method": "turn/completed", "params": {"threadId": THREAD, "turn": turn}}


class CodexAdapterTests(unittest.TestCase):
    def setUp(self):
        self.socket = ScriptedWebSocket("/unused")
        self.replace = patch("parlor_room.codex_adapter.UnixWebSocket", return_value=self.socket)
        self.wire_factory = self.replace.start()
        self.addCleanup(self.replace.stop)
        self.adapter = CodexAdapter(MOCK_SOCKET, THREAD, allow_send=True, allow_approvals=True)
        self.addCleanup(self.adapter.close)

    def methods(self):
        return [message.get("method") for message in self.socket.writes]

    def test_generated_picture_is_reused_across_starts(self):
        data = png()
        name, encoded = "Scout", base64.b64encode(data).decode()
        for saved, remove in ((False, False), (True, False), (True, True)):
            with self.subTest(saved=saved, remove=remove), tempfile.TemporaryDirectory() as root:
                folder = Path(root) / "pictures"
                rollout = Path(root) / "rollout.jsonl"
                rollout.write_bytes(encode(meta()) + encode(item("ImageGeneration", id=name, result=encoded)))
                thread = SAVED_THREAD if saved else THREAD
                with patch.dict(os.environ, {pictures.FOLDER_VARIABLE: str(folder)}):
                    seen = []
                    for start in range(2):
                        wire = ScriptedWebSocket("/unused")
                        wire.return_thread = thread
                        self.wire_factory.return_value = wire
                        if saved:
                            wire.settings = {"path": str(rollout)}
                        else:
                            wire.next_read_events = [completed({"id": name, "type": "imageGeneration",
                                                                "result": encoded})]
                        adapter = CodexAdapter(MOCK_SOCKET, thread, rollout_root=Path(root))
                        try:
                            adapter.snapshot()
                            receipt = adapter.generated[name]
                        finally:
                            adapter.close()
                        self.assertEqual(pictures.redeem(receipt, thread, name)[0], data)
                        seen.append(receipt)
                        if remove and start == 0:
                            (folder / f"{receipt}.png").unlink()
                    self.assertEqual(seen[0] == seen[1], not remove)
                    self.assertEqual(len(list(folder.glob("*.png"))), 1)

    def test_context_is_the_present_model_and_effort_of_the_thread(self):
        self.socket.status = "idle"
        self.adapter.snapshot()  # The first read of a connection also asks for the models, and reads the thread again.
        for settings, expected in (
                ({"model": "model-a", "reasoningEffort": "high", "gitInfo": {"branch": "old"}},
                 {"model": "model-a", "effort": "high"}),
                ({"model": "model-b", "reasoningEffort": None}, {"model": "model-b"}),
                ({}, None)):
            with self.subTest(settings=settings):
                self.socket.settings = settings
                self.socket.writes.clear()
                snapshot = self.adapter.snapshot()
                self.assertEqual(snapshot.get("context"), expected)
                self.assertEqual((snapshot["status"], snapshot["send"]), ("Connected", True))
                self.assertEqual(self.methods().count("thread/read"), 1)
        self.socket.settings = {"model": "model-a"}
        self.assertIn("context", self.adapter.snapshot())
        self.socket.return_thread = "different"
        self.assertNotIn("context", self.adapter.snapshot(), "the values of a lost connection")

    def test_reconnect_replaces_the_rows_and_the_generation(self):
        self.socket.next_read_events = [completed({"id": "old", "type": "agentMessage", "text": "old"})]
        first = self.adapter.snapshot()
        self.assertEqual([row["id"] for row in first["events"]], ["old"])
        self.socket.return_thread = "different"
        self.assertEqual(self.adapter.snapshot()["events"], [])
        self.socket.return_thread = THREAD
        self.socket.next_read_events = [completed({"id": "new", "type": "agentMessage", "text": "new"})]
        current = self.adapter.snapshot()
        self.assertNotEqual(first["generation"], current["generation"])
        self.assertEqual([row["id"] for row in current["events"]], ["new"])

    def test_the_stream_is_ordered_and_bound_to_the_thread(self):
        self.socket.next_read_events = [
            completed({"id": "user", "type": "userMessage", "content": [{"type": "text", "text": "hello"}]}),
            completed({"id": "tool", "type": "commandExecution", "command": "true", "status": "failed"}),
            {"method": "item/agentMessage/delta",
             "params": {"threadId": "other", "itemId": "bad", "delta": "foreign"}},
            {"method": "item/agentMessage/delta",
             "params": {"threadId": THREAD, "itemId": "live", "delta": "hello back"}},
        ]
        view = self.adapter.snapshot()
        self.assertEqual([item["id"] for item in view["events"]], ["user", "tool", "live"])
        self.assertEqual(view["events"][1]["kind"], "tool")
        self.assertEqual(view["events"][1]["summary"], "Tool failed: Command")
        self.assertEqual(view["events"][2]["text"], "hello back")
        self.assertEqual(self.methods(), ["initialize", "initialized", "thread/read"])
        self.socket.next_read_events = [{"method": "item/agentMessage/delta", "params": {
            "threadId": THREAD, "itemId": "live", "delta": " again"}}]
        self.assertEqual(self.adapter.snapshot()["events"][-1]["text"], "hello back again")

    def test_transcript_details_use_structured_provider_fields(self):
        output = "line\n" + "x" * 20_000 + "\nlast\x00 line"
        peer_message = "First\n" + "y" * 20_000 + "\nLast"
        self.socket.next_read_events = [completed(item) for item in (
            {"id": "tool", "type": "commandExecution", "command": "example", "aggregatedOutput": output,
             "cwd": "/unused", "status": "completed"},
            {"id": "dynamic", "type": "dynamicToolCall", "tool": "fixture", "arguments": {"private": True},
             "contentItems": [{"type": "inputText", "text": "First"}, {"type": "inputImage", "imageUrl": "private"},
                              {"type": "inputText", "text": "Last"}]},
            {"id": "peer", "type": "collabAgentToolCall", "tool": "sendInput", "prompt": peer_message},
            {"id": "incoming", "type": "collabAgentToolCall", "tool": "sendInput", "prompt": peer_message,
             "senderThreadId": "peer-thread", "receiverThreadIds": [THREAD], "status": "completed"},
            {"id": "pending", "type": "collabAgentToolCall", "tool": "sendInput", "prompt": "Pending",
             "senderThreadId": "peer-thread", "receiverThreadIds": [THREAD], "status": "inProgress"},
            {"id": "unrelated", "type": "collabAgentToolCall", "tool": "sendInput", "prompt": "Other session",
             "senderThreadId": "peer-thread", "receiverThreadIds": ["other-thread"], "status": "completed"},
            {"id": "wait", "type": "collabAgentToolCall", "tool": "wait", "prompt": "hidden"},
            {"id": "user", "type": "userMessage", "content": [{"type": "text", "text": "A\ncomplete note"}]},
        )]
        rows = {row["id"]: row for row in self.adapter.snapshot()["events"]}
        self.assertEqual(rows["tool"]["text"], "example\n" + output.replace("\x00", ""))
        self.assertEqual(rows["dynamic"]["text"], "fixture\nFirst\nLast")
        self.assertEqual(rows["peer"]["kind"], "peer")
        self.assertEqual(rows["peer"]["text"], peer_message)
        self.assertEqual(rows["peer"]["direction"], "sent")
        self.assertEqual(rows["incoming"]["direction"], "received")
        self.assertEqual(rows["incoming"]["text"], peer_message)
        self.assertNotIn("pending", rows)
        self.assertNotIn("unrelated", rows)
        self.assertEqual(rows["user"]["kind"], "message")
        self.assertNotIn("direction", rows["user"])
        self.assertNotIn("wait", rows)

    def test_token_shapes_are_masked_in_tool_steps_only(self):
        value = "gh" + "p_" + "x" * 40
        note = f"before {value} after"
        hidden = f"before {MASKED} after"
        cases = (
            ("command", {"type": "commandExecution", "command": note}, hidden, "Command"),
            ("output", {"type": "commandExecution", "command": "example", "aggregatedOutput": note},
             f"example\n{hidden}", "Command"),
            ("diff", {"type": "fileChange", "changes": [{"path": "/test/file", "diff": note}]},
             f"/test/file\n{hidden}", "File change"),
            ("result", {"type": "mcpToolCall", "tool": "fixture",
                        "result": {"content": [{"type": "text", "text": note}]}}, f"fixture\n{hidden}", "Tool call"),
            ("answer", {"type": "agentMessage", "text": note}, note, None),
            ("person", {"type": "userMessage", "content": [{"type": "text", "text": note}]}, note, None),
            ("peer", {"type": "collabAgentToolCall", "tool": "sendInput", "prompt": note}, note, "Peer message"),
        )
        self.socket.next_read_events = [completed({"id": name, **item}) for name, item, _, _ in cases]
        rows = {row["id"]: row for row in self.adapter.snapshot()["events"]}
        for name, _, text, summary in cases:
            with self.subTest(case=name):
                self.assertEqual((rows[name]["text"], rows[name].get("summary")), (text, summary))

    def test_an_approval_prompt_shows_the_exact_command_with_a_token_shape(self):
        # Every character of the command stays, except that the token shape is hidden while the prompt waits.
        value = "gh" + "p_" + "x" * 40
        self.socket.next_read_events = [started(), approval_event(command=f"echo {value}")]
        self.assertEqual([part["text"] for part in self.adapter.snapshot()["pending"][0]["parts"]],
                         [f"echo {MASKED}", "/test"])

    def test_a_pending_file_change_prompt_hides_a_token_shape(self):
        value = "gh" + "p_" + "x" * 40
        note = f"before {value} after"
        hidden = f"before {MASKED} after"
        change = {"path": "/test/file", "diff": note, "kind": {"type": "update"}}
        file_item = {"id": "file-1", "type": "fileChange", "changes": [change]}
        file_approval = {"id": "files-1", "method": "item/fileChange/requestApproval",
                         "params": {"threadId": THREAD, "itemId": "file-1", "turnId": "turn-1"}}
        started_item = {"method": "item/started", "params": {
            "threadId": THREAD, "turnId": "turn-1", "item": file_item}}
        cases = (
            # The prompt of the change, and the finished step of the same text.
            ("the prompt", [started(), started_item, file_approval], True),
            ("the finished step", [completed({**file_item, "status": "completed"})], False),
        )
        for name, events, prompt in cases:
            self.adapter.close()
            self.socket.next_read_events = events
            with self.subTest(case=name):
                view = self.adapter.snapshot()
                summaries = [row["parts"][0]["text"] for row in view["pending"]]
                shown = "\n".join([*summaries, *(row["text"] for row in view["events"])])
                self.assertIn(hidden, shown)
                self.assertNotIn(value, shown)
                if prompt:
                    self.assertEqual(len(summaries), 1)
                    self.assertIn(hidden, summaries[0])
                else:
                    self.assertEqual(summaries, [])
                    self.assertEqual([row["text"] for row in view["events"]], [f"/test/file\n{hidden}"])

    def test_duration_uses_completed_turn_and_only_its_final_displayed_reply(self):
        now = int(time.time())
        self.socket.status = "idle"
        turns = [
            {"id": key, "startedAt": now - 10, "status": "completed", **timing}
            for key, timing in (
                ("complete", {"completedAt": now - 2, "durationMs": 8625}),
                ("legacy", {"completedAt": now - 6}),
                ("instant", {"completedAt": now - 10, "durationMs": 0}),
                ("missing-start", {"startedAt": None, "completedAt": now - 2, "durationMs": 5000}),
                ("missing-end", {"durationMs": 5000}),
                ("partial", {}),
                ("reversed", {"completedAt": now - 11, "durationMs": 0}),
                ("invalid", {"durationMs": True}),
                ("failed", {"status": "failed", "durationMs": 5000}),
                ("unfinished", {"status": "inProgress", "durationMs": 5000}),
            )
        ]
        events = [completed({"id": "intermediate", "type": "agentMessage", "text": "Earlier reply"}, "complete")]
        for turn in turns:
            events += [completed({"id": turn["id"], "type": "agentMessage", "text": "Reply",
                                  "startedAtMs": 1000, "completedAtMs": 2375}, turn["id"]), ended(turn)]
        self.socket.next_read_events = events
        view = self.adapter.snapshot()
        self.assertEqual({row["id"]: row["duration_seconds"] for row in view["events"]
                          if "duration_seconds" in row}, {"complete": 8.625, "legacy": 4, "instant": 0})
        self.assertFalse([row for row in view["events"] if "_reply" in row])

    def test_live_completion_details_stay_in_later_looks(self):
        self.socket.next_read_events = [
            completed({"id": "reply", "type": "agentMessage", "text": "Complete",
                       "startedAtMs": 1000, "completedAtMs": 1450}),
            completed({"id": "tool", "type": "commandExecution", "command": "example", "aggregatedOutput": "Result"}),
            ended({"id": "turn-1", "status": "completed", "startedAt": 1700000000,
                   "completedAt": 1700000003, "durationMs": 3450}),
        ]
        for _ in range(2):
            rows = {row["id"]: row for row in self.adapter.snapshot()["events"]}
            self.assertEqual(rows["reply"]["duration_seconds"], 3.45)
            self.assertEqual(rows["tool"]["text"], "example\nResult")

    def test_snapshot_shows_the_start_time_of_only_the_active_turn(self):
        self.socket.turns = [{"id": "first", "status": "inProgress", "startedAt": 1700000000}]
        self.assertEqual(self.adapter.snapshot()["turn_started_at"], 1700000000)
        self.socket.turns = [{"id": "second", "status": "inProgress", "startedAt": 1700000045}]
        self.assertEqual(self.adapter.snapshot()["turn_started_at"], 1700000045)
        self.socket.turns = [{"id": "third", "status": "inProgress", "startedAt": None}]
        self.assertNotIn("turn_started_at", self.adapter.snapshot())
        self.socket.status = "idle"
        self.socket.turns[0].update(status="completed", startedAt=1700000045)
        self.assertNotIn("turn_started_at", self.adapter.snapshot())

    def test_live_tool_steps_keep_their_own_receive_time_across_snapshots_and_reconnects(self):
        self.socket.turns = [{"id": "turn-1", "status": "inProgress", "startedAt": 1700000000}]
        for minute, item_id in enumerate(["a", "b", "c"], start=1):
            self.socket.next_read_events = [{"method": "item/started", "params": {
                "threadId": THREAD, "turnId": "turn-1",
                "item": {"id": item_id, "type": "commandExecution", "status": "inProgress"}}}]
            with patch("parlor_room.codex_adapter.time.time", return_value=1700000000 + 60 * minute):
                events = self.adapter.snapshot()["events"]
        expected = {"a": 1700000060, "b": 1700000120, "c": 1700000180}
        self.assertEqual({row["id"]: (row["timestamp"], row["time_source"]) for row in events},
                         {key: (stamp, "received") for key, stamp in expected.items()})
        self.socket.return_thread = "different"
        self.adapter.snapshot()
        self.socket.return_thread = THREAD
        # The new connection brings the same steps once more, as finished ones.
        self.socket.next_read_events = [completed({"id": key, "type": "commandExecution", "status": "completed"})
                                        for key in expected]
        with patch("parlor_room.codex_adapter.time.time", return_value=1700000900):
            events = self.adapter.snapshot()["events"]
        self.assertEqual({row["id"]: (row["timestamp"], row["time_source"]) for row in events},
                         {key: (stamp, "received") for key, stamp in expected.items()})

    def test_send_reaches_the_running_turn_and_uses_the_queue_only_after_a_clear_no(self):
        text = " first line\nsecond line "
        running = [{"id": "turn-1", "status": "inProgress"}]
        over = [{"id": "turn-1", "status": "completed"}]
        steer, add, start = "turn/steer", "thread/queue/add", "turn/start"
        for name, status, turns, outcomes, calls, answer in (
                ("a turn runs", "active", running, {}, [steer], "turn"),
                ("idle", "idle", over, {}, [start], "turn"),
                ("active, but no turn is known", "active", over, {}, [add], "queue"),
                ("the turn ended, a review or a compaction", "active", running, {steer: "refused"},
                 [steer, add], "queue"),
                ("no answer to the steer", "active", running, {steer: "lost"}, [steer], None),
                ("another turn answers", "active", running, {steer: {"turnId": "turn-2"}}, [steer], None),
                ("an answer without a turn", "active", running, {steer: {}}, [steer], None),
                ("no answer to the start", "idle", over, {start: "lost"}, [start], None)):
            with self.subTest(name):
                self.adapter.close()
                self.socket.status, self.socket.turns, self.socket.outcomes = status, turns, {}
                generation = self.adapter.snapshot()["generation"]
                self.socket.writes.clear()
                self.socket.outcomes = outcomes
                if answer is None:
                    with self.assertRaises(RuntimeError):
                        self.adapter.send(text, generation)
                else:
                    self.assertEqual(self.adapter.send(text, generation), answer)
                sent = [row for row in self.socket.writes if row.get("method") in (steer, add, start)]
                self.assertEqual([row["method"] for row in sent], calls)
                self.assertLessEqual(set(self.methods()), {"thread/read", steer, add, start})
                for row in sent:
                    params = dict(row["params"])
                    self.assertTrue(params.pop("clientUserMessageId"))
                    turn = {"expectedTurnId": "turn-1"} if row["method"] == steer else {}
                    self.assertEqual(params, {"threadId": THREAD, **turn,
                                              "input": [{"type": "text", "text": text, "text_elements": []}]})

    def test_a_send_that_ends_before_the_first_input_says_that_nothing_was_sent(self):
        self.socket.turns = [{"id": "turn-1", "status": "inProgress"}]
        for name, allowed, status, old, outcomes in (
                ("old generation", True, "active", True, {}),
                ("not loaded", True, "notLoaded", False, {}),
                ("switch off", False, "active", False, {}),
                ("no answer to the thread read", True, "active", False, {"thread/read": "lost"}),
                ("the thread read is refused", True, "active", False, {"thread/read": "refused"})):
            with self.subTest(name):
                self.adapter.close()
                self.adapter.allow_send, self.socket.status, self.socket.outcomes = True, "active", {}
                generation = self.adapter.snapshot()["generation"]
                self.adapter.allow_send, self.socket.status, self.socket.outcomes = allowed, status, outcomes
                with self.assertRaises(ValueError):
                    self.adapter.send("Sample", "0" * 32 if old else generation)
                self.assertFalse({"turn/steer", "turn/start", "thread/queue/add"} & set(self.methods()))

    def test_only_a_named_start_can_override_the_turn_in_the_reply(self):
        self.socket.settings["activeTurnId"] = "first"
        generation = self.adapter.snapshot()["generation"]
        self.socket.settings["activeTurnId"] = "next"
        active = {"method": "thread/status/changed", "params": {"threadId": THREAD, "status": {"type": "active"}}}
        for notices, expected in (([active], "next"), ([started("new"), active], "new")):
            with self.subTest(expected):
                self.socket.next_read_events = notices
                self.assertEqual(self.adapter.send("Sample", generation), "turn")
                self.assertEqual(self.socket.writes[-1]["params"]["expectedTurnId"], expected)

    def test_stop_is_bound_to_the_displayed_turn(self):
        self.adapter.allow_controls = True
        self.socket.turns = [{"id": "first", "status": "inProgress"}]
        snapshot = self.adapter.snapshot()
        token = snapshot["controls"]["stop"]
        self.socket.turns = [{"id": "next", "status": "inProgress"}]
        with self.assertRaisesRegex(ValueError, "no longer current"):
            self.adapter.control("stop", token, snapshot["generation"])
        self.assertNotIn("turn/interrupt", self.methods())
        latest = self.adapter.snapshot()
        self.assertNotEqual(latest["controls"]["stop"], token)
        self.adapter.control("stop", latest["controls"]["stop"], latest["generation"])
        self.assertEqual(self.socket.writes[-1]["params"], {"threadId": THREAD, "turnId": "next"})
        with self.assertRaises(ValueError):
            self.adapter.control("stop", latest["controls"]["stop"], latest["generation"])
        self.assertEqual(self.methods().count("turn/interrupt"), 1)

    def test_a_snapshot_offers_stop_alone_and_does_not_read_the_queue(self):
        self.adapter.allow_controls = True
        self.socket.queue = [{"id": "queued-1", "input": [{"type": "text", "text": "Sample queued message"}]}]
        for status, turn, active in (("active", "inProgress", True), ("active", "completed", True),
                                     ("idle", "completed", False)):
            with self.subTest(status=status, turn=turn):
                self.socket.status, self.socket.turns = status, [{"id": "turn-1", "status": turn}]
                if turn == "completed":  # Only a live event says that the turn of the last look has ended.
                    self.socket.next_read_events = [ended({"id": "turn-1", "status": "completed"})]
                snapshot = self.adapter.snapshot()
                self.assertEqual(set(snapshot["controls"]), {"active", "stop"})
                self.assertIs(snapshot["controls"]["active"], active)
                self.assertEqual(snapshot["controls"]["stop"] is not None, turn == "inProgress")
                self.assertNotIn("Sample queued message", json.dumps(snapshot))
        self.assertNotIn("thread/queue/list", self.methods())

    def test_every_control_but_a_plain_stop_is_refused_without_a_call(self):
        self.adapter.allow_controls = True
        self.socket.turns = [{"id": "turn-1", "status": "inProgress"}]
        snapshot = self.adapter.snapshot()
        value, generation = snapshot["controls"]["stop"], snapshot["generation"]
        self.socket.writes.clear()
        for action, message in (("edit", "Sample"), ("delete", None), ("run", None), ("steer", "Sample"),
                                ("stop", "Sample")):
            with self.subTest(action), self.assertRaises(ValueError):
                self.adapter.control(action, value, generation, message)
        self.assertEqual(self.socket.writes, [])
        # The refusals did not use up the offer.
        self.adapter.control("stop", value, generation)
        self.assertEqual(self.methods().count("turn/interrupt"), 1)

    def test_mismatched_server_thread_refuses_input_and_disconnects(self):
        generation = self.adapter.snapshot()["generation"]
        self.socket.return_thread = "other"
        with self.assertRaises(ValueError):
            self.adapter.send("message", generation)
        self.assertTrue(self.socket.closed)
        self.assertNotIn("thread/queue/add", self.methods())

    def test_default_disables_all_mutations(self):
        adapter = CodexAdapter(MOCK_SOCKET, THREAD)
        self.addCleanup(adapter.close)
        with self.assertRaises(ValueError):
            adapter.send("message", "irrelevant")
        with self.assertRaises(DecisionRefused):
            adapter.decide("id", "accept")
        self.assertEqual(self.socket.writes, [])

    def test_approval_shows_controls_and_refuses_oversize_fields(self):
        self.socket.next_read_events = [
            started(), approval_event(command="probe\nDirectory: decoy \u202e text", cwd="/test\tpath"),
        ]
        parts = self.adapter.snapshot()["pending"][0]["parts"]
        self.assertEqual([part["text"] for part in parts], [
            "probe[LF]Directory: decoy [U+202E] text", "/test[TAB]path",
        ])
        self.socket.next_read_events = [dict(approval_event(command="x" * 2049), id=17)]
        self.assertEqual(self.adapter.snapshot()["pending"][0]["parts"], parts)
        self.assertEqual(len(self.adapter.snapshot()["pending"]), 1)

    def test_approval_requires_exact_thread_and_supported_preview(self):
        self.socket.next_read_events = [
            started(), approval_event("other"), approval_event(turnId="old-turn"),
            approval_event(networkApprovalContext={"host": "other"}), approval_event(),
        ]
        pending = self.adapter.snapshot()["pending"]
        self.assertEqual(len(pending), 1)
        self.assertNotEqual(pending[0]["id"], "provider-approval")
        self.assertEqual([part["text"] for part in pending[0]["parts"]], ["true", "/test"])
        with self.assertRaises(ValueError):
            self.adapter.decide(pending[0]["id"], "acceptForSession")
        self.adapter.decide(pending[0]["id"], "decline")
        self.assertEqual(self.socket.writes[-1], {"id": "provider-approval", "result": {"decision": "decline"}})
        with self.assertRaises(DecisionRefused) as refused:
            self.adapter.decide(pending[0]["id"], "accept")
        self.assertEqual(refused.exception.word, "closed")
        self.socket.next_read_events = [approval_event()]
        self.assertEqual(self.adapter.snapshot()["pending"], [])

    def test_terminal_resolution_invalidates_browser_decision(self):
        self.socket.next_read_events = [started(), approval_event()]
        approval_id = self.adapter.snapshot()["pending"][0]["id"]
        self.socket.next_read_events = [{
            "method": "serverRequest/resolved",
            "params": {"threadId": THREAD, "requestId": "provider-approval"},
        }]
        with self.assertRaises(DecisionRefused) as refused:
            self.adapter.decide(approval_id, "accept")
        self.assertEqual(refused.exception.word, "closed")
        self.assertFalse(any("result" in message for message in self.socket.writes))
        line, = self.adapter.snapshot()["answered"]
        self.assertEqual((line["id"], line["word"]), (approval_id, "terminal"))
        self.assertNotIn("by", line)

    def test_file_approval_waits_for_complete_provider_preview(self):
        file_approval = {
            "id": "files-1", "method": "item/fileChange/requestApproval",
            "params": {"threadId": THREAD, "itemId": "file-1", "turnId": "turn-1"},
        }
        self.socket.next_read_events = [started(), file_approval]
        self.assertEqual(self.adapter.snapshot()["pending"], [])
        self.socket.next_read_events = [{
            "method": "item/started",
            "params": {"threadId": THREAD, "turnId": "turn-1", "item": {"id": "file-1", "type": "fileChange", "changes": [
                {"path": "/test/file", "diff": "+test", "kind": {"type": "add"}},
            ]}},
        }, file_approval]
        pending = self.adapter.snapshot()["pending"]
        self.assertIn('"diff": "+test"', pending[0]["parts"][0]["text"])
        row = next(row for row in self.adapter.snapshot()["events"] if row["id"] == "file-1")
        self.assertFalse({"changes", "diff_unavailable"} & row.keys())

    def test_a_finished_file_change_carries_its_counts(self):
        def change(diff, kind="update", path="/work/a.py"):
            return {"path": path, "diff": diff, "kind": {"type": kind}}

        def counts(*rows):
            return {"changes": [{"path": path, "added": added, "removed": removed} for path, added, removed in rows]}

        unknown = {"diff_unavailable": True}
        patch_text = "--- a\n+++ b\n@@ -1,2 +1,3 @@\n same\n-old\n+new\n+more\n"
        update = change(patch_text)
        cases = (
            ("an update", "completed", [update], counts(("/work/a.py", 2, 1))),
            ("a moved file", "completed", [change(patch_text + "\n\nMoved to: /work/b.py")], counts(("/work/a.py", 2, 1))),
            ("a new file", "completed", [change("one\n+two\n", "add")], counts(("/work/a.py", 2, 0))),
            ("a new file with a hunk", "completed", [change("--- /dev/null\n+++ b\n@@ -0,0 +1 @@\n+one\n", "add")],
             counts(("/work/a.py", 1, 0))),
            ("a deleted file", "completed", [change("one\n-two\nthree", "delete")], counts(("/work/a.py", 0, 3))),
            ("a deleted file with a hunk", "completed", [change("--- a\n+++ /dev/null\n@@ -1 +0,0 @@\n-one\n", "delete")],
             counts(("/work/a.py", 0, 1))),
            ("two files", "completed", [update, change("one", "add", "/work/b.py")],
             counts(("/work/a.py", 2, 1), ("/work/b.py", 1, 0))),
            ("an update with no hunk", "completed", [change("+one")], unknown),
            ("one file of two with no count", "completed", [update, change("+one")], unknown),
            ("no list", "completed", None, unknown),
            ("a declined item", "declined", [update], {}),
            ("a failed item", "failed", [update], {}),
            ("an item in work", "inProgress", [update], {}),
            ("20 files", "completed", [update] * 20, counts(*[("/work/a.py", 2, 1)] * 20)),
            ("21 files", "completed", [update] * 21, unknown),
            ("a path of 513 characters", "completed", [change(patch_text, path="p" * 513)], unknown),
            ("a count of 100,001", "completed", [change("\n" * 100_001, "add")], unknown),
        )
        self.socket.next_read_events = [
            completed({"id": name, "type": "fileChange", "status": status, "changes": changes})
            for name, status, changes, _ in cases]
        rows = {row["id"]: row for row in self.adapter.snapshot()["events"]}
        for name, _, _, expected in cases:
            with self.subTest(case=name):
                self.assertEqual({key: rows[name][key] for key in ("changes", "diff_unavailable") if key in rows[name]},
                                 expected)

    def test_stale_draft_and_old_turn_are_refused_after_refresh(self):
        generation = self.adapter.snapshot()["generation"]
        self.adapter.close()
        self.socket.next_read_events = [started(), approval_event(), started("turn-2"), approval_event()]
        view = self.adapter.snapshot()
        self.assertNotEqual(view["generation"], generation)
        self.assertEqual(view["pending"], [])
        with self.assertRaises(ValueError):
            self.adapter.send("stale", generation)
        self.assertFalse({"turn/steer", "turn/start", "thread/queue/add"} & set(self.methods()))


if __name__ == "__main__":
    unittest.main()
