"""A Codex snapshot or history page over the size limit still shows its newest items. All text is invented."""

import json
import os
import random
import socketserver
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room import codex_read_bridge as bridge
from parlor_room.codex_adapter import TOO_LARGE_ID, TOO_LARGE_TEXT
from parlor_room.codex_read_bridge import CodexBridgeAdapter, SnapshotRequest, snapshot_bytes, wire_json


LIMIT = 2000
NOTICE = "history-size-limit"
CUT_MARK = "\n[shortened]"
HOUR = 3600
GENERATION = "a" * 32


def item(name, text, age=60, turn="turn"):
    return {"id": name, "kind": "tool", "role": "system", "text": text, "summary": "Command",
            "timestamp": int(time.time()) - age, "time_source": "received", "turn_id": turn}


def state(events, **more):
    return {"events": events, "status": "Connected", "generation": GENERATION, "send": False, **more}


class SnapshotLimitTests(unittest.TestCase):
    def trim(self, data, limit=LIMIT, **more):
        raw = snapshot_bytes(data, limit, **more)
        self.assertLessEqual(len(raw), limit)
        self.assertTrue(raw.endswith(b"\n"))
        return json.loads(raw)

    def check_newest_kept(self, events, result):
        notice, *kept = result["events"]
        self.assertEqual(notice["id"], NOTICE)
        self.assertGreater(len(kept), 1)
        self.assertEqual(kept, events[-len(kept):])
        self.assertEqual(result["earlier"], kept[0]["id"])

    def test_old_items_keep_the_newest_that_fit(self):
        events = [item(f"item-{i}", "x" * 200, 3 * HOUR, f"turn-{i}") for i in range(80)]
        self.check_newest_kept(events, self.trim(state(events)))

    def test_one_turn_that_is_too_large_keeps_its_newest_items(self):
        events = [item(f"item-{i}", "x" * 200) for i in range(80)]
        self.check_newest_kept(events, self.trim(state(events)))

    def test_one_item_that_is_too_large_is_cut_by_its_encoded_size(self):
        for text in ("x", "é", "😀", '"\\\n\x01', "aé😀\n"):
            with self.subTest(text=text):
                event = item("only", text * 3000)
                raw = snapshot_bytes(state([event]), LIMIT)
                self.assertLessEqual(len(raw), LIMIT)
                self.assertGreater(len(raw), LIMIT - 40)
                result = json.loads(raw.decode("utf-8"))
                notice, cut = result["events"]
                self.assertEqual(notice["id"], NOTICE)
                self.assertTrue(cut["text"].endswith(CUT_MARK))
                self.assertTrue(event["text"].startswith(cut["text"].removesuffix(CUT_MARK)))
                self.assertEqual(dict(cut, text=""), dict(event, text=""))
                self.assertNotIn("earlier", result)

    def test_a_cut_newest_item_gives_the_way_to_the_older_ones(self):
        result = self.trim(state([item("old", "Example"), item("new", "x" * 3000)]))
        self.assertEqual([event["id"] for event in result["events"]], [NOTICE, "new"])
        self.assertEqual(result["earlier"], "new")

    def test_the_newest_item_stays_when_only_older_ones_are_recent(self):
        events = [item("large", "x" * 3000, turn="one"), item("recent", "Example", turn="two")]
        old = item("newest", "Example", 3 * HOUR, "three")
        unstamped = {key: value for key, value in old.items() if key != "timestamp"}
        for newest in (old, unstamped):
            with self.subTest(newest=newest):
                result = self.trim(state([*events, newest]))
                self.assertEqual([event["id"] for event in result["events"]], [NOTICE, "recent", "newest"])
                self.assertEqual(result["earlier"], "recent")

    def test_a_row_without_a_time_between_two_recent_turns_leaves_no_hole(self):
        """A row with no usable time is no recent one, so the recent selection drops it between two kept turns.
        The page then keeps the contiguous tail: the rows in between stay when they fit, and the cursor points at
        the oldest kept one, so no dropped row is newer than the cursor and out of the page's reach."""
        def events_with(middle):
            return [item("old", "x" * 1200, 3 * HOUR, "old"), item("before", "x" * 100, 60, "one"), middle,
                    item("after", "x" * 100, 60, "two"), item("newest", "x" * 100, 60, "two")]

        no_time = item("between", "x" * 100)
        del no_time["timestamp"]
        not_a_number = item("between", "x" * 100)
        not_a_number["timestamp"] = "yesterday"
        too_large = item("between", "x" * 1400)
        del too_large["timestamp"]
        # The turn-charging path leaves the same hole: a large recent turn comes first and is dropped, the newer
        # turn is selected, and a row with no time sits between two of that turn's rows.
        charged_middle = item("between", "x" * 100, turn="two")
        del charged_middle["timestamp"]
        charged = [item("large", "x" * 1500, 60, "one"), item("before", "x" * 100, 60, "two"), charged_middle,
                   item("after", "x" * 100, 60, "two")]
        cases = [("no time", events_with(no_time), ["before", "between", "after", "newest"], "before"),
                 ("a time that is no number", events_with(not_a_number),
                  ["before", "between", "after", "newest"], "before"),
                 # Too large for the tail: it stays out, but it is older than the cursor, so the page reaches it.
                 ("too large to fit", events_with(too_large), ["after", "newest"], "after"),
                 ("a hole the turn charging leaves", charged, ["before", "between", "after"], "before")]
        for name, events, kept, cursor in cases:
            with self.subTest(name):
                result = self.trim(state(events))
                self.assertEqual([event["id"] for event in result["events"]], [NOTICE, *kept])
                self.assertEqual(result["earlier"], cursor)

    def test_a_tail_that_starts_at_a_row_with_no_time_still_gives_a_cursor(self):
        """The adapter pages from a row by its ID, also when Codex does not know the turn's start, so a snapshot
        that drops older rows still points at the oldest kept one even when that row has no time of its own."""
        wide = item("wide", "x" * 3000, 60, "one")
        between = item("between", "Example")
        del between["timestamp"]
        last = item("last", "Example")
        del last["timestamp"]
        result = self.trim(state([wide, between, last]))
        self.assertEqual([event["id"] for event in result["events"]], [NOTICE, "between", "last"])
        # The dropped `wide` is older than the cursor, so the page reaches it.
        self.assertEqual(result["earlier"], "between")

    def test_no_cursor_past_seven_days(self):
        events = [item(f"item-{i}", "x" * 200, 8 * 24 * HOUR) for i in range(80)]
        result = self.trim(state(events))
        self.assertEqual(result["events"][-1], events[-1])
        self.assertNotIn("earlier", result)

    def test_no_cursor_at_a_row_with_no_time_below_one_past_seven_days(self):
        """The adapter stops at the row older than a week, before it finds the row with no time."""
        between = item("between", "Example")
        del between["timestamp"]
        old = 8 * 24 * HOUR
        result = self.trim(state([item("wide", "x" * 3000, old), between, item("last", "Example", old)]))
        self.assertEqual([event["id"] for event in result["events"]], [NOTICE, "between", "last"])
        self.assertNotIn("earlier", result)

    def test_random_snapshots_fit_in_order_with_the_newest_item(self):
        source = random.Random(486)
        for case in range(300):
            events = []
            for i in range(source.randint(1, 30)):
                text = "".join(source.choices('ab"\\\n\x01é😀', k=source.choice((0, 5, 50, 300, 3000))))
                age = source.choice((10, HOUR, 3 * HOUR, 24 * HOUR, 8 * 24 * HOUR))
                event = item(f"item-{i}", text, age, f"turn-{source.randint(0, 5)}")
                for key in ("timestamp", "turn_id"):
                    if source.random() < 0.2:
                        del event[key]
                events.append(event)
            limit = source.randint(600, 6000)
            for page in (False, True):
                with self.subTest(case=case, page=page):
                    result = self.trim(state(events), limit, page=page)
                    names = [event["id"] for event in result["events"] if event["id"] != NOTICE]
                    places = [int(name.removeprefix("item-")) for name in names]
                    self.assertEqual(places, sorted(set(places)))
                    self.assertEqual(places[-1], len(events) - 1)
                    if page:
                        self.assertEqual(places, list(range(places[0], len(events))))
                        self.assertEqual(result.get("earlier"), names[0] if places[0] else None)

    def test_the_limit_holds_for_every_size_that_the_envelope_fits_in(self):
        data = state([item("one", "é" * 300), item("two", "é" * 300)])
        smallest = len(wire_json(dict(data, events=[]))) + 1
        for limit in range(smallest, len(wire_json(data)) + 3):
            for page in (False, True):
                self.trim(data, limit, page=page)

    def test_data_under_the_limit_is_unchanged(self):
        data = state([item("old", "é", 9 * 24 * HOUR), item("new", "😀")], earlier="old")
        raw = wire_json(data) + b"\n"
        for page in (False, True):
            self.assertEqual(snapshot_bytes(data, len(raw), page), raw)

    def test_controls_and_turn_start_stay(self):
        controls = {"active": True, "queued": ["Example"], "more": False, "stop": "b" * 32, "run": None}
        events = [item(f"item-{i}", "x" * 200, 3 * HOUR) for i in range(80)]
        result = self.trim(state(events, controls=controls, turn_started_at=1700000000))
        self.assertEqual(result["controls"], controls)
        self.assertEqual(result["turn_started_at"], 1700000000)
        self.assertEqual(result["events"][-1], events[-1])

    def test_the_line_of_a_picture_that_is_too_large_passes_the_size_limit(self):
        line = {"id": TOO_LARGE_ID, "kind": "notice", "role": "system", "text": TOO_LARGE_TEXT}
        events = [item(f"item-{i}", "x" * 200, 3 * HOUR, f"turn-{i}") for i in range(80)]
        # The line is short: it stays when it is among the newest that fit, and the limit trims nothing around it.
        for place, kept in ((79, True), (1, False)):
            with self.subTest(place=place):
                result = self.trim(state([*events[:place], line, *events[place:]]))
                self.assertEqual((TOO_LARGE_ID in [event["id"] for event in result["events"]]), kept)
                self.assertEqual(result["events"][-1]["id"], "item-79")

    def test_a_page_keeps_the_adapter_cursor_unless_an_item_was_dropped(self):
        large = item("large", "x" * 3000)
        for cursor in (None, "large"):
            result = self.trim({"events": [large], "earlier": cursor}, page=True)
            self.assertEqual(result["events"][-1]["id"], "large")
            self.assertEqual(result["earlier"], cursor)
        result = self.trim({"events": [large, item("new", "Example")], "earlier": None}, page=True)
        self.assertEqual(result["earlier"], "new")

    def test_a_notice_is_the_page_cursor_only_with_the_id_of_a_real_item(self):
        # The large older item is dropped, so the oldest kept item is the notice. An id of our own is not a position
        # the adapter can page from, so the cursor is then the oldest kept item that is a real one.
        for name, cursor in ((TOO_LARGE_ID, "b"), (f"{TOO_LARGE_ID}-1", "b"), ("picture-item", "picture-item")):
            with self.subTest(name):
                line = {"id": name, "kind": "notice", "role": "system", "text": TOO_LARGE_TEXT}
                result = self.trim(state([item("a", "x" * 3000), line, item("b", "Example")]), page=True)
                self.assertEqual(result["earlier"], cursor)


class LargeHistory:
    """A fake adapter: 40 items, most of them larger than half a page and some larger than a whole one."""

    def __init__(self):
        self.events = [item(f"item-{i}", "é" * (1500 if i % 7 == 0 else 450), (40 - i) * HOUR / 4, f"turn-{i // 3}")
                       for i in range(40)]

    def rows(self, end):
        start = max(0, end - 10)
        return {"events": self.events[start:end], "earlier": self.events[start]["id"] if start else None}

    def snapshot(self):
        return state([]) |self.rows(len(self.events))

    def earlier_page(self, generation, before):
        return self.rows([event["id"] for event in self.events].index(before))


@unittest.skipUnless(os.geteuid(), "requires an unprivileged socket peer")
class PagingTests(unittest.TestCase):
    def test_pages_reach_every_item_and_end(self):
        self.enterContext(patch.object(bridge, "MAX_SNAPSHOT", LIMIT))
        folder = self.enterContext(tempfile.TemporaryDirectory())
        path = str(Path(folder) / "snapshot.sock")
        server = self.enterContext(socketserver.UnixStreamServer(path, SnapshotRequest))
        server.caller_uid = os.geteuid()
        server.enable_file = None
        server.adapter = LargeHistory()
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        client = CodexBridgeAdapter(path, os.geteuid())
        page = client.snapshot()
        seen = {event["id"] for event in page["events"]}
        requests = 0
        while page.get("earlier") is not None:
            requests += 1
            self.assertLessEqual(requests, 40)
            page = client.earlier_page(GENERATION, page["earlier"])
            seen.update(event["id"] for event in page["events"])
        self.assertEqual(seen - {NOTICE}, {event["id"] for event in server.adapter.events})


if __name__ == "__main__":
    unittest.main()
