"""An agent that has said nothing yet, and one after `/clear`: the page, the gate and the first message.

Claude Code makes the file of a conversation with its first message, and `/clear` starts another file in the same
process. The pane, the transcript and every text here are invented.
"""

import contextlib
import io
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room.messages import MessageError
from parlor_room.room import wake_owner
from parlor_room.terminal_gate import AgentEnded, DeliveryUnconfirmed
from parlor_room.transcript import NEW, TranscriptAdapter, process_start

try:
    from . import test_claude_terminal
except ImportError:  # `discover -s tests` loads each file as a top-level module.
    import test_claude_terminal


@unittest.skipIf(os.geteuid() == 0, "the owner gate must run without root")
class NewConversationCase(unittest.TestCase):
    """One Claude gate over the synthetic pane, and the page's adapter in front of it. There is no transcript."""

    def setUp(self):
        # The audit records go to standard error.
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.fresh()

    def fresh(self):
        self.case = test_claude_terminal.ClaudeGateTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.terminal, self.gate, self.root = self.case.terminal, self.case.gate, self.case.root
        self.transcript = self.case.transcript
        self.transcript.unlink()
        # The pause after the start of the gate is over.
        self.gate.last_escape -= 5
        self.gate.clear_wait = 0
        self.uid = os.geteuid()
        pid = os.getpid()
        self.process = {"pid": pid, "start_ticks": process_start(pid)}
        self.adapter = TranscriptAdapter(self.transcript, "synthetic", provider="claude", input_uid=self.uid,
                                         owner_process=dict(self.process), owner_uid=self.uid)
        self.adapter.exchange = self.exchange

    def exchange(self, request, *, timeout):
        """The gate's answers, as its handler gives them."""
        if request["type"] == "status":
            return self.gate.status()
        if request["type"] == "stop":
            return self.gate.stop(request, self.uid)
        try:
            return {"accepted": self.gate.send(request, self.uid)}
        except DeliveryUnconfirmed:
            return {"accepted": False, "reason": "unconfirmed"}
        except AgentEnded:
            return {"accepted": False, "reason": "ended"}

    def first_send(self, text, named=NEW):
        """One send at the gate itself: `confirmed`, `refused` (nothing was typed) or `unconfirmed`."""
        try:
            sent = self.gate.send({"type": "send", "text": text, "transcript": named,
                                   "owner_generation": self.gate.generation}, self.uid)
        except DeliveryUnconfirmed:
            return "unconfirmed"
        return "confirmed" if sent else "refused"

    def silent(self):
        """Enter writes no record from here on, as when the file comes late or never. The answer writes one."""
        write = self.terminal.record
        self.terminal.record = lambda text, uuid=None: None
        return write

    def texts(self, path=None):
        path = path or self.transcript
        if not path.exists():
            return []
        return [json.loads(line)["message"]["content"] for line in path.read_text().splitlines()]


class FirstMessageTests(NewConversationCase):
    def test_an_agent_with_no_message_shows_an_empty_conversation_and_takes_the_first(self):
        empty = self.adapter.snapshot()
        self.assertEqual(empty["events"], [])
        self.assertTrue(empty["send"])
        self.assertTrue(empty["generation"])
        self.assertEqual(self.gate.status()["turn"], None)
        self.assertEqual(self.adapter.send("Hello, Rivet", empty["generation"]), "confirmed")
        self.assertEqual((self.terminal.entered, self.texts()), (["Hello, Rivet"], ["Hello, Rivet"]))
        shown = self.adapter.snapshot()
        self.assertEqual([event["text"] for event in shown["events"]], ["Hello, Rivet"])
        # The file came, and the view is the same: a draft that the page holds is still good.
        self.assertEqual(shown["generation"], empty["generation"])
        self.assertEqual(self.adapter.send("And a second line, Rivet", empty["generation"]), "confirmed")
        self.assertEqual(self.texts(), ["Hello, Rivet", "And a second line, Rivet"])

    def test_the_entry_of_the_first_message_is_known_as_the_message_of_the_page(self):
        empty = self.adapter.snapshot()
        self.assertEqual(self.adapter.send("Hello, Rivet", empty["generation"], message_id="first"), "confirmed")
        shown = self.adapter.snapshot()
        self.assertEqual(list(shown["sent_as"].values()), ["first"])
        self.assertTrue(shown["events"][0]["id"].startswith(next(iter(shown["sent_as"]))))
        self.assertNotIn("taken_back", shown)

    def test_a_first_message_of_several_lines_is_one_entry_or_stays_with_the_page(self):
        text = "Hello, Rivet  \n\nAnd a line for Moss"
        empty = self.adapter.snapshot()
        self.assertEqual(self.adapter.send(text, empty["generation"], message_id="first"), "confirmed")
        self.assertEqual((self.terminal.entered, self.texts()), ([text], [text]))
        shown = self.adapter.snapshot()
        self.assertEqual(list(shown["sent_as"].values()), ["first"])
        self.assertEqual(len(shown["events"]), 1)
        # The program has no bracketed paste now: nothing is typed, and the page gets a sentence for the person.
        self.terminal.paste_flag = "0"
        with self.assertRaises(MessageError):
            self.adapter.send("Hello, Kite\nAnd a second line", shown["generation"], message_id="second")
        self.assertEqual((self.terminal.entered, self.texts()), ([text], [text]))
        self.assertNotIn("second", self.adapter.snapshot()["sent_as"].values())

    def test_the_file_that_the_first_message_makes(self):
        text = "Hello, Moss"

        def in_time(write, stack):
            self.terminal.record = write

        def late(write, stack):
            timer = threading.Timer(0.15, write, (text,))
            stack.callback(timer.join)
            self.terminal.record = lambda *_: timer.start()

        def never(write, stack):
            self.gate.send_seconds = 0.4

        def as_a_link(write, stack):
            elsewhere = Path(stack.enter_context(tempfile.TemporaryDirectory())) / "other.jsonl"

            def link(*_):
                # Its target holds the very row that the gate waits for.
                self.terminal.transcript = elsewhere
                write(text)
                self.terminal.transcript = self.transcript
                self.transcript.symlink_to(elsewhere)

            self.terminal.record = link

        def of_another_account(write, stack):
            real = os.fstat

            def foreign(descriptor):
                info = real(descriptor)
                if self.transcript.exists() and info.st_ino == self.transcript.stat().st_ino:
                    values = list(info)
                    values[4] += 1
                    return os.stat_result(values)
                return info

            self.terminal.record = write
            stack.enter_context(patch("parlor_room.terminal_gate.os.fstat", side_effect=foreign))

        def was_there(write, stack):
            # It came after the page's look, so the page has not shown its rows.
            write(text)

        for prepare, outcome, typed in ((in_time, "confirmed", True), (late, "confirmed", True),
                                        (never, "unconfirmed", True), (as_a_link, "unconfirmed", True),
                                        (of_another_account, "unconfirmed", True), (was_there, "refused", False)):
            with self.subTest(prepare.__name__), contextlib.ExitStack() as stack:
                self.fresh()
                prepare(self.silent(), stack)
                self.assertEqual(self.first_send(text), outcome)
                self.assertEqual(self.terminal.pasted, [text] if typed else [])

    def test_a_request_must_name_what_is_there(self):
        # A device and inode for no file, as a page would hold from a conversation of before.
        self.assertEqual(self.first_send("Hello, Kite", named="1:1"), "refused")
        self.assertEqual(self.first_send("Hello, Kite", named=None), "refused")
        self.assertEqual(self.terminal.pasted, [])

    def test_two_first_sends_at_once_type_one_text(self):
        second = []

        def at_once():
            try:
                second.append(self.first_send("Hello, Scout"))
            except OSError as error:
                second.append(type(error))

        self.terminal.before_paste = at_once
        self.assertEqual(self.first_send("Hello, Kite"), "confirmed")
        self.assertEqual(second, [BlockingIOError])
        self.assertEqual((self.terminal.pasted, self.texts()), (["Hello, Kite"], ["Hello, Kite"]))

    def test_a_first_message_with_no_file_yet_waits_for_its_own_row(self):
        write = self.silent()
        self.gate.send_seconds = 0.3
        empty = self.adapter.snapshot()
        self.assertEqual(self.adapter.send("Hello, Juniper", empty["generation"]), "pending")
        self.assertEqual(self.adapter.snapshot()["delivery"], "pending")
        # The file comes with another row first: that row is no receipt.
        write("typed in the terminal by Pebble")
        self.assertEqual(self.adapter.snapshot()["delivery"], "pending")
        write("Hello, Juniper")
        self.assertEqual(self.adapter.snapshot()["delivery"], "confirmed")

    def test_a_crash_between_the_paste_and_the_file_is_unconfirmed(self):
        self.silent()
        self.gate.send_seconds = 0.3
        empty = self.adapter.snapshot()
        self.assertEqual(self.adapter.send("Hello, Juniper", empty["generation"]), "pending")
        with patch("parlor_room.transcript.process_start", return_value=None), \
                patch.object(self.gate, "owner_current", return_value=False), \
                patch.object(self.gate, "rediscover", return_value=False):
            ended = self.adapter.snapshot()
        self.assertEqual((ended["delivery"], ended["send"], ended["generation"]), ("unconfirmed", False, None))
        self.assertFalse(self.transcript.exists())

    def test_another_process_in_the_session_is_taken_only_for_a_file_that_exists(self):
        pid, ticks = self.process["pid"], self.process["start_ticks"]

        def ended(written):
            """The registered process is gone, and another agent runs in the same tmux session."""
            self.fresh()
            if written:
                self.transcript.write_text("")
            self.gate.session_name = "claude-desk"
            self.gate.owner_ticks += 1
            self.adapter.owner_process["start_ticks"] += 1

        self.enterContext(patch("parlor_room.terminal_owner.pane_descendants", return_value=[(pid, ticks, 0)]))
        self.enterContext(patch("parlor_room.terminal_owner.process_command", return_value=("claude", ["claude"])))
        # The rule of before: the agent started again and goes on with its file.
        ended(written=True)
        self.assertTrue(self.adapter.snapshot()["send"])
        self.assertEqual(self.gate.owner_ticks, ticks)

        ended(written=False)
        shown = self.adapter.snapshot()
        self.assertEqual((shown["events"], shown["send"], shown["generation"]), ([], False, None))
        self.assertEqual(self.first_send("Hello, Rivet"), "refused")
        self.assertFalse(self.gate.rediscover())
        self.assertEqual((self.terminal.pasted, self.gate.owner_ticks), ([], ticks + 1))

        # The page's own process lives, but the gate is the one of another process.
        self.fresh()
        self.adapter.owner_process["start_ticks"] += 1
        with patch.object(self.adapter, "owner_current", return_value=True):
            shown = self.adapter.snapshot()
        self.assertEqual((shown["send"], shown["generation"]), (False, None))

    def test_what_a_missing_file_is_for_the_page(self):
        def gone(adapter):
            self.transcript.write_text("")
            adapter.snapshot()
            self.transcript.unlink()

        def no_process(adapter):
            adapter.owner_process = None

        def no_folder(adapter):
            adapter.follow(self.root / "absent" / "view.jsonl")

        def linked_folder(adapter):
            (self.root / "real").mkdir()
            (self.root / "alias").symlink_to(self.root / "real")
            adapter.follow(self.root / "alias" / "view.jsonl")

        def linked_file(adapter):
            self.transcript.symlink_to(self.root / "nowhere.jsonl")

        for change in (gone, no_process, no_folder, linked_folder, linked_file):
            with self.subTest(change.__name__):
                self.fresh()
                self.adapter.input_socket = None
                change(self.adapter)
                try:
                    shown = self.adapter.snapshot()
                except OSError:
                    continue  # The session shows "Provider unavailable".
                # Moved: nothing to read and nothing to send to.
                self.assertEqual((shown["events"], shown["send"], shown["generation"]), ([], False, None))


class AfterClearTests(NewConversationCase):
    def test_a_draft_a_receipt_and_a_stop_of_before_are_refused(self):
        turn = self.case.start_turn()
        self.silent()
        self.gate.send_seconds = 0.3
        shown = self.adapter.snapshot()
        self.assertEqual(self.adapter.send("Are you there, Juniper?", shown["generation"]), "pending")
        shown = self.adapter.snapshot()
        offered = shown["controls"]["stop"]
        old = {"transcript": self.case.identity(), "owner_generation": self.gate.generation}
        before = self.transcript.read_text()

        # `/clear`: the same process has another conversation, with no file yet. The helper tells the gate.
        after = self.root / "after-clear.jsonl"
        self.assertTrue(self.gate.follow(after, owner_process=self.process))
        del self.terminal.record
        self.terminal.transcript = after
        self.assertNotEqual(self.gate.generation, old["owner_generation"])
        self.assertFalse(self.gate.send({"type": "send", "text": "an old draft", **old}, self.uid))
        self.assertFalse(self.gate.stop({"type": "stop", "turn": turn, **old}, self.uid)["accepted"])
        # The page itself still shows the old conversation: what it sends names the old generation.
        with self.assertRaises(ValueError):
            self.adapter.send("an old draft", shown["generation"])

        # The registry tells the page's adapter.
        self.adapter.follow(after)
        with self.assertRaises(ValueError):
            self.adapter.send("an old draft", shown["generation"])
        with self.assertRaises(ValueError):
            self.adapter.control("stop", offered, shown["generation"])
        self.assertEqual((self.terminal.pasted, self.terminal.keys), (["Are you there, Juniper?"], []))
        cleared = self.adapter.snapshot()
        self.assertEqual((cleared["events"], cleared["delivery"], cleared["send"]), ([], "unconfirmed", True))
        self.assertNotIn(cleared["generation"], (None, shown["generation"]))
        self.assertNotIn("controls", cleared)

        # The text of before, written into the new conversation, is no receipt of the old send.
        self.terminal.record("Are you there, Juniper?")
        self.assertEqual(self.adapter.snapshot()["delivery"], "unconfirmed")
        self.assertEqual(self.adapter.send("Hello again, Pebble", cleared["generation"]), "confirmed")
        self.assertEqual(self.texts(after), ["Are you there, Juniper?", "Hello again, Pebble"])
        self.assertEqual(self.transcript.read_text(), before)

    def test_a_message_of_before_gets_no_row_of_the_new_conversation(self):
        self.transcript.write_text("")
        self.silent()
        self.gate.send_seconds = 0.3
        shown = self.adapter.snapshot()
        self.assertEqual(self.adapter.send("Are you there, Juniper?", shown["generation"], message_id="old"), "pending")
        self.adapter.followed[0].queued = True
        after = self.root / "after-clear.jsonl"
        self.assertTrue(self.gate.follow(after, owner_process=self.process))
        self.adapter.follow(after)
        self.terminal.transcript = after
        del self.terminal.record
        cleared = self.adapter.snapshot()
        self.assertEqual(cleared["taken_back"], ["old"])
        # The person types the same text again, in the new conversation.
        self.terminal.record("Are you there, Juniper?")
        shown = self.adapter.snapshot()
        self.assertEqual((shown["taken_back"], "sent_as" in shown), (["old"], False))
        self.assertEqual(self.adapter.send("Hello again, Pebble", shown["generation"], message_id="new"), "confirmed")
        shown = self.adapter.snapshot()
        self.assertEqual((shown["taken_back"], list(shown["sent_as"].values())), (["old"], ["new"]))

    def test_another_file_after_a_time_with_no_session_is_another_conversation(self):
        for swapped in (True, False):
            with self.subTest(swapped=swapped):
                self.fresh()
                self.transcript.write_text("")
                write = self.silent()
                self.gate.send_seconds = 0.3
                shown = self.adapter.snapshot()
                self.assertEqual(self.adapter.send("Hello, Scout", shown["generation"], message_id="old"), "pending")
                with patch.object(self.adapter, "owner_current", return_value=False), \
                        patch.object(self.gate, "owner_current", return_value=False), \
                        patch.object(self.gate, "rediscover", return_value=False):
                    self.assertIsNone(self.adapter.snapshot()["generation"])
                if swapped:
                    (self.root / "other.jsonl").write_text("")
                    os.replace(self.root / "other.jsonl", self.transcript)
                write("Hello, Scout")
                # The row of the other file is not the message; the row of the same file is.
                self.assertEqual("sent_as" in self.adapter.snapshot(), not swapped)

    def test_where_the_gate_follows(self):
        outside = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.root / "real").mkdir()
        (self.root / "alias").symlink_to(self.root / "real")
        (self.root / "dangling.jsonl").symlink_to(self.root / "nowhere.jsonl")
        (self.root / "written.jsonl").write_text("")
        (outside / "written.jsonl").write_text("")
        pid, ticks = self.process["pid"], self.process["start_ticks"]

        def restarted():
            self.gate.owner_ticks += 1

        cases = (
            ("no file yet", self.root / "soon.jsonl", {}, None, True),
            ("a file of the owner", self.root / "written.jsonl", {}, None, True),
            ("the named process", self.root / "soon.jsonl", {"owner_process": dict(self.process)}, None, True),
            ("a second process", self.root / "soon.jsonl", {"owner_process": {"pid": pid + 1, "start_ticks": ticks}},
             None, False),
            ("another start time", self.root / "soon.jsonl",
             {"owner_process": {"pid": pid, "start_ticks": ticks + 1}}, None, False),
            ("a process that started again", self.root / "soon.jsonl", {}, restarted, False),
            ("outside the root", outside / "soon.jsonl", {}, None, False),
            ("a file outside the root", outside / "written.jsonl", {}, None, False),
            ("a folder that is a link", self.root / "alias" / "soon.jsonl", {}, None, False),
            ("a file that is a link", self.root / "dangling.jsonl", {}, None, False),
            ("no folder", self.root / "absent" / "soon.jsonl", {}, None, False),
            ("a folder", self.root / "real", {}, None, False),
            ("no absolute path", "soon.jsonl", {}, None, False),
            ("no path", None, {}, None, False),
        )
        for name, path, named, change, followed in cases:
            with self.subTest(name):
                gate = self.case.make_gate()
                self.gate = gate
                generation = gate.generation
                if change:
                    change()
                self.assertIs(gate.follow(path, **named), followed)
                self.assertEqual(gate.transcript, Path(path) if followed else self.transcript)
                self.assertEqual(gate.generation != generation, followed)
                if followed:
                    # The helper asks before each input: the same path again changes nothing.
                    generation = gate.generation
                    self.assertTrue(gate.follow(path))
                    self.assertEqual(gate.generation, generation)

    def test_a_wake_endpoint_follows_to_the_new_file_and_to_no_other(self):
        self.transcript.write_text('{"type": "system", "sessionId": "view", "timestamp": "2020-01-01T00:00:00Z"}\n')
        registration = self.root / "registration.json"
        registration.write_text("{}")
        wake = SimpleNamespace(registration=str(registration), stamp_file=str(self.root / "wake.stamp"),
                               member_file=None, member=None, limits=None)
        gate = wake_owner.ClaudeWakeGate(self.case.config(), wake)
        gate.call = self.terminal.call
        # The paste has its own tests; here it only says that the wake came so far.
        self.enterContext(patch.object(wake_owner.wake_paste, "paste", return_value=wake_owner.wake_paste.Pasted("accepted")))
        self.assertTrue(gate.wake("auto")["accepted"])

        written, later = self.root / "written.jsonl", self.root / "later.jsonl"
        written.write_text("")
        self.assertTrue(gate.follow(written))
        self.assertTrue(gate.wake("auto")["accepted"])
        # The file comes after the move, and the helper asks again before an input.
        self.assertTrue(gate.follow(later))
        later.write_text("")
        self.assertTrue(gate.follow(later))
        self.assertTrue(gate.wake("auto")["accepted"])
        # Another file at the same path is not the pinned one, also when the helper asks again.
        (self.root / "swapped.jsonl").write_text("")
        os.replace(self.root / "swapped.jsonl", later)
        self.assertTrue(gate.follow(later))
        self.assertFalse(gate.wake("auto")["accepted"])

    def test_a_send_at_work_keeps_the_gate_where_it_is(self):
        moved = []
        self.terminal.before_paste = lambda: moved.append(self.gate.follow(self.root / "soon.jsonl"))
        self.assertEqual(self.first_send("Hello, Scout"), "confirmed")
        self.assertEqual((moved, self.gate.transcript, self.texts()), ([False], self.transcript, ["Hello, Scout"]))


if __name__ == "__main__":
    unittest.main()
