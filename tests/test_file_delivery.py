"""The send of a file in a chat: from the route to the helper of the agent, and what a transcript then shows. The
programs are stand-ins, and every path, name and text here is invented."""

import contextlib
import http.client
import io
import json
import os
import secrets
import stat
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import test_claude_terminal as terminal
import test_gemini_terminal as gemini
from test_codex_adapter import THREAD, ScriptedWebSocket, completed

from parlor_room import files, pictures, sessions_api
from parlor_room.claude_terminal import ClaudeHandler
from parlor_room.codex_read_bridge import SnapshotRequest, open_bridge
from parlor_room.codex_adapter import CodexAdapter
from parlor_room.gemini_terminal import GeminiGate, GeminiHandler
from parlor_room.local_socket import unix_server
from parlor_room.remote import local_chats
from parlor_room.remote.local_chats import LocalChats
from parlor_room.search import pages
from parlor_room.search.match import Query
from parlor_room.search.transcript import search_transcript
from parlor_room.server import Server
from parlor_room.sessions import Session, Settings


ORIGIN = "http://parlor-room.test"
NAME = "Kite notes.md"
DATA = b"# Pebble\nMoss and a second line\n"


def value():
    return secrets.token_hex(16)


def pasted(text):
    """A record of Claude Code of a message that it took as pasted text."""
    mark = "c8c1"
    body = f'\n\n<pasted_content id="{mark}">\n{text}\n</pasted_content id="{mark}">\n'
    return {"type": "user", "uuid": "moss-0001-aaaa", "timestamp": datetime.now(timezone.utc).isoformat(),
            "message": {"role": "user", "content": body}}


@unittest.skipUnless(os.getuid(), "the helpers run without root")
class Case(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.owner = self.root / "owner"
        self.enterContext(patch.dict(os.environ, {pictures.FOLDER_VARIABLE: str(self.owner)}))
        self.store = files.Files(self.root)
        self.log = self.enterContext(contextlib.redirect_stderr(io.StringIO()))

    def serve(self, path, handler, **fields):
        server = self.enterContext(unix_server(path, handler))
        vars(server).update(fields)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        return server

    def gate(self, fixtures=terminal.ClaudeGateTests, handler=ClaudeHandler):
        fixture = fixtures()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        server = self.serve(fixture.gate.endpoint, handler, gate=fixture.gate)
        return fixture, server

    def session(self, fixture, provider="claude", name="rivet"):
        return Session({"id": name, "label": "Rivet", "provider": provider, "transcript": str(fixture.transcript),
                        "send": True, "input_uid": os.geteuid(), "input_socket": str(fixture.gate.endpoint)},
                       None, file_store=self.store)

    def save(self, device="kite", name=NAME, data=DATA, session="rivet"):
        return self.store.save(session, device, value(), name, data)

    def send(self, session, record, text="What is in it?", generation=None, submission=None, again=None):
        generation = generation or session.read()["generation"]
        return session.send_file(self.store, "kite", text, generation, submission or value(), record["id"], again)

    def kept(self, record):
        return self.owner / "files" / record["id"] / record["name"]

    def states(self):
        return {row["id"]: row["state"] for row in self.store.visible("rivet", ())[0]}


class Claude(Case):
    def test_the_route_types_one_line_and_the_transcript_shows_the_file(self):
        fixture, _ = self.gate()
        settings = Settings({"bind": "127.0.0.1", "port": 0, "hosts": ["parlor-room.test"],
                             "clients": ["127.0.0.1/32"], "access_file": str(self.root / "access.json"),
                             "sessions": [{"id": "rivet", "provider": "claude", "label": "Rivet", "send": True,
                                           "transcript": str(fixture.transcript), "input_uid": os.geteuid(),
                                           "input_socket": str(fixture.gate.endpoint)}]})
        cookie = f"parlor_room_operator={settings.access.redeem(settings.access.issue())}"
        server = Server(settings)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(server.shutdown)

        def call(path, body, kind="application/json"):
            connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=15)
            try:
                connection.request("POST", path, body, {"Host": "parlor-room.test", "Origin": ORIGIN,
                                                        "Cookie": cookie, "Content-Type": kind})
                response = connection.getresponse()
                return response.status, json.loads(response.read())
            finally:
                connection.close()

        session = settings.sessions["rivet"]
        snap = session.read()
        self.assertEqual(snap["files"], files.capability("claude"))
        status, record = call(f"/api/file?session=rivet&client_id={value()}", b"Kite%20notes.md\n" + DATA,
                              "application/octet-stream")
        self.assertEqual(status, 200)
        submission = value()
        body = {"session": "rivet", "text": "What is\tin it?\r\nSay it.", "generation": snap["generation"],
                "submission": submission, "file": record["id"]}
        for wrong in ({**body, "pictures": []}, {**body, "id": value()}, {**body, "more": 1},
                      {key: body[key] for key in body if key != "submission"}):
            status, answer = call("/api/send", json.dumps(wrong))
            self.assertEqual((status, answer["error"]), (422, "invalid_message"))
        self.assertEqual(fixture.terminal.entered, [])
        for _ in range(2):  # one request twice types once
            status, answer = call("/api/send", json.dumps(body))
            self.assertEqual(status, 200)
        self.assertIn(answer["state"], ("unsure", "delivered"))
        path = self.owner / "files" / record["id"] / NAME
        line = f'Attached file: @"{path}" (sent from the chat)'
        self.assertEqual(fixture.terminal.entered, [f"What is    in it?\nSay it.\n\n{line}"])
        self.assertEqual((path.read_bytes(), stat.S_IMODE(path.stat().st_mode)), (DATA, 0o600))

        session.refreshed = 0
        snap = session.read()
        event = snap["events"][-1]
        self.assertEqual((event["text"], event["message_id"]), ("What is    in it?\nSay it.", event["id"]))
        self.assertEqual((event["file"]["name"], event["file"]["preview"], event["file"]["removed"]),
                         (NAME, DATA.decode(), False))
        self.assertEqual([(row["id"], row["state"]) for row in snap["submissions"]], [(submission, "delivered")])
        self.assertNotIn("created_at", snap["submissions"][0])
        for shown in (json.dumps(snap), sessions_api.viewer_snapshot(json.dumps(snap)).decode()):
            self.assertNotIn(str(self.owner), shown)
        written = self.log.getvalue()
        self.assertIn('"gate_file"', written)
        for secret in (NAME, "Pebble", "What is", str(self.owner)):
            self.assertNotIn(secret, written)

    def test_the_answer_is_sent_and_the_row_waits_for_the_line(self):
        fixture, _ = self.gate()
        session, record, submission = self.session(fixture), self.save(), value()
        generation = session.read()["generation"]

        def repeat():
            return self.send(session, record, generation=generation, submission=submission)

        self.assertEqual(repeat(), {"state": "sent"})
        self.assertEqual(self.states(), {submission: "asked"})
        self.assertEqual(repeat(), {"state": "unsure"})
        # A restart: nobody knows whether it arrived, until the transcript shows the line.
        self.store = files.Files(self.root)
        self.store.start()
        self.assertEqual(repeat(), {"state": "unsure"})
        self.assertEqual(len(fixture.terminal.entered), 1)
        session.file_store = self.store
        session.refreshed = 0
        self.assertEqual(session.read()["submissions"][0]["state"], "delivered")

    def test_nothing_is_sent_without_the_file(self):
        fixture, server = self.gate()
        session = self.session(fixture)
        generation = session.read()["generation"]
        # Many uploads in one test: the limit of a device is that of `test_files`.
        self.enterContext(patch.object(files.Files, "check_limits"))
        refused = []
        for what in ("stale", "write off", "device", "session", "expired", "tampered", "wrong path", "older", "viewer"):
            with self.subTest(what):
                record, submission = self.save(), value()
                with contextlib.ExitStack() as stack:
                    if what == "write off":
                        fixture.switch.write_text("off\n")
                        stack.callback(fixture.switch.write_text, "enabled\n")
                    elif what == "device":
                        record = self.save(device="scout")
                    elif what == "session":
                        record = self.save(session="pebble")
                    elif what == "expired":
                        self.store.clock = lambda: time.time() + 3601
                        self.store.sweep()
                        self.store.clock = time.time
                    elif what == "tampered":
                        (self.root / "images" / "files.sqlite" / f"{record['id']}.bin").write_bytes(b"other bytes")
                    elif what == "wrong path":
                        for path in ("/x/other.md", f'/x"/files/{record["id"]}/{NAME}', f"/x/files/{value()}/{NAME}",
                                     f"/x\n/files/{record['id']}/{NAME}", 7):
                            own = self.save()
                            with patch.object(session.adapter, "put_file", return_value=path):
                                self.assertEqual(self.send(session, own, generation=generation), {"state": "unsent"})
                        stack.enter_context(patch.object(session.adapter, "put_file", return_value="/x/other.md"))
                    elif what == "older":
                        status = fixture.gate.status
                        stack.enter_context(patch.object(fixture.gate, "status",
                                                         lambda: {k: v for k, v in status().items() if k != "files"}))
                        session.refreshed = 0
                        self.assertNotIn("files", session.read())
                    elif what == "viewer":
                        session.send_enabled = False
                        stack.callback(setattr, session, "send_enabled", True)
                    try:
                        answer = self.send(session, record, submission=submission,
                                           generation=value() if what == "stale" else generation)
                    except (ValueError, pictures.Refusal) as refusal:
                        refused.append((what, getattr(refusal, "code", None)))
                    else:
                        self.assertEqual(answer, {"state": "unsent"})
                self.assertEqual(fixture.terminal.entered, [])
                session.refreshed = 0
                session.read()
        self.assertEqual([what for what, _ in refused], ["device", "session", "expired", "viewer"])

    def test_the_gate_stores_only_for_the_server_with_input_on_and_the_current_owner(self):
        fixture, _ = self.gate()
        gate, record = fixture.gate, {"id": value(), "name": NAME, "size": len(DATA)}
        request = {"file": record, "owner_generation": gate.generation}
        self.assertEqual(gate.put_file(request, gate.caller_uid + 1, DATA), {"accepted": False})
        self.assertEqual(gate.put_file({**request, "owner_generation": value()}, gate.caller_uid, DATA),
                         {"accepted": False})
        with patch.object(gate, "owner_current", return_value=False):
            self.assertEqual(gate.put_file(request, gate.caller_uid, DATA), {"accepted": False})
        fixture.switch.write_text("off\n")
        self.assertEqual(gate.put_file(request, gate.caller_uid, DATA), {"accepted": False})
        self.assertFalse(self.owner.exists())
        fixture.switch.write_text("enabled\n")
        # It waits for no input lock, and types nothing.
        with gate.lock():
            self.assertTrue(gate.put_file(request, gate.caller_uid, DATA)["accepted"])
        self.assertEqual(fixture.terminal.pasted, [])

    def test_a_failure_after_the_send_began_is_unsure_and_a_second_send_has_a_new_id(self):
        fixture, _ = self.gate()
        session, record, submission = self.session(fixture), self.save(), value()
        generation = session.read()["generation"]
        with patch.object(session.adapter, "send", side_effect=RuntimeError):
            self.assertEqual(self.send(session, record, generation=generation, submission=submission),
                             {"state": "unsure"})
        session.refreshed = 0
        self.assertEqual(session.read()["submissions"][0]["file_ids"], [record["id"]])
        again = value()
        self.assertEqual(self.send(session, record, submission=again, again=submission), {"state": "sent"})
        copy = fixture.terminal.entered[0].rsplit("/files/", 1)[1].split("/", 1)[0]
        self.assertNotEqual(copy, record["id"])

    def test_a_sent_file_that_no_transcript_showed_can_be_sent_once_more(self):
        fixture, _ = self.gate()
        session, record, first, second = self.session(fixture), self.save(), value(), value()
        generation = session.read()["generation"]
        # The line leaves, and no transcript shows it: the agent is in a long turn, or the Enter was lost.
        with patch.object(session.adapter, "send", return_value="turn") as typed:
            self.assertEqual(self.send(session, record, generation=generation, submission=first), {"state": "sent"})
            session.refreshed = 0
            row = session.read()["submissions"][0]
            self.assertEqual((row["id"], row["state"], row["file_ids"]), (first, "asked", [record["id"]]))
            self.assertEqual(self.send(session, record, generation=generation, submission=second, again=first),
                             {"state": "sent"})
        self.assertEqual(self.states(), {first: "asked", second: "asked"})
        # Both arrive after all: each line ends its own send, and a send that arrived is not repeated.
        with fixture.transcript.open("a") as out:
            for call in typed.call_args_list:
                out.write(json.dumps(pasted(call.args[0])) + "\n")
        session.refreshed = 0
        session.read()
        self.assertEqual(self.states(), {first: "delivered", second: "delivered"})
        with self.assertRaisesRegex(pictures.Refusal, "not_unsure"):
            self.send(session, record, submission=value(), again=first)

    def test_the_longest_question_keeps_its_file_on_the_page(self):
        # The transcript shows a text only up to a limit. A line that this cuts would show a part of the path.
        fixture, _ = self.gate()
        session, record, question = self.session(fixture), self.save(), "a word " * (files.MAX_QUESTION // 7)
        self.store.begin(value(), "rivet", "kite", [record["id"]], question)
        path = "/x/" + "y" * (files.MAX_REFERENCE - 120) + f"/files/{record['id']}/{NAME}"
        with fixture.transcript.open("a") as out:
            out.write(json.dumps(pasted(f"{question}\n\n{files.reference(path, 'claude')}")) + "\n")
        event = session.read()["events"][-1]
        self.assertEqual((event["text"], event["file"]["id"]), (question, record["id"]))

    def test_two_events_with_the_same_words_show_the_bound_file_on_one(self):
        """A send ends with the event that shows its line, and the file is bound to that message. A second event with
        the same words is not the send: it shows no record of the file, only the name with the mark that it is not
        known here, also when both lines stand before the first look, and also after a restart."""
        fixture, _ = self.gate()
        session = self.session(fixture)
        record = self.save()
        self.store.begin(value(), "rivet", "kite", [record["id"]], "What is in it?")
        line = files.reference(f"/x/files/{record['id']}/{NAME}", "claude")
        second = pasted(f"What is in it?\n\n{line}")
        second["uuid"] = "kite-0002-aaaa"
        with fixture.transcript.open("a") as out:
            out.write(json.dumps(pasted(f"What is in it?\n\n{line}")) + "\n")
            out.write(json.dumps(second) + "\n")

        def shown(events):
            return [(event["file"].get("name"), event["file"].get("preview"), event["file"].get("unknown", False))
                    for event in events if "file" in event]

        session.refreshed = 0
        self.assertEqual(shown(session.read()["events"]), [(NAME, DATA.decode(), False), (NAME, None, True)])
        # A restart keeps the binding: the bound event still shows the record, the other one nothing.
        self.store = files.Files(self.root)
        self.store.start()
        session.file_store = self.store
        session.refreshed = 0
        self.assertEqual(shown(session.read()["events"]), [(NAME, DATA.decode(), False), (NAME, None, True)])

    def test_a_question_that_is_too_long(self):
        fixture, _ = self.gate()
        session, record = self.session(fixture), self.save()
        with self.assertRaisesRegex(ValueError, "4,800"):
            self.send(session, record, "a" * 4801)
        with self.assertRaises(ValueError):
            self.send(session, record, "/clear")
        self.assertEqual((self.states(), self.owner.exists()), ({}, False))

    def test_a_pasted_record_history_search_and_what_is_not_a_person(self):
        fixture, _ = self.gate()
        session, record = self.session(fixture), self.save()
        self.store.begin(value(), "rivet", "kite", [record["id"]], "question")  # a send of this file
        line = files.reference(f"/x/files/{record['id']}/{NAME}", "claude")
        other = files.reference(f"/x/files/{value()}/b.pdf", "claude")
        rows = [pasted(f"question\n\n{line}"), pasted(f"Kite\n\n{other}"),
                {"type": "assistant", "uuid": "kite-0001", "timestamp": datetime.now(timezone.utc).isoformat(),
                 "message": {"role": "assistant", "content": f"Scout\n\n{line}"}}]
        rows[1]["uuid"] = "moss-0002-aaaa"
        with fixture.transcript.open("a") as out:
            out.writelines(json.dumps(row) + "\n" for row in rows)
        events = session.read()["events"]
        self.assertEqual([events[0]["text"], events[0]["file"]["preview"]], ["question", DATA.decode()])
        self.assertEqual((events[1]["text"], events[1]["file"]), ("Kite", {"name": "b.pdf", "kind": "pdf",
                                                                           "unknown": True}))
        self.assertNotIn("file", events[2])
        self.assertIn("/x/files/", events[2]["text"])
        page = session.adapter.earlier_page(session.adapter.view, str(fixture.transcript.stat().st_size))
        session.decorate(page, history=True)
        self.assertEqual([page["events"][0]["text"], page["events"][0]["message_id"]], ["question", events[0]["id"]])
        self.assertNotIn("submissions", page)
        hits, _ = search_transcript(session, Query("question"), time.monotonic() + 5)
        self.assertNotIn("/x/files/", repr(hits))
        self.assertTrue(hits)
        hits, _ = search_transcript(session, Query("Attached file"), time.monotonic() + 5)
        self.assertEqual([hit.role for hit in hits], ["assistant"])
        # The list that cannot be used, and no list.
        for store in (SimpleNamespace(seen=unittest.mock.Mock(side_effect=pictures.Refusal(503, "files_unavailable"))),
                      None):
            session.file_store, session.refreshed = store, 0
            event = session.read()["events"][0]
            self.assertEqual((event["text"], event["file"]["unknown"]), ("question", True))

    def test_a_sent_file_goes_after_thirty_days(self):
        fixture, _ = self.gate()
        session, record = self.session(fixture), self.save()
        self.send(session, record)
        session.refreshed = 0
        session.read()
        self.store.clock = lambda: time.time() + 31 * 86400
        self.store.sweep()
        session.refreshed = 0
        shown = [event["file"] for event in session.read()["events"] if "file" in event]
        self.assertEqual([(row["removed"], row["preview"]) for row in shown], [(True, "")])


class Remote(Case):
    def test_the_view_of_another_host_has_no_path(self):
        line = files.reference(f"/x/files/{value()}/{NAME}", "codex")
        events = [{"id": "Scout", "kind": "message", "role": "user", "text": f"Kite\n\n{line}"}]
        chats = LocalChats(self.root, [str(self.root)])
        row = {"provider": "codex", "read_socket": str(self.root / "read")}
        with patch.object(chats, "registration", return_value=row), \
                patch.object(local_chats, "CodexBridgeAdapter", lambda *_: SimpleNamespace(
                    snapshot=lambda: {"events": events, "status": "Connected"})):
            fine, shown = chats.read({"local_id": "rivet", "provider": "codex"})
        self.assertTrue(fine)
        self.assertEqual([event["text"] for event in shown["events"]], ["Kite"])


class Gemini(Case):
    def test_refused_until_a_person_has_tried_it(self):
        fixture, _ = self.gate(gemini.GeminiGateTests, GeminiHandler)
        session, record = self.session(fixture, "gemini"), self.save()
        self.assertNotIn("files", session.read())
        self.assertEqual(self.send(session, record), {"state": "unsent"})
        request = {"file": files.packet(record), "owner_generation": fixture.gate.generation}
        self.assertEqual(fixture.gate.put_file(request, fixture.gate.caller_uid, DATA), {"accepted": False})
        self.assertFalse(self.owner.exists())
        with patch.object(GeminiGate, "files_tried", True):
            session.refreshed = 0
            self.assertEqual(session.read()["files"], files.capability("gemini"))
            self.assertEqual(self.send(session, record), {"state": "sent"})
        line = f'Attached file: @"{self.kept(record)}" (sent from the chat)'
        self.assertEqual(fixture.terminal.pasted, [f"What is in it?\n\n{line}"])
        self.assertEqual(self.kept(record).read_bytes(), DATA)


class Codex(Case):
    def wire(self):
        adapter_wire = ScriptedWebSocket(None)
        adapter_wire.status = "idle"
        return adapter_wire

    def check(self, session, wire):
        record = self.save()
        snap = session.read()
        self.assertEqual(snap["files"], files.capability("codex"))
        self.assertEqual(self.send(session, record, generation=snap["generation"]), {"state": "sent"})
        # The thread is idle, so the send starts a turn.
        sent = next(row["params"] for row in wire.writes if row["method"] == "turn/start")
        line = f'Attached file: "{self.kept(record)}" (sent from the chat)'
        self.assertEqual(sent["input"][0]["text"], f"What is in it?\n\n{line}")
        self.assertEqual(self.kept(record).read_bytes(), DATA)
        # The message comes back as a live notification: no call lists the items of the thread.
        wire.next_read_events = [completed({"id": "Pebble", "type": "userMessage",
                                            "startedAtMs": int(time.time() * 1000), "content": sent["input"]}, "Kite")]
        session.refreshed = 0
        snap = session.read()
        self.assertEqual((snap["events"][-1]["text"], snap["events"][-1]["file"]["name"]), ("What is in it?", NAME))
        self.assertEqual(snap["submissions"][0]["state"], "delivered")
        self.assertNotIn(str(self.owner), json.dumps(snap))
        # An older page comes from the adapter as it is, and the search takes the line out.
        hits, _ = pages.search_pages(SimpleNamespace(
            snapshot=lambda: json.dumps({"generation": "g", "events": [], "earlier": "Moss"}), lock=session.lock,
            adapter=SimpleNamespace(earlier_page=lambda *_: {"events": [
                {"id": "Scout", "kind": "message", "role": "user", "text": f"Kite\n\n{line}"}]})),
            Query("Kite"), time.monotonic() + 5)
        self.assertNotIn(str(self.owner), repr(hits))

    def test_direct(self):
        session = Session({"id": "rivet", "provider": "codex", "label": "Rivet", "thread": THREAD,
                           "socket": str(self.root / "socket"), "send": True}, None, file_store=self.store)
        wire = self.wire()
        session.adapter._open = lambda: wire
        self.check(session, wire)
        other = CodexAdapter(self.root / "socket", THREAD, allow_send=True, owner_uid=os.getuid() + 1)
        other._open = lambda: wire
        self.assertNotIn("files", other.snapshot())
        with self.assertRaises(ValueError):
            other.put_file(other._generation, self.save(), DATA)

    def test_by_the_bridge(self):
        path = self.root / "read"
        adapter = CodexAdapter(self.root / "socket", THREAD, allow_send=True)
        wire = self.wire()
        adapter._open = lambda: wire
        switch = [True]
        self.serve(path, SnapshotRequest, adapter=adapter, caller_uid=os.getuid(), send_switch=lambda: switch[0])
        session = Session({"id": "rivet", "provider": "codex", "label": "Rivet", "read_socket": str(path),
                           "owner_uid": os.getuid(), "send": True}, None, file_store=self.store)
        self.check(session, wire)
        self.assertIn('"gate_file"', self.log.getvalue())
        record, generation = self.save(), session.read()["generation"]
        for wrong in (value(), generation):
            switch[0] = wrong != generation
            with self.assertRaises(ValueError):
                session.adapter.put_file(wrong, record, DATA)
        self.assertFalse(self.kept(record).exists())

    def aged(self):
        """A copy of 31 days in the folder of the agent's account."""
        path = Path(files.OwnFiles().keep(value(), NAME, DATA))
        old = time.time() - 31 * 24 * 3600
        os.utime(path, (old, old))
        return path

    def gone(self, path):
        limit = time.monotonic() + 5
        while path.exists() and time.monotonic() < limit:
            time.sleep(0.01)
        self.assertFalse(path.exists())

    def test_the_bridge_removes_an_old_copy_without_a_new_file(self):
        path = self.aged()
        server = self.enterContext(open_bridge({
            "read_socket": str(self.root / "bridge"), "caller_uid": os.getuid(), "thread": THREAD,
            "app_socket": str(self.root / "socket")}))
        self.addCleanup(server.adapter.close)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        self.gone(path)

    def test_the_server_removes_an_old_copy_of_a_direct_connection_at_its_start_and_each_hour(self):
        path = self.aged()
        server = Server(Settings({
            "bind": "127.0.0.1", "port": 0, "hosts": ["parlor-room.test"], "clients": ["127.0.0.1/32"],
            "access_file": str(self.root / "access.json"),
            "sessions": [{"id": "rivet", "provider": "codex", "label": "Rivet", "thread": THREAD,
                          "socket": str(self.root / "socket"), "send": True}]}))
        self.addCleanup(server.server_close)
        self.assertFalse(path.exists())
        path = self.aged()
        server.looking, server.swept = True, time.monotonic() - pictures.SWEEP_SECONDS
        self.addCleanup(setattr, server, "looking", False)
        server.service_actions()
        self.gone(path)


if __name__ == "__main__":
    unittest.main()
