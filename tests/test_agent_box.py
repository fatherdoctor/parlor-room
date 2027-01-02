"""What stands in the box of an agent: a person looks at it, clears it, and gets a saved draft back.

The gate of Claude Code runs over the synthetic pane of tests/test_claude_terminal.py, which here knows Ctrl+S as the
hand trial showed it. The server runs its real route with an invented gate answer behind the session. Every text
is invented.
"""

import contextlib
import http.client
import io
import json
import os
import re
import secrets
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import test_picture_delivery_more as gemini_delivery
import test_picture_delivery_third as claude_delivery
from parlor_room import audit, sessions
from parlor_room.access import COOKIE
from parlor_room.server import Server
from parlor_room.sessions import Settings
from parlor_room.terminal_gate import SIZE_FORMAT
from parlor_room.terminal_readiness import cells
from parlor_room.transcript import TranscriptAdapter
from picture_delivery_rig import DeliveryRig, batch
from test_claude_terminal import QUESTIONS, ClaudeGateFixture, FakeTerminal

DRAFT = "a note for Moss"
ASIDE_ROW = "  draft stashed"
# The name of the field of `/api/control` that holds the page's value of a look, or the fingerprint of that look.
FIELD = "token"
GENERATION = "a" * 32


def value():
    return secrets.token_hex(16)


def page_snapshot(gate):
    """The snapshot that the page gets of this gate, by the real adapter."""
    adapter = TranscriptAdapter(gate.transcript, "synthetic", provider=gate.provider, input_uid=os.geteuid())
    adapter.exchange = lambda request, **options: gate.status()
    return adapter.snapshot()


def box_rows_stand(data, screen):
    condition = re.sub(r'\\([\\"$])', r'\1', data.decode())
    rows = re.findall(r"#\{C/r:(.+?)\},(\d+)\}", condition)
    return rows and all(re.fullmatch(pattern.replace("##", "#").replace("#,", ",").replace("#}", "}"),
                                    screen[int(position) - 1]) for pattern, position in rows)


class BoxTerminal(FakeTerminal):
    """The synthetic pane with the Ctrl+S of Claude Code 2.1.358: the draft goes aside and the row over the box
    says so; from the empty box the same key brings it back."""

    def __init__(self, *args):
        super().__init__(*args)
        self.columns = 120
        self.aside = None
        self.before_swap = None  # runs between the look and Ctrl+S
        self.swaps = True        # False: the program takes the key and does nothing
        self.talk = []           # the rows of the conversation over the box

    def values(self):
        found = super().values()
        return found if self.cursor else dict(found, cursor_y=found["cursor_y"] + len(self.talk))

    def screen(self):
        rows = super().screen()
        # With a conversation, the prompt is drawn as Claude Code draws it: with a no-break space.
        return [*self.talk, *(re.sub("^> ", "❯\u00a0", row) for row in rows)] if self.talk else rows

    def call(self, command, *args, data=None, timeout=0.6):
        if command == "display-message" and args[-1] == SIZE_FORMAT:
            return f"{self.columns}:40\n".encode()
        if command == "source-file" and b" C-s ; " in data:
            if self.before_swap is not None:
                self.before_swap()
            if not box_rows_stand(data, self.screen()):
                return b"stale\n"
            self.keys.append("C-s")
            if self.swaps:
                self.draft, self.aside = self.aside or "", self.draft or None
                self.above_line = ASIDE_ROW if self.aside else None
            return b"pressed\n"
        return super().call(command, *args, data=data, timeout=timeout)


@unittest.skipIf(os.geteuid() == 0, "the owner gate must run without root")
class ClaudeBoxTests(ClaudeGateFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.terminal = BoxTerminal(os.getpid(), self.tag, self.transcript)
        self.gate.call = self.terminal.call
        self.log = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.enterContext(patch.object(audit, "_STRICT_FIELDS", True))
        # A box that cannot be read is waited for this long.
        self.enterContext(patch("parlor_room.claude_terminal_parts.TEXT_WAIT", 0.1))

    def ask(self, verb, mark, uid=None):
        request = {"type": verb, "mark": mark, "transcript": self.identity(),
                   "owner_generation": self.gate.generation}
        return self.gate.box(request, os.geteuid() if uid is None else uid)

    def look(self):
        answer = self.ask("box_look", value())
        self.assertIs(answer["accepted"], True, answer)
        return answer

    def test_the_snapshot_says_that_something_stands_in_the_box(self):
        terminal = self.terminal
        rule = "─" * terminal.columns
        address = "https://example.test/" + "a" * 120

        def drawn(*rows):
            return [rule, "> " + rows[0], *("  " + row for row in rows[1:]), rule, "Ready"], (2 + len(rows[-1]), len(rows))

        for name, draft, screen, status_line, waits in (
            ("an empty box", "", None, "Ready", False),
            ("one row", DRAFT, None, "Ready", True),
            ("a picture", "[Image #1]", None, "Ready", True),
            ("two rows", "", drawn("Kite", "Moss"), "Ready", True),
            ("a wrapped line", "", drawn(address[:116], address[116:]), "Ready", True),
            ("a turn at work", "", None, "Working", False),
            ("an open question", "", QUESTIONS["a command"][1], "Ready", False),
        ):
            with self.subTest(name):
                terminal.draft, terminal.status_line = draft, status_line
                terminal.rows, terminal.cursor = screen or (None, None)
                snapshot = page_snapshot(self.gate)
                self.assertEqual((snapshot.get("box"), snapshot["send"]), (True if waits else None, True))
                # The field is a sign alone: nothing of the box goes with it.
                self.assertNotIn("Moss", json.dumps(snapshot))
                self.assertEqual(terminal.keys, [])
        # While a send with pictures of this gate hides the screen, the gate says nothing of the box.
        terminal.draft, terminal.rows, terminal.cursor = DRAFT, None, None
        self.gate.picturing = True
        self.assertNotIn("box", self.gate.status())

    def test_a_look_gives_the_whole_draft_and_presses_nothing(self):
        for name, draft, text, pictures in (
            ("a text", DRAFT, DRAFT, 0),
            ("a picture alone", "[Image #1]", "", 1),
            ("an empty box", "", "", 0),
        ):
            with self.subTest(name):
                self.terminal.draft = draft
                answer = self.look()
                self.assertEqual((answer["text"], answer["pictures"], answer["aside"]), (text, pictures, False))
                self.assertIs(answer["clear"], bool(draft))
                # No send of this gate left the picture, so it names no submission.
                self.assertNotIn("submission", answer)
                self.assertEqual((self.terminal.keys, self.terminal.pasted, self.terminal.entered), ([], [], []))
                self.assertEqual(self.terminal.draft, draft)
        # A sign that the end of a row broke is a picture, and no text.
        self.assertEqual(self.gate.box_parts("a note\n[Image\n#1]", 118), ("a note\n", 1))

    def test_look_recovers_lines_from_display_rows(self):
        address = "https://example.test/" + "a" * 95 + "b" * 116
        sentence = "Moss " * 23 + "is"
        wide = "界" * 57 + "a"
        accented = "a" * 114 + "e\u0301"
        rule = "─" * self.terminal.columns
        for name, rows, expected in (
            ("address", [address[:116], address[116:], "end"], address + "end"),
            ("word wrap", [sentence, "ready."], sentence + " ready."),
            ("line end", ["Kite", "Moss"], "Kite\nMoss"),
            ("blank row", [address[:116], "", "Moss"], address[:116] + "\n\nMoss"),
            ("wide cells", [wide, "界"], wide + "界"),
            ("combining accent in a wrapped row", [accented, "is"], accented + " is"),
            ("a word that fits only without its space", ["Moss " * 22 + "Kite i", "is"], "Moss " * 22 + "Kite i is"),
            ("a word that would just fill the row", ["Moss " * 21 + "Kite", "Juniper"], "Moss " * 21 + "Kite Juniper"),
            ("a line that ends a little earlier", ["Moss " * 21 + "Kite", "Rivet"], "Moss " * 21 + "Kite\nRivet"),
            ("address behind a picture", ["[Image #1] " + address[:105], address[105:221], address[221:]], address),
            ("sentence behind a picture", ["[Image #1]" + " Moss" * 21, "ready."], "Moss " * 21 + "ready."),
        ):
            with self.subTest(name):
                self.terminal.rows = [rule, "> " + rows[0],
                                      *("  " + row if row else "" for row in rows[1:]), rule, "Ready"]
                self.terminal.cursor = (2 + cells(rows[-1]), len(rows))
                self.assertEqual(self.look()["text"], expected)
                self.assertEqual(self.terminal.keys, [])

    def test_a_clear_and_a_restore_under_a_conversation(self):
        """Blank rows and a repeated row stand over the box, as in each real conversation."""
        self.terminal.talk = ["● Ready", "", "● Ready", ""]
        self.terminal.draft = DRAFT
        seen = self.look()
        self.assertEqual((seen["text"], seen["clear"]), (DRAFT, True))
        cleared = self.ask("box_clear", seen["fingerprint"])
        self.assertIs(cleared["accepted"], True, cleared)
        self.assertIs(self.ask("box_restore", cleared["fingerprint"])["accepted"], True)
        self.assertEqual((self.terminal.keys, self.terminal.draft), (["C-s", "C-s"], DRAFT))

    def test_a_clear_is_one_ctrl_s_and_the_same_key_brings_the_draft_back(self):
        self.terminal.draft = DRAFT
        seen = self.look()
        cleared = self.ask("box_clear", seen["fingerprint"])
        self.assertEqual((cleared["accepted"], cleared["aside"]), (True, True), cleared)
        self.assertEqual((self.terminal.keys, self.terminal.draft, self.terminal.aside), (["C-s"], "", DRAFT))
        # The page puts it back with the fingerprint that the clear answered.
        restored = self.ask("box_restore", cleared["fingerprint"])
        self.assertEqual((restored["accepted"], restored["aside"]), (True, False), restored)
        self.assertEqual((self.terminal.keys, self.terminal.draft), (["C-s", "C-s"], DRAFT))
        # A later look at the empty box offers the same, with its own fingerprint.
        self.assertIs(self.ask("box_clear", self.look()["fingerprint"])["accepted"], True)
        after = self.look()
        self.assertEqual((after["text"], after["aside"], after["clear"], after["restore"]), ("", True, False, True))
        self.assertIs(self.ask("box_restore", after["fingerprint"])["accepted"], True)
        self.assertEqual((self.terminal.keys, self.terminal.draft), (["C-s"] * 4, DRAFT))
        self.assertEqual((self.terminal.pasted, self.terminal.entered), ([], []))
        # One record for each key, and nothing of the draft.
        records = [json.loads(line) for line in self.log.getvalue().splitlines()]
        self.assertEqual([(row["action"], row["result"], row["code"]) for row in records],
                         [("gate_box", "pressed", "cleared"), ("gate_box", "pressed", "restored")] * 2)
        self.assertNotIn("Moss", self.log.getvalue())

    def test_what_the_gate_refuses(self):
        """The name, what is true of the pane at the look, what changes after the look, the verb and the word. No
        key leaves in any of them."""
        terminal = self.terminal

        def other_text():
            terminal.draft = "another note"

        def menu():
            terminal.rows, terminal.cursor = QUESTIONS["a command"][1]

        def working():
            terminal.status_line = "Working"

        def middle():
            terminal.cursor = (4, 1)

        def stashed():
            terminal.above_line = ASIDE_ROW

        def narrow():
            terminal.columns = 80

        for name, at_look, later, verb, word in (
            ("a box that changed after the look", None, other_text, "box_clear", "stale"),
            ("a fingerprint of no look", None, None, "box_clear", "stale"),
            ("a turn at work", None, working, "box_clear", "busy"),
            ("a menu", None, menu, "box_clear", "menu"),
            ("the cursor inside the text", None, middle, "box_clear", "unreadable"),
            ("another draft is put aside already", stashed, None, "box_clear", "aside"),
            ("a pane that is narrower than the trial", narrow, None, "box_clear", "narrow"),
            ("a restore over a draft", None, None, "box_restore", "draft"),
        ):
            with self.subTest(name):
                terminal.draft, terminal.above_line, terminal.columns = DRAFT, None, 120
                terminal.rows = terminal.cursor = None
                terminal.status_line = "Ready"
                if at_look is not None:
                    at_look()
                seen = self.look()
                if at_look is not None:
                    self.assertIs(seen["clear"], False)
                if later is not None:
                    later()
                before = terminal.draft
                mark = value() if name == "a fingerprint of no look" else seen["fingerprint"]
                self.assertEqual(self.ask(verb, mark), {"accepted": False, "reason": word})
                self.assertEqual((terminal.keys, terminal.draft), ([], before))
        # A look refuses the same screens, and another account gets nothing.
        terminal.rows = terminal.cursor = None
        working()
        self.assertEqual(self.ask("box_look", value()), {"accepted": False, "reason": "busy"})
        terminal.status_line = "Ready"
        self.assertEqual(self.ask("box_look", value(), uid=os.geteuid() + 1), {"accepted": False, "reason": "unknown"})
        self.assertNotIn("Moss", self.log.getvalue())

    def test_a_key_that_proves_nothing_is_not_confirmed(self):
        for name, swaps, before, word, keys in (
            ("the box changes between the look and the key", True, "change", "stale", []),
            ("the program takes the key and the box stays", False, None, "unconfirmed", ["C-s"]),
        ):
            with self.subTest(name):
                terminal = self.terminal
                terminal.draft, terminal.above_line, terminal.aside, terminal.swaps = DRAFT, None, None, swaps
                terminal.keys.clear()
                seen = self.look()
                if before:
                    terminal.before_swap = lambda: setattr(terminal, "draft", DRAFT.replace("Moss", "Kite"))
                self.assertEqual(self.ask("box_clear", seen["fingerprint"]), {"accepted": False, "reason": word})
                self.assertEqual(terminal.keys, keys)
                self.assertEqual(terminal.draft, DRAFT.replace("Moss", "Kite") if before else DRAFT)
                terminal.before_swap = None


class MediaBoxTerminal(gemini_delivery.MediaBox):
    def above(self):
        return ["Kite ready", "", *super().above()]

    def call(self, command, *args, data=None, timeout=0.6):
        if command == "display-message" and args[-1] == SIZE_FORMAT:
            return b"120:40\n"
        if command != "source-file":
            return super().call(command, *args, data=data, timeout=timeout)
        screen = [re.sub(r"\x1b\[[0-9;]*m", "", row).rstrip() for row in self.screen()]
        if not box_rows_stand(data, screen):
            return b"stale"
        if b" Escape ; " in data and self.count:
            self.count = 0
        elif b" C-u ; " in data and self.draft and not self.count:
            head, separator, _ = self.draft.rpartition("\n")
            self.draft = head + separator
        elif b" BSpace ; " in data and self.draft.endswith("\n"):
            self.draft = self.draft[:-1]
        else:
            raise AssertionError("Unexpected key in the box")
        return b"pressed"


@unittest.skipIf(os.geteuid() == 0, "the owner gate must run without root")
class ProviderBoxTests(DeliveryRig):
    def ask(self, gate, verb, mark):
        info = gate.transcript.stat()
        return gate.box({"type": verb, "mark": mark, "transcript": f"{info.st_dev}:{info.st_ino}",
                         "owner_generation": gate.generation}, gate.caller_uid)

    def test_the_snapshot_of_antigravity_says_that_something_stands_in_the_box(self):
        question = ["Do you want to proceed?", "> 1. Yes", "  2. No"]
        for name, mode, draft, count, screen, waits in (
            ("an empty box", "", "", 0, None, False),
            ("one row", "", "Kite", 0, None, True),
            ("two rows", "", "Kite\nMoss", 0, None, True),
            ("a wrapped line", "", "a" * 116 + "\n" + "a" * 20, 0, None, True),
            ("pictures alone", "", "", 2, None, True),
            ("a turn at work", "turn", "", 0, None, False),
            ("a turn at work with pictures", "turn", "", 2, None, False),
            ("an open question", "", "", 0, question, False),
        ):
            with self.subTest(name):
                gate, _ = gemini_delivery.GeminiDelivery.gemini(self)
                box = MediaBoxTerminal(gate, mode, draft, count)
                if screen is not None:
                    box.screen = lambda rows=screen: rows
                gate.call = box.call
                snapshot = page_snapshot(gate)
                self.assertEqual((snapshot.get("box"), snapshot["send"]), (True if waits else None, True))
                self.assertNotIn("Moss", json.dumps(snapshot))
                self.assertEqual(box.keys, [])

    def test_antigravity_clears_text_and_media(self):
        for draft, count in (("Kite", 0), ("Kite\nMoss\nRivet", 0), ("Kite\n\nMoss", 0), ("", 2), ("Kite\nMoss", 2)):
            with self.subTest(draft=draft, count=count):
                gate, _ = gemini_delivery.GeminiDelivery.gemini(self)
                box = MediaBoxTerminal(gate, draft=draft, count=count)
                gate.call = box.call
                seen = self.ask(gate, "box_look", value())
                self.assertEqual((seen.get("text"), seen.get("pictures")), (draft, count), seen)
                self.assertNotIn("submission", seen)
                result = self.ask(gate, "box_clear", seen["fingerprint"])
                self.assertTrue(result["accepted"], result)
                self.assertEqual((box.draft, box.count, box.entered), ("", 0, []))

    def test_a_claude_picture_submission_is_bound_to_its_placement_and_generation(self):
        for change in (None, "picture", "generation"):
            with self.subTest(change=change):
                gate, box = claude_delivery.BoxAndReceiptDelivery.gate(self, "cannot clear")
                original_call = box.call
                gate.call = lambda command, *args, **kw: (
                    b"120:40\n" if command == "display-message" and args[-1] == SIZE_FORMAT
                    else original_call(command, *args, **kw))
                records = batch()
                submission = value()
                result = self.send(gate, records, "One two", submission)
                self.assertEqual(result.get("reason"), "attached")
                if change == "picture":
                    box.draft = box.draft.replace(records[0][0]["id"], value())
                if change == "generation":
                    gate.generation = value()
                seen = self.ask(gate, "box_look", value())
                self.assertEqual(seen.get("pictures"), 1, seen)
                self.assertEqual(seen.get("text"), "One  two", seen)
                self.assertEqual(seen.get("submission"), None if change else submission)


class BoxAdapter:
    """A session whose gate answers what the test gives it."""

    multiline = True
    supports_approvals = True

    def __init__(self):
        self.calls = []
        self.answer = None

    def snapshot(self):
        return {"events": [], "pending": [], "status": "Connected", "send": True, "box": True,
                "generation": GENERATION, "delivery": None, "phase": "idle"}

    def control(self, *args):
        self.calls.append(args)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class ServerBoxTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.adapter = BoxAdapter()
        with patch.dict(sessions.ADAPTERS, {"fake": lambda config: self.adapter}):
            self.settings = Settings({"bind": "127.0.0.1", "port": 0, "hosts": ["parlor-room.test"],
                                      "clients": ["127.0.0.1/32"],
                                      "access_file": str(Path(self.temp.name) / "access.json"),
                                      "sessions": [{"id": "demo", "provider": "fake", "label": "Demo",
                                                    "send": True, "approvals": True}]})
        access = self.settings.access
        self.operator = access.redeem(access.issue())
        access.change(lambda data: data["accounts"].append({"id": "moss", "label": "Moss", "role": "viewer"}))
        self.viewer = access.redeem(access.issue(account="moss"))
        self.log = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.enterContext(patch.object(audit, "_STRICT_FIELDS", True))
        self.server = Server(self.settings)
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(self.server.shutdown)

    def post(self, body, device=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            connection.request("POST", "/api/control", json.dumps(body), {
                "Host": "parlor-room.test", "Origin": "http://parlor-room.test", "Content-Type": "application/json",
                "Cookie": f"{COOKIE}={device or self.operator}"})
            answer = connection.getresponse()
            return answer.status, json.loads(answer.read())
        finally:
            connection.close()

    def body(self, action, mark):
        return {"session": "demo", "action": action, FIELD: mark, "generation": GENERATION}

    def test_what_the_page_gets_of_the_gate(self):
        """The name, the verb, the answer of the gate, the status and the answer of the server."""
        mark, print_ = value(), value()
        hidden = "a note with " + ("gh" + "p_") + "x1" * 18
        seen = {"accepted": True, "text": DRAFT, "pictures": 0, "fingerprint": print_, "aside": False,
                "clear": True, "restore": False}
        shown = {name: seen[name] for name in ("fingerprint", "pictures", "aside", "clear", "restore")}

        def refusal(word):
            return {"accepted": False, "reason": word}

        for name, verb, gate, status, answer in (
            ("a look at a text", "box_look", seen, 200, {"ok": True, "box": {**shown, "text": DRAFT}}),
            ("a text that the masking would change", "box_look", {**seen, "text": hidden}, 200,
             {"ok": True, "box": {**shown, "masked": True}}),
            ("a wrapped access code", "box_look", {**seen, "text": hidden[:28] + "\n" + hidden[28:]}, 200,
             {"ok": True, "box": {**shown, "masked": True}}),
            ("a picture that no submission of this session left", "box_look",
             {**seen, "text": "", "pictures": 1, "submission": value()}, 200,
             {"ok": True, "box": {**shown, "pictures": 1, "text": ""}}),
            ("a look with a form that nobody knows", "box_look", {"accepted": True, "text": DRAFT}, 409,
             {"error": "unknown"}),
            ("a clear", "box_clear", {"accepted": True, "fingerprint": print_, "aside": True}, 200,
             {"ok": True, "box": {"fingerprint": print_, "aside": True}}),
            ("a restore", "box_restore", {"accepted": True, "fingerprint": print_, "aside": False}, 200,
             {"ok": True, "box": {"fingerprint": print_, "aside": False}}),
            *((f"the gate says {word}", "box_clear", refusal(word), 409, {"error": word})
              for word in ("busy", "menu", "unreadable", "stale", "aside", "narrow", "off")),
            ("a word that the server does not know", "box_clear", refusal(DRAFT), 409, {"error": "unknown"}),
            ("a key that may have left", "box_clear", refusal("unconfirmed"), 503, {"error": "unconfirmed"}),
            ("a clear whose answer proves nothing", "box_clear", {"accepted": True}, 503, {"error": "unconfirmed"}),
            ("no answer of the gate", "box_clear", RuntimeError("invented"), 503, None),
        ):
            with self.subTest(name):
                self.adapter.calls.clear()
                self.adapter.answer = gate
                got = self.post(self.body(verb, mark))
                self.assertEqual(got[0], status, got)
                if answer is not None:
                    self.assertEqual(got[1], answer)
                self.assertEqual(self.adapter.calls, [(verb, mark, GENERATION)])
        # The draft is in the answer of the look alone.
        for text in (DRAFT, hidden):
            self.assertNotIn(text, self.log.getvalue())
        self.assertNotIn(DRAFT.encode(), self.settings.sessions["demo"].snapshot())

    def test_only_a_fresh_read_says_that_something_stands_in_the_box(self):
        session = self.settings.sessions["demo"]
        self.assertIs(json.loads(session.snapshot())["box"], True)
        self.assertNotIn("box", json.loads(session.slow_snapshot()))
        self.assertNotIn("box", session.stay({}, "Away"))

    def test_who_may_not_ask_the_gate(self):
        mark = value()
        session = self.settings.sessions["demo"]
        self.adapter.answer = {"accepted": True, "text": DRAFT, "pictures": 0, "fingerprint": value(),
                               "aside": False, "clear": True, "restore": False}

        def off():
            session.send_enabled = False

        for name, body, device, before, status in (
            ("a viewer looks", self.body("box_look", mark), self.viewer, None, 403),
            ("a viewer clears", self.body("box_clear", mark), self.viewer, None, 403),
            ("a verb that is not one of the three", self.body("box_take", mark), None, None, 409),
            ("a value of another form", self.body("box_clear", "short"), None, None, 409),
            ("a text beside the verb", {**self.body("box_clear", mark), "text": DRAFT}, None, None, 409),
            ("another session", {**self.body("box_look", mark), "session": "none"}, None, None, 404),
            ("a session that takes no writing", self.body("box_look", mark), None, off, 409),
        ):
            with self.subTest(name):
                if before is not None:
                    before()
                got = self.post(body, device)
                self.assertEqual(got[0], status, got)
                self.assertNotIn(DRAFT, json.dumps(got[1]))
                self.assertEqual(self.adapter.calls, [])


if __name__ == "__main__":
    unittest.main()
