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

from parlor_room.local_socket import unix_server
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
        """What the handler answers to one line, and the turns that it began."""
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
            self.runner.clear_endpoint()
            self.assertTrue(path.exists())
        self.runner.clear_endpoint()
        self.assertFalse(path.exists())
        path.write_text("a file of the owner")
        self.runner.clear_endpoint()
        self.assertTrue(path.exists())


class TurnTests(RunnerCase):
    def test_one_turn_from_the_wake_to_the_close(self):
        self.profile.state = "The plan is reviewed.\n"
        images = self.state / "work" / "images"

        def fetch(member, seq, folder):
            path = Path(folder) / f"room-{seq}-0123456789abcdef.png"
            path.write_bytes(b"invented")
            return path

        def look():
            self.assertEqual(self.states(), ["received", "started"])
            self.assertEqual(self.journal()[-1]["triggers"], [T1])
            prompt = Path(self.profile.commands[0][0])
            self.assertEqual(stat.S_IMODE(prompt.stat().st_mode), 0o600)
            self.assertIn(FEED_TEXT, prompt.read_text())

        self.proc.on_start = look
        with patch.object(cli, "fetch_image", fetch, create=True):
            self.assertEqual(self.wake(), {"accepted": True})
        self.assertEqual(self.states(), ["received", "started", "answered", "answered", "done"])
        self.assertEqual(self.room.settled, {T1: f"Reply to {T1[:4]}."})
        self.assertEqual(self.room.sent("post")[0]["client_msg_id"], cli.reply_id(T1))
        self.assertEqual(self.room.acked, 414)
        self.assertEqual((self.state / "state.md").read_text(), "The plan is reviewed.\n")
        self.assertEqual(self.log, ["read", "read", "start", "idle", "post", "ack"])
        self.assertEqual(self.room.sent("read")[1]["limit"], 1)
        prompt_path, schema_path, out_path, fetched = self.profile.commands[0]
        work = self.state / "work"
        self.assertEqual((prompt_path, schema_path, out_path),
                         (str(work / f"turn-{WAKE}.md"), str(self.state / "schema.json"),
                          str(self.state / "call.last")))
        self.assertEqual(fetched, [str(images / "room-412-0123456789abcdef.png")])
        self.assertIn(fetched[0], self.profile.prompts[0].feed)
        self.assertEqual((list(work.glob("turn-*")), list(images.iterdir())), ([], []))
        call, folder, limit = self.proc.calls[0]
        self.assertEqual((folder, limit), (str(self.state), 600))
        self.assertNotIn(FEED_TEXT, json.dumps([call.argv, call.env]))
        self.assertEqual(self.stamp.given_back, [])

    def test_answered_is_on_disk_and_the_lock_is_free_before_the_first_post(self):
        seen = []

        def look(request):
            seen.append((self.states()[-1], self.lock_is_free(), "idle" in self.log))
            return self.room.post(request)

        self.room.replies["post"] = [look]
        self.wake()
        self.assertEqual(seen, [("answered", True, True)])
        answered = next(entry for entry in self.journal() if entry["state"] == "answered")
        self.assertEqual(set(answered), {"id", "state", "at", "triggers", "replies", "new_state", "posted"})

    def test_with_no_open_trigger_nothing_starts(self):
        self.room.triggers = []
        self.wake()
        self.assertEqual(self.states(), ["received", "nothing"])
        self.assertEqual((len(self.stamp.given_back), self.proc.calls, self.room.acked), (1, [], 414))
        self.assertTrue(self.lock_is_free())
        self.assertEqual(self.log[-1], "idle")

    def test_a_room_that_gives_no_answer_is_asked_three_times(self):
        self.room.replies["read"] = [None, refusal(503, "policy_unavailable"), None]
        self.wake()
        self.assertEqual(self.clock.slept, [5, 15])
        self.assertEqual((self.states(), len(self.stamp.given_back)), (["received", "nothing"], 1))
        self.assertEqual(self.room.sent("ack"), [])

    def test_a_malformed_page_is_no_answer(self):
        good = self.room.read({"after": None, "limit": 50})
        self.room.replies["read"] = [{**good, "items": [{"seq": "1", "body": "x"}]},
                                     {**good, "triggers": [plain_item(420)]}]
        self.wake()
        self.assertEqual(self.states()[-1], "done")

    def test_thirty_unread_messages_are_all_read(self):
        self.room.items = [plain_item(seq, f"note {seq}.") for seq in range(420, 450)]
        self.wake()
        self.assertEqual([request["after"] for request in self.room.sent("read")], [None, 439, None])
        for seq in range(420, 450):
            self.assertIn(f"note {seq}.", self.profile.prompts[0].feed)
        self.assertEqual(self.room.acked, 449)

    def test_a_long_feed_loses_its_oldest_messages_and_never_an_ask(self):
        self.room.items = [plain_item(seq, f"note {seq}." + "x" * 7900) for seq in range(420, 460)]
        self.wake()
        prompt = self.profile.prompts[-1].feed
        self.assertLessEqual(len(prompt), runner.MAX_PROMPT)
        self.assertIn(FEED_TEXT, prompt)
        self.assertIn("note 459.", prompt)
        self.assertNotIn("note 420.", prompt)
        self.assertRegex(prompt, r"\([0-9]+ older messages are left out")
        self.assertEqual(self.room.acked, 459)

    def test_ten_pages_at_most(self):
        self.room.page = 1
        self.room.items = [plain_item(seq) for seq in range(420, 440)]
        self.wake()
        self.assertEqual(len(self.room.sent("read")), 11)
        self.assertEqual(self.room.acked, 429)

    def test_two_triggers_get_two_replies(self):
        self.room.triggers.append(ask_item(415, T2))
        self.wake()
        self.assertEqual(sorted(self.room.settled), sorted([T1, T2]))
        self.assertEqual(self.profile.prompts[0].triggers, [T1, T2])

    def test_more_triggers_than_one_answer_holds_stay_open_and_unacknowledged(self):
        self.room.triggers = [ask_item(420 + number, f"{number:032x}") for number in range(10)]
        self.wake()
        self.assertEqual(len(self.profile.prompts[0].triggers), 8)
        self.assertNotIn(f"{8:032x}", self.profile.prompts[0].feed)
        self.assertEqual((len(self.room.triggers), self.room.acked), (2, 427))
        self.wake(OTHER)
        self.assertEqual((self.room.triggers, len(self.proc.calls)), ([], 2))

    def test_a_trigger_cancelled_after_the_read_starts_nothing(self):
        def cancelled(request):
            answer = self.room.read(request)
            self.room.triggers = []
            return answer

        self.room.replies["read"] = [cancelled]
        self.wake()
        self.assertEqual((self.states(), self.proc.calls), (["received", "nothing"], []))
        self.assertEqual(len(self.stamp.given_back), 1)

    def test_only_the_triggers_that_are_still_open_enter_the_prompt(self):
        self.room.triggers.append(ask_item(415, T2))

        def cancelled(request):
            answer = self.room.read(request)
            self.room.triggers = self.room.triggers[1:]
            return answer

        self.room.replies["read"] = [cancelled]
        self.wake()
        self.assertEqual(self.profile.prompts[0].triggers, [T2])
        self.assertNotIn(T1, self.profile.prompts[0].feed)

    def test_a_version_that_is_not_proven_starts_nothing(self):
        self.profile.versions = ["1.0.0", "1.0.1"]
        self.wake()
        self.room.triggers = [ask_item(420, T2)]
        with patch("sys.stderr") as errors:
            self.wake(OTHER)
        self.assertIn("not proven", "".join(str(call) for call in errors.mock_calls))
        self.assertEqual(self.states(OTHER), ["received", "not_started"])
        self.assertEqual((self.room.settled[T2], len(self.proc.calls)), ("failed", 1))
        self.assertEqual(len(self.stamp.given_back), 1)

    def test_a_version_that_cannot_be_read_is_not_proven(self):
        self.profile.versions = [FileNotFoundError("no such program")]
        with patch("sys.stderr"):
            self.wake()
        self.assertEqual((self.room.settled, self.proc.calls), ({T1: "failed"}, []))

    def test_the_owner_access_needs_no_proof(self):
        self.restart(access="owner")
        self.profile.proven_versions = ()
        self.wake()
        self.assertEqual(self.states()[-1], "done")
        self.assertIn(("runner_call", "owner"), self.audits)

    def test_a_program_that_does_not_start_can_be_asked_again(self):
        self.proc.error = FileNotFoundError("no such program")
        self.wake()
        self.assertEqual(self.states(), ["received", "started", "not_started"])
        self.assertNotIn("triggers", self.journal()[-1])
        self.assertEqual((self.room.settled, len(self.stamp.given_back)), ({T1: "failed"}, 1))
        self.proc.error = None
        self.room.triggers = [ask_item(420, T2)]
        self.wake(OTHER)
        self.assertEqual((self.states(OTHER)[-1], len(self.proc.calls)), ("done", 1))

    def test_a_launcher_that_could_not_start_the_cli_counts_as_not_started(self):
        self.proc.ended = Ended(None, "exit")
        self.profile.answer = None
        self.proc.on_start = lambda: self.write("state/call.pid", '{"pid": 4711, "ticks": 8812345}')
        self.wake()
        self.assertEqual(self.states(), ["received", "started", "not_started"])
        self.assertEqual(self.room.settled, {T1: "failed"})

    def test_an_error_of_start_with_a_launcher_left_is_no_free_try(self):
        self.proc.error, self.proc.leftover = RuntimeError("late"), True
        self.wake()
        self.assertEqual((self.states()[-1], self.stamp.given_back), ("abandoned", []))
        self.assertEqual(self.room.settled, {T1: "failed"})

    def test_a_command_that_is_refused_starts_nothing(self):
        self.profile.answer = ValueError("a refused flag")
        self.wake()
        self.assertEqual((self.states(), self.proc.calls), (["received", "not_started"], []))
        self.assertEqual(self.room.settled, {T1: "failed"})

    def test_a_call_that_leaves_no_answer_declines_with_its_reason(self):
        for number, (ended, answer, reason) in enumerate((
                (Ended(1, "exit"), None, "failed"), (Ended(None, "timeout"), "reply", "timeout"),
                (Ended(None, "stopped"), "reply", "stopped"), (Ended(None, "lost"), "reply", "failed"),
                (Ended(0, "exit"), {"replies": []}, "failed"),
                (Ended(0, "exit"), {"replies": [{"trigger": "x", "body": "y"}], "state": None}, "failed"))):
            with self.subTest(ended=ended, answer=answer):
                trigger = f"{number:032x}"
                self.room.triggers = [ask_item(420 + number, trigger)]
                self.proc.ended, self.profile.answer = ended, answer
                self.wake(f"{number + 100:032x}")
                self.assertEqual(self.room.settled[trigger], reason)
                self.assertEqual(self.states(f"{number + 100:032x}")[-1], "abandoned")
        self.assertEqual(self.room.sent("post"), [])
        self.assertNotIn("outcome", self.room.sent("decline")[-1])

    def test_a_failed_call_with_owner_access_says_that_the_outcome_is_uncertain(self):
        self.restart(access="owner")
        self.proc.ended = Ended(None, "timeout")
        self.wake()
        decline = self.room.sent("decline")[0]
        self.assertEqual((decline["reason"], decline["outcome"], decline["outcome_key"]),
                         ("timeout", "uncertain", cli.action_key(T1)))

    def test_an_error_nobody_foresaw_ends_the_call_and_frees_the_lock(self):
        def broken():
            raise RuntimeError("surprise")

        self.proc.on_wait = broken
        self.wake()
        self.assertEqual((self.states()[-1], self.proc.recorded), ("abandoned", [str(self.state)]))
        self.assertEqual(self.room.settled, {T1: "failed"})
        self.assertTrue(self.lock_is_free())

    def test_the_files_of_an_old_call_are_gone_before_a_start(self):
        names = ("call.out", "call.err", "call.last", "call.pid", "call.exit")
        for name in names:
            self.write(f"state/{name}", "old")
        self.proc.on_start = lambda: self.assertEqual([name for name in names if (self.state / name).exists()], [])
        self.wake()
        self.assertEqual(self.states()[-1], "done")

    def test_a_long_call_says_working_once(self):
        self.timer.lasts = 31
        self.wake()
        [working] = self.room.sent("working")
        self.assertEqual((working["trigger"], working["client_msg_id"]), (T1, cli.reply_id(T1, "working")))
        self.assertNotIn("body", working)

    def test_a_short_call_or_a_zero_says_nothing(self):
        self.timer.lasts = 29
        self.wake()
        self.restart(acknowledge_after=0)
        self.timer.lasts = 1000
        self.room.triggers = [ask_item(420, T2)]
        self.wake(OTHER)
        self.assertEqual(self.room.sent("working"), [])

    def test_the_notes_and_the_voice_enter_the_prompt_cleaned(self):
        self.write("state/state.md", "old\u200b notes\u00a0here")
        self.write("voice.md", "Write short lines.")
        self.restart(voice_file=str(self.root / "voice.md"))
        self.wake()
        self.assertEqual((self.profile.prompts[0].state, self.profile.prompts[0].voice),
                         ("old notes here", "Write short lines."))

    def test_long_notes_are_cut_at_a_line_end(self):
        line = "n" * 99 + "\n"
        self.profile.state = line * 1000
        self.wake()
        notes = (self.state / "state.md").read_text()
        self.assertEqual(notes, line * (runner.MAX_NOTES // 100))
        self.runner.keep_notes("\u00e9" * runner.MAX_NOTES)
        self.assertEqual((self.state / "state.md").read_text(), "\u00e9" * (runner.MAX_NOTES // 2))

    def test_notes_that_cannot_be_written_leave_the_old_ones(self):
        self.write("state/state.md", "old")
        self.profile.state = "new"
        with patch.object(runner.os, "replace", side_effect=OSError("full")):
            self.runner.keep_notes("new")
        self.assertEqual((self.state / "state.md").read_text(), "old")
        self.assertEqual(list(self.state.glob(".runner-*")), [])

    def test_two_runner_files_with_one_lock_run_one_call(self):
        other = self.root / "other"
        other.mkdir(mode=0o700)
        second = self.make_runner(state_dir=str(other), endpoint=str(self.root / "second.sock"),
                                  lock_file=str(self.state / "lock"))
        worker = self.wake_behind()
        self.assertEqual(self.wake(OTHER, made=second), {"accepted": False, "reason": "busy"})
        self.proc.gate.set()
        worker.join(5)
        self.room.triggers = [ask_item(420, T2)]
        self.assertEqual(self.wake(OTHER, made=second), {"accepted": True})
        self.assertEqual(len(self.proc.calls), 2)


class StopTests(RunnerCase):
    def test_a_stop_of_a_received_wake_keeps_its_call_from_starting(self):
        answer, turn = self.runner.wake(WAKE, "operator")
        self.assertEqual(self.runner.stop(WAKE), {"accepted": True})
        self.runner.run(turn)
        self.assertEqual((self.states(), self.proc.calls), (["received", "nothing"], []))

    def test_a_stop_just_before_the_start_is_seen(self):
        command = self.profile.command

        def stop_now(*args):
            self.assertEqual(self.runner.stop(WAKE), {"accepted": True})
            return command(*args)

        self.profile.command = stop_now
        self.wake()
        self.assertEqual((self.states(), self.proc.calls), (["received", "nothing"], []))
        # The trigger is still open in this room, so it is not acknowledged away.
        self.assertEqual(self.room.sent("ack"), [])

    def test_a_stop_ends_the_running_call(self):
        worker = self.wake_behind()
        self.assertEqual(self.runner.stop(WAKE), {"accepted": True})
        worker.join(5)
        self.assertEqual(self.proc.stopped, [Running(4711, 8812345)])
        self.assertEqual(self.room.settled, {T1: "stopped"})

    def test_a_stop_during_the_start_reaches_the_call(self):
        # `start` runs without the mutex, so a stop can come before the call has a name.
        self.proc.on_start = lambda: self.assertEqual(self.runner.stop(WAKE), {"accepted": True})
        self.wake()
        self.assertEqual(self.proc.stopped, [Running(4711, 8812345)])
        self.assertEqual(self.room.settled, {T1: "stopped"})

    def test_a_stop_of_another_wake_ends_nothing(self):
        idle = {"accepted": False, "reason": "idle"}
        self.assertEqual(self.runner.stop(OTHER), idle)
        worker = self.wake_behind()
        self.assertEqual(self.runner.stop(OTHER), idle)
        self.assertEqual(self.proc.stopped, [])
        self.proc.gate.set()
        worker.join(5)
        self.assertEqual(self.states()[-1], "done")
        self.assertEqual(self.runner.stop(WAKE), idle)


class PostTests(RunnerCase):
    def reply(self, body):
        self.profile.answer = {"replies": [{"trigger": T1, "body": body}], "state": None}

    def test_the_final_refusals_drop_the_reply(self):
        rows = ((409, "trigger_consumed"), (409, "trigger_expired"), (409, "room_paused"), (409, "member_paused"),
                (409, "outside_active_window"), (403, "muted"), (403, "member_not_active"))
        for number, (code, error) in enumerate(rows):
            with self.subTest(error):
                wake_id = f"{number + 100:032x}"
                self.room.triggers = [ask_item(420 + number, f"{number:032x}")]
                self.room.replies["post"] = [refusal(code, error)]
                self.wake(wake_id)
                self.assertEqual(self.states(wake_id)[-1], "done")
        self.assertEqual((len(self.room.sent("post")), self.room.sent("decline")), (len(rows), []))
        self.assertEqual(self.clock.slept, [])

    def test_no_answer_and_503_are_repeated_with_a_growing_wait(self):
        self.room.replies["post"] = [None, refusal(503, "policy_unavailable")] + [None] * 7
        self.wake()
        self.assertEqual(self.clock.slept, [5, 10, 20, 40, 80, 160, 300, 300, 300])
        self.assertEqual(len({(post["client_msg_id"], post["body"]) for post in self.room.sent("post")}), 1)
        self.assertEqual(self.states()[-1], "done")

    def test_a_reply_older_than_twelve_hours_is_dropped(self):
        self.room.replies["post"] = [None] * 1000
        self.wake()
        self.assertLessEqual(sum(self.clock.slept), 12 * 3600)
        self.assertGreater(sum(self.clock.slept), 11 * 3600)
        self.assertEqual(self.states()[-1], "done")

    def test_429_is_posted_again_at_its_time_while_a_second_call_runs(self):
        self.room.replies["post"] = [refusal(429, "budget", 90)]

        def second(seconds):
            self.clock.on_sleep = lambda seconds: None
            self.room.triggers.append(ask_item(420, T2))
            self.assertEqual(self.wake(OTHER), {"accepted": True})

        self.clock.on_sleep = second
        self.wake()
        self.assertEqual(self.clock.slept, [90])
        # The waiting reply is no ask of the second call.
        self.assertEqual([prompt.triggers for prompt in self.profile.prompts], [[T1], [T2]])
        self.assertNotIn(T1, self.profile.prompts[1].feed)
        self.assertEqual([post["trigger"] for post in self.room.sent("post")], [T1, T2, T1])
        self.assertEqual((self.states()[-1], self.states(OTHER)[-1]), ("done", "done"))

    def test_422_declines(self):
        self.room.replies["post"] = [refusal(422, "invalid_message")]
        self.wake()
        self.assertEqual((self.room.settled, self.states()[-1]), ({T1: "failed"}, "done"))

    def test_a_trigger_without_a_reply_is_declined(self):
        self.profile.answer = {"replies": [{"trigger": T3, "body": "To nobody."}], "state": None}
        self.wake()
        self.assertEqual((self.room.settled, self.room.sent("post")), ({T1: "declined"}, []))

    def test_a_body_is_cleaned_and_cut(self):
        self.reply("Two\u00a0words\u200b.\n")
        self.wake()
        self.assertEqual(self.room.settled[T1], "Two words.")
        self.room.triggers = [ask_item(420, T1)]
        kind, body, _ = self.runner.job(cli.load_member(self.root / "desk.json"), "y" * 9000)
        self.assertEqual((kind, len(body)), ("post", 8000))
        self.assertTrue(body.endswith(runner.CUT_LINE))

    def test_a_blank_reply_declines(self):
        self.reply(" \u200b\n")
        self.wake()
        self.assertEqual((self.room.settled, self.room.sent("post")), ({T1: "failed"}, []))

    def test_a_reply_with_a_secret_is_declined(self):
        line = "invented-sign-in-line-42"
        self.write("auth.txt", f"short\n  {line}\n")
        self.restart(secret_files=[str(self.root / "auth.txt")])
        member = cli.load_member(self.root / "desk.json")
        for body in (f"It is {TOKEN}.", TOKEN[:9] + "\u200b" + TOKEN[9:], "z" * 7980 + TOKEN, f"See {line}"):
            with self.subTest(body[:40]):
                self.assertEqual(self.runner.job(member, body), ("decline", "failed", None))
        self.assertEqual(self.runner.job(member, "This is short.")[0], "post")
        self.reply(f"The token is {TOKEN}")
        self.wake()
        self.assertEqual((self.room.settled, self.room.sent("post")), ({T1: "failed"}, []))
        self.assertIn(("secret_refused", "refused"), self.audits)
        (self.root / "auth.txt").unlink()
        self.assertEqual(self.runner.job(member, "Harmless.")[0], "decline")


class StartTests(RunnerCase):
    """A start after a stop: what each state of the journal leads to."""

    def answered(self, **fields):
        return {"id": WAKE, "state": "answered", "at": NOW, "triggers": [T1, T2],
                "replies": [{"trigger": T1, "body": "One."}, {"trigger": T2, "body": "Two."}],
                "new_state": "notes of the call\n", "posted": [T1], **fields}

    def started(self):
        return {"id": WAKE, "state": "started", "at": NOW, "triggers": [T1]}

    def test_answered_posts_once(self):
        self.write_journal(self.answered())
        self.restart().recover()
        self.assertEqual(self.room.settled, {T2: "Two."})
        self.assertEqual((self.state / "state.md").read_text(), "notes of the call\n")
        self.restart().recover()
        self.assertEqual((len(self.room.sent("post")), self.states()), (1, ["done"]))

    def test_an_older_answer_does_not_bring_back_its_notes(self):
        self.write("state/state.md", "newer")
        self.write_journal(self.answered(), {"id": OTHER, "state": "done", "at": NOW, "triggers": [T3]})
        self.restart().recover()
        self.assertEqual((self.state / "state.md").read_text(), "newer")
        self.assertEqual(self.room.settled, {T2: "Two."})

    def test_started_with_a_complete_answer_goes_on(self):
        self.write_journal(self.started())
        self.write("state/call.exit", '{"code": 0, "reason": "exit"}')
        self.profile.answer = {"replies": [{"trigger": T1, "body": "Late."}], "state": None}
        self.restart().recover()
        self.assertEqual((self.room.settled, self.proc.recorded), ({T1: "Late."}, []))
        self.assertEqual(self.states()[-1], "done")

    def test_started_without_an_answer_is_abandoned_and_never_asked_again(self):
        for exit_record in (None, '{"code": null, "reason": "timeout"}', "cut"):
            with self.subTest(exit_record):
                self.write_journal(self.started())
                (self.state / "call.exit").unlink(missing_ok=True)
                if exit_record:
                    self.write("state/call.exit", exit_record)
                self.restart().recover()
                self.assertEqual((self.states()[-1], self.proc.recorded.pop()), ("abandoned", str(self.state)))
                self.assertEqual(self.room.settled, {T1: "failed"})
        self.assertNotIn("outcome", self.room.sent("decline")[0])
        # The room still shows the first trigger, as after a decline that was lost.
        self.room.triggers = [dict(READ["triggers"][0]), ask_item(420, T2)]
        self.wake(OTHER)
        self.assertEqual(self.profile.prompts[0].triggers, [T2])
        self.assertNotIn(T1, self.profile.prompts[0].feed)

    def test_started_with_owner_access_says_uncertain(self):
        self.write_journal(self.started())
        self.restart(access="owner").recover()
        [decline] = self.room.sent("decline")
        self.assertEqual((decline["reason"], decline["outcome"], decline["outcome_key"]),
                         ("failed", "uncertain", cli.action_key(T1)))

    def test_received_becomes_nothing_and_its_trigger_can_be_asked(self):
        self.write_journal({"id": WAKE, "state": "received", "at": NOW})
        self.write(f"state/work/turn-{WAKE}.md", "a feed")
        self.restart().recover()
        self.assertEqual((self.states()[-1], self.room.requests), ("nothing", []))
        self.assertEqual(list((self.state / "work").glob("turn-*")), [])
        self.wake(OTHER)
        self.assertIn(T1, self.room.settled)

    def test_the_final_states_do_nothing(self):
        self.write_journal(*({"id": f"{number:032x}", "state": state, "at": NOW, "triggers": [T3]}
                             for number, state in enumerate(("done", "not_started", "nothing", "abandoned"))))
        self.restart().recover()
        self.assertEqual((self.room.requests, self.proc.recorded), ([], []))

    def test_old_entries_are_dropped_and_a_cut_line_too(self):
        old = {"id": OTHER, "state": "answered", "at": NOW - 90_000, "triggers": [T3], "replies": [],
               "new_state": None, "posted": []}
        self.write_journal(old, {"id": WAKE, "state": "received", "at": NOW})
        with open(self.state / "journal.jsonl", "a", encoding="ascii") as journal:
            journal.write('{"id": "c3')
        self.restart().recover()
        self.assertEqual([(entry["id"], entry["state"]) for entry in self.journal()],
                         [(WAKE, "received"), (WAKE, "nothing")])

    def test_a_bad_line_stops_the_start(self):
        for line in ("{}", "[]", "null", "x", json.dumps({"id": WAKE, "state": "other", "at": 1}),
                     json.dumps({"id": WAKE, "state": "started", "at": 1}),
                     json.dumps({**self.answered(), "replies": "none"}),
                     '{"id": "%s", "state": "received", "at": NaN}' % WAKE):
            with self.subTest(line[:50]):
                path = self.write("journal.jsonl", line + "\n")
                with self.assertRaises(ValueError):
                    Journal(str(path), NOW)
                self.assertEqual(path.read_text(), line + "\n")

    def test_a_failed_write_leaves_no_part_of_a_line(self):
        journal = self.runner.journal
        journal.put({"id": WAKE, "state": "received", "at": NOW})
        before = (self.state / "journal.jsonl").read_bytes()
        with patch.object(runner.os, "fsync", side_effect=OSError("full")), self.assertRaises(OSError):
            journal.put({"id": OTHER, "state": "received", "at": NOW})
        self.assertEqual((self.state / "journal.jsonl").read_bytes(), before)
        self.assertNotIn(OTHER, journal.entries)


class MainTests(RunnerCase):
    def start(self, *parts):
        path = self.write("runner.json", json.dumps(self.raw()))
        with patch.multiple(runner, **dict.fromkeys(("runner_proc", "runner_cli"), SimpleNamespace(
                __name__="parlor_room.room.part", BUILT=not parts))):
            with self.assertRaises(SystemExit) as caught:
                runner.main([str(path)])
        return str(caught.exception.code)

    def test_it_does_not_start_over_a_stub(self):
        self.assertIn("not built yet in this version (unfinished: part, part)", self.start("stub"))

    def test_a_folder_in_use_stops_the_start_with_a_reason(self):
        self.assertIn("does not start: Another runner", self.start())

    def test_it_recovers_and_then_serves(self):
        self.runners.pop().close()
        path = self.write("runner.json", json.dumps(self.raw(access="owner")))
        steps = []
        with patch.multiple(runner, runner_proc=SimpleNamespace(__name__="p", BUILT=True),
                            runner_cli=SimpleNamespace(__name__="c", BUILT=True)), \
                patch.object(Runner, "recover", lambda made: steps.append("recover")), \
                patch.object(Runner, "serve", lambda made: (steps.append("serve"), made.close())), \
                patch("sys.stderr") as errors:
            runner.main([str(path)])
        self.assertEqual(steps, ["recover", "serve"])
        self.assertIn("not checked", "".join(str(call) for call in errors.mock_calls))

    def test_the_seams(self):
        """The runner names no CLI flag and signals no process (design, "The seams between the three files")."""
        source = Path(runner.__file__).read_text(encoding="utf-8")
        imported = {alias.name for node in ast.walk(ast.parse(source))
                    if isinstance(node, (ast.Import, ast.ImportFrom)) for alias in node.names}
        self.assertFalse(imported & {"signal", "subprocess", "store", "terminal_gate", "claude_terminal"})
        self.assertNotIn("os.kill", source)


class FakeCliTests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, str(TESTS / "fake_cli.py"), *args], input="a prompt",
                              capture_output=True, text=True, timeout=20)

    def test_it_prints_its_message_or_fails(self):
        with tempfile.TemporaryDirectory() as folder:
            last = Path(folder) / "call.last"
            done = self.run_cli("--message", "fixed", "--last", str(last), "--sleep", "0.01")
            self.assertEqual((done.returncode, done.stdout, last.read_text()), (0, "fixed\n", "fixed"))
            failed = self.run_cli("--exit", "3")
            self.assertEqual((failed.returncode, failed.stdout), (3, ""))
            self.assertEqual(self.run_cli("--version").stdout, "fake-cli 1.0.0\n")


if __name__ == "__main__":
    unittest.main()
