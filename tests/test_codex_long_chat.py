"""A long Codex conversation answers its newest part inside the time a caller waits, and a kept copy stays bound
to its own conversation. Every item, turn and thread is invented; no real app-server and no real conversation."""

import io
import time
import unittest
from unittest.mock import patch

from parlor_room.codex_adapter import (MAX_EVENTS, MAX_FRAME, MAX_HISTORY_PAGES, UnixWebSocket, CodexAdapter)
from test_codex_adapter import MOCK_SOCKET, ScriptedWebSocket, THREAD


PAGE_WAIT = 0.002  # the stand-in app-server's wait per history page, standing in for one slow page of a huge file
BIG_TEXT = "x" * 450_000  # one item: too large for a ten-item page, yet it fits a single-item page on its own


def rows_over_frame(rows):
    """A cheap stand-in for the length of a serialised items page. The text the rows carry decides whether the page
    would cross the frame limit, so a test can ask for the smaller pages without building megabytes of JSON."""
    total = 64
    for row in rows:
        if not isinstance(row, dict):
            continue
        item = row.get("item")
        if not isinstance(item, dict):
            continue
        total += 96
        for key in ("text", "result", "command", "aggregatedOutput", "content"):
            value = item.get(key)
            if isinstance(value, str):
                total += len(value)
    return total > MAX_FRAME


class SlowAppServer(ScriptedWebSocket):
    """The fake app-server of the adapter tests. Every history page answers after a short wait, as one page of a
    very large conversation file does, so a walk over the whole file would pay that wait once per page. An items
    page that would cross the frame limit answers as one over the limit without its body, which is what makes the
    adapter fall back to a smaller page, exactly as a real over-limit frame does."""

    clock = 0  # the seconds of an invented clock, which each history page moves on by `page_seconds`
    page_seconds = 0
    turn_seconds = 0  # what a page of turns takes more: the app-server can read the whole file for each one

    def receive(self, deadline, *, item_reply=None):
        method = self.writes[-1].get("method") if self.writes else None
        if method in {"thread/items/list", "thread/turns/list"}:
            self.clock += self.page_seconds
        if method == "thread/turns/list":
            self.clock += self.turn_seconds
        if method == "thread/items/list" and item_reply is None and self.responses:
            params = self.writes[-1].get("params", {})
            limit = params.get("limit")
            if isinstance(limit, int) and limit > 1:
                try:
                    start = int(str(params.get("cursor", "0")).removeprefix("at-"))
                except ValueError:
                    start = 0
                if rows_over_frame(self.history[start:start + limit]):
                    self.responses.popleft()
                    time.sleep(PAGE_WAIT)
                    frame = io.BytesIO(b"\x81\x7f" + (MAX_FRAME + 1).to_bytes(8, "big"))
                    transport = object.__new__(UnixWebSocket)
                    transport._take = lambda length, _: frame.read(length)
                    return transport.receive(deadline)
        if method in {"thread/items/list", "thread/turns/list"}:
            time.sleep(PAGE_WAIT)
        return super().receive(deadline, item_reply=item_reply)


class LongChatTests(unittest.TestCase):
    def setUp(self):
        self.socket = SlowAppServer("/unused")
        self.replace = patch("parlor_room.codex_adapter.UnixWebSocket", return_value=self.socket)
        self.replace.start()
        self.addCleanup(self.replace.stop)
        # The history read sees the invented clock only, so the speed of the computer decides no test.
        clock = self.enterContext(patch("parlor_room.codex_adapter_parts.time", wraps=time))
        clock.monotonic.side_effect = lambda: self.socket.clock
        self.adapter = CodexAdapter(MOCK_SOCKET, THREAD)
        self.addCleanup(self.adapter.close)

    def page_calls(self, method):
        return [message for message in self.socket.writes if message.get("method") == method]

    def long_chat(self, count):
        """`count` items, newest first, one item per turn, and no turn start times at all: the shape a very large
        conversation file has when the app-server does not report when each turn began, so the walk of the newest
        part never meets a turn older than the floor and would otherwise reach the end of the file."""
        self.socket.turns = []
        self.socket.history = [
            {"turnId": str(i), "item": {"id": f"item-{i}", "type": "agentMessage", "text": f"reply {i}"}}
            for i in range(count)]

    def test_a_long_conversation_reads_only_its_newest_part(self):
        # Conversations far longer than the page budget: the read must walk exactly the budget instead of the end
        # of the file, keep the newest MAX_EVENTS items, and hand the oldest kept item on as the page's position,
        # so the next page starts just past it. Each case is longer than the budget in pages (40 items a page).
        oldest = f"item-{MAX_EVENTS - 1}"
        for name, count in (("four thousand items", 4000), ("six thousand items", 6000),
                            ("eight thousand items", 8000)):
            with self.subTest(name):
                self.adapter.close()
                self.socket.writes.clear()
                self.long_chat(count)
                view = self.adapter.snapshot()
                self.assertEqual(len(self.page_calls("thread/items/list")), MAX_HISTORY_PAGES,
                                 "the read walks the page budget, not the whole conversation")
                self.assertEqual(len(view["events"]), MAX_EVENTS, "the newest MAX_EVENTS items are kept")
                self.assertEqual(view["events"][-1]["id"], "item-0", "the newest item is shown")
                self.assertEqual(view["events"][0]["id"], oldest, "the oldest kept item is shown")
                self.assertEqual(view["earlier"], oldest, "the oldest kept item is the page's position")

    def slow_chat(self, age, count=4000):
        self.socket.page_seconds = 1
        self.socket.turns = [{"id": "turn-1", "startedAt": int(time.time()) - age}]
        self.socket.history = [
            {"turnId": "turn-1", "item": {"id": f"item-{i}", "type": "agentMessage", "text": f"reply {i}"}}
            for i in range(count)]

    def test_slow_pages_end_the_read_in_time_and_the_next_page_goes_on(self):
        self.slow_chat(age=60)
        view = self.adapter.snapshot()
        self.assertLessEqual(self.socket.clock, 5)
        self.assertEqual(view["events"][-1]["id"], "item-0")
        self.assertEqual(view["events"][0]["id"], view["earlier"])
        page = self.adapter.earlier_page(view["generation"], view["earlier"])
        self.assertEqual(page["events"][-1]["id"], f"item-{len(view['events'])}", "no item is left out")

    def test_a_slow_read_gives_no_position_that_cannot_be_read(self):
        for name, age, count in (("older than a week", 8 * 86400, 4000), ("nothing is older", 60, 40)):
            with self.subTest(name):
                self.adapter.close()
                self.slow_chat(age, count)
                self.socket.page_seconds = 4
                self.assertNotIn("earlier", self.adapter.snapshot())

    def test_a_turn_deep_in_a_slow_list_is_asked_again(self):
        self.slow_chat(age=60, count=1)
        self.socket.turns = [{"id": f"other-{i}"} for i in range(1000)] + self.socket.turns
        first = self.adapter.snapshot()
        self.assertLessEqual(self.socket.clock, 5)
        self.assertNotIn("timestamp", first["events"][0])
        self.socket.page_seconds = 0
        self.assertIn("timestamp", self.adapter.snapshot()["events"][0])

    def test_a_slow_list_of_turns_is_read_once_and_the_page_shows_the_same(self):
        now = int(time.time())
        self.socket.turn_seconds = 3.5
        self.socket.turns = [{"id": str(i), "status": "completed", "startedAt": now - 60 - i} for i in range(MAX_EVENTS)]
        self.socket.history = [
            {"turnId": str(i), "item": {"id": f"item-{i}", "type": "agentMessage", "text": f"reply {i}"}}
            for i in range(MAX_EVENTS)]
        # The second read has a newer turn: it must show at once.
        for name, begun in (("first", now - 20), ("second", now - 10)):
            with self.subTest(name):
                self.socket.turns.insert(0, {"id": name, "status": "inProgress", "startedAt": begun})
                self.socket.history.insert(0, {"turnId": name, "item": {
                    "id": f"item-{name}", "type": "agentMessage", "text": name}})
                self.socket.clock = 0
                self.socket.writes.clear()
                view = self.adapter.snapshot()
                self.assertEqual(len(self.page_calls("thread/turns/list")), 1)
                self.assertLessEqual(self.socket.clock, 5)
                self.assertEqual(view["turn_started_at"], begun)
                self.assertEqual(view["events"][-1]["id"], f"item-{name}")
                self.assertGreaterEqual(len(view["events"]), MAX_EVENTS)
                self.assertTrue(all("timestamp" in row for row in view["events"]))

    def test_a_read_that_got_no_answer_in_time_keeps_the_view_and_waits_for_no_other(self):
        self.long_chat(3)
        first = self.adapter.snapshot()
        self.socket.clock, self.socket.page_seconds = 0, 5
        self.socket.outcomes = {"thread/items/list": "lost"}
        view = self.adapter.snapshot()
        self.assertEqual([view[key] for key in ("status", "generation", "events")],
                         [first[key] for key in ("status", "generation", "events")])
        self.assertLessEqual(self.socket.clock, 5)

    def test_a_change_of_the_newest_turn_shows_at_the_next_read(self):
        self.long_chat(4000)
        first = self.adapter.snapshot()
        self.assertEqual(first["events"][-1]["text"], "reply 0")
        # The newest turn changes; the next read must show the change, not a kept copy of the previous read.
        self.socket.history[0]["item"]["text"] = "reply changed"
        self.socket.writes.clear()
        second = self.adapter.snapshot()
        self.assertEqual(second["events"][-1]["text"], "reply changed")
        self.assertLessEqual(len(self.page_calls("thread/items/list")), MAX_HISTORY_PAGES)

    def test_a_kept_copy_never_shows_a_turn_of_another_conversation(self):
        self.long_chat(4000)
        first = self.adapter.snapshot()
        self.assertEqual(len(first["events"]), MAX_EVENTS, "the kept copy holds the newest part only")
        self.assertEqual(first["earlier"], f"item-{MAX_EVENTS - 1}", "the kept copy hands on its oldest item")
        # The app-server now serves a different conversation. The adapter must show neither the kept turns of
        # the first one nor the rows of the foreign one.
        self.socket.return_thread = "another-conversation"
        self.socket.history = [{"item": {"id": "foreign", "type": "agentMessage", "text": "foreign"}}]
        self.socket.turns = []
        view = self.adapter.snapshot()
        self.assertEqual(view["events"], [])

    def test_the_newest_part_is_not_cut_when_each_item_needs_its_own_page(self):
        # Items over the frame limit make the app-server answer one item per page. The newest part is MAX_EVENTS
        # items, so it needs up to MAX_EVENTS pages; the budget must reach them, or the snapshot would show fewer
        # items than the same conversation showed before the budget was added.
        self.socket.turns = []
        self.socket.history = [
            {"turnId": str(i), "item": {"id": f"item-{i}", "type": "agentMessage", "text": BIG_TEXT}}
            for i in range(MAX_EVENTS + 12)]
        view = self.adapter.snapshot()
        self.assertEqual(len(view["events"]), MAX_EVENTS, "every one of the newest MAX_EVENTS items is shown")
        self.assertEqual(view["events"][-1]["id"], "item-0", "the newest item is shown")
        self.assertEqual(view["events"][0]["id"], f"item-{MAX_EVENTS - 1}", "the oldest kept item is shown")
        self.assertEqual(view["earlier"], f"item-{MAX_EVENTS - 1}", "the oldest kept item is the page's position")

    def test_an_earlier_read_is_not_held_to_the_newest_part_budget(self):
        # A `before` read walks to one known position, however deep, so the page budget of the newest part must
        # not cut it short. The position lies beyond the budget: the walk passes MAX_HISTORY_PAGES pages of newer
        # items before it reaches it, and then reads the older part in full.
        now = int(time.time())
        self.socket.turns = [{"id": "turn-1", "startedAt": now - 3 * 3600}]
        self.socket.history = [
            {"turnId": "turn-1", "item": {"id": f"item-{i}", "type": "agentMessage", "text": f"reply {i}"}}
            for i in range(4000)]
        generation = self.adapter.snapshot()["generation"]
        page = self.adapter.earlier_page(generation, "item-3300")
        self.assertEqual(len(page["events"]), MAX_EVENTS, "the older part is read in full, past the page budget")
