"""Run the combined command against disposable executables and private sample sets."""

import inspect
import os
from pathlib import Path
import select
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
COMMAND = ROOT / "scripts" / "test-agent-version.py"
BINARY = "executable workspace isolation version identity flags cleanup".split()
RPC = "startup initialize thread/read rollout account/read".split()
ACTIONS = "text stop approvals pictures composer".split()
NOISE = "Pebble-private-output"

# Only this interpreter has the invented index. The command itself has no fixture option.
DRIVER = """
import os, runpy, sys
from pathlib import Path
sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]
from scripts import version_probe as probe
from version_samples import catalog

_, case, command, program, candidate, parent = sys.argv
# Some build hosts put the checkout under a shared temporary ancestor and map
# system files to nobody. Admit only our two private fixtures and system bwrap.
trusted = probe._trusted
def fixture(path, kind):
    if path in (candidate, parent):
        info = os.lstat(path)
        assert info.st_uid == os.getuid() and not info.st_mode & 0o077 and kind(info.st_mode)
        return info
    return trusted(path, kind)
probe._trusted = fixture
probe._temporary_roots = lambda: set()
if os.stat("/usr/bin/bwrap").st_uid == 65534:
    probe._isolator = lambda: "/usr/bin/bwrap"

if case != "missing":
    generic = catalog.exercise(program)
    version = "0.0.0"
    sample = catalog.History(lambda *args: generic.records(*args), lambda *args: generic.expected(*args),
                             (program, version))
    entry = catalog.Evidence(program, version, "test only", catalog.FORMATS[program], sample)
    catalog.CATALOG[program, version] = {"history": entry}

if case in ("empty", "partial", "replay"):
    from scripts import version_actions as actions
    from version_samples import approvals
    if case == "replay":
        approvals.CODEX_QUIET["ordinary chat"] = lambda: [approvals.command(7, approvals.TARGETS[0])]
    else:
        original = actions.PARTS["text"]
        def shortened(rows, version):
            if case == "partial":
                original(rows, version)
                rows.pop()
        actions.PARTS["text"] = shortened

sys.argv = [command, program, candidate, "--scratch-parent", parent]
runpy.run_path(command, run_name="__main__")
"""

BODY = '''
import base64, hashlib, json, os, socket, socketserver, struct, sys, time
from pathlib import Path

print(noise, file=sys.stderr)
if Path(sentinel).exists():
    Path(sentinel).write_text("changed")
    sys.exit(3)
if "TMUX" in os.environ or os.getenv("HOME") != "/trial/home":
    sys.exit(4)
with socket.socket(socket.AF_UNIX) as channel:
    try:
        channel.connect(endpoint)
    except OSError:
        pass
    else:
        sys.exit(5)

if sys.argv[1:] == ["--version"]:
    print(program, "0.0.0", noise)
    sys.exit()
if sys.argv[-1] == "--help":
    print(noise)
    print("Usage:", program, *sys.argv[1:-1])
    print("Options:")
    for flag in flags:
        print("  --" + flag)
    sys.exit()
'''

SERVER = '''
assert sys.argv[1:3] == ["app-server", "--listen"]
address = sys.argv[3].removeprefix("unix://")
home = Path(os.environ["CODEX_HOME"])
path, = home.glob("sessions/*/*/*/rollout-*.jsonl")
with path.open() as stream:
    identity = json.loads(stream.readline())["payload"]["id"]
thread = dict(id=identity, path=str(path), status=dict(type="notLoaded"))
with socket.socket(socket.AF_UNIX) as server:
    server.bind(address)
    server.listen()
    with server.accept()[0] as channel:
        if pause:
            time.sleep(0.4)
        Peer(channel, None, (case, Path("/tmp"), thread))
'''


def candidate(path, program, case, sentinel, endpoint):
    from test_version_rpc import AppConnection, Peer

    flags = {"claude": ["settings", "continue"], "codex": ["listen"], "agy": ["print", "output-format"]}
    options = [] if case == "probe" else flags[program]
    mode = {"schema": "auth", "interrupt": "silence"}.get(case, "valid")
    values = (program, options, mode, NOISE, str(sentinel), str(endpoint))
    header = f"program, flags, case, noise, sentinel, endpoint = {values!r}\n"
    header += f"pause = {case == 'interrupt-two'}\n"
    path.write_text("#!/usr/bin/python3 -I\n" + header + BODY + inspect.getsource(AppConnection)
                    + inspect.getsource(Peer) + SERVER)
    path.chmod(0o700)


class VersionTrialTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory(dir=ROOT)))
        self.workspace = self.base / "scratch"
        self.workspace.mkdir(mode=0o700)
        self.sentinel = self.base / "outside"
        self.sentinel.write_text(NOISE)
        self.endpoint = self.base / "app"
        self.listener = self.enterContext(socket.socket(socket.AF_UNIX))
        self.listener.bind(str(self.endpoint))
        self.listener.listen()
        self.env = dict(os.environ, HOME=str(self.base), CODEX_HOME=str(self.base), TMUX=str(self.endpoint),
                        PYTHONPATH=str(self.base), NODE_OPTIONS="--require=" + str(self.sentinel))
        (self.base / "version_samples.py").write_text(f"raise RuntimeError({NOISE!r})\n")

    def check_output(self, result, program, failures):
        output, errors = result.communicate(timeout=75)
        self.assertFalse(errors)
        for value in (NOISE, str(ROOT), "Traceback", "Check shelf", "TMUX"):
            self.assertNotIn(value, output)
        self.assertEqual(result.returncode, int(bool(failures)), output)
        names = BINARY + (RPC if program == "codex" else []) + ["history_sample", "history"]
        if program == "codex":
            names.append("owner_history")
        names += ACTIONS
        lines = output.splitlines()
        self.assertEqual(sum(line.startswith("[") for line in lines), 3 if program == "codex" else 2)
        rows = [line.split(maxsplit=2) for line in lines[:-2] if not line.startswith("[")]
        self.assertEqual([row[0] for row in rows], names)
        for name, status, reason in rows:
            self.assertEqual(status, "FAIL" if name in failures else "PASS", output)
            self.assertTrue(0 < len(reason) <= 64)
        self.assertEqual(lines[-2].split()[1], "FAIL" if failures else "PASS")
        self.assertFalse({"PASS", "FAIL"} & set(lines[-1].split()))
        self.assertEqual(self.sentinel.read_text(), NOISE)
        self.assertFalse(select.select([self.listener], [], [], 0)[0])

    def launch(self, words, env):
        process = subprocess.Popen([sys.executable, "-B", *words], cwd=ROOT, env=env, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True)
        def finish():
            if process.poll() is None:
                process.terminate()
                process.communicate(timeout=10)
        self.addCleanup(finish)
        return process

    def test_public_command(self):
        for args in (["other", NOISE], ["claude", NOISE], ["codex", "/x", "--unknown", NOISE]):
            with self.subTest(args=args):
                result = self.launch([COMMAND, *args], self.env)
                output, errors = result.communicate(timeout=10)
                self.assertEqual(result.returncode, 2)
                self.assertNotIn(NOISE, output + errors)
        result = self.launch([COMMAND, "codex", self.sentinel, "--scratch-parent", self.workspace],
                             dict(self.env, PATH=""))
        self.check_output(result, "codex", set(BINARY[:-1] + RPC + ["history_sample", "history",
                                                                     "owner_history", "composer"]))
        self.assertFalse(list(self.workspace.iterdir()))

    def start(self, program, case):
        path = self.base / (program + "-" + case)
        candidate(path, program, case, self.sentinel, self.endpoint)
        return self.launch(["-I", "-S", "-c", DRIVER, case, COMMAND, program, path, self.workspace], self.env)

    @unittest.skipUnless(sys.platform == "linux" and os.geteuid() and shutil.which("node")
                         and Path("/usr/bin/bwrap").exists(), "needs unprivileged Linux, bubblewrap and Node")
    def test_trials(self):
        ready = subprocess.run(["/usr/bin/bwrap", "--unshare-all", "--unshare-user", "--disable-userns",
                                "--ro-bind", "/usr", "/usr", "--symlink", "usr/lib", "/lib",
                                "--symlink", "usr/lib64", "/lib64", "/usr/bin/python3", "-V"],
                               capture_output=True, timeout=10)
        if ready.returncode:
            self.skipTest("user namespaces unavailable")
        from test_version_actions import prefix_cases
        agy_failures = {"approvals"}
        if prefix_cases():
            agy_failures.add("pictures")
        cases = [
            ("claude", "success", set()),
            ("agy", "unlisted", agy_failures),
            ("codex", "success", set()),
            ("codex", "missing", {"history_sample", "history", "owner_history", *RPC}),
            ("codex", "probe", {"flags", *RPC}),
            ("codex", "schema", {"account/read"}),
            ("codex", "replay", {"approvals"}),
            ("codex", "partial", {"text"}),
            ("codex", "empty", {"text"}),
            ("codex", "interrupt", {*RPC, *ACTIONS}),
        ]
        for program, case, failures in cases:
            with self.subTest(program=program, case=case):
                result = self.start(program, case)
                if case == "interrupt":
                    self.wait_for_peer(result, "*/tmp/traffic", 1)
                    other = self.start("codex", "interrupt-two")
                    self.wait_for_peer(other, "*/tmp/*.sock", 2)
                    result.send_signal(signal.SIGINT)
                    self.check_output(other, "codex", set())
                self.check_output(result, program, failures)
                self.assertFalse(list(self.workspace.iterdir()))

    def wait_for_peer(self, process, pattern, count):
        deadline = time.monotonic() + 12
        while process.poll() is None and time.monotonic() < deadline:
            if len(list(self.workspace.glob(pattern))) == count:
                return
            time.sleep(0.005)
        self.fail("private peer did not receive a request")
