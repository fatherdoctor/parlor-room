"""The screen check: the recorded screens against the present classifier, and the real command with a small program in
the place of the CLI. The screens are those of `docs/screen-check.md`, drawn with invented text."""

import contextlib
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room.codex_adapter import WEBSOCKET_GUID
from probes import screen_check


ROOT = Path(__file__).resolve().parent.parent
ADDRESS = "@".join(("moss", "pebble.example"))

# A stand-in for `agy`: its plan file lies beside it. It draws the screens in a raw terminal and reads the keys.
FAKE_AGY = r'''
import json, os, re, select, sys, time, tty

HERE = os.path.dirname(os.path.realpath(__file__))
with open(HERE + "/plan.json", encoding="utf-8") as source:
    PLAN = json.load(source)
if sys.argv[1:] == ["--version"]:
    print(PLAN["version"])
    sys.exit()
if PLAN["mode"] == "does not start":
    sys.exit(1)
with open(HERE + "/started", "w") as out:
    out.write("yes")

WIDTH = 120
RULE = "─" * WIDTH
BUSY = "⣷  Running command... 5s"


def foot(text=""):
    return text + "auto · Gemini Neon · high".rjust(WIDTH - len(text))


def screen():
    """The rows and the cursor of the present state."""
    end = WIDTH - 1
    if state == "trust":
        return ["Do you trust the contents of this project?", "", PLAN["choice"], "  No, exit", "",
                "  ↑/↓ Navigate · enter Confirm", foot()], end, 6
    if state == "menu":
        rows = ["Switch Model", "  Search:", "> Gemini Neon", "  Gemini Carbon",
                "Keyboard: ↑/↓ Navigate  enter Select  esc Go Back"]
        if PLAN["mode"] == "menu with a prompt":
            return rows + [RULE, ">", RULE, foot()], 2, 6
        return rows + [foot()], end, 5
    if state == "asks":
        return ["Run this command?", "> Yes", "  No", foot()], end, 3
    if state == "working":
        return [BUSY, "└ Tip: Start your message with ! to run a shell command.", RULE, ">", RULE,
                foot("esc to cancel")], 2, 3
    above = [BUSY] if PLAN["mode"] == "idle with a spinner" else []
    return (above + [RULE, "> " + draft, RULE, foot("esc to cancel" if draft else "? for shortcuts")],
            2 + len(draft), len(above) + 1)


def draw():
    rows, x, y = screen()
    title = [] if state == "trust" else [
        "Antigravity CLI %s %s %s" % (PLAN["version"], PLAN["address"], os.getcwd()), "An invented plan row", ""]
    text = "\x1b[?2004h\x1b[2J"
    for number, row in enumerate(title + rows, 1):
        text += "\x1b[%d;1H%s" % (number, row)
    os.write(1, (text + "\x1b[%d;%dH" % (len(title) + y + 1, x + 1)).encode())


state, draft, after, until = "trust", "", "", 0
tty.setraw(0)
while True:
    draw()
    left = max(0, until - time.monotonic()) if state == "working" else None
    if not select.select([0], [], [], left)[0]:
        state = after
        continue
    data = os.read(0, 4096).decode("utf-8", "replace")
    if not data:
        break
    for char in re.sub(r"\x1b\[20[01]~", "", data):
        if char == "\r" and state == "trust":
            state = "idle"
        elif char == "\r" and state == "idle":
            line, draft = draft, ""
            if line == "/model":
                if PLAN["mode"] == "ends at the menu":
                    sys.exit(1)
                state = "menu"
            elif line:
                state, until = "working", time.monotonic() + 1.5
                after = "idle" if line.startswith("!") else "asks"
        elif char == "\x15":
            draft = ""
        elif char == "\x1b" and state in ("menu", "asks"):
            state = "idle"
        elif char.isprintable() and state == "idle":
            draft += char
'''

# A stand-in for `codex app-server`: one WebSocket on the socket that the command names.
FAKE_CODEX = r'''
import base64, hashlib, json, os, socket, struct, sys

HERE = os.path.dirname(os.path.realpath(__file__))
with open(HERE + "/plan.json", encoding="utf-8") as source:
    PLAN = json.load(source)
if sys.argv[1:] == ["--version"]:
    print("codex-cli " + PLAN["version"])
    sys.exit()
if PLAN["mode"] == "does not start" or os.listdir(os.environ["CODEX_HOME"]):
    sys.exit(1)

listener = socket.socket(socket.AF_UNIX)
listener.bind(sys.argv[-1].removeprefix("unix://"))
listener.listen()
stream = listener.accept()[0].makefile("rwb")
head = {}
while (row := stream.readline().strip()) or not head:
    name, _, value = row.partition(b":")
    head[name.lower()] = value.strip()
proof = base64.b64encode(hashlib.sha1(head[b"sec-websocket-key"] + PLAN["guid"].encode()).digest())
stream.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
             b"Sec-WebSocket-Accept: " + proof + b"\r\n\r\n")
stream.flush()

ANSWERS = {
    "initialize": {"result": {}},
    "thread/start": {"result": {"thread": {"id": "pebble"}}},
    "thread/read": {"result": {"thread": {"id": "pebble", "status": {"type": "idle"}}}},
    "thread/queue/list": {"result": {"data": []}},
    "turn/steer": {"error": {"code": -32600, "message": PLAN["steer"]}},
}
while len(start := stream.read(2)) == 2:
    size = start[1] & 127
    if size == 126:
        size = struct.unpack("!H", stream.read(2))[0]
    mask = stream.read(4)
    message = json.loads(bytes(byte ^ mask[at % 4] for at, byte in enumerate(stream.read(size))))
    if "id" in message:
        answer = json.dumps({"id": message["id"], **ANSWERS[message["method"]]}).encode()
        stream.write(bytes((0x81, len(answer))) + answer)
        stream.flush()
'''


def processes_with(text):
    """The command lines of this computer that hold a text."""
    found = []
    for entry in Path("/proc").glob("[0-9]*/cmdline"):
        with contextlib.suppress(OSError):
            line = entry.read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
            if text in line:
                found.append(line)
    return found


class RecordedScreens(unittest.TestCase):
    def check(self, path):
        data = json.loads(path.read_text(encoding="utf-8"))
        for step, saved in data["steps"].items():
            if "rows" not in saved:
                continue  # Codex has no screen.
            with self.subTest(file=path.name, step=step):
                look = screen_check.read(saved["rows"], *saved["cursor"])
                self.assertEqual((look.word, look.empty), (saved["word"], saved["empty"]))
                word, empty = screen_check.PROMISES[step]
                self.assertIn(word, (None, look.word))
                self.assertIn(empty, (None, look.empty))

    def test_each_known_version_still_reads_as_recorded(self):
        # `NAME-VERSION-menus.json` is a list of permission menus and no recording: tests/test_gemini_menu.py reads it.
        files = sorted(path for path in screen_check.SCREENS.glob("*.json") if not path.stem.endswith("-menus"))
        self.assertTrue(files)
        for path in files:
            self.check(path)


class CommandCase(unittest.TestCase):
    def setUp(self):
        place = tempfile.TemporaryDirectory()
        self.addCleanup(place.cleanup)
        self.root = Path(os.path.realpath(place.name))
        self.bin, self.temporary = self.root / "bin", self.root / "tmp"
        self.bin.mkdir()
        self.temporary.mkdir()
        self.environment = {**os.environ, "PATH": f"{self.bin}{os.pathsep}{os.environ.get('PATH', os.defpath)}",
                            "TMPDIR": str(self.temporary), "HOME": str(self.root)}

    def install(self, name, program, **plan):
        target = self.bin / name
        target.write_text(f"#!{os.path.realpath(sys.executable)}\n{program}", encoding="utf-8")
        target.chmod(0o755)
        (self.bin / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
        (self.bin / "started").unlink(missing_ok=True)

    def install_agy(self, mode="", version="1.5.30", choice="> Yes, I trust this folder"):
        self.install("agy", FAKE_AGY, mode=mode, version=version, choice=choice, address=ADDRESS)

    def command(self, *args):
        return [sys.executable, "-B", "-m", "probes.screen_check", *args]

    def run_check(self, *args):
        done = subprocess.run(self.command(*args), cwd=ROOT, env=self.environment, capture_output=True, text=True,
                              timeout=90)
        self.assert_nothing_stays()
        return done.returncode, done.stdout, done.stderr

    def assert_nothing_stays(self):
        self.assertEqual(list(self.temporary.iterdir()), [])
        for _ in range(50):
            # The scratch path is in the command line of the tmux server; the program itself lies in `bin`.
            left = processes_with(str(self.temporary)) + processes_with(str(self.bin))
            if not left:
                return
            time.sleep(0.1)
        self.fail(f"still running: {left}")


@unittest.skipUnless(shutil.which("tmux") and shutil.which("git"), "requires tmux and git")
class ScreenTests(CommandCase):
    def setUp(self):
        super().setUp()
        # Another tmux server, and the check runs "inside" it.
        self.other = self.root / "other.sock"
        self.other_tmux("new-session", "-d", "-s", "desk", "-x", "80", "-y", "10", "cat", "-u")
        self.addCleanup(self.other_tmux, "kill-server")
        self.environment["TMUX"] = f"{self.other},1,0"
        self.before = self.other_state()
        self.addCleanup(lambda: self.assertEqual(self.other_state(), self.before))

    def other_tmux(self, *args):
        return subprocess.run(["tmux", "-S", str(self.other), "-f", "/dev/null", *args], capture_output=True,
                              text=True, timeout=10, check=True).stdout

    def other_state(self):
        return (self.other_tmux("list-panes", "-a", "-F", "#{session_name} #{pane_id} #{pane_pid} #{cursor_y}"),
                self.other_tmux("list-buffers"), self.other_tmux("capture-pane", "-p", "-t", "desk"))

    def test_the_line_and_the_exit_code(self):
        # name, the program, more arguments, exit code, what the line says.
        cases = (
            ("as recorded", {}, (), 0, ("agy 1.5.30: known, 6 of 6 as expected",)),
            ("with a turn", {}, ("--turn",), 0, ("7 of 7 as expected",)),
            ("a moved row", {"mode": "menu with a prompt"}, (), 1, ("5 of 6 as expected", "menu: read as empty")),
            ("another version", {"version": "1.5.31"}, (), 2, ("not known, 6 of 6 as expected",)),
            ("a new question", {"choice": "> I accept"}, (), 1, ("trust: asks something new at the start",)),
            ("a program that ends", {"mode": "ends at the menu"}, (), 1, ("menu: the program ended",)),
            ("a program that does not start", {"mode": "does not start"}, (), 3, ("not tried, it did not start",)),
        )
        for name, plan, args, code, texts in cases:
            with self.subTest(name):
                self.install_agy(**plan)
                found, output, errors = self.run_check("agy", *args)
                self.assertEqual(found, code, output + errors)
                self.assertEqual(len(output.splitlines()), 1)
                for text in texts:
                    self.assertIn(text, output)

    def test_an_idle_screen_that_reads_as_busy_is_found(self):
        self.install_agy("idle with a spinner")
        output = io.StringIO()
        with (patch.dict(os.environ, self.environment), patch.object(tempfile, "tempdir", str(self.temporary)),
              patch.object(screen_check, "START_SECONDS", 2), contextlib.redirect_stdout(output)):
            self.assertEqual(screen_check.main(["agy"]), 1)
        self.assertIn("ready: read as busy", output.getvalue())
        self.assert_nothing_stays()

    def test_a_stopped_check_leaves_nothing(self):
        for number in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(number.name):
                self.install_agy()
                with subprocess.Popen(self.command("agy"), cwd=ROOT, env=self.environment, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE) as process:
                    for _ in range(200):
                        if (self.bin / "started").exists():
                            break
                        time.sleep(0.05)
                    process.send_signal(number)
                    process.communicate(timeout=30)
                self.assertTrue((self.bin / "started").exists())
                self.assertEqual(process.returncode, 130)
                self.assert_nothing_stays()

    def test_a_record_holds_no_account_and_no_scratch_path(self):
        self.install_agy(version="1.5.31")
        folder = self.root / "record"
        code, output, errors = self.run_check("agy", "--record", str(folder))
        self.assertEqual(code, 2, output + errors)
        self.assertIn("Read this file before you publish it.", output)
        target = folder / "agy-1.5.31.json"
        text = target.read_text(encoding="utf-8")
        for private in (ADDRESS, str(self.temporary), screen_check.PREFIX, "An invented plan row"):
            self.assertNotIn(private, text)
        self.assertIn("user@example.com /scratch/work", text)
        self.assertEqual(set(json.loads(text)["steps"]), {"trust", "ready", "draft", "wake", "menu", "working"})
        RecordedScreens.check(self, target)


class CodexTests(CommandCase):
    @unittest.skipUnless(sys.platform == "linux", "requires Unix sockets with a peer UID")
    def test_the_calls_without_a_turn(self):
        cases = (
            ("no active turn to steer", "", 2, "5 of 5 as expected"),
            ("Invalid request: unknown variant `turn/steer`", "", 1, "turn/steer: not known to this version"),
            ("", "does not start", 3, "not tried, it did not start"),
        )
        for steer, mode, code, text in cases:
            with self.subTest(text):
                self.install("codex", FAKE_CODEX, mode=mode, version="0.0.1", steer=steer,
                             guid=WEBSOCKET_GUID.decode())
                found, output, errors = self.run_check("codex")
                self.assertEqual(found, code, output + errors)
                self.assertIn(text, output)


if __name__ == "__main__":
    unittest.main()
