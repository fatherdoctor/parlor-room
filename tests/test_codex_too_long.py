"""A conversation too long to read: one deadline for the whole history walk, and the size of the rollout as the
verdict. The temp files below are sparse (`truncate`): their size holds zero disk blocks. The table covers the
cold timeout, several slow pages past the deadline, the bounded verdict and its expiry, and every look that keeps
the result of today. `tests/test_codex_read_bridge.py` carries the rows the card asks for across the bridge: the
cold sentence, several slow pages past the deadline, and the expiry retry that restores Send."""

import json
import os
import socket
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import parlor_room.codex_adapter_parts as parts
from parlor_room.codex_adapter import (CodexAdapter, MAX_FRAME, TOO_LARGE_TEXT, TOO_LONG_BYTES, TOO_LONG_SECONDS,
                                       TOO_LONG_STATUS)
from parlor_room.sessions import Session
from test_codex_adapter import ScriptedWebSocket, THREAD

MOCK_SOCKET = Path("fixture.sock").resolve()
# The walk's one deadline in the tests: short enough for a slow fake to pass it, long enough for a fast one.
SHORT = 0.1
# One message of a warm conversation, kept by a failed history read.
MESSAGE = {"turnId": "turn-1", "item": {"id": "one", "type": "agentMessage", "text": "Hello"}}
# Eighty-five messages: three pages of forty, forty and five, so several slow pages pass the deadline together.
PAGES = [{"turnId": "turn-1", "item": {"id": f"m-{n}", "type": "agentMessage", "text": f"Line {n}"}}
         for n in range(85)]
# The rows of the table: (name, the kwargs of `stand`, what the snapshot holds or raises).
ROWS = (
    ("a cold history timeout on a rollout of the limit",
     {"rollout": TOO_LONG_BYTES, "hang": True}, "sentence"),
    ("several slow pages past the deadline",
     {"rollout": TOO_LONG_BYTES, "delay": 0.1, "history": PAGES, "seconds": 0.25}, "sentence"),
    ("a timeout with the first light read failed",
     {"rollout": TOO_LONG_BYTES, "hang": True, "read_fails_from": 1},
     {"status": "Codex unavailable", "send": False, "events": [], "generation": False}),
    ("a timeout whose second light read failed",
     {"rollout": TOO_LONG_BYTES, "hang": True, "warm": True, "read_fails_from": 3},
     {"status": "Working", "send": True, "events": ["one"]}),
    ("a smaller file",
     {"rollout": TOO_LONG_BYTES - 1, "hang": True},
     {"status": "Working", "send": True, "events": []}),
    ("a symlink",
     {"rollout": "symlink", "hang": True},
     {"status": "Working", "send": True, "events": []}),
    ("a denied look",
     {"rollout": "denied", "hang": True},
     {"status": "Working", "send": True, "events": []}),
    ("a timeout with no rollout path keeps today",
     {"hang": True},
     {"status": "Working", "send": True, "events": []}),
    # A single item over the frame limit is not a long conversation: the walk still reads it, one item at a time,
    # and keeps its short notice. The payload is heavy, so this row keeps the real walk deadline rather than the
    # slowness one, and the notice carries the item's own ID because the single-item recovery reads it back.
    ("one item over the frame limit keeps its notice",
     {"history": [{"turnId": "turn-1",
                   "item": {"id": "huge", "type": "imageGeneration",
                            "result": "x" * (MAX_FRAME + 1_000_000)}}], "seconds": 4},
     {"status": "Working", "send": True, "events": ["huge"], "notice": TOO_LARGE_TEXT}),
)


def make_sparse(folder, name, size):
    """A file of `size` bytes with zero disk blocks, and the path of it."""
    path = folder / name
    with open(path, "wb") as target:
        target.truncate(size)
    if getattr(os.stat(path), "st_blocks", 0) != 0:
        raise unittest.SkipTest("Temporary storage does not support sparse files")
    return str(path)


class SlowHistory(ScriptedWebSocket):
    """A conversation whose history is slow. The first items ask can hang until its deadline, and each items ask
    sleeps before its deadline check, so several slow pages together can pass the walk's one deadline. The light
    read can fail from a given ask on. `clock` is the monotonic clock an ask compares its deadline with."""
    clock = staticmethod(time.monotonic)
    delay = 0.0
    hang = False
    reads = 0
    read_fails_from = None

    def send(self, message):
        if message.get("method") == "thread/read":
            self.reads += 1
            if self.read_fails_from is not None and self.reads >= self.read_fails_from:
                return  # No answer: the light read fails.
        super().send(message)

    def receive(self, deadline, *, item_reply=None):
        method = self.writes[-1].get("method") if self.writes else None
        if method == "thread/items/list":
            if self.hang:
                while self.clock() < deadline:
                    time.sleep(0.005)
                raise TimeoutError("App-server response timed out")
            if self.delay:
                time.sleep(self.delay)
                if self.clock() >= deadline:
                    raise TimeoutError("App-server response timed out")
        return super().receive(deadline, item_reply=item_reply)


def rollout_clock():
    """A fake monotonic clock that keeps real time and one offset, for every clock that reads the verdict or the
    walk deadline. Returns `(fake_time, clock, offset)`; advancing `offset[0]` past `TOO_LONG_SECONDS` expires the
    verdict while the hang keeps working, because the clock still keeps real time."""
    offset = [0.0]
    clock = lambda: time.monotonic() + offset[0]
    return SimpleNamespace(monotonic=clock, time=time.time, sleep=time.sleep), clock, offset


class TooLongTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def rollout(self, kind):
        """The path of the row's rollout: a sparse file of a given size in bytes, a symlink to one, a look that
        fails, or none."""
        if kind is None:
            return None
        if isinstance(kind, int):
            return make_sparse(self.folder, "rollout.jsonl", kind)
        if kind == "denied":
            path = make_sparse(self.folder, "denied.jsonl", TOO_LONG_BYTES)
            lstat = os.lstat

            def inspect(name, *args, **kwargs):
                if name == path:
                    raise PermissionError(name)
                return lstat(name, *args, **kwargs)

            self.enterContext(patch.object(os, "lstat", side_effect=inspect))
            return path
        target = make_sparse(self.folder, "rollout.jsonl", TOO_LONG_BYTES)
        if kind == "symlink":
            link = self.folder / "link.jsonl"
            link.symlink_to(target)
            return str(link)
        return target

    def stand(self, *, rollout=None, hang=False, delay=0.0, warm=False, history=None, read_fails_from=None):
        """One adapter on one fake provider with the row's rollout; a warm read first when the row asks for one.
        Returns `(adapter, fake)`, and `adapter.snapshot()` gives the view of the row."""
        fake = SlowHistory(str(MOCK_SOCKET))
        vars(fake).update(hang=hang, delay=delay, read_fails_from=read_fails_from, history=history or [],
                          settings={"path": self.rollout(rollout)} if rollout is not None else {})
        adapter = CodexAdapter(MOCK_SOCKET, THREAD, allow_send=True, legacy_history=True)
        self.addCleanup(adapter.close)
        self.enterContext(patch("parlor_room.codex_adapter.UnixWebSocket", return_value=fake))
        if warm:
            fake.hang, fake.delay = False, 0.0  # The warm read is healthy; the row's slowness starts after it.
            fake.history = [MESSAGE]
            adapter.snapshot()
            fake.history = history or fake.history
            fake.hang, fake.delay = hang, delay
        return adapter, fake

    @staticmethod
    def asks(fake, method):
        return sum(1 for row in fake.writes if row.get("method") == method)

    def test_one_table(self):
        for name, given, wanted in ROWS:
            with self.subTest(name):
                seconds = dict(given).pop("seconds", SHORT)
                with patch.object(parts, "HISTORY_SECONDS", seconds):
                    adapter, fake = self.stand(**{key: value for key, value in given.items() if key != "seconds"})
                    view = adapter.snapshot()
                    if wanted == "sentence":
                        self.assertEqual(view["status"], TOO_LONG_STATUS)
                        self.assertIs(view["send"], False)
                        self.assertEqual(view["events"], [], "a cold verdict keeps the rows of today, which are none")
                        self.assertIsInstance(view["generation"], str)
                    else:
                        self.assertEqual(view["status"], wanted["status"])
                        self.assertIs(view["send"], wanted["send"])
                        self.assertEqual([row["id"] for row in view["events"]], wanted["events"])
                        if "notice" in wanted:
                            self.assertIn(wanted["notice"], [row["text"] for row in view["events"]])
                        if wanted.get("generation", True):
                            self.assertIsInstance(view["generation"], str)
                        else:
                            self.assertIsNone(view["generation"])

    def test_an_ask_past_the_deadline_is_a_timeout_before_it_goes_out(self):
        # The walk's one deadline has already passed when the first history ask begins, so that ask is a timeout of
        # the walk before it even goes out: no items/list reaches the connection, the light read still answers, and a
        # rollout of the limit still earns the too-long verdict. This pins the pre-send deadline check in `_call`: the
        # fake ignores the deadline while answering, so without the check the ask would go out and an empty history
        # would come back, leaving the conversation "Working" with no verdict.
        with patch.object(parts, "HISTORY_SECONDS", -1):
            adapter, fake = self.stand(rollout=TOO_LONG_BYTES)
            view = adapter.snapshot()
            self.assertEqual(self.asks(fake, "thread/items/list"), 0,
                             "an ask that begins past the deadline is a timeout before the ask goes out")
            self.assertEqual(view["status"], TOO_LONG_STATUS)
            self.assertIs(view["send"], False)

    def test_a_read_with_no_time_left_does_not_open_the_connection(self):
        # A read that begins with no time left does not try to open: it is a timeout of that read before the ask goes
        # out, and no connection is opened for it.
        built = []

        def build(path, owner_uid=None):
            fake = SlowHistory(path)
            vars(fake).update(settings={"path": self.rollout(TOO_LONG_BYTES)})
            built.append(fake)
            return fake

        with patch("parlor_room.codex_adapter.UnixWebSocket", side_effect=build):
            adapter = CodexAdapter(MOCK_SOCKET, THREAD, allow_send=True)
            self.addCleanup(adapter.close)
            with self.assertRaises(RuntimeError) as caught:
                adapter._status(deadline=time.monotonic() - 1)
        self.assertEqual(built, [], "a read with no time left must not open the connection")
        self.assertIsInstance(caught.exception.__cause__, TimeoutError, "it is a timeout of that read")

    def test_an_opening_that_hangs_ends_with_the_time_of_the_read(self):
        # The real transport against a server that takes the connection and never answers the upgrade. The opening is
        # a part of the time of the read, so it ends long before the seconds that an opening may take by itself.
        path = self.folder / "silent.sock"
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
            server.bind(str(path))
            server.listen()
            adapter = CodexAdapter(path, THREAD)
            self.addCleanup(adapter.close)
            begun = time.monotonic()
            with self.assertRaises(RuntimeError) as caught:
                adapter._status(deadline=begun + 0.2)
            self.assertLess(time.monotonic() - begun, parts.OPEN_SECONDS / 2)
        self.assertIsInstance(caught.exception.__cause__, TimeoutError)

    def test_an_immediate_repeat_makes_no_history_call(self):
        with patch.object(parts, "HISTORY_SECONDS", SHORT):
            adapter, fake = self.stand(rollout=TOO_LONG_BYTES, hang=True)
            fake.status = "idle"
            first = adapter.snapshot()
            self.assertEqual(first["status"], TOO_LONG_STATUS)
            self.assertGreaterEqual(self.asks(fake, "thread/items/list"), 1)
            start = len(fake.writes)
            again = adapter.snapshot()
            self.assertEqual(again["status"], TOO_LONG_STATUS)
            self.assertIs(again["send"], False)
            self.assertEqual([call["method"] for call in fake.writes[start:]], ["thread/read"])

    def test_a_new_path_clears_the_verdict_at_once(self):
        # The verdict stands for one thread and path. A different rollout path clears it at once, so the history
        # retries on the new path instead of the light read alone carrying the old verdict.
        with patch.object(parts, "HISTORY_SECONDS", SHORT):
            adapter, fake = self.stand(rollout=TOO_LONG_BYTES, hang=True)
            self.assertEqual(adapter.snapshot()["status"], TOO_LONG_STATUS)
            items = self.asks(fake, "thread/items/list")
            moved = make_sparse(self.folder, "moved.jsonl", TOO_LONG_BYTES)
            fake.settings = {"path": moved}
            view = adapter.snapshot()
            self.assertEqual(view["status"], TOO_LONG_STATUS, "the new path is large too, so it is still too long")
            self.assertGreater(self.asks(fake, "thread/items/list"), items,
                               "a new path clears the verdict and retries the history")

    def test_a_file_below_the_limit_clears_the_verdict_at_once(self):
        # The same path holding a file below the limit clears the verdict at once: until it expires only the light
        # read and the size check run, and a size check that no longer says "too long" ends the verdict.
        with patch.object(parts, "HISTORY_SECONDS", SHORT):
            adapter, fake = self.stand(rollout=TOO_LONG_BYTES, hang=True)
            self.assertEqual(adapter.snapshot()["status"], TOO_LONG_STATUS)
            items = self.asks(fake, "thread/items/list")
            with open(fake.settings["path"], "wb") as target:
                target.truncate(1024)
            fake.hang, fake.history = False, [MESSAGE]
            view = adapter.snapshot()
            self.assertEqual(view["status"], "Working", "the verdict cleared and a healthy read shows the conversation")
            self.assertGreater(self.asks(fake, "thread/items/list"), items,
                               "a file below the limit clears the verdict and retries the history")
            self.assertIsNone(adapter._too_long, "a file below the limit leaves no verdict")

    def test_a_history_failure_that_is_not_a_timeout_keeps_today(self):
        # Only a timeout of the walk is this verdict. A history read that fails for another reason - here the app
        # server never answers the items ask, so the connection drops on a plain OSError, not a timeout - is not a
        # long conversation. The rollout is over the limit and the second light read answers, yet the result stays
        # today's: the cause of the failure decides, not the size alone.
        with patch.object(parts, "HISTORY_SECONDS", SHORT):
            adapter, fake = self.stand(rollout=TOO_LONG_BYTES)
            fake.outcomes = {"thread/items/list": "lost"}
            view = adapter.snapshot()
            self.assertEqual(view["status"], "Working", "a failure that is not a timeout is never the verdict")
            self.assertIs(view["send"], True)

    def test_a_too_long_snapshot_offers_no_control(self):
        # The too-long snapshot is the sentence, the kept rows, send off and the generation - nothing else. The walk
        # that ended in a timeout never reached the turn in progress, so a Stop control would carry no token anyway.
        # The same thread read healthily does offer one, so the guard is about the verdict and not about controls.
        with patch.object(parts, "HISTORY_SECONDS", SHORT):
            adapter, fake = self.stand(rollout=TOO_LONG_BYTES, hang=True)
            adapter.allow_controls = True
            self.assertNotIn("controls", adapter.snapshot(),
                             "a too-long snapshot carries no control")
            fake.hang = False
            fake.history = [MESSAGE]
            fake.settings = {"path": make_sparse(self.folder, "small.jsonl", 1024)}
            self.assertIn("controls", adapter.snapshot(), "a healthy read of the same thread offers its control")

    def test_a_retry_after_the_expiry_on_the_same_unchanged_file(self):
        with patch.object(parts, "HISTORY_SECONDS", SHORT):
            adapter, fake = self.stand(rollout=TOO_LONG_BYTES, hang=True)
            self.assertEqual(adapter.snapshot()["status"], TOO_LONG_STATUS)
            turns, items = self.asks(fake, "thread/turns/list"), self.asks(fake, "thread/items/list")
            fake_time, clock, offset = rollout_clock()
            self.enterContext(patch("parlor_room.codex_adapter.time", fake_time))
            self.enterContext(patch("parlor_room.codex_adapter_parts.time", fake_time))
            self.enterContext(patch.object(SlowHistory, "clock", staticmethod(clock)))
            # Still inside the bounded interval: the verdict stands and no history call runs.
            self.assertEqual(adapter.snapshot()["status"], TOO_LONG_STATUS)
            self.assertEqual((self.asks(fake, "thread/turns/list"), self.asks(fake, "thread/items/list")),
                             (turns, items))
            # Past it: the history retries on the same unchanged file, and a healthy read restores the normal view.
            offset[0] = TOO_LONG_SECONDS + 1
            fake.hang, fake.history = False, [MESSAGE]
            view = adapter.snapshot()
            self.assertEqual(view["status"], "Working")
            self.assertIs(view["send"], True)
            self.assertEqual([row["id"] for row in view["events"]], ["one"])
            self.assertGreater(self.asks(fake, "thread/items/list"), items)

    def test_a_retry_that_times_out_again_renews_the_verdict(self):
        with patch.object(parts, "HISTORY_SECONDS", SHORT):
            adapter, fake = self.stand(rollout=TOO_LONG_BYTES, hang=True)
            self.assertEqual(adapter.snapshot()["status"], TOO_LONG_STATUS)
            items = self.asks(fake, "thread/items/list")
            fake_time, clock, offset = rollout_clock()
            self.enterContext(patch("parlor_room.codex_adapter.time", fake_time))
            self.enterContext(patch("parlor_room.codex_adapter_parts.time", fake_time))
            self.enterContext(patch.object(SlowHistory, "clock", staticmethod(clock)))
            offset[0] = TOO_LONG_SECONDS + 1
            view = adapter.snapshot()
            self.assertEqual(view["status"], TOO_LONG_STATUS)
            self.assertGreater(self.asks(fake, "thread/items/list"), items)
            renewed = self.asks(fake, "thread/items/list")
            again = adapter.snapshot()
            self.assertEqual((again["status"], again["send"]), (TOO_LONG_STATUS, False))
            self.assertEqual(self.asks(fake, "thread/items/list"), renewed, "the renewed verdict stands")

    def test_the_session_keeps_the_sentence_the_events_and_the_generation(self):
        session = Session({"id": "demo", "label": "Demo", "provider": "codex", "socket": str(MOCK_SOCKET),
                           "thread": THREAD, "send": True})
        session.adapter._legacy = True  # Exercise the temporary RPC reader with a path.
        fake = SlowHistory(str(MOCK_SOCKET))
        vars(fake).update(history=[MESSAGE])
        self.enterContext(patch("parlor_room.codex_adapter.UnixWebSocket", return_value=fake))
        with patch.object(parts, "HISTORY_SECONDS", SHORT):
            session.refreshed = 0
            first = json.loads(session.snapshot())
            self.assertEqual(first["status"], "Working")
            self.assertEqual([row["id"] for row in first["events"]], ["one"])
            vars(fake).update(hang=True, settings={"path": make_sparse(self.folder, "rollout.jsonl",
                                                                      TOO_LONG_BYTES)})
            session.refreshed = 0
            second = json.loads(session.snapshot())
            self.assertEqual(second["status"], TOO_LONG_STATUS)
            self.assertIs(second["send"], False)
            self.assertEqual([row["id"] for row in second["events"]], ["one"], "the shown events stay")
            self.assertEqual(second["generation"], first["generation"], "the generation stays")
            slow = json.loads(session.slow_snapshot())
            self.assertEqual(slow["status"], TOO_LONG_STATUS, "a known too-long status is not 'Provider is slow.'")
            self.assertEqual(slow["generation"], first["generation"])
            # A read that fails after the verdict keeps the sentence, the events and the generation.
            vars(fake).update(read_fails_from=fake.reads + 1)
            held = session.read()
            self.assertEqual(held["status"], TOO_LONG_STATUS)
            self.assertEqual([row["id"] for row in held["events"]], ["one"])
            self.assertEqual(held["generation"], first["generation"])
            # The next light read answers over a new connection. The verdict still stands, so no history call can
            # bring the rows back: the kept ones and their generation stay.
            vars(fake).update(read_fails_from=None)
            items = self.asks(fake, "thread/items/list")
            back = session.read()
            self.assertEqual(self.asks(fake, "thread/items/list"), items)
            self.assertEqual(back["status"], TOO_LONG_STATUS)
            self.assertEqual([row["id"] for row in back["events"]], ["one"])
            self.assertEqual(back["generation"], first["generation"])

    def test_a_list_that_does_not_come_leaves_time_for_the_status(self):
        adapter, fake = self.stand(history=[MESSAGE])
        fake.status = "idle"
        receive = fake.receive

        def slow(deadline, **options):
            if fake.writes[-1]["method"] == "model/list":
                time.sleep(max(0, deadline - time.monotonic()))
                raise TimeoutError("App-server response timed out")
            return receive(deadline, **options)

        fake.receive = slow
        with (patch("parlor_room.codex_adapter.SNAPSHOT_SECONDS", 1),
              patch("parlor_room.codex_adapter.RECOVERY_SECONDS", 0.5)):
            view = adapter.snapshot()
        self.assertEqual(self.asks(fake, "model/list"), 1)
        self.assertEqual((view["status"], view["send"]), ("Connected", True))
        self.assertEqual([row["id"] for row in view["events"]], ["one"])


if __name__ == "__main__":
    unittest.main()
