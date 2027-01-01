"""A picture that Codex showed, from the command to the record that the page gets: the real command in a shell, the real
bridge of a registered thread on its socket and the real session of the server.

Only Codex itself is played: `Linked.execute` runs the words of a command for its thread, and saves the finished item with
the same words and with the status and the output of that process. All threads are invented, and every picture is made
when the test runs."""

import base64
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room import codex_read_bridge as bridge
from parlor_room import pictures
from parlor_room.sessions import Session
from test_codex_adapter import ScriptedWebSocket
from test_room_images import png
from test_show_codex import COMMAND, ROOT, SHOWN, Chat
from test_transcript_codex import event

CAPTION = "The shelf"
# Each row: its kind, its text, the command that it shows, and its pictures.
STEP = ("tool", None, COMMAND, [])
PICTURE = ("picture", CAPTION, COMMAND, [png(1)])
REMOVED = ("picture", CAPTION, COMMAND, ["removed"])


class Linked(Chat):
    """A chat whose bridge is opened from the registration of its thread, and whose commands run."""

    def start(self):
        self.stop()
        wire = ScriptedWebSocket(None)
        wire.return_thread, wire.settings, wire.status = self.thread, {"path": str(self.path)}, "idle"
        registration = {"thread": self.thread, "app_socket": str(self.case.home / "app.sock"),
                        "read_socket": str(self.endpoint), "caller_uid": os.geteuid()}
        self.server = bridge.open_bridge(registration, send_switch=lambda: True)
        self.server.adapter._open = lambda: wire
        self.worker = threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True)
        self.worker.start()

    def execute(self, name, words):
        """Run the words in a shell for this thread and save the finished item; what the process printed."""
        command = ["/bin/bash", "-c", words]
        programs = os.pathsep.join((str(ROOT), str(Path(sys.executable).parent), os.environ.get("PATH", os.defpath)))
        done = subprocess.run(command, cwd=self.case.home, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, timeout=30,
                              env={**os.environ, "PATH": programs, "CODEX_THREAD_ID": self.thread,
                                   "PYTHONDONTWRITEBYTECODE": "1"})
        self.record(event("item_completed", thread_id=self.thread, turn_id="turn-1", item={
            "type": "CommandExecution", "id": name, "command": command, "exit_code": done.returncode,
            "status": "failed" if done.returncode else "completed", "aggregated_output": done.stdout}))
        return done.stdout


@unittest.skipUnless(hasattr(socket, "SO_PEERCRED") and os.geteuid() > 0,
                     "needs SO_PEERCRED and an account that is not root")
class ShowCodexPageTests(unittest.TestCase):
    def begin(self):
        """Two threads of one account, and the picture that a command of the first one showed. Its line also stands in the
        other thread, in a message and in the output of another command."""
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.own = self.home / "own"
        (self.home / "sessions").mkdir()
        self.enterContext(patch.dict(os.environ, {"CODEX_HOME": str(self.home),
                                                  pictures.FOLDER_VARIABLE: str(self.own)}))
        self.store = pictures.Pictures(self.home)
        self.rivet, self.moss = [Linked(self, name, number) for number, name in enumerate(("rivet", "moss"), 7)]
        for chat in (self.rivet, self.moss):
            self.addCleanup(chat.stop)
        (self.home / "shelf.png").write_bytes(png(1))
        line = self.rivet.execute("call-1", COMMAND)
        self.assertTrue(SHOWN.fullmatch(line), line)
        (self.home / "note.txt").write_text(line, encoding="utf-8")
        self.moss.record(self.moss.said("note", line.strip()))
        self.assertEqual(self.moss.execute("call-1", "cat note.txt"), line)

    def page(self, chat):
        """Each row that the page gets: its kind, its text, its command and the bytes of its pictures; and the IDs of the
        pictures."""
        rows, found = chat.session.read()["events"], []
        self.assertEqual(len({row["id"] for row in rows}), len(rows), "each row has an ID of its own")
        names = [entry["id"] for row in rows for entry in row.get("pictures", [])]
        for row in rows:
            shown = ["removed" if entry["removed"] else self.store.open(chat.name, entry["id"], "kite")[1]
                     for entry in row.get("pictures", [])]
            # A step has its command as its text, and the row of a picture has it beside the caption. The shell around
            # the command and the printed line stand there as well.
            step = row["text"] if row["kind"] == "tool" else row.get("step")
            if step is not None:
                self.assertTrue(row["summary"], "the command has its title")
                step = COMMAND if COMMAND in step else step
            found.append((row["kind"], None if row["kind"] == "tool" else row["text"], step, shown))
        return found, names

    def start_bridge(self):
        self.rivet.start()

    def start_bridge_without_its_pictures(self):
        shutil.rmtree(self.own)
        self.rivet.start()

    def start_server(self):
        self.store = pictures.Pictures(self.home)
        for chat in (self.rivet, self.moss):
            chat.session = Session(dict(id=chat.name, provider="codex", label=chat.name.title(), send=True,
                                        read_socket=str(chat.endpoint), owner_uid=os.geteuid()), self.store)

    def start_both(self):
        self.start_bridge_without_its_pictures()
        self.start_server()

    def wait_thirty_days(self):
        self.store.clock = lambda: time.time() + pictures.KEEP_SECONDS + 1

    def test_the_picture_stands_with_its_caption_at_the_row_of_its_command(self):
        # (name, what happens after the first look, the rows after it)
        cases = (
            ("a second look", lambda: None, [PICTURE]),
            ("the bridge started again", self.start_bridge, [PICTURE]),
            ("the bridge started again and has no picture left", self.start_bridge_without_its_pictures, [PICTURE]),
            ("the server started again", self.start_server, [PICTURE]),
            ("both started again", self.start_both, [PICTURE]),
            ("the picture is 30 days old", self.wait_thirty_days, [REMOVED]),
        )
        for name, act, expected in cases:
            with self.subTest(name):
                self.begin()
                first, names = self.page(self.rivet)
                self.assertEqual(first, [PICTURE])
                act()
                self.assertEqual(self.page(self.rivet), (expected, names), "the first record stays")
                # The other session of the account says and prints the same line.
                self.assertEqual(self.page(self.moss)[1], [])

    def test_a_made_picture_and_a_shown_one_stand_each_at_its_own_row(self):
        self.begin()
        made = {"type": "ImageGeneration", "id": "made-1", "result": base64.b64encode(png(2)).decode()}
        self.rivet.record(self.rivet.said("between", "Now another one"),
                          event("item_completed", thread_id=self.rivet.thread, turn_id="turn-1", item=made))
        expected = [PICTURE, ("message", "Now another one", None, []), ("picture", "", None, [png(2)])]
        for name, act in (("the first look", lambda: None), ("the bridge started again", self.start_bridge),
                          ("the server started again", self.start_server)):
            with self.subTest(name):
                act()
                self.assertEqual(self.page(self.rivet)[0], expected)

    def test_a_bridge_from_before_shows_the_command_alone(self):
        self.begin()
        # Such a bridge does not look for shown pictures, so its answer names none.
        with patch.object(bridge, "shown_saved", lambda adapter, view: view):
            view = self.rivet.session.read()
            self.assertEqual(self.page(self.rivet), ([STEP], []))
        self.assertEqual((view["status"], view["send"]), ("Connected", True))


if __name__ == "__main__":
    unittest.main()
