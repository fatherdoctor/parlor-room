"""`parlor-room start-agent claude|codex|agy [-- options]`: start an agent so that the page can write to it
(docs/designs/first-install.md, section 3).

The agent runs in tmux on the account's own tmux server, in the folder where the command was run. It is linked as `join`
links one, so it waits on the page before its first message. That gives no power, so an agent may run this too; nobody
presses Enter then, and nothing is opened.

A program can ask questions before it has a conversation, such as whether it may trust the folder. It cannot be linked
until then, so this command goes on looking while the person is in the agent.
"""

import contextlib
import io
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, replace
from pathlib import Path

from ..registry import at_terminal
from ..site_config import handle_from
from . import attend, doctor, find, join, member_files
from .paths import config_folder
from .words import say, short


WORDS = {
    "inside": "Your agent runs inside tmux, a program that keeps it running when this window closes.",
    "leave": "To leave it running: press Ctrl+B, then D.",
    "leave_window": "It has a tmux window of its own. To come back to this one: press Ctrl+B, then P.",
    "back": "To come back: parlor-room start-agent {program}",
    "waits": 'It waits on the page for your "Allow".',
    "first": 'Answer its first questions. Then it waits on the page for your "Allow".',
    "enter": "Press Enter to open it. ",
    "later": "It runs on. To open it: parlor-room start-agent {program}",
    "not_yet": "It is not on the page yet. When it has answered you once, run: parlor-room join",
    "no_tmux": "Your agent needs tmux. Install it with: {line}",
    "no_program": "The command {program} is not here. Install {title}, run {program} once and sign in. "
                  "Then run: parlor-room start-agent {program}",
    "ended": "{title} ended at once. To see why, run: {program}. Then run again: parlor-room start-agent {program}",
    "tmux_failed": "tmux could not start or show it ({reason}). Run again: parlor-room start-agent {program}",
    "other_tmux": "It runs in another tmux than this one. Open a new terminal window and run there, in this folder: "
                  "parlor-room start-agent {program}",
    "no_server": "The shared app-server of Codex did not start. To see why, run: codex app-server daemon start. "
                 "Then run again: parlor-room start-agent codex",
    "old_server": "Codex did not end. Its old app-server still runs, so no new one was started. "
                  "When it has ended, run again: parlor-room start-agent codex",
    "not_here": "This needs Linux. On Windows, run it inside WSL 2: parlor-room start-agent {program}",
}
PROGRAMS = ("claude", "codex", "agy")
# The first one that is there says which system this is.
INSTALL = {"apt-get": "sudo apt install tmux", "dnf": "sudo dnf install tmux", "yum": "sudo yum install tmux",
           "pacman": "sudo pacman -S tmux", "zypper": "sudo zypper install tmux", "apk": "sudo apk add tmux",
           "brew": "brew install tmux"}
# The tmux server keeps the variables of its first start. These say which files the agent and our command use, so the agent
# gets them as they are here, and a missing one is taken away. Never a value of another service: a command line is public.
PASSED = ("PARLOR_ROOM_HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "XDG_CONFIG_HOME")
# These belong to an agent that ran this command or started the tmux server. The new one is no part of it.
DROPPED = ("PARLOR_ROOM_MEMBER", "CLAUDECODE")
ROOT = Path(__file__).resolve().parents[2]
START_SECONDS = 5
LOOK_SECONDS = 2
WINDOW_SECONDS = 180  # How long to go on looking for an agent in a window, where nobody can say when the person left it.
SERVER_SECONDS = 30
TMUX_SECONDS = 10
MAX_NAMES = 64
FAULTS = (join.Stop, OSError, ValueError, subprocess.SubprocessError)


@dataclass(frozen=True)
class Pane:
    id: str
    socket: str


def add_arguments(commands):
    parser = commands.add_parser("start-agent", help="start an agent in this folder so that the page can write to it",
                                 usage="parlor-room start-agent {claude,codex,agy} [-- options of the agent]")
    parser.add_argument("program", choices=PROGRAMS)
    parser.add_argument("options", nargs="*", help="behind `--`: what the program itself gets")


# The name of our command. `setup` makes the launcher.

def launcher():
    return config_folder() / "bin" / find.COMMAND


def command_folder():
    """The folder that holds the command of this very copy, or None."""
    places = (launcher(), ROOT / find.COMMAND, Path(sys.executable).parent / find.COMMAND)
    found = next((place for place in places if place.is_file() and os.access(place, os.X_OK)), None)
    if found is None:
        found = shutil.which(find.COMMAND)
    return None if found is None else str(Path(found).parent)


# The link. `setup` uses it too.

def link(agent, found, made=join.Join, ask=False):
    """Do what `join` does for this one agent, and return its record, the agent and the place of the link. Only with `ask` can
    it ask the person for a word that shows the conversation."""
    site = join.Site()
    if agent.conversation is None and not ask:
        known = join.linked_before(agent, member_files.matched(found).get(agent.pid))
        if known is None:
            raise join.Stop(say("no_conversation", name=agent.name, short=short(agent.name),
                                reason=agent.reason or find.NOT_NAMED))
        agent = replace(agent, conversation=known)
    if agent.program == "claude" and agent.conversation and not os.path.lexists(agent.conversation):
        # Claude Code makes this folder with the first message, and the server takes a file that comes later only in a
        # folder that is there.
        os.makedirs(os.path.dirname(os.path.realpath(agent.conversation)), mode=0o700, exist_ok=True)
    agent = join.with_conversation(agent, found, site.roots(join.PROVIDERS[agent.program]))
    place = site.place(agent)
    return made(agent, found, place).run(), agent, place


def page_line(record, place, answer):
    """The line of section 4.3 for the state on the page, in one line."""
    if answer is None:
        return doctor.server_down(place.site, implicit=True)
    state = answer["answer"]
    if state == "asks":
        return WORDS["waits"]
    lines = [say(f"join_{state}", name=record.name)]
    if state == "allowed":
        lines += [say("switch_off", switch=switch) for power, switch in join.SWITCHES.items()
                  if getattr(place, power) and not answer[power]]
    return " ".join(lines)


def try_link(agent, found, seconds=join.ASK_SECONDS):
    """`(line, notes)`: the line for the person, and what `join` said that it set outside our folders."""
    notes = io.StringIO()
    try:
        with contextlib.redirect_stdout(notes):
            record, _, place = link(agent, found)
        line = page_line(record, place, join.ask(record, seconds))
    except FAULTS as error:
        line = str(error)
    return line, notes.getvalue()


# tmux.

def inside():
    """The socket of the tmux that this terminal is in, or None."""
    return os.environ.get("TMUX", "").rsplit(",", 2)[0] or None


def same_path(one, other):
    return os.path.realpath(one) == os.path.realpath(other)


def tmux(socket, *words, prefix=()):
    where = [] if socket is None else ["-S", socket]
    command = [*prefix, shutil.which("tmux") or "tmux", *where, *words]
    return subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
                          timeout=TMUX_SECONDS)


def failed(done, program):
    return join.Stop(WORDS["tmux_failed"].format(reason=done.stderr.strip() or "no reason", program=program))


def is_alive(pane):
    # A pane that is gone can also give an empty answer.
    return tmux(pane.socket, "display-message", "-p", "-t", pane.id, "#{pane_dead}").stdout.strip() == "0"


def executable(program):
    # The service can have a shorter search path than the terminal that made the link.
    return shutil.which(program) or shutil.which(program, path=str(Path.home() / ".local" / "bin"))


def words_of(program, folder, options):
    """The command of the agent as tmux gets it: with no shell in between."""
    first = []
    if program == "codex":
        # In the shared app-server the page can read it. A folder is named, because the server has one of its own.
        if not any(option == "--remote" or option.startswith("--remote=") for option in options):
            first += ["--remote", f"unix://{codex_socket()}"]
        if not any(option in ("-C", "--cd") or option.startswith("--cd=") for option in options):
            first += ["--cd", folder]
    own = command_folder()
    path = os.pathsep.join(filter(None, (own, os.environ.get("PATH", os.defpath))))
    environ = [f"{name}={os.environ[name]}" for name in PASSED if os.environ.get(name)]
    away = [word for name in (*DROPPED, *PASSED) if name in DROPPED or not os.environ.get(name) for word in ("-u", name)]
    words = ["env", *away, f"PATH={path}", *environ, executable(program), *first, *options]
    # tmux takes a semicolon at the end of a word for the end of its command.
    return [f"{word[:-1]}\\;" if word.endswith(";") else word for word in words]


def open_pane(program, folder, options, prefix=()):
    """Start the agent in a session of its own, or in a window of the tmux that this terminal is in."""
    # tmux reads `#(...)` in the name of a folder as a command.
    end = ["-P", "-F", "#{pane_id} #{socket_path}", "-c", folder.replace("#", "##"), *words_of(program, folder, options)]
    name = f"{program}-{handle_from(find.suggested_name(folder, program)) or 'agent'}"
    where = inside()
    if where:
        # Beside the window of this terminal, which tmux knows by TMUX_PANE. It takes no pane as the target of a new window.
        done = tmux(where, "new-window", "-d", "-a", "-n", name, *end, prefix=prefix)
    else:
        size = shutil.get_terminal_size((120, 40))
        for number in range(1, MAX_NAMES):
            session = name if number == 1 else f"{name}-{number}"
            done = tmux(None, "new-session", "-d", "-s", session, "-x", str(size.columns), "-y", str(size.lines), *end,
                        prefix=prefix)
            if "duplicate session" not in done.stderr:
                break
    identifier, _, socket = done.stdout.strip().partition(" ")
    if done.returncode or not socket:
        raise failed(done, program)
    return Pane(identifier, socket)


# Codex.

def codex_socket():
    return find.own_folder(os.environ, "CODEX_HOME", Path.home() / ".codex") / find.APP_SOCKET


def start_app_server(prefix=()):
    """The page reads Codex through its shared app-server, so one must run before the agent."""
    path = str(codex_socket())
    if join.listens(path):
        return
    if not attend.wait_end(path):
        raise join.Stop(WORDS["old_server"])
    try:
        done = subprocess.run([*prefix, executable("codex"), "app-server", "daemon", "start"],
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=SERVER_SECONDS)
        if prefix and done.returncode:
            raise join.Stop(WORDS["no_server"])
    except (OSError, subprocess.SubprocessError):
        if prefix:
            raise join.Stop(WORDS["no_server"]) from None
    end = time.monotonic() + START_SECONDS
    while not join.listens(path):
        if time.monotonic() > end:
            raise join.Stop(WORDS["no_server"])
        time.sleep(0.1)


# The start.

def look(pane):
    """`(the agent in this pane or None, all agents)`."""
    found, _ = join.named(find.agents())
    return next((agent for agent in found if agent.pane == pane.id and same_path(agent.tmux_socket, pane.socket)), None), found


def first_link(pane, program):
    """Link the new agent. `(line, notes, whether to go on looking)`."""
    try:
        join.Site()
    except FAULTS as error:
        site = str(error)
    else:
        site = None
    end = time.monotonic() + START_SECONDS
    while True:
        agent, found = look(pane)
        # After the look: an agent that ended in between is not taken for one that starts slowly.
        if not is_alive(pane):
            raise join.Stop(WORDS["ended"].format(title=find.PROGRAMS[program], program=program))
        if agent is not None and site is not None:
            return site, "", False
        if agent is not None and agent.conversation is not None:
            return *try_link(agent, found), False
        if agent is not None and agent.reason == find.NOT_NAMED:
            return say("nothing_said", name=agent.name, short=short(agent.name)), "", False
        if time.monotonic() > end:
            return site or WORDS["first"], "", site is None
        time.sleep(0.2)


def look_again(pane):
    """The line of an agent that has its conversation by now, else None."""
    with contextlib.suppress(*FAULTS):
        agent, found = look(pane)
        if agent is not None and agent.conversation is not None:
            return try_link(agent, found)[0]
    return None


def show(pane, program, waiting):
    """Bring the person into the agent. With `waiting`, link it as soon as that is possible."""
    where = inside()
    if where and not same_path(where, pane.socket):
        raise join.Stop(WORDS["other_tmux"].format(program=program))
    if not is_alive(pane):
        raise join.Stop(WORDS["ended"].format(title=find.PROGRAMS[program], program=program))
    tmux(pane.socket, "select-window", "-t", pane.id)
    tmux(pane.socket, "select-pane", "-t", pane.id)
    session = tmux(pane.socket, "display-message", "-p", "-t", pane.id, "#{session_id}").stdout.strip()
    opened, end = None, None
    if where:
        done = tmux(pane.socket, "switch-client", "-t", session)
        if done.returncode:
            raise failed(done, program)
        end = time.monotonic() + WINDOW_SECONDS
    else:
        opened = subprocess.Popen([shutil.which("tmux"), "-S", pane.socket, "attach-session", "-t", session])
    line = None
    while waiting and line is None:
        line = look_again(pane)
        if opened is None:
            if line is not None or time.monotonic() > end or not is_alive(pane):
                break
            time.sleep(LOOK_SECONDS)
        else:
            try:
                opened.wait(LOOK_SECONDS)
                break
            except subprocess.TimeoutExpired:
                pass
    # tmux also gives an error when its last session ended, and that is only the end of the agent.
    if opened is not None and opened.wait() and is_alive(pane):
        raise join.Stop(WORDS["tmux_failed"].format(reason="see above", program=program))
    if waiting and is_alive(pane):
        print(line or WORDS["not_yet"])
    return 0


def start(args):
    program = args.program
    if os.name != "posix":
        raise join.Stop(WORDS["not_here"].format(program=program))
    if not shutil.which("tmux"):
        line = next((line for name, line in INSTALL.items() if shutil.which(name)), "the package manager of this system")
        raise join.Stop(WORDS["no_tmux"].format(line=line))
    if not shutil.which(program):
        raise join.Stop(WORDS["no_program"].format(program=program, title=find.PROGRAMS[program]))
    folder = os.getcwd()
    person = at_terminal() and not join.under_agent()
    found, known = join.named(find.agents())
    running = next((agent for agent in found if agent.program == program and agent.pane and agent.folder
                    and same_path(agent.folder, folder)), None)
    if running is not None:
        pane = Pane(running.pane, running.tmux_socket)
        # One that still asks its first questions cannot be linked yet, so this call goes on looking, as the first did.
        waiting = (running.reason in (find.NO_RECORD, find.OTHER_START, find.NO_THREAD)
                   and join.linked_before(running, known.get(running.pid)) is None)
        line, notes = (WORDS["first"], "") if waiting else try_link(running, found, LOOK_SECONDS)
    else:
        if program == "codex":
            start_app_server()
        pane = open_pane(program, folder, args.options)
        line, notes, waiting = first_link(pane, program)
    print(notes, end="")
    if running is not None and person:
        print(line, flush=True)
        return show(pane, program, waiting)
    for text in (WORDS["inside"], WORDS["leave_window" if inside() else "leave"], WORDS["back"].format(program=program), line):
        print(text, flush=True)
    if not person:
        return 0
    try:
        input(WORDS["enter"])
    except (EOFError, KeyboardInterrupt):
        print("\n" + WORDS["later"].format(program=program))
        return 0
    return show(pane, program, waiting)


def run(args):
    try:
        return start(args)
    except FAULTS as error:
        print(error, file=sys.stderr)
        return 1
