"""`parlor-room show` as a real process, with a stand-in for the gate of the session, one picture that an agent
showed in the chat, and the gate's own read of the end of a long transcript. The process of this test plays the
agent. All pictures and sessions are invented."""

import contextlib
import io
import json
import os
import re
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import test_claude_terminal
from parlor_room import pictures, show
from parlor_room.claude_terminal import SHOW_TAIL
from parlor_room.main import main
from parlor_room.pictures import Owner
from parlor_room.room.members import Identity
from parlor_room.sessions import Session
from parlor_room.terminal_owner import process_identity
from parlor_room.transcript import GateUnreachable, MAX_RECORD

from test_pictures import GIF, JPEG_WITH_PLACE
from test_room_images import JPEG, chunk, png

ROOT = Path(__file__).resolve().parents[1]
SHOWN = re.compile(r"Shown in the chat: ([0-9a-f]{32})(?: (.*))?\n")
NOT_YET = "The call is not in the chat yet. Try again"


class Gate(socketserver.StreamRequestHandler):
    """What the gate of a session does with a request, without its look at the caller and at the tool call."""

    def handle(self):
        request = json.loads(self.rfile.readline())
        data = self.rfile.read(request["size"])
        if self.server.refusal:
            answer = {"accepted": False, "reason": self.server.refusal}
        else:
            answer = {"accepted": True, "caption": request["caption"],
                      "picture": self.server.owner.issue(data, request["caption"], "rivet", "call-1")}
        self.wfile.write(json.dumps({"id": request["id"], **answer}).encode() + b"\n")


class CountedEnd:
    """A transcript file that counts the bytes a read takes, so a test can prove how much of it `show` reads."""

    def __init__(self, source):
        self.source, self.read_bytes = source, 0

    def fileno(self):
        return self.source.fileno()

    def seek(self, place):
        return self.source.seek(place)

    def readline(self, limit=-1):
        line = self.source.readline(limit)
        self.read_bytes += len(line)
        return line

    def __enter__(self):
        return self

    def __exit__(self, *words):
        return self.source.__exit__(*words)


@unittest.skipUnless(hasattr(socket, "SO_PEERCRED") and process_identity(os.getpid(), os.geteuid()),
                     "needs SO_PEERCRED and a readable process table")
class ShowTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.own = self.folder / "own"
        self.gates = self.own / "gates"
        for path in (self.own, self.gates):
            path.mkdir(mode=0o700)
        self.owner = Owner(self.own)
        path = self.folder / "gate.sock"
        self.server = socketserver.ThreadingUnixStreamServer(str(path), Gate)
        self.addCleanup(self.server.server_close)
        self.server.owner, self.server.refusal = self.owner, None
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.note = self.gates / f"{os.getpid()}.json"
        self.note.write_text(json.dumps({"socket": str(path)}))
        self.note.chmod(0o600)

    def file(self, data, name="picture"):
        path = self.folder / name
        path.write_bytes(data)
        return str(path)

    def run_show(self, *arguments, before=()):
        # Without the marks of Codex: a run of these tests inside a command of Codex is still a session with a gate.
        own = {name: value for name, value in os.environ.items() if name not in show.CODEX_MARKS}
        return subprocess.run([*before, sys.executable, "-B", "-m", "parlor_room.show", *arguments], cwd=ROOT,
                              env={**own, pictures.FOLDER_VARIABLE: str(self.own)}, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=30)

    def shown(self, done):
        """The bytes and the caption that the session of the call gets for the printed line."""
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        line = SHOWN.fullmatch(done.stdout)
        self.assertTrue(line, done.stdout)
        data, caption = self.owner.redeem(line[1], "rivet", "call-1")
        self.assertEqual(line[2] or "", caption)
        return data, caption

    def test_a_picture_is_shown_without_what_it_hides(self):
        for name, data, kept in (("a text part", png(1, chunk(b"tEXt", b"Comment\0Invented")), png(1)),
                                 ("a place", JPEG_WITH_PLACE, JPEG)):
            with self.subTest(name):
                self.assertEqual(self.shown(self.run_show(self.file(data), "The shelf")), (kept, "The shelf"))

    def test_a_caption_is_one_line(self):
        for given, kept in (((), ""), (("x" * 300,), "x" * 200),
                            (("The shelf\nwith\r\n your\x07 \x1bmeasures",), "The shelf with your measures")):
            with self.subTest(given=given):
                self.assertEqual(self.shown(self.run_show(self.file(png()), *given))[1], kept)

    def test_the_gate_is_found_above_a_shell(self):
        # The shell waits for the command and is its parent, as in a tool call.
        done = self.run_show(self.file(png()), before=("sh", "-c", '"$@"; exit $?', "sh"))
        self.assertEqual(self.shown(done)[0], png())

    def test_a_wrong_use_is_2(self):
        for name, arguments in (("no file", ()), ("a missing file", (str(self.folder / "none"),)),
                                ("a folder", (str(self.folder),)), ("a text", (self.file(b"Hello", "text"),)),
                                ("over 5 MiB", (self.file(bytes(pictures.SHOW_BYTES + 1), "big"),))):
            with self.subTest(name):
                self.failed(2, self.run_show(*arguments))
        done = self.run_show(self.file(GIF))
        self.failed(2, done)
        self.assertRegex(done.stderr, "PNG, JPEG and WebP")

    def test_without_a_yes_of_the_gate_it_is_3(self):
        self.server.refusal = "Run it alone"
        done = self.run_show(self.file(png()))
        self.failed(3, done)
        self.assertIn("Run it alone", done.stderr)
        self.server.refusal = None
        self.note.write_text(json.dumps({"socket": str(self.folder / "gone.sock")}))
        self.failed(3, self.run_show(self.file(png())))
        self.note.unlink()
        self.failed(3, self.run_show(self.file(png())))

    def failed(self, status, done):
        self.assertEqual((done.returncode, done.stdout), (status, ""), done.stderr)
        self.assertTrue(done.stderr.strip())
        self.assertEqual(list(self.own.glob("*.*")), [], "nothing is kept")

    def test_it_has_the_form_of_a_command_of_the_program(self):
        # Not patched: the program itself must know the command. An unknown one ends with 2 as well, so the words count.
        with patch("sys.stderr", new_callable=io.StringIO) as said, self.assertRaises(SystemExit) as ended:
            main(["show", str(self.folder / "none")])
        self.assertEqual(ended.exception.code, 2)
        self.assertTrue(said.getvalue().startswith("parlor-room show: "), said.getvalue())


@unittest.skipUnless(hasattr(socket, "SO_PEERCRED") and process_identity(os.getpid(), os.geteuid()),
                     "needs SO_PEERCRED and a readable process table")
class ShowEndTests(test_claude_terminal.ClaudeGateFixture, unittest.TestCase):
    """`ClaudeGate.show` reads only the end of the transcript. The agent waits for this command, so its open call
    stands in the last bytes: a history before them costs no read, and an open call older than them does not
    count. The first piece of a cut line is skipped; a record over MAX_RECORD inside the end, or a last line that
    is not whole, refuses as before."""

    FILLER = 64 * 1024  # the text of one old record, in bytes
    OLD = 280           # old records of one case: 280 of 64 KiB, more than the 16 MiB end

    def show_call(self, identifier="Scout"):
        """One open tool call of the `show` command, as Claude Code records it."""
        return {"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "id": identifier, "name": "Bash",
             "input": {"command": "parlor-room show Kite.png"}}]}}

    def old(self, count=OLD):
        """`count` serialized old records of 64 KiB text each, with no tool call in any of them."""
        row = json.dumps({"type": "user", "message": {"role": "user", "content": "x" * self.FILLER}}) + "\n"
        return (row,) * count

    def big(self, size):
        """One serialized record of about `size` bytes, with no tool call in it."""
        return json.dumps({"type": "user", "message": {"role": "user", "content": "x" * (size - 128)}}) + "\n"

    def write(self, *rows):
        """The transcript of these records, each a JSON record or ready text of lines."""
        with self.transcript.open("w", encoding="utf-8") as out:
            for row in rows:
                out.write(row if isinstance(row, str) else json.dumps(row) + "\n")

    def ask(self):
        """One `show` request through the gate: its answer, and the bytes that each look at the transcript read."""
        data = png()
        counted = []
        real = self.gate.open_transcript

        def opening(request):
            source = CountedEnd(real(request))
            counted.append(source)
            return source

        with patch.object(self.gate, "open_transcript", opening), \
                patch.dict(os.environ, {pictures.FOLDER_VARIABLE: str(self.root)}):
            reply = self.gate.show({"type": "show", "size": len(data), "caption": "Moss"},
                                   io.BytesIO(data), os.getpid(), os.geteuid())
        self.assertTrue(counted)
        return reply, [source.read_bytes for source in counted]

    def test_the_gate_waits_a_moment_for_the_record_of_its_call(self):
        for name, comes, accepted, reason in (
            ("the record comes after 0.3 seconds", True, True, None),
            ("the record never comes", False, False, NOT_YET),
        ):
            with self.subTest(case=name):
                self.write({"type": "user", "message": {"role": "user", "content": "Show the shelf"}})
                free = []

                def later():
                    # Another thread, as a send of a person has: it must get the turnstile during the wait.
                    free.append(self.gate.turnstile.acquire(blocking=False))
                    if free[0]:
                        self.gate.turnstile.release()
                    if comes:
                        with self.transcript.open("a", encoding="utf-8") as out:
                            out.write(json.dumps(self.show_call()) + "\n")

                timer = threading.Timer(0.3, later)
                timer.start()
                self.addCleanup(timer.join)
                reply, looks = self.ask()
                timer.join()
                self.assertEqual((reply.get("accepted"), reply.get("reason")), (accepted, reason))
                self.assertEqual(free, [True], "a send does not wait for the looks")
                self.assertGreater(len(looks), 1)
                if accepted:
                    data, caption = Owner(self.root).redeem(reply["picture"], self.gate.picture_session(), "Scout")
                    self.assertEqual((data, caption), (png(), "Moss"))

    def test_what_changes_during_the_wait_counts(self):
        for name, place, check, now, reason in (
            ("the call comes after the time limit", None, "", 2.1, NOT_YET),
            ("the owner is gone", self.gate, "owner_current", 0, "Run it alone"),
            ("the process is another one", Identity, "descends", 0, "Run it alone"),
        ):
            with self.subTest(case=name):
                self.write({"type": "user", "message": {"role": "user", "content": "Show the shelf"}})
                clock, answer = Mock(), Mock(return_value=True)
                clock.monotonic.return_value = 0

                def wake(_seconds):
                    clock.monotonic.return_value = now
                    answer.return_value = False
                    self.write(self.show_call())

                clock.sleep.side_effect = wake
                with patch("parlor_room.claude_terminal.time", clock), \
                        patch.object(place, check, answer) if place else contextlib.nullcontext():
                    reply, _ = self.ask()
                self.assertEqual(reply, {"accepted": False, "reason": reason})

    def test_a_retry_that_finishes_after_the_wait_cannot_show_a_picture(self):
        self.write()
        clock = Mock()
        clock.monotonic.return_value = 0
        look = self.gate.show_look

        def slow_retry():
            clock.monotonic.return_value = 2.1
            self.write(self.show_call())
            return look()

        scans = iter((look, slow_retry))
        with patch("parlor_room.claude_terminal.time", clock), \
                patch.object(self.gate, "show_look", side_effect=lambda: next(scans)()):
            reply, _ = self.ask()
        self.assertEqual(reply, {"accepted": False, "reason": NOT_YET})

    def test_the_gate_reads_only_the_end_of_a_long_transcript(self):
        """One table of like cases: `(name, records, accepted, reason)`. Every look reads no more than the end, and
        only a call that is not there yet gets a second look."""
        cases = (
            ("a long history before the call", (*self.old(), self.show_call()), True, None),
            ("an old call does not count", (self.show_call(), *self.old()), False, NOT_YET),
            ("an old record over MAX_RECORD before the end", (self.big(MAX_RECORD + 4096), *self.old(),
                                                              self.show_call()), True, None),
            ("two open calls in the end", (*self.old(), self.show_call("Scout"), self.show_call("Juniper")),
             False, "Run it alone"),
            ("the end starts in the middle of a line", (self.big(SHOW_TAIL + 8 * 1024 * 1024), self.show_call()),
             True, None),
            ("a record over MAX_RECORD inside the end", (self.big(MAX_RECORD + 4096), self.show_call()),
             False, None),
            ("a last line that is not whole", (self.show_call(), '{"type": "user", "messag'), False, None),
        )
        for name, rows, accepted, reason in cases:
            with self.subTest(case=name):
                self.write(*rows)
                reply, looks = self.ask()
                self.assertEqual((reply.get("accepted"), reply.get("reason")), (accepted, reason))
                self.assertLessEqual(max(looks), SHOW_TAIL, "show reads no more than the end")
                if reason != NOT_YET:
                    self.assertEqual(len(looks), 1, "the answer comes at once")
                if accepted:
                    data, caption = Owner(self.root).redeem(reply["picture"], self.gate.picture_session(), "Scout")
                    self.assertEqual((data, caption), (png(), "Moss"))


class ShownPictureTests(unittest.TestCase):
    """One picture that an agent showed in the chat, as `Session.decorate_pictures` redeems it from the gate."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.session = Session({"id": "rivet", "label": "Rivet", "provider": "claude",
                                "transcript": str(self.root / "view")}, pictures.Pictures(self.root))

    def test_only_a_refusal_stops_a_picture_from_appearing_on_the_next_view(self):
        data = png()
        request_id = "request"
        accepted = json.dumps({"id": request_id, "accepted": True, "size": len(data), "caption": "chart"}).encode()
        refused = json.dumps({"id": request_id, "accepted": False}).encode() + b"\n"
        cases = (
            ("timeout", TimeoutError(), True),
            ("unreachable gate", GateUnreachable(), True),
            ("empty reply", b"", True),
            ("malformed reply", b"{\n", True),
            ("incomplete header", accepted, True),
            ("incomplete picture", accepted + b"\n" + data[:-1], True),
            ("gate refusal", refused, False),
            ("picture refusal", pictures.no_picture(), False),
        )
        for index, (name, failure, appears) in enumerate(cases):
            with self.subTest(case=name):
                receipt = f"{index:032x}"
                replies = iter((failure, accepted + b"\n" + data))

                def picture(receipt, call):
                    reply = next(replies)
                    if isinstance(reply, Exception):
                        raise reply
                    channel = Mock()
                    channel.makefile.return_value = io.BytesIO(reply)
                    result = pictures.read_reply(channel, request_id)
                    return result["data"], result["caption"]

                def look():
                    view = {"events": [{"id": "e1", "kind": "tool", "role": "system", "tool_result": True,
                                        "call_id": "call-1", "text": f"Shown in the chat: {receipt} chart"}]}
                    self.session.decorate_pictures(view, False)
                    return view["events"][0]

                self.session.adapter.picture = picture
                first = look()
                self.assertEqual(first["kind"], "tool")
                self.assertFalse(first.get("pictures"))
                second = look()
                self.assertEqual(second["kind"], "picture" if appears else "tool")
                self.assertEqual(len(second.get("pictures", [])), int(appears))
                if appears:
                    self.assertEqual(second["text"], "chart")


if __name__ == "__main__":
    unittest.main()
