"""Who may make a sign-in link: real processes, with a stand-in that only has the name of an agent's program."""

import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from parlor_room.access import Access
from parlor_room.first_setup import new_config
from parlor_room.onboard.person import REFUSAL, agent_above


ROOT = Path(__file__).resolve().parents[1]
STAND_IN = '#!/bin/sh\nsh -c "$1"\nexit $?\n'
ORIGIN = "http://parlor.localhost:8447"  # The canonical origin of a new site, and never its loopback address.
ACTIONS = {"key": "reset_access", "enroll-device": "create_enrollment",
           "passkeys on": "passkeys_on", "passkeys off": "passkeys_off"}
UNDER_AGENT = agent_above(os.getppid())


@unittest.skipUnless(os.path.exists("/proc/self/stat"), "requires /proc")
class LinkTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="person-")
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.site = self.home / ".config" / "parlor-room" / "site.json"
        self.access = self.site.parent / "access" / "access.json"
        self.access.parent.mkdir(mode=0o700, parents=True)
        for name in ("claude", "codex", "agy", "helper"):
            (self.home / name).write_text(STAND_IN)
            (self.home / name).chmod(0o700)
        self.env = {**os.environ, "HOME": str(self.home), "PYTHONPATH": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1"}
        self.env.pop("XDG_CONFIG_HOME", None)
        self.env.pop("PARLOR_ROOM_HOME", None)

    def link(self, command, above, terminal, uid):
        """Run the command below `above`. Return its exit code, its output, its errors, and whether the access file
        changed. Before it, one device is signed in and one link waits."""
        config = new_config(self.site, 8447, None)
        self.site.write_text(json.dumps({**config, "enrollment_uid": uid} if uid else config))
        access = Access(self.access)
        access.redeem(access.rotate())
        access.issue()
        before = self.access.read_bytes()
        words = shlex.join([sys.executable, "-m", "parlor_room", *command.split()]) + "; exit $?"
        # The first word is the name that the process shows; the second is the program behind it.
        shown, *script = above
        program = str(self.home / shown) if not script else "/bin/sh"
        arguments = [shown, *(str(self.home / name) for name in script), words]
        main, side = os.openpty()
        try:
            process = subprocess.Popen(arguments, executable=program, env=self.env, cwd=self.home,
                                       stdin=side if "in" in terminal else subprocess.DEVNULL,
                                       stdout=side if "out" in terminal else subprocess.PIPE, stderr=subprocess.PIPE)
            os.close(side)
            out, err = process.communicate(timeout=60)
            out = out or b""
            while True:
                try:
                    part = os.read(main, 4096)
                except OSError:  # The other side is closed and all is read.
                    break
                if not part:
                    break
                out += part
        finally:
            os.close(main)
        return process.returncode, out.decode(), err.decode(), self.access.read_bytes() != before

    def check(self, cases, linked):
        for name, command, above, terminal, uid in cases:
            with self.subTest(name):
                code, out, err, changed = self.link(command, above, terminal, uid)
                record = json.loads(err.splitlines()[0])
                self.assertEqual(record["action"], ACTIONS[command])
                self.assertEqual((record["result"], changed), ("accepted", True) if linked else ("refused", False), err)
                if linked:
                    self.assertEqual(code, 0, err)
                    self.assertTrue(out.startswith(f"{ORIGIN}/#key="))
                else:
                    self.assertEqual((code, out, err.splitlines()[1:]), (1, "", [REFUSAL]))

    def test_no_link_under_an_agent_or_without_a_terminal(self):
        both = ("in", "out")
        self.check([
            ("claude, key", "key", ("claude",), both, None),
            ("claude, enroll-device", "enroll-device", ("claude",), both, None),
            ("codex behind node", "key", ("node", "codex"), both, None),
            ("agy behind a shell", "key", ("sh", "agy"), both, None),
            ("no input", "key", ("helper",), ("out",), None),
            ("no output", "enroll-device", ("helper",), ("in",), None),
            ("claude, passkeys on", "passkeys on", ("claude",), both, None),
            ("codex behind node, passkeys off", "passkeys off", ("node", "codex"), both, None),
            ("no input, passkeys on", "passkeys on", ("helper",), ("out",), None),
            ("no terminal, passkeys off", "passkeys off", ("helper",), (), None),
            # Root has no enrollment account.
            *([(f"enrollment account under claude, {command}", command, ("claude",), both, os.geteuid())
               for command in ("key", "passkeys on", "passkeys off")] if os.geteuid() else []),
        ], linked=False)

    @unittest.skipIf(UNDER_AGENT, "an agent runs these tests, so every link is refused")
    def test_a_link_for_a_person(self):
        self.check([
            ("key", "key", ("helper",), ("in", "out"), None),
            ("enroll-device", "enroll-device", ("helper",), ("in", "out"), None),
            *([("enrollment account, no terminal", "key", ("helper",), (), os.geteuid())] if os.geteuid() else []),
        ], linked=True)


class WalkTests(unittest.TestCase):
    def test_where_the_walk_ends(self):
        def chain(length, last="claude"):
            """Process 100 is the first; the last one of the chain has the name."""
            return {100 + step: (last if step == length - 1 else "sh", 101 + step) for step in range(length)}

        cases = [
            ("the 64th step", chain(64), True),
            ("after the 64th step", chain(65), False),
            ("a parent that cannot be read", {100: ("sh", 101), 102: ("claude", 1)}, False),
            ("a circle", {100: ("sh", 101), 101: ("sh", 100)}, False),
            ("an agent as the first process of a container", {100: ("sh", 1), 1: ("claude", 0)}, True),
            ("a name with a parenthesis", {100: ("a) b (c", 101), 101: ("codex", 1)}, True),
        ]
        for name, processes, expected in cases:
            with self.subTest(name), tempfile.TemporaryDirectory() as proc:
                for pid, (comm, parent) in processes.items():
                    folder = Path(proc, str(pid))
                    folder.mkdir()
                    (folder / "stat").write_text(f"{pid} ({comm}) S {parent} 0 0")
                    (folder / "cmdline").write_bytes(b"")
                self.assertEqual(agent_above(100, proc=proc), expected)


if __name__ == "__main__":
    unittest.main()
