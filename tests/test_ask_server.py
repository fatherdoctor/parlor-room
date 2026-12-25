"""`ask_server.powers`: the helper's one question, against a stand-in for the member socket of the site.

The stand-in is a thread of this test on a socket in the test's own folder. Every agent and every value is invented.
"""

import json
import os
import queue
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path

from parlor_room.onboard import ask_server, powers


VALUE = "x" * 40
NOTHING = (None, False, False)


class StandIn:
    """Answers each connection once, after `delay` seconds. `answer` holds the three fields of the design; `reply`,
    when set, gives the raw bytes for a request instead. `seen` gets the request of each connection, or None when no
    line came."""

    def __init__(self, path):
        self.path = str(path)
        self.answer = {"answer": "allowed", "write": True, "wake": True}
        self.reply = None
        self.delay = 0
        self.seen = queue.Queue()
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.listener.bind(self.path)
        self.listener.listen()
        self.listener.settimeout(0.05)
        self.closed = False
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        while not self.closed:
            try:
                channel, _ = self.listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            # A thread for each caller: a slow answer holds only its own.
            threading.Thread(target=self.handle, args=(channel,), daemon=True).start()

    def handle(self, channel):
        with channel:
            channel.settimeout(5)
            try:
                with channel.makefile("rb") as stream:
                    line = stream.readline(8192)
                request = json.loads(line) if line else None
                if request is not None:
                    time.sleep(self.delay)
                    raw = self.reply(request) if self.reply else self.line({"id": request["id"], "ok": True,
                                                                            **self.answer})
                    channel.sendall(raw)
            except (OSError, ValueError):
                request = None
            self.seen.put(request)

    @staticmethod
    def line(value):
        return json.dumps(value).encode() + b"\n"

    def close(self):
        self.closed = True
        self.thread.join(5)
        self.listener.close()


@unittest.skipUnless(hasattr(socket, "SO_PEERCRED") and os.geteuid(), "requires SO_PEERCRED and an unprivileged account")
class PowersTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="ask-")))
        self.path = str(self.root / "agents.sock")
        self.server = StandIn(self.path)
        self.addCleanup(self.server.close)

    def ask(self, uid=None):
        return ask_server.powers(self.path, os.geteuid() if uid is None else uid, VALUE)

    def test_the_states_are_those_of_the_server(self):
        self.assertEqual(ask_server.ANSWERS, powers.ANSWERS)

    def test_the_answer_of_the_console_is_given_as_it_is(self):
        cases = [("allowed", True, True), ("allowed", True, False), ("allowed", False, True), ("allowed", False, False),
                 ("asks", False, False), ("not_now", False, False), ("taken_back", False, False)]
        for answer, write, wake in cases:
            with self.subTest(answer=answer, write=write, wake=wake):
                self.server.answer = {"answer": answer, "write": write, "wake": wake}
                self.assertEqual(self.ask(), (answer, write, wake))
                request = self.server.seen.get(timeout=5)
                self.assertEqual(set(request), {"id", "verb", ask_server.PROOF_FIELD})
                self.assertEqual((request["verb"], request[ask_server.PROOF_FIELD] == VALUE), ("powers", True))

    def test_whatever_is_not_exactly_an_answer_means_no(self):
        line = StandIn.line
        yes = {"ok": True, "answer": "allowed", "write": True, "wake": True}

        def fields(**more):
            return lambda request: line({"id": request["id"], **yes, **more})

        def without(key):
            return lambda request: line({name: value for name, value in {"id": request["id"], **yes}.items()
                                         if name != key})

        cases = {
            "a true power beside asks": fields(answer="asks"),
            "a true power beside not_now": fields(answer="not_now", wake=False),
            "a true power beside taken_back": fields(answer="taken_back", write=False),
            "another field": fields(handle="rivet"),
            "no wake": without("wake"), "no write": without("write"), "no answer": without("answer"),
            "no id": without("id"), "no ok": without("ok"),
            "a number as a power": fields(write=1), "a word as a power": fields(wake="true"),
            "no state": fields(answer=None), "a list as the state": fields(answer=["allowed"]),
            "an unknown state": fields(answer="maybe"), "a state in other letters": fields(answer="Allowed"),
            "a refusal": lambda request: line({"id": request["id"], "ok": False, "code": 403,
                                               "error": "member_not_active", "retry_after": None}),
            "ok that is not true": fields(ok=1),
            "an answer to another request": lambda request: line({**yes, "id": "0" * 32}),
            "not JSON": lambda request: b"yes\n", "a list": lambda request: line([request["id"], True, True]),
            "a word": lambda request: b'"allowed"\n', "an empty line": lambda request: b"\n",
            "nothing": lambda request: b"",
            "a line that is cut off": lambda request: line({"id": request["id"], **yes})[:-1],
            "a long line": lambda request: line({"id": request["id"], **yes, "more": "m" * 4096}),
            "deep nesting": lambda request: b"[" * 400 + b"\n",
        }
        for name, reply in cases.items():
            with self.subTest(name):
                self.server.reply = reply
                self.assertEqual(self.ask(), NOTHING)
                self.server.seen.get(timeout=5)

    def test_a_server_of_another_account_gets_nothing_of_the_agent(self):
        self.assertEqual(self.ask(uid=os.geteuid() + 1), NOTHING)
        # The connection was made, and no byte of a request came through it.
        self.assertIsNone(self.server.seen.get(timeout=5))

    def test_no_server_and_a_slow_one_mean_no_inside_the_limit(self):
        self.server.delay = ask_server.ASK_SECONDS + 0.4
        started = time.monotonic()
        self.assertEqual(self.ask(), NOTHING)
        self.assertLess(time.monotonic() - started, ask_server.ASK_SECONDS + 0.3)
        self.server.seen.get(timeout=5)
        self.server.delay = 0
        self.assertEqual(self.ask()[0], "allowed")

        self.server.close()
        self.assertEqual(self.ask(), NOTHING, "a socket that nobody listens on")
        os.unlink(self.path)
        self.assertEqual(self.ask(), NOTHING, "no socket")
        for socket_path, uid, value in ((None, os.geteuid(), VALUE), (self.path, 0, VALUE), (self.path, True, VALUE),
                                        (self.path, os.geteuid(), None), (self.path, os.geteuid(), "short"),
                                        (self.path, os.geteuid(), "two words " * 5)):
            self.assertEqual(ask_server.powers(socket_path, uid, value), NOTHING)

    def test_nothing_is_kept_between_two_calls(self):
        self.assertEqual(self.ask(), ("allowed", True, True))
        self.server.answer = {"answer": "allowed", "write": False, "wake": True}
        self.assertEqual(self.ask(), ("allowed", False, True))
        self.server.answer = {"answer": "taken_back", "write": False, "wake": False}
        self.assertEqual(self.ask(), ("taken_back", False, False))
        self.server.reply = lambda request: b""
        self.assertEqual(self.ask(), NOTHING)
        requests = [self.server.seen.get(timeout=5) for _ in range(4)]
        # Each call is a connection of its own, with a request ID of its own.
        self.assertEqual(len({request["id"] for request in requests}), 4)


if __name__ == "__main__":
    unittest.main()
