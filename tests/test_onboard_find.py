"""The search for the agents, over an invented /proc and home folder. No test looks at a real agent."""

import json
import os
import shutil
import socketserver
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room.onboard import find
from test_serve_codex import AppConnection


TTY = 34816


class House:
    """An invented /proc, home folder and folders of work."""

    def __init__(self, test):
        folder = tempfile.TemporaryDirectory(prefix="find-")
        test.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.proc, self.home = self.root / "proc", self.root / "home"
        self.proc.mkdir()
        self.home.mkdir()

    def work(self, name):
        folder = self.root / "work" / name
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def process(self, pid, *argv, parent=1, folder="rivet", ticks=None, uid=None, tty=TTY, environ=None):
        entry = self.proc / str(pid)
        entry.mkdir()
        ticks, uid = ticks or pid * 10, os.geteuid() if uid is None else uid
        comm = Path(argv[0]).name
        (entry / "stat").write_text(f"{pid} ({comm}) S {parent} {pid} {pid} {tty} {pid} "
                                    f"0 0 0 0 0 0 0 0 0 20 0 1 0 {ticks} 0 0\n")
        (entry / "status").write_text(f"Name:\t{comm}\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n")
        (entry / "comm").write_text(comm + "\n")
        (entry / "cmdline").write_text("".join(f"{part}\0" for part in argv))
        (entry / "environ").write_text("".join(f"{key}={value}\0" for key, value in (environ or {}).items()))
        (entry / "cwd").symlink_to(self.work(folder))

    def record(self, pid, content):
        path = self.home / ".claude" / "sessions" / f"{pid}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content if isinstance(content, str) else json.dumps(content))

    def transcript(self, session, project="some-project"):
        path = self.home / ".claude" / "projects" / project / f"{session}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}\n")
        return str(path)

    def agents(self, tmux=()):
        return find.agents(self.proc, self.home, tmux)


class AppServer(socketserver.ThreadingUnixStreamServer):
    """The stand-in for the Codex app-server. It knows only the calls that a look may make."""

    daemon_threads = True

    def __init__(self, path, threads):
        self.threads, self.problems, self.asked = threads, [], set()
        path.parent.mkdir(parents=True)
        super().__init__(str(path), AppConnection)
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    def result(self, method, params):
        self.asked.add(method)
        if method == "initialize":
            return {}
        if method == "thread/loaded/list":
            return {"data": list(self.threads)}
        if method == "thread/read":
            return {"thread": {"id": params["threadId"], **self.threads[params["threadId"]]}}
        return None


class FindTests(unittest.TestCase):
    def setUp(self):
        self.house = House(self)

    def test_each_program_and_what_is_no_agent(self):
        house = self.house
        house.process(10, "bash")
        house.process(20, "claude", parent=10, folder="rivet")
        house.process(21, "bash", parent=20)
        house.process(22, "codex", parent=21, folder="juniper")  # An agent below an agent.
        house.process(30, "node", "/opt/bin/codex", folder="moss")  # npm's script, then the program.
        house.process(31, "/opt/vendor/codex", parent=30, folder="moss")
        house.process(40, "agy", folder="kite")
        house.process(50, "gemini", folder="scout")
        house.process(60, "claude", folder="pebble", uid=os.geteuid() + 1)  # Another account.
        house.process(70, "codex", "app-server", "--listen", "unix://", folder="pebble")
        house.process(71, "claude", parent=70, folder="pebble")
        (house.proc / "80").mkdir()  # A process that ended during the look.
        self.assertEqual([(agent.program, agent.pid, agent.start_ticks, agent.name) for agent in house.agents()],
                         [("claude", 20, 200, "Rivet"), ("codex", 31, 310, "Moss"), ("agy", 40, 400, "Kite"),
                          ("gemini", 50, 500, "Scout")])
        self.assertEqual({agent.folder for agent in house.agents()},
                         {str(house.work(name)) for name in ("rivet", "moss", "kite", "scout")})

    def test_the_record_of_claude_code(self):
        good = {"pid": 20, "procStart": "200", "sessionId": "known", "cwd": "/work/rivet"}
        transcript = self.house.transcript("known")
        later = str(self.house.home / ".claude/projects/-work-rivet/new.jsonl")
        self.house.process(20, "claude")
        cases = [
            ("no file", None, None),
            ("good", good, transcript),
            ("ticks as a number", {**good, "procStart": 200}, transcript),
            ("no transcript yet", {**good, "sessionId": "new"}, later),
            ("wrong start time", {**good, "procStart": "199"}, None),
            ("no start time", {"pid": 20, "sessionId": "known"}, None),
            ("a path as the ID", {**good, "sessionId": "../known"}, None),
            ("another form", [good], None),
            ("damaged", '{"pid": 20, "procSt', None),
            ("nested too deeply", "[" * 200_000, None),
        ]
        for name, record, expected in cases:
            with self.subTest(name):
                if record is not None:
                    self.house.record(20, record)
                agent, = self.house.agents()
                self.assertEqual(agent.conversation, expected)
                self.assertEqual(agent.reason is None, expected is not None)

    def test_what_the_record_of_a_process_says_of_a_registered_transcript(self):
        house = self.house
        transcript = house.transcript("known")
        elsewhere = house.root / "elsewhere"
        moved = elsewhere / "projects" / "some-project" / "known.jsonl"
        for folder in (moved.parent, elsewhere / "sessions"):
            folder.mkdir(parents=True)
        moved.write_text("{}\n")

        def record(pid, session, ticks=None):
            return {"pid": pid, "procStart": str(ticks or pid * 10), "sessionId": session}

        for pid in (20, 30, 40, 50):
            house.process(pid, "claude")
        house.record(20, record(20, "known"))
        house.record(30, record(30, "other"))
        house.record(50, record(50, "known", ticks=499))
        # Its own environment names the folder of its files. The usual folder holds a record of its number too.
        house.process(60, "claude", environ={"CLAUDE_CONFIG_DIR": str(elsewhere)})
        house.record(60, record(60, "other"))
        (elsewhere / "sessions" / "60.json").write_text(json.dumps(record(60, "known")))
        cases = [
            ("the same session", 20, transcript, True),
            ("another session", 30, transcript, False),
            ("no record", 40, transcript, None),
            ("the record of an earlier process", 50, transcript, None),
            ("the folder of its own environment", 60, str(moved), True),
            ("the same ID in another folder", 60, transcript, False),
        ]
        for name, pid, path, expected in cases:
            with self.subTest(name):
                self.assertIs(find.same_conversation(house.proc, pid, pid * 10, path, house.home), expected)

    def test_two_in_one_folder(self):
        for pid in (20, 30):
            self.house.process(pid, "claude")
            self.house.record(pid, {"procStart": str(pid * 10), "sessionId": f"session-{pid}"})
        first, second = self.house.agents()
        self.assertEqual((first.name, second.name), ("Rivet", "Rivet 2"))
        self.assertIn("session-20", first.conversation)
        self.assertIn("session-30", second.conversation)

    def test_the_command_on_the_path_of_the_process(self):
        tools = self.house.work("tools")
        (tools / "parlor-room").write_text("")
        (tools / "parlor-room").chmod(0o700)
        self.house.process(20, "claude", environ={"PATH": f"/nowhere:{tools}"})
        self.house.process(30, "claude", environ={"PATH": "/nowhere"})
        self.house.process(40, "claude")
        (self.house.proc / "40" / "environ").unlink()
        self.assertEqual([agent.has_command for agent in self.house.agents()], [True, False, None])

    def test_the_threads_of_codex(self):
        house = self.house
        for pid, folder in ((20, "rivet"), (30, "moss"), (40, "kite"), (50, "kite"), (60, "scout")):
            house.process(pid, "codex", folder=folder)
        self.assertEqual({agent.conversation for agent in house.agents()}, {None})  # No app-server at all.
        path = house.home / ".codex" / find.APP_SOCKET
        server = AppServer(path, {
            "thread-rivet": {"cwd": str(house.work("rivet")), "source": "cli"},
            "thread-below": {"cwd": str(house.work("rivet")), "source": {"subAgent": "review"}},
            "thread-kite": {"cwd": str(house.work("kite"))},
            "thread-scout-1": {"cwd": str(house.work("scout"))},
            "thread-scout-2": {"cwd": str(house.work("scout"))},
            "thread-odd": {"cwd": 7}})
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        found = house.agents()
        self.assertEqual([agent.conversation for agent in found], ["thread-rivet", None, None, None, None])
        self.assertEqual(found[0].app_socket, str(path))
        self.assertTrue(all(agent.reason for agent in found[1:]))
        self.assertEqual(server.asked, {"initialize", "thread/loaded/list", "thread/read"})
        self.assertEqual(server.problems, [])

    @unittest.skipUnless(shutil.which("tmux"), "requires tmux")
    def test_the_pane_of_an_agent(self):
        path = self.house.root / "tmux"

        def tmux(*args):
            # As the other tmux tests of this repository, the server gets a shell that is there. A pane whose shell is
            # missing ends at once, its session ends, and the server ends with the last pane of it.
            return subprocess.run(["tmux", "-S", str(path), "-f", "/dev/null", *args], capture_output=True, text=True,
                                  timeout=5, check=True, env={**os.environ, "SHELL": "/bin/sh"}).stdout.strip()

        tmux("new-session", "-d", "-s", "rivet", "sleep 60")
        self.addCleanup(tmux, "kill-server")
        pane, holder = tmux("list-panes", "-a", "-F", "#{pane_id} #{pane_pid}").split()
        base = int(holder)
        self.house.process(base, "bash")
        self.house.process(base + 1, "claude", parent=base, folder="rivet")
        self.house.process(base + 2, "claude", folder="moss")  # A plain terminal.
        self.house.process(base + 3, "claude", parent=base, folder="kite", tty=TTY + 1)  # A window from the pane.
        found = self.house.agents([path, self.house.root / "no-server"])
        self.assertEqual([(agent.pane, agent.tmux_socket) for agent in found],
                         [(pane, str(path)), (None, None), (None, None)])

    def test_the_file_that_grows(self):
        folder = self.house.work("rivet")
        paths = [folder / name for name in ("one", "two", "new")]
        for path in paths[:2]:
            path.write_text("old\n")

        def grown(*names):
            def write(_seconds):
                for name in names:
                    with open(folder / name, "a", encoding="utf-8") as target:
                        target.write("more\n")
            with patch.object(find.time, "sleep", write):
                return find.grows(paths, 1)

        for names, expected in (((), None), (("two",), "two"), (("new",), "new"), (("one", "two"), None)):
            with self.subTest(names):
                self.assertEqual(grown(*names), str(folder / expected) if expected else None)

    def test_the_file_that_holds_the_word(self):
        folder = self.house.work("rivet")
        one, two, three = (folder / name for name in ("one", "two", "three"))
        one.write_text('{"content": "alpha"}\n')
        two.write_text('{"content": "beta"}\n')
        three.write_text('{"content": "alpha", "next": "alpha"}\n')
        gone = folder / "gone"  # It cannot be read, so it holds no word.
        cases = [
            ("one file holds the word", [one, two, three, gone], "beta", two),
            ("the same file listed twice", [one, two, two, three, gone], "beta", two),
            ("two files hold the word", [one, two, three, gone], "alpha", None),
            ("no file holds the word", [one, two, three, gone], "gamma", None),
            ("no word", [one, two, three, gone], "", None),
            # No word is no evidence, also with one candidate: an empty word stands in every file.
            ("one file and no word", [one], "", None),
        ]
        for name, paths, word, expected in cases:
            with self.subTest(name):
                self.assertEqual(find.said(paths, word), expected)


if __name__ == "__main__":
    unittest.main()
