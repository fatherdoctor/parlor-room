"""The permission requests of Claude Code as the server shows them, and the decision that the page sends.

The page's side is the real HTTP handler. The send gate is a small Unix server that answers `status`,
`permission_list` and `permission_answer` by a script. All names and texts are invented.
"""

import contextlib
import http.client
import io
import itertools
import json
import os
import secrets
import socket
import socketserver
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import approvals_api, sessions, sessions_api
from parlor_room.server import Server
from parlor_room.sessions import Settings
from parlor_room.gemini_menu import load_menus, read_menu
from parlor_room.gemini_terminal import MENU_CHOICES, MENU_PARTS
from parlor_room.masking import MASKED
from parlor_room.onboard import attend
from parlor_room.transcript import MAX_ANSWERED_TEXT, TranscriptAdapter
from test_agent_tokens import SOCKETS, TapCase, value_of
from test_permission_relay import QUESTION_CASES, relayed_card

# Named here and not taken from the package: the release check runs the tests against an installed package.
SCREENS = Path(__file__).resolve().parent.parent / "probes" / "screens"
ORIGIN = "http://parlor-room.test"
OWNER = "b" * 32
BROKEN = "broken"  # a reply that is no JSON line
HANG_UP = "hang up"  # no reply at all
CODEX_CALLS = []


def entry(tool="Bash", main="Command", text="touch notes-of-rivet", cut=False, **context):
    choices = [{"id": "allow", "label": "Allow once"}, {"id": "deny", "label": "Deny"}]
    return {"id": secrets.token_hex(16), "context": {"Tool": tool, main: text, **context},
            "choices": choices[1:] if cut else choices, **({"cut": True} if cut else {})}


class Gate(socketserver.ThreadingUnixStreamServer):
    """What it says now: the public `entries`, the `closed` words, their seconds in `closed_at` (None: a helper that
    does not know this key), and `answer` for the next decision."""

    daemon_threads = True

    def __init__(self, path):
        self.entries, self.closed, self.answer, self.generation = [], {}, "applied", OWNER
        self.permissions, self.listing, self.closed_at, self.asked = True, None, None, []
        super().__init__(str(path), GateHandler)
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    def count(self, kind):
        return sum(request["type"] == kind for request in self.asked)

    def stop(self):
        self.shutdown()
        self.server_close()
        with contextlib.suppress(FileNotFoundError):
            os.unlink(self.server_address)

    def reply(self, request):
        if request["type"] == "status":
            return {"available": True, "ready": True, "generation": self.generation, "phase": "busy",
                    "reason": "busy", "owner_process": {"pid": os.getpid(), "start_ticks": 1},
                    **({"permissions": True} if self.permissions else {})}
        if request["type"] == "permission_list":
            return self.listing or {"accepted": True, "owner_generation": self.generation,
                                    "permissions": self.entries, "closed": self.closed,
                                    **({} if self.closed_at is None else {"closed_at": self.closed_at})}
        if self.answer == "no relay":
            return {"accepted": False, "reason": "unavailable"}
        if self.answer in (BROKEN, HANG_UP):
            return self.answer
        return {"accepted": self.answer == "applied", "result": self.answer}


class GateHandler(socketserver.StreamRequestHandler):
    def handle(self):
        request = json.loads(self.rfile.readline())
        self.server.asked.append(request)
        reply = self.server.reply(request)
        if reply == BROKEN:
            self.wfile.write(b"not a reply\n")
        elif reply != HANG_UP:
            self.wfile.write(json.dumps({**reply, "id": request["id"]}).encode() + b"\n")


class CodexFake:
    multiline = True
    supports_approvals = True

    def snapshot(self):
        return {"events": [], "pending": [], "status": "Connected", "send": True, "generation": "a" * 32,
                "delivery": None}

    def decide(self, *args):
        CODEX_CALLS.append(args)


@unittest.skipUnless(hasattr(socket, "AF_UNIX") and hasattr(os, "geteuid") and os.geteuid() > 0,
                     "needs a Unix socket and an account that is not root")
class PromptCase(unittest.TestCase):
    provider, approvals = "claude", True

    def make_adapter(self):
        """The stand-in that a session of a provider gets. A `codex` session gets `CodexFake`."""
        return CodexFake()

    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.transcript, self.other = folder / "one.jsonl", folder / "two.jsonl"
        self.transcript.write_text("")
        self.other.write_text("")
        self.gate = Gate(folder / "gate.sock")
        self.addCleanup(self.gate.stop)
        demo = {"id": "demo", "label": "Demo", "provider": self.provider, "send": True,
                "transcript": str(self.transcript), "input_socket": str(folder / "gate.sock"),
                "input_uid": os.geteuid()}
        if self.approvals:
            demo["approvals"] = True
        stand_in = self.make_adapter()
        with patch.dict(sessions.ADAPTERS, {"codex": lambda config: stand_in}):
            self.settings = Settings({"bind": "127.0.0.1", "port": 0, "hosts": ["parlor-room.test"],
                                      "clients": ["127.0.0.1/32"], "access_file": str(folder / "access.json"),
                                      "sessions": [demo]})
        self.session = self.settings.sessions["demo"]
        self.access = self.settings.access
        self.cookie = f"parlor_room_operator={self.access.redeem(self.access.issue())}"
        self.log = io.StringIO()
        self.enterContext(contextlib.redirect_stderr(self.log))
        self.server = Server(self.settings)
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(self.server.shutdown)

    def decide(self, identifier, decision="allow", cookie=None, headers=None, values=None):
        body = {"session": "demo", "id": identifier, "decision": decision}
        if values is not None:
            body["values"] = values
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=8)
        try:
            connection.request("POST", "/api/decision", json.dumps(body),
                               {"Host": "parlor-room.test", "Origin": ORIGIN, "Content-Type": "application/json",
                                "Cookie": self.cookie if cookie is None else cookie, **(headers or {})})
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def look(self):
        """The next snapshot of the stream, read anew."""
        self.session.refreshed = 0
        return json.loads(self.session.snapshot())

    def shown(self, *entries):
        self.gate.entries = list(entries)
        return self.look()

    def words(self, snapshot):
        return [(line["id"], line["word"]) for line in snapshot.get("answered", [])]


class CardTests(PromptCase):
    def test_a_card_has_the_sentence_the_parts_and_the_choices(self):
        cases = [("Bash", "Command", "run a command"), ("Write", "File", "write a file"),
                 ("Edit", "File", "change a file"), ("WebFetch", "Address", "read a web page"),
                 ("WebSearch", "Search for", "search the web")]
        for tool, main, words in cases:
            with self.subTest(tool):
                item = entry(tool, main, "an invented value", Folder="/srv/sample")
                self.assertEqual(self.shown(item)["pending"], [{
                    "id": item["id"], "summary": f"Claude wants to {words}", "choices": item["choices"],
                    "parts": [{"name": main, "text": "an invented value"}, {"name": "Folder", "text": "/srv/sample"}]}])
        cut = entry(cut=True)
        card, = self.shown(cut)["pending"]
        self.assertEqual((card["cut"], card["choices"]), (True, [{"id": "deny", "label": "Deny"}]))

    def test_an_entry_with_a_wrong_part_is_left_out_and_a_good_one_stays(self):
        allow, deny = entry()["choices"]
        cases = {
            "not an entry": "text",
            "short id": {**entry(), "id": "a" * 31},
            "upper case id": {**entry(), "id": "A" * 32},
            "another tool": entry("Read", "File"),
            "Tool is not first": {**entry(), "context": {"Command": "ls", "Tool": "Bash"}},
            "no main part": entry("Bash", "File"),
            "a value that is no text": entry(Folder=7),
            "context is no object": {**entry(), "context": []},
            "one choice": {**entry(), "choices": [deny]},
            "a third choice": {**entry(), "choices": [allow, deny, {"id": "always", "label": "Always"}]},
            "another label": {**entry(), "choices": [{**allow, "label": "Yes"}, deny]},
            "a scope": {**entry(), "choices": [{**allow, "scope": "all"}, deny]},
            "cut with allow": {**entry(), "cut": True},
            "cut is false": {**entry(), "cut": False},
            "an unknown field": {**entry(), "extra": 1},
        }
        good = entry()
        for name, bad in cases.items():
            with self.subTest(name):
                self.assertEqual([card["id"] for card in self.shown(bad, good)["pending"]], [good["id"]])

    def test_no_list_no_card_and_all_else_stays(self):
        self.gate.entries = [entry()]
        cases = {"not accepted": {"accepted": False, "reason": "unavailable"},
                 "another owner generation": {"accepted": True, "owner_generation": "c" * 32,
                                              "permissions": self.gate.entries, "closed": {}},
                 "no lists": {"accepted": True, "owner_generation": OWNER}}
        for name, listing in cases.items():
            with self.subTest(name):
                self.gate.listing = listing
                snapshot = self.look()
                self.assertEqual((snapshot["pending"], snapshot["send"], snapshot["status"]), ([], True, "Working"))

    def test_the_list_is_asked_only_when_there_is_something_to_ask(self):
        self.gate.permissions = False
        self.shown(entry())
        self.assertEqual(self.gate.count("permission_list"), 0)

    def test_a_shown_request_is_still_asked_about_when_the_capability_goes(self):
        item = entry()
        self.shown(item)
        self.gate.permissions, self.gate.closed = False, {item["id"]: "expired"}
        self.assertEqual(self.words(self.shown()), [(item["id"], "expired")])

    def test_a_gate_that_does_not_answer_keeps_the_lines_and_what_is_known(self):
        first, second = entry(), entry()
        self.shown(first, second)
        self.assertEqual(self.decide(first["id"])[0], 200)
        self.shown(second)
        self.gate.stop()
        snapshot = self.look()
        self.assertEqual((snapshot["pending"], self.words(snapshot)), ([], [(first["id"], "allowed")]))
        self.assertIn(second["id"], self.session.adapter.asked)


class DecisionTests(PromptCase):
    def test_an_applied_choice_answers_once_and_leaves_its_line(self):
        for decision, word in (("allow", "allowed"), ("deny", "denied")):
            with self.subTest(decision):
                item = entry(text="\nls\nrm invented")
                before = self.gate.count("permission_answer")
                self.shown(item)
                self.assertEqual(self.decide(item["id"], decision), (200, {"ok": True}))
                sent = self.gate.asked[-1]
                self.assertEqual((sent["type"], sent["permission"], sent["choice"], sent["owner_generation"]),
                                 ("permission_answer", item["id"], decision, OWNER))
                self.assertEqual(self.decide(item["id"], decision), (409, {"error": "closed"}))
                self.assertEqual(self.gate.count("permission_answer"), before + 1)
                line = self.shown()["answered"][-1]
                self.assertLessEqual(abs(line.pop("at") - time.time()), 5)
                self.assertEqual(line, {"id": item["id"], "word": word, "summary": "Claude wants to run a command",
                                        "short": "ls\u2026", "parts": [{"name": "Command", "text": "\nls\nrm invented"}]})

    def test_question_and_plan_decisions(self):
        self.access.change(lambda record: record["accounts"][0].update(label="Moss"))
        question = QUESTION_CASES["question-one-choice"]
        good = question["values"]
        plan = QUESTION_CASES["plan"]
        cut = QUESTION_CASES["cut-plan"]
        value = "gh" + "p_" + "x" * 40
        cases = [
            ("question", question, "answer", good, None, "answered"),
            ("masked answer", question, "answer", {"note": {"other": value}}, None, "answered"),
            ("question declined", question, "deny", None, None, "declined"),
            ("plan", plan, "allow", None, None, "approved"),
            ("cut plan", cut, "deny", None, None, "declined"),
            ("bad value", question, "answer", good, "local invalid", "answered"),
            ("gate refuses values", question, "answer", good, "invalid", "answered"),
            ("closed", question, "answer", good, "gone", None),
            ("lost question reply", question, "answer", good, HANG_UP, "answered"),
            ("lost plan reply", plan, "allow", None, HANG_UP, "approved"),
        ]
        for name, case, choice, values, first_reply, word in cases:
            with self.subTest(name):
                fixture = case["entry"]
                item = {"id": secrets.token_hex(16), **relayed_card(fixture)}
                pending, = self.shown(item)["pending"]
                self.assertEqual((pending["kind"], pending["choices"]), (fixture["kind"], fixture["choices"]))
                self.assertEqual(pending.get("fields"), fixture.get("fields"))
                before = self.gate.count("permission_answer")
                if first_reply in ("local invalid", "invalid"):
                    self.gate.answer = "invalid"
                    invalid_values = {"note": "pond"} if first_reply == "local invalid" else values
                    self.assertEqual(self.decide(item["id"], choice, values=invalid_values)[0], 422)
                    self.assertEqual(self.gate.count("permission_answer") - before, int(first_reply == "invalid"))
                    before = self.gate.count("permission_answer")
                    self.assertFalse(dict(self.words(self.look())).get(item["id"]))
                self.gate.answer = first_reply if first_reply in ("gone", HANG_UP) else "applied"
                status = {"gone": 409, HANG_UP: 503}.get(first_reply, 200)
                self.assertEqual(self.decide(item["id"], choice, values=values)[0], status)
                self.assertEqual(self.gate.count("permission_answer"), before + 1)
                sent = self.gate.asked[-1]
                self.assertEqual((sent["permission"], sent["choice"], sent.get("values")), (item["id"], choice, values))
                self.assertEqual(self.decide(item["id"], choice, values=values)[0], 409)
                snapshot = self.shown()
                line = next((line for line in snapshot.get("answered", []) if line["id"] == item["id"]), None)
                if word is None:
                    self.assertIsNone(line)
                    continue
                self.assertEqual((line["word"], line["by"]), ("unsure" if status == 503 else word, "Moss"))
                if values is not None:
                    shown = MASKED if name == "masked answer" else values["note"]
                    self.assertIn({"name": fixture["fields"][0]["label"], "text": shown}, line["parts"])
                    self.assertNotIn(value, self.log.getvalue())
                if status == 503:
                    self.gate.closed = {item["id"]: "applied"}
                    self.assertEqual(dict(self.words(self.look()))[item["id"]], word)

    def test_the_short_line_of_a_long_command_and_the_mark_of_a_cut_one(self):
        item = entry(text="x" * 200, cut=True)
        self.shown(item)
        self.assertEqual(self.decide(item["id"], "deny")[0], 200)
        line, = self.shown()["answered"]
        self.assertEqual((line["short"], line["cut"]), ("x" * 119 + "\u2026", True))

    def test_each_word_of_the_gate(self):
        cases = [("gone", 409, "closed", None), ("unavailable", 409, "closed", None), ("stale", 409, "closed", None),
                 ("off", 409, "disabled", None), ("uncertain", 503, "unsure", "unsure"),
                 ("refused", 503, "unsure", "unsure"), (BROKEN, 503, "unsure", "unsure"),
                 (HANG_UP, 503, "unsure", "unsure")]
        for answer, status, word, line in cases:
            with self.subTest(answer):
                item = entry(text="touch invented-secret-name")
                self.gate.answer = answer
                before = self.gate.count("permission_answer")
                self.shown(item)
                self.assertEqual(self.decide(item["id"]), (status, {"error": word}))
                self.assertEqual(self.decide(item["id"]), (409, {"error": "closed"}))
                self.assertEqual(self.gate.count("permission_answer"), before + 1)
                self.assertEqual(self.session.refreshed, 0)
                lines = dict(self.words(self.shown()))
                self.assertEqual(lines.get(item["id"]), line)
                self.assertIn(f'"code": "{word}"', self.log.getvalue().replace('":"', '": "'))
                self.assertNotIn("invented-secret-name", self.log.getvalue())

    def test_no_gate_sends_nothing_and_keeps_no_line(self):
        item = entry()
        self.shown(item)
        self.gate.stop()
        status, answer = self.decide(item["id"])
        self.assertEqual((status, self.gate.count("permission_answer")), (503, 0))
        self.assertNotIn(answer["error"], ("closed", "disabled", "unsure"))
        self.assertNotIn("answered", self.look())

    def test_what_was_not_offered_does_not_reach_the_gate(self):
        item, cut = entry(), entry(cut=True)
        self.shown(item, cut)
        self.assertEqual(self.decide(secrets.token_hex(16)), (409, {"error": "closed"}))
        for identifier, decision in ((cut["id"], "allow"), (item["id"], "accept"), (item["id"], ""),
                                     (item["id"], "x" * 129), (item["id"], "al\nlow"), (item["id"], 1)):
            with self.subTest(decision=decision):
                self.assertEqual(self.decide(identifier, decision)[0], 409)
        self.assertEqual(self.gate.count("permission_answer"), 0)

    def test_a_person_whose_write_is_off_is_refused(self):
        item = entry()
        self.shown(item)
        with patch.object(approvals_api, "under_tap", return_value=SimpleNamespace(write=False)):
            self.assertEqual(self.decide(item["id"]), (409, {"error": "disabled"}))
        self.assertEqual(self.gate.count("permission_answer"), 0)

    def test_the_roles(self):
        item = entry()
        self.shown(item)
        record = self.access.path.read_text()

        def role(value):
            data = json.loads(record)
            data["accounts"][0]["role"] = value
            # The file needs an owner, so another account keeps that place.
            data["accounts"].append({**data["accounts"][0], "id": "moss", "label": "Moss", "role": "owner"})
            self.access.path.write_text(json.dumps(data))

        role("viewer")
        self.assertEqual(self.decide(item["id"])[0], 403)
        self.assertEqual(self.decide(item["id"], cookie="parlor_room_operator=" + secrets.token_urlsafe(32))[0], 401)
        self.assertEqual(self.gate.count("permission_answer"), 0)
        role("operator")
        self.assertEqual(self.decide(item["id"]), (200, {"ok": True}))

    def test_the_stream_of_a_viewer_has_neither_cards_nor_lines(self):
        first, second = entry(), entry()
        self.shown(first, second)
        self.decide(first["id"])
        whole = self.shown(second)
        self.assertTrue(whole["pending"] and whole["answered"])
        view = json.loads(next(sessions_api.snapshots(self.session, whole=False)))
        self.assertEqual((view["pending"], "answered" in view), ([], False))

    def test_no_line_of_an_answer_and_no_text_of_the_entry_reach_a_viewer(self):
        item = entry(text="touch notes-of-kite.md")
        self.shown(item)
        self.decide(item["id"])
        self.assertTrue(self.shown()["answered"])
        view = json.dumps(json.loads(next(sessions_api.snapshots(self.session, whole=False))))
        for text in ("answered", item["id"], "notes-of-kite.md", "touch notes-of-kite.md"):
            self.assertNotIn(text, view)


class LineTests(PromptCase):
    def test_a_line_has_the_time_of_the_answer_and_not_of_its_confirmation(self):
        item = entry()
        self.shown(item)
        reply, slow = self.gate.reply, []

        def late(request):
            if request["type"] == "permission_answer":
                slow.append(time.time())
                time.sleep(1.1)
            return reply(request)

        with patch.object(self.gate, "reply", late):
            self.assertEqual(self.decide(item["id"])[0], 200)
        self.assertLessEqual(self.shown()["answered"][0]["at"], slow[0])

    def test_the_terminal_first_takes_the_card_away_with_no_line(self):
        for word in ("gone", "ended", "applied"):
            with self.subTest(word):
                item = entry()
                self.shown(item)
                self.gate.closed = {item["id"]: word}
                snapshot = self.shown()
                self.assertEqual((snapshot["pending"], "answered" in snapshot), ([], False))

    def test_an_expired_request_leaves_its_line(self):
        item = entry()
        self.shown(item)
        self.gate.closed = {item["id"]: "expired"}
        self.assertEqual(self.words(self.shown()), [(item["id"], "expired")])

    def test_the_line_of_an_ended_request_stands_at_the_second_of_its_end(self):
        gemini = {**entry(*MENU_PARTS["command"]), "choices": MENU_CHOICES}
        ends = (("claude", entry(), "expired", "expired"), ("gemini", gemini, "expired", "expired"),
                ("gemini", gemini, "gone", "terminal"))
        for (provider, item, closed, word), ago, keyed in itertools.product(ends, (0, 1800), (True, False)):
            with self.subTest(word, provider=provider, ago=ago, keyed=keyed):
                adapter = TranscriptAdapter(self.transcript, self.gate.server_address, provider, os.geteuid())
                self.gate.entries, self.gate.closed, self.gate.closed_at = [item], {}, None
                self.assertEqual(len(adapter.snapshot()["pending"]), 1)
                read = int(time.time())
                ended = read - ago
                # The reply that the agent wrote one second after the end, in the form of each provider.
                stamp = datetime.fromtimestamp(ended + 1, timezone.utc).isoformat()
                self.transcript.write_text("".join(json.dumps(row) + "\n" for row in (
                    {"type": "assistant", "timestamp": stamp,
                     "message": {"role": "assistant", "content": [{"type": "text", "text": "Done."}]}},
                    {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
                     "created_at": stamp, "content": "Done."})))
                self.gate.entries, self.gate.closed = [], {item["id"]: closed}
                self.gate.closed_at = {item["id"]: ended} if keyed else None
                snapshot = adapter.snapshot()
                (line,), (reply,) = snapshot["answered"], snapshot["events"]
                self.assertEqual((line["word"], reply["timestamp"]), (word, ended + 1))
                if keyed:
                    # The page puts a line above the first message of its second or a later one.
                    self.assertEqual(line["at"], ended)
                else:
                    self.assertGreaterEqual(line["at"], read)

    def test_an_unsure_line_takes_the_later_word(self):
        cases = [("applied", "allow", "allowed"), ("applied", "deny", "denied"), ("gone", "allow", None),
                 ("uncertain", "allow", "unsure")]
        self.gate.answer = "uncertain"
        for closed, decision, word in cases:
            with self.subTest(closed=closed, decision=decision):
                item = entry()
                self.shown(item)
                self.assertEqual(self.decide(item["id"], decision)[0], 503)
                self.assertEqual(dict(self.words(self.shown()))[item["id"]], "unsure")
                self.gate.permissions, self.gate.closed = False, {item["id"]: closed}
                self.assertEqual(dict(self.words(self.shown())).get(item["id"]), word)
                self.gate.permissions = True

    def test_an_old_unsure_line_asks_no_more(self):
        item = entry()
        self.gate.answer = "uncertain"
        self.shown(item)
        self.decide(item["id"])
        self.gate.permissions = False
        self.session.adapter.answered[item["id"]][0]["at"] -= 61
        before = self.gate.count("permission_list")
        self.shown()
        self.assertEqual(self.gate.count("permission_list"), before)

    def test_the_lines_stay_for_a_new_owner_and_sign_in_and_end_with_the_conversation(self):
        item = entry()
        self.shown(item)
        self.decide(item["id"])
        self.gate.generation = "c" * 32
        self.cookie = f"parlor_room_operator={self.access.redeem(self.access.issue())}"
        self.assertEqual(self.words(self.shown()), [(item["id"], "allowed")])
        self.session.adapter.follow(self.other)
        self.assertNotIn("answered", self.look())

    def test_the_oldest_lines_go_first(self):
        for name, size, count, kept in (("count", 10, 23, 20), ("text", 15_000, 6, MAX_ANSWERED_TEXT // 15_000)):
            with self.subTest(name):
                self.session.adapter.answered.clear()
                items = [entry(text="y" * size) for _ in range(count)]
                for item in items:
                    self.shown(item)
                    self.assertEqual(self.decide(item["id"])[0], 200)
                self.assertEqual([identifier for identifier, _ in self.words(self.shown())],
                                 [item["id"] for item in items[-kept:]])


class NoApprovalsTests(PromptCase):
    approvals = False

    def test_nothing_is_shown_and_nothing_is_answered(self):
        item = entry()
        snapshot = self.shown(item)
        self.assertEqual((snapshot["pending"], "answered" in snapshot), ([], False))
        self.assertEqual(self.decide(item["id"])[0], 409)
        self.assertEqual(self.gate.count("permission_answer"), 0)


class CodexTests(PromptCase):
    provider = "codex"

    def test_codex_decisions_need_the_write_tap(self):
        CODEX_CALLS.clear()
        with patch.object(approvals_api, "under_tap", return_value=SimpleNamespace(write=False)):
            self.assertEqual(self.decide("call-1", "allow")[0], 409)
        self.assertFalse(CODEX_CALLS)

    def test_codex_decision_words(self):
        CODEX_CALLS.clear()
        for word in ("accept", "decline", "allow", "deny", "answer"):
            with self.subTest(word):
                self.assertEqual(self.decide("call-1", word), (200, {"ok": True}))
        self.assertEqual(self.decide("call-1", "approve")[0], 409)
        self.assertEqual(CODEX_CALLS, [("call-1", word) for word in
                                       ("accept", "decline", "allow", "deny", "answer")])


class GeminiTests(PromptCase):
    provider = "gemini"

    def question(self, kind="command"):
        tool, main = MENU_PARTS[kind]
        item = entry(tool, main, text="echo '<b>Moss</b>'")
        return {**item, "choices": MENU_CHOICES}

    def test_gemini_cards_and_closed_rows(self):
        self.access.change(lambda record: record["accounts"][0].update(label="Moss"))
        for kind, words, outcome in (("command", "run a command", "allowed"),
                                     ("create_file", "create a file", "denied"),
                                     ("edit_file", "change a file", "terminal"),
                                     ("file_access", "access a file", "terminal")):
            with self.subTest(kind=kind):
                item = self.question(kind)
                identifier = item["id"]
                pending, = self.shown(item)["pending"]
                self.assertEqual((pending["id"], pending["summary"]), (identifier, f"Gemini wants to {words}"))
                self.assertEqual(pending["choices"], MENU_CHOICES)
                self.assertEqual(pending["parts"][0]["text"], "echo '<b>Moss</b>'")
                before = self.gate.count("permission_answer")
                if outcome == "terminal":
                    self.gate.closed[identifier] = "gone"
                else:
                    self.assertEqual(self.decide(identifier, "allow" if outcome == "allowed" else "deny")[0], 200)
                    self.assertEqual(self.decide(identifier), (503, {"error": "unsure"}))
                    before += 1
                self.assertEqual(self.gate.count("permission_answer"), before)
                snapshot = self.shown()
                self.assertEqual(snapshot["pending"], [])
                self.assertIn((identifier, outcome), self.words(snapshot))
                row = next(line for line in snapshot["answered"] if line["id"] == identifier)
                self.assertEqual(row.get("by"), None if outcome == "terminal" else "Moss")

    def test_delayed_answer_names_only_the_person_who_reserved_it(self):
        self.access.change(lambda record: record["accounts"][0].update(label="Moss"))
        other = {"id": "kite", "label": "Kite", "role": "operator", "enabled": True, "mail": [], "revision": 1}
        self.access.change(lambda record: record["accounts"].append(other))
        other_cookie = "parlor_room_operator=" + self.access.redeem(self.access.issue(account="kite"))
        for reply, closed, status, outcome, author in (
            ("uncertain", "applied", 503, "allowed", "Moss"),
            ("uncertain", "gone", 503, "terminal", None),
            ("gone", "gone", 409, "terminal", None),
        ):
            with self.subTest(reply=reply, closed=closed):
                item = self.question()
                identifier = item["id"]
                self.shown(item)
                self.gate.answer = reply
                before = self.gate.count("permission_answer")
                self.assertEqual(self.decide(identifier)[0], status)
                if reply == "uncertain":
                    self.assertEqual(self.decide(identifier, "deny", cookie=other_cookie)[0], 503)
                self.assertEqual(self.gate.count("permission_answer"), before + 1)
                self.gate.closed[identifier] = closed
                row = next(line for line in self.shown()["answered"] if line["id"] == identifier)
                self.assertEqual((row["word"], row.get("by")), (outcome, author))

    def test_definitive_gate_refusal_leaves_no_author(self):
        self.access.change(lambda record: record["accounts"][0].update(label="Moss"))
        for reply in ("refused", "no relay"):
            with self.subTest(reply=reply):
                item = self.question()
                self.shown(item)
                self.gate.answer = reply
                self.assertEqual(self.decide(item["id"])[0], 409)
                self.assertEqual(self.shown().get("answered", []), [])

    def test_the_helper_attaches_the_producer_and_the_card_has_the_command_alone(self):
        folder, own = self.transcript.parent, os.geteuid()
        helper = SimpleNamespace(program="agy", folder=folder, permissions=None)
        gate = SimpleNamespace(caller_uid=own, uid=own)
        attend.Helper.open_permissions(helper, gate)
        self.assertEqual((helper.permissions, hasattr(gate, "menu_answers")), (None, False), "one account")
        gate.caller_uid = own + 1
        attend.Helper.open_permissions(helper, gate)
        self.assertIs(helper.permissions, gate.permissions)
        self.assertFalse(gate.permissions.is_wanted())
        (folder / attend.PERMISSIONS_MARK).touch()
        self.assertTrue(gate.permissions.is_wanted())
        looks = json.loads((SCREENS / "agy-1.5.30-menus" / "01-four-menus-widths.json").read_text(encoding="utf-8"))
        for columns in (120, 80):
            with self.subTest(columns=columns):
                look = looks["menus"]["command"][str(columns)]
                menu = read_menu(look["rows"], look["columns"], load_menus("1.5.30", SCREENS))
                card, = self.shown({"id": secrets.token_hex(16), **gate.menu_answers.content(menu)})["pending"]
                self.assertEqual(card["parts"], [{"name": "Command", "text": "   touch alpha.txt"}])

    def test_callers_without_browser_write_access_are_refused(self):
        item = self.question()
        self.shown(item)
        viewer = {"id": "moss", "label": "Moss", "role": "viewer", "enabled": True, "mail": [], "revision": 1}
        self.access.change(lambda record: record["accounts"].append(viewer))
        view_cookie = "parlor_room_operator=" + self.access.redeem(self.access.issue(account="moss"))
        elsewhere = type(self.access)(self.access.path.with_name("other-access.json"))
        other_cookie = "parlor_room_operator=" + elsewhere.redeem(elsewhere.issue())
        for caller, cookie, headers, write, status in (
            ("viewer", view_cookie, {}, True, 403),
            ("another site", other_cookie, {}, True, 401),
            ("writing off", None, {}, False, 409),
        ):
            with self.subTest(caller=caller), patch.object(approvals_api, "under_tap",
                                                           return_value=SimpleNamespace(write=write)):
                self.assertEqual(self.decide(item["id"], cookie=cookie, headers=headers)[0], status)
        self.assertEqual(self.gate.count("permission_answer"), 0)


@unittest.skipUnless(SOCKETS, "needs Unix peer credentials and a non-root account")
class GeminiAgentRefusalTests(TapCase):
    def test_registered_agent_and_room_member_cannot_answer(self):
        self.gate.close()
        endpoint = self.room.root / "gate.sock"
        endpoint.unlink()
        gate = Gate(endpoint)
        self.addCleanup(gate.stop)
        self.link("rivet", provider="gemini", approvals=True,
                  asks={"program": "agy", "folder": "~/work/rivet", "wake": True})
        self.allow("rivet")
        self.link("moss", send=False, owner_process=self.session("moss"))
        self.allow("moss", write=False)
        session = self.settings.sessions["rivet"]
        item = entry(*MENU_PARTS["command"])
        gate.entries = [{**item, "choices": MENU_CHOICES}]
        self.assertEqual([card["id"] for card in json.loads(session.snapshot())["pending"]], [item["id"]])

        self.assertEqual(self.powers("rivet"), ("allowed", True, True))
        body = {"session": "rivet", "id": item["id"], "decision": "allow"}
        self.assertEqual(self.call("/api/decision", body, device="")[0], 401)
        self.rooms.create("Garden", ["moss"])
        self.assertEqual(self.inside("moss", "read", value_of("moss"))["you"]["id"], "moss")
        for member in ("rivet", "moss"):
            with self.subTest(member=member):
                fields = {"session": "rivet", "decision": "allow", "permission": item["id"]}
                reply = (self.ask("decision", value_of(member), **fields) if member == "rivet"
                         else self.inside(member, "decision", value_of(member), **fields))
                self.assertEqual(reply["code"], 422)
                self.assertTrue(any(row.get("member_id") == member for row in self.records("member_request")))
        self.assertEqual(gate.count("permission_answer"), 0)


if __name__ == "__main__":
    unittest.main()
