import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from parlor_room.room import runner_proc as proc


@unittest.skipUnless(sys.platform == "linux", "Linux process records")
class RunnerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def call(self, mode):
        prompt = self.root / "prompt"
        prompt.write_text("hello")
        return proc.Call((sys.executable, str(Path(__file__).with_name("fake_child.py").resolve()), mode),
                         str(prompt), {"EXTRA": "omit"}, str(self.root))

    def until(self, condition, seconds=3):
        end = time.monotonic() + seconds
        while not condition():
            self.assertLess(time.monotonic(), end)
            time.sleep(.02)

    def test_pending_request_cannot_be_replaced(self):
        request = self.root / "call.json"
        request.write_text("pending")
        with self.assertRaises(FileExistsError):
            proc.start(self.call("report"), self.root, 5)
        self.assertEqual(request.read_text(), "pending")
        self.assertFalse((self.root / "call.pid").exists())

    def test_report(self):
        running = proc.start(self.call("report"), self.root, 5)
        self.assertEqual(proc.wait(running, .02), proc.Ended(7, "exit"))
        names = ["HOME", "LANG", "PATH"]
        if "CODEX_HOME" in os.environ:
            names.append("CODEX_HOME")
        self.assertEqual(json.loads((self.root / "call.out").read_text()), [sorted(names), "hello"])
        self.assertEqual((self.root / "call.err").read_text(), "diagnostic\n")
        self.assertEqual(json.loads((self.root / "call.exit").read_text()), {"code": 7, "reason": "exit"})

    def tree(self, reason):
        running = proc.start(self.call("tree"), self.root, 1 if reason == "timeout" else 15)
        self.until(lambda: (self.root / "leaf").exists())
        ids = [int((self.root / name).read_text()) for name in ("child", "leaf")]
        if reason == "stopped":
            self.assertTrue(proc.stop(running))
        self.assertEqual(proc.wait(running, .02).reason, reason)
        for pid in ids:
            self.assertFalse(Path(f"/proc/{pid}").exists())

    def test_timeout(self):
        self.tree("timeout")

    def test_stop(self):
        self.tree("stopped")

    def test_isolation(self):
        other = self.root / "other"
        other.mkdir()
        first = proc.start(self.call("sleep"), self.root, 8)
        second = proc.start(proc.Call((sys.executable, "-c", "import time; time.sleep(.8)"),
                                      None, {}, str(other)), other, 5)
        path = self.root / "call.pid"
        record = json.loads(path.read_text())
        path.write_text(json.dumps(dict(record, ticks=first.ticks + 1)))
        self.assertFalse(proc.end_recorded(self.root))
        path.write_text(json.dumps(record))
        self.assertTrue(proc.end_recorded(self.root))
        self.assertEqual(proc.wait(first, .02).reason, "stopped")
        self.assertEqual(proc.wait(second, .02), proc.Ended(0, "exit"))

    def test_parent_gone(self):
        script = f"from parlor_room.room.runner_proc import Call,start; start({self.call('sleep')!r}, {str(self.root)!r}, 10)"
        subprocess.run([sys.executable, "-c", script], check=True)
        self.until(lambda: (self.root / "call.exit").exists(), 2)
        self.assertEqual(json.loads((self.root / "call.exit").read_text())["reason"], "stopped")

    def test_lost(self):
        running = proc.start(proc.Call((sys.executable, "-c", "import time; time.sleep(.2)"), None, {}, str(self.root)), self.root, 5)
        os.kill(running.pid, 9)
        self.assertEqual(proc.wait(running, .02), proc.Ended(None, "lost"))

    def test_missing(self):
        with self.assertRaises(OSError):
            proc.start(proc.Call(("missing-invented-cli",), None, {}, str(self.root)), self.root, 5)
