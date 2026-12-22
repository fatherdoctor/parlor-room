"""The check for a person at a terminal, for each command that could be a way around the tap on the page.

The limit (docs/designs/first-install.md, section 7): this stops a text that talks an agent into it; an agent that sets
out to do it can start a terminal of its own, away from its ancestors, and only the sign-in for each person closes that.
"""

import os
import sys
from pathlib import Path

from ..terminal_owner import PROVIDER_COMMANDS, SHELLS, command_matches


AGENT_COMMANDS = (*(name for names in PROVIDER_COMMANDS.values() for name in names), "codex")
MAX_STEPS = 64
REFUSAL = "Run this yourself, in a terminal of your own."


class NoPerson(ValueError):
    """An agent runs this command, or nobody sits at a terminal."""


def read_process(proc, pid):
    """The parent, the command name and the arguments of a process of any account. OSError or ValueError: not readable."""
    folder = Path(proc, str(pid))
    # The command name may contain spaces or parentheses.
    start, end = (folder / "stat").read_bytes().rsplit(b")", 1)
    parent = int(end.split()[1])
    try:
        raw = (folder / "cmdline").read_bytes()
    except OSError:
        raw = b""
    argv = [part.decode("utf-8", "replace") for part in raw.split(b"\0") if part]
    return parent, start.split(b"(", 1)[-1].decode("utf-8", "replace"), argv


def is_agent(comm, argv, commands):
    if argv and Path(argv[0]).name.lstrip("-") in SHELLS:
        # `command_matches` looks behind `env` and `node`, but not behind a shell that runs a script.
        argv = ["env", *argv[1:]]
    return command_matches(comm, argv, commands)


def agent_above(pid, commands=AGENT_COMMANDS, proc="/proc"):
    """Whether `pid` or a process above it is one of these programs."""
    for _ in range(MAX_STEPS):
        if pid < 1:
            break
        try:
            parent, comm, argv = read_process(proc, pid)
        except (OSError, ValueError, IndexError):
            break  # Its parent is not known either. This alone is no reason to refuse.
        if is_agent(comm, argv, commands):
            return True
        if pid == 1:
            break
        pid = parent
    return False


def is_terminal(stream):
    try:
        return stream is not None and stream.isatty()
    except ValueError:  # It is closed.
        return False


def need_person(commands=AGENT_COMMANDS, *, terminal=True):
    """Raise NoPerson when one of the programs `commands` is above this process, or when standard input or output is no
    terminal. `terminal=False` leaves out the second check only: for a site with an `enrollment_uid`."""
    if agent_above(os.getppid(), commands) or terminal and not (is_terminal(sys.stdin) and is_terminal(sys.stdout)):
        raise NoPerson(REFUSAL)
