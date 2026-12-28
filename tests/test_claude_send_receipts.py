"""One prompt entry, one send.

Claude Code writes the entry of a message that a running turn took in twice, each time with the ID that the message
had in its queue, and a message that only waits in that queue is not read until the turn ends. So one send says what
its gate saw, one entry never proves two sends, and an enqueue that dies with the session comes back to the page as a
message that nobody read. The pane, the transcript and every text here are invented."""

import contextlib
import io
import json
import os
import secrets
import socket
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

try:
    from . import test_claude_terminal
except ImportError:  # `discover -s tests` loads each file as a top-level module.
    import test_claude_terminal

from parlor_room.claude_terminal import ClaudeHandler
from parlor_room.transcript import TranscriptAdapter, claude_receipt_text, claude_waiting_text, process_start


TEXT = "Check the tide again"
# The ID that Claude Code gives a message in its queue, and keeps when the turn takes it in.
QUEUE_ID = "9a67e2eb-2d74-46a3-bb5d-6e6f515c12e5"
# The IDs that the page gives two messages of the same text.
FIRST, SECOND = "a" * 32, "b" * 32


@unittest.skipIf(os.geteuid() == 0, "the owner gate must run without root")
class Case(unittest.TestCase):
    """One Claude gate over the synthetic pane, and the page's adapter in front of it."""

    def setUp(self):
        # The records of the gate go to standard error.
        self.log = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.fresh()

    def fresh(self):
        self.case = test_claude_terminal.ClaudeGateTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.terminal, self.gate, self.root = self.case.terminal, self.case.gate, self.case.root
        self.transcript = self.case.transcript
        self.uid = os.geteuid()
        pid = os.getpid()
        self.adapter = TranscriptAdapter(self.transcript, "synthetic", provider="claude", input_uid=self.uid,
                                         owner_process={"pid": pid, "start_ticks": process_start(pid)},
                                         owner_uid=self.uid)
        self.adapter.exchange = self.answer

    def answer(self, request, *, timeout=5):
        """What the gate answers, through its own handler: the server reads the very reply that the page gets. The
        request goes in on one end of the pair, and the handler answers on the other."""
        console, owner = socket.socketpair()
        with console, owner:
            console.settimeout(timeout)
            owner.settimeout(timeout)
            console.sendall(json.dumps({"id": secrets.token_hex(16), **request}).encode() + b"\n")
            ClaudeHandler(owner, ("fixture", self.uid), SimpleNamespace(gate=self.gate))
            return json.loads(console.makefile("rb").readline())

    def identity(self):
        info = self.transcript.stat()
        return f"{info.st_dev}:{info.st_ino}"

    def write(self, row, path=None):
        """One row of the transcript as Claude Code writes it: with the time of now."""
        row = {**row, "timestamp": datetime.now(timezone.utc).isoformat()}
        with (path or self.transcript).open("a", encoding="utf-8") as out:
            out.write(json.dumps(row) + "\n")

    def queued(self, text, uuid=None):
        """The row that Claude Code writes at Enter while a turn runs: the text waits in its queue."""
        self.write({"type": "queue-operation", "operation": "enqueue", "content": text,
                    **({"uuid": uuid} if uuid is not None else {})})

    def taken_in(self, text, uuid=QUEUE_ID):
        """The entry of a message that the running turn took in: written again when the turn reads its queue."""
        return {"type": "attachment", "attachment": {"type": "queued_command", "prompt": text,
                                                     "commandMode": "prompt", "source_uuid": uuid}}

    def turn(self):
        """A turn at work: what the gate pastes waits in the queue of Claude Code, and no prompt row comes yet."""
        self.terminal.status_line = "Working"
        self.terminal.record = self.queued

    def ended(self):
        """The session is gone: no poll can read anything more of the transcript."""
        return patch.object(self.adapter, "owner_current", return_value=False)


class WhatAQueueRowSays(unittest.TestCase):
    """`matches_receipt` asks `claude_receipt_text` whether a row proves the text of a send, and the pass of the gate
    asks the same of every row it scans. Only the row at Enter is text that waits in the queue: the row that gives
    the text back is the opposite of a send, and the row that empties the queue holds no text of its own."""

    def test_only_the_row_at_enter_holds_text_that_waits(self):
        """The reading itself: `claude_waiting_text` reads the queue and no other row. The row that gives the text
        back holds the same text, so without the check of the operation it would read as a send."""
        for name, row, reads in (("the row at Enter", {"type": "queue-operation", "operation": "enqueue",
                                                       "content": TEXT}, TEXT),
                                 ("the row that gives the text back", {"type": "queue-operation", "operation": "remove",
                                                                       "content": TEXT}, None),
                                 ("the row that empties the queue", {"type": "queue-operation", "operation": "popAll"},
                              None),
                                 ("a prompt of the conversation", {"type": "user", "message": {"role": "user",
                                                                                             "content": TEXT}}, None)):
            with self.subTest(name):
                self.assertEqual(claude_waiting_text(row), reads)

    def test_only_the_row_at_enter_proves_a_send(self):
        for name, row, reads in (
                ("the row at Enter", {"type": "queue-operation", "operation": "enqueue", "content": TEXT}, True),
                ("the row that gives the text back", {"type": "queue-operation", "operation": "remove",
                                                      "content": TEXT}, False),
                ("the row that empties the queue", {"type": "queue-operation", "operation": "popAll"}, False),
                ("a prompt of the conversation", {"type": "user", "message": {"role": "user",
                                                                             "content": TEXT}}, True),
                ("a note of the session", {"type": "system", "subtype": "compact_boundary"}, False)):
            with self.subTest(name):
                self.assertEqual(claude_receipt_text(row), TEXT if reads else None)


class WhatTheGateSaw(Case):
    """One send says what its gate saw: a prompt, or text that only waits in the queue."""

    def test_the_answer_names_what_the_gate_saw(self):
        for name, saw in (("an idle prompt", "prompt"), ("a turn at work", "enqueue")):
            with self.subTest(name):
                self.fresh()
                if saw == "enqueue":
                    self.turn()
                answer = self.answer({"type": "send", "text": TEXT, "transcript": self.identity(),
                                      "owner_generation": self.gate.generation})
                self.assertEqual(answer["accepted"], True)
                self.assertEqual(answer.get("queued", False), saw == "enqueue")


class OneEntryOneSend(Case):
    """One prompt entry never confirms two sends, also when the two copies of it come in two polls."""

    def test_one_entry_never_proves_a_second_send(self):
        for name, copies, polls in (("both copies in one poll", 2, 1), ("one copy in each of two polls", 1, 2)):
            with self.subTest(name):
                self.fresh()
                self.turn()
                shown = self.adapter.snapshot()
                self.assertEqual(self.adapter.send(TEXT, shown["generation"], FIRST), "confirmed")
                self.assertEqual(self.adapter.send(TEXT, shown["generation"], SECOND), "confirmed")
                self.assertNotIn("sent_as", self.adapter.snapshot())
                # The turn takes the message in, and writes its entry with the ID that it had in the queue.
                for poll in range(polls):
                    for _ in range(copies):
                        self.write(self.taken_in(TEXT))
                    self.adapter.snapshot()
                self.assertEqual(list(self.adapter.snapshot()["sent_as"].values()), [FIRST])


class WhatTheSessionEndsWith(Case):
    """An enqueue that dies with the session is withdrawn; a prompt that the transcript shows stays confirmed."""

    def test_only_an_enqueue_that_nobody_read_is_taken_back(self):
        for name, saw, polled, taken in (("the queue, before the first poll", "enqueue", False, True),
                                         ("the queue, after one poll read it", "enqueue", True, True),
                                         ("a prompt, before the first poll", "prompt", False, False)):
            with self.subTest(name):
                self.fresh()
                if saw == "enqueue":
                    self.turn()
                shown = self.adapter.snapshot()
                self.assertEqual(self.adapter.send(TEXT, shown["generation"], FIRST), "confirmed")
                if polled:
                    self.adapter.snapshot()
                with self.ended():
                    ended = self.adapter.snapshot()
                self.assertEqual(ended.get("taken_back", []), [FIRST] if taken else [])
                self.assertNotIn("sent_as", ended)

    def test_a_prompt_that_the_transcript_shows_stays_confirmed(self):
        """The entry of a prompt is the message of the page: a session that ends after it stays confirmed."""
        shown = self.adapter.snapshot()
        self.assertEqual(self.adapter.send(TEXT, shown["generation"], FIRST), "confirmed")
        self.assertEqual(list(self.adapter.snapshot()["sent_as"].values()), [FIRST])
        with self.ended():
            ended = self.adapter.snapshot()
        self.assertNotIn("taken_back", ended)
        self.assertEqual(list(ended["sent_as"].values()), [FIRST])

    def test_an_enqueue_of_a_conversation_that_ends_is_taken_back(self):
        """`/clear` gives the same process another conversation. What waited in the queue of the first is lost, and a
        row of the new one is no proof of it."""
        self.turn()
        shown = self.adapter.snapshot()
        self.assertEqual(self.adapter.send(TEXT, shown["generation"], FIRST), "confirmed")
        after = self.root / "after-clear.jsonl"
        after.write_text("")
        self.assertTrue(self.gate.follow(after))
        self.adapter.follow(after)
        cleared = self.adapter.snapshot()
        self.assertEqual(cleared["taken_back"], [FIRST])
        self.assertNotIn("sent_as", cleared)
        # The person types the same text again in the new conversation: no row of it proves the old message.
        self.write({"type": "user", "message": {"role": "user", "content": TEXT}, "uuid": "moss-0002-aaaa"}, after)
        shown = self.adapter.snapshot()
        self.assertEqual((shown["taken_back"], "sent_as" in shown), ([FIRST], False))


if __name__ == "__main__":
    unittest.main()
