"""Check thread isolation and approval correlation without a live agent."""

import base64
import hashlib
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from collections import deque
from pathlib import Path
from unittest.mock import patch

from parlor_room.codex_adapter import (CodexAdapter, FrameTooLarge, MAX_FRAME, TOO_LARGE_ID, TOO_LARGE_TEXT,
                                       UnixWebSocket, WEBSOCKET_GUID)
from parlor_room.masking import MASKED


THREAD = "known-thread"
MOCK_SOCKET = Path("fixture.sock").resolve()


class ScriptedWebSocket:
    def __init__(self, _path):
        self.responses = deque()
        self.writes = []
        self.next_read_events = []
        self.status = "active"
        self.return_thread = THREAD
        self.settings = {}  # more keys of the thread in `thread/read`, such as its model
        self.history = []
        self.turns = []
        self.queue = []
        self.outcomes = {}  # method: "refused", "lost" or a result of its own
        self.closed = False
        self.opaque = False  # The cursors are no counts, and any other cursor is refused.
        self.defers = False  # The server knows `deferImages`; an older one ignores it.

    def send(self, message):
        self.writes.append(message)
        method = message.get("method")
        outcome = self.outcomes.get(method)
        if outcome == "lost":
            return
        if outcome == "refused":
            self.responses.append({"id": message["id"], "error": {"code": -32600, "message": "refused"}})
            return
        if outcome is not None:
            response = outcome
        elif method == "thread/read":
            self.responses.extend(self.next_read_events)
            self.next_read_events.clear()
            response = {"thread": {"id": self.return_thread, "status": {"type": self.status}, **self.settings}}
        elif method in {"thread/items/list", "thread/turns/list"}:
            source = self.history if method == "thread/items/list" else self.turns
            mark = "at-" if self.opaque else ""
            cursor = message["params"].get("cursor", f"{mark}0")
            if not cursor.startswith(mark):
                self.responses.append({"id": message["id"], "error": {"code": -32602, "message": "invalid cursor"}})
                return
            start = int(cursor.removeprefix(mark))
            end = start + message["params"]["limit"]
            rows = source[start:end]
            if self.defers and message["params"].get("deferImages"):
                rows = [{**row, "item": {key: value for key, value in row["item"].items() if key != "result"}}
                        for row in rows]
            response = {"data": rows, "nextCursor": f"{mark}{end}" if end < len(source) else None}
        elif method == "model/list":
            response = {"data": []}
        elif method == "thread/queue/list":
            response = {"data": self.queue, "nextCursor": None}
        elif method == "thread/queue/update":
            item = next(row for row in self.queue if row["id"] == message["params"]["queuedSubmissionId"])
            item["input"] = message["params"]["input"]
            response = {"queuedSubmission": item}
        elif method == "thread/queue/delete":
            count = len(self.queue)
            self.queue = [row for row in self.queue if row["id"] != message["params"]["queuedSubmissionId"]]
            response = {"deleted": len(self.queue) != count}
        elif method == "turn/steer":
            response = {"turnId": message["params"]["expectedTurnId"]}
        elif method in {"initialize", "thread/queue/add", "turn/interrupt", "thread/queue/start"}:
            response = {}
        elif method in ("initialized", None):
            return
        else:
            raise AssertionError(f"Unexpected app-server call: {method}")
        reply = {"id": message["id"], "result": response}
        if method in {"thread/items/list", "thread/turns/list"} and len(
                json.dumps(reply, separators=(",", ":")).encode()) > MAX_FRAME:
            # As the real transport: one frame over the limit ends the connection.
            raise FrameTooLarge("App-server frame exceeded its limit")
        self.responses.append(reply)

    def receive(self, _deadline):
        if not self.responses:
            raise OSError("no response")
        return self.responses.popleft()

    def close(self):
        self.closed = True


def approval_event(thread_id=THREAD, **options):
    return {
        "id": "provider-approval", "method": "item/commandExecution/requestApproval",
        "params": {"threadId": thread_id, "itemId": "command-1", "turnId": "turn-1",
                   "command": "true", "cwd": "/test", **options},
    }


def started(turn_id="turn-1"):
    return {"method": "turn/started", "params": {"threadId": THREAD, "turn": {"id": turn_id}}}


class CodexAdapterTests(unittest.TestCase):
    def setUp(self):
        self.socket = ScriptedWebSocket("/unused")
        self.replace = patch("parlor_room.codex_adapter.UnixWebSocket", return_value=self.socket)
        self.replace.start()
        self.addCleanup(self.replace.stop)
        self.adapter = CodexAdapter(MOCK_SOCKET, THREAD, allow_send=True, allow_approvals=True)
        self.addCleanup(self.adapter.close)

    def methods(self):
        return [message.get("method") for message in self.socket.writes]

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

    def test_history_pages_to_two_hours_or_the_existing_floor(self):
        now = int(time.time())
        for interval, expected in [(60, 121), (600, 80)]:
            self.adapter.close()
            self.socket.turns = [{"id": str(i), "startedAt": now - i * interval} for i in range(200)]
            self.socket.history = [{"turnId": str(i), "item": {"id": str(i), "type": "agentMessage",
                                    "text": "reply"}} for i in range(200)]
            with patch("parlor_room.codex_adapter.time.time", return_value=now):
                events = self.adapter.snapshot()["events"]
            self.assertEqual([e["id"] for e in events], list(map(str, reversed(range(expected)))))

    def test_reconnect_replaces_history_and_generation(self):
        self.socket.history = [{"item": {"id": "old", "type": "agentMessage", "text": "old"}}]
        first = self.adapter.snapshot()
        self.socket.return_thread = "different"
        self.assertEqual(self.adapter.snapshot()["events"], [])
        self.socket.return_thread = THREAD
        self.socket.history = [{"item": {"id": "new", "type": "agentMessage", "text": "new"}}]
        current = self.adapter.snapshot()
        self.assertNotEqual(first["generation"], current["generation"])
        self.assertEqual([row["id"] for row in current["events"]], ["new"])

    def test_history_and_stream_are_ordered_and_bound_to_thread(self):
        self.socket.history = [
            {"item": {"id": "tool", "type": "commandExecution", "command": "true", "status": "failed"}},
            {"item": {"id": "user", "type": "userMessage", "content": [{"type": "text", "text": "hello"}]}},
        ]
        self.socket.next_read_events = [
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
        self.assertEqual(self.methods(), [
            "initialize", "initialized", "thread/read", "thread/items/list", "thread/turns/list",
        ])
        self.socket.history.insert(0, {"item": {"id": "live", "type": "agentMessage", "text": "hello"}})
        self.assertEqual(self.adapter.snapshot()["events"][-1]["text"], "hello back")

    def test_transcript_details_use_structured_provider_fields(self):
        output = "line\n" + "x" * 20_000 + "\nlast\x00 line"
        peer_message = "First\n" + "y" * 20_000 + "\nLast"
        self.socket.history = [{"item": item} for item in (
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
        items = [{"id": name, **item} for name, item, _, _ in cases]
        live = [{"method": "item/completed", "params": {"threadId": THREAD, "turnId": "turn-1", "item": item}}
                for item in items]
        for source, history, events in (("history", [{"item": item} for item in items], []), ("live", [], live)):
            self.adapter.close()
            self.socket.history, self.socket.next_read_events = history, events
            rows = {row["id"]: row for row in self.adapter.snapshot()["events"]}
            for name, _, text, summary in cases:
                with self.subTest(source=source, case=name):
                    self.assertEqual((rows[name]["text"], rows[name].get("summary")), (text, summary))

    def test_an_approval_prompt_shows_the_exact_command_with_a_token_shape(self):
        value = "gh" + "p_" + "x" * 40
        self.socket.next_read_events = [started(), approval_event(command=f"echo {value}")]
        self.assertEqual(self.adapter.snapshot()["pending"][0]["summary"],
                         f"Command: echo {value}\nDirectory: /test")

    def test_a_partial_token_row_of_the_history_stays_until_the_history_has_the_whole_step(self):
        value = "gh" + "p_" + "x" * 40
        partial = f"before {value[:12]}"
        item = {"id": "tool", "type": "commandExecution", "command": "example"}
        whole = {**item, "aggregatedOutput": f"before {value} after"}
        self.socket.history = [{"turnId": "turn-1", "item": {**item, "aggregatedOutput": partial}}]
        self.socket.next_read_events = [{"method": "item/completed", "params": {
            "threadId": THREAD, "turnId": "turn-1", "item": whole}}]
        self.assertEqual([row["text"] for row in self.adapter.snapshot()["events"]], [f"example\n{partial}"])
        self.socket.history = [{"turnId": "turn-1", "item": whole}]
        self.assertEqual([row["text"] for row in self.adapter.snapshot()["events"]],
                         [f"example\nbefore {MASKED} after"])

    def test_duration_uses_completed_turn_and_only_its_final_displayed_reply(self):
        now = int(time.time())
        self.socket.status = "idle"
        self.socket.turns = [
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
        self.socket.history = [{"turnId": turn["id"], "item": {
            "id": turn["id"], "type": "agentMessage", "text": "Reply",
            "startedAtMs": 1000, "completedAtMs": 2375,
        }} for turn in self.socket.turns]
        self.socket.history.insert(1, {"turnId": "complete", "item": {
            "id": "intermediate", "type": "agentMessage", "text": "Earlier reply"
        }})
        view = self.adapter.snapshot()
        self.assertEqual({row["id"]: row["duration_seconds"] for row in view["events"]
                          if "duration_seconds" in row}, {"complete": 8.625, "legacy": 4, "instant": 0})
        page = self.adapter.earlier_page(view["generation"], "complete")
        intermediate = next(row for row in page["events"] if row["id"] == "intermediate")
        self.assertNotIn("duration_seconds", intermediate)
        self.assertNotIn("_reply", intermediate)

    def test_live_completion_details_survive_incomplete_history(self):
        source = [
            {"id": "reply", "type": "agentMessage", "text": "Complete"},
            {"id": "tool", "type": "commandExecution", "command": "example"},
        ]
        self.socket.history = [{"turnId": "turn-1", "item": item} for item in source]
        self.socket.next_read_events = [
            {"method": "item/completed", "params": {"threadId": THREAD, "turnId": "turn-1", "item": item}}
            for item in (
                {**source[0], "startedAtMs": 1000, "completedAtMs": 1450},
                {**source[1], "aggregatedOutput": "Result"},
            )
        ] + [{"method": "turn/completed", "params": {"threadId": THREAD, "turn": {
            "id": "turn-1", "status": "completed", "startedAt": 1700000000,
            "completedAt": 1700000003, "durationMs": 3450,
        }}}]
        for _ in range(2):
            rows = {row["id"]: row for row in self.adapter.snapshot()["events"]}
            self.assertEqual(rows["reply"]["duration_seconds"], 3.45)
            self.assertEqual(rows["tool"]["text"], "example\nResult")

    def test_turn_completion_is_refreshed_without_a_live_completion_event(self):
        turn = {"id": "turn", "status": "inProgress", "startedAt": int(time.time())}
        self.socket.turns = [turn]
        self.socket.history = [
            {"turnId": "turn", "item": {"id": key, "type": "agentMessage", "text": key, "phase": phase}}
            for key, phase in (("reply", "final_answer"), ("notice", "commentary"))
        ]
        self.assertTrue(all("duration_seconds" not in row for row in self.adapter.snapshot()["events"]))
        turn.update(status="completed", completedAt=turn["startedAt"] + 1, durationMs=1234)
        self.socket.status = "idle"
        rows = {row["id"]: row for row in self.adapter.snapshot()["events"]}
        self.assertEqual(rows["reply"]["duration_seconds"], 1.234)
        self.assertNotIn("duration_seconds", rows["notice"])

    def test_snapshot_reads_start_time_for_only_the_active_turn(self):
        self.socket.turns = [{"id": "first", "status": "inProgress", "startedAt": 1700000000}]
        self.assertEqual(self.adapter.snapshot()["turn_started_at"], 1700000000)
        self.socket.turns = [{"id": "second", "status": "inProgress", "startedAt": 1700000045}]
        self.assertEqual(self.adapter.snapshot()["turn_started_at"], 1700000045)
        self.socket.turns[0]["startedAt"] = None
        self.assertNotIn("turn_started_at", self.adapter.snapshot())
        self.socket.status = "idle"
        self.socket.turns[0].update(status="completed", startedAt=1700000045)
        self.assertNotIn("turn_started_at", self.adapter.snapshot())

    def test_history_rows_use_native_turn_start_without_refetching_known_times(self):
        self.socket.status = "idle"
        self.socket.turns = [{"id": "finished", "status": "completed", "startedAt": 1700000000}]
        self.socket.history = [
            {"turnId": "finished", "item": {"id": "reply", "type": "agentMessage", "text": "Done"}},
            {"turnId": "missing", "item": {"id": "other", "type": "agentMessage", "text": "Older"}},
        ]
        snapshot = self.adapter.snapshot()
        self.assertEqual(snapshot["events"][-1]["timestamp"], 1700000000)
        self.assertEqual(snapshot["events"][-1]["time_source"], "turn_start")
        self.assertNotIn("timestamp", snapshot["events"][0])
        self.assertEqual(self.adapter.snapshot(), snapshot)
        self.assertEqual(self.methods().count("thread/turns/list"), 1)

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
        self.socket.history = [{"turnId": "turn-1", "item": {"id": key, "type": "commandExecution",
                                                              "status": "completed"}} for key in expected]
        self.socket.return_thread = "different"
        self.adapter.snapshot()
        self.socket.return_thread = THREAD
        with patch("parlor_room.codex_adapter.time.time", return_value=1700000900):
            events = self.adapter.snapshot()["events"]
        self.assertEqual({row["id"]: (row["timestamp"], row["time_source"]) for row in events},
                         {key: (stamp, "received") for key, stamp in expected.items()})

    def test_send_reaches_the_running_turn_and_uses_the_queue_only_after_a_clear_no(self):
        text = " first line\nsecond line "
        running = [{"id": "turn-1", "status": "inProgress"}]
        ended = [{"id": "turn-1", "status": "completed"}]
        steer, add = "turn/steer", "thread/queue/add"
        for name, status, turns, outcomes, calls, answer in (
                ("a turn runs", "active", running, {}, [steer], "turn"),
                ("idle", "idle", ended, {}, [add], "turn"),
                ("active, but no turn found", "active", ended, {}, [add], "queue"),
                ("the turn cannot be read", "active", running, {"thread/turns/list": "refused"}, [add], "queue"),
                ("the turn ended, a review or a compaction", "active", running, {steer: "refused"},
                 [steer, add], "queue"),
                ("no answer to the steer", "active", running, {steer: "lost"}, [steer], None),
                ("another turn answers", "active", running, {steer: {"turnId": "turn-2"}}, [steer], None),
                ("an answer without a turn", "active", running, {steer: {}}, [steer], None),
                ("no answer to the queue", "idle", ended, {add: "lost"}, [add], None)):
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
                sent = [row for row in self.socket.writes if row.get("method") in (steer, add)]
                self.assertEqual([row["method"] for row in sent], calls)
                self.assertLessEqual(set(self.methods()), {"thread/read", "thread/turns/list", steer, add})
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
                ("the thread read is refused", True, "active", False, {"thread/read": "refused"}),
                ("no answer to the turn read", True, "active", False, {"thread/turns/list": "lost"})):
            with self.subTest(name):
                self.adapter.close()
                self.adapter.allow_send, self.socket.status, self.socket.outcomes = True, "active", {}
                generation = self.adapter.snapshot()["generation"]
                self.adapter.allow_send, self.socket.status, self.socket.outcomes = allowed, status, outcomes
                with self.assertRaises(ValueError):
                    self.adapter.send("Sample", "0" * 32 if old else generation)
                self.assertFalse({"turn/steer", "thread/queue/add"} & set(self.methods()))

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

    def test_steer_sends_the_draft_only_to_the_displayed_turn(self):
        self.adapter.allow_controls = True
        self.socket.turns = [{"id": "first", "status": "inProgress"}]
        snapshot = self.adapter.snapshot()
        self.socket.turns = [{"id": "next", "status": "inProgress"}]
        with self.assertRaisesRegex(ValueError, "no longer current"):
            self.adapter.control("steer", snapshot["controls"]["steer"], snapshot["generation"], "Draft")
        self.assertNotIn("turn/steer", self.methods())
        latest = self.adapter.snapshot()
        token, generation = latest["controls"]["steer"], latest["generation"]
        with self.assertRaises(ValueError):
            self.adapter.control("steer", token, generation, "/command")
        self.adapter.control("steer", token, generation, " Draft\nwith two lines ")
        request = self.socket.writes[-1]
        self.assertEqual(request["method"], "turn/steer")
        params = dict(request["params"])
        self.assertTrue(params.pop("clientUserMessageId"))
        self.assertEqual(params, {
            "threadId": THREAD, "expectedTurnId": "next",
            "input": [{"type": "text", "text": " Draft\nwith two lines ", "text_elements": []}],
        })
        with self.assertRaises(ValueError):
            self.adapter.control("steer", token, generation, "Duplicate")
        self.assertEqual(self.methods().count("turn/steer"), 1)
        self.assertNotIn("thread/queue/add", self.methods())
        self.assertNotIn("turn/start", self.methods())

    def test_run_is_bound_to_the_first_queued_message(self):
        self.adapter.allow_controls = True
        self.socket.status = "idle"
        self.socket.queue = [
            {"id": "first", "input": [{"type": "text", "text": "Message one"}]},
            {"id": "second", "input": [{"type": "text", "text": "Message two"}]},
        ]
        snapshot = self.adapter.snapshot()
        self.assertEqual(snapshot["controls"]["queued"], ["Message one", "Message two"])
        self.assertIsNone(snapshot["controls"]["stop"])
        self.socket.queue.reverse()
        with self.assertRaises(ValueError):
            self.adapter.control("run", snapshot["controls"]["run"], snapshot["generation"])
        self.assertNotIn("thread/queue/start", self.methods())
        latest = self.adapter.snapshot()
        self.adapter.control("run", latest["controls"]["run"], latest["generation"])
        self.assertEqual(self.socket.writes[-1]["params"], {"threadId": THREAD, "queuedSubmissionId": "second"})

    def test_edit_and_delete_affect_only_the_current_version_of_a_queued_message(self):
        self.adapter.allow_controls = True
        self.socket.queue = [
            {"id": "first", "input": [{"type": "text", "text": "One"}]},
            {"id": "second", "input": [{"type": "text", "text": "Two"}]},
        ]
        snapshot = self.adapter.snapshot()
        generation = snapshot["generation"]
        first, second = snapshot["controls"]["entries"]
        self.assertEqual((first["text"], second["text"]), ("One", "Two"))
        self.socket.queue[0]["input"][0]["text"] = "Changed elsewhere"
        with self.assertRaisesRegex(ValueError, "no longer current"):
            self.adapter.control("edit", first["token"], generation, "New")
        self.assertNotIn("thread/queue/update", self.methods())
        latest = self.adapter.snapshot()["controls"]["entries"]
        self.adapter.control("edit", latest[0]["token"], generation, "New\ntext")
        self.assertEqual(self.socket.writes[-1]["params"]["queuedSubmissionId"], "first")
        self.adapter.control("delete", latest[1]["token"], generation)
        self.assertEqual(self.socket.writes[-1]["params"], {"threadId": THREAD, "queuedSubmissionId": "second"})
        left = self.adapter.snapshot()["controls"]["entries"]
        self.assertEqual([item["text"] for item in left], ["New\ntext"])
        with self.assertRaises(ValueError):
            self.adapter.control("delete", second["token"], generation)
        self.assertEqual(self.methods().count("thread/queue/delete"), 1)

    def test_attachment_stays_out_of_text_editing(self):
        self.adapter.allow_controls = True
        self.socket.queue = [{"id": "attachment", "input": [{"type": "image"}]}]
        snapshot = self.adapter.snapshot()
        item = snapshot["controls"]["entries"][0]
        self.assertIsNone(item["text"])
        with self.assertRaisesRegex(ValueError, "plain text"):
            self.adapter.control("edit", item["token"], snapshot["generation"], "Replacement")
        self.assertNotIn("thread/queue/update", self.methods())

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
        with self.assertRaises(RuntimeError):
            adapter.decide("id", "accept")
        self.assertEqual(self.socket.writes, [])

    def test_approval_shows_controls_and_refuses_oversize_fields(self):
        self.socket.next_read_events = [
            started(), approval_event(command="probe\nDirectory: decoy \u202e text", cwd="/test\tpath"),
        ]
        summary = self.adapter.snapshot()["pending"][0]["summary"]
        self.assertEqual(summary.splitlines(), [
            "Command: probe[LF]Directory: decoy [U+202E] text", "Directory: /test[TAB]path",
        ])
        self.assertIsNone(self.adapter._approval_summary(
            "item/commandExecution/requestApproval", {"command": "x" * 2049, "cwd": "/test"}))

    def test_approval_requires_exact_thread_and_supported_preview(self):
        self.socket.next_read_events = [
            started(), approval_event("other"), approval_event(turnId="old-turn"),
            approval_event(networkApprovalContext={"host": "other"}), approval_event(),
        ]
        pending = self.adapter.snapshot()["pending"]
        self.assertEqual(len(pending), 1)
        self.assertNotEqual(pending[0]["id"], "provider-approval")
        self.assertEqual(pending[0]["summary"], "Command: true\nDirectory: /test")
        with self.assertRaises(ValueError):
            self.adapter.decide(pending[0]["id"], "acceptForSession")
        self.adapter.decide(pending[0]["id"], "decline")
        self.assertEqual(self.socket.writes[-1], {"id": "provider-approval", "result": {"decision": "decline"}})
        with self.assertRaises(RuntimeError):
            self.adapter.decide(pending[0]["id"], "accept")
        self.socket.next_read_events = [approval_event()]
        self.assertEqual(self.adapter.snapshot()["pending"], [])

    def test_terminal_resolution_invalidates_browser_decision(self):
        self.socket.next_read_events = [started(), approval_event()]
        approval_id = self.adapter.snapshot()["pending"][0]["id"]
        self.socket.next_read_events = [{
            "method": "serverRequest/resolved",
            "params": {"threadId": THREAD, "requestId": "provider-approval"},
        }]
        with self.assertRaises(RuntimeError):
            self.adapter.decide(approval_id, "accept")
        self.assertFalse(any("result" in message for message in self.socket.writes))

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
        self.assertIn('"diff": "+test"', pending[0]["summary"])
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
        items = [{"id": name, "type": "fileChange", "status": status, "changes": changes}
                 for name, status, changes, _ in cases]
        live = [{"method": "item/completed", "params": {"threadId": THREAD, "turnId": "turn-1", "item": item}}
                for item in items]
        for source, history, events in (("history", [{"turnId": "turn-2", "item": item} for item in items], []),
                                        ("live", [], live)):
            self.adapter.close()
            self.socket.history, self.socket.next_read_events = history, events
            rows = {row["id"]: row for row in self.adapter.snapshot()["events"]}
            for name, _, _, expected in cases:
                with self.subTest(source=source, case=name):
                    self.assertEqual({key: rows[name][key] for key in ("changes", "diff_unavailable") if key in rows[name]},
                                     expected)

    def test_the_counts_of_a_file_change_outlast_a_history_copy_that_lacks_them(self):
        whole = {"id": "file", "type": "fileChange", "status": "completed",
                 "changes": [{"path": "/work/a.py", "diff": "@@ -1 +1 @@\n-old\n+new", "kind": {"type": "update"}}]}
        no_status = {key: value for key, value in whole.items() if key != "status"}
        # The same words, but the text of the file comes with no hunk mark in its own field.
        no_count = {**whole, "changes": [{"path": "/work/a.py\n@@ -1 +1 @@\n-old\n+new", "kind": {"type": "update"}}]}
        known = [{"path": "/work/a.py", "added": 1, "removed": 1}]
        for name, copy, turn, expected in (
                ("no fields", no_status, "turn-1", (known, None)),
                ("no count", no_count, "turn-1", (known, None)),
                ("failed", {**whole, "status": "failed"}, "turn-1", (None, None)),
                ("another turn", no_status, "turn-2", (None, None))):
            with self.subTest(name):
                adapter = CodexAdapter(MOCK_SOCKET, THREAD)
                self.addCleanup(adapter.close)
                self.socket.history = [{"turnId": turn, "item": copy}]
                self.socket.next_read_events = [{"method": "item/completed", "params": {
                    "threadId": THREAD, "turnId": "turn-1", "item": whole}}]
                # The live copy is gone after the first look.
                for _ in range(2):
                    rows = adapter.snapshot()["events"]
                    self.assertEqual([row["id"] for row in rows], ["file"])
                    self.assertEqual(rows[0]["text"], "/work/a.py\n@@ -1 +1 @@\n-old\n+new")
                    self.assertEqual((rows[0].get("changes"), rows[0].get("diff_unavailable")), expected)

    def test_a_history_copy_gives_its_counts_to_a_live_copy_with_more_text(self):
        change = {"path": "/work/a.py", "diff": "one", "kind": {"type": "add"}}
        item = {"id": "file", "type": "fileChange", "status": "completed", "changes": [change]}
        self.socket.history = [{"turnId": "turn-1", "item": item}]
        self.socket.next_read_events = [{"method": "item/started", "params": {"threadId": THREAD, "turnId": "turn-1", "item": {
            **item, "status": "inProgress", "changes": [{**change, "diff": "one\ntwo"}]}}}]
        rows = self.adapter.snapshot()["events"]
        self.assertEqual([(row["text"], row["changes"]) for row in rows],
                         [("/work/a.py\none\ntwo", [{"path": "/work/a.py", "added": 1, "removed": 0}])])

    def test_stale_draft_and_old_turn_are_refused_after_refresh(self):
        generation = self.adapter.snapshot()["generation"]
        self.adapter.close()
        self.socket.next_read_events = [started(), approval_event(), started("turn-2"), approval_event()]
        view = self.adapter.snapshot()
        self.assertNotEqual(view["generation"], generation)
        self.assertEqual(view["pending"], [])
        with self.assertRaises(ValueError):
            self.adapter.send("stale", generation)
        self.assertNotIn("thread/queue/add", self.methods())


class FrameLimitTests(unittest.TestCase):
    """A history page over the frame limit: the same cursor with a smaller page on a new connection, then a short
    line for one item that is still too big. A failed history keeps a live thread live."""

    def setUp(self):
        self.history = []
        self.turns = []
        self.outcomes = {}
        self.fakes = []
        self.server = {}  # more attributes of each fake server

        def stand_in(path, owner_uid=None):
            fake = ScriptedWebSocket(path)
            vars(fake).update(self.server)
            fake.history, fake.turns, fake.outcomes = self.history, self.turns, self.outcomes
            self.fakes.append(fake)
            return fake

        self.replace = patch("parlor_room.codex_adapter.UnixWebSocket", side_effect=stand_in)
        self.replace.start()
        self.addCleanup(self.replace.stop)
        self.adapter = CodexAdapter(MOCK_SOCKET, THREAD, allow_send=True)
        self.addCleanup(self.adapter.close)

    def asks(self, method="thread/items/list"):
        """The (limit, cursor) of every ask of `method`, across all connections of the test."""
        return [(row["params"]["limit"], row["params"].get("cursor"))
                for fake in self.fakes for row in fake.writes if row.get("method") == method]

    def test_an_ordinary_page_asks_for_forty(self):
        self.history = [{"turnId": "turn-1", "item": {"id": "one", "type": "agentMessage", "text": "Hello"}}]
        view = self.adapter.snapshot()
        self.assertEqual((view["status"], view["send"]), ("Working", True))
        self.assertEqual(self.asks(), [(40, None)])
        self.assertEqual(len(self.fakes), 1)

    def test_three_large_pictures_read_one_at_a_time(self):
        # Each picture is made at run time: about 3 MB of text, and three of them are over the frame limit.
        big = "x" * 3_000_000
        self.history = [{"turnId": "turn-1", "item": {"id": key, "type": "imageGeneration", "result": big}}
                        for key in ("pic-1", "pic-2", "pic-3")]
        self.history.append({"turnId": "turn-1",
                             "item": {"id": "plain", "type": "agentMessage", "text": "Example"}})
        view = self.adapter.snapshot()
        self.assertEqual((view["status"], view["send"]), ("Working", True))
        self.assertEqual([row["id"] for row in view["events"]], ["plain", "pic-3", "pic-2", "pic-1"])
        asks = self.asks()
        self.assertEqual(asks[:3], [(40, None), (10, None), (1, None)],
                         "the same cursor with a smaller page, on a connection of its own each time")
        self.assertEqual(asks, [(40, None), (10, None), (1, None),
                                (40, "1"), (10, "1"), (1, "1"),
                                (40, "2")],
                         "each new cursor starts at 40 again; the last page holds one picture and the short "
                         "message, fits a frame, and ends the walk")
        # Five connections: the one for the status read, plus a new one after each of the four pages that were
        # over the limit and ended a connection; the last fitting page needs no new one.
        self.assertEqual(len(self.fakes), 5)

    def test_one_item_over_the_limit_shows_a_short_line_and_hides_nothing(self):
        huge = "x" * (MAX_FRAME + 1_000_000)
        self.history = [
            {"turnId": "turn-1", "item": {"id": "huge", "type": "imageGeneration", "result": huge}},
            {"turnId": "turn-1", "item": {"id": "after", "type": "agentMessage", "text": "Older line"}},
        ]
        view = self.adapter.snapshot()
        self.assertEqual((view["status"], view["send"]), ("Working", True))
        self.assertEqual([(row["id"], row["kind"], row["text"]) for row in view["events"]],
                         [("after", "message", "Older line"), (TOO_LARGE_ID, "notice", TOO_LARGE_TEXT)])
        # The second ask for one item is the one without its picture, which this older server ignores.
        self.assertEqual(self.asks(), [(40, None), (10, None), (1, None), (1, None), (40, "1")])
        self.assertEqual(len(self.fakes), 5)

    def test_an_item_over_the_limit_is_passed_whatever_the_cursors_are(self):
        def message(name):
            return {"turnId": "turn-1", "item": {"id": name, "type": "agentMessage", "text": name}}

        huge = {"turnId": "turn-1", "item": {"id": "huge", "type": "imageGeneration",
                                             "result": "x" * (MAX_FRAME + 1_000_000)}}
        line = (TOO_LARGE_ID, TOO_LARGE_TEXT)
        placed = ("huge", TOO_LARGE_TEXT)
        old, new = ("old", "old"), ("new", "new")
        middle, first = [message("new"), huge, message("old")], [huge, message("old")]
        # An older server with opaque cursors gives no way past the item: the walk ends with the line.
        for name, server, history, expected in (
                ("counts", {}, middle, [old, line, new]),
                ("counts, without pictures", {"defers": True}, middle, [old, placed, new]),
                ("opaque, without pictures", {"opaque": True, "defers": True}, middle, [old, placed, new]),
                ("opaque, the first item", {"opaque": True, "defers": True}, first, [old, placed]),
                ("opaque, an older server", {"opaque": True}, middle, [line, new]),
                ("opaque, an older server, the first item", {"opaque": True}, first, [line])):
            with self.subTest(name):
                self.adapter.close()
                self.server, self.history = server, history
                view = self.adapter.snapshot()
                self.assertEqual((view["status"], view["send"]), ("Working", True))
                self.assertEqual([(row["id"], row["text"]) for row in view["events"]], expected)

    def test_a_large_item_at_the_end_of_a_page_does_not_end_the_history(self):
        now = int(time.time())
        self.turns = [{"id": "turn-1", "status": "completed", "startedAt": now - 3 * 3600}]
        self.history = [{"turnId": "turn-1", "item": {"id": f"message-{n}", "type": "agentMessage", "text": "Example"}}
                        for n in range(82)]
        self.history.insert(79, {"turnId": "turn-1", "item": {"id": "huge", "type": "imageGeneration",
                                                              "result": "x" * (MAX_FRAME + 1_000_000)}})
        for name, server in (("the place is not known", {}), ("the place is known", {"defers": True})):
            with self.subTest(name):
                self.adapter.close()
                self.server = server
                view = self.adapter.snapshot()
                page = self.adapter.earlier_page(view["generation"], view["earlier"])
                rows = page["events"] + view["events"]
                self.assertEqual([row["id"] for row in rows if row["kind"] == "message"],
                                 [f"message-{n}" for n in reversed(range(82))])
                self.assertEqual([row["text"] for row in rows if row["kind"] == "notice"], [TOO_LARGE_TEXT])
                self.assertIsNone(page["earlier"])

    def test_a_frame_over_the_limit_closes_the_connection_it_poisoned(self):
        huge = "x" * (MAX_FRAME + 1_000_000)
        self.history = [{"turnId": "turn-1", "item": {"id": "huge", "type": "imageGeneration", "result": huge}},
                        {"turnId": "turn-1", "item": {"id": "after", "type": "agentMessage", "text": "Older line"}}]
        view = self.adapter.snapshot()
        self.assertEqual([(row["id"], row["kind"]) for row in view["events"]],
                         [("after", "message"), (TOO_LARGE_ID, "notice")])
        # The status read and each page over the limit ended on a connection that `_drop` then closes; the
        # connection that read the last fitting page is the one left open.
        self.assertEqual([fake.closed for fake in self.fakes], [True, True, True, True, False])

    def test_a_frame_limit_recovery_keeps_the_generation(self):
        huge = "x" * (MAX_FRAME + 1_000_000)
        self.history = [{"turnId": "turn-1", "item": {"id": "huge", "type": "imageGeneration", "result": huge}}]
        first = self.adapter.snapshot()
        self.assertEqual([(row["id"], row["kind"]) for row in first["events"]], [(TOO_LARGE_ID, "notice")])
        second = self.adapter.snapshot()
        self.assertEqual(second["generation"], first["generation"], "a recovery is not a new conversation")
        self.assertEqual([(row["id"], row["kind"]) for row in second["events"]], [(TOO_LARGE_ID, "notice")])

    def test_a_failed_history_keeps_the_thread_live(self):
        self.history = [{"turnId": "turn-1", "item": {"id": "one", "type": "agentMessage", "text": "Hello"}}]
        for name, outcome in (("no answer", "lost"), ("refused", "refused")):
            with self.subTest(name):
                self.adapter.close()
                self.fakes.clear()
                self.outcomes["thread/items/list"] = outcome
                view = self.adapter.snapshot()
                self.assertEqual(view["status"], "Working", "a failed history is not an unavailable thread")
                self.assertTrue(view["send"], "the message box stays")
                self.outcomes.clear()
                view = self.adapter.snapshot()
                self.assertEqual(view["status"], "Working")
                self.assertTrue(view["send"])
                self.assertEqual([row["id"] for row in view["events"]], ["one"])

    def test_a_failed_history_keeps_the_rows_and_the_draft(self):
        self.history = [{"turnId": "turn-1", "item": {"id": "one", "type": "agentMessage", "text": "Hello"}}]
        items, turns = "thread/items/list", "thread/turns/list"
        for status, method, outcome in (("idle", items, "lost"), ("idle", items, "refused"),
                                        ("active", items, "lost"), ("active", turns, "lost")):
            with self.subTest(status=status, method=method, outcome=outcome):
                self.adapter.close()
                self.outcomes.clear()
                self.server = {"status": status}
                first = self.adapter.snapshot()
                self.outcomes[method] = outcome
                for _ in range(2):
                    view = self.adapter.snapshot()
                    # The page can send only with a generation, and a new one makes the typed text an old draft.
                    self.assertEqual([view[key] for key in ("status", "send", "generation", "events")],
                                     [first[key] for key in ("status", "send", "generation", "events")])
                if status == "idle":
                    self.assertEqual(self.adapter.send("Sample", first["generation"]), "turn")
                    with self.assertRaises(RuntimeError):
                        self.adapter.earlier_page(first["generation"], "one")
                    self.assertEqual(self.adapter.snapshot()["generation"], first["generation"])

    def test_a_thread_that_is_gone_after_a_failed_history_is_unavailable(self):
        self.server = {"status": "idle"}
        self.adapter.snapshot()
        self.outcomes["thread/items/list"] = "lost"
        self.server = {"status": "notLoaded"}  # for the connection after the failed read
        view = self.adapter.snapshot()
        self.assertEqual((view["status"], view["send"]), ("Codex unavailable", False))

    def test_a_second_too_large_item_steps_a_numeric_cursor(self):
        huge = "x" * (MAX_FRAME + 1_000_000)
        self.history = [
            {"turnId": "turn-1", "item": {"id": "huge-1", "type": "imageGeneration", "result": huge}},
            {"turnId": "turn-1", "item": {"id": "huge-2", "type": "imageGeneration", "result": huge}},
            {"turnId": "turn-1", "item": {"id": "plain", "type": "agentMessage", "text": "Example"}},
        ]
        view = self.adapter.snapshot()
        # The first too-large item sits at the start cursor and steps it to "1"; the second sits at numeric
        # cursor "1", fails all three limits, and the walk steps it to "2" before the short message reads.
        self.assertEqual([row["id"] for row in view["events"]], ["plain", f"{TOO_LARGE_ID}-1", TOO_LARGE_ID])
        asks = self.asks()
        self.assertIn((1, "1"), asks)
        self.assertIn((40, "2"), asks)

    def test_earlier_page_does_not_add_a_notice_before_its_position(self):
        huge = "x" * (MAX_FRAME + 1_000_000)
        self.history = [
            {"turnId": "turn-1", "item": {"id": "big", "type": "imageGeneration", "result": huge}},
            {"turnId": "turn-1", "item": {"id": "target", "type": "agentMessage", "text": "Target"}},
        ]
        view = self.adapter.snapshot()
        # The too-large item is older than the position being read, so the walk has not reached it yet; the short
        # line belongs to the position read, not to the items before it.
        page = self.adapter.earlier_page(view["generation"], "target")
        self.assertEqual(page["events"], [])


class UnixWebSocketTests(unittest.TestCase):
    def test_wrong_local_owner_refuses_before_websocket_upgrade(self):
        with tempfile.TemporaryDirectory() as directory, socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
            path = str(Path(directory) / "provider.sock")
            server.bind(path)
            server.listen()
            with self.assertRaisesRegex(ConnectionError, "different user"):
                UnixWebSocket(path, owner_uid=os.geteuid() + 1)
            peer, _ = server.accept()
            with peer:
                self.assertEqual(peer.recv(1), b"")

    def test_upgrade_and_masked_client_message(self):
        with tempfile.TemporaryDirectory() as directory, socket.socket(socket.AF_UNIX) as listener:
            path = str(Path(directory) / "ws")
            listener.bind(path)
            listener.listen()
            messages = deque()
            failures = deque()

            def server():
                try:
                    with listener.accept()[0] as connection, connection.makefile("rb") as stream:
                        connection.settimeout(4)
                        key = b""
                        while (line := stream.readline()) not in (b"\r\n", b""):
                            if line.startswith(b"Sec-WebSocket-Key: "):
                                key = line.split(b":", 1)[1].strip()
                        accept = base64.b64encode(hashlib.sha1(key + WEBSOCKET_GUID).digest())
                        connection.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                                           b"Connection: Upgrade\r\nSec-WebSocket-Accept: " + accept + b"\r\n\r\n")
                        op, length = stream.read(2)
                        if op != 0x81 or not length & 0x80:
                            raise AssertionError("invalid client frame")
                        mask = stream.read(4)
                        data = stream.read(length & 127)
                        messages.append(json.loads(bytes(byte ^ mask[i % 4] for i, byte in enumerate(data))))
                        first, last = b'{"result":', b'{}}'
                        connection.sendall(bytes((0x01, len(first))) + first + bytes((0x80, len(last))) + last)
                except BaseException as exc:
                    failures.append(exc)

            worker = threading.Thread(target=server, daemon=True)
            worker.start()
            websocket = UnixWebSocket(path)
            try:
                websocket.send({"method": "initialize"})
                self.assertEqual(websocket.receive(time.monotonic() + 3), {"result": {}})
            finally:
                websocket.close()
                worker.join(4)
            self.assertFalse(failures)
            self.assertEqual(list(messages), [{"method": "initialize"}])

    def test_a_frame_over_the_limit_is_raised_as_frame_too_large(self):
        # The real transport, not a stand-in: a peer sends one final text frame whose declared length is over
        # MAX_FRAME. receive must stop at the length and raise FrameTooLarge, which is what tells `_call` to drop
        # the connection alone so `_pages` can ask the same cursor for a smaller page.
        with tempfile.TemporaryDirectory() as directory, socket.socket(socket.AF_UNIX) as listener:
            path = str(Path(directory) / "ws")
            listener.bind(path)
            listener.listen()
            failures = deque()

            def server():
                try:
                    with listener.accept()[0] as connection, connection.makefile("rb") as stream:
                        connection.settimeout(4)
                        key = b""
                        while (line := stream.readline()) not in (b"\r\n", b""):
                            if line.startswith(b"Sec-WebSocket-Key: "):
                                key = line.split(b":", 1)[1].strip()
                        accept = base64.b64encode(hashlib.sha1(key + WEBSOCKET_GUID).digest())
                        connection.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                                           b"Connection: Upgrade\r\nSec-WebSocket-Accept: " + accept + b"\r\n\r\n")
                        # A final text frame (0x81) with the 8-byte length code 127 and a length over the limit.
                        connection.sendall(bytes((0x81, 127)) + (MAX_FRAME + 1).to_bytes(8, "big"))
                except BaseException as exc:
                    failures.append(exc)

            worker = threading.Thread(target=server, daemon=True)
            worker.start()
            websocket = UnixWebSocket(path)
            try:
                with self.assertRaises(FrameTooLarge):
                    websocket.receive(time.monotonic() + 3)
            finally:
                websocket.close()
                worker.join(4)
            self.assertFalse(failures)


if __name__ == "__main__":
    unittest.main()
