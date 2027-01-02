"""Settings repairs with a real registration, synthetic terminals and a test authenticator."""

import json
import os
import socket
import subprocess
import sys
import threading
import time
import unittest
import uuid
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import test_touch_acts
from parlor_room import registry
from parlor_room.link_health import Seen
from parlor_room.onboard import find, join, member_files, powers, repair, start_agent, units
from parlor_room.room.wake_first import FirstNote
from parlor_room.transcript import process_start
from passkey_site import PasskeySite
from test_registry import Room


POWERS = "/api/agents/powers"
SCOPE = ["systemd-run", "--user", "--scope", "--quiet", "--collect"]


@unittest.skipUnless(os.path.isdir("/proc") and os.geteuid(), "requires an unprivileged Linux account")
class RepairTests(PasskeySite):
    send = test_touch_acts.TouchActTests.send

    def config(self, folder):
        self.room = Room(send=True)
        self.addCleanup(self.room.temp.cleanup)
        return {**super().config(folder), "schema": 1, "registrations": [self.room.grant]}

    def setUp(self):
        super().setUp()
        self.who = list(self.turn_on())
        self.enterContext(patch.dict(os.environ, PARLOR_ROOM_HOME=str(self.room.outside)))
        self.enterContext(patch.object(registry, "SCAN_SECONDS", 0))
        self.kind = self.enterContext(patch.object(units, "kind", return_value=units.NO_MANAGER))
        self.enterContext(patch.object(join, "end_helper"))
        self.helper = self.enterContext(patch.object(join.Join, "start"))
        self.enterContext(patch.object(join.Join, "terminal", lambda task: {
            "provider": join.PROVIDERS[task.agent.program], "transcript": task.agent.conversation,
            "owner_process": member_files.process_of(task.agent)}))
        self.enterContext(patch.object(start_agent, "executable", return_value="claude"))
        self.enterContext(patch.object(start_agent, "START_SECONDS", 0))
        self.enterContext(patch.object(start_agent, "is_alive", return_value=True))
        self.start = self.enterContext(patch.object(start_agent, "open_pane"))
        self.found = []
        self.enterContext(patch.object(find, "agents", side_effect=lambda: self.found.copy()))

    def register(self, program="claude"):
        work = self.room.outside / "rivet"
        work.mkdir()
        self.identifier = str(uuid.uuid4())
        transcript = self.room.root / (self.identifier + ".jsonl")
        if program == "agy":
            transcript = self.room.root / self.identifier / "transcript.jsonl"
            transcript.parent.mkdir()
        transcript.touch()
        pid = os.getpid()
        self.agent = find.Agent(program, pid, process_start(pid), str(work), "Rivet", str(transcript),
                                None, None, "%1", str(work / "tmux"), True)
        place = join.Place(self.room.folder, self.settings.site.agent_socket, os.geteuid(), self.settings.registry.grants[0])
        task = join.Join(self.agent, [self.agent], place)
        self.record = task.run()
        self.name = self.record.id
        self.path = self.record.link
        self.before = self.path.read_bytes()
        for path in task.sockets.values():
            gate = socket.socket(socket.AF_UNIX)
            self.addCleanup(gate.close)
            gate.bind(path)
        self.settings.health.seen[self.name] = Seen("no_helper", None, 0, 0)
        self.helper.reset_mock()

    def allow(self):
        body = {"agent": self.name, "handle": "rivet", "wake": True, "write": False}
        self.assertEqual(self.send("/api/agents/allow", body, self.who)[1], 200)

    def row(self):
        status, data, *_ = self.call("/api/agents", method="GET", cookie=self.who[1])
        self.assertEqual(status, 200)
        return data["agents"][0]

    def post(self, action, **fields):
        return self.send(POWERS, {"agent": self.name, "repair": action, **fields}, self.who)[1:]

    def finish(self, expected):
        until = time.monotonic() + 4
        while (row := self.row()).get("repair_status") == "running":
            self.assertLess(time.monotonic(), until)
            time.sleep(.01)
        self.assertEqual(row.get("repair_status"), expected, row)
        self.assertEqual((row["write"], row["wake"]), (False, True))

    def test_permission_guide_is_only_for_another_account_asking(self):
        self.register()
        self.assertFalse(self.row().get("permission_guide"))
        with patch.object(powers, "own_account", return_value=os.geteuid() + 1):
            for program, shown in (("agy", True), ("gemini", False), ("claude", True)):
                data = json.loads(self.before)
                data["asks"]["program"] = program
                data["provider"] = join.PROVIDERS[program]
                self.path.write_text(json.dumps(data))
                self.assertEqual(bool(self.row().get("permission_guide")), shown)
            self.allow()
            self.assertFalse(self.row().get("permission_guide"))

    def test_owner_and_identity(self):
        self.register()
        self.assertEqual(self.post("open")[0], 409)
        self.allow()
        _, operator = self.add_person("moss", "operator", 2)
        for action in ("connect", "open", "pick"):
            body = {"agent": self.name, "repair": action}
            self.assertEqual(self.call(POWERS, body, cookie=operator)[0], 403)
            self.assertTrue(self.send(POWERS, body, self.who, touched=False)[0])
        self.assertEqual(self.post("open", wake=True)[0], 422)
        with patch.object(powers, "own_account", return_value=os.geteuid() + 1):
            self.assertEqual(self.post("open")[1]["error"], "not_here")
        for file, field, value in (("agent.json", "folder", str(self.room.root)),
                                   ("session.json", "transcript", str(self.room.transcript))):
            before = self.record.read(file)
            member_files.put(self.record.path(file), {**before, field: value})
            self.assertFalse(self.row()["can_repair"])
            self.assertEqual(self.post("open")[0], 409)
            member_files.put(self.record.path(file), before)
        data = json.loads(self.before)
        field = "token_sha256"
        data[field] = "a" * 64
        self.path.write_text(json.dumps(data))
        self.assertEqual(self.post("open")[0], 409)
        self.path.write_bytes(self.before)
        self.record.path("token").write_text("x" * 40)
        self.assertEqual(self.post("open")[0], 409)
        self.assertEqual(self.path.read_bytes(), self.before)
        self.start.assert_not_called()
        self.helper.assert_not_called()

    def test_open(self):
        self.register()
        self.allow()
        self.assertEqual(self.row()["repair"], "open")
        self.kind.return_value = units.USER
        self.start.side_effect = OSError()
        self.assertEqual(self.post("open")[0], 200)
        self.finish("refused")
        self.assertEqual(self.path.read_bytes(), self.before)
        self.assertEqual(list(self.start.call_args.args[-1]), SCOPE)
        self.assertEqual(self.start.call_count, 1)
        self.kind.return_value = units.NO_MANAGER
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        self.addCleanup(other.wait)
        self.addCleanup(other.terminate)
        self.agent = replace(self.agent, pid=other.pid, start_ticks=process_start(other.pid))
        self.start.side_effect = self.opened
        self.assertEqual(self.post("open")[0], 200)
        self.finish("done")
        self.start.assert_called_with("claude", self.agent.folder, ["--resume", self.identifier], ())
        expected = {**json.loads(self.before), "owner_process": member_files.process_of(self.agent)}
        self.assertEqual(expected, json.loads(self.path.read_bytes()))
        self.assertEqual(self.post("open")[0], 200)
        self.finish("refused")
        self.assertEqual(self.start.call_count, 2)

    def opened(self, *args):
        self.found.append(self.agent)
        return start_agent.Pane(self.agent.pane, self.agent.tmux_socket)

    def test_agy(self):
        self.register("agy")
        self.allow()
        self.start.side_effect = self.opened
        self.assertEqual(self.post("open")[0], 200)
        self.finish("done")
        self.start.assert_called_once_with("agy", self.agent.folder, ["--conversation", self.identifier], ())

    def test_agy_is_known_by_the_conversation_in_its_arguments(self):
        self.register("agy")
        self.allow()
        option, other = "--conversation", str(uuid.uuid4())
        again = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(again.wait)
        self.addCleanup(again.kill)
        ticks = process_start(again.pid)
        # Another process than the one of the link, and no record of its conversation.
        self.found = [replace(self.agent, pid=again.pid, start_ticks=ticks, conversation=None)]
        for argv, known in (((option, self.identifier), True), ((option, self.identifier, "--model", "high"), True),
                            (("-r", self.identifier, "--model", "high"), True),
                            (("--model", "high", option, self.identifier, "--sandbox"), True),
                            ((option, other, "--model", "high"), False), (("--model", "high"), False),
                            ((option, other, option, self.identifier), False),
                            ((option, self.identifier, "--resume", other), False),
                            ((option, self.identifier, f"--resume={other}"), False), ((self.identifier, option), False)):
            with self.subTest(argv=argv):
                process = replace(find.read_process(Path("/proc") / str(again.pid), again.pid), argv=("agy", *argv))
                with patch.object(find, "read_process", return_value=process):
                    row = self.row()
                self.assertEqual((row.get("can_repair"), row.get("repair")), (True, "connect") if known else (False, None))

    def test_a_repair_proves_no_transcript_that_was_not_proven(self):
        self.register()
        self.allow()
        transcript, session = Path(self.agent.conversation), self.record.path("session.json")
        transcript.write_text(json.dumps({"sessionId": self.identifier, "timestamp": "2020-01-01T00:00:00.000Z"}) + "\n")
        again = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(again.wait)
        self.addCleanup(again.kill)
        agents = [self.agent, replace(self.agent, pid=again.pid, start_ticks=process_start(again.pid))]

        def note():
            return FirstNote(session, self.record.path("wake.stamp"), transcript)

        def proven():
            with transcript.open("rb") as source:
                info = os.fstat(source.fileno())
                return note().pin(source.fileno(), (info.st_dev, info.st_ino), self.identifier) is not None

        # The time of the registration, its note, and whether the file counts: before the repair and after it.
        for saved, state, proof, known in ((time.time(), None, {}, True), (1, None, {}, False),
                                           (time.time(), "open", {}, False),
                                           (time.time(), "proven", {"file": [1, 1]}, False)):
            for error, end in ((join.Stop("no helper"), "refused"), (None, "done")):
                with self.subTest(saved=saved, state=state, end=end):
                    os.utime(session, (saved, saved))
                    Path(note().path).unlink(missing_ok=True)
                    if state:
                        note().write(state, **proof)
                    self.assertEqual(proven(), known)
                    process, file = json.loads(self.path.read_bytes())["owner_process"], session.stat().st_ino
                    self.found = [agent for agent in agents if member_files.process_of(agent) != process]
                    self.helper.side_effect = error
                    self.assertEqual(self.post("connect")[0], 200)
                    self.finish(end)
                    self.assertNotEqual((session.stat().st_ino, session.stat().st_mtime), (file, saved))
                    self.assertEqual(proven(), known)

    def test_transcript_appearing_during_repair_stays_unproven(self):
        self.register()
        self.allow()
        transcript = Path(self.agent.conversation)
        transcript.unlink()
        session = self.record.path("session.json")
        os.utime(session, (1, 1))
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        self.found = [replace(self.agent, pid=other.pid, start_ticks=process_start(other.pid))]
        put_session = repair.put_session

        def appears(link, value, proof):
            transcript.write_text(json.dumps({"sessionId": self.identifier, "timestamp": "2020-01-01T00:00:00Z"}) + "\n")
            put_session(link, value, proof)

        with patch.object(repair, "put_session", side_effect=appears):
            self.assertEqual(self.post("connect")[0], 200)
            self.finish("done")
        note = FirstNote(session, self.record.path("wake.stamp"), transcript)
        with transcript.open("rb") as source:
            info = os.fstat(source.fileno())
            self.assertIsNone(note.pin(source.fileno(), (info.st_dev, info.st_ino), self.identifier))

    def test_choice_is_bound_to_live_process(self):
        self.register()
        self.allow()
        self.found = [replace(self.agent, pid=self.agent.pid + 1, pane="%2"), self.agent]
        choices = self.row()["choices"]
        self.assertEqual(len(choices), 2)
        self.assertTrue(all(item["folder"] and item["started"] for item in choices))
        value = choices[1]["pick"]
        self.found[1] = replace(self.agent, start_ticks=self.agent.start_ticks + 1)
        self.assertEqual(self.post("pick", pick=value)[0], 200)
        self.finish("refused")
        self.helper.assert_not_called()
        self.found[1] = self.agent
        self.assertEqual(self.post("pick", pick=value)[0], 409)
        self.assertEqual(self.post("pick", pick=self.row()["choices"][1]["pick"])[0], 200)
        self.finish("done")
        self.helper.assert_called_once()
        self.start.assert_not_called()

    def test_removal_before_launch(self):
        self.register()
        self.allow()
        waiting, resume = threading.Event(), threading.Event()

        def manager(name):
            waiting.set()
            resume.wait(5)
            return units.USER

        self.kind.side_effect = manager
        try:
            self.assertEqual(self.post("open")[0], 200)
            self.assertTrue(waiting.wait(3))
            self.assertEqual(self.send("/api/agents/take-back", {"agent": self.name}, self.who)[1], 200)
        finally:
            resume.set()
        with member_files.locked():
            self.start.assert_not_called()
        self.assertEqual(self.row()["state"], "taken_back")

    def test_removal_during_join(self):
        self.register()
        self.allow()
        self.found = [self.agent]
        self.assertEqual(self.row()["repair"], "connect")
        waiting, resume = threading.Event(), threading.Event()
        self.helper.side_effect = lambda: (waiting.set(), resume.wait(5))
        try:
            self.assertEqual(self.post("connect")[0], 200)
            self.assertTrue(waiting.wait(3))
            self.assertEqual(self.post("connect")[0], 409)
            file = self.path.stat().st_ino
            self.assertEqual(self.send("/api/agents/take-back", {"agent": self.name}, self.who)[1], 200)
        finally:
            resume.set()
        with member_files.locked():
            self.assertEqual(self.path.read_bytes(), self.before)
            self.assertEqual(self.path.stat().st_ino, file)  # A commit here would write the same bytes in a new file.
        self.assertEqual(self.row()["state"], "taken_back")

    def test_another_touch_keeps_the_repair_and_its_end_is_shown(self):
        self.register()
        self.allow()
        self.found = [self.agent]
        waiting, resume = threading.Event(), threading.Event()
        self.helper.side_effect = lambda: (waiting.set(), resume.wait(5))
        try:
            self.assertEqual(self.post("connect")[0], 200)
            self.assertTrue(waiting.wait(3))
            cookie = self.who[1]
            self.assertEqual(self.post("connect")[0], 409)
            self.assertNotEqual(self.who[1], cookie)  # The touch of the second act renewed the session.
        finally:
            resume.set()
        self.finish("done")
        # The last health look is from before the repair, so its word offers nothing.
        row = self.row()
        self.assertEqual((row["can_repair"], row.get("fault")), (False, None))
        # A look after the repair counts again.
        self.settings.health.seen[self.name] = Seen("no_helper", None, 0, 0)
        self.assertEqual(self.row()["repair"], "connect")

    def test_a_session_that_ended_stops_the_repair(self):
        self.register()
        self.allow()
        self.found = [self.agent]
        waiting, resume = threading.Event(), threading.Event()
        self.helper.side_effect = lambda: (waiting.set(), resume.wait(5))
        try:
            self.assertEqual(self.post("connect")[0], 200)
            self.assertTrue(waiting.wait(3))
            file = self.path.stat().st_ino
            self.access.change(lambda record: record["devices"].clear())
        finally:
            resume.set()
        with member_files.locked():
            # A commit puts a new file in the place of the link, also with the same bytes.
            self.assertEqual(self.path.stat().st_ino, file)


class ScopeTests(unittest.TestCase):
    def test_terminal_and_scope_commands(self):
        for prefix in ([], SCOPE):
            with self.subTest(prefix=prefix), patch.object(start_agent, "inside", return_value=None), \
                    patch.object(start_agent, "executable", return_value="codex"), \
                    patch.object(join, "listens", side_effect=[False, True]), \
                    patch.object(start_agent.attend, "wait_end", return_value=True), \
                    patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "%1 socket", "")) as run:
                args = [prefix] if prefix else []
                start_agent.start_app_server(*args)
                start_agent.open_pane("codex", str(Path.cwd()), [], *args)
                server, pane = [call.args[0] for call in run.call_args_list]
                self.assertEqual(server, [*prefix, "codex", "app-server", "daemon", "start"])
                self.assertEqual(pane[:len(prefix)], prefix)
                self.assertEqual(Path(pane[len(prefix)]).name, "tmux")
