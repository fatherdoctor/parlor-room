"""`parlor-room show` as a real process, with a stand-in for the gate of the session, and one picture that an agent
showed in the chat. The process of this test plays the agent. All pictures and sessions are invented."""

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
from unittest.mock import patch

from parlor_room import pictures
from parlor_room.main import main
from parlor_room.pictures import Owner
from parlor_room.sessions import Session
from parlor_room.terminal_owner import process_identity
from parlor_room.transcript import GateUnreachable

from test_pictures import GIF, JPEG_WITH_PLACE
from test_room_images import JPEG, chunk, png

ROOT = Path(__file__).resolve().parents[1]
SHOWN = re.compile(r"Shown in the chat: ([0-9a-f]{32})(?: (.*))?\n")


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
        return subprocess.run([*before, sys.executable, "-B", "-m", "parlor_room.show", *arguments], cwd=ROOT,
                              env={**os.environ, pictures.FOLDER_VARIABLE: str(self.own)}, stdin=subprocess.DEVNULL,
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


class ShownPictureTests(unittest.TestCase):
    """One picture that an agent showed in the chat, as `Session.decorate_pictures` redeems it from the gate."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.session = Session({"id": "rivet", "label": "Rivet", "provider": "claude",
                                "transcript": str(self.root / "view")}, pictures.Pictures(self.root))
        self.asked = []

    def gate(self, failures):
        """The gate of the session gives `failures` for its first calls and the picture after them. It counts every
        call, so a later look sees whether the session asked at all."""
        self.left, self.failures, self.asked = len(failures), failures, []

        def picture(receipt, call):
            self.asked.append(receipt)
            if self.left:
                self.left -= 1
                raise self.failures[len(self.asked) - 1]
            return png(), "chart"

        self.session.adapter.picture = picture

    def healthy(self):
        """The gate gives the picture now, and goes on counting."""
        self.left = 0

    def look(self, receipt):
        """One look at the chat of the tool call that showed this receipt: the event of the picture, and how many
        times the gate was asked."""
        events = [{"id": "e1", "kind": "tool", "role": "system", "tool_result": True, "call_id": "call-1",
                   "text": f"Shown in the chat: {receipt} chart"}]
        self.session.decorate_pictures({"events": events}, False)
        return events[0], len(self.asked)

    def test_only_a_no_to_the_picture_ends_the_wait_for_it(self):
        cases = (
            ("a call that timed out", "a", (TimeoutError(),), True),
            ("a gate that is gone", "b", (GateUnreachable(),), True),
            # The gate answers `accepted: false` for a receipt it refuses, and `read_reply` raises ValueError.
            ("a no of the gate", "c", (ValueError(),), False),
            ("a refusal of the picture", "d", (pictures.no_picture(),), False),
        )
        for name, letter, failures, again in cases:
            receipt = letter * 32
            raw = f"Shown in the chat: {receipt} chart"
            with self.subTest(case=name):
                # Each case is one session that has not asked about this receipt before.
                self.session.failed_pictures.clear()
                self.gate(failures)
                event, asked = self.look(receipt)
                self.assertEqual((event.get("kind"), event["text"], asked), ("tool", raw, 1))
                self.assertEqual(self.session.failed_pictures, set() if again else {("call-1", receipt)})
                self.healthy()
                event, asked = self.look(receipt)
                self.assertEqual((event.get("kind"), event.get("text"), asked),
                                 (("picture", "chart", 2) if again else ("tool", raw, 1)))
                self.assertEqual(len(event.get("pictures") or []), 1 if again else 0)


if __name__ == "__main__":
    unittest.main()
