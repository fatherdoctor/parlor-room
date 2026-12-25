"""`parlor-room doctor`: say what is wrong and which command cures it (docs/designs/first-install.md, section 6).

It needs no running server and changes nothing. It prints no token, no sign-in link and no text of a conversation.
Only `--screen` writes a file, in the folder where it is run.
"""

import http.client
import ipaddress
import json
import os
import re
import secrets
import shlex
import shutil
import socket
import ssl
import subprocess
import sys
import time
import unicodedata
from pathlib import Path
from typing import NamedTuple

from .. import passkeys_command, sessions
from ..config_store import ConfigError, read_served_config, validated
from ..site_config import NO_PASSKEY_NAME, openssl_is_fit, passkeys_missing
from . import find, member_files
from .paths import own_folder, site_file
from .words import say, short


DEFAULT_CONFIG = "~/.config/parlor-room/config.json"
SERVICE_FILE = "~/.config/systemd/user/parlor-room.service"
ANSWER_SECONDS = 2
FREE, OURS, OTHER = "free", "ours", "other"
# The answers of `Links.helper`.
RUNS, RESTARTED, STRANGE_SCREEN = "runs", "restarted", "strange_screen"
# Beside the powers in the answers of `Links.powers`: the owner's stop file for messages, and the states of an agent that
# the person at the page did not allow, each with its sentence.
STOPPED = "stopped"
WAITING = {"asks": "waits", "not_now": "join_not_now", "taken_back": "join_taken_back"}
MAX_STATUS = 64 * 1024


class Line(NamedTuple):
    check: str
    sentence: str | None = None  # None: ok.
    fault: bool = True  # False with a sentence: a note, which leaves the exit status alone.


class Links:
    """What `join` left for the agents that run, and what the helper and the server say of it. None means "nothing to
    say", as for an agent that is not linked."""

    def __init__(self, agents=()):
        # `join` looks for the site with `default_site` of this file.
        from . import join
        self.join = join
        self.records = {pid: record for pid, record in member_files.matched(agents).items() if record.link is not None}
        self.answers = {}

    def helper(self, agent):
        """RUNS, RESTARTED (the helper belongs to an earlier process, or it ended) or STRANGE_SCREEN."""
        record = self.records.get(agent.pid)
        if record is None:
            return None
        if record.process != member_files.process_of(agent):
            return RESTARTED
        if record.read("helper.json").get("registration") is None:
            return None  # It is only read, and that needs no helper.
        if not self.join.helpers(record.id):
            return RESTARTED
        gate = record.read("session.json").get("gate_socket")
        return STRANGE_SCREEN if isinstance(gate, str) and is_strange(gate) else RUNS

    def answer(self, record):
        """The answer of the page, asked once: a second question could get another one."""
        if record.id not in self.answers:
            self.answers[record.id] = self.join.ask(record, ANSWER_SECONDS)
        return self.answers[record.id]

    def powers(self, agent):
        """The powers that a person gave, as a set of words; "write" is the one for messages from the page. Beside them the
        set can hold STOPPED, and the state of an agent that is not allowed: one of WAITING."""
        record = self.records.get(agent.pid)
        if record is None:
            return None
        try:
            answer = self.answer(record)
        except ValueError:
            return None  # `member` says it.
        if answer is None or answer["answer"] == self.join.UNKNOWN:
            return None
        found = {power for power in member_files.POWERS if answer[power]}
        if answer["answer"] in WAITING:
            found.add(answer["answer"])
        if record.stopped("write"):
            found.add(STOPPED)
        return found

    def member(self, agent):
        """An empty text when the agent's member command works, else the reason, with no token and no text of a room."""
        record = self.records.get(agent.pid)
        if record is None:
            return None
        try:
            answer = self.answer(record)
        except ValueError:
            return "its member file or its token cannot be used"
        if answer is None:
            return None  # The line of the server says it.
        return "the page does not take its link" if answer["answer"] == self.join.UNKNOWN else ""


def is_strange(path):
    """Whether the gate of a terminal says two times that it does not know the screen: once can be a moment between two
    screens. A gate that does not answer us says nothing."""
    for wait in (0.5, 0):
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
                channel.settimeout(ANSWER_SECONDS)
                channel.connect(path)
                channel.sendall(json.dumps({"type": "status", "id": secrets.token_hex(16)}).encode() + b"\n")
                with channel.makefile("rb") as source:
                    answer = json.loads(source.readline(MAX_STATUS))
        except (OSError, ValueError, RecursionError):
            return False
        if not isinstance(answer, dict) or answer.get("reason") != "unknown":
            return False
        time.sleep(wait)
    return True


def default_site():
    """The configuration when no path was given, and how a command names it. A second copy is named too: without its path
    a command, or the user service, would be that of the everyday one."""
    own, path = own_folder(), site_file()
    # `setup` and `serve` take `site.json`. A site from before has the other name.
    before = own / "config.json" if own else Path(DEFAULT_CONFIG).expanduser()
    if before.exists() and not path.exists():
        path = before
    return path, f" {shlex.quote(str(path))}" if own else ""


def add_arguments(commands):
    doctor = commands.add_parser("doctor", help="say what is wrong and which command cures it; it changes nothing")
    doctor.add_argument("config", type=Path, nargs="?",
                        help=f"the configuration (default: ~/.config/parlor-room/site.json, else {DEFAULT_CONFIG})")
    doctor.add_argument("--screen", metavar="NAME",
                        help="write the frame of this agent's screen to a file, with every letter and digit masked")


def ask_port(settings, address):
    """Who holds the site's port at one address. The question carries no token; our server refuses it in words of
    its own."""
    try:
        channel = socket.create_connection((str(address), settings.port), timeout=ANSWER_SECONDS)
    except OSError:
        return FREE
    try:
        own = ipaddress.ip_address(channel.getsockname()[0])
        if not any(own in network for network in settings.clients):
            return OURS  # The site does not answer its own computer, so nothing more can be asked.
        if settings.certificate:
            # Only who answers is asked and nothing secret is sent, so the certificate needs no check.
            context = ssl.create_default_context()
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
            channel = context.wrap_socket(channel)
        host = min(settings.hosts)
        connection = http.client.HTTPConnection(host)
        connection.sock = channel
        connection.request("GET", "/api/sessions", headers={"Host": host})
        return OURS if b"Parlor Room" in connection.getresponse().read(4096) else OTHER
    except (OSError, ValueError, http.client.HTTPException):
        return OTHER
    finally:
        channel.close()


def free_port(port):
    for candidate in range(port + 1, min(port + 11, 65536)):
        try:
            socket.create_connection(("127.0.0.1", candidate), timeout=ANSWER_SECONDS).close()
        except OSError:
            return candidate
    return port + 1 if port < 65535 else 8447


def port_lines(settings, site):
    answers = {ask_port(settings, address) for address in settings.binds}
    if OTHER in answers:
        # One line for both checks: "Run: parlor-room serve" would fail on this port.
        return [Line("port", say("port_taken", site=site, port=settings.port, free=free_port(settings.port)))]
    down = None
    if FREE in answers:
        service = not site and Path(SERVICE_FILE).expanduser().exists()
        down = say("service_down") if service else say("server_down", site=site)
    return [Line("server", down), Line("port")]


def sign_in_lines(settings, site):
    """What sign-in with passkeys needs. In link mode it is a note: the site works without them."""
    mode = settings.access.mode()
    if mode == "link":
        missing = passkeys_command.readiness(settings)[1]
        return [Line("sign-in", missing or say("passkeys_off", site=site), fault=False)]
    if mode != "passkey":
        return []  # An access file that is not trusted: nothing can be said of it.
    lines = [Line("sign-in, name", say("no_name", site=site) if passkeys_missing(settings.site) == NO_PASSKEY_NAME else None)]
    sign_in = settings.site.sign_in
    if sign_in is not None:
        path = sign_in.openssl
        fit = openssl_is_fit(path) and passkeys_command.openssl_proves(path)
        lines.append(Line("sign-in, openssl", None if fit else say("openssl_fails", path=path)))
    return [*lines, Line("sign-in, change of name", say("name_change", site=site), fault=False)]


def browser_line(settings, site):
    """In passkey mode: whether each enabled owner has a passkey. In link mode: whether a browser is signed in."""
    if settings.access.mode() == "passkey":
        record = settings.access.accounts()
        owners = [row for row in record["accounts"] if row["enabled"] and row["role"] == "owner"]
        having = {row["account"] for row in record["passkeys"]}
        without = next((row["id"] for row in owners if row["id"] not in having), None)
        if without is None:
            return Line("browser")
        if site:
            site = f"{site} {settings.site.sign_in.origin if settings.site.sign_in else ''}".rstrip()
        # With more than one owner, `key` has to be told which one.
        return Line("browser", say("no_passkey", site=site) + (f" --account {without}" if len(owners) > 1 else ""))
    try:
        signed_in = bool(settings.access.valid_sessions(settings.access.read()))
    except OSError:
        signed_in = False
    if site:
        # With a path, `key` also needs the address of the site.
        site = f"{site} {settings.scheme}://{min(settings.hosts)}"
    return Line("browser", None if signed_in else say("no_browser", site=site))


def folder_lines(settings):
    files = [settings.access.path, *(room.database for room in settings.rooms), settings.wake_ledger]
    lines = []
    for folder in dict.fromkeys(Path(path).parent for path in files if path):
        try:
            shared = os.stat(folder).st_mode & 0o077
        except OSError:
            continue  # It does not exist yet; the program makes it private.
        if shared:
            lines.append(Line("folders", say("open_folder", folder=shlex.quote(str(folder)))))
    return lines or [Line("folders")]


def site_lines(path, site):
    try:
        settings = validated(read_served_config(path), sessions.Settings)
    except (FileNotFoundError, NotADirectoryError):
        return [Line("site", say("no_site", site=site))]
    except (OSError, ConfigError):
        return [Line("site", say("bad_site", site=site or f" {shlex.quote(str(path))}"))]
    lines = [Line("site"), *port_lines(settings, site), *sign_in_lines(settings, site), browser_line(settings, site),
             *folder_lines(settings)]
    if not settings.certificate:
        lines += [Line("address", say("open_site", address=address))
                  for address in settings.binds if not address.is_loopback]
    return lines


def full_path():
    script = Path(__file__).resolve().parents[2] / find.COMMAND
    return shutil.which(find.COMMAND) or (str(script) if script.is_file() else f"{sys.executable} -m parlor_room")


def command_line(found):
    missing = any(agent.has_command is False for agent in found)
    return Line("command", say("full_path", path=full_path()) if missing else None, fault=False)


def agent_lines(agent, links):
    name = agent.name
    helper = links.helper(agent)
    if helper == RESTARTED:
        # `join` renews the rest too, so the other checks would only repeat this one.
        return [Line(f"{name}, helper", say("restarted", name=name))]
    lines = []
    if helper is not None:
        lines.append(Line(f"{name}, helper"))
        strange = say("strange_screen", name=name, short=short(name)) if helper == STRANGE_SCREEN else None
        lines.append(Line(f"{name}, screen", strange))
    powers = links.powers(agent)
    if powers is not None:
        waits = next((sentence for state, sentence in WAITING.items() if state in powers), None)
        lines.append(Line(f"{name}, allowed", say(waits, name=name) if waits else None))
        check = f"{name}, messages"
        # A Codex message goes through the app-server and needs no pane.
        if agent.pane is None and agent.program != "codex":
            lines.append(Line(check, say("plain_terminal", name=name, program=agent.program)))
        elif STOPPED in powers:
            lines.append(Line(check, say("stopped", name=name, short=short(name))))
        elif not waits:  # Before "Allow" the switches say nothing.
            lines.append(Line(check, None if "write" in powers else say("no_messages", name=name)))
    reason = links.member(agent)
    if reason is not None:
        sentence = say("no_member", name=name, reason=" ".join(reason.split()).rstrip(".")) if reason else None
        lines.append(Line(f"{name}, rooms", sentence))
    return lines


def frame(text):
    """The screen without its words. Lines, signs and the prompt sign stay where they are, so a report shows what the
    screen check sees. A draft behind the prompt sign is text of a person, so it is masked like the rest."""
    def mask(char):
        if char == "\n":
            return char
        kind = unicodedata.category(char)[0]
        if kind in "LM":
            return "xx" if unicodedata.east_asian_width(char) in "WF" else "x"
        return {"N": "0", "C": ""}.get(kind, char)
    return "".join(map(mask, text))


def capture(agent):
    """The visible screen of the agent's pane, or None when it cannot be read."""
    try:
        result = subprocess.run([shutil.which("tmux") or "tmux", "-S", agent.tmux_socket, "capture-pane", "-p", "-t",
                                 agent.pane], stdin=subprocess.DEVNULL, capture_output=True, timeout=find.TMUX_SECONDS)
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.decode("utf-8", "replace") if result.returncode == 0 else None


def write_new(stem, text):
    """Write a private file in this folder and return its path. It never replaces one."""
    number = 1
    while True:
        path = Path.cwd() / (f"{stem}.txt" if number == 1 else f"{stem}-{number}.txt")
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            number += 1
            continue
        with os.fdopen(descriptor, "w", encoding="utf-8") as target:
            target.write(text)
        return path


def write_screen(wanted, found):
    wanted = wanted.removeprefix("@")
    agent = next((agent for agent in found
                  if wanted.casefold() in (agent.name.casefold(), short(agent.name))), None)
    if agent is None:
        print(say("no_agent", name=wanted))
        return 1
    if agent.pane is None:
        print(say("plain_terminal", name=agent.name, program=agent.program))
        return 1
    screen = capture(agent)
    if screen is None:
        print(say("no_agent", name=wanted))
        return 1
    stem = re.sub(r"[^a-z0-9-]", "", short(agent.name)) or "agent"
    try:
        path = write_new(f"parlor-room-screen-{stem}", frame(screen))
    except OSError as error:
        print(f"parlor-room: The file cannot be written here: {error.strerror}")
        return 1
    print(say("screen_written", name=agent.name, path=path))
    return 0


def run(args, *, links=None, agents=find.agents):
    """Print one line for each check and return the exit status: 0 when all are ok."""
    from .join import named
    try:
        # A path that the person gave belongs in every command that we name.
        config, site = default_site() if args.config is None else (args.config, f" {shlex.quote(str(args.config))}")
        # Under the names that `join` gave them: a command that we name takes these.
        found, _ = named(agents())
    except ValueError as error:
        print(error)
        return 1
    if args.screen is not None:
        return write_screen(args.screen, found)
    lines = site_lines(config, site)
    lines.append(command_line(found))
    links = links or Links(found)
    for agent in found:
        lines += agent_lines(agent, links)
    for line in lines:
        print(line.sentence or f"ok: {line.check}")
    return int(any(line.sentence and line.fault for line in lines))
