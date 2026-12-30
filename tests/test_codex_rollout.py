"""Invented Codex history and live input over the same direct and owner connections."""

import base64
import json
import os
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

from parlor_room import codex_read_bridge as bridge
from parlor_room.codex_adapter import CodexAdapter
from parlor_room.local_socket import unix_server
from parlor_room.sessions import Session
from parlor_room.transcript import TranscriptAdapter
from test_codex_adapter import ScriptedWebSocket
from test_transcript_codex import THREAD, encode, event, item, meta, said, told


def paired(now):
    """Return the rollout, matching RPC items and turns, and expected pages in display order."""
    records, items, turns, rows = [meta()], [], [], []
    for n in range(28):
        start = now - (30 - n) * 600
        turn = f"turn-{n}"
        turns.append(dict(id=turn, startedAt=start, completedAt=start + 5, status="completed"))
        records.append(event("task_started", started_at=start))
        for kind, rpc, saved, role, text, duration in (
            ("message", dict(type="userMessage", content=[dict(type="image")]),
             item("UserMessage", content=[dict(type="image")]), "user", "Image not shown", None),
            ("tool", dict(type="commandExecution", command="run"),
             item("CommandExecution", command=["run"]), "system", "run", None),
            ("message", dict(type="agentMessage", text=f"answer {n}"),
             told(f"answer {n}"), "assistant", f"answer {n}", 5),
        ):
            name = f"item-{len(rows)}"
            items.append({"turnId": turn, "item": dict(rpc, id=name)})
            saved["timestamp"] = datetime.fromtimestamp(start, timezone.utc).isoformat()
            saved["payload"]["turn_id"] = turn
            saved["payload"]["item"]["id"] = name
            records.append(saved)
            rows.append((name, kind, role, text, start, duration))
        records.append(event("task_complete", started_at=start, completed_at=start + 5))
    return b"".join(map(encode, records)), items[::-1], turns[::-1], [rows[-80:], rows[:-80]]


def shown(page):
    return [(row["id"], row["kind"], row["role"], row["text"], row.get("timestamp"),
             row.get("duration_seconds")) for row in page["events"]]


class PairedHistory:
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, CODEX_HOME=str(self.home)))
        self.root = self.home / "sessions"
        self.root.mkdir()
        self.path = self.root / "rollout.jsonl"
        self.data, self.items, self.turns, self.expected = paired(int(time.time()))
        self.path.write_bytes(self.data)
        self.address = self.home / "app.sock"
        self.serial = 0

    def connect(self, remote=False, legacy=False):
        wire = self.wire = ScriptedWebSocket(None)
        wire.return_thread = THREAD
        wire.settings = {"path": str(self.path)}
        wire.status = "idle"
        wire.outcomes["turn/start"] = {"turn": {"id": "next"}}
        if legacy:
            wire.history, wire.turns = self.items, self.turns
        config = dict(id="rivet", provider="codex", label="Rivet", send=True)
        if remote:
            self.serial += 1
            endpoint = self.home / f"read-{self.serial}.sock"
            self.server = server = unix_server(endpoint, bridge.SnapshotRequest)
            self.addCleanup(server.server_close)
            server.caller_uid = os.geteuid()
            server.send_switch = lambda: True
            server.adapter = bridge.HealthCodexAdapter(self.address, THREAD, allow_send=True,
                                                       allow_controls=True, legacy_history=legacy)
            self.owner = server.adapter
            worker = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
            worker.start()
            self.addCleanup(worker.join, 2)
            self.addCleanup(server.shutdown)
            self.session = Session(dict(config, read_socket=str(endpoint), owner_uid=os.geteuid()))
        else:
            self.session = Session(dict(config, socket=str(self.address), thread=THREAD))
            self.owner = self.session.adapter
            self.owner.allow_controls = True
            self.owner._legacy = legacy
        self.owner._open = lambda: wire
        self.addCleanup(self.owner.close)
        return self.session.adapter

    def pages(self, remote, legacy=False):
        adapter = self.connect(remote, legacy)
        first = adapter.snapshot()
        second = adapter.earlier_page(first["generation"], first["earlier"])
        self.assertIsNone(second["earlier"])
        if not legacy:
            self.assertFalse({"thread/items/list", "thread/turns/list"} & set(self.methods()))
        return [shown(first), shown(second)]

    def methods(self):
        return [request["method"] for request in self.wire.writes]


class SavedHistory(PairedHistory, unittest.TestCase):
    def test_saved_pages(self):
        for remote in (False, True):
            with self.subTest(remote=remote):
                self.assertEqual(self.pages(remote), self.expected)

    def test_a_forked_thread_keeps_its_pages(self):
        first, rest = self.data.split(b"\n", 1)
        parent = encode(meta(id=str(UUID(int=9))))
        for place, data in (("old", first + b"\n" + parent + rest), ("new", self.data + parent)):
            for remote in (False, True):
                with self.subTest(place=place, remote=remote):
                    self.path.write_bytes(data)
                    self.assertEqual(self.pages(remote), self.expected)
                    self.assertTrue(self.session.adapter.snapshot()["send"])

    def test_failed_checks_never_use_rpc_history(self):
        outside = self.home / "outside"
        outside.write_bytes(self.data)
        link = self.root / "link"
        link.symlink_to(self.path)
        directory = self.root / "folder"
        directory.symlink_to(self.root)
        pipe = self.root / "pipe"
        os.mkfifo(pipe)
        wrong = str(UUID(int=9))
        other = self.root / "other"
        other.write_bytes(encode(meta(id=wrong)) + encode(told("other")))
        for name, path in (("escape", outside), ("parent", self.root / ".." / outside.name),
                           ("link", link), ("directory", directory / self.path.name), ("pipe", pipe),
                           ("reply", self.path), ("owner", self.path), ("file", other)):
            with self.subTest(name):
                adapter = self.connect(True)
                self.wire.settings["path"] = str(path)
                if name == "owner":
                    self.owner._file_owner += 1
                if name == "reply":
                    self.wire.return_thread = wrong
                result = adapter.snapshot()
                self.assertFalse(result["events"])
                self.assertFalse(result["send"])
                self.assertFalse({"thread/items/list", "thread/turns/list"} & set(self.methods()))

    def test_caller_checked_on_both_requests(self):
        adapter = self.connect(True)
        first = adapter.snapshot()
        self.server.caller_uid += 1
        for request in (adapter.snapshot, lambda: adapter.earlier_page(first["generation"], first["earlier"])):
            with self.assertRaises((RuntimeError, OSError)):
                request()

    def test_changed_files_revoke_positions_and_rows(self):
        for change in ("replace", "truncate", "wrong thread"):
            with self.subTest(change):
                self.path.write_bytes(self.data)
                adapter = self.connect()
                first = adapter.snapshot()
                path = self.root / "new" if change == "replace" else self.path
                path.write_bytes(encode(meta(id=str(UUID(int=10)) if change == "wrong thread" else THREAD)))
                if path != self.path:
                    path.replace(self.path)
                with self.assertRaises((RuntimeError, ValueError)):
                    adapter.earlier_page(first["generation"], first["earlier"])
                next_view = adapter.snapshot()
                self.assertFalse(next_view["events"])
                self.assertNotEqual(first["generation"], next_view["generation"])

    def test_new_thread_and_unknown_record_keep_live_input(self):
        adapter = self.connect(True)
        self.wire.settings["path"] = None
        self.assertFalse(adapter.snapshot()["events"])
        self.wire.settings["path"] = str(self.path)
        known = adapter.snapshot()
        with self.path.open("ab") as stream:
            stream.write(encode({"different": True}))
        unknown = adapter.snapshot()
        self.assertEqual(shown(unknown), self.expected[0])
        self.assertNotEqual(unknown["status"], known["status"])
        self.assertTrue(unknown["send"])
        self.assertEqual(adapter.send("next", unknown["generation"]), "turn")
        self.assertEqual(self.methods()[-1], "turn/start")

    def test_bridge_trim_keeps_a_position(self):
        adapter = self.connect(True)
        with patch.object(bridge, "MAX_SNAPSHOT", 1800):
            first = adapter.snapshot()
            second = adapter.earlier_page(first["generation"], first["earlier"])
        for page in (first, second):
            kept = [row for row in shown(page) if row[0].startswith("item-")]
            self.assertEqual(kept[0][0], page["earlier"])
        third = adapter.earlier_page(first["generation"], second["earlier"])
        combined = shown(third) + [row for page in (second, first) for row in shown(page)
                                  if row[0].startswith("item-")]
        self.assertEqual(combined, self.expected[1] + self.expected[0])

    def test_live_only_row_and_other_copy_keep_their_place(self):
        with self.path.open("ab") as stream:
            stream.write(encode(said("Same", "user", 0)) + encode(told("Same", "user", hours=0)))
        adapter = self.connect()
        self.wire.next_read_events = [
            dict(method="item/completed", params=dict(threadId=THREAD, turnId="turn-27", item=row))
            for row in (dict(id="search", type="webSearch", query="find"),
                        dict(id="item-83", type="agentMessage", text="answer 27"))]
        first = adapter.snapshot()
        self.assertEqual([row["id"] for row in first["events"]][-3:], ["search", "item-83", "item-Same"])
        page = adapter.earlier_page(first["generation"], "item-Same")
        self.assertNotIn("Same", [row["text"] for row in page["events"]])

    def test_page_before_a_live_only_row_has_each_row_once(self):
        adapter = self.connect(True)
        self.wire.next_read_events = [
            dict(method="item/completed", params=dict(threadId=THREAD, turnId="turn-27", item=row))
            for row in (dict(id="find", type="webSearch", query="first"),
                        dict(id="item-82", type="commandExecution", command="run"),
                        dict(id="search", type="webSearch", query="second"),
                        dict(id="item-83", type="agentMessage", text="answer 27"),
                        dict(id="item-3", type="userMessage", content=[dict(type="image")]))]
        for limit in range(3000, 600, -50):  # Down to the size that keeps the search and the answer after it.
            with patch.object(bridge, "MAX_SNAPSHOT", limit):
                page = first = adapter.snapshot()
            if first.get("earlier") == "search":
                break
        self.assertEqual(first["earlier"], "search")
        names = [row["id"] for row in first["events"] if row["kind"] != "notice"]
        while page["earlier"]:
            page = adapter.earlier_page(first["generation"], page["earlier"])
            names = [row["id"] for row in page["events"]] + names
        saved = [row[0] for row in self.expected[1] + self.expected[0]]
        self.assertEqual(names, [*saved[:3], *saved[4:-2], "find", "item-82", "search", "item-83", "item-3"])

    def test_saved_row_outside_the_window_keeps_its_position(self):
        adapter = self.connect()
        self.wire.next_read_events = [
            dict(method="item/completed", params=dict(threadId=THREAD, turnId="turn-1", item=row))
            for row in (dict(id="item-3", type="userMessage", content=[dict(type="image")]),
                        dict(id="item-4", type="commandExecution", command="run"))]
        first = adapter.snapshot()
        adapter.earlier_page(first["generation"], first["earlier"])
        adapter.snapshot()
        page = adapter.earlier_page(first["generation"], "item-3")
        self.assertEqual([row["id"] for row in page["events"]], ["item-0", "item-1", "item-2"])

    def test_late_reply_does_not_bring_an_ended_turn_back(self):
        for remote in (False, True):
            with self.subTest(remote=remote):
                adapter = self.connect(remote)
                self.wire.status = "active"
                self.wire.settings["activeTurnId"] = "running"
                self.assertTrue(adapter.snapshot()["controls"]["stop"])
                self.wire.next_read_events = [
                    dict(method="turn/completed", params=dict(threadId=THREAD, turn=dict(id="running")))]
                ended = adapter.snapshot()
                self.assertFalse(ended["controls"]["stop"])
                self.assertEqual(adapter.send("next", ended["generation"]), "turn")
                self.assertEqual(self.methods()[-1], "turn/start")
                self.wire.settings["activeTurnId"] = "next"
                self.assertTrue(adapter.snapshot()["controls"]["stop"])

    def test_generated_picture_keeps_its_preview(self):
        from picture_delivery_rig import PNG
        from parlor_room import pictures

        self.enterContext(patch.dict(os.environ, {pictures.FOLDER_VARIABLE: str(self.home / "owner")}))
        with self.path.open("ab") as stream:
            stream.write(encode(item("ImageGeneration", 0, id="Pebble", result=base64.b64encode(PNG).decode())))
        self.connect(True)
        self.session.picture_store = pictures.Pictures(self.home)
        self.assertEqual(self.session.read()["events"][-1]["kind"], "picture")

    def test_active_id_must_be_live_after_reconnect(self):
        adapter = self.connect()
        self.wire.status = "active"
        self.wire.settings["activeTurnId"] = "current"
        first = adapter.snapshot()
        self.assertTrue(first["controls"]["stop"])
        self.owner.close()
        del self.wire.settings["activeTurnId"]
        next_view = adapter.snapshot()
        self.assertFalse(next_view["controls"]["stop"])
        self.assertEqual(adapter.send("wait", next_view["generation"]), "queue")
        with self.assertRaises(ValueError):
            adapter.control("stop", first["controls"]["stop"], first["generation"])
        self.wire.next_read_events = [
            dict(method="turn/started", params=dict(threadId=THREAD, turn=dict(id="current"))),
            dict(method="item/agentMessage/delta", params=dict(threadId=THREAD, turnId="turn-27",
                                                               itemId="item-83", delta=" more"))]
        live = adapter.snapshot()
        self.assertTrue(live["controls"]["stop"])
        self.assertEqual([row["text"] for row in live["events"] if row["id"] == "item-83"], ["answer 27 more"])

    def test_send_and_stop_during_file_read(self):
        for remote in (False, True):
            with self.subTest(remote=remote), ThreadPoolExecutor(2) as pool:
                self.connect(remote)
                self.wire.status = "active"
                self.wire.settings["activeTurnId"] = "running"
                first = json.loads(self.session.snapshot())
                generation = first["generation"]
                self.session.refreshed = 0
                reading, release = threading.Event(), threading.Event()
                history = TranscriptAdapter.history

                def hold(*args, **kwargs):
                    reading.set()
                    release.wait(5)
                    return history(*args, **kwargs)

                with patch.object(TranscriptAdapter, "history", hold):
                    refresh = pool.submit(self.session.snapshot)
                    try:
                        self.assertTrue(reading.wait(2))
                        self.assertEqual(pool.submit(self.session.send, "next", generation).result(2), "turn")
                        pool.submit(self.session.control, "stop", first["controls"]["stop"], generation).result(2)
                        self.assertEqual(self.methods()[-1], "turn/interrupt")
                    finally:
                        release.set()
                    self.assertFalse(json.loads(refresh.result(2)).get("controls"))
                self.assertFalse(json.loads(self.session.snapshot())["controls"]["stop"])

    def test_a_page_and_a_refresh_keep_each_other(self):
        for remote, held in ((remote, held) for remote in (False, True) for held in ("page", "refresh")):
            with self.subTest(remote=remote, held=held), ThreadPoolExecutor(1) as pool:
                self.connect(remote)
                first = json.loads(self.session.snapshot())

                def page():
                    with self.session.lock:
                        return self.session.adapter.earlier_page(first["generation"], first["earlier"])

                def refresh():
                    self.session.refreshed = 0
                    return json.loads(self.session.snapshot())

                reading, release = threading.Event(), threading.Event()
                history = TranscriptAdapter.history

                def hold(*args, **kwargs):
                    if not reading.is_set():
                        reading.set()
                        release.wait(5)
                    return history(*args, **kwargs)

                with patch.object(TranscriptAdapter, "history", hold):
                    pending = pool.submit(page if held == "page" else refresh)
                    try:
                        self.assertTrue(reading.wait(2))
                        other = refresh() if held == "page" else page()
                    finally:
                        release.set()
                    older, newest = (pending.result(5), other) if held == "page" else (other, pending.result(5))
                self.assertEqual(shown(older), self.expected[1])
                self.assertEqual((newest["status"], newest["send"]), ("Connected", True))

    def test_switch_during_status_blocks_each_write(self):
        for stop in (False, True):
            with self.subTest(stop=stop):
                adapter = self.connect(True)
                self.wire.status = "active"
                self.wire.settings["activeTurnId"] = "running"
                first = adapter.snapshot()
                send = self.wire.send

                def switch_off(request):
                    send(request)
                    if request["method"] == "thread/read":
                        self.server.send_switch = lambda: False

                self.wire.send = switch_off
                with self.assertRaises(ValueError):
                    if stop:
                        adapter.control("stop", first["controls"]["stop"], first["generation"])
                    else:
                        adapter.send("next", first["generation"])
                self.assertFalse({"turn/interrupt", "turn/steer", "thread/queue/add"} & set(self.methods()))

    def test_picture_waits_for_the_saved_item(self):
        from picture_delivery_rig import PNG, value
        from parlor_room import pictures

        self.enterContext(patch.dict(os.environ, {pictures.FOLDER_VARIABLE: str(self.home / "owner")}))
        self.connect(True)
        store = self.session.picture_store = pictures.Pictures(self.home)
        first = self.session.read()
        picture = store.save("rivet", "kite", value(), PNG, "image/png")
        answer = self.session.send_pictures(store, "kite", "Moss", first["generation"], value(), [picture["id"]])
        self.assertEqual(answer["state"], "unsure")
        self.assertEqual(self.methods()[-1], "turn/start")
        parts = self.wire.writes[-1]["params"]["input"]
        saved = item("UserMessage", hours=0, id="Scout", content=parts)
        saved["payload"]["turn_id"] = "next"
        with self.path.open("ab") as stream:
            stream.write(encode(saved))
        result = self.session.read()
        self.assertEqual(result["events"][-1]["pictures"][0]["id"], picture["id"])
        self.assertNotIn(str(self.home), json.dumps(result))

    def test_late_page_cannot_cross_reconnect(self):
        adapter = self.connect()
        first = adapter.snapshot()
        history = TranscriptAdapter.history
        reading, release = threading.Event(), threading.Event()

        def hold(*args, **kwargs):
            reading.set()
            release.wait(5)
            return history(*args, **kwargs)

        with ThreadPoolExecutor(1) as pool, patch.object(TranscriptAdapter, "history", hold):
            pending = pool.submit(adapter.earlier_page, first["generation"], first["earlier"])
            try:
                self.assertTrue(reading.wait(2))
                adapter.close()
            finally:
                release.set()
            with self.assertRaises(ValueError):
                pending.result(2)
        self.assertNotEqual(adapter.snapshot()["generation"], first["generation"])
