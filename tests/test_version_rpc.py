"""A local scripted app-server with the checkout's unversioned exercise."""
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from scripts import version_rpc as rpc
from test_serve_codex import AppConnection

REFRESH = "refreshToken"


class Peer(AppConnection):
    def send(self, message):
        data = json.dumps(message).encode()
        size = bytes([len(data)]) if len(data) < 126 else b"\x7e" + len(data).to_bytes(2, "big")
        self.wfile.write(b"\x81" + size + data)

    def handle(self):
        case, folder, thread = self.server
        self.upgrade()
        while (request := self.receive()) is not None:
            with (folder / "traffic").open("a") as log:
                print(json.dumps(request), file=log)
            method = request.get("method")
            if method == "initialized":
                continue
            number = request["id"]
            if method == "initialize":
                if case == "silence":
                    time.sleep(30)
                    return
                if case == "frame":
                    self.wfile.write(b"\x82\x02{}")
                    return
                if case == "request":
                    self.send(dict(id=9, method="approval", params={}))
                if case == "error":
                    self.send(dict(id=number, error=dict(code=1)))
                for _ in range(100 if case == "flood" else 1):
                    self.send(dict(method="notice", params={}))
                result = dict(userAgent=42 if case == "identity" else "codex/0.0.0",
                              codexHome=os.environ["CODEX_HOME"], platformFamily="unix", platformOs="linux")
                if case == "wrong id":
                    number += 1
                if case == "truth":
                    number = True
            elif method == "thread/read":
                result = dict(thread=thread)
            elif method == "account/read":
                result = dict(account={"name": "Moss"} if case == "account" else None,
                              requiresOpenaiAuth=1 if case == "auth" else True)
                if case == "missing":
                    del result["account"]
            else:
                return
            self.send(dict(id=number, result=result))


def serve():
    # Substitute only for the namespace launcher. Map the two mounted paths for the local peer.
    case, root = sys.argv[1:3]
    folder = Path(root)
    (folder / "pid").write_text(str(os.getpid()))
    if case == "exit":
        return
    if case == "no socket":
        time.sleep(30)
        return
    target, command, flag, address = sys.argv[sys.argv.index("--") + 1:]
    assert target == sys.executable and command == "app-server" and flag == "--listen"
    assert address.startswith("unix:///tmp/")
    name = Path(address).name
    (folder / "address").write_text(name)
    sessions = Path(sys.argv[sys.argv.index("--ro-bind") + 1])
    path, = sessions.glob("*/*/*/rollout-*.jsonl")
    with path.open() as stream:
        identity = json.loads(stream.readline())["payload"]["id"]
    (folder / "thread").write_text(identity)
    guest = Path(os.environ["CODEX_HOME"]) / path.relative_to(sessions.parent)
    thread = dict(id="other" if case == "thread" else identity,
                  path=str(guest.parent / "other" if case == "path" else guest),
                  status=dict(type={"status": "unknown", "type": 1}.get(case, "notLoaded")))
    if case == "empty":
        path.write_bytes(b"")
    os.chdir(folder / "tmp")
    if case == "file":
        Path(name).touch()
        time.sleep(30)
        return
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(name)
        server.listen()
        with server.accept()[0] as channel:
            Peer(channel, None, (case, folder, thread))


class RpcTests(unittest.TestCase):
    def test_scripted_peer(self):
        addresses = set()
        history = rpc.version_history
        sample = history.catalog.exercise("codex")
        entry = history.catalog.Evidence("codex", "0.0.0", "test", "codex-rollout", sample)

        def opened(trial):
            trial._make_tree(parent)
            trial._program = trial._target = sys.executable
            trial._program_mark = rpc.probe._mark(sys.executable)
            trial._isolation = [sys.executable, "-I", "-B", str(Path(__file__).resolve()), case, trial._tree, "--"]

        methods = ["initialize", "initialized", "thread/read", "account/read"]
        # The trial cuts every limit down to `WALL_SECONDS`. Raise that cap so the 30 seconds these cases ask
        # for is the limit they really get, not a shorter one.
        self.enterContext(patch.object(rpc.probe, "WALL_SECONDS", 30))
        for case, passed, count in (
            ("valid", "11111", 4), ("exit", "00000", 0), ("no socket", "00000", 0),
            ("file", "00000", 0), ("silence", "10000", 1), ("wrong id", "10000", 1),
            ("truth", "10000", 1), ("identity", "10000", 1), ("request", "10000", 1),
            ("error", "10000", 1), ("frame", "10000", 1), ("flood", "10000", 1),
            ("thread", "11000", 3), ("status", "11000", 3), ("type", "11000", 3),
            ("path", "11000", 3), ("empty", "11101", 4), ("account", "11110", 4),
            ("missing", "11110", 4), ("auth", "11110", 4),
        ):
            # Every case but `silence` gets room for the whole start of the program on a busy machine. `silence`
            # tests the limit itself and keeps a short one.
            limit = 1.5 if case == "silence" else 30
            with self.subTest(case=case), tempfile.TemporaryDirectory(dir=ROOT) as parent, \
                    patch.object(rpc.probe.Trial, "_open", opened), \
                    patch.object(history.catalog, "lookup", return_value=entry), \
                    rpc.probe.Trial("codex", sys.executable, seconds=limit) as trial:
                folder = Path(trial._tree)
                start = time.monotonic()
                report = rpc.check_rpc(trial, "0.0.0")
                # The bound is the limit this case really got, plus a few seconds for the program's start and
                # its reaping, which the trial cuts short with a signal.
                self.assertLess(time.monotonic() - start, trial._seconds + 5)
                self.assertEqual([check.passed for check in report.checks], [bit == "1" for bit in passed])
                self.assertNotIn("Moss", repr(report))
                # The program writes its pid early in its start, before it opens the socket the check waits
                # for. The file is still read only once it exists, so the read never meets a missing pid.
                pid_file = folder / "pid"
                deadline = time.monotonic() + limit
                while not pid_file.exists():
                    self.assertLess(time.monotonic(), deadline, "the program did not write its pid")
                    time.sleep(0.02)
                with self.assertRaises(ChildProcessError):
                    os.waitpid(int(pid_file.read_text()), os.WNOHANG)
                log = folder / "traffic"
                sent = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
                self.assertEqual([row.get("method") for row in sent], methods[:count])
                if not sent:
                    continue
                address = (folder / "address").read_text()
                self.assertNotIn(address, addresses)
                addresses.add(address)
                params = sent[0]["params"]
                self.assertIs(params["capabilities"]["experimentalApi"], True)
                self.assertEqual(params["clientInfo"], dict(name="parlor-room", title="Parlor Room",
                                                             version=rpc.client_version()))
                if count >= 3:
                    self.assertNotIn("id", sent[1])
                    self.assertEqual(sent[2]["params"]["threadId"], (folder / "thread").read_text())
                    self.assertIs(sent[2]["params"]["includeTurns"], False)
                if count == 4:
                    self.assertEqual(set(sent[3]["params"]), {REFRESH})
                    self.assertIs(sent[3]["params"][REFRESH], False)

    def test_other_programs_and_missing_samples(self):
        for provider in ("claude", "agy", "codex"):
            with self.subTest(provider=provider), patch.object(rpc.probe.Trial, "_open"), \
                    patch.object(rpc.subprocess, "Popen") as launch:
                trial = rpc.probe.Trial(provider, sys.executable)
                trial._tree = str(ROOT)
                report = rpc.check_rpc(trial, "unrecorded")
                self.assertFalse(any(check.passed for check in report.checks))
                launch.assert_not_called()


if __name__ == "__main__":
    serve()
