"""Try the read-only Codex app-server calls in a version_probe.Trial.

Run python3 scripts/version_rpc.py EXECUTABLE with an absolute candidate path.
Only an exact reviewed history sample can supply the private sessions directory.
"""
import argparse
from contextlib import closing
import os
from pathlib import Path
import secrets
import stat
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import version_history, version_probe as probe
from parlor_room import client_version
from parlor_room.codex_adapter import UnixWebSocket, _rpc_deadline
from parlor_room.codex_adapter_third import Rollout
del sys.path[0]

HOME = Path(probe.ENVIRONMENT["CODEX_HOME"])
STAGES = ("startup", "initialize", "thread/read", "rollout", "account/read")
MAX_NOTICES = 32
REFRESH = "refreshToken"
ERRORS = (OSError, ValueError, TypeError, LookupError, RuntimeError, OverflowError, subprocess.SubprocessError)


def _start(trial, seed, name):
    if probe._mark(trial._program) != trial._program_mark:
        raise probe.TrialError("executable_replaced")
    # Expose only the sessions beneath the empty home. The server cannot rewrite the evidence.
    isolation = [*trial._isolation[:-1], "--bind", str(seed.home), str(HOME),
                 "--ro-bind", str(seed.home / "sessions"), str(HOME / "sessions"), "--"]
    address = "unix://" + probe.IN_TEMPORARY + "/" + name
    command = [sys.executable, "-I", "-S", "-c", probe.LIMIT_PROGRAM, repr(probe.LIMITS),
               *isolation, trial._target, "app-server", "--listen", address]
    return subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env=dict(probe.ENVIRONMENT), cwd="/", close_fds=True, start_new_session=True)


def _connect(process, folder, name, deadline):
    # A long workspace path can exceed the Unix address limit. Hold its directory instead.
    fd = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        path = f"/proc/self/fd/{fd}/{name}"
        while process.poll() is None:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError
            try:
                info = os.lstat(path)
                if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.geteuid():
                    raise ValueError
                return UnixWebSocket(path, owner_uid=os.geteuid(), seconds=left)
            except (FileNotFoundError, ConnectionRefusedError):
                # The socket can be visible between bind and listen.
                time.sleep(min(left, 0.02))
        raise ConnectionError
    finally:
        os.close(fd)


def _call(ws, deadline, number, method, params):
    ws.send(dict(id=number, method=method, params=params))
    for _ in range(MAX_NOTICES + 1):
        frame = ws.receive(deadline)
        if "error" in frame or frame.get("jsonrpc", "2.0") != "2.0":
            raise ValueError
        if "id" not in frame:
            if (not isinstance(frame.get("method"), str) or not frame["method"].strip()
                    or "result" in frame or not isinstance(frame.get("params", {}), (dict, list))):
                raise ValueError
            continue
        if (type(frame["id"]) is not int or frame["id"] != number or "method" in frame
                or "params" in frame or not isinstance(frame.get("result"), dict)):
            raise ValueError
        return frame["result"]
    raise ValueError


def _initialize(ws, deadline):
    result = _call(ws, deadline, 1, "initialize", {
        "clientInfo": {"name": "parlor-room", "title": "Parlor Room", "version": client_version()},
        "capabilities": {"experimentalApi": True},
    })
    for field in ("userAgent", "codexHome", "platformFamily", "platformOs"):
        if field == "userAgent" or field in result:
            if not isinstance(result.get(field), str) or not result[field].strip():
                raise ValueError
    ws.send({"method": "initialized"})


def _thread(ws, deadline, seed):
    result = _call(ws, deadline, 2, "thread/read", dict(threadId=seed.thread, includeTurns=False))
    thread = result["thread"]
    if (thread["id"] != seed.thread
            or thread["status"]["type"] not in ("notLoaded", "idle", "active", "systemError")):
        raise ValueError
    # Compare the exact guest name before translating it to the host. Never resolve a peer's path.
    if thread["path"] != str(HOME / seed.path.relative_to(seed.home)):
        raise ValueError
    return seed.home / Path(thread["path"]).relative_to(HOME)


def _rollout(path, seed):
    # A never-loaded thread has no live snapshot. Read the saved events directly.
    reader = Rollout(path, seed.thread)
    rows, _, _ = reader.read(seed.home / "sessions", os.geteuid(), None, None)
    if len(rows) != version_history.PAGE:
        raise ValueError
    expected = seed.expected[-len(rows):]
    if len(expected) != len(rows) or any(
        any(row.get(field) != wanted[field] for field in ("kind", "role", "text", "timestamp"))
        for row, wanted in zip(rows.values(), expected)
    ):
        raise ValueError


def _account(ws, deadline):
    result = _call(ws, deadline, 3, "account/read", {REFRESH: False})
    if result["account"] is not None or type(result["requiresOpenaiAuth"]) is not bool:
        raise ValueError


def _run(trial, seed, results):
    name = secrets.token_hex(10) + ".sock"
    deadline = time.monotonic() + trial._seconds
    process = _start(trial, seed, name)
    limit = _rpc_deadline.set(deadline)
    stage = "startup"
    try:
        with closing(_connect(process, Path(trial._tree) / "tmp", name, deadline)) as ws:
            results[stage] = "ok"
            stage = "initialize"
            _initialize(ws, deadline)
            results[stage] = "ok"
            stage = "thread/read"
            path = _thread(ws, deadline, seed)
            results[stage] = "ok"
            stage = "rollout"
            try:
                _rollout(path, seed)
                results[stage] = "ok"
            except ERRORS:
                results[stage] = "history_mismatch"
            stage = "account/read"
            _account(ws, deadline)
            results[stage] = "ok"
    except TimeoutError:
        results[stage] = "timeout"
    except ERRORS:
        results[stage] = "probe_failed"
    finally:
        _rpc_deadline.reset(limit)
        if not probe._end(process):
            results["startup"] = "reap_failed"
        if probe._mark(trial._program) != trial._program_mark:
            results["startup"] = "executable_replaced"


def _checks(results):
    return tuple(probe.Check(name, reason == "ok", reason) for name, reason in results.items())


def check_rpc(trial, version):
    """Run inside an open trial, before its private tree is removed."""
    results = dict.fromkeys(STAGES, "not_run")
    if trial.provider != "codex" or trial._tree is None:
        results["startup"] = "argument_refused"
    elif version_history.catalog.lookup("codex", version) is None:
        results["startup"] = "missing_evidence"
    else:
        try:
            with version_history.seed_codex(version, trial._tree) as seed:
                _run(trial, seed, results)
        except probe.TrialError as error:
            results["startup"] = error.reason
        except ERRORS:
            results["startup"] = "probe_failed"
    return probe.Report(trial.provider, version, _checks(results))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable")
    parser.add_argument("--scratch-parent")
    parser.add_argument("--bundle")
    args = parser.parse_args()
    trial = probe.Trial("codex", args.executable, args.scratch_parent, args.bundle)
    checks = []
    rpc = _checks(dict.fromkeys(STAGES, "not_run"))
    try:
        with trial:
            version, checks = trial.probe()
            if all(check.passed for check in checks):
                rpc = check_rpc(trial, version).checks
    except probe.TrialError as error:
        checks.append(probe.Check("trial", False, error.reason))
    except ERRORS:
        checks.append(probe.Check("trial", False, "probe_failed"))
    checks.extend((*rpc, trial.cleanup))
    for check in checks:
        print(check.name, check.reason)
    return int(not all(check.passed for check in checks))


if __name__ == "__main__":
    sys.exit(main())
