"""A long conversation reads as a short one: the saved file is the history, and its size refuses nothing.

The long files are sparse (a seek past the end): their size holds almost no disk blocks. Each one holds the rows of
`paired()` behind a hole, so the newest rows and the page before them are the recorded ones of test_codex_rollout.py.
The app-server of these tests has no call that lists items or turns, so a history read from Codex fails its test.
The last class keeps the deadlines of the light read."""

import contextlib
import errno
import json
import socket
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import parlor_room.codex_adapter_parts as parts
import test_codex_rollout as rollout
from parlor_room.codex_adapter import CodexAdapter
from parlor_room.codex_read_bridge import wire_json
from parlor_room.windows_codex import READ_METHODS, WindowsCodexAdapter, answer
from test_codex_adapter import ScriptedWebSocket, THREAD as KNOWN, completed
from test_codex_rollout import PairedHistory, shown
from test_transcript_codex import THREAD, encode, told

MOCK_SOCKET = Path("fixture.sock").resolve()
HISTORY = {"thread/items/list", "thread/turns/list"}
# The size from which a slow read once ended in a refusal. It is a number of these tests only.
OLD_LIMIT = 32 * 1024 * 1024
SIZES = (("as written", None), ("below the old limit", OLD_LIMIT - 1), ("the old limit", OLD_LIMIT),
         ("378 MB", 378 * 1000 * 1000), ("above 2 GiB", 2 * 1024 ** 3 + 1024 * 1024))


class LongChatTests(PairedHistory, unittest.TestCase):
    def stretch(self, size):
        """Give the rollout this many bytes: its first record, a hole, and then all its other records."""
        if size is None:
            self.path.write_bytes(self.data)
            return
        head, rest = self.data.split(b"\n", 1)
        self.path.write_bytes(head + b"\n")
        try:
            with self.path.open("r+b") as target:
                target.seek(size - len(rest) - 1)
                target.write(b"\n" + rest)
        except OSError as exc:
            if exc.errno != errno.EFBIG:
                raise
            self.skipTest("This host refuses a sparse file of this size")
        self.assertEqual(self.path.stat().st_size, size)

    def walk(self, remote):
        """Open, poll, page back, reconnect and send, and what the page saw of each."""
        adapter = self.connect(remote)
        first = adapter.snapshot()
        again = adapter.snapshot()
        older = adapter.earlier_page(first["generation"], first["earlier"])
        self.owner.close()
        back = adapter.snapshot()
        sent = adapter.send("next", back["generation"]), self.methods()[-1]
        with self.path.open("ab") as stream:
            stream.write(encode(told("next", "user", hours=0)))
        after = adapter.snapshot()
        seen = json.loads(self.session.snapshot())
        slow = json.loads(self.session.slow_snapshot())
        with patch.object(self.session.adapter, "snapshot", side_effect=RuntimeError("no answer")):
            held = self.session.read()
        self.assertFalse(HISTORY & set(self.methods()))
        self.assertTrue(all(view["send"] for view in (first, again, back, after, seen)))
        self.assertEqual((held["generation"], len(held["events"])), (seen["generation"], len(seen["events"])))
        return {"pages": [shown(first), shown(older)], "poll": shown(again), "reconnect": shown(back),
                "same": (again["generation"] == first["generation"], back["generation"] == first["generation"]),
                "sent": (*sent, [(row["role"], row["text"]) for row in after["events"][-1:]]),
                "states": [(view["status"], view["send"]) for view in (first, again, back, after, seen, slow, held)]}

    def test_each_size_reads_pages_reconnects_and_sends_as_a_short_chat(self):
        for remote in (False, True):
            short = None
            for name, size in SIZES:
                with self.subTest(name, remote=remote):
                    self.stretch(size)
                    found = self.walk(remote)
                    short = short or found
                    self.assertEqual(found["pages"], self.expected)
                    self.assertEqual((found["poll"], found["reconnect"]), (self.expected[0], self.expected[0]))
                    self.assertEqual(found["same"], (True, False))
                    self.assertEqual(found["sent"], ("turn", "turn/start", [("user", "next")]))
                    # No word and no switch of a view depends on the size of the file.
                    self.assertEqual(found["states"], short["states"])

    def test_the_windows_read_path_pages_each_size(self):
        for name, size in SIZES:
            with self.subTest(name), contextlib.closing(WindowsCodexAdapter(self.address, THREAD)) as owner:
                self.stretch(size)
                wire = ScriptedWebSocket(None)
                wire.return_thread, wire.status, wire.settings = THREAD, "idle", {"path": str(self.path)}
                owner._open = lambda: wire
                first = json.loads(answer(owner, b"snapshot\n"))
                request = dict(type="history", generation=first["generation"], before=first["earlier"])
                second = json.loads(answer(owner, wire_json(request) + b"\n"))
                self.assertEqual([shown(first), shown(second)], self.expected)
                self.assertFalse(first["send"])
                self.assertLessEqual({row["method"] for row in wire.writes}, READ_METHODS)

    def test_a_picture_send_in_a_long_chat_gets_its_receipt_from_the_saved_item(self):
        self.stretch(SIZES[-2][1])
        rollout.SavedHistory.test_picture_waits_for_the_saved_item(self)
        self.assertFalse(HISTORY & set(self.methods()))

    def test_an_unknown_record_and_a_stalled_read_ask_codex_for_no_history(self):
        for remote in (False, True):
            with self.subTest(remote=remote):
                self.stretch(SIZES[-2][1])
                adapter = self.connect(remote)
                known = adapter.snapshot()
                with self.path.open("ab") as stream:
                    stream.write(encode({"different": True}))
                unknown = adapter.snapshot()
                self.assertEqual(shown(unknown), self.expected[0])
                self.assertNotEqual(unknown["status"], known["status"])
                self.assertTrue(unknown["send"])
                self.wire.outcomes["thread/read"] = "lost"
                stalled = adapter.snapshot()
                self.assertFalse(stalled["send"])
                self.assertNotEqual(stalled["status"], unknown["status"])
                self.assertFalse(HISTORY & set(self.methods()))


class DeadlineTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_a_read_with_no_time_left_does_not_open_the_connection(self):
        # A read that begins with no time left does not try to open: it is a timeout of that read before the ask goes
        # out, and no connection is opened for it.
        with patch("parlor_room.codex_adapter.UnixWebSocket", side_effect=ScriptedWebSocket) as built:
            adapter = CodexAdapter(MOCK_SOCKET, KNOWN, allow_send=True)
            self.addCleanup(adapter.close)
            with self.assertRaises(RuntimeError) as caught:
                adapter._status(deadline=time.monotonic() - 1)
        built.assert_not_called()
        self.assertIsInstance(caught.exception.__cause__, TimeoutError, "it is a timeout of that read")

    def test_an_opening_that_hangs_ends_with_the_time_of_the_read(self):
        # The real transport against a server that takes the connection and never answers the upgrade. The opening is
        # a part of the time of the read, so it ends long before the seconds that an opening may take by itself.
        path = self.folder / "silent.sock"
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
            server.bind(str(path))
            server.listen()
            adapter = CodexAdapter(path, KNOWN)
            self.addCleanup(adapter.close)
            begun = time.monotonic()
            with self.assertRaises(RuntimeError) as caught:
                adapter._status(deadline=begun + 0.2)
            self.assertLess(time.monotonic() - begun, parts.OPEN_SECONDS / 2)
        self.assertIsInstance(caught.exception.__cause__, TimeoutError)

    def test_a_list_that_does_not_come_leaves_time_for_the_status(self):
        fake = ScriptedWebSocket(str(MOCK_SOCKET))
        fake.status = "idle"
        fake.next_read_events = [completed({"id": "one", "type": "agentMessage", "text": "Hello"})]
        adapter = CodexAdapter(MOCK_SOCKET, KNOWN, allow_send=True)
        self.addCleanup(adapter.close)
        self.enterContext(patch("parlor_room.codex_adapter.UnixWebSocket", return_value=fake))
        receive = fake.receive

        def slow(deadline):
            if fake.writes[-1]["method"] == "model/list":
                time.sleep(max(0, deadline - time.monotonic()))
                raise TimeoutError("App-server response timed out")
            return receive(deadline)

        fake.receive = slow
        with (patch("parlor_room.codex_adapter.SNAPSHOT_SECONDS", 1),
              patch("parlor_room.codex_adapter.RECOVERY_SECONDS", 0.5)):
            view = adapter.snapshot()
        self.assertEqual(sum(row.get("method") == "model/list" for row in fake.writes), 1)
        self.assertEqual((view["status"], view["send"]), ("Connected", True))
        self.assertEqual([row["id"] for row in view["events"]], ["one"])


if __name__ == "__main__":
    unittest.main()
