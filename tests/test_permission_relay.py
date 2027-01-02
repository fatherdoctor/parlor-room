"""The permission relay behind the send gates of both providers, with one fake provider.

The gates are the real ones and their terminal never answers. The provider is a client of the private endpoint in this
process, which is also the registered program. The server's account is a stand-in: the test cannot change its own.
All names and texts are invented.
"""

import contextlib
import io
import json
import os
import queue
import secrets
import socket
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import permission_relay as relay_module
from parlor_room.claude_terminal import ClaudeGate, ClaudeHandler
from parlor_room.gemini_terminal import GeminiGate, GeminiHandler
from parlor_room.local_socket import unix_server
from parlor_room.permission_cards import GEMINI_PERMISSION_CHOICES, PERMISSION_CHOICES
from parlor_room.permission_relay import (
    MAX_ENTRIES, MAX_ENTRY, InnerProducer, PermissionRelay, ProducerHandler, separated,
)
from parlor_room.questions import MAX_TEXT, MAX_VALUES
from parlor_room.snapshot import DecisionRefused
from parlor_room.transcript import MAX_PERMISSION_LIST, TranscriptAdapter, process_start


WAIT = 10
KINDS = {"claude": (ClaudeGate, ClaudeHandler), "gemini": (GeminiGate, GeminiHandler)}
HANG_UP = "hang up"
CONTEXT = {"tool": "Shell", "command": "touch notes-of-rivet"}
CHOICES = [{"id": "yes", "label": "Yes"},
           {"id": "always", "label": "Yes, and do not ask again", "scope": "This folder"},
           {"id": "no", "label": "No"}]
INNER = {"context": CONTEXT, "choices": CHOICES}
# What the page shows as a permission card of a request, by provider: the context of the request and the choices of
# the card. Only these two forms become a card; another form stays a request of the provider alone.
CARD = {"claude": ({"Tool": "Bash", "Command": "touch notes-of-kite"}, PERMISSION_CHOICES),
        "gemini": ({"Tool": "agy Command", "Command": "echo hello_kite"}, GEMINI_PERMISSION_CHOICES)}
QUESTION_CASES = json.loads((Path(__file__).parent / "fixtures" / "questions.json").read_text(encoding="utf-8"))


def relayed_card(entry):
    """Represent the fixture's card on the producer socket."""
    question = entry["kind"] == "question"
    tool = "AskUserQuestion" if question else "ExitPlanMode"
    context = {"Tool": tool}
    if question:
        context["Question"] = entry["summary"]
    else:
        context.update((part["name"], part["text"]) for part in entry["parts"])
    return {"context": context, **{key: entry[key] for key in ("kind", "choices", "fields", "cut") if key in entry}}


class Provider:
    """The fake provider. It answers each `resolve` with the outcome `reply`; with None it stays silent."""

    def __init__(self, path):
        self.reply, self.resolves, self.heard = None, [], queue.Queue()
        self.channel = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.channel.settimeout(WAIT)
        self.channel.connect(str(path))
        self.stream = self.channel.makefile("rb")
        self.say(type="register")
        self.thread = threading.Thread(target=self.read, daemon=True)
        self.thread.start()

    def say(self, **message):
        self.channel.sendall(json.dumps(message).encode() + b"\n")

    def read(self):
        with contextlib.suppress(OSError, ValueError):
            for line in self.stream:
                message = json.loads(line)
                if message["type"] == "resolve":
                    self.resolves.append(message)
                    if self.reply == HANG_UP:
                        self.hang_up()
                    elif self.reply is not None:
                        self.result(message, self.reply)
                self.heard.put(message)
        self.heard.put({"type": "ended"})

    def hear(self, *kinds):
        while (message := self.heard.get(timeout=WAIT))["type"] not in kinds:
            pass
        return message

    def result(self, resolve, outcome):
        self.say(type="result", request=resolve["request"], answer=resolve["answer"], outcome=outcome)

    def ask(self, request="r1", kind="open", **changes):
        """Open or update a request, and give the relay's word on it: None when it is open."""
        self.say(**{"type": kind, "request": request, "context": CONTEXT, "choices": CHOICES, "lifetime": 60, **changes})
        return self.hear("opened", "rejected").get("reason")

    def hang_up(self):
        with contextlib.suppress(OSError):
            self.channel.shutdown(socket.SHUT_RDWR)

    def close(self):
        self.hang_up()
        self.thread.join(WAIT)
        self.stream.close()
        self.channel.close()


@unittest.skipUnless(hasattr(socket, "SO_PEERCRED") and os.geteuid(), "requires Linux and an unprivileged account")
class RelayTests(unittest.TestCase):
    def setUp(self):
        self.agent, self.server = os.geteuid(), os.geteuid() + 1
        self.peer = self.server
        self.log = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        for stand_in in (patch("parlor_room.terminal_owner.foreground_in_pane", return_value=True),
                         patch("parlor_room.audit._STRICT_FIELDS", True),
                         patch("parlor_room.claude_terminal.peer_identity", lambda channel: (os.getpid(), self.peer)),
                         patch("parlor_room.gemini_terminal.peer_identity", lambda channel: (os.getpid(), self.peer))):
            self.enterContext(stand_in)

    def config(self, kind, root, caller):
        pid, ticks = os.getpid(), process_start(os.getpid())
        return {"provider": kind, "owner_tag": secrets.token_hex(16), "owner_process": {"pid": pid, "start_ticks": ticks},
                "session_name": "rivet", "tmux_socket": str(root / "native.sock"), "gate_socket": str(root / "gate.sock"),
                "transcript": str(root / "view.jsonl"), "input_lock": str(root / "input.lock"), "caller_uid": caller,
                "pane": "%1", "automatic": {"pane_pid": pid, "pane_start_ticks": ticks,
                                            "enable_file": str(root / "enable")}}

    @contextlib.contextmanager
    def gate_of(self, kind, caller=None):
        with tempfile.TemporaryDirectory(prefix="relay-", dir="/tmp") as folder, \
                socket.socket(socket.AF_UNIX) as native:
            root = Path(folder).resolve()
            native.bind(str(root / "native.sock"))
            (root / "view.jsonl").touch()
            (root / "enable").write_text("enabled\n")
            (root / "enable").chmod(0o600)
            gate = KINDS[kind][0](self.config(kind, root, caller or self.server))

            def no_terminal(*words, **how):
                raise OSError("no terminal in this test")

            gate.call = no_terminal
            yield root, gate

    @contextlib.contextmanager
    def world(self, kind, wanted=None):
        """One gate with its relay, and its provider registered."""
        self.peer = self.server
        with self.gate_of(kind) as (root, gate):
            relay = gate.permissions = PermissionRelay(gate, wanted)
            with unix_server(root / "producer.sock", ProducerHandler) as server:
                server.relay = relay
                threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
                world = SimpleNamespace(root=root, gate=gate, relay=relay, handler=KINDS[kind][1], kind=kind,
                                        before=self.ask_gate(gate, KINDS[kind][1], "status"))
                world.provider = self.attach(world)
                try:
                    yield world
                finally:
                    world.provider.close()
                    relay.close()
                    server.shutdown()

    def attach(self, world):
        provider = Provider(world.root / "producer.sock")
        self.assertEqual(provider.hear("registered", "ended")["type"], "registered")
        return provider

    def ask_gate(self, gate, handler, kind, **more):
        """One request through the handler of the send gate; {} when it says nothing."""
        near, far = socket.socketpair()
        with near, far:
            near.settimeout(WAIT)
            near.sendall(json.dumps({"id": secrets.token_hex(16), "type": kind, **more}).encode() + b"\n")
            handler(far, "test", SimpleNamespace(gate=gate))
            far.close()
            try:
                with near.makefile("rb") as stream:
                    line = stream.readline()
            except ConnectionResetError:
                line = b""
        return json.loads(line) if line else {}

    def reply(self, world):
        return self.ask_gate(world.gate, world.handler, "permission_list")

    def listed(self, world):
        return self.reply(world).get("permissions")

    def closed(self, world):
        return self.reply(world)["closed"]

    def answer(self, world, identifier, choice="yes", generation=None, **extra):
        return self.ask_gate(world.gate, world.handler, "permission_answer", permission=identifier, choice=choice,
                             owner_generation=generation or world.gate.generation, **extra).get("result")

    def click(self, adapter, identifier, choice):
        """One click of the page on a card, and its word: None when the answer went out, else the word that the page
        was told."""
        try:
            adapter.decide(identifier, choice)
        except DecisionRefused as refusal:
            return refusal.word
        except ValueError as fault:
            return type(fault).__name__
        return None

    def until(self, look, what):
        deadline = time.monotonic() + WAIT
        while not look():
            self.assertLess(time.monotonic(), deadline, what)
            time.sleep(0.01)

    def leave(self, world):
        world.provider.hang_up()
        self.until(lambda: world.relay.producer is None, "the relay kept a producer that left")

    def terminal_first(self, world):
        world.provider.say(type="close", request="r1")
        world.provider.hear("closed")

    # What the provider does on a `resolve`, what happens before the answer, what differs in the answer, its word, the
    # word of the same answer once more, and how many times the provider was asked in all.
    CASES = {
        "a live request": ("applied", None, {}, "applied", "gone", 1),
        "the terminal is first while the answer is on its way": ("gone", None, {}, "gone", "gone", 1),
        "the terminal is first": ("applied", terminal_first, {}, "gone", "gone", 0),
        "a choice that was not offered": ("applied", None, {"choice": "maybe"}, "refused", "refused", 0),
        "another generation": ("applied", None, {"generation": "0" * 32}, "stale", "stale", 0),
        "an ID that nobody gave": ("applied", None, {"identifier": "0" * 32}, "unavailable", "unavailable", 0),
        "the agent's own account": ("applied", lambda self, world: setattr(self, "peer", self.agent), {}, None, None, 0),
        "the messages are off": ("applied", lambda self, world: (world.root / "enable").unlink(), {}, "off", "off", 0),
        "the provider left": ("applied", leave, {}, "unavailable", "unavailable", 0),
        "the provider leaves with the answer": (HANG_UP, None, {}, "uncertain", "uncertain", 1),
        "a receipt that nobody knows": ("maybe", None, {}, "uncertain", "uncertain", 1),
        "no receipt": (None, None, {}, "uncertain", "uncertain", 1),
    }

    def test_an_answer_goes_out_once_at_most_and_only_the_provider_confirms_it(self):
        for kind in KINDS:
            for name, (reply, before, changes, word, again, resolves) in self.CASES.items():
                with self.subTest(name, provider=kind), self.world(kind) as world, \
                        patch.object(relay_module, "ANSWER_SECONDS", 0.2 if reply is None else WAIT):
                    world.provider.reply = reply
                    self.assertIsNone(world.provider.ask())
                    entry, = self.listed(world)
                    self.assertEqual({**entry, "id": None}, {"id": None, "context": CONTEXT, "choices": CHOICES})
                    if before is not None:
                        before(self, world)
                    asked = {"identifier": entry["id"], **changes}
                    self.assertEqual([self.answer(world, **asked) for _ in range(2)], [word, again])
                    self.assertEqual(len(world.provider.resolves), resolves)
        shown = self.log.getvalue()
        self.assertIn("permission_answer", shown)
        self.assertFalse(any(text in shown for text in (CONTEXT["command"], *(row["label"] for row in CHOICES[1:2]))))

    def test_a_context_that_changes_under_an_answer_gives_no_second_answer(self):
        changed = {"context": {**CONTEXT, "command": "touch notes-of-moss"}}
        for kind in KINDS:
            with self.subTest(provider=kind), self.world(kind) as world, ThreadPoolExecutor(1) as pool, \
                    patch.object(relay_module, "ANSWER_SECONDS", WAIT):
                provider = world.provider
                provider.ask()
                entry, = self.listed(world)
                first = pool.submit(self.answer, world, entry["id"])
                resolve = provider.hear("resolve")
                for how in ("update", "open"):
                    self.assertIsNotNone(provider.ask(kind=how, **changed))
                    self.assertEqual(self.listed(world), [])
                self.assertEqual(self.answer(world, entry["id"]), "uncertain")
                provider.result(resolve, "applied")
                self.assertEqual(first.result(WAIT), "applied")
                self.assertIsNotNone(provider.ask(**changed))
                self.assertEqual((self.listed(world), len(provider.resolves)), ([], 1))

    def test_an_id_ends_with_its_content_its_time_its_generation_and_its_switch(self):
        def change(world):
            self.assertIsNone(world.provider.ask(kind="update", choices=CHOICES[::-1]))

        def incomplete(world):
            self.assertIsNotNone(world.provider.ask(kind="update", choices=[]))

        def expire(world):
            world.relay.entries["r1"].expires = 0

        def generation(world):
            world.gate.generation = secrets.token_hex(16)

        def off(world):
            switch = world.root / "enable"
            switch.rename(world.root / "kept")
            self.assertIsNone(self.listed(world))
            (world.root / "kept").rename(switch)

        def reconnect(world):
            self.leave(world)
            world.provider.close()
            world.provider = self.attach(world)
            self.assertIsNone(world.provider.ask())

        # What happens, and whether the request is there again under another ID.
        for kind in KINDS:
            for happens, there in ((change, True), (incomplete, False), (expire, False), (generation, False),
                                   (off, False), (reconnect, True)):
                with self.subTest(happens.__name__, provider=kind), self.world(kind) as world:
                    world.provider.ask()
                    before, = self.listed(world)
                    self.assertIsNone(world.provider.ask(kind="update"))
                    self.assertEqual(self.listed(world), [before], "the same content keeps its ID")
                    happens(world)
                    after = self.listed(world) or []
                    self.assertEqual((len(after), before["id"] in [entry["id"] for entry in after]), (int(there), False))
                    self.assertNotEqual(self.answer(world, before["id"]), "applied")
                    self.assertEqual(world.provider.resolves, [])

    def test_the_list_says_how_each_request_ended(self):
        def no_word(self, world, identifier):
            with patch.object(relay_module, "ANSWER_SECONDS", 0.2):
                self.answer(world, identifier)

        def answered(reply):
            def happens(self, world, identifier):
                world.provider.reply = reply
                self.answer(world, identifier)
            return happens

        def late(word):
            def happens(self, world, identifier):
                no_word(self, world, identifier)
                self.assertNotIn(identifier, self.closed(world), "a reserved request is not closed")
                world.provider.result(world.provider.resolves[0], word)
                self.until(lambda: identifier in self.closed(world), "the late word did not come")
            return happens

        def leaves_the_answer_open(self, world, identifier):
            no_word(self, world, identifier)
            self.leave(world)

        def expires(self, world, identifier):
            world.relay.entries["r1"].expires = 0

        def changes(self, world, identifier):
            world.provider.ask(kind="update", choices=CHOICES[::-1])

        def new_generation(self, world, identifier):
            world.gate.generation = secrets.token_hex(16)

        def leaves(self, world, identifier):
            self.leave(world)

        cases = {
            "the page's answer is confirmed": (answered("applied"), "applied"),
            "the provider's word on the answer is gone": (answered("gone"), "gone"),
            "the terminal is first": (lambda self, world, identifier: self.terminal_first(world), "gone"),
            "the time is over": (expires, "expired"),
            "the answer got no word and the provider left": (leaves_the_answer_open, "uncertain"),
            "the provider left with the answer": (answered(HANG_UP), "uncertain"),
            "applied after the wait": (late("applied"), "applied"),
            "gone after the wait": (late("gone"), "gone"),
            "the content changed": (changes, "ended"),
            "another generation": (new_generation, "ended"),
            "the provider left": (leaves, "ended"),
        }
        for kind in KINDS:
            for name, (happens, word) in cases.items():
                with self.subTest(name, provider=kind), self.world(kind) as world, \
                        patch.object(relay_module, "ANSWER_SECONDS", WAIT):
                    world.provider.ask()
                    entry, = self.listed(world)
                    self.assertEqual(self.closed(world), {})
                    before = int(time.time())
                    happens(self, world, entry["id"])
                    self.assertEqual(self.closed(world), {entry["id"]: word})
                    after = time.time()
                    # A list that is asked for 30 minutes later still gives the second of the end.
                    with patch.object(time, "time", return_value=after + 1800):
                        reply = self.reply(world)
                    self.assertEqual((reply["closed"], list(reply["closed_at"])), ({entry["id"]: word}, [entry["id"]]))
                    self.assertIs(type(reply["closed_at"][entry["id"]]), int)
                    self.assertTrue(before <= reply["closed_at"][entry["id"]] <= after)

    def test_the_list_keeps_the_newest_closed_words_without_a_producer(self):
        for kind in KINDS:
            with self.subTest(provider=kind), self.world(kind) as world:
                given = []
                for number in range(relay_module.MAX_LISTED_CLOSED + 1):
                    world.provider.ask(f"r{number}")
                    given.append(self.listed(world)[0]["id"])
                    world.provider.say(type="close", request=f"r{number}")
                    world.provider.hear("closed")
                self.leave(world)
                reply = self.reply(world)
                self.assertEqual(list(reply.pop("closed_at")), given[1:])
                self.assertEqual(reply | {"id": None},
                                 {"id": None, "accepted": True, "owner_generation": world.gate.generation,
                                  "permissions": [], "closed": dict.fromkeys(given[1:], "gone")})
                (world.root / "enable").unlink()
                self.assertEqual(self.reply(world).get("reason"), "off")

    def test_a_cut_context_is_marked_and_only_true_says_so(self):
        for kind in KINDS:
            with self.subTest(provider=kind), self.world(kind) as world:
                self.assertIsNone(world.provider.ask())
                whole, = self.listed(world)
                self.assertNotIn("cut", whole)
                self.assertIsNone(world.provider.ask(kind="update", cut=True))
                cut, = self.listed(world)
                self.assertEqual((cut["cut"], cut["id"] == whole["id"]), (True, False))
                for value in (False, 1, "true", None):
                    with self.subTest(value=value):
                        self.assertEqual(world.provider.ask("r2", cut=value), "incomplete")

    def test_a_switch_turned_off_drops_the_producer(self):
        for kind in KINDS:
            switch = [True]
            with self.subTest(provider=kind), self.world(kind, wanted=lambda: switch[0]) as world:
                world.provider.ask()
                entry, = self.listed(world)
                switch[0] = False
                self.assertEqual(self.reply(world).get("reason"), "unavailable")
                self.assertEqual(world.provider.hear("ended")["type"], "ended")
                self.assertIsNone(world.relay.producer)
                self.assertNotIn("permissions", self.ask_gate(world.gate, world.handler, "status"))
                self.assertEqual(self.answer(world, entry["id"]), "unavailable")
                switch[0] = True
                self.assertEqual(self.closed(world), {entry["id"]: "ended"})

    def test_no_producer_registers_while_it_is_not_wanted(self):
        def broken():
            raise OSError("invented")

        for kind in KINDS:
            for name, wanted in (("off", lambda: False), ("broken", broken)):
                with self.subTest(name, provider=kind):
                    switch = [lambda: True]
                    with self.world(kind, wanted=lambda: switch[0]()) as world:
                        self.leave(world)
                        switch[0] = wanted
                        late = Provider(world.root / "producer.sock")
                        self.assertEqual(late.hear("registered", "ended")["type"], "ended")
                        late.close()
                        self.assertEqual(self.reply(world).get("reason"), "unavailable")

    def test_the_status_offers_the_list_only_with_a_producer(self):
        for kind in KINDS:
            with self.subTest(provider=kind), self.world(kind) as world:
                def status():
                    return self.ask_gate(world.gate, world.handler, "status")

                self.assertNotIn("permissions", world.before)
                self.assertIs(status().get("permissions"), True)
                # One producer at a time.
                second = Provider(world.root / "producer.sock")
                self.assertEqual(second.hear("registered", "ended")["type"], "ended")
                second.close()
                self.leave(world)
                self.assertEqual(set(status()), set(world.before))

    def test_the_server_and_the_agent_need_two_accounts(self):
        for server, agent, apart in ((1001, 1002, True), (1001, 1001, False), (0, 1002, False), (1001, 0, False)):
            with self.subTest(server=server, agent=agent):
                self.assertIs(separated(server, agent), apart)
        for kind in KINDS:
            with self.subTest(provider=kind), self.gate_of(kind, caller=self.agent) as (_, gate):
                self.assertRaises(ValueError, PermissionRelay, gate)

    # The producer without a socket, in the helper of Gemini.

    @contextlib.contextmanager
    def inner(self, carry=lambda request, choice: "applied", wanted=None):
        """One gate with its relay, and a producer in the helper with one open request."""
        self.peer = self.server
        with self.gate_of("gemini") as (root, gate):
            relay = gate.permissions = PermissionRelay(gate, wanted)
            world = SimpleNamespace(root=root, gate=gate, relay=relay, handler=GeminiHandler, kind="gemini", carried=[])

            def carried(request, choice):
                world.carried.append((request, choice))
                return carry(request, choice)

            world.producer = InnerProducer(carried)
            self.assertTrue(relay.attach(world.producer))
            self.assertTrue(relay.offer(world.producer, "r1", INNER))
            try:
                yield world
            finally:
                relay.close()

    def test_an_answer_for_a_producer_without_a_socket_is_carried_out_once_at_most(self):
        def fault(request, choice):
            raise OSError("invented")

        def off(world):
            (world.root / "enable").unlink()

        def generation(world):
            world.gate.generation = secrets.token_hex(16)

        def terminal_first(world):
            world.relay.withdraw(world.producer, "r1", answered=True)

        # What the producer says, what happens before the answer, what differs in it, its word, the word of the same
        # answer once more, and how many times the producer was asked in all.
        cases = {
            "applied": (lambda *_: "applied", None, {}, "applied", "uncertain", 1),
            "gone": (lambda *_: "gone", None, {}, "gone", "uncertain", 1),
            "not sure": (lambda *_: "uncertain", None, {}, "uncertain", "uncertain", 1),
            "a word that nobody knows": (lambda *_: "maybe", None, {}, "uncertain", "uncertain", 1),
            "a fault": (fault, None, {}, "uncertain", "uncertain", 1),
            "the terminal is first": (lambda *_: "applied", terminal_first, {}, "gone", "gone", 0),
            "a choice that was not offered": (lambda *_: "applied", None, {"choice": "maybe"}, "refused", "refused", 0),
            "an ID that nobody gave": (lambda *_: "applied", None, {"identifier": "0" * 32}, "unavailable",
                                       "unavailable", 0),
            "the messages are off": (lambda *_: "applied", off, {}, "off", "off", 0),
            "another generation": (lambda *_: "applied", generation, {"generation": "0" * 32}, "stale", "stale", 0),
            "the agent's own account": (lambda *_: "applied", lambda world: setattr(self, "peer", self.agent), {},
                                        None, None, 0),
        }
        for name, (carry, before, changes, word, again, times) in cases.items():
            with self.subTest(name), self.inner(carry) as world:
                entry, = self.listed(world)
                self.assertEqual({**entry, "id": None}, {"id": None, **INNER})
                if before is not None:
                    before(world)
                asked = {"identifier": entry["id"], **changes}
                self.assertEqual([self.answer(world, **asked) for _ in range(2)], [word, again])
                self.assertEqual(world.carried, [("r1", "yes")] * times)
                if times:
                    self.assertFalse(world.relay.offer(world.producer, "r1", INNER), "an answered request came again")
                    self.assertEqual(self.listed(world), [])

    def test_a_second_answer_for_a_producer_without_a_socket_waits_for_nothing(self):
        asked, go_on = threading.Event(), threading.Event()

        def slow(request, choice):
            asked.set()
            go_on.wait(WAIT)
            return "applied"

        with self.inner(slow) as world, ThreadPoolExecutor(1) as pool:
            entry, = self.listed(world)
            first = pool.submit(self.answer, world, entry["id"])
            try:
                self.assertTrue(asked.wait(WAIT))
                self.assertEqual(self.listed(world), [])
                self.assertEqual(self.answer(world, entry["id"], "no"), "uncertain")
            finally:
                go_on.set()
            self.assertEqual(first.result(WAIT), "applied")
            self.assertEqual((world.carried, self.closed(world)), ([("r1", "yes")], {entry["id"]: "applied"}))

    def test_a_producer_without_a_socket_keeps_the_rules_of_the_ids(self):
        with self.inner() as world:
            relay, producer = world.relay, world.producer
            first, = self.listed(world)
            self.assertTrue(relay.offer(producer, "r1", INNER))
            self.assertEqual(self.listed(world), [first], "the same content keeps its ID")
            self.assertTrue(relay.offer(producer, "r1", {**INNER, "choices": CHOICES[::-1]}))
            second, = self.listed(world)
            self.assertNotEqual(second["id"], first["id"])
            other = InnerProducer(lambda request, choice: "applied")
            self.assertFalse(relay.attach(other), "one producer at a time")
            self.assertFalse(relay.offer(other, "r2", INNER))
            relay.withdraw(other, "r1", answered=True)
            self.assertEqual(self.listed(world), [second], "another producer closes nothing")
            relay.withdraw(producer, "r1", answered=False)
            self.assertEqual(self.closed(world), {first["id"]: "ended", second["id"]: "ended"})
            self.assertTrue(relay.offer(producer, "r1", INNER))
            third, = self.listed(world)
            world.gate.generation = secrets.token_hex(16)
            self.assertTrue(relay.attach(producer), "a new generation starts with nothing")
            self.assertEqual((self.listed(world), self.closed(world)[third["id"]]), ([], "ended"))

        for answered, word in ((True, "gone"), (False, "uncertain")):
            with self.subTest(answered=answered), self.inner(lambda *_: "uncertain") as world:
                entry, = self.listed(world)
                self.answer(world, entry["id"])
                self.assertEqual(self.closed(world), {})
                world.relay.withdraw(world.producer, "r1", answered=answered)
                self.assertEqual(self.closed(world), {entry["id"]: word})

        switch = [True]
        with self.inner(wanted=lambda: switch[0]) as world:
            switch[0] = False
            self.assertFalse(world.relay.attach(world.producer))
            self.assertEqual(self.reply(world).get("reason"), "unavailable")

    def test_question_and_plan_producer_requests(self):
        question = relayed_card(QUESTION_CASES["question-one-choice"]["entry"])
        good = QUESTION_CASES["question-one-choice"]["values"]
        fields = [{"name": name, "label": name, "type": "text", "required": True} for name in ("first", "second")]
        longest = {"first": "é" * 2000, "second": "x" * MAX_TEXT}
        longest["first"] += "x" * (MAX_VALUES - len(json.dumps(longest)))
        cases = [
            (name, relayed_card(case["entry"]), case["values"], "unsupported" if name == "link" else "applied")
            for name, case in QUESTION_CASES.items()
        ] + [
            ("wrong then good", question, good, "retry"),
            ("simultaneous answers", question, good, "race"),
            ("closed", question, good, "gone"),
            ("switch off", question, good, "off"),
            ("oversize", {**question, "context": {**question["context"], "Question": "x" * 16 * 1024}},
             good, "unsupported"),
            ("longest answer", {**question, "fields": fields}, longest, "applied"),
        ]
        for name, content, values, outcome in cases:
            with self.subTest(name), self.world("claude") as world:
                world.provider.say(type="open", request="r1", lifetime=60, **content)
                rejected = world.provider.hear("opened", "rejected").get("reason")
                if outcome == "unsupported":
                    self.assertIsNotNone(rejected)
                    self.assertEqual(self.listed(world), [])
                    continue
                self.assertIsNone(rejected)
                listed, = self.listed(world)
                self.assertEqual({key: value for key, value in listed.items() if key != "id"}, content)
                if outcome == "retry":
                    changed = {**content, "fields": [{**content["fields"][0], "description": "Choose a note"}]}
                    world.provider.say(type="update", request="r1", lifetime=60, **changed)
                    world.provider.hear("opened")
                    updated, = self.listed(world)
                    self.assertNotEqual(updated["id"], listed["id"])
                    listed = updated
                choice = content["choices"][0]["id"]
                extra = {} if values is None else {"values": values}
                args = world, listed["id"], choice
                if outcome == "retry":
                    self.assertEqual(self.answer(*args, values={"note": "pond"}), "invalid")
                    self.assertEqual(world.provider.resolves, [])
                    self.assertEqual(self.listed(world), [listed])
                if outcome == "gone":
                    self.terminal_first(world)
                if outcome == "off":
                    (world.root / "enable").unlink()
                if outcome in ("gone", "off"):
                    self.assertEqual(self.answer(*args, **extra), outcome)
                    self.assertEqual(world.provider.resolves, [])
                    continue
                if outcome == "race":
                    with ThreadPoolExecutor(2) as pool:
                        first = pool.submit(self.answer, *args, **extra)
                        resolve = world.provider.hear("resolve")
                        try:
                            self.assertEqual(pool.submit(self.answer, *args, **extra).result(WAIT), "uncertain")
                        finally:
                            world.provider.result(resolve, "applied")
                        self.assertEqual(first.result(WAIT), "applied")
                else:
                    world.provider.reply = "applied"
                    self.assertEqual(self.answer(*args, **extra), "applied")
                resolve, = world.provider.resolves
                self.assertEqual((resolve["choice"], resolve.get("values")), (choice, values))
                if values is None:
                    self.assertNotIn("values", resolve)

    def full(self, more=0):
        """The changes that make an entry exactly as large as the limit, and `more` bytes."""
        size = len(json.dumps({"id": "0" * 32, "context": {"command": ""}, "choices": CHOICES}))
        return {"context": {"command": "x" * (MAX_ENTRY - size + more)}}

    def test_closed_records_cannot_overflow_an_admitted_list(self):
        with self.world("claude") as world:
            self.assertIsNone(world.provider.ask("first", **self.full()))
            # Leave little room for the second entry and subsequent closed records.
            second = self.full(-24 * 1024 - 500)
            result = world.provider.ask("second", **second)
            self.assertIn(result, (None, "full"))
            for number in range(relay_module.MAX_LISTED_CLOSED):
                if world.provider.ask(f"short{number}") is None:
                    world.provider.say(type="close", request=f"short{number}")
                    world.provider.hear("closed")
                reply = world.gate.permissions.list(self.server)
                self.assertTrue(reply["accepted"])
                self.assertTrue(any(entry["context"] == self.full()["context"] for entry in reply["permissions"]))

    def test_the_real_client_reads_the_largest_list(self):
        for kind in KINDS:
            with self.subTest(provider=kind), self.world(kind) as world:
                for number in range(relay_module.MAX_LISTED_CLOSED):
                    world.provider.ask("short")
                    world.provider.say(type="close", request="short")
                    world.provider.hear("closed")
                self.assertIsNotNone(world.provider.ask("too large", **self.full(1)))
                sizes = [self.full(), *[self.full(-41 * 1024) for _ in range(MAX_ENTRIES - 1)]]
                for number, entry in enumerate(sizes):
                    self.assertIsNone(world.provider.ask(f"r{number}", **entry))
                self.assertIsNotNone(world.provider.ask("one too many"))
                with unix_server(world.gate.endpoint, world.handler) as server:
                    server.gate = world.gate
                    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
                    try:
                        client = TranscriptAdapter(world.gate.transcript, str(world.gate.endpoint), provider=kind,
                                                   input_uid=self.agent)
                        reply = client.exchange({"type": "permission_list"}, timeout=WAIT)
                        self.assertEqual(reply["owner_generation"], world.gate.generation)
                        self.assertEqual(len(reply["closed"]), relay_module.MAX_LISTED_CLOSED)
                        self.assertEqual(reply["closed_at"].keys(), reply["closed"].keys())
                        self.assertLessEqual(len(json.dumps(reply)) + 1, MAX_PERMISSION_LIST)
                        self.assertEqual([entry["context"] for entry in reply["permissions"]],
                                         [entry["context"] for entry in sizes])
                        # The gate checks the size too.
                        with patch.object(relay_module, "MAX_PERMISSION_LIST", MAX_ENTRY):
                            reply = client.exchange({"type": "permission_list"}, timeout=WAIT)
                        self.assertEqual((reply["accepted"], reply["reason"]), (False, "too_large"))
                    finally:
                        server.shutdown()

    def test_a_click_on_a_card_of_a_restarted_server_goes_to_the_gate(self):
        """What the gate holds when the click comes, the ID the click names, the choice, then: the word of the click,
        how many times the provider was asked, and the word of the line that the click left."""
        unknown = secrets.token_hex(16)
        cases = (
            ("the request is open at the gate", None, None, "allow", None, 1, "allowed"),
            ("the terminal answered first", self.terminal_first, None, "allow", "closed", 0, None),
            ("an ID that nobody gave", None, unknown, "allow", "closed", 0, None),
            ("a choice that the card does not offer", None, None, "maybe", "ValueError", 0, None),
        )
        for kind in KINDS:
            for name, happens, identifier, choice, word, times, line in cases:
                with self.subTest(name, provider=kind), self.world(kind) as world, \
                        patch.object(relay_module, "ANSWER_SECONDS", WAIT):
                    world.provider.reply = "applied"
                    self.assertIsNone(world.provider.ask(context=CARD[kind][0], choices=CARD[kind][1]))
                    entry, = self.listed(world)
                    if happens is not None:
                        happens(world)
                    with unix_server(world.gate.endpoint, world.handler) as server:
                        server.gate = world.gate
                        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01},
                                         daemon=True).start()
                        try:
                            # The adapter of a server that has just started has shown no card and knows no generation.
                            adapter = TranscriptAdapter(world.gate.transcript, str(world.gate.endpoint),
                                                        provider=kind, input_uid=self.agent)
                            self.assertEqual((adapter.offered, adapter.owner_generation), ({}, None))
                            clicked = identifier or entry["id"]
                            self.assertEqual(self.click(adapter, clicked, choice), word)
                            self.click(adapter, clicked, choice)  # The same click once more.
                            self.assertEqual(len(world.provider.resolves), times)
                            self.assertEqual([row["word"] for row, _ in adapter.answered.values()],
                                             [] if line is None else [line])
                        finally:
                            server.shutdown()


if __name__ == "__main__":
    unittest.main()
