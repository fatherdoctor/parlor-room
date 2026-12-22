"""Linux launcher for one runner call and its descendants."""

import ctypes
from dataclasses import asdict, dataclass
import json
import math
import os
from pathlib import Path
import signal
import subprocess
import sys
import time


BUILT = True
_calls = {}


@dataclass(frozen=True)
class Call:
    argv: tuple
    stdin_path: str | None
    env: dict
    cwd: str


@dataclass(frozen=True)
class Running:
    pid: int
    ticks: int


@dataclass(frozen=True)
class Ended:
    code: int | None
    reason: str  # "exit", "timeout", "stopped" or "lost"


def _write(path, record, *, exclusive=False):
    # Only the launcher reads the initial request, after close. Reserve it atomically
    # so a concurrent start cannot replace the arguments before the launcher reads them.
    tmp = path if exclusive else path.with_suffix(path.suffix + ".new")
    with os.fdopen(os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as out:
        out.write(json.dumps(record) + "\n")
        out.flush()
        os.fsync(out.fileno())
    if not exclusive:
        tmp.replace(path)
    fd = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _private(path, flags):
    return os.open(path, flags, 0o600)


def _stat(pid):
    try:
        fields = Path(f"/proc/{pid}/stat").read_bytes().rsplit(b")", 1)[1].split()
        return int(fields[1]), int(fields[19]), fields[0]
    except (OSError, IndexError, ValueError):
        return None


def _alive(item):
    info = _stat(item.pid)
    return info and info[1] == item.ticks and info[2] != b"Z"


def _send(item, sig):
    # Hold the kernel's reference across the identity check and the signal.
    if type(item.pid) is not int or item.pid <= 1 or type(item.ticks) is not int:
        return False
    try:
        fd = os.pidfd_open(item.pid)
        try:
            if _alive(item):
                signal.pidfd_send_signal(fd, sig)
                return True
        finally:
            os.close(fd)
    except (ProcessLookupError, PermissionError, OverflowError):
        pass
    return False


def _launcher_args(path):
    return "-m", "parlor_room.room.runner_proc", str(path)


def _launcher_lives(path):
    """Whether a launcher of this request runs. One that has only begun is not in `call.pid` yet."""
    wanted = [os.fsencode(arg) for arg in _launcher_args(path)]
    for entry in Path("/proc").iterdir():
        if entry.name.isdecimal():
            try:
                args = (entry / "cmdline").read_bytes().split(b"\0")[:-1]
            except OSError:
                continue  # It ended during the look.
            if args[-len(wanted):] == wanted:  # A dead process that nobody has waited for shows no arguments.
                return True
    return False


def start(call, folder, time_limit):
    """Return only once the launcher has successfully executed the program."""
    folder = Path(folder).resolve()
    if not math.isfinite(time_limit) or time_limit <= 0:
        raise ValueError("invalid time limit")
    env = {k: os.environ[k] for k in ("HOME", "PATH", "CODEX_HOME") if k in os.environ}
    env["LANG"] = "C.UTF-8"
    path = folder / "call.json"
    if any((folder / name).exists() for name in ("call.pid", "call.exit")):
        raise FileExistsError("call already recorded")
    data = dict(asdict(call), env=env)
    _write(path, dict(call=data, folder=str(folder), time_limit=time_limit, parent=os.getpid()),
           exclusive=True)
    try:
        launcher = subprocess.Popen([sys.executable, *_launcher_args(path)],
                                    start_new_session=True, env=env, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except Exception:
        path.unlink(missing_ok=True)  # no launcher will ever read it
        raise
    with launcher.stdout:
        line = launcher.stdout.readline()
    if not line:
        launcher.wait()
        path.unlink(missing_ok=True)  # a launcher that never began leaves the request of this call
        raise OSError("launcher could not start program")
    running = Running(launcher.pid, int(line))
    _calls[running] = launcher, folder
    return running


def wait(running, poll=0.5):
    entry = _calls.pop(running, None)
    if entry:
        launcher, folder = entry
        while launcher.poll() is None:
            time.sleep(poll)
        try:
            return Ended(**json.loads((folder / "call.exit").read_text()))
        except (OSError, ValueError, TypeError):
            pass
    return Ended(None, "lost")


def stop(running):
    return _send(running, signal.SIGTERM)


def end_recorded(folder):
    """End the launcher that `call.pid` names; whether one lived. When no launcher of the folder lives, a left
    `call.json` goes, so that it does not block the next start. The caller holds the lock of the folder."""
    folder = Path(folder).resolve()
    try:
        record = json.loads((folder / "call.pid").read_text())
        ended = stop(Running(record["pid"], record["ticks"]))
    except (OSError, ValueError, KeyError, TypeError):
        ended = False
    request = folder / "call.json"
    if not ended and request.exists() and not _launcher_lives(request):
        request.unlink(missing_ok=True)
    return ended


def _tree():
    children = {}
    for path in Path("/proc").iterdir():
        if path.name.isdecimal():
            pid = int(path.name)
            info = _stat(pid)
            if info:
                children.setdefault(info[0], []).append(Running(pid, info[1]))
    pending = [os.getpid()]
    found = set()
    while pending:
        for item in children.pop(pending.pop(), []):
            found.add(item)
            pending.append(item.pid)
    return found


def _finish(child):
    # The launcher is the group leader. A group KILL would prevent writing call.exit.
    before = _tree()
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    os.killpg(os.getpgrp(), signal.SIGTERM)
    for item in before:
        _send(item, signal.SIGTERM)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if child.poll() is not None and not any(_alive(p) for p in before | _tree()):
            break
        time.sleep(.05)
    while True:
        targets = before | _tree()
        for item in targets:
            _send(item, signal.SIGKILL)
        child.wait()
        try:
            while os.waitpid(-1, os.WNOHANG)[0]:
                pass
        except ChildProcessError:
            return child.returncode
        time.sleep(.02)


def main(argv=None):
    path, = sys.argv[1:] if argv is None else argv
    if os.getsid(0) != os.getpid():
        raise RuntimeError("launcher requires its own session")
    data = json.loads(Path(path).read_text())
    folder = Path(data["folder"])
    call = Call(**data["call"])
    # PR_SET_CHILD_SUBREAPER keeps detached grandchildren in our tree after reparenting.
    if ctypes.CDLL(None).prctl(36, 1, 0, 0, 0) != 0:
        raise OSError("could not watch descendants")
    stopped = False

    def request_stop(*_):
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGTERM, request_stop)
    record = dict(pid=os.getpid(), ticks=_stat(os.getpid())[1])
    _write(folder / "call.pid", record)
    Path(path).unlink()  # read, and call.pid refuses a second start from here on
    if stopped or os.getppid() != data["parent"]:
        return
    deadline = time.monotonic() + data["time_limit"]
    # The endpoint reads only files that nobody else can open.
    with open(folder / "call.out", "xb", opener=_private) as out, open(folder / "call.err", "xb", opener=_private) as err, \
            open(call.stdin_path or os.devnull, "rb") as prompt:
        child = subprocess.Popen(call.argv, stdin=prompt, stdout=out, stderr=err,
                                 cwd=call.cwd, env=call.env)
    try:
        record.update(child_pid=child.pid, child_ticks=_stat(child.pid)[1])
        _write(folder / "call.pid", record)
        try:
            print(record["ticks"], flush=True)
        except BrokenPipeError:
            stopped = True
        reason = "exit"
        while child.poll() is None:
            if stopped or os.getppid() != data["parent"]:
                reason = "stopped"
                break
            if time.monotonic() >= deadline:
                reason = "timeout"
                break
            time.sleep(.05)
    finally:
        if child.poll() is None or _tree():
            _finish(child)
    _write(folder / "call.exit", dict(code=child.returncode, reason=reason))


if __name__ == "__main__":
    main()
