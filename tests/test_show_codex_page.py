"""A picture that Codex showed, from the command to the record that the page gets: the real command as a child process, the
real bridge on its socket and the real session of the server.

All threads and records are invented, and every picture is made when the test runs."""

import base64
import os
import shutil
import socket
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room import codex_read_bridge as bridge
from parlor_room import pictures
from parlor_room.sessions import Session
from test_room_images import png
from test_show_codex import COMMAND, SHOWN, Chat
from test_transcript_codex import event

CAPTION = "The shelf"
STEP = ("tool", COMMAND, [])
PICTURE = ("picture", CAPTION, [png(1)])
REMOVED = ("picture", CAPTION, ["removed"])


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
        self.rivet, self.moss = [Chat(self, name, number) for number, name in enumerate(("rivet", "moss"), 7)]
        for chat in (self.rivet, self.moss):
            self.addCleanup(chat.stop)
        done = self.rivet.show(png(1), caption=CAPTION)
        self.assertTrue(SHOWN.fullmatch(done.stdout), done.stderr)
        self.rivet.record(self.rivet.command("call-1", COMMAND, done.stdout))
        self.moss.record(self.moss.said("note", done.stdout.strip()),
                         self.moss.command("call-1", "cat note.txt", done.stdout))

    def page(self, chat):
        """Each row that the page gets: its kind, its words and the bytes of its pictures; and the IDs of the pictures."""
        rows, found = chat.session.read()["events"], []
        self.assertEqual(len({row["id"] for row in rows}), len(rows), "each row has an ID of its own")
        names = [entry["id"] for row in rows for entry in row.get("pictures", [])]
        for row in rows:
            shown = ["removed" if entry["removed"] else self.store.open(chat.name, entry["id"], "kite")[1]
                     for entry in row.get("pictures", [])]
            # The shell around the command stands in the row as well.
            words = COMMAND if row["kind"] == "tool" and COMMAND in row["text"] else row["text"]
            found.append((row["kind"], words, shown))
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
            ("a second look", lambda: None, [STEP, PICTURE]),
            ("the bridge started again", self.start_bridge, [STEP, PICTURE]),
            ("the bridge started again and has no picture left", self.start_bridge_without_its_pictures, [STEP, PICTURE]),
            ("the server started again", self.start_server, [STEP, PICTURE]),
            ("both started again", self.start_both, [STEP, PICTURE]),
            ("the picture is 30 days old", self.wait_thirty_days, [STEP, REMOVED]),
        )
        for name, act, expected in cases:
            with self.subTest(name):
                self.begin()
                first, names = self.page(self.rivet)
                self.assertEqual(first, [STEP, PICTURE])
                act()
                self.assertEqual(self.page(self.rivet), (expected, names), "the first record stays")
                # The other session of the account says and prints the same line.
                self.assertEqual(self.page(self.moss)[1], [])

    def test_a_made_picture_and_a_shown_one_stand_each_at_its_own_row(self):
        self.begin()
        made = {"type": "ImageGeneration", "id": "made-1", "result": base64.b64encode(png(2)).decode()}
        self.rivet.record(self.rivet.said("between", "Now another one"),
                          event("item_completed", thread_id=self.rivet.thread, turn_id="turn-1", item=made))
        expected = [STEP, PICTURE, ("message", "Now another one", []), ("picture", "", [png(2)])]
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
