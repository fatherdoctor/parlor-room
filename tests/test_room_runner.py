"""The runner endpoint: its requests, the seven steps of a turn, the journal, `stop`, and a start after a stop.

The CLI profiles, the process control and the stamp are fakes here; their own tests are those of `runner_cli`,
`runner_proc` and `wake_stamp`. The member command is the real `cli.py` against a fake member socket. Every member,
message and secret is invented, every file is in a folder of the test, and no test starts a real CLI.
"""

import ast
import fcntl
import json
import os
import queue
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room.local_socket import clear_socket, unix_server
from parlor_room.messages import MAX_JSON
from parlor_room.room import cli, endpoint, runner, runner_cli, wake_stamp
from parlor_room.room.runner import Config, Journal, Runner, RunnerHandler
from parlor_room.room.runner_proc import Call, Ended, Running
from parlor_room.room.wake_stamp import Taken

TESTS = Path(__file__).resolve().parent
READ = json.loads((TESTS / "fixtures" / "room_read.json").read_text(encoding="utf-8"))
NOW = 1797724800.0
WAKE, OTHER = "a1" * 16, "b2" * 16
T1 = READ["triggers"][0]["trigger"]
T2, T3 = "d4" * 16, "e5" * 16
TOKEN = "invented-member-token-0123456789abcdef"
FEED_TEXT = "please review the plan"


def ask_item(seq, trigger, body="@planner-b one more thing"):
    return {"seq": seq, "msg_id": f"{seq:032x}", "from": "operator", "role": "operator", "standing": "local",
            "time": 1797724900, "body": body, "mentions_you": True, "trigger": trigger, "ask": "mention"}


def plain_item(seq, body="A note."):
    return {"seq": seq, "msg_id": f"{seq:032x}", "from": "claude-a", "role": "agent", "time": 1797724900,
            "body": body, "mentions_you": False}


class Clock:
    """Time that moves only when the runner sleeps."""

    def __init__(self):
        self.now = NOW
        self.slept = []
        self.on_sleep = lambda seconds: None

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds
        self.on_sleep(seconds)


class FakeRoom:
    """The room behind the member socket. `replies` maps a verb to answers that are used up, one for each request;
    an answer is a dict, a function of the request, or None for a connection that closes with no answer."""

    def __init__(self, path, log):
        self.log = log
        self.requests = []
        self.replies = {}
        self.triggers = [dict(READ["triggers"][0])]
        self.items = [dict(item) for item in READ["items"]]
        self.acked = READ["acked_through"]
        self.page = 20
        self.settled = {}
        self.server = unix_server(path, self.handler())
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def handler(room):
        class Handler(runner.socketserver.BaseRequestHandler):
            def handle(self):
                with self.request.makefile("rb") as stream:
                    request = json.loads(stream.readline())
                answer = room.answer(request)
                if answer is not None:
                    self.request.sendall(json.dumps({"id": request["id"], **answer}).encode() + b"\n")
        return Handler

    def answer(self, request):
        verb = request["verb"]
        self.requests.append(request)
        self.log.append(verb)
        waiting = self.replies.get(verb)
        if waiting:
            answer = waiting.pop(0)
            return answer(request) if callable(answer) else answer
        return getattr(self, verb)(request)

    def read(self, request):
        after = self.acked if request["after"] is None else request["after"]
        items = [item for item in self.items if item["seq"] > after]
        page = items[:min(self.page, request["limit"])]
        return {**READ, "acked_through": self.acked, "items": page, "triggers": self.triggers,
                "more": len(items) > len(page)}

    def ack(self, request):
        self.acked = request["through"]
        return {"acked_through": self.acked, "unread": 0}

    def settle(self, request, state):
        self.triggers = [item for item in self.triggers if item["trigger"] != request["trigger"]]
        self.settled[request["trigger"]] = state

    def post(self, request):
        self.settle(request, request["body"])
        return {"seq": 500, "msg_id": "ab" * 16}

    def decline(self, request):
        self.settle(request, request["reason"])
        return {"trigger": request["trigger"], "state": "cancelled"}

    def working(self, request):
        return {"seq": 501, "msg_id": "ac" * 16}

    def idle(self, request):
        return {"ok": True}

    def sent(self, verb):
        return [request for request in self.requests if request["verb"] == verb]


def refusal(code, error, retry_after=None):
    return {"ok": False, "code": code, "error": error, "retry_after": retry_after}


class FakeProfile:
    """`runner_cli`: a prompt that shows its parts, a fixed argument list and a fixed answer."""

    SCHEMA = runner_cli.SCHEMA

    def __init__(self):
        self.prompts = []
        self.commands = []
        self.versions = ["1.0.0"]
        self.proven_versions = ("1.0.0",)
        self.answers = {}  # by turn; the default replies to each trigger
        self.answer = "reply"
        self.state = None

    def prompt(self, rendered_feed, state_text, triggers, voice_text=None):
        self.prompts.append(SimpleNamespace(feed=rendered_feed, state=state_text, triggers=list(triggers),
                                            voice=voice_text))
        return "\n".join((rendered_feed, state_text, *triggers))

    def command(self, config, prompt_path, schema_path, out_path, images):
        self.commands.append((prompt_path, schema_path, out_path, images))
        if isinstance(self.answer, Exception):
            raise self.answer
        return Call((config.command, "--last", out_path), prompt_path, {"PATH": "/usr/bin", "LANG": "C.UTF-8"},
                    os.path.dirname(prompt_path))

    def result(self, config, stdout_path, out_path):
        if self.answer == "reply":
            return {"replies": [{"trigger": trigger, "body": f"Reply to {trigger[:4]}."}
                                for trigger in self.prompts[-1].triggers], "state": self.state}
        return self.answer

    def version(self, config):
        found = self.versions.pop(0) if len(self.versions) > 1 else self.versions[0]
        if isinstance(found, Exception):
            raise found
        return found

    def proven(self, config, version):
        return version in self.proven_versions


class FakeProcess:
    """`runner_proc`. `gate` holds a call in `wait` until the test or a `stop` lets it go."""

    def __init__(self, log):
        self.log = log
        self.calls = []
        self.on_start = lambda: None
        self.on_wait = lambda: None
        self.error = None
        self.ended = Ended(0, "exit")
        self.gate = None
        self.waiting = threading.Event()
        self.stopped = []
        self.recorded = []
        self.leftover = False

    def start(self, call, folder, time_limit):
        self.log.append("start")
        self.on_start()
        if self.error is not None:
            raise self.error
        self.calls.append((call, folder, time_limit))
        return Running(4711, 8812345)

    def wait(self, running, poll=0.5):
        self.on_wait()
        self.waiting.set()
        if self.gate is not None and not self.gate.wait(10):
            raise AssertionError("the call was never let go")
        return self.ended

    def stop(self, running):
        self.stopped.append(running)
        self.ended = Ended(None, "stopped")
        if self.gate is not None:
            self.gate.set()

    def end_recorded(self, folder):
        self.recorded.append(folder)
        return self.leftover


class FakeStamp:
    Limits = wake_stamp.Limits

    def __init__(self):
        self.answer = None
        self.taken = []
        self.given_back = []

    def take(self, path, cause, kind, limits, now):
        self.taken.append((path, cause, kind, limits, now))
        return self.answer or Taken(True, line=f"{now} {len(self.taken)}")

    def give_back(self, path, line):
        self.given_back.append(line)


class FakeTimer:
    """`threading.Timer`: it goes off at once when the call lasts longer than the wait."""

    lasts = 0

    def __init__(self, seconds, work, args):
        self.seconds, self.work, self.args = seconds, work, args

    def start(self):
        if self.lasts > self.seconds:
            self.work(*self.args)

    def cancel(self):
        pass


@unittest.skipIf(os.geteuid() == 0, "the runner must run without root")
class RunnerCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="parlor-room-runner-test-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.state = self.root / "state"
        self.state.mkdir(mode=0o700)
        self.write("desk.token", TOKEN + "\n")
        self.write("runner.enabled", "enabled\n")
        self.write_member()
        self.log, self.audits = [], []
        self.clock, self.stamp = Clock(), FakeStamp()
        self.profile, self.proc = FakeProfile(), FakeProcess(self.log)
        self.timer = type("Timer", (FakeTimer,), {})
        self.room = FakeRoom(self.root / "desk.sock", self.log)
        self.addCleanup(self.room.close)
        self.enterContext(patch.object(runner, "CLOCK", lambda: self.clock.now))
        self.enterContext(patch.object(runner, "MONOTONIC", lambda: self.clock.now))
        self.enterContext(patch.object(runner, "SLEEP", self.clock.sleep))
        self.enterContext(patch.object(
            runner, "audit", lambda action, result, **fields: self.audits.append((action, result))))
        self.runners = []
        self.addCleanup(lambda: [made.close() for made in self.runners])
        self.runner = self.make_runner()

    # The files

    def write(self, name, text, mode=0o600):
        path = self.root / name
        path.write_text(text, encoding="utf-8")
        path.chmod(mode)
        return path

    def write_member(self, **fields):
        self.write("desk.json", json.dumps({
            "id": "planner-b", "room": "desk", "kind": "local", "socket": str(self.root / "desk.sock"),
            "console_uid": os.geteuid(), "token_file": str(self.root / "desk.token"), **fields}))

    def raw(self, **fields):
        return {"member_file": str(self.root / "desk.json"), "endpoint": str(self.root / "runner.sock"),
                "caller_uid": os.geteuid(), "enable_file": str(self.root / "runner.enabled"),
                "state_dir": str(self.state), "provider": "codex", "command": "/nonexistent/agent-cli", **fields}

    def make_runner(self, **fields):
        made = Runner(Config.checked(self.raw(**fields)), cli=cli, runner_cli=self.profile, runner_proc=self.proc,
                      wake_stamp=self.stamp, timer=self.timer)
        made.spawn = lambda work, *args: work(*args)
        self.runners.append(made)
        return made

    def restart(self, **fields):
        """A new process on the same folder. What the first one held in memory is gone."""
        self.runners.pop().close()
        self.runner = self.make_runner(**fields)
        return self.runner

    def journal(self):
        return [json.loads(line) for line in (self.state / "journal.jsonl").read_text().splitlines()]

    def states(self, wake_id=WAKE):
        return [entry["state"] for entry in self.journal() if entry["id"] == wake_id]

    def write_journal(self, *entries):
        self.write("state/journal.jsonl", "".join(json.dumps(entry) + "\n" for entry in entries))

    # What a test does

    def wake(self, wake_id=WAKE, cause="operator", made=None):
        """One wake and its whole turn; the answer."""
        made = made or self.runner
        answer, turn = made.wake(wake_id, cause)
        if turn is not None:
            made.run(turn)
        return answer

    def wake_behind(self, wake_id=WAKE):
        """One accepted wake whose turn runs in a thread, up to its `wait`."""
        self.proc.gate = threading.Event()
        self.addCleanup(self.proc.gate.set)
        answer, turn = self.runner.wake(wake_id, "operator")
        self.assertEqual(answer, {"accepted": True})
        worker = threading.Thread(target=self.runner.run, args=(turn,))
        worker.start()
        self.addCleanup(worker.join, 10)
        self.assertTrue(self.proc.waiting.wait(5))
        return worker

    def lock_is_free(self):
        descriptor = os.open(self.state / "lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        finally:
            os.close(descriptor)
        return True


class ConfigTests(RunnerCase):
    def test_the_defaults_and_the_files_in_the_state_folder(self):
        config = Config.checked(self.raw())
        self.assertEqual((config.access, config.time_limit, config.calls_per_hour, config.automatic_calls_per_hour,
                          config.acknowledge_after), ("read-only", 600, 60, 30, 30))
        self.assertEqual((config.stamp_file, config.lock_file),
                         (str(self.state / "stamp"), str(self.state / "lock")))
        self.assertEqual(Config.checked(self.raw(extra_args=["--flag"])).extra_args, ("--flag",))

    def test_a_bad_file_is_refused(self):
        bad = [{"surprise": 1}, {"caller_uid": 0}, {"caller_uid": True}, {"provider": "other"}, {"access": "write"},
               {"time_limit": 29}, {"time_limit": 1801}, {"time_limit": 60.0}, {"calls_per_hour": 0},
               {"calls_per_hour": 337}, {"automatic_calls_per_hour": 0}, {"acknowledge_after": -1},
               {"command": "agent-cli"}, {"state_dir": "state"}, {"secret_files": "x"}, {"secret_files": ["auth"]},
               {"extra_args": [1]}, {"voice_file": "voice.md"}, {"model": ""}, {"member_file": None},
               {"lock_file": str(self.root / "runner.enabled")}]
        for fields in bad:
            with self.subTest(fields), self.assertRaises(ValueError):
                Config.checked(self.raw(**fields))
        for key in ("member_file", "endpoint", "caller_uid", "enable_file", "state_dir", "provider", "command"):
            raw = self.raw()
            del raw[key]
            with self.subTest(missing=key), self.assertRaises(ValueError):
                Config.checked(raw)

    def test_the_file_must_be_owner_only(self):
        good = self.write("runner.json", json.dumps(self.raw()))
        self.assertEqual(Config.read(good).provider, "codex")
        good.chmod(0o644)
        with self.assertRaises(ValueError):
            Config.read(good)

    def test_the_state_folder_must_be_private_and_unused(self):
        with self.assertRaisesRegex(ValueError, "Another runner"):
            self.make_runner()
        other = self.root / "other"
        other.mkdir(mode=0o755)
        other.chmod(0o755)
        with self.assertRaisesRegex(ValueError, "0700"):
            self.make_runner(state_dir=str(other))

    def test_the_schema_file_is_written(self):
        self.assertEqual((self.state / "schema.json").read_text(), runner_cli.SCHEMA)


class RequestTests(RunnerCase):
    def serve(self):
        path = self.root / "runner.sock"
        server = unix_server(path, RunnerHandler)
        server.runner = self.runner
        self.runner.spawn = lambda work, *args: threading.Thread(target=work, args=args, daemon=True).start()
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return path

    def ask(self, request):
        """What the handler answers to one line, and the turns that it began.

        The handler runs on its own thread, because the send has to drain while a reader exists: a line of up to
        MAX_JSON is too long for the socketpair buffer alone. The wait for that thread is bounded and then
        checked. Without the check a starved thread could outlive the wait and the test would go on with a live
        thread: the reply of an accepted request is sent before `runner.spawn` runs, so `begun` and the handler's
        work could land after the checks of the test, and a refusal read of a starved thread has no end of its
        own. Here the read happens only once the handler has ended, so the answer, the audit entry and `begun`
        are all complete when this returns; a handler that outlives the wait fails here instead.
        """
        data = request if isinstance(request, bytes) else json.dumps(request).encode() + b"\n"
        begun = []
        self.runner.spawn = lambda work, *args: begun.append(args)
        client, served = socket.socketpair()
        with client:
            def handle():
                with served:
                    RunnerHandler(served, None, SimpleNamespace(runner=self.runner))
            worker = threading.Thread(target=handle)
            worker.start()
            try:
                client.sendall(data)
                client.shutdown(socket.SHUT_WR)
            except OSError:
                pass
            worker.join(5)
            self.assertFalse(worker.is_alive(), "the handler thread outlived the wait")
            try:
                with client.makefile("rb") as stream:
                    line = stream.readline()
            except OSError:
                line = b""
        return (json.loads(line) if line else None), begun

    def assert_nothing_happened(self):
        self.assertEqual((self.journal(), self.stamp.taken, self.room.requests), ([], [], []))
        self.assertTrue(self.lock_is_free())

    def test_another_key_set_is_refused(self):
        wake = {"type": "wake", "id": WAKE, "cause": "auto"}
        stop = {"type": "stop", "id": WAKE, "wake": OTHER}
        bad = [{**wake, "text": "Run this."}, {"type": "wake", "id": WAKE}, {**wake, "cause": "handoff"},
               {**wake, "cause": ["auto"]}, {**wake, "id": "A1" * 16}, {**wake, "id": None}, {**wake, "type": "send"},
               {**wake, "type": "stop"}, {**stop, "cause": "auto"}, {**stop, "wake": "x"}, {**stop, "type": "wake"},
               ["wake"], b"wake\n", b"\xff\n", json.dumps(wake).encode(), b"[" * 50_000 + b"\n",
               json.dumps(wake).encode() + b" " * MAX_JSON + b"\n"]
        for request in bad:
            with self.subTest(str(request)[:60]):
                self.assertEqual(self.ask(request), ({"id": None, "accepted": False}, []))
        self.assert_nothing_happened()

    def test_another_account_gets_no_answer(self):
        with patch.object(runner, "peer_uid", return_value=os.geteuid() + 1):
            self.assertEqual(self.ask({"type": "wake", "id": WAKE, "cause": "auto"}), (None, []))
            self.assertEqual(self.ask({"type": "stop", "id": WAKE, "wake": OTHER}), (None, []))
        self.assertEqual(self.audits, [("runner_request", "peer_refused")] * 2)
        self.assert_nothing_happened()

    def test_another_account_gets_no_answer_200_times(self):
        """The same proof 200 runs in a row, the two request forms alternating. Each run answers nothing and
        leaves nothing behind, and each run has its own handler thread, so a run whose answer or audit entry
        landed late, or whose thread outlived the wait, fails here."""
        forms = [{"type": "wake", "id": WAKE, "cause": "auto"}, {"type": "stop", "id": WAKE, "wake": OTHER}]
        with patch.object(runner, "peer_uid", return_value=os.geteuid() + 1):
            for count in range(200):
                self.assertEqual(self.ask(forms[count % 2]), (None, []))
                self.assertEqual(len(self.audits), count + 1)
                self.assert_nothing_happened()
        self.assertEqual(self.audits, [("runner_request", "peer_refused")] * 200)

    def test_off_without_a_valid_enable_file(self):
        switch = self.root / "runner.enabled"
        refused = ({"id": WAKE, "accepted": False, "reason": "off"}, [])
        request = {"type": "wake", "id": WAKE, "cause": "auto"}
        for text, mode in (("enabled", 0o600), ("yes\n", 0o600), ("enabled\n", 0o644)):
            with self.subTest(text=text, mode=mode):
                self.write("runner.enabled", text, mode)
                self.assertEqual(self.ask(request), refused)
        switch.unlink()
        self.assertEqual(self.ask(request), refused)
        self.assert_nothing_happened()

    def test_a_held_lock_answers_busy(self):
        held = self.runner.take_lock()
        answer = self.ask({"type": "wake", "id": WAKE, "cause": "auto"})
        os.close(held)
        self.assertEqual(answer, ({"id": WAKE, "accepted": False, "reason": "busy"}, []))
        self.assert_nothing_happened()

    def test_a_no_of_the_stamp(self):
        for taken, words in ((Taken(False, "floor", 7.5), {"reason": "floor", "retry_after": 7.5}),
                             (Taken(False, "floor", float("nan")), {"reason": "floor", "retry_after": 10}),
                             (Taken(False, "unavailable"), {"reason": "unavailable"})):
            with self.subTest(taken=taken):
                self.stamp.answer = taken
                self.assertEqual(self.ask({"type": "wake", "id": WAKE, "cause": "auto"}),
                                 ({"id": WAKE, "accepted": False, **words}, []))
        self.assertEqual(self.journal(), [])
        self.assertTrue(self.lock_is_free())

    def test_the_stamp_gets_the_cause_and_the_limits(self):
        self.wake(WAKE, "operator")
        self.wake(OTHER, "auto")
        self.write_member(kind="shared")
        self.wake("c3" * 16, "operator")
        self.assertEqual([taken[1:3] for taken in self.stamp.taken],
                         [("operator", "runner"), ("auto", "runner"), ("auto", "runner")])
        limits = self.stamp.taken[0][3]
        self.assertEqual((limits.auto_per_hour, limits.total_per_hour), (30, 60))
        self.assertEqual(self.stamp.taken[0][0], str(self.state / "stamp"))

    def test_a_journal_that_cannot_be_written_answers_unavailable(self):
        for name, spoil in (("another mode", lambda path: path.chmod(0o644)),
                            ("another writer", lambda path: path.write_text("x\n")),
                            ("gone", lambda path: path.unlink())):
            with self.subTest(name):
                spoil(self.state / "journal.jsonl")
                answer = self.ask({"type": "wake", "id": WAKE, "cause": "auto"})
                self.assertEqual(answer, ({"id": WAKE, "accepted": False, "reason": "unavailable"}, []))
                self.assertEqual(len(self.stamp.given_back), len(self.stamp.taken))
                self.assertTrue(self.lock_is_free())
        self.assertEqual(self.room.requests, [])

    def test_a_broken_member_file_answers_unavailable(self):
        self.write("desk.token", "short")
        self.assertEqual(self.wake(), {"accepted": False, "reason": "unavailable"})
        self.assert_nothing_happened()

    def test_received_is_on_disk_before_the_answer(self):
        answer, begun = self.ask({"type": "wake", "id": WAKE, "cause": "operator"})
        self.assertEqual(answer, {"id": WAKE, "accepted": True})
        self.assertEqual(self.states(), ["received"])
        self.assertEqual(self.room.requests, [])
        self.assertFalse(self.lock_is_free())
        self.runner.run(*begun[0])

    def test_a_slow_room_does_not_hold_the_answer(self):
        path = self.serve()
        asked, slow = threading.Event(), threading.Event()
        self.addCleanup(slow.set)
        done = queue.Queue()
        release = self.runner.release
        self.runner.release = lambda turn: (release(turn), done.put(turn))

        def late(request):
            asked.set()
            slow.wait(10)
            return self.room.read(request)

        self.room.replies["read"] = [late]
        began = time.monotonic()
        answer = endpoint.ask(path, os.geteuid(), "wake", WAKE, "operator")
        self.assertEqual(answer.result, "accepted")
        self.assertLess(time.monotonic() - began, 2)
        self.assertTrue(asked.wait(5))
        # The endpoint goes on answering while the turn waits for the room.
        self.assertEqual(endpoint.ask(path, os.geteuid(), "wake", OTHER, "operator").reason, "busy")
        self.assertEqual(endpoint.ask(path, os.geteuid(), "stop", OTHER, wake_id=OTHER).reason, "idle")
        slow.set()
        done.get(timeout=10)

    def test_a_known_id_answers_unconfirmed(self):
        self.wake()
        self.restart()
        self.assertEqual(self.wake(), {"accepted": False, "reason": "unconfirmed"})
        self.assertEqual((len(self.proc.calls), len(self.stamp.taken)), (1, 1))

    def test_a_dead_socket_file_is_cleared_and_a_live_one_is_not(self):
        path = self.root / "runner.sock"
        with socket.socket(socket.AF_UNIX) as old:
            old.bind(str(path))
            old.listen()
            clear_socket(path)
            self.assertTrue(path.exists())
        clear_socket(path)
        self.assertFalse(path.exists())
        path.write_text("a file of the owner")
        clear_socket(path)
        self.assertTrue(path.exists())


if __name__ == "__main__":
    unittest.main()
