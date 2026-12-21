"""The one process of a runner call: its launcher, the time limit and the end of the process tree.

A stub until step R2: it starts no process and signals none.
"""

from dataclasses import dataclass


BUILT = False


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


def start(call, folder, time_limit):
    """Start the launcher, which writes `call.pid` and starts the CLI; a `Running`. The stub starts nothing."""
    raise RuntimeError("not built")


def wait(running, poll=0.5):
    """Wait for the end of the call; an `Ended`. The stub runs no call."""
    raise RuntimeError("not built")


def stop(running):
    """End the call and its tree. The stub signals no process."""
    raise RuntimeError("not built")


def end_recorded(folder):
    """End the launcher that `call.pid` names, when it is still that process. The stub signals no process."""
    raise RuntimeError("not built")


def main(argv=None):
    """The launcher. The stub stops with a reason before it starts anything."""
    raise SystemExit("parlor-room: the runner launcher is not built yet in this version")


if __name__ == "__main__":
    main()
