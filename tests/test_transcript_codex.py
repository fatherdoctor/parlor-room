"""The rollout file of Codex through `TranscriptAdapter`: the tail and the earlier pages of an open file.

All rows are invented. The long files are sparse (a seek past the end): their size holds almost no disk blocks.
"""

import base64
import errno
import json
import os
import random
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

from parlor_room import transcript
from parlor_room.masking import MASKED
from parlor_room.sessions_parts import ADAPTERS, codex_session
from parlor_room.transcript import (
    MAX_EVENTS, MAX_HELD, MAX_HISTORY_SCAN, MAX_PICTURE_SCAN, MAX_TAIL, TRANSCRIPT_FORMATS, ReadBefore,
    TranscriptAdapter, Unsupported, cursor_place)


THREAD = str(UUID(int=7))
# It stands in every part of a record that the page must not show.
HIDDEN = "never shown"


def stamp(hours=1):
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()


def record(kind, payload, hours=1):
    return {"timestamp": stamp(hours), "type": kind, "payload": payload}


def meta(**changes):
    return record("session_meta", {"id": THREAD, "cli_version": "0.130.0", **changes})


def said(body, role="assistant", hours=1, **more):
    """The `response_item` copy of a message."""
    part = {"type": "input_text" if role == "user" else "output_text", "text": body}
    return record("response_item", {"type": "message", "role": role, "content": [part], **more}, hours)


def event(word, hours=1, **fields):
    return record("event_msg", {"type": word, **fields}, hours)


def item(item_type, /, hours=1, **fields):
    return event("item_completed", hours, thread_id=THREAD, turn_id="turn-1", item={"type": item_type, **fields})


def told(body, role="assistant", **fields):
    """The `item_completed` copy of a message."""
    kind, part = ("UserMessage", "text") if role == "user" else ("AgentMessage", "Text")
    return item(kind, content=[{"type": part, "text": body}], **{"id": f"item-{body}", **fields})


def call(kind, **fields):
    return record("response_item", {"type": kind, **fields})


def step(number, hours=1):
    return item("CommandExecution", hours, id=f"call-{number}", command=["run", f"{number:04}"], status="completed",
                exit_code=0)


def encode(row, size=None):
    """One line of the file. With a size, the record is that long: a field that the page does not show fills it."""
    if size is not None:
        row = {**row, "padding": ""}
        row["padding"] = "x" * (size - len(json.dumps(row)))
    return json.dumps(row).encode() + b"\n"


def texts(events):
    return [row["text"] for row in events]


class SparseFile:
    """In-memory sparse byte source when the host file size limit refuses a sparse file over 2 GiB."""

    def __init__(self, head, size, tail, ino):
        self.head = head
        self.tail_start = size - len(tail)
        self.tail = bytearray(tail)
        self.ino = ino
        self.pos = 0

    @property
    def size(self):
        return self.tail_start + len(self.tail)

    def info(self):
        return SimpleNamespace(st_dev=1, st_ino=self.ino, st_size=self.size)

    def append(self, data):
        self.tail.extend(data)

    def seek(self, offset, whence=os.SEEK_SET):
        if whence == os.SEEK_CUR:
            offset += self.pos
        elif whence == os.SEEK_END:
            offset += self.size
        if offset < 0:
            raise ValueError("negative seek")
        self.pos = offset
        return self.pos

    def read(self, count=-1):
        start = self.pos
        end = self.size if count is None or count < 0 else min(self.size, start + count)
        if start >= end:
            return b""
        self.pos = end
        parts = []
        if start < len(self.head):
            stop = min(end, len(self.head))
            parts.append(self.head[start:stop])
            start = stop
        if start < self.tail_start and start < end:
            stop = min(end, self.tail_start)
            parts.append(b"\x00" * (stop - start))
            start = stop
        if start < end:
            parts.append(bytes(self.tail[start - self.tail_start:end - self.tail_start]))
        return b"".join(parts)


class CodexTranscriptTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.files = 0

    def adapter(self, rows):
        """A new file with these records, or with these bytes, and the adapter that reads it."""
        self.files += 1
        path = self.folder / f"rollout-{self.files}.jsonl"
        path.write_bytes(rows if isinstance(rows, bytes) else b"".join(encode(row) for row in rows))
        return TranscriptAdapter(path, provider="codex")

    def append(self, adapter, added):
        with adapter.path.open("ab") as target:
            target.write(added if isinstance(added, bytes) else b"".join(encode(row) for row in added))

    def read(self, adapter, **more):
        """One look at the open file: the tail, or with `paging` a page that ends at the end of the file."""
        with adapter.path.open("rb") as source:
            info = os.fstat(source.fileno())
            return adapter.history(source, info, info.st_size, **more)

    def fresh_bytes(self):
        """The list that gets, for each read of a block, how many bytes came from the file and not from memory."""
        read, fresh = ReadBefore.read, []

        def counted(blocks, source, start, end):
            fresh.append(0 if (start, end) in blocks.blocks else end - start)
            return read(blocks, source, start, end)

        patcher = patch.object(ReadBefore, "read", counted)
        patcher.start()
        self.addCleanup(patcher.stop)
        return fresh

    def test_each_kind_of_record_shows_what_the_page_may_see(self):
        value = ("gh" + "p_") + "x" * 40
        moment = int(time.time()) - 3 * 3600
        other_thread = event("item_completed", thread_id=str(UUID(int=8)), turn_id="turn-9",
                             item={"type": "AgentMessage", "id": "item-far", "content": [{"type": "Text", "text": HIDDEN}]})
        timed = event("item_completed", thread_id=THREAD, turn_id="turn-1", completed_at_ms=moment * 1000,
                      item={"type": "AgentMessage", "id": "item-timed", "content": [{"type": "Text", "text": "Timed"}]})
        picture = {"type": "image", "image_url": "data:image/png;base64," + HIDDEN}
        diff = {"type": "update", "unified_diff": "@@ -1 +1,2 @@\n-old\n+new\n+more"}
        user, agent, tool, notice = ("message", "user"), ("message", "assistant"), ("tool", "system"), ("notice", "system")
        # (name, records, the rows: kind, role, and the whole text or parts of text and summary, fields by row).
        table = (
            ("both copies of a prompt and of a reply",
             [event("task_started", turn_id="turn-1"), said("Hello", "user"), told("Hello", "user"), said("Hi there"),
              told("Hi there", phase="final_answer"), event("task_complete", turn_id="turn-1", duration_ms=1500)],
             [(*user, "Hello"), (*agent, "Hi there")], {1: {"phase": "final_answer", "duration_seconds": 1.5}}),
            ("the copy of the event comes first", [told("First", phase="commentary"), said("First")],
             [(*agent, "First")], {0: {"phase": "commentary"}}),
            ("response items alone", [said("Old prompt", "user"), said("Old reply", phase="final_answer")],
             [(*user, "Old prompt"), (*agent, "Old reply")], {1: {"phase": "final_answer"}}),
            ("the same text twice in a turn",
             [said("yes", "user"), said("yes", "user"), told("yes", "user"), told("yes", "user")],
             [(*user, "yes"), (*user, "yes")], {}),
            ("IDs that are not the same",
             [said("Same words", id="item-a"), told("Same words", id="item-b"), said("Again", turn_id="turn-2"),
              told("Again")],
             [(*agent, "Same words"), (*agent, "Same words"), (*agent, "Again"), (*agent, "Again")], {}),
            ("one item ID or client ID and another text",
             [said("A draft", id="item-c"), told("The whole text", id="item-c"),
              said("typed", "user", client_id="client-1"), told("typed, as it was sent", "user", client_id="client-1")],
             [(*agent, "The whole text"), (*user, "typed, as it was sent")], {}),
            ("an item of another thread", [other_thread, said("Mine")], [(*agent, "Mine")], {}),
            ("the context of the model, reasoning and what a tool printed",
             [said(f"<environment_context>{HIDDEN}</environment_context>", "user"), said(HIDDEN, "developer"),
              call("reasoning", summary=[{"type": "summary_text", "text": HIDDEN}]), event("agent_reasoning", text=HIDDEN),
              event("token_count", info={"note": HIDDEN}), call("function_call_output", call_id="call-0", output=HIDDEN),
              record("world_state", {"note": HIDDEN}), item("Reasoning", id="item-r", summary_text=[HIDDEN]),
              said("Visible")],
             [(*agent, "Visible")], {}),
            ("a failed command with its older call",
             [call("function_call", name="shell", call_id="call-1", arguments=json.dumps({"command": ["echo", value]})),
              item("CommandExecution", id="call-1", command=["echo", value], aggregated_output=HIDDEN, status="failed",
                   exit_code=2)],
             [(*tool, ("echo", MASKED, "2"))], {0: {"failed": True, "call_id": "call-1"}}),
            ("a command that was declined", [item("CommandExecution", id="call-7", command="rm -r build", status="declined")],
             [(*tool, ("rm -r build",))], {0: {"failed": True}}),
            ("older calls alone",
             [call("function_call", name="exec_command", call_id="call-2", arguments=json.dumps({"cmd": "ls -la"})),
              call("function_call_output", call_id="call-2", output=HIDDEN),
              call("custom_tool_call", name="apply_patch", call_id="call-3", input=HIDDEN),
              call("function_call", name="view_image", call_id="call-4", arguments=json.dumps({"path": HIDDEN}))],
             [(*tool, ("ls -la",)), (*tool, ("apply_patch",)), (*notice, ())],
             {0: {"call_id": "call-2"}, 1: {"call_id": "call-3"}}),
            ("an MCP step",
             [item("McpToolCall", id="call-5", server="files", tool="read_file", arguments={"path": HIDDEN},
                   result={"content": [{"type": "text", "text": HIDDEN}]}, status="completed")],
             [(*tool, ("files", "read_file"))], {0: {"failed": None}}),
            ("a file step with counts",
             [item("FileChange", id="call-6", status="completed", changes={"src/a.py": diff})],
             [(*tool, ("src/a.py",))], {0: {"changes": [{"path": "src/a.py", "added": 2, "removed": 1}]}}),
            ("a file step without counts",
             [item("FileChange", id="call-8", status="completed", changes={"src/b.py": {"type": "add", "content": "one\n"}})],
             [(*tool, ("src/b.py",))], {0: {"changes": None, "diff_unavailable": None}}),
            ("pictures, a viewed image and saved extensions",
             [item("UserMessage", id="item-p", content=[{"type": "text", "text": "Look at this"}, picture,
                                                         {"type": "local_image", "path": f"/{HIDDEN}/a.png"}]),
              said("Look at this", "user", content=[{"type": "input_text", "text": "Look at this"},
                                                    {"type": "input_image", "image_url": picture["image_url"]}]),
              item("ImageView", id="call-9", path=f"/{HIDDEN}/b.png"),
              item("Extension", id="item-x", kind="image", saved_path=f"/{HIDDEN}/c.png"),
              item("Extension", id="item-y", kind="clock.sleep", durationMs=5)],
             [(*user, "Look at this"), (*notice, ()), (*notice, ()), (*notice, ())], {}),
            ("a compaction",
             [said("Before"), record("compacted", {"message": HIDDEN, "replacement_history": [said(HIDDEN)["payload"]]}),
              item("ContextCompaction", id="item-k"), said("After")],
             [(*agent, "Before"), (*notice, ()), (*agent, "After")], {}),
            ("the length of a turn belongs to its last answer",
             [event("task_started", turn_id="turn-1"), told("Question", "user"), told("Working", phase="commentary"),
              told("Done", phase="final_answer"), told("One more note", phase="commentary"),
              event("task_complete", turn_id="turn-1", duration_ms=1500)],
             [(*user, "Question"), (*agent, "Working"), (*agent, "Done"), (*agent, "One more note")],
             {2: {"duration_seconds": 1.5}, 3: {"duration_seconds": None, "phase": "commentary"}}),
            ("a length from the start and the end of the task",
             [event("task_started", turn_id="turn-1", started_at=moment), said("Question", "user"), said("Answer"),
              event("task_complete", turn_id="turn-1", completed_at=moment + 12)],
             [(*user, "Question"), (*agent, "Answer")], {1: {"duration_seconds": 12}}),
            ("a turn that was stopped", [said("Half an answer"), event("turn_aborted", reason="interrupted", duration_ms=2500)],
             [(*agent, "Half an answer")], {0: {"duration_seconds": 2.5}}),
            ("the time of the item", [timed], [(*agent, "Timed")], {0: {"timestamp": moment}}),
        )
        for name, records, shown, fields in table:
            with self.subTest(name):
                adapter = self.adapter([meta(), *records])
                events, _ = self.read(adapter)
                # A page of the same file gives the same rows as its tail.
                paged, _ = self.read(TranscriptAdapter(adapter.path, provider="codex"), paging=True)
                self.assertEqual(paged, events)
                self.assertEqual([(row["kind"], row["role"]) for row in events], [found[:2] for found in shown])
                for row, (_, _, wanted) in zip(events, shown):
                    if isinstance(wanted, str):
                        self.assertEqual(row["text"], wanted)
                    for part in () if isinstance(wanted, str) else wanted:
                        self.assertIn(part, row["text"] + "\n" + row.get("summary", ""))
                for index, expected in fields.items():
                    self.assertEqual({key: events[index].get(key) for key in expected}, expected)
                whole = json.dumps(events)
                self.assertNotIn(HIDDEN, whole)
                self.assertNotIn(value, whole)
        older = {"model": "model-one", "effort": "low", "approval_policy": "never", "sandbox_policy": {"type": "read-only"}}
        newer = {"model": "model-two", "effort": "high", "approval_policy": "on-request",
                 "sandbox_policy": {"type": "workspace-write"}, "permission_profile": {"type": "managed"}}
        adapter = self.adapter([meta(), record("turn_context", older), record("turn_context", newer), said("Hello")])
        self.read(adapter)
        self.assertEqual(adapter.context, {"model": "model-two", "effort": "high", "approval": "on-request",
                                           "permission_mode": "managed", "sandbox": "workspace-write"})

    def test_the_two_copies_of_a_message_show_once_when_reads_or_pages_part_them(self):
        copies = {"event": told("The answer", phase="final_answer", hours=3), "response": said("The answer", hours=3)}
        later = [said(f"Later {number}", hours=3) for number in range(2)]
        for first, second in (("event", "response"), ("response", "event")):
            for mode in ("appended", "paged", "continued"):
                with self.subTest(first=first, mode=mode), patch.object(transcript, "MAX_EVENTS", 3):
                    after = [] if mode == "appended" else [copies[second], *later]
                    adapter = self.adapter([meta(), copies[first], *after])
                    view = adapter.snapshot()
                    if mode == "appended":
                        # The second copy comes between two reads.
                        self.assertEqual(texts(view["events"]), ["The answer"])
                        self.append(adapter, [copies[second]])
                        events = adapter.snapshot()["events"]
                        self.assertEqual(events[0].get("phase"), "final_answer")
                    elif mode == "paged":
                        # The page ends between the copies.
                        self.assertEqual(len(view["events"]), 3)
                        events = adapter.earlier_page(view["generation"], view["earlier"])["events"] + view["events"]
                    else:
                        events = adapter.snapshot()["events"]
                    self.assertEqual(texts(events), ["The answer", *texts_of(after[1:])])

    def test_a_file_of_an_unknown_form_is_unsupported_and_the_verified_rows_stay(self):
        claude = {"type": "assistant", "timestamp": stamp(), "message": {"role": "assistant", "content": "Hello"}}
        for name, first in (("no session_meta", encode(said("Hello"))),
                            ("a version of another form", encode(meta(cli_version="next"))),
                            ("no version", encode(meta(cli_version=None))),
                            ("an ID that is no UUID", encode(meta(id="thread"))),
                            ("no time", encode({**meta(), "timestamp": None})),
                            ("a payload that is a text", encode({**meta(), "payload": THREAD})),
                            ("a transcript of Claude", encode(claude)),
                            ("no JSON", b"not json\n")):
            with self.subTest(name):
                found = self.read(self.adapter(first + encode(said("Hello"))))
                self.assertIsInstance(found, Unsupported)
                self.assertEqual(tuple(found), ([], None))
        # A record counts from its line end on, the first one too.
        adapter = self.adapter(encode(meta())[:-1])
        waiting = self.read(adapter)
        self.assertNotIsInstance(waiting, Unsupported)
        self.assertEqual(waiting, ([], None))
        whole = encode(said("Three"))
        self.append(adapter, b"\n" + encode(said("One", "user")) + encode(said("Two")) + whole[:20])
        first = self.read(adapter)
        self.assertEqual(texts(first[0]), ["One", "Two"])
        self.append(adapter, whole[20:])
        verified = self.read(adapter)
        self.assertEqual(texts(verified[0]), ["One", "Two", "Three"])
        # A record of another form: the answer is its own kind, and the rows of this file and thread stay.
        self.append(adapter, [{"timestamp": stamp(), "type": "response_item", "payload": "text"}, said("Four")])
        found = self.read(adapter)
        self.assertIsInstance(found, Unsupported)
        self.assertEqual(found.events, verified[0])
        self.assertEqual(tuple(self.read(TranscriptAdapter(adapter.path, provider="codex"))), ([], None))
        # The sessions still take Codex from its own adapter, and this format takes no input.
        self.assertNotIn("codex", TRANSCRIPT_FORMATS)
        self.assertIs(ADAPTERS["codex"], codex_session)
        with self.assertRaises(ValueError):
            TranscriptAdapter(adapter.path, "/no/socket", provider="codex", input_uid=1000)

    def test_a_view_with_few_messages_reads_back_to_five_and_keeps_room_for_them(self):
        def text_of(number, kind):
            return f"message {number:04}" if kind == "message" else f"run {number:04}"

        for rows, messages in ((41, 2), (45, 3), (51, 4), (48, 5)):
            with self.subTest(rows=rows, messages=messages):
                # The rows of the tail fill the megabyte of one pass. Before them: four times a message and 30 steps.
                size = MAX_HISTORY_SCAN // rows - 100
                tail = ["step"] * rows
                for number in range(messages):
                    tail[number * (rows // messages)] = "message"
                kinds = (["message"] + ["step"] * 30) * 4 + tail
                records = [said(text_of(number, kind), "user" if number % 2 else "assistant") if kind == "message"
                           else step(number) for number, kind in enumerate(kinds)]
                adapter = self.adapter(encode(meta()) + b"".join(encode(row, size) for row in records))
                view = adapter.snapshot()
                # The first view does not wait for the older messages.
                self.assertTrue(view["events"])
                self.assertLessEqual(sum(row["kind"] == "message" for row in view["events"]), messages)
                for _ in range(12):
                    again = adapter.snapshot()
                    if (again["events"], again["earlier"]) == (view["events"], view["earlier"]):
                        break
                    view = again
                shown = texts(view["events"])
                every = [text_of(number, kind) for number, kind in enumerate(kinds)]
                self.assertEqual([body for body in shown if body.startswith("message")],
                                 [body for body in every if body.startswith("message")][-5:])
                self.assertEqual(shown[-rows:], every[-rows:])
                self.assertEqual(shown, sorted(shown, key=lambda body: body[-4:]))
                self.assertLessEqual(len(shown), MAX_EVENTS)
                # The cursor goes on before the oldest row of the view.
                page = adapter.earlier_page(view["generation"], view["earlier"])
                self.assertTrue(page["events"])
                self.assertLess(max(body[-4:] for body in texts(page["events"])), min(body[-4:] for body in shown))

    def test_a_look_at_a_very_long_file_reads_one_megabyte(self):
        tail = [said(f"message {number}", "user" if number % 2 else "assistant") for number in range(6)]
        end = b"\n" + b"".join(encode(row) for row in tail)
        fresh = self.fresh_bytes()
        for size in (378 * 1000 * 1000, 2 * 1024 ** 3 + MAX_TAIL):
            with self.subTest(size=size):
                head = encode(meta())
                adapter = self.adapter(head)
                sparse = None
                try:
                    with adapter.path.open("r+b") as target:
                        target.seek(size - len(end))
                        target.write(end)
                except OSError as exc:
                    if exc.errno != errno.EFBIG:
                        raise
                    sparse = SparseFile(head, size, end, self.files)
                self.assertEqual(sparse.size if sparse else adapter.path.stat().st_size, size)
                taken, expected = {}, texts_of(tail)
                for name, added in (("cold", []), ("unchanged", []), ("appended", [said("one more")])):
                    if sparse is None:
                        self.append(adapter, added)
                    else:
                        sparse.append(b"".join(encode(row) for row in added))
                    expected = expected + texts_of(added)
                    fresh.clear()
                    events, earlier = (adapter.history(sparse, sparse.info(), sparse.size) if sparse
                                       else self.read(adapter))
                    taken[name] = sum(fresh)
                    self.assertLessEqual(taken[name], MAX_HISTORY_SCAN, name)
                    self.assertEqual(texts(events), expected, name)
                    self.assertIsNotNone(earlier, name)
                self.assertLess(taken["unchanged"], taken["cold"])
                self.assertLess(taken["appended"], taken["cold"])

    def test_pictures_and_a_record_that_is_too_large_take_no_row_and_no_page_loops(self):
        data = base64.b64encode(random.Random(1).randbytes(3_300_000)).decode()
        picture = encode(call("function_call_output", call_id="call-1", output="data:image/png;base64," + data))
        printed = encode(call("function_call_output", call_id="call-2", output="word " * 20_000))
        adapter = self.adapter(encode(meta()) + encode(said("before all", "user")))
        with adapter.path.open("ab") as target:
            for _ in range(15):
                target.write(picture)
            # More than one megabyte that shows nothing, then a record over the limit of one record.
            target.write(printed * 12 + encode(said("between")) + encode(said("too large " * 30_000))
                         + encode(said("newest")))
        fresh = self.fresh_bytes()
        view = adapter.snapshot()
        self.assertEqual(texts(view["events"]), ["between", "newest"])
        pages, cursor, places = [], view["earlier"], [adapter.path.stat().st_size]
        while cursor is not None:
            places.append(cursor_place(cursor)[0])
            self.assertLess(places[-1], places[-2], "The cursor did not go back")
            self.assertLess(len(pages), 20)
            fresh.clear()
            page = adapter.earlier_page(view["generation"], cursor)
            self.assertLessEqual(sum(fresh), MAX_PICTURE_SCAN + 2 * MAX_HISTORY_SCAN)
            self.assertLessEqual(adapter.before.held, MAX_HELD)
            pages.insert(0, texts(page["events"]))
            cursor = page["earlier"]
        # A scan with no row still gives the cursor of the next one.
        self.assertIn([], pages)
        self.assertEqual([body for page in pages for body in page], ["before all"])
        # The same way, a look at a time: the view goes back to the message, and its newer rows stay.
        again = TranscriptAdapter(adapter.path, provider="codex")
        for _ in range(5):
            view = again.snapshot()
        self.assertEqual(texts(view["events"]), ["before all", "between", "newest"])
        self.assertIsNone(view["earlier"])

    def test_reading_back_stops_at_rows_older_than_seven_days(self):
        old = [said(f"old {number}", hours=24 * 9) for number in range(3)]
        recent = [said("recent 0", "user", hours=5), said("recent 1", hours=5)]
        adapter = self.adapter([meta(), *old, *recent, *(step(number, hours=5) for number in range(85))])
        first = adapter.snapshot()
        self.assertEqual(len(first["events"]), MAX_EVENTS)
        page = adapter.earlier_page(first["generation"], first["earlier"])
        self.assertEqual(texts(page["events"])[:2], ["recent 0", "recent 1"])
        self.assertIsNone(page["earlier"])
        for _ in range(3):
            view = adapter.snapshot()
        self.assertEqual([body for body in texts(view["events"]) if not body.startswith("run")], ["recent 0", "recent 1"])
        self.assertEqual(texts(view["events"])[-MAX_EVENTS:], texts(first["events"]))
        self.assertIsNone(view["earlier"])


def texts_of(records):
    """The text of each `response_item` message among these records."""
    return [row["payload"]["content"][0]["text"] for row in records]


if __name__ == "__main__":
    unittest.main()
