"""The tap on the server (design first-install.md, sections 4 and 4.3): an agent whose link asks is nowhere until the
person at the page allows it, each agent has a value of its own, the verb `powers` gives an agent its own answer, and
the answer is kept.

A real server runs over real link files, with the real start of the rooms. `TapCase` is also the base of
tests/test_allow_api.py, which has the routes. Every name, value and path is invented.
"""

import contextlib
import hashlib
import http.client
import io
import json
import os
import socket
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import audit, registry, server, sessions, terminal_owner
from parlor_room.access import COOKIE
from parlor_room.onboard import allow_api, powers
from parlor_room.room import agents, catalog, members, pipeline, service, store, wake
from parlor_room.room.pipeline import PostContext, Principal, Refusal
from parlor_room.routes import Request
from parlor_room.transcript import process_start
from test_registry import OWNER, ROOT, Room, own

ORIGIN = "http://parlor-room.test"
# The name of the field that carries the value of an agent on the member socket.
FIELD = "token"
DAY = 24 * 3600
SOCKETS = bool(hasattr(socket, "SO_PEERCRED") and not ROOT
               and terminal_owner.process_identity(os.getpid(), os.geteuid()))
# A session: it sends each request of its input on the socket that the line names, and gives the answer back.
CALLER = """
import json, socket, sys
for line in sys.stdin:
    path, request = json.loads(line)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
        channel.settimeout(10)
        channel.connect(path)
        channel.sendall(json.dumps(request).encode() + b"\\n")
        received = b""
        while piece := channel.recv(65536):
            received += piece
    print(received.decode(), end="", flush=True)
"""


def value_of(name, turn=0):
    """The invented value that an agent keeps in its own file. A link holds only its hash."""
    return f"{name}-{turn}-" * 4


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def open_gate(test, room):
    """The send gate of the agents: a socket of the owner, which nobody asks here."""
    gate = socket.socket(socket.AF_UNIX)
    test.addCleanup(gate.close)
    gate.bind(str(room.root / "gate.sock"))
    own(room.root / "gate.sock")
    return gate


class TapCase(unittest.TestCase):
    """A site with one grant. `link` writes the link of an agent as `join` does: it asks, with a hash of its own."""

    def setUp(self):
        # More agents than the four that a grant allows when it names no number.
        self.room = Room(send=True, max_sessions=8)
        self.addCleanup(self.room.temp.cleanup)
        self.gate = open_gate(self, self.room)
        self.now = [1_800_000_000.0]
        self.count = 0
        self.stack = None
        self.processes = {}
        self.log = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        for owner, name, value in ((powers, "CLOCK", lambda: self.now[0]), (powers, "own_account", lambda: OWNER),
                                   (powers, "CHECK_SECONDS", 0), (registry, "SCAN_SECONDS", 0),
                                   (audit, "_STRICT_FIELDS", True), (server, "STREAM_POLL_SECONDS", 0.01),
                                   # No thread of the wakes: nobody is asked for anything here.
                                   (wake, "consider", lambda room_id, seq: None)):
            self.enterContext(patch.object(owner, name, value))
        # The gate of a session. A call of it says that the server went as far as the gate.
        self.send = self.enterContext(patch.object(sessions.Session, "send", return_value=None))
        self.addCleanup(store.configure, ())
        self.addCleanup(self.stop)
        self.start()

    def stop(self):
        if self.stack is not None:
            self.stack.close()
            self.stack = None

    def start(self):
        """Start the server, or start it again: new settings over the same files."""
        self.stop()
        self.stack = contextlib.ExitStack()
        self.settings = self.room.settings()
        self.stack.enter_context(service.running(self.settings))
        self.rooms = catalog.Catalog.current
        self.folder = Path(self.settings.site.room_data)
        self.device = self.settings.access.redeem(self.settings.access.issue())
        self.server = server.Server(self.settings)
        self.stack.callback(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.stack.callback(self.server.shutdown)

    # The links.

    def link(self, name, turn=0, **changes):
        """Write the link of one agent. `turn` gives it another value, and a change of None takes a field away."""
        row = self.room.row(**{
            "id": name, "label": name.title(), "handle": name, "send": True,
            "input_socket": str(self.room.root / "gate.sock"), "token_sha256": digest(value_of(name, turn)),
            "wake_socket": str(self.room.folder / f"{name}.wake.sock"),
            "asks": {"program": "claude", "folder": f"~/work/{name}", "wake": True}, **changes})
        if not row["send"]:
            del row["input_socket"]
        self.room.write(f"{name}.json", {key: value for key, value in row.items() if value is not None})

    def unlink(self, name):
        (self.room.folder / f"{name}.json").unlink()

    def session(self, name):
        """Start a process that stands for the session of an agent; return its PID and start for the link."""
        process = subprocess.Popen([sys.executable, "-c", CALLER], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   encoding="utf-8", **({"user": OWNER} if ROOT else {}))
        self.addCleanup(process.wait)
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.stdin.close)
        self.processes[name] = process
        ticks = None
        while ticks is None:
            ticks = process_start(process.pid)
        return {"pid": process.pid, "start_ticks": ticks}

    # The page.

    def tap(self, word, name, **fields):
        """One change of the page as its route does it for a signed-in device: the status and the answer."""
        handler = allow_api.ROUTES["POST", f"/api/agents/{word}"].handler
        response = handler(Request(self.settings, {}, {"agent": name, **fields}, SimpleNamespace(allowed=lambda: True)))
        return response.code, response.data

    def allow(self, name, handle=None, write=True, wake=True):
        status, answer = self.tap("allow", name, handle=handle or name, write=write, wake=wake)
        self.assertEqual(status, 200, answer)
        return answer["agent"]

    def state(self, name):
        """The state of an agent under the tap, or None for one that is not there."""
        tap = self.settings.powers.look().taps.get(name)
        return None if tap is None else tap.state

    def open(self, path, body=None, device=None, origin=ORIGIN):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        self.addCleanup(connection.close)
        headers = {"Host": "parlor-room.test", "Content-Type": "application/json"}
        if origin:
            headers["Origin"] = origin
        if device != "":
            headers["Cookie"] = f"{COOKIE}={device or self.device}"
        connection.request("GET" if body is None else "POST", path, None if body is None else json.dumps(body), headers)
        return connection, connection.getresponse()

    def call(self, path, body=None, **fields):
        connection, answer = self.open(path, body, **fields)
        try:
            data = answer.read()
            return answer.status, json.loads(data) if data else None
        finally:
            connection.close()

    def where(self, name):
        """What a list, a stream, a page of history, a send and the list of the rooms answer for this ID."""
        connection, stream = self.open(f"/api/events?session={name}")
        connection.close()
        return (name in [row["id"] for row in self.call("/api/sessions")[1]["sessions"]], stream.status,
                self.call(f"/api/history?session={name}")[0],
                self.call("/api/send", {"session": name, "text": "Hello, Rivet.", "generation": "a" * 32}),
                name in [row["id"] for row in self.call("/api/rooms")[1]["sessions"]])

    def records(self, action=None):
        rows = [{key: value for key, value in json.loads(line).items() if key != "time"}
                for line in self.log.getvalue().splitlines() if line.startswith("{")]
        return [row for row in rows if action in (None, row["action"])]

    # The rooms.

    def say(self, room_id, text):
        """A message of the person in a room: the IDs of the agents that it names."""
        self.count += 1
        seq = pipeline.operator_post(pipeline.real_gates(), PostContext(
            room_id, Principal("operator", "operator"), f"{self.count:032x}", text, device_owner="device")).seq
        with store.transaction(room_id) as tx:
            return store.get(tx, seq)["mentions"]

    def seat(self, room_id, name):
        """The place of an agent in a room: whether it is active there, and whether the room can wake it."""
        with store.transaction(room_id) as tx:
            member = members.Roster.find(tx.room, name)
            return members.Roster.is_active(tx.room, name), member is not None and member.wake_socket is not None

    def refused(self, code, error, call, *args):
        with self.assertRaises(Refusal) as caught:
            call(*args)
        self.assertEqual((caught.exception.code, caught.exception.error), (code, error))

    # The member socket.

    def ask(self, verb, value, **fields):
        """One request of this test process, which is no session: the answer."""
        with contextlib.closing(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)) as channel:
            channel.settimeout(10)
            channel.connect(str(self.folder / "agents.sock"))
            channel.sendall(json.dumps({"id": "a" * 32, "verb": verb, FIELD: value, **fields}).encode() + b"\n")
            received = b""
            while piece := channel.recv(65536):
                received += piece
        return json.loads(received)

    def answer(self, *args, **fields):
        answer = self.ask(*args, **fields)
        return answer.get("code", 200), answer.get("error")

    def inside(self, name, verb, value, **fields):
        """The same from inside the session of an agent."""
        process = self.processes[name]
        request = {"id": "a" * 32, "verb": verb, FIELD: value, **fields}
        process.stdin.write(json.dumps([str(self.folder / "agents.sock"), request]) + "\n")
        process.stdin.flush()
        return json.loads(process.stdout.readline())

    def powers(self, name, turn=0):
        """What the helper of an agent gets: the answer, `write` and `wake`."""
        answer = self.ask("powers", value_of(name, turn))
        self.assertEqual(set(answer), {"id", "ok", "answer", "write", "wake"}, "and nothing else")
        return answer["answer"], answer["write"], answer["wake"]


class StateTests(TapCase):
    def test_an_agent_is_nowhere_until_allow_and_again_after_take_back(self):
        for name in ("rivet", "moss"):
            self.link(name)
        self.allow("moss")
        garden = self.rooms.create("Garden", ["moss"]).id
        nowhere = self.where("nobody")
        self.assertEqual(nowhere, (False, 404, 404, (404, {"error": "Unknown session"}), False))
        for state, word in (("asks", None), ("not_now", "not-now")):
            with self.subTest(state=state):
                if word:
                    self.assertEqual(self.tap(word, "rivet")[0], 200)
                self.assertEqual((self.state("rivet"), self.where("rivet")), (state, nowhere), "as an unknown ID")
                self.assertNotIn("rivet", agents.linked())
                self.refused(409, "not_linked", self.rooms.create, "Orchard", ["rivet"])
                self.assertEqual(self.say(garden, "@rivet Which beans?"), [], "its name is the name of nobody")

        self.allow("rivet")
        listed, stream, history, send, in_rooms = self.where("rivet")
        self.assertEqual((listed, stream, send, in_rooms), (True, 200, (200, {"ok": True}), True))
        self.assertNotEqual(history, 404)
        session = self.settings.sessions["rivet"]
        self.assertEqual(agents.state(session)["state"], "ready")
        orchard = self.rooms.create("Orchard", ["rivet", "moss"]).id
        self.assertEqual((self.say(orchard, "@rivet Which apples?"), self.seat(orchard, "rivet")), (["rivet"], (True, True)))
        # "The room can wake it" off: the record of the agent has no wake socket, in its rooms too.
        for wake_on in (False, True):
            self.assertEqual(self.tap("powers", "rivet", wake=wake_on)[0], 200)
            self.assertEqual((agents.linked()["rivet"].wake_socket is not None, self.seat(orchard, "rivet")),
                             (wake_on, (True, wake_on)))

        self.assertEqual(self.tap("take-back", "rivet")[0], 200)
        self.assertEqual((self.state("rivet"), self.where("rivet")), ("taken_back", nowhere))
        self.assertEqual(agents.state(session), {"state": "not_linked", "line": agents.TAKEN_BACK})
        # Its place in the room stays, and nobody is there.
        self.assertEqual((self.rooms.rooms_of("rivet"), self.seat(orchard, "rivet")), ([orchard], (False, False)))

        # A new "Allow" brings it back to the same rooms with the same handle.
        self.assertEqual(self.allow("rivet")["handle"], "rivet")
        self.assertEqual((self.rooms.rooms_of("rivet"), self.seat(orchard, "rivet")), ([orchard], (True, True)))
        with store.transaction(orchard) as tx:
            self.assertEqual(members.Handles(tx).present["rivet"], "rivet")

    def test_not_now_is_kept_and_forgotten_only_after_thirty_days_away(self):
        for name in ("rivet", "moss"):
            self.link(name)
        self.allow("moss")
        self.assertEqual(self.tap("not-now", "rivet")[0], 200)
        # No new link, no restart of the agent and no restart of the server brings the card back.
        self.link("rivet", label="Rivet again")
        self.assertEqual(self.state("rivet"), "not_now")
        self.start()
        self.assertEqual((self.state("rivet"), self.state("moss")), ("not_now", "allowed"))
        for days, kept in ((29, "not_now"), (31, "asks")):
            with self.subTest(days=days):
                for name in ("rivet", "moss"):
                    self.unlink(name)
                self.assertIsNone(self.state("rivet"))
                self.now[0] += days * DAY
                self.settings.powers.look()
                for name in ("rivet", "moss"):
                    self.link(name)
                self.assertEqual((self.state("rivet"), self.state("moss")), (kept, "allowed"), "an allowed one is kept")

    def test_the_same_id_with_another_hash_or_from_another_account_asks_anew(self):
        self.link("rivet")
        self.allow("rivet", handle="pebble")
        self.link("rivet", turn=1)
        self.assertEqual((self.state("rivet"), "rivet" in self.settings.sessions), ("asks", False))
        # Nothing of the old answer is left: the agent with the hash of before asks too.
        self.link("rivet")
        self.assertEqual(self.state("rivet"), "asks")

        self.allow("rivet", handle="pebble")
        listed, links, taken, checked = self.settings.registry.snapshot()
        moved = {**checked, "rivet": {**checked["rivet"], "owner_uid": OWNER + 1}}
        with patch.object(self.settings.registry, "snapshot", return_value=(listed, links, taken, moved)):
            self.assertEqual(self.settings.powers.look().taps["rivet"].state, "asks")
        self.assertEqual(self.state("rivet"), "asks", "and the old row went")

    def test_an_answered_id_stays_under_the_tap_when_its_link_asks_no_more(self):
        for name in ("rivet", "moss"):
            self.link(name)
        self.allow("rivet", handle="pebble")
        self.assertEqual(self.tap("not-now", "moss")[0], 200)
        for name in ("rivet", "moss"):
            self.link(name, asks=None)
        self.assertEqual((self.state("rivet"), self.state("moss")), ("allowed", "not_now"))
        # The handle of its own link gives the one that was put off no way in.
        self.assertEqual((sorted(self.settings.sessions), {name: member.handle for name, member in agents.linked().items()}),
                         (["rivet"], {"rivet": "pebble"}))
        self.assertEqual(self.call("/api/agents"), (200, {"agents": []}))
        # Neither a store that breaks now nor a link with no hash at all shows an agent that had an answer.
        path = self.folder / powers.AGENTS_NAME
        good = path.read_bytes()
        path.write_bytes(b"no database " * 400)
        self.assertEqual((sorted(self.settings.sessions), sorted(agents.linked())), ([], []))
        path.write_bytes(good)
        self.assertEqual(sorted(self.settings.sessions), ["rivet"])
        for name in ("rivet", "moss"):
            self.link(name, asks=None, handle=None, token_sha256=None, wake_socket=None)
        self.assertEqual((sorted(self.settings.sessions), sorted(agents.linked())), ([], []))
        # Its answer is kept for the agent with the hash.
        for name in ("rivet", "moss"):
            self.link(name)
        self.assertEqual((self.state("rivet"), self.state("moss")), ("allowed", "not_now"))

    def test_an_answered_id_with_another_hash_and_no_question_is_not_allowed(self):
        cases = (("rivet", "allowed", ("allow",)), ("moss", "taken_back", ("allow", "take-back")),
                 ("scout", "not_now", ("not-now",)))
        for name, answer, words in cases:
            with self.subTest(answer=answer):
                self.link(name)
                for word in words:
                    if word == "allow":
                        self.allow(name)
                    else:
                        self.assertEqual(self.tap(word, name)[0], 200)
                self.assertEqual(self.state(name), answer)
                self.link(name, turn=1, asks=None)
                # Each look, and also a new start of the server, gives the same.
                for again in (False, True):
                    if again:
                        self.start()
                    for _ in range(2):
                        self.assertEqual((self.state(name), name in self.settings.sessions, name in agents.linked()),
                                         ("asks", False, False))
                # The answer is still that of the agent with the hash of before.
                self.link(name)
                self.assertEqual(self.state(name), answer)
                # A new agent that asks gets a card, and the person can allow it.
                self.link(name, turn=1)
                self.assertEqual(self.state(name), "asks")
                self.allow(name)
                self.assertIn(name, self.settings.sessions)

    def test_a_write_that_failed_allows_nobody_until_the_store_works(self):
        for name in ("rivet", "moss"):
            self.link(name)
            self.allow(name)
        self.link("moss", turn=1)
        with patch.object(self.settings.powers, "write", side_effect=OSError):
            self.assertEqual((self.state("rivet"), sorted(self.settings.sessions)), ("asks", []))
            self.assertEqual(self.call("/api/agents")[0], 503)
            # What had to be written is gone with this link, so the answers in memory are right again.
            self.unlink("moss")
            self.assertEqual((self.state("rivet"), sorted(self.settings.sessions)), ("allowed", ["rivet"]))

    def test_a_switch_that_is_off_answers_a_send_before_the_gate(self):
        self.link("rivet")
        self.link("moss", send=False)
        self.link("kite", asks=None)
        self.allow("rivet")
        self.allow("moss", write=False)

        def draft(name):
            return {"session": name, "text": "Hello, Rivet.", "generation": "a" * 32}

        stop = {"session": "rivet", "action": "stop", FIELD: "b" * 32, "generation": "a" * 32}
        off = (409, {"error": "write_off"})
        with patch.object(sessions.Session, "control") as control:
            self.assertEqual((self.call("/api/send", draft("rivet")), self.send.call_count), ((200, {"ok": True}), 1))
            self.assertEqual(self.tap("powers", "rivet", write=False)[0], 200)
            self.assertEqual((self.call("/api/send", draft("rivet")), self.call("/api/control", stop)), (off, off))
            actor = self.settings.access.principal(self.device)
            self.assertEqual(self.records()[-1], {"action": "turn_control", "result": "refused", "code": "write_off",
                                                  "actor_id": actor.account_id, "device_id": actor.device_id})
            # Its owner never gave the power to write.
            self.assertEqual(self.call("/api/send", draft("moss")), off)
            self.assertEqual(self.send.call_count, 1)
            control.assert_not_called()
            # A link that never asked has no switch.
            self.assertEqual((self.call("/api/send", draft("kite")), self.send.call_count), ((200, {"ok": True}), 2))

    def test_a_store_that_cannot_be_read_allows_nobody_and_stops_no_agent_of_before(self):
        for name in ("rivet", "moss"):
            self.link(name)
        self.link("kite", asks=None)
        self.allow("rivet")
        path, aside = self.folder / powers.AGENTS_NAME, self.folder / "aside.sqlite"
        good = path.read_bytes()

        def damage():
            path.write_bytes(b"no database " * 400)

        def make_a_link():
            path.rename(aside)
            path.symlink_to(aside)

        def open_to_others():
            path.chmod(0o644)

        def repair():
            if path.is_symlink():
                path.unlink()
            aside.unlink(missing_ok=True)
            path.write_bytes(good)
            path.chmod(0o600)

        for name, harm in (("damaged", damage), ("a link", make_a_link), ("open to others", open_to_others)):
            with self.subTest(name):
                harm()
                status, answer = self.call("/api/agents")
                self.assertEqual((status, answer["error"], bool(answer["line"])), (503, "agents_off", True))
                self.assertEqual(self.tap("allow", "moss", handle="moss", write=True, wake=True)[0], 503)
                self.assertEqual((sorted(self.settings.sessions), sorted(agents.linked())), (["kite"], ["kite"]))
                repair()
                self.assertEqual((self.state("rivet"), self.state("moss"), sorted(self.settings.sessions)),
                                 ("allowed", "asks", ["kite", "rivet"]))

    def test_a_site_and_links_of_before_go_on_with_no_row_and_no_file(self):
        self.link("kite", asks=None)
        self.link("scout", asks=None, handle=None)
        self.assertEqual((sorted(self.settings.sessions), {name: member.handle for name, member in agents.linked().items()}),
                         (["kite", "scout"], {"kite": "kite", "scout": None}))
        self.assertEqual(self.call("/api/agents"), (200, {"agents": []}))
        self.assertEqual(self.tap("allow", "kite", handle="kite", write=True, wake=True)[0], 404)
        draft = {"session": "kite", "text": "Hello, Kite.", "generation": "a" * 32}
        self.assertEqual(self.call("/api/send", draft), (200, {"ok": True}))
        self.assertEqual((self.settings.powers.look().taps, (self.folder / powers.AGENTS_NAME).exists()), ({}, False))


@unittest.skipUnless(SOCKETS, "needs SO_PEERCRED, /proc and no root")
class SocketTests(TapCase):
    def test_powers_gives_the_answer_of_the_page_and_a_member_verb_needs_allow(self):
        for name in ("rivet", "moss"):
            self.link(name)
        self.allow("moss")
        no_room = (403, "member_not_active")
        self.assertEqual((self.powers("rivet"), self.answer("read", value_of("rivet"))), (("asks", False, False), no_room))
        self.assertEqual(self.tap("not-now", "rivet")[0], 200)
        for _ in range(2):
            self.assertEqual((self.powers("rivet"), self.answer("read", value_of("rivet"))),
                             (("not_now", False, False), no_room), "a question changes no state")
        self.allow("rivet")
        garden = self.rooms.create("Garden", ["rivet", "moss"]).id
        self.assertEqual((self.powers("rivet"), self.answer("read", value_of("rivet"))), (("allowed", True, True), (200, None)))
        # A switch that goes off counts at the next question.
        self.assertEqual(self.tap("powers", "rivet", write=False)[0], 200)
        self.assertEqual(self.powers("rivet"), ("allowed", False, True))
        self.assertEqual(self.tap("take-back", "rivet")[0], 200)
        self.assertEqual(self.powers("rivet"), ("taken_back", False, False))
        for room in ({}, {"room": garden}):
            self.assertEqual(self.answer("read", value_of("rivet"), **room), no_room, "as an agent in no room")

    def test_only_the_agent_gets_its_own_answer_and_no_verb_of_a_member_allows(self):
        for name in ("rivet", "moss"):
            self.link(name)
        self.link("kite", asks=None)
        self.allow("moss")
        unknown = self.ask("powers", "x" * 40)
        self.assertEqual((unknown["code"], unknown["error"]), (403, "member_auth_refused"))
        self.assertEqual(self.ask("powers", value_of("kite")), unknown, "a link that never asked is nobody here")
        # No ID and no name of another agent brings its answer.
        for more in ({"member": "moss"}, {"agent": "moss"}, {"handle": "moss"}, {"room": ["moss"]}):
            with self.subTest(more=more):
                self.assertEqual(self.answer("powers", value_of("rivet"), **more), (422, "invalid_message"))
        # A verb that only the page has.
        for verb in ("allow", "agents/allow", "not-now", "take-back"):
            with self.subTest(verb=verb):
                self.assertEqual(self.answer(verb, value_of("rivet"), agent="rivet", handle="rivet", write=True, wake=True),
                                 (422, "invalid_message"))
        self.assertEqual((self.powers("rivet"), self.state("rivet"), self.state("moss")),
                         (("asks", False, False), "asks", "allowed"))
        for name in ("rivet", "moss", "kite"):
            self.assertNotIn(value_of(name), self.log.getvalue())
            self.assertNotIn(digest(value_of(name)), self.log.getvalue())

    def test_two_agents_of_one_account_have_two_values_and_each_needs_its_own_session(self):
        for name in ("rivet", "moss"):
            self.link(name, send=False, owner_process=self.session(name))
            self.allow(name, write=False)
        hashes = {self.settings.registry.links[name].token_sha256 for name in ("rivet", "moss")}
        self.assertEqual(len(hashes), 2)
        self.rooms.create("Garden", ["rivet", "moss"])
        for name, other in (("rivet", "moss"), ("moss", "rivet")):
            with self.subTest(name=name):
                mine = self.inside(name, "read", value_of(name))
                self.assertEqual((mine["ok"], mine["you"]["id"]), (True, name))
                # The value of the other one from this session, and its own from a process that is not below it.
                self.assertEqual(self.inside(name, "read", value_of(other))["error"], "member_auth_refused")
                self.assertEqual(self.answer("read", value_of(name)), (403, "member_auth_refused"))
                # Its helper is no child of the session: the value alone names the agent.
                self.assertEqual(self.powers(name), ("allowed", False, True))

    def test_links_of_before_with_one_value_for_the_account_still_work(self):
        shared = digest(value_of("account"))
        for name in ("kite", "scout"):
            self.link(name, asks=None, send=False, token_sha256=shared, owner_process=self.session(name))
        self.rooms.create("Garden", ["kite", "scout"])
        for name in ("kite", "scout"):
            self.assertEqual(self.inside(name, "read", value_of("account"))["you"], {"id": name, "handle": name})
        self.assertFalse((self.folder / powers.AGENTS_NAME).exists())


if __name__ == "__main__":
    unittest.main()
