"""The one member socket of the site, with real processes: who the caller is, which room it gets, and what it can learn.

A session is a process of its own that runs the member command below itself. All sessions belong to the account that runs
the tests, and all but one share one token and one member file. Every name is invented.
"""

import contextlib
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import registry, terminal_owner
from parlor_room.room import agents, catalog, cli, endpoint, members, service, store, wake, wake_owner
from parlor_room.room.endpoint import Answer
from test_room_catalog import RoomsCase, row_of

ROOT = Path(__file__).resolve().parents[1]
SHARED, OWN = "5a" * 32, "6b" * 32
# A session: it runs each command of its input below itself and gives the result back.
SESSION = """
import json, subprocess, sys
for line in sys.stdin:
    argv, text = json.loads(line)
    done = subprocess.run(argv, input=text, capture_output=True, encoding="utf-8")
    print(json.dumps([done.returncode, done.stdout, done.stderr]), flush=True)
"""


@unittest.skipUnless(hasattr(socket, "SO_PEERCRED") and os.geteuid() > 0
                     and terminal_owner.process_identity(os.getpid(), os.geteuid()), "needs SO_PEERCRED, /proc and no root")
class SiteCase(RoomsCase):
    """Rivet, Moss and Kite share an account token. Scout has one of its own and no pinned process."""

    def setUp(self):
        self.sessions = {}
        for name in ("rivet", "moss", "kite"):
            process = subprocess.Popen([sys.executable, "-c", SESSION], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       encoding="utf-8", cwd=ROOT)
            self.addCleanup(process.wait)
            self.addCleanup(process.stdout.close)
            self.addCleanup(process.stdin.close)
            self.sessions[name] = process
        super().setUp()
        for name, token in (("rivet", SHARED), ("moss", SHARED), ("kite", SHARED), ("scout", OWN)):
            self.links[name] = replace(self.links[name], token_sha256=hashlib.sha256(token.encode()).hexdigest())
        self.asks, self.nudges = [], []
        self.enterContext(patch.object(endpoint, "ask", lambda *args: self.asks.append(args[0]) or Answer("accepted", written=True)))
        self.enterContext(patch.object(wake, "nudge", lambda room_id, member_id, **_: self.nudges.append((room_id, member_id))))
        self.member_file = self.write_member("member.json", SHARED)
        self.enterContext(service.running(self.settings))
        self.rooms = catalog.Catalog.current

    def configuration(self):
        config = super().configuration()
        for row in config["sessions"]:
            row["owner_uid"] = os.geteuid()
            if row["id"] in self.sessions:
                pid = self.sessions[row["id"]].pid
                row["owner_process"] = {"pid": pid, "start_ticks": terminal_owner.process_identity(pid, os.geteuid())[1]}
        return config

    def write_member(self, name, token, **fields):
        """A member file as the first link makes it: no agent and no room."""
        for path, text in ((self.folder / f"{name}.token", token), (self.folder / name, json.dumps({
                "kind": "local", "socket": str(self.folder / "agents.sock"), "console_uid": os.geteuid(),
                "token_file": str(self.folder / f"{name}.token"), **fields}))):
            path.write_text(text)
            path.chmod(0o600)
        return self.folder / name

    def argv(self, *args, file=None):
        return [sys.executable, "-B", "-m", "parlor_room", "member", "--member", str(file or self.member_file), *map(str, args)]

    def run_in(self, name, *args, text="", file=None):
        """Run the member command inside a session; return its status, output and errors."""
        process = self.sessions[name]
        process.stdin.write(json.dumps([self.argv(*args, file=file), text]) + "\n")
        process.stdin.flush()
        return json.loads(process.stdout.readline())

    def ask(self, verb, token=SHARED, **fields):
        """One request of this test process, which is no session: the bytes of the answer."""
        with contextlib.closing(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)) as channel:
            channel.settimeout(10)
            channel.connect(str(self.folder / "agents.sock"))
            channel.sendall(json.dumps({"id": "a" * 32, "verb": verb, "token": token, **fields}).encode() + b"\n")
            received = b""
            while piece := channel.recv(65536):
                received += piece
        return received

    def answer(self, *args, **fields):
        answer = json.loads(self.ask(*args, **fields))
        return answer.get("code", 200), answer.get("error")

    def records(self, action=None):
        rows = [json.loads(line) for line in self.log.getvalue().splitlines() if line.startswith("{")]
        return [{key: value for key, value in row.items() if key != "time"} for row in rows if action in (None, row["action"])]


class CallerTests(SiteCase):
    def test_two_agents_with_one_member_file_are_each_themselves(self):
        room = self.rooms.create("Garden", ["rivet", "moss"]).id
        self.say(room, "@everyone Which beans?")
        for name in ("rivet", "moss"):
            status, out, error = self.run_in(name, "read")
            self.assertEqual((status, error), (0, ""), out)
            self.assertIn(f"You are @{name}.", out)
            trigger = re.search(r"member post ([0-9a-f]{32}) --room " + room, out)[1]
            self.assertEqual(self.run_in(name, "post", trigger, "--room", room, text=f"{name} says runner beans.")[0], 0)
        self.assertEqual([row[0] for row in self.query(room, "SELECT sender_id FROM messages WHERE trigger_id IS NOT NULL")],
                         ["rivet", "moss"])

    def test_no_file_and_no_variable_makes_one_agent_another(self):
        room = self.rooms.create("Garden", ["rivet", "moss"]).id
        self.say(room, "@moss Which beans?")
        trigger = self.query(room, "SELECT trigger_id FROM reply_triggers")[0][0]
        # Rivet says in its file that it is Moss, and takes the ask of Moss.
        forged = self.write_member("forged.json", SHARED, id="moss", room=room)
        self.assertIn("You are @rivet.", self.run_in("rivet", "read", file=forged)[1])
        status, _, error = self.run_in("rivet", "post", trigger, "--room", room, text="I am Moss.", file=forged)
        self.assertEqual(status, 1)
        self.assertIn("409", error)
        self.assertNotIn("I am Moss.", self.texts(room))

    def test_a_shell_of_the_account_and_a_caller_below_two_sessions_are_nobody(self):
        self.rooms.create("Garden", ["rivet", "moss"])
        self.log.truncate(0)
        self.log.seek(0)
        done = subprocess.run(self.argv("read"), capture_output=True, encoding="utf-8", cwd=ROOT)
        self.assertEqual(done.returncode, 1)
        self.assertIn("403 member_auth_refused", done.stderr)
        self.assertEqual(self.records("member_auth"), [{"action": "member_auth", "result": "peer_refused"}])
        # Moss is registered with a process above the one of Rivet, so a command of Rivet is below both.
        above = {"pid": os.getpid(), "start_ticks": terminal_owner.process_identity(os.getpid(), os.geteuid())[1]}
        with patch.object(self.settings.sessions["moss"].adapter, "owner_process", above):
            status, _, error = self.run_in("rivet", "read")
        self.assertEqual(status, 1)
        self.assertIn("403 member_auth_refused", error)
        self.assertEqual(len(self.records("member_auth")), 2)
        self.assertEqual(self.run_in("rivet", "read")[0], 0)

    def test_an_agent_without_a_process_needs_a_token_of_its_own(self):
        self.rooms.create("Garden", ["scout", "rivet"])
        self.assertEqual(self.answer("read", token=OWN), (200, None))
        self.links["scout"] = replace(self.links["scout"], token_sha256=self.links["rivet"].token_sha256)
        self.assertEqual(self.answer("read"), (403, "member_auth_refused"))
        self.assertIn("You are @rivet.", self.run_in("rivet", "read")[1], "the walk still finds the other one")


class TakenTests(SiteCase):
    def test_an_agent_whose_handle_is_taken_is_told_and_gets_no_further(self):
        self.rooms.create("Garden", ["scout"])
        taken = self.links.pop("scout")
        with patch.object(self.settings.registry, "taken", {"scout": taken}):
            for verb, fields in (("read", {}), ("idle", {"member": "scout"}), ("ack", {"through": 1, "room": self.ids()[0]})):
                with self.subTest(verb=verb):
                    self.assertEqual(self.answer(verb, token=OWN, **fields), (409, "handle_taken"))
            self.assertEqual(self.answer("read", token="7c" * 32), (403, "member_auth_refused"))
            # So the link command can say it, over the real socket.
            own = self.write_member("scout.json", OWN)
            with self.assertRaisesRegex(ValueError, "The handle scout belongs to another agent"):
                registry.confirm(own, "scout", "scout")
        self.assertIsNone(registry.confirm(self.member_file, "rivet", "rivet"), "known, and in no room")
        with patch.object(registry, "SCAN_SECONDS", 0):
            self.assertIn("did not take this link", registry.confirm(self.member_file, "nobody", "nobody"))
        self.assertEqual(self.answer("read", token=OWN), (403, "member_auth_refused"))


class IdleTests(SiteCase):
    def test_an_idle_note_names_an_agent_of_its_account_and_token_and_reaches_all_its_rooms(self):
        first, second = (self.rooms.create(label, ["rivet", "moss"]).id for label in ("Garden", "Orchard"))
        self.rooms.create("Meadow", ["moss"])
        self.assertEqual(self.answer("idle", member="rivet"), (200, None))
        self.assertEqual(sorted(self.nudges), sorted([(first, "rivet"), (second, "rivet")]))
        self.nudges.clear()
        self.assertEqual(self.answer("idle", member="rivet", room=second), (200, None))
        self.assertEqual(self.nudges, [(second, "rivet")])
        for fields in ({}, {"member": "scout"}, {"member": "nobody"}, {"member": ""}, {"member": "rivet", "token": OWN},
                       {"member": ["rivet"]}, {"member": "rivet", "token": "7c" * 32}):
            with self.subTest(fields=fields):
                self.assertEqual(self.answer("idle", **fields), (403, "member_auth_refused"))
        with patch.object(self.settings.sessions["rivet"], "_owner_uids", (os.geteuid() + 1,)):
            self.assertEqual(self.answer("idle", member="rivet"), (403, "member_auth_refused"), "another account")
        self.assertEqual(self.nudges, [(second, "rivet")])
        # A token that names one agent needs no name.
        self.rooms.create("Hall", ["scout"])
        self.assertEqual(self.answer("idle", token=OWN), (200, None))

    def test_the_wake_endpoint_of_an_owner_sends_it(self):
        room = self.rooms.create("Garden", ["rivet", "moss"]).id
        gate = SimpleNamespace(member_file=str(self.member_file), member="moss")
        wake_owner.WakeGate.signal_idle(gate)
        self.assertEqual(self.nudges, [(room, "moss")])
        self.assertEqual(self.records("wake_idle"), [{"action": "wake_idle", "result": "sent"}])

    def test_every_other_verb_with_a_member_is_refused(self):
        room = self.rooms.create("Garden", ["scout"]).id
        fields = {"read": {}, "ack": {"through": 1}, "image": {"seq": 1},
                  "post": {"trigger": "b" * 32, "client_msg_id": "c" * 32, "body": "Hello."}, "working": {"trigger": "b" * 32},
                  "decline": {"trigger": "b" * 32, "reason": "declined"}, "note": {"client_msg_id": "c" * 32, "body": "Hello."}}
        self.assertEqual(set(fields), set(members.Request.FIELDS) - {"idle"})
        for verb, more in fields.items():
            with self.subTest(verb=verb):
                self.assertEqual(self.answer(verb, token=OWN, room=room, member="scout", **more), (422, "invalid_message"))
                # The field does not help a caller that nobody knows either.
                self.assertEqual(self.answer(verb, room=room, member="rivet", **more), (403, "member_auth_refused"))


class RoomTests(SiteCase):
    def test_a_command_without_a_room_goes_to_the_only_one_and_never_guesses(self):
        ack = {"through": 0}
        self.assertEqual(self.answer("ack", token=OWN, **ack), (403, "member_not_active"), "in no room")
        self.rooms.create("Meadow", ["rivet"])
        garden = self.rooms.create("Garden", ["scout"]).id
        self.assertEqual(self.answer("ack", token=OWN, **ack), (200, None))
        orchard = self.rooms.create("Orchard", ["scout"]).id
        self.assertEqual(json.loads(self.ask("ack", token=OWN, **ack)), {
            "id": "a" * 32, "ok": False, "code": 409, "error": "room_needed", "retry_after": None,
            "rooms": [{"id": garden, "label": "Garden"}, {"id": orchard, "label": "Orchard"}]}, "its own rooms and no other")

    def test_a_note_names_its_room_and_goes_nowhere_else(self):
        mine, other = (self.rooms.create(label, ["scout"]).id for label in ("Garden", "Orchard"))
        words = {"client_msg_id": "c" * 32, "body": "The tests are green."}
        self.assertEqual(self.answer("note", token=OWN, **words), (409, "room_needed"), "no room is guessed")
        self.answer("note", token=OWN, room=mine, to="operator", **words)
        for room, notes in ((mine, [["operator"]]), (other, [])):
            with store.transaction(room) as tx:
                self.assertEqual([note["mentions"] for note in store.Notes.after(tx, 0, 10)], notes)

    def test_a_room_that_is_not_mine_gives_the_bytes_of_one_that_is_not_there(self):
        # More refused requests than an agent has in one minute.
        self.enterContext(patch.object(members, "REQUEST_LIMIT", 100))
        mine = self.rooms.create("Garden", ["scout"]).id
        other = self.rooms.create("Orchard", ["rivet"]).id
        left = self.rooms.create("Meadow", ["scout", "rivet"]).id
        self.change("remove", left, "scout")
        deleted = self.rooms.create("Hall", ["scout"]).id
        self.rooms.delete(deleted, 1, False)
        service.closed(deleted)
        for verb, fields in (("read", {}), ("ack", {"through": 1}), ("idle", {}), ("image", {"seq": 1}),
                             ("post", {"trigger": "b" * 32, "client_msg_id": "c" * 32, "body": "Hello."})):
            answers, records = set(), []
            for room in ("r-00000000", "nowhere", "", other, left, deleted):
                with self.subTest(verb=verb, room=room):
                    self.log.truncate(0)
                    self.log.seek(0)
                    answers.add(self.ask(verb, token=OWN, room=room, **fields))
                    records.append(self.records())
            self.assertEqual(len(answers), 1)
            self.assertEqual(json.loads(answers.pop()), {"id": "a" * 32, "ok": False, "code": 403,
                                                         "error": "member_not_active", "retry_after": None})
            self.assertEqual(records, [[{"action": f"member_{verb}", "result": "member_not_active", "member_id": "scout",
                                         "correlation_id": "a" * 32}]] * 6)
        self.assertEqual(self.answer("read", token=OWN, room=mine), (200, None))
        for room in (None, 7, [mine]):
            self.assertEqual(self.answer("read", token=OWN, room=room), (422, "invalid_message"))
        self.assertEqual(self.answer("ack", token=OWN, through=1), (200, None), "its only room")

    def test_the_same_rooms_are_read_whatever_the_request_names(self):
        for label in ("Garden", "Orchard"):
            self.rooms.create(label, ["scout"])
        other = self.rooms.create("Meadow", ["rivet"]).id
        seen = []
        real = store.transaction

        def watched(room_id):
            seen.append(room_id)
            return real(room_id)

        with patch.object(store, "transaction", watched):
            for room in ("nowhere", other):
                self.ask("read", token=OWN, room=room)
        self.assertEqual(seen[:2], seen[2:])

    def test_read_without_a_room_gives_the_one_that_waits_longest(self):
        now = [store.CLOCK()]
        self.enterContext(patch.object(store, "CLOCK", lambda: now[0]))
        garden, orchard, meadow = (self.rooms.create(label, ["scout", "rivet"]).id for label in ("Garden", "Orchard", "Meadow"))

        def read(**fields):
            now[0] += 1
            answer = json.loads(self.ask("read", token=OWN, **fields))
            return answer["room"]["id"], [(room["id"], room["count"]) for room in answer["waiting"]]

        self.assertEqual(read(), (garden, []), "nothing waits")
        now[0] += 1
        self.say(meadow, "Good morning.")
        now[0] += 1
        self.say(orchard, "Good morning.")
        self.assertEqual(read(), (meadow, []), "the oldest unread message")
        now[0] += 1
        self.say(orchard, "@scout Which apples?")
        now[0] += 1
        self.say(garden, "@scout Which beans?")
        now[0] += 1
        self.say(garden, "@everyone And the water?")
        self.assertEqual(read(), (orchard, [(garden, 2)]), "the oldest open ask")
        self.assertEqual(read(room=garden), (garden, [(orchard, 1)]))
        trigger = self.query(orchard, "SELECT trigger_id FROM reply_triggers WHERE member_id = 'scout'")[0][0]
        self.assertEqual(self.answer("decline", token=OWN, room=orchard, trigger=trigger, reason="declined"), (200, None))
        self.assertEqual(read(), (garden, []))
        # A trigger of one room is unknown in another.
        self.assertEqual(self.answer("decline", token=OWN, room=garden, trigger=trigger, reason="declined")[0], 409)

    def test_an_agent_in_no_room(self):
        self.rooms.create("Garden", ["rivet"])
        self.assertEqual(self.answer("read", token=OWN), (403, "member_not_active"))
        self.assertEqual(self.answer("idle", token=OWN), (403, "member_not_active"))

    def test_the_budget_is_that_of_a_room_and_an_agent(self):
        garden, orchard = (self.rooms.create(label, ["scout"]).id for label in ("Garden", "Orchard"))
        with patch.object(members, "REQUEST_LIMIT", 3):
            answers = [self.answer("read", token=OWN, room=garden)[0] for _ in range(4)]
            self.assertEqual(answers, [200, 200, 200, 429])
            self.assertEqual(self.answer("read", token=OWN, room=orchard)[0], 200)

    def test_a_request_that_is_refused_before_its_room_is_counted_too(self):
        garden = self.rooms.create("Garden", ["scout"]).id
        self.rooms.create("Orchard", ["scout"])
        now, seen, real = [1000.0], [], store.transaction

        def watched(room_id):
            seen.append(room_id)
            return real(room_id)

        for owner, name, value in ((members, "MONOTONIC", lambda: now[0]), (members, "REQUEST_LIMIT", 3),
                                   (store, "transaction", watched)):
            self.enterContext(patch.object(owner, name, value))
        words = {"client_msg_id": "c" * 32, "body": "The tests are green."}
        cases = {
            "an unknown room": ("read", {"room": "nowhere"}, (403, "member_not_active")),
            "no room named": ("ack", {"through": 0}, (409, "room_needed")),
            "a reference that the room has not": ("working", {
                "room": garden, "trigger": "b" * 32, "ref": {"kind": "wiki", "id": "t-1"}}, (422, "invalid_message"))}
        for name, (verb, fields, refusal) in cases.items():
            with self.subTest(name):
                self.assertEqual([self.answer(verb, token=OWN, **fields) for _ in range(3)], [refusal] * 3)
                seen.clear()
                answer = json.loads(self.ask(verb, token=OWN, **fields))
                self.assertEqual((answer["code"], answer["error"], answer["retry_after"]), (429, "rate_limited", 60))
                self.assertEqual(seen, [], "no room was opened for it")
                # The notes have a count of their own, and so has each agent.
                self.assertEqual(self.answer("note", token=OWN, **words), (409, "room_needed"))
                self.assertEqual(self.answer("idle", member="rivet"), (403, "member_not_active"))
                now[0] += members.REQUEST_WINDOW
                self.assertEqual(self.answer("read", token=OWN, room=garden), (200, None))

    def test_powers_and_room_selection_refusals_share_a_count(self):
        self.rooms.create("Garden", ["scout"])
        tap = SimpleNamespace(asks=True, state="allowed", write=True, wake=False)
        seen = SimpleNamespace(taps={"scout": tap}, links={"scout": self.links["scout"]}, trouble=None)

        with patch.object(agents, "look", return_value=seen), patch.object(members, "REQUEST_LIMIT", 3):
            answer = json.loads(self.ask("powers", token=OWN))
            self.assertEqual((answer.get("answer"), answer.get("write"), answer.get("wake")), ("allowed", True, False))
            self.assertEqual(self.answer("read", token=OWN, room="nowhere"), (403, "member_not_active"))
            self.assertEqual(self.answer("powers", token=OWN), (200, None))
            self.assertEqual(self.answer("powers", token=OWN), (429, "rate_limited"))
            self.assertEqual(self.answer("read", token=OWN, room="nowhere"), (429, "rate_limited"))

    def test_each_connection_is_judged_by_the_state_that_it_found(self):
        self.rooms.create("Garden", ["scout"])
        listener = members.Listener.serving[members.Listener.SITE]
        scout = self.links["scout"]

        def connect():
            near, far = socket.socketpair()
            self.addCleanup(near.close)
            self.addCleanup(far.close)
            near.sendall(json.dumps({"id": "a" * 32, "verb": "read", "token": OWN}).encode() + b"\n")
            return listener.connection(far)

        for state, error in (("taken", "handle_taken"), ("asking", "member_not_active")):
            with self.subTest(state=state):
                with patch.dict(self.links), patch.object(agents, state, lambda: {"scout": scout}):
                    del self.links["scout"]
                    first = connect()
                second = connect()
                self.assertEqual(listener.answer(first).get("error"), error)
                self.assertIs(listener.answer(second)["ok"], True)

    def test_no_token_reaches_an_answer_or_the_log(self):
        room = self.rooms.create("Garden", ["scout"]).id
        said = self.ask("read", token=OWN) + self.ask("read", token=SHARED) + self.ask("read", token=OWN, room="nowhere")
        for token in (OWN, SHARED, self.links["scout"].token_sha256):
            self.assertNotIn(token, said.decode() + self.log.getvalue())


class CommandTests(SiteCase):
    def test_an_image_and_an_ack_with_the_room_of_the_answer(self):
        room = self.rooms.create("Garden", ["rivet"]).id
        self.say(room, "How is the soil?")
        out = self.run_in("rivet", "read")[1]
        command = re.search(r'"parlor-room member (ack \d+ --room \S+)"', out)[1].split()
        self.assertEqual(self.run_in("rivet", *command)[:2], [0, "Acknowledged through 1; 0 unread.\n"])
        self.assertEqual(self.run_in("rivet", "ack", 1)[0], 0, "its only room")
        self.rooms.create("Orchard", ["rivet"])
        status, _, error = self.run_in("rivet", "ack", 1)
        self.assertEqual(status, 2)
        self.assertIn(f'--room {room} for "Garden"', error)

    def test_a_line_of_the_person_without_a_name_waits_for_the_next_visit(self):
        room = self.rooms.create("Garden", ["rivet", "moss"]).id
        self.say(room, "The beans need water too.")
        status, out, error = self.run_in("rivet", "note", text="The soil is dry.")
        self.assertEqual((status, out, len(error.splitlines())), (0, "", 1))
        line = cli.PERSON_LINE.format(numbers="[1]")
        self.assertIn(line, self.run_in("rivet", "read")[1].splitlines())
        self.assertEqual(self.run_in("rivet", "ack", 1)[0], 0)
        self.assertEqual(self.run_in("rivet", "note", text="Done."), [0, "", ""])
        self.assertNotIn(line, self.run_in("rivet", "read")[1])
        self.assertIn(line, self.run_in("moss", "read")[1].splitlines(), "each agent has its own visit")
        self.assertEqual((self.query(room, "SELECT * FROM reply_triggers"), self.asks), ([], []))

    def test_a_member_file_of_before_still_works(self):
        room = self.rooms.create("Garden", ["rivet"]).id
        self.rooms.create("Orchard", ["rivet"])
        old = self.write_member("old.json", SHARED, id="rivet", room=room)
        self.say(room, "How is the soil?")
        self.assertIn('Room "Garden"', self.run_in("rivet", "read", file=old)[1])
        self.assertEqual(self.run_in("rivet", "ack", 1, file=old)[0], 0)
        self.assertEqual(cli.load_member(str(old)).room, room)


class OldCallsTests(SiteCase):
    """The commands that docs/linking-agents.md of 0.2.8 has, word for word, at a site with one room in its configuration
    and no `agent_socket`. They work with the member file of 0.2.8 and with the one that the first link makes."""

    blocks = (("desk", [row_of("rivet"), row_of("moss")]),)

    def block(self, name, rows, **fields):
        tokens = {"rivet": SHARED, "moss": OWN}
        return super().block(name, [{**row, "token_sha256": hashlib.sha256(tokens[row["session"]].encode()).hexdigest()}
                                    for row in rows], **fields)

    def configuration(self):
        return {key: value for key, value in super().configuration().items() if key != "agent_socket"}

    def test_each_call_of_0_2_8_works_without_a_room(self):
        place = {"socket": str(self.folder / "desk.sock")}
        files = (self.write_member("old.json", SHARED, id="rivet", room="desk", **place), self.write_member("new.json", SHARED, **place))
        for file in files:
            with self.subTest(file=file.name):
                def call(*args, text=""):
                    status, out, error = self.run_in("rivet", *args, text=text, file=file)
                    self.assertEqual((status, error), (0, ""), args)
                    return out

                def ask():
                    self.say("desk", "@rivet Which color?")
                    return re.search(r"asks you: trigger ([0-9a-f]{32})", call("read"))[1]

                trigger = ask()
                number = self.query("desk", "SELECT MAX(seq) FROM messages")[0][0]
                self.assertEqual(call("ack", number), f"Acknowledged through {number}; 0 unread.\n")
                call("working", trigger)
                call("post", trigger, text="Blue it is.")
                call("decline", ask())
                self.assertRegex(call("key", trigger), r"^k-[0-9a-f]{32}\n$")
                for to in (("--to", "moss"), ("--to", "operator"), ()):
                    self.assertEqual(call("note", *to, text=f"Ship it, {file.name}."), "")
                # An image needs a stored one: the room is found, and it says that this message has none. A member file
                # without a room gives no default folder, so there the call names one.
                folder = () if file.name == "old.json" else ("--dir", self.folder / "pictures")
                status, _, error = self.run_in("rivet", "image", number, *folder, file=file)
                self.assertEqual(status, 1)
                self.assertRegex(error, r"^parlor-room: refused: 404 ")
        self.assertEqual(len(self.query("desk", "SELECT seq FROM messages WHERE kind = 'note'")), 6)


del RoomsCase


if __name__ == "__main__":
    unittest.main()
