"""`parlor-room show` in a command of Codex: the real command as a child process, then the finished command item in
the saved record of its thread, read by the bridge on its real socket and by the session of the server.

Two threads of one account stand side by side, each with a bridge of its own and one picture folder for both. All
threads, records and pictures are invented."""

import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

from parlor_room import codex_read_bridge as bridge
from parlor_room import pictures
from parlor_room.local_socket import unix_server
from parlor_room.sessions import Session
from test_codex_adapter import ScriptedWebSocket
from test_room_images import png
from test_transcript_codex import encode, event, meta

ROOT = Path(__file__).resolve().parents[1]
SHOWN = re.compile(r"Shown in the chat: ([0-9a-f]{32})(?: (.*))?\n")
COMMAND = "parlor-room show shelf.png 'The shelf'"


class Chat:
    """One linked thread of Codex: its saved record, its bridge on a real socket and the session of the server."""

    def __init__(self, case, name, number):
        self.case, self.name, self.thread = case, name, str(UUID(int=number))
        self.path = case.home / "sessions" / f"{name}.jsonl"
        self.path.write_bytes(encode(meta(id=self.thread)))
        self.endpoint = case.home / f"{name}.sock"
        self.server = None
        self.start()
        self.session = Session(dict(id=name, provider="codex", label=name.title(), send=True,
                                    read_socket=str(self.endpoint), owner_uid=os.geteuid()))
        self.session.picture_store = case.store

    def start(self):
        """A new bridge for the thread: the first one, or the one after a restart. It knows only what the disk has."""
        self.stop()
        wire = ScriptedWebSocket(None)
        wire.return_thread, wire.settings, wire.status = self.thread, {"path": str(self.path)}, "idle"
        server = self.server = unix_server(self.endpoint, bridge.SnapshotRequest)
        server.caller_uid = os.geteuid()
        server.send_switch = lambda: True
        server.adapter = bridge.HealthCodexAdapter(self.case.home / "app.sock", self.thread, allow_send=True,
                                                   allow_controls=True)
        server.adapter._open = lambda: wire
        self.worker = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        self.worker.start()

    def stop(self):
        if self.server is None:
            return
        self.server.shutdown()
        self.worker.join(2)
        self.server.adapter.close()
        self.server.server_close()
        self.endpoint.unlink(missing_ok=True)
        self.server = None

    def show(self, data, folder=None, caption="The shelf"):
        """Run the real command as Codex runs it, with no gate above it; the finished process."""
        file = self.case.home / f"{self.name}.png"
        file.write_bytes(data)
        env = {**os.environ, pictures.FOLDER_VARIABLE: str(folder or self.case.own), "CODEX_THREAD_ID": self.thread}
        return subprocess.run([sys.executable, "-B", "-m", "parlor_room.show", str(file), caption], cwd=ROOT,
                              env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)

    def record(self, *rows):
        """Codex saves these records of the thread."""
        with self.path.open("ab") as out:
            for row in rows:
                out.write(encode(row))

    def command(self, name, words, output, *, wrap=True):
        """The finished command item of this thread, as Codex saves it."""
        command = ["/bin/bash", "-lc", words] if wrap else words
        return event("item_completed", thread_id=self.thread, turn_id="turn-1",
                     item={"type": "CommandExecution", "id": name, "command": command,
                           "status": "completed", "exit_code": 0, "aggregated_output": output})

    def said(self, name, text):
        """A message of the agent of this thread."""
        return event("item_completed", thread_id=self.thread, turn_id="turn-1",
                     item={"type": "AgentMessage", "id": name, "content": [{"type": "Text", "text": text}]})

    def pictures(self):
        """The bytes of every picture that the page of this chat shows now."""
        rows = self.session.read()["events"]
        return [self.case.store.open(self.name, entry["id"], "kite")[1]
                for row in rows for entry in row.get("pictures", [])]


@unittest.skipUnless(hasattr(socket, "SO_PEERCRED") and os.geteuid() > 0,
                     "needs SO_PEERCRED and an account that is not root")
class ShowCodexTests(unittest.TestCase):
    def chats(self):
        """Two threads of one account, Rivet and Moss, in a new folder with one picture folder for both."""
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.own = self.home / "own"
        (self.home / "sessions").mkdir()
        self.enterContext(patch.dict(os.environ, {"CODEX_HOME": str(self.home),
                                                  pictures.FOLDER_VARIABLE: str(self.own)}))
        self.store = pictures.Pictures(self.home)
        found = [Chat(self, name, number) for number, name in enumerate(("rivet", "moss"), 7)]
        for chat in found:
            self.addCleanup(chat.stop)
        return found

    def kept(self, done):
        """The ID of the line that a command printed after it kept its picture."""
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        line = SHOWN.fullmatch(done.stdout)
        self.assertTrue(line, done.stdout)
        return line[1]

    def test_only_the_thread_of_the_command_shows_its_picture(self):
        # (name, where the same line is pasted into the other thread, a restart of the bridge between the command
        #  and the item, an hour in which nobody binds the ID, whether the thread of the command shows the picture)
        cases = (
            ("the command, then the item", None, False, False, True),
            ("the line pasted into another thread before", "before", False, False, True),
            ("the line pasted into another thread after", "after", False, False, True),
            ("a restart between the two steps", None, True, False, True),
            ("an ID that nobody binds", None, False, True, False),
        )
        for name, pasted, restart, waited, shown in cases:
            with self.subTest(name):
                rivet, moss = self.chats()
                done = rivet.show(png(1))
                receipt = self.kept(done)
                # The other thread says the line, and prints it with a command of its own.
                paste = (moss.said("note", done.stdout.strip()), moss.command("call-1", "cat note.txt", done.stdout))
                if pasted == "before":
                    moss.record(*paste)
                    self.assertEqual(moss.pictures(), [])
                if restart:
                    rivet.start()
                if waited:
                    later = time.time() + pictures.WAITING_SECONDS + 1
                    pictures.Owner(self.own, clock=lambda: later).sweep()
                    self.assertEqual(list(self.own.glob(f"{receipt}.*")), [], "the picture is removed")
                rivet.record(rivet.command("call-1", COMMAND, done.stdout))
                expected = [png(1)] if shown else []
                self.assertEqual(rivet.pictures(), expected)
                if pasted == "after":
                    moss.record(*paste)
                self.assertEqual(moss.pictures(), [])
                # A bridge that starts again knows the binding from the disk, and still gives it to nobody else.
                for chat in (rivet, moss):
                    chat.start()
                self.assertEqual((rivet.pictures(), moss.pictures()), (expected, []))

    def test_command_recognition_preserves_shell_syntax(self):
        rivet, moss = self.chats()
        done = rivet.show(png(1), caption="|")
        self.kept(done)
        for number, command in enumerate((["printf", "-c", COMMAND], "parlor-room show ;true"), 1):
            with self.subTest(command=command):
                moss.record(moss.command(f"call-{number}", command, done.stdout, wrap=False))
                self.assertEqual(moss.pictures(), [])
        rivet.record(rivet.command("call-1", 'parlor-room show shelf.png "|"', done.stdout))
        self.assertEqual(rivet.pictures(), [png(1)])

    def test_success_line_among_other_output_does_not_bind(self):
        rivet, moss = self.chats()
        done = rivet.show(png(1))
        self.kept(done)
        moss.record(moss.command("call-1", COMMAND, "other output\n" + done.stdout))
        self.assertEqual(moss.pictures(), [])
        rivet.record(rivet.command("call-1", COMMAND, done.stdout))
        self.assertEqual(rivet.pictures(), [png(1)])

    def test_two_threads_at_once_show_each_its_own_picture(self):
        rivet, moss = self.chats()
        with ThreadPoolExecutor(2) as pool:
            first, second = pool.map(lambda pair: pair[0].show(pair[1]), ((rivet, png(1)), (moss, png(2))))
        self.assertNotEqual(self.kept(first), self.kept(second))
        # The same command, the same folder and the same item ID in both threads.
        rivet.record(rivet.command("call-1", COMMAND, first.stdout))
        moss.record(moss.command("call-1", COMMAND, second.stdout))
        self.assertEqual((rivet.pictures(), moss.pictures()), ([png(1)], [png(2)]))
        # A later item with the line of the other thread gets nothing: the ID is bound once.
        rivet.record(rivet.command("call-2", COMMAND, second.stdout))
        self.assertEqual((rivet.pictures(), moss.pictures()), ([png(1)], [png(2)]))

    def test_a_denied_write_ends_the_command_and_keeps_nothing(self):
        rivet, _ = self.chats()
        closed = self.home / "closed"
        closed.mkdir(mode=0o500)
        self.addCleanup(closed.chmod, 0o700)
        done = rivet.show(png(1), folder=closed / "pictures")
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(done.stdout, "")
        self.assertTrue(done.stderr.strip())
        self.assertEqual(list(closed.iterdir()), [], "nothing is kept")
        # With the permission, the same command keeps the picture.
        closed.chmod(0o700)
        self.kept(rivet.show(png(1), folder=closed / "pictures"))


if __name__ == "__main__":
    unittest.main()
