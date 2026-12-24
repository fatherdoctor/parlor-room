"""Which member file the member command takes when nothing names one. The processes are real: those above this test."""

import json
import os
import subprocess
import sys
import unittest

from parlor_room.onboard.member_files import locked, read_stat
from parlor_room.room import cli
from test_room_cli import MemberCase, run


@unittest.skipUnless(os.path.exists("/proc/self/stat") and read_stat(os.getppid()), "requires /proc and a parent there")
class AgentFileTests(MemberCase):
    def agent_file(self, name, process):
        """The member file that `join` makes for an agent with this process."""
        home = ".config/parlor-room/agents"
        path = self.member(f"{home}/{name}/member.json", id=name, owner_process=process)
        for folder in (path.parent.parent, path.parent):
            folder.chmod(0o700)
        return path

    def test_the_file_of_the_agent_that_runs_the_command(self):
        def process(pid, later=0):
            return {"pid": pid, "start_ticks": read_stat(pid)[1] + later}

        beside = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
        self.addCleanup(beside.wait)
        self.addCleanup(beside.stdin.close)
        above, other = process(os.getppid()), process(beside.pid)
        # The number of an agent that ended, which another process has now.
        old = process(os.getppid(), later=1)
        usual = "usual"
        cases = [
            ("one", {"rivet": above, "moss": other}, True, "rivet"),
            ("one, and no usual file", {"rivet": above}, False, "rivet"),
            ("none", {"moss": other}, True, usual),
            ("none, and no usual file", {"moss": other}, False, None),
            ("two", {"rivet": above, "moss": above}, True, None),
            ("an old number", {"rivet": old}, True, usual),
            ("an old number, and no usual file", {"rivet": old}, False, None),
        ]
        for name, agents, has_usual, expected in cases:
            with self.subTest(name):
                paths = [self.agent_file(agent, its) for agent, its in agents.items()]
                if has_usual:
                    paths.append(self.member(".config/parlor-room/member.json", id=usual))
                if expected is None:
                    self.assert_refused(run("read"), "--member FILE")
                    self.assertTrue(self.server.seen.empty())
                else:
                    self.assertEqual(cli.load_member().id, expected)
                    self.assertEqual(run("read")[0], 0)
                    self.request()
                # A file that the command or the variable names comes first.
                self.assertEqual(cli.load_member(str(self.member_file)).id, "planner-b")
                for path in paths:
                    path.unlink()

    def test_a_writer_that_does_not_wait_is_refused_while_the_lock_is_held(self):
        # `join` and `leave` hold the lock while they end or start the helper, so the helper must not wait for it.
        with locked():
            with self.assertRaises(BlockingIOError), locked(wait=False):
                self.fail("two writers hold the lock of the agents' folder")
        with locked(wait=False):
            pass

    def test_a_process_of_another_form_is_refused(self):
        for process in (7, {"pid": 7}, {"pid": True, "start_ticks": 1}, {"pid": 7, "start_ticks": 0}):
            with self.subTest(json.dumps(process)):
                self.assert_refused(self.command("read", file=self.member("bad.json", owner_process=process)),
                                    "owner_process")


if __name__ == "__main__":
    unittest.main()
