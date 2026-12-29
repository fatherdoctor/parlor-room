"""`parlor-room join`, `leave` and `stop`: one command for one agent, and no power (docs/designs/first-install.md, section 4).

`join` links one agent that runs. The link asks, so the agent waits for the tap of the person at the page, and nothing
here can give that answer: no flag, no question and no variable. Under an agent the command is for that agent only.

The steps are the methods in `Join.STEPS`, in that order. Each one leaves what is right as it is, so a run after one
that broke off goes on from there. `member_files.py` says which files a folder has.

**The helper** is `parlor-room attend ID`. It reads `helper.json` in the folder of the agent, looks for the two stop files
first, and with `"page_decides": true` asks the server before each input. `join` starts it and waits for its sockets.
`units.py` says what keeps it.
When it adds the rule for the member command, it notes that in `rule.json` as `{"file", "rule"}`, and only when the rule
was not there; `leave` takes away a noted rule and no other.

An agent of another account is linked by its own owner with `--site`. `--write` and `--wake` are the owner's yes, so
they need a person at a terminal (`person.py`), and that helper is not told that the page decides.
"""

import contextlib
import hashlib
import itertools
import json
import os
import re
import secrets
import shutil
import signal
import socket
import stat
import subprocess
import sys
import time
from dataclasses import dataclass, replace
from pathlib import Path

from .. import registry, sessions
from ..config_store import ConfigError, read_served_config, validated
from ..registry import at_terminal, suggestion, unique_label
from ..room import cli
from ..site_config import handle_from
from ..terminal_owner import RegisteredGate
from ..transcript import new_place
from . import find, member_files, permission_rule, units
from .claude_permissions import MARK as PERMISSIONS_MARK
from .member_files import POWERS, Record, as_text, make_once, process_of, processes_above, put, records
from .paths import own_folder, owner_folder, socket_folder
from .person import NoPerson, agent_above, need_person
from .powers import ANSWERS
from .words import say, short


PROVIDERS = {"claude": "claude", "codex": "codex", "agy": "gemini", "gemini": "gemini"}
TAG_OPTION = RegisteredGate.tag_option
TAG = re.compile(r"[a-f0-9]{32}")
SWITCHES = {"write": "You can write to it", "wake": "The room can wake it"}
STOPPED = {"write": "messages", "wake": "wakes"}
UNKNOWN = "unknown"  # beside ANSWERS: the server answers and does not know the link
KEEP_VALUE = "keep-token"
REFUSED = "refused"  # the note that the last answer of the page of this account was a refusal
ASK_SECONDS = 5
LEAVE_SECONDS = 2
HELPER_SECONDS = 10
END_SECONDS = 5
SEARCH_SECONDS = 5
MAX_LOGS = 5000
MAX_SOCKET = 107  # The longest path that a Unix socket takes.
WORD_PROMPT = "Press Enter here after sending the phrase there, or Ctrl-D to cancel: "
# What the helper gets of this environment. An agent can have keys of other services in its own.
KEPT = ("PATH", "LANG", "LC_ALL", "XDG_RUNTIME_DIR", "XDG_CONFIG_HOME", "TMUX_TMPDIR", "CLAUDE_CONFIG_DIR", "CODEX_HOME")


class Stop(Exception):
    """A step failed. The text is the sentence for the person."""


def add_arguments(commands):
    join = commands.add_parser("join", help="link one agent that runs; it then waits on the page for Allow")
    join.add_argument("name", metavar="NAME", nargs="?", help="which agent, when more than one runs")
    join.add_argument("--site", metavar="FOLDER", help="for a page of another account: the folder that it gave this account")
    join.add_argument("--socket", metavar="PATH", help="with the first --site: the member socket of that site")
    join.add_argument("--write", action="store_true", help="with --site: as the owner, let that page write to the agent")
    join.add_argument("--wake", action="store_true", help="with --site: as the owner, let its rooms wake the agent")
    leave = commands.add_parser("leave", help="take the link of an agent away; the agent and its folder stay")
    leave.add_argument("name", metavar="NAME", nargs="?", help="which agent, when more than one is linked")
    stop = commands.add_parser("stop", help="let nothing of the page reach an agent, whatever the page says")
    stop.add_argument("name", metavar="NAME")
    stop.add_argument("--write", action="store_true", help="only the messages")
    stop.add_argument("--wake", action="store_true", help="only the wakes")
    stop.add_argument("--off", action="store_true", help="as a person at a terminal, end the stop")


# Which agent.

def named(agents):
    """The agents under the names that `join` gave them, and their records by process number."""
    known = member_files.matched(agents)
    used = {record.name.casefold() for record in known.values()}
    return [replace(agent, name=known[agent.pid].name if agent.pid in known else unique_label(agent.name, used))
            for agent in agents], known


def is_name(wanted, name, identifier=None):
    wanted = wanted.removeprefix("@").casefold()
    return wanted in (name.casefold(), short(name), identifier)


def shown_folder(folder):
    """The working folder for the page: the home folder as `~`, in one line of at most 200 characters."""
    text = folder or "?"
    for home in (str(Path.home()), os.path.realpath(Path.home())):
        if text == home or text.startswith(home + "/"):
            text = "~" + text[len(home):]
            break
    text = "".join(char if char.isprintable() else "?" for char in text).strip()
    return text if len(text) <= registry.MAX_FOLDER else text[:registry.MAX_FOLDER - 1].rstrip() + "…"


def pick(choices, describe, command):
    """The one of several that the person at the terminal names by its number."""
    for number, choice in enumerate(choices, 1):
        print(f"{number}. {describe(choice)}")
    if not at_terminal():
        raise Stop(say("several", command=command))
    while True:
        try:
            answer = input("Which one? Its number: ").strip()
        except EOFError:
            raise Stop(say("several", command=command)) from None
        if answer.isascii() and answer.isdecimal() and 1 <= int(answer) <= len(choices):
            return choices[int(answer) - 1]


def under_agent():
    return agent_above(os.getppid())


def choose_agent(name):
    """The agent to link and all agents that run. Under an agent it is that agent, and no other one is named."""
    found, known = named(find.agents())
    if under_agent():
        above = processes_above()
        own = next((agent for agent in found if above.get(agent.pid) == agent.start_ticks), None)
        if own is None:
            raise Stop(say("own_unknown", command="join"))
        if name and not is_name(name, own.name, getattr(known.get(own.pid), "id", None)):
            raise Stop(say("own_only"))
        return own, found
    if not found:
        raise Stop(say("nobody_runs"))
    fitting = [agent for agent in found
               if not name or is_name(name, agent.name, getattr(known.get(agent.pid), "id", None))]
    if not fitting:
        raise Stop(say("no_agent", name=name))
    if len(fitting) == 1:
        return fitting[0], found
    return pick(fitting, lambda agent: f"{agent.name}: {find.PROGRAMS[agent.program]} in {shown_folder(agent.folder)}",
                "join"), found


def choose_record(name, command, own_only):
    known = records()
    if own_only and under_agent():
        above = processes_above()
        own = next((record for record in known if record.process
                    and above.get(record.process["pid"]) == record.process["start_ticks"]), None)
        if own is None:
            raise Stop(say("own_unknown", command=command))
        if name and not is_name(name, own.name, own.id):
            raise Stop(say("own_only"))
        return own
    if name:
        fitting = [record for record in known if is_name(name, record.name, record.id)]
        if not fitting:
            raise Stop(say("not_linked", name=name))
    else:
        fitting = [record for record in known if record.link is not None]
        if not fitting:
            raise Stop(say("nobody_linked"))
    if len(fitting) == 1:
        return fitting[0]
    return pick(fitting, lambda record: f"{record.name} ({record.id}) in {shown_folder(record.work)}", command)


# The site.

@dataclass(frozen=True)
class Place:
    """Where the link goes, and what the owner of the agent lets the page decide."""

    links: Path
    socket: str  # the member socket of the site
    uid: int  # the account of the server
    grant: registry.Grant | None = None  # None: the site of another account, whose grant cannot be read here
    taken: frozenset = frozenset()  # the IDs of the configuration
    write: bool = True
    wake: bool = True
    page_decides: bool = True
    site: str = ""  # for the commands in the sentences


class Site:
    """The site of this account."""

    def __init__(self):
        # `doctor` looks for the same file.
        from .doctor import default_site
        path, self.text = default_site()
        try:
            self.settings = validated(read_served_config(path), sessions.Settings)
        except (FileNotFoundError, NotADirectoryError):
            raise Stop(say("no_site", site=self.text)) from None
        except (OSError, ConfigError):
            raise Stop(say("bad_site", site=self.text)) from None
        self.socket = self.settings.site.agent_socket
        try:
            self.uid = os.lstat(self.socket).st_uid
        except OSError:
            self.uid = os.stat(path).st_uid  # The server does not run. Its own file says whose it is.
        if self.uid != os.geteuid():
            # The page of another account decides for none of ours.
            raise Stop(say("other_account"))
        self.grants = [grant for grant in self.settings.registry.grants if grant.uid == self.uid]

    def roots(self, provider):
        return [Path(root) for grant in self.grants if provider in grant.providers for root in grant.roots]

    def place(self, agent):
        provider = PROVIDERS[agent.program]
        if not self.grants:
            raise Stop(say("no_grant", name=agent.name, reason="its configuration has no grant for this account"))
        grant = next((grant for grant in self.grants if provider in grant.providers
                      and (provider == "codex" or grant.inside(agent.conversation))), None)
        if grant is None:
            raise Stop(say("no_grant", name=agent.name,
                           reason="the grant of this account does not cover its program and its conversation"))
        links = Path(grant.dir)
        links.mkdir(mode=0o700, parents=True, exist_ok=True)
        return Place(links, self.socket, self.uid, grant, frozenset(self.settings.static_sessions), write=grant.send,
                     site=self.text)


def other_place(args, record):
    """The place of `--site`. The first time the person names the member socket; its owner is the account of the page."""
    links = Path(args.site).expanduser().absolute()
    if not links.is_dir():
        raise Stop(f"{links} is no folder that the page gave this account. See docs/linking-agents.md")
    path = args.socket
    if path is None:
        known = [record.read("member.json")] if record is not None else []
        known.append(member_files.read_private(owner_folder() / "member.json") or {})
        path = next((fields["socket"] for fields in known if isinstance(fields.get("socket"), str)), None)
    if path is None:
        raise Stop(say("site_socket"))
    registry.absolute(path, "The member socket")
    info = os.stat(path)
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid <= 0:
        raise Stop(f"{path} is not the member socket of a site")
    return Place(links, path, info.st_uid, write=args.write, wake=args.wake, page_decides=False)


# The conversation.

def linked_before(agent, record):
    """The transcript in the link of this very process: what the person showed once is not asked again."""
    if record is None or record.link is None or record.process != process_of(agent):
        return None
    path = read_link(record.link).get("transcript")
    return path if isinstance(path, str) and os.path.isfile(path) else None


def logs(folders):
    """Conversation files below these folders, for a program that does not say which one it writes."""
    end, number = time.monotonic() + SEARCH_SECONDS, 0
    for folder in folders:
        for where, _, names in os.walk(folder):
            for name in names:
                if name.endswith(".jsonl") and number < MAX_LOGS:
                    number += 1
                    yield os.path.join(where, name)
            if time.monotonic() > end or number >= MAX_LOGS:
                return


def with_conversation(agent, found, roots):
    """The agent with its conversation: the one that is known, else the file that holds the word the person typed in
    the session of this very agent. A file that only grew is no evidence: another agent at work makes its own longer."""
    path = agent.conversation or linked_before(agent, member_files.matched(found).get(agent.pid))
    if path is None:
        if agent.program == "codex" or under_agent() or not at_terminal():
            raise Stop(say("no_conversation", name=agent.name, short=short(agent.name),
                           reason=agent.reason or find.NOT_NAMED))
        if agent.program == "claude":
            base = find.own_folder(find.environment("/proc", agent.pid), "CLAUDE_CONFIG_DIR", Path.home() / ".claude")
            roots = [base / "projects"]
        elif not roots:
            # With `--site` no grant can be read here. Antigravity and Gemini keep their files below this folder.
            roots = [Path.home() / ".gemini"]
        # A fresh phrase prevents an older message in another session from serving as proof.
        phrase = "link-" + secrets.token_hex(8)
        print(f"Send this phrase in the session of {agent.name}: {phrase}", flush=True)
        try:
            input(WORD_PROMPT)
        except EOFError:
            raise Stop(f"Linking {agent.name} canceled.") from None
        others = {os.path.realpath(other.conversation) for other in found if other.conversation}
        # Walk logs after the prompt so a chat created by the message is seen too.
        candidates = (log for log in logs(roots) if os.path.realpath(log) not in others)
        path = find.said(candidates, phrase)
        if path is None:
            raise Stop(f"No unique conversation of {agent.name} contained the phrase. "
                       f"Run again: parlor-room join {short(agent.name)}")
    if agent.program == "codex":
        return agent
    path = os.path.realpath(path)
    if not os.path.isfile(path) and not new_place(path, os.geteuid()):
        # The server takes a file that comes later only in a folder that is there.
        raise Stop(say("nothing_said", name=agent.name, short=short(agent.name)))
    return replace(agent, conversation=path)


# The helper.

def helper_command(identifier):
    return units.own_command("attend", identifier)


def helper_environment():
    environ = {key: os.environ[key] for key in KEPT if os.environ.get(key)}
    root = str(Path(__file__).resolve().parents[2])
    environ.update(HOME=str(Path.home()), PYTHONPATH=":".join(filter(None, (root, os.environ.get("PYTHONPATH")))))
    own = own_folder()
    if own is not None:
        environ["PARLOR_ROOM_HOME"] = str(own)
    return environ


def running(command):
    """The processes of this account that run this command for this copy. A second copy can have an agent with the same ID;
    its helper is not ours."""
    words, environ = tuple(command[1:]), helper_environment()
    found = []
    for process in find.read_processes("/proc").values():
        if process.uid == os.geteuid() and process.argv[1:] == words:
            theirs = find.environment("/proc", process.pid) or {}
            if all(theirs.get(key, "") == environ.get(key, "") for key in ("HOME", "PARLOR_ROOM_HOME")):
                found.append(process)
    return found


def helpers(identifier):
    return running(helper_command(identifier))


def parents(identifier):
    """The small parents that keep a helper in the background."""
    return running(units.parent_command(identifier))


def end_running(identifier):
    """End the small parent and the helper of this agent. The parent first: it would start the helper again."""
    for look in (parents, helpers):
        for word in (signal.SIGTERM, signal.SIGKILL):
            left = look(identifier)
            for process in left:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(process.pid, word)
            end = time.monotonic() + END_SECONDS
            while left and time.monotonic() < end:
                time.sleep(0.05)
                left = look(identifier)
            if not left:
                break


def end_helper(identifier, for_good=False):
    """End the helper of this agent. A user unit is stopped, and with `for_good` disabled too."""
    units.end_user_unit(identifier, for_good)
    end_running(identifier)


def open_log(record):
    """The log of the helper. Made here, so that it is private whoever writes it."""
    return os.open(record.path("helper.log"), os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)


def start_helper(record):
    """Start the helper in the background under its small parent, away from this terminal and from the agent that may run
    this command."""
    log = open_log(record)
    try:
        subprocess.Popen(units.parent_command(record.id), cwd="/", env=helper_environment(), stdin=subprocess.DEVNULL,
                         stdout=log, stderr=log, start_new_session=True)
    finally:
        os.close(log)


def listens(path):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
        probe.settimeout(1)
        try:
            probe.connect(path)
        except (OSError, ValueError):
            return False
    return True


# tmux.

def tmux(path, *words):
    """What the tmux server of the agent answers. An error of the call is the caller's."""
    if not find.own_socket(path):
        raise OSError("not a tmux server of this account")
    return subprocess.run([shutil.which("tmux") or "tmux", "-S", path, *words], stdin=subprocess.DEVNULL,
                          capture_output=True, timeout=find.TMUX_SECONDS,
                          check=True).stdout.decode("utf-8", "replace").strip()


def present_tag(path):
    return tmux(path, "show-options", "-s", "-q", "-v", TAG_OPTION)


def is_our_tag(notes, path, tag):
    return any(note.get("made") is True and (note.get("tmux_socket"), note.get("tag")) == (path, tag) for note in notes)


# The steps.

def read_link(path):
    """The fields of a link of this account. It is no private file: the account of the page reads it."""
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as source:
            row = json.loads(source.read(registry.MAX_FILE))
    except (OSError, ValueError, RecursionError):
        return {}
    return row if isinstance(row, dict) else {}


def digest_of(record):
    return hashlib.sha256(cli.read_token(str(record.path("token"))).encode()).hexdigest()


class Join:
    """Link one agent. After `run` its folder is `record`."""

    STEPS = ("make_folder", "make_files", "register", "mark", "start", "write_link")

    def __init__(self, agent, found, place):
        self.agent, self.found, self.place = agent, found, place
        self.codex = agent.program == "codex"
        # A Codex message goes through the app-server and needs no pane.
        self.types = self.codex or agent.pane is not None
        # The bridge of a Codex thread is also its way to be read.
        self.helped = self.codex or (self.types and (place.write or place.wake))
        self.record = None
        self.sockets = {}
        self.kind = None  # what the computer has to keep the helper; None: this agent has no helper

    def run(self):
        with member_files.locked():
            for step in self.STEPS:
                getattr(self, step)()
        return self.record

    def make_folder(self):
        self.record = member_files.matched(self.found).get(self.agent.pid) or self.new_record()

    def new_record(self):
        """A new folder. The number of a taken ID also counts when the agent that had it left: its folder stays, and
        the server can still have its answer."""
        base = find.suggested_name(self.agent.folder, self.agent.program)
        name = unique_label(base, {record.name.casefold() for record in records()})
        stem = f"{self.agent.program}-{handle_from(base) or 'agent'}"
        for number in itertools.count(1):
            identifier = stem if number == 1 else f"{stem}-{number}"
            if identifier in self.place.taken or os.path.lexists(self.place.links / f"{identifier}.json"):
                continue
            folder = member_files.agents_folder() / identifier
            try:
                folder.mkdir(mode=0o700)
            except FileExistsError:
                # Only one that broke off before its first file is free. A name with a dot is a half-written file.
                if not member_files.is_private_folder(folder) or any(
                        not name.startswith(".") for name in os.listdir(folder)):
                    continue
            record = Record(folder, identifier, self.agent.program, name, self.agent.folder or "?")
            make_once(record.path("agent.json"), as_text({"id": identifier, "program": record.program, "name": name,
                                                          "folder": record.work}))
            return record

    def make_files(self):
        """The token, and the member file with the process of today. What else the owner put there stays."""
        record = self.record
        member = record.read("member.json")
        link = str(self.place.links / f"{record.id}.json")
        if (record.read("helper.json").get("link"), member.get("socket"), member.get("console_uid")) != (
                link, self.place.socket, self.place.uid):
            # Revoke consent before changing the site. Retire any pending answers before consent can be given again.
            try:
                record.path(PERMISSIONS_MARK).unlink()
            except FileNotFoundError:
                pass
            else:
                end_helper(record.id)
        make_once(record.path("token"), secrets.token_hex(32) + "\n")
        self.write("member.json", {
            "id": record.id, "kind": "local", "token_file": str(record.path("token")), **member,
            "socket": self.place.socket, "console_uid": self.place.uid, "owner_process": process_of(self.agent)})

    def write(self, name, value, *, helper=False):
        if self.record.read(name) == value:
            return
        if helper:
            # Before the file: a run that breaks off in between then finds no helper with the old settings.
            end_helper(self.record.id)
        put(self.record.path(name), value)

    def register(self):
        record = self.record
        if not self.helped:
            end_helper(record.id, for_good=True)
            record.path("session.json").unlink(missing_ok=True)
            # A link for the rooms names a wake socket. Nothing listens there.
            self.sockets = {"wake": str(self.place.links / f"{record.id}-wake")}
            return
        folder = self.sockets_folder()
        if self.codex:
            self.sockets = dict.fromkeys(POWERS, str(folder / f"{record.id}-read"))
        else:
            self.sockets = {power: str(folder / f"{record.id}-{power}") for power in POWERS}
        self.write("session.json", self.bridge() if self.codex else self.terminal(), helper=True)

    def sockets_folder(self):
        """A folder of this account that the grant covers. The one with the conversations comes last."""
        grant, links = self.place.grant, self.place.links
        if grant is None:
            return links
        first = socket_folder()
        roots = sorted(map(Path, grant.roots), key=lambda root: not self.codex
                       and Path(self.agent.conversation).is_relative_to(os.path.realpath(root)))
        for folder in (first, links, *roots):
            if not grant.inside(str(folder)):
                continue
            if folder == first:
                folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            try:
                info = folder.stat()
            except OSError:
                continue
            if (stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o027
                    and len(os.fsencode(folder / f"{self.record.id}-write")) <= MAX_SOCKET):
                return folder
        raise Stop(say("no_grant", name=self.record.name,
                       reason="no folder of its grant can hold the sockets of the helper"))

    def bridge(self):
        """The settings of `codex_read_bridge` for this thread."""
        path = self.record.path
        return {"provider": "codex", "app_socket": self.agent.app_socket, "thread": self.agent.conversation,
                "read_socket": self.sockets["write"], "caller_uid": self.place.uid,
                "send_enable_file": str(path("write.enabled")), "wake_enable_file": str(path("wake.enabled")),
                "stamp_file": str(path("wake.stamp")), "member_file": str(path("member.json"))}

    def terminal(self):
        """The registration of `terminal_owner` for this pane."""
        path, agent = self.record.path, self.agent
        try:
            number, _, session = tmux(agent.tmux_socket, "display-message", "-p", "-t", agent.pane,
                                      "#{pane_pid} #{session_name}").partition(" ")
            holder = member_files.read_stat(int(number))
            if holder is None:
                raise OSError("the pane ended")
            tag = self.tag()
        except (OSError, ValueError, subprocess.SubprocessError):
            raise Stop(say("no_tmux", name=self.record.name, short=short(self.record.name))) from None
        return {"provider": PROVIDERS[agent.program], "owner_tag": tag, "owner_process": process_of(agent),
                "session_name": session or None, "tmux_socket": agent.tmux_socket, "pane": agent.pane,
                "gate_socket": self.sockets["write"], "transcript": agent.conversation,
                "input_lock": str(path("input.lock")), "caller_uid": self.place.uid,
                "automatic": {"pane_pid": int(number), "pane_start_ticks": holder[1],
                              "enable_file": str(path("write.enabled"))}}

    def tag(self):
        """The owner tag of the tmux server. All agents in one server share it, so one that is there stays."""
        where = self.agent.tmux_socket
        notes = [record.read("tag.json") for record in records()]
        tag = present_tag(where)
        if tag:
            if not TAG.fullmatch(tag):
                raise Stop(say("odd_tag", name=self.record.name))
            self.write("tag.json", {"tmux_socket": where, "tag": tag, "made": is_our_tag(notes, where, tag)})
            return tag
        tag = secrets.token_hex(16)
        # The note first: a tag with no note would stay for good.
        self.write("tag.json", {"tmux_socket": where, "tag": tag, "made": True})
        tmux(where, "set-option", "-s", TAG_OPTION, tag)
        print(say("tagged"))
        return tag

    def keeper(self):
        """The mark of `units.py` for `helper.json`, as a dictionary with one key or none."""
        if not self.helped:
            return {}
        self.kind = units.kind(self.record.id)
        return {} if self.kind == units.USER else {units.MARK: units.NOTHING}

    def mark(self):
        """Tell the helper what it serves and who decides, and make the switches that the owner of the agent gave. Where the
        page decides there is none."""
        record, place, path = self.record, self.place, self.record.path
        wake = None
        if self.helped and not self.codex:
            wake = {"registration": str(path("session.json")), "wake_socket": self.sockets["wake"], "caller_uid": place.uid,
                    "enable_file": str(path("wake.enabled")), "stamp_file": str(path("wake.stamp")),
                    "member_file": str(path("member.json"))}
        if record.link not in (None, place.links / f"{record.id}.json"):
            # The link to another site. Only the file that is replaced now knows it, so `leave` could not take it back.
            take_back_link(record)
        self.write("helper.json", {
            "id": record.id, "link": str(place.links / f"{record.id}.json"),
            "registration": str(path("session.json")) if self.helped else None, "wake": wake,
            "member_file": str(path("member.json")), "stop_files": {power: str(path(f"{power}.stopped")) for power in POWERS},
            **({"page_decides": True} if place.page_decides else {}), **self.keeper()}, helper=True)
        for power in POWERS:
            switch = path(f"{power}.enabled")
            if getattr(place, power) and not place.page_decides:
                make_once(switch, "enabled\n")
            else:
                switch.unlink(missing_ok=True)

    def is_served(self):
        # The process too: another program could listen there.
        return bool(helpers(self.record.id)) and all(map(listens, set(self.sockets.values())))

    def start(self):
        if not self.helped:
            return
        if not (self.start_unit() if self.kind == units.USER else self.start_in_background()):
            raise Stop(say("helper_failed", name=self.record.name, log=self.record.path("helper.log")))
        for line in units.advice(self.kind, self.record):
            print(line)

    def comes_back(self):
        """Wait for the sockets of a helper that a unit keeps. Between two starts there is no helper for some seconds. After
        the time nothing is ended: the unit goes on by its own numbers."""
        end = time.monotonic() + units.RESTART_SECONDS + HELPER_SECONDS
        while not self.is_served():
            if time.monotonic() >= end:
                return False
            time.sleep(0.1)
        return True

    def start_unit(self):
        identifier = self.record.id
        if self.is_served() and units.is_kept(identifier):
            units.write_user_unit()
            return True
        # Also a helper that no unit keeps, as an earlier version started it.
        end_helper(identifier)
        os.close(open_log(self.record))
        return units.start_user_unit(identifier) and self.comes_back()

    def start_in_background(self):
        identifier = self.record.id
        if parents(identifier) and self.is_served():
            return True
        end_helper(identifier)
        start_helper(self.record)
        begun, seen = time.monotonic(), False
        while time.monotonic() - begun < HELPER_SECONDS:
            if self.is_served():
                return True
            there = bool(helpers(identifier))
            if seen and not there:
                break  # It ended.
            seen = seen or there
            time.sleep(0.1)
        end_helper(identifier)
        return False

    def write_link(self):
        # The @ name of this record: the screen name that a person gave, and the ID of the program and the folder only when
        # that name gives none. `suggestion` folds it as `default_handle` does, with no "-".
        record, agent, place = self.record, self.agent, self.place
        send = self.types and place.write
        where = {"read_socket": self.sockets["write"]} if self.codex else {
            "transcript": agent.conversation, "pid": agent.pid, "input_socket": self.sockets["write"] if send else None}
        registry.link(place.links, PROVIDERS[agent.program], identifier=record.id, label=record.name, send=send, room={
            "handle": suggestion(record.name, record.id), "token_sha256": digest_of(record),
            "wake_socket": self.sockets["wake"],
            "asks": {"program": agent.program, "folder": shown_folder(agent.folder), "wake": self.types and place.wake}},
            **where)
        # From here on the server says what holds.
        record.path(KEEP_VALUE).unlink(missing_ok=True)


# The answer of the page.

def ask(record, seconds=ASK_SECONDS):
    """What the person at the page answered to this agent: the answer of the verb `powers`. `{"answer": "unknown"}` when
    the server does not know the link, also after a few looks, and None when no server answers."""
    member = cli.load_member(str(record.path("member.json")), shared=True)
    end, heard = time.monotonic() + seconds, False
    # The limit holds also for a server that takes the question and says nothing.
    with contextlib.suppress(cli.NoAnswer), cli._in_time(seconds):
        while True:
            try:
                answer = cli.call(member, "powers")
                if answer.get("answer") in ANSWERS and all(type(answer.get(power)) is bool for power in POWERS):
                    return answer
                heard = True
            except cli.Refused:
                heard = True  # The server reads the links once a second.
            except cli.NoAnswer:
                pass
            if time.monotonic() + 0.5 >= end:
                break
            time.sleep(0.5)
    return {"answer": UNKNOWN} if heard else None


def note_refusal(record, answer):
    """Note in the folder of the agent whether the page refused it, for a `leave` that gets no answer. With no answer, or
    one that does not know the link, the note stays as it is."""
    word = None if answer is None else answer["answer"]
    if word in ("not_now", "taken_back"):
        make_once(record.path(REFUSED), "refused\n")
    elif word in ANSWERS:
        record.path(REFUSED).unlink(missing_ok=True)


def report(record, agent, place):
    """Print the line for the state on the page (section 4.3) and return the exit status."""
    answer = ask(record)
    if place.page_decides:
        note_refusal(record, answer)
    plain = agent.program != "codex" and agent.pane is None
    state = None if answer is None else answer["answer"]
    print(say("server_down", site=place.site) if state is None else say(f"join_{state}", name=record.name))
    if plain:
        print(say("plain_terminal", name=record.name, program=agent.program))
    elif state == "allowed":
        for power, switch in SWITCHES.items():
            # One that the owner of the agent did not give cannot be turned on there.
            if getattr(place, power) and not answer[power]:
                print(say("switch_off", switch=switch))
    return int(state in (None, UNKNOWN))


def run_join(args):
    if args.site is None:
        if args.write or args.wake or args.socket is not None:
            raise Stop("--write, --wake and --socket belong to --site. For an agent of this account the page decides.")
        site = Site()
        agent, found = choose_agent(args.name)
        agent = with_conversation(agent, found, site.roots(PROVIDERS[agent.program]))
        place = site.place(agent)
    else:
        if args.write or args.wake:
            need_person()
        agent, found = choose_agent(args.name)
        place = other_place(args, member_files.matched(found).get(agent.pid))
        agent = with_conversation(agent, found, [])
    record = Join(agent, found, place).run()
    return report(record, agent, place)


# leave.

def take_back_link(record):
    path = record.link
    if path is None:
        return
    try:
        digest = digest_of(record)
    except ValueError:
        digest = None  # The token is gone, so only the ID says whose link it is.
    row = read_link(path)
    if row.get("id") == record.id and digest in (None, row.get("token_sha256")):
        path.unlink(missing_ok=True)


def take_back_sockets(record):
    """The sockets that an ended helper left behind."""
    session = record.read("session.json")
    wake = record.read("helper.json").get("wake")
    for path in (session.get("gate_socket"), session.get("read_socket"),
                 wake.get("wake_socket") if isinstance(wake, dict) else None):
        if isinstance(path, str) and os.path.basename(path).startswith(f"{record.id}-"):
            with contextlib.suppress(OSError):
                info = os.lstat(path)
                if stat.S_ISSOCK(info.st_mode) and info.st_uid == os.geteuid():
                    os.unlink(path)


def take_back_tag(record):
    """Our owner tag goes with the last linked agent of its tmux server."""
    note = record.read("tag.json")
    where, tag = note.get("tmux_socket"), note.get("tag")
    if note.get("made") is True and isinstance(where, str) and isinstance(tag, str):
        others = [other.read("tag.json") for other in records() if other.id != record.id and other.link is not None]
        if not any((other.get("tmux_socket"), other.get("tag")) == (where, tag) for other in others):
            # A server that ended took its options along.
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                if present_tag(where) == tag:
                    tmux(where, "set-option", "-s", "-u", TAG_OPTION)
    record.path("tag.json").unlink(missing_ok=True)


def take_back_rule(record):
    """The rule that the helper added and noted. Without a note the rule is the person's own."""
    note = record.read("rule.json")
    path = permission_rule.settings_path(record.work)
    if (note.get("file"), note.get("rule")) != (path, permission_rule.RULE):
        return
    other = next((other for other in records() if other.id != record.id and other.link is not None
                  and (other.program, other.work) == (record.program, record.work)), None)
    if other is not None:
        # The other agent of this folder needs it still, and takes it back when it leaves.
        put(other.path("rule.json"), note)
    else:
        try:
            gone = remove_rule(record.work)
        except FileNotFoundError:
            gone = True
        except (OSError, ValueError, TypeError, permission_rule.Stays):
            gone = False
        if not gone:
            print(say("rule_stays", path=path))
            return
    record.path("rule.json").unlink(missing_ok=True)


def remove_rule(work):
    """Take the rule out of the settings file with the care of `permission_rule.add`: no link is followed, and a file that
    Claude Code wrote in between is read again. False when it was written again at each try."""
    folder = permission_rule.open_folder(work, make=False)
    try:
        for _ in range(permission_rule.TRIES):
            settings, seen, mode = permission_rule.read(folder)
            allowed = permission_rule.allow_list(settings) or []
            if permission_rule.RULE not in allowed:
                return True
            allowed.remove(permission_rule.RULE)
            if permission_rule.replace(folder, settings, seen, mode):
                return True
        return False
    finally:
        os.close(folder)


def asks_anew(record):
    """Whether the token goes with the link, so that the next `join` asks again. Only a refusal of the page keeps it, also
    the one that `join` noted when the page gives no answer now. So a refusal holds after `leave`."""
    # Save the keep decision before removing the link, so a repeated leave can use it until join writes a new link.
    note = record.path(KEEP_VALUE)
    told = record.read("helper.json")
    if told and "page_decides" not in told:
        make_once(note, "keep\n")
        return False  # The page of another account.
    if record.link is None:
        return not any(map(os.path.lexists, (note, record.path(REFUSED))))
    try:
        answer = ask(record, LEAVE_SECONDS)
    except (ValueError, OSError):
        answer = None
    note_refusal(record, answer)
    if os.path.lexists(record.path(REFUSED)):
        make_once(note, "keep\n")
        return False
    note.unlink(missing_ok=True)
    return True


def run_leave(args):
    record = choose_record(args.name, "leave", own_only=True)
    with member_files.locked():
        anew = asks_anew(record)
        end_helper(record.id, for_good=True)
        take_back_link(record)
        if anew:
            # After the link, which is known by it.
            record.path("token").unlink(missing_ok=True)
        take_back_sockets(record)
        take_back_rule(record)
        take_back_tag(record)
        # `helper.json` last: it knows the path of the link, for a run after one that broke off.
        for name in (*(f"{power}.enabled" for power in POWERS), "session.json", PERMISSIONS_MARK, "helper.json"):
            record.path(name).unlink(missing_ok=True)
        # A unit can have started the helper again in between. Without `helper.json` the next one does not start.
        end_running(record.id)
    print(say("left", name=record.name))
    return 0


# stop.

def run_stop(args):
    if args.off:
        need_person()
    record = choose_record(args.name, "stop", own_only=False)
    chosen = [power for power in POWERS if getattr(args, power)] or POWERS
    for power in chosen:
        if args.off:
            record.path(f"{power}.stopped").unlink(missing_ok=True)
        else:
            make_once(record.path(f"{power}.stopped"), "stopped\n")
    print(say("stop_off" if args.off else "stop_set", name=record.name, short=short(record.name),
              powers=" and ".join(STOPPED[power] for power in chosen)))
    return 0


def run(args):
    try:
        return {"join": run_join, "leave": run_leave, "stop": run_stop}[args.command](args)
    except (Stop, NoPerson, ValueError, OSError) as error:
        print(error, file=sys.stderr)
        return 1
