"""The rest of the tests of tests/test_picture_delivery.py, moved so that each of the two files stays under 600
lines: the drawing of the box, the prompt of a folded paste, the claim, the records and the receipts, the codex
side of a delivery, and the child that a send leaves behind.

The helpers and the `Delivery` class stay in tests/test_picture_delivery.py, and this file imports from there the
helpers it uses. That module is named, never its class, so that discovery does not collect `Delivery` a second time
from this module. `claude` is the one helper that both classes need, so each of the two holds it.
"""

import base64
import contextlib
import json
import os
import subprocess
import sys
import threading
import time
import unittest
from datetime import datetime, timezone

from picture_delivery_rig import PNG, DeliveryRig, batch, value
from test_codex_adapter import ScriptedWebSocket, THREAD
from test_picture_delivery import end_child, prompt
from parlor_room import pictures
from parlor_room.codex_adapter import CodexAdapter
from parlor_room.codex_read_bridge import SnapshotRequest
from parlor_room.sessions import Session
from parlor_room.terminal_readiness import cells, picture_box, shows
from parlor_room.transcript import picture_prompt


class DeliveryRecords(DeliveryRig):
    def claude(self, endpoint=None, name="rivet"):
        return Session({"id": name, "label": "Rivet", "provider": "claude", "transcript": str(self.transcript),
                        "send": bool(endpoint), "input_uid": os.geteuid(), "input_socket": str(endpoint)}, self.store)

    def test_box_as_claude_draws_it(self):
        rule = "─" * 12
        for rows, x, wanted in ((["❯\u00a0[Image #1] Moss and", "  Kite"], 6, "[Image #1] Moss and Kite"),
                                (["❯\u00a0Moss", "", "  Kite"], 6, "Moss\n\nKite"),
                                (["❯\u00a0Moss", ""], 2, "Moss\n"),
                                (["❯\u00a0Moss", ""], 3, "Moss\n "),
                                (["❯\u00a0Moss"], 7, "Moss "),
                                (["❯\u00a0Moss", "  Kite"], 7, "Moss\nKite "),
                                (["❯\u00a0Moss 👍"], 9, "Moss 👍")):
            box = picture_box([rule, *rows, rule], x, len(rows))
            self.assertTrue(shows(box, wanted))
            if wanted.endswith(("\n", " ")):
                self.assertTrue(box.endswith(wanted[-1]))

    def test_the_top_line_with_a_name(self):
        """Claude Code 2.1.358 draws one rule character after the session name."""
        rule = "─" * 12
        named = "───── Moss ─"
        long_top = "─── Moss who sorts the notes for a long while ─"
        long_rule = "─" * cells(long_top)
        dash = "  ──────────"
        cases = (
            ("no name", rule, ["❯\u00a0Moss"], rule, 6, "Moss"),
            ("one trailing rule character", named, ["❯\u00a0Moss"], rule, 6, "Moss"),
            ("long name", long_top, ["❯\u00a0Moss"], long_rule, 6, "Moss"),
            ("multiline draft", named, ["❯\u00a0Moss", "  Kite", "  Pebble"], rule, 8,
             "Moss\nKite\nPebble"),
            ("draft with dashes", named, ["❯\u00a0Moss", dash, "  Kite"], rule, 6,
             "Moss\n──────────\nKite"),
            ("cursor on dashes", named, ["❯\u00a0Moss", dash], rule, 12, "Moss\n──────────"),
            ("narrow divider", "──── Moss ─", ["❯\u00a0Moss"], rule, 6, None),
            ("indented divider", " ───────────", ["❯\u00a0Moss"], rule, 6, None),
        )
        for name, top, draft, bottom, x, wanted in cases:
            with self.subTest(name):
                self.assertEqual(picture_box([top, *draft, bottom, "Ready"], x, len(draft)), wanted)

    def test_picture_prompt_with_folded_text(self):
        wrapper = '<pasted_content id="fa08">\nOne\nTwo\n</pasted_content id="fa08">'
        self.assertEqual(picture_prompt(prompt(["path"], "\n\n" + wrapper + "\n")[0])[0], "One\nTwo")
        self.assertEqual(picture_prompt(prompt(["path"], wrapper + "\n\n")[0])[0], "One\nTwo\n\n")

    def test_claim_before_first_input_and_concurrent_repeat(self):
        calls = []
        submission, records = value(), batch()
        barrier = threading.Barrier(2)

        def submit():
            barrier.wait(timeout=2)
            pictures.attempt(submission, records, lambda a: calls.append(a))

        def submit_in_worker():
            with contextlib.suppress(threading.BrokenBarrierError):
                submit()

        worker = threading.Thread(target=submit_in_worker, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(barrier.abort)
        submit()
        worker.join(2)
        self.assertEqual(len(calls), 1)

        # A crash after both claims but before the first key leaves both records uncertain.
        submission = value()
        picture = self.store.save("rivet", "kite", value(), PNG, "image/png")
        ids = [picture["id"]]
        self.store.begin(submission, "rivet", "kite", ids, "")
        with self.assertRaises(SystemExit):
            pictures.attempt(submission, [(picture, PNG)], lambda a: sys.exit())
        after = pictures.Pictures(self.root).begin(submission, "rivet", "kite", ids, "")
        self.assertEqual((after.started, after.state), (False, "unsure"))
        self.assertEqual(pictures.attempt(submission, [(picture, PNG)], lambda a: self.fail())["state"], "unsure")

    def test_unwritable_claim(self):
        self.owner.touch()
        answer = pictures.attempt(value(), batch(), lambda a: self.fail())
        self.assertEqual(answer["state"], "unsent")

    def test_terminal_paste_foreign_name_and_old_time_do_not_bind(self):
        session = self.claude()
        rows = []
        for name in ("moss", "rivet"):
            picture = self.store.save(name, "kite", value(), PNG, "image/png")
            submission = self.store.begin(value(), name, "kite", [picture["id"]], "")
            self.store.end(submission.id, "unsure")
            data = prompt([picture["id"] + ".png"], "")
            if name == "rivet":
                data[0]["timestamp"] = datetime.fromtimestamp(1, timezone.utc).isoformat()
            rows.extend(data)
        rows.extend(prompt(["Pebble.png"], ""))
        self.transcript.write_text("".join(json.dumps(row) + "\n" for row in rows))
        snap = session.read()
        self.assertEqual([event["kind"] for event in snap["events"]], ["notice"] * 3)
        self.assertFalse(any("pictures" in event for event in snap["events"]))
        self.assertEqual([row["state"] for row in snap["submissions"]], ["unsure"])

    def test_late_receipts(self):
        for order in ((0, 1), (1, 0)):
            with self.subTest(order):
                session = self.claude()
                ids = [self.store.save("rivet", "kite", value(), PNG, "image/png")["id"] for _ in range(2)]
                first = self.store.begin(value(), "rivet", "kite", ids, "Moss")
                self.store.end(first.id, "unsure")
                second = self.store.begin(value(), "rivet", "kite", ids, "Moss", first.id)
                self.store.end(second.id, "unsure")
                pairs = (first, second)
                self.transcript.write_text("")
                for n, group in enumerate((ids[::-1], [value()], pairs[order[0]].pictures, pairs[order[1]].pictures)):
                    with self.transcript.open("a") as out:
                        for row in prompt([f"{item}.png" for item in group], "Moss", queued=n == 2):
                            print(json.dumps(row), file=out)
                    snap = session.read()
                    statuses = {row["id"]: row for row in snap["submissions"]}
                    arrived = order[:max(n - 1, 0)]
                    sent = {i for i, pair in enumerate(pairs) if statuses[pair.id]["state"] == "delivered"}
                    self.assertEqual(sent, set(arrived))
                    attached = {e["message_id"]: [r["id"] for r in e["pictures"]]
                                for e in snap["events"] if "pictures" in e}
                    self.assertEqual(attached, {statuses[pairs[i].id]["message_id"]: list(pairs[i].pictures)
                                                for i in arrived})
                    for i in set(order) - sent:
                        self.assertEqual(statuses[pairs[i].id]["picture_ids"], pairs[i].pictures)
                    self.assertNotIn(".png", json.dumps(snap))

    def test_a_text_with_a_space_at_its_ends_is_still_confirmed(self):
        """The provider can keep the text of a message without the space or the line end around it. A receipt that holds
        that text confirms the send, also when a user sent the text with those ends."""
        for name, text, kept, own, state in (
                ("no space at all", "Moss", "Moss", True, "delivered"),
                ("a space at the front", " Moss", "Moss", True, "delivered"),
                ("a space at the end", "Moss ", "Moss", True, "delivered"),
                ("a space at both ends", " Moss ", "Moss", True, "delivered"),
                ("a line end at both ends", "\nMoss\n", "Moss", True, "delivered"),
                ("the provider kept the ends", " Moss ", " Moss ", True, "delivered"),
                ("another text", " Moss ", "Kite", True, "unsure"),
                ("the names of another send", " Moss ", "Moss", False, "unsure")):
            with self.subTest(name):
                picture = self.store.save("rivet", "kite", value(), PNG, "image/png")["id"]
                submission = value()
                self.store.begin(submission, "rivet", "kite", [picture], text)
                self.store.end(submission, "unsure")
                message = value()
                proof = {"names": [f"{picture}.png"] if own else [f"{value()}.png"],
                         "hash": pictures.digest(kept), "time": time.time()}
                self.store.reconcile("rivet", {message: proof})
                row = {entry["id"]: entry for entry in self.store.visible("rivet", [])[0]}[submission]
                self.assertEqual((row["state"], row["message_id"]),
                                 (state, message if state == "delivered" else None))

    def test_a_row_of_an_earlier_release_is_still_confirmed(self):
        """A file that an earlier release wrote has one hash of the text only, and its rows keep no second one. The
        first transaction of a new server adds the column, so such a row is still confirmed by the text as it was sent,
        a repeat of that send is still the same send, and a receipt with no hash at all confirms nothing."""
        picture = self.store.save("rivet", "kite", value(), PNG, "image/png")["id"]
        submission = value()
        self.store.begin(submission, "rivet", "kite", [picture], " Moss ")
        self.store.end(submission, "unsure")
        with contextlib.closing(self.store.database.connect()) as connection:
            connection.execute("ALTER TABLE submissions DROP COLUMN strip_hash")
        again = pictures.Pictures(self.root)  # a second server on the same file
        # The row has no second hash, and still the same press is the one send: no conflict.
        repeat = again.begin(submission, "rivet", "kite", [picture], " Moss ")
        self.assertEqual((repeat.started, repeat.state, repeat.pictures), (False, "unsure", (picture,)))
        names = [f"{picture}.png"]
        again.reconcile("rivet", {value(): {"names": names, "time": time.time()}})
        states = {entry["id"]: entry["state"] for entry in again.visible("rivet", [])[0]}
        self.assertEqual(states[submission], "unsure")
        message = value()
        again.reconcile("rivet", {message: {"names": names, "hash": pictures.digest(" Moss "), "time": time.time()}})
        row = {entry["id"]: entry for entry in again.visible("rivet", [])[0]}[submission]
        self.assertEqual((row["state"], row["message_id"]), ("delivered", message))

    def test_direct_codex_matches_an_item_and_ignores_a_saved_path(self):
        session = Session({"id": "rivet", "provider": "codex", "label": "Rivet", "thread": THREAD,
                           "socket": str(self.root / "socket"), "send": True}, self.store)
        wire = ScriptedWebSocket(None)
        wire.status = "idle"
        session.adapter._open = lambda: wire
        wire.history = [{"turnId": "Kite", "item": {"type": "imageGeneration", "id": "Pebble",
                                                    "savedPath": "ignored"}}]
        view = session.read()
        self.assertNotIn("pictures", view["events"][0])
        self.assertNotIn("ignored", json.dumps(view))
        picture = self.store.save("rivet", "kite", value(), PNG, "image/png")
        path = self.owner / (picture["id"] + ".png")
        item = {"type": "userMessage", "id": "Moss", "startedAtMs": int(time.time() * 1000),
                "content": [{"type": "localImage", "path": str(path)}]}
        wire.outcomes["turn/start"] = {"turn": {"id": "Kite", "items": [item]}}
        answer = session.send_pictures(self.store, "kite", "", view["generation"], value(), [picture["id"]])
        self.assertEqual(answer["state"], "delivered")
        self.assertEqual(self.store.describe("rivet", "Moss")[0]["id"], picture["id"])
        other = CodexAdapter(self.root / "socket", THREAD, allow_send=True, owner_uid=os.getuid() + 1)
        other._open = lambda: wire
        self.assertNotIn("pictures", other.snapshot())

    def test_codex_receipt_uses_the_time_of_the_message_and_not_of_the_look(self):
        old, new = -600, 0  # seconds from the send
        for name, turn, item, notice, state in (
                ("an old item", old, old, None, "unsure"),
                ("a future item", old, 600, None, "unsure"),
                ("a new item in a turn that runs for long", old, new, None, "delivered"),
                ("no clock, an older turn", old, None, None, "unsure"),
                ("no clock, a turn of this send", new, None, None, "delivered"),
                ("no clock at all", None, None, None, "unsure"),
                ("an old notification that is read late", old, None, old, "unsure"),
                ("a notification of now", old, None, new, "delivered")):
            # The item is seen for the first time in the send itself, or in a later look.
            for late in (False, True):
                with self.subTest(name, late=late):
                    now = time.time()
                    session = Session({"id": "rivet", "provider": "codex", "label": "Rivet", "thread": THREAD,
                                       "socket": str(self.root / "socket"), "send": True}, self.store)
                    wire = ScriptedWebSocket(None)
                    wire.turns = [{"id": "Kite", "status": "inProgress",
                                   "startedAt": None if turn is None else int(now + turn)}]
                    session.adapter._open = lambda: wire
                    generation = session.read()["generation"]
                    picture = self.store.save("rivet", "kite", value(), PNG, "image/png")
                    row = {"id": value(), "type": "userMessage",
                           "content": [{"type": "localImage", "path": f"/{picture['id']}.png"}]}
                    if item is not None:
                        row["startedAtMs"] = int((now + item) * 1000)

                    def arrive():
                        if notice is None:
                            wire.history = [{"turnId": "Kite", "item": row}]
                        else:
                            wire.next_read_events = [{"method": "item/completed", "params": {
                                "threadId": THREAD, "turnId": "Kite", "item": row,
                                "completedAtMs": int((now + notice) * 1000)}}]

                    if not late:
                        arrive()
                    submission = value()
                    answer = session.send_pictures(self.store, "kite", "", generation, submission, [picture["id"]])
                    self.assertEqual(answer["state"], "unsure" if late else state)
                    if late:
                        arrive()
                    states = {entry["id"]: entry["state"] for entry in session.read()["submissions"]}
                    self.assertEqual(states[submission], state)

    def test_codex(self):
        for active, outcome, state in ((False, {"turn": {"id": "Kite"}}, "unsure"), (True, "refused", "unsent"),
                                       (True, "lost", "unsure"), (True, {"turnId": "Moss"}, "unsure"),
                                       (True, {"turnId": "Kite"}, "unsure"), (False, "missing", "unsent")):
            with self.subTest(outcome):
                adapter = CodexAdapter(self.root / "socket", THREAD, allow_send=True)
                wire = ScriptedWebSocket(None)
                wire.status = "active" if active else "idle"
                wire.turns = [{"id": "Kite", "status": "inProgress"}]
                adapter._open = lambda: wire
                view = adapter.snapshot()["generation"]
                method = "turn/steer" if active else "turn/start"
                records = batch()
                wire.outcomes[method] = outcome
                if outcome == "missing":
                    adapter._status = lambda: (self.owner / (records[0][0]["id"] + ".png")).unlink() or "idle"
                submission = value()
                answer = adapter.send_pictures("", view, submission, records)
                self.assertEqual(answer["state"], state)
                if outcome == "refused":
                    self.assertEqual(answer["reason"], "picture_later")
                self.assertEqual(adapter.send_pictures("", view, submission, records), answer)
                writes = [row for row in wire.writes if row["method"] in ("turn/start", "turn/steer", "thread/queue/add")]
                self.assertEqual([row["method"] for row in writes], [] if outcome == "missing" else [method])
                for row in writes:
                    path = self.owner / (records[0][0]["id"] + ".png")
                    self.assertEqual(row["params"]["input"], [{"type": "localImage", "path": str(path)}])
                    self.assertEqual(path.read_bytes(), PNG)

    @unittest.skipUnless(os.getuid(), "unprivileged bridge")
    def test_codex_bridge(self):
        path = self.root / "read"
        adapter = CodexAdapter(self.root / "socket", THREAD, allow_send=True)
        wire = ScriptedWebSocket(None)
        wire.status = "idle"
        wire.outcomes["turn/start"] = {"turn": {"id": "Kite"}}
        encoded = base64.b64encode(PNG).decode()
        wire.history = [{"turnId": "Kite", "item": {"id": "Scout", "type": "imageGeneration",
                                                    "result": encoded, "savedPath": "ignored"}}]
        adapter._open = lambda: wire
        self.serve(path, SnapshotRequest, adapter=adapter, caller_uid=os.getuid(), send_switch=lambda: True)
        session = Session({"id": "rivet", "provider": "codex", "label": "Rivet", "read_socket": str(path),
                           "owner_uid": os.getuid(), "send": True}, self.store)
        snap = session.read()
        self.assertTrue(snap["pictures"])
        self.assertEqual(snap["events"][0]["kind"], "picture")
        self.assertNotIn(encoded, json.dumps(snap))
        picture = self.store.save("rivet", "kite", value(), PNG, "image/png")
        session.send_pictures(self.store, "kite", "Moss", snap["generation"], value(), [picture["id"]])
        params = next(row["params"] for row in wire.writes if row["method"] == "turn/start")
        wire.history.insert(0, {"turnId": "Kite", "item": {"id": "Pebble", "type": "userMessage",
                                                          "startedAtMs": int(time.time() * 1000),
                                                          "content": params["input"]}})
        snap = session.read()
        self.assertEqual(snap["events"][-1]["pictures"][0]["id"], picture["id"])
        self.assertNotIn(str(self.owner), json.dumps(snap))

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_a_failed_picture_delivery_step_exits_promptly(self):
        program = """\
import sys
import unittest
from unittest.mock import patch

from test_picture_delivery import Delivery

method, assertion = sys.argv[1:]
case = Delivery(method)
with patch.object(case, assertion, side_effect=case.failureException) as fail_step:
    result = unittest.TextTestRunner(failfast=True).run(case)
sys.exit(1 if fail_step.called and len(result.failures) == 1 and not result.errors else 2)
"""
        env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
        for method, assertion in (
            ("test_stop_replies_while_picture_send_holds_input", "assertEqual"),
            ("test_show_is_bound_before_anyone_asks", "assertFalse"),
        ):
            with self.subTest(method=method):
                answer = subprocess.run([sys.executable, "-B", "-c", program, method, assertion],
                                        env=env, capture_output=True, text=True, timeout=8)
                self.assertEqual(answer.returncode, 1, answer.stderr)

    def test_end_child_kills_a_child_that_ignores_its_closed_input(self):
        """A child that still runs after its input is closed and the wait expired is killed, so it cannot hold
        the run. Without the kill, this test errors on the wait's timeout, and the child outlives it."""
        child = subprocess.Popen([sys.executable, "-B", "-c", "import time; time.sleep(30)"], stdin=subprocess.PIPE)
        self.addCleanup(end_child, child)
        end_child(child)
        self.assertIsNotNone(child.poll())
