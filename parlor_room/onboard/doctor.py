"""`parlor-room doctor`: say what is wrong and which command cures it (docs/designs/first-install.md, section 6).

It needs no running server and changes nothing. It prints no token, no sign-in link and no text of a conversation.
Only `--screen` writes a file, in the folder where it is run.
"""

import http.client
import ipaddress
import json
import os
import re
import shlex
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import time
import unicodedata
from pathlib import Path
from typing import NamedTuple

from .. import link_health, passkeys_command, registry, sessions
from ..config_store import ConfigError, last_good_path, read_served_config, validated
from ..site_config import NO_PASSKEY_NAME, openssl_is_fit, passkeys_missing
from . import claude_permissions, find, member_files, permission_rule, rule_prompt, units
from .paths import own_folder, site_file
from .words import say, short


DEFAULT_CONFIG = "~/.config/parlor-room/config.json"
SERVICE_FILE = "~/.config/systemd/user/parlor-room.service"
ANSWER_SECONDS = 2
FREE, OURS, OTHER, UNVERIFIED = "free", "ours", "other", "unverified"
# A listener at the site's port that the site could not ask: it may belong to another program, so the person checks.
UNCHECKED_PORT = ("Port {port} is held by a program that Parlor Room cannot check. "
                  "To see which one holds it, run: ss -ltnp")
# The unit of the server, which `setup` writes, and the unit of each helper, which `join` writes, name the Python that
# runs them and the folder of the package. When one of the two is another one than that of this command, or is gone, the
# cure rewrites both. `wizard.py` compares too, before it takes a running server for done. The first line of each unit
# says who made it; a unit without one stays as it is.
UNIT_MARKS = ("# Made by parlor-room setup.", "# Made by parlor-room.")
UNIT_CURE = ("To cure it, run ./parlor-room setup from this folder, then ./parlor-room join for each agent. "
             "After that, ./parlor-room doctor says whether a helper still runs from the old folder.")
UNIT_OTHER = "The unit {path} runs from {folder}, and this command runs from another folder. " + UNIT_CURE
UNIT_GONE = "The unit {path} runs from {folder}, which is no longer there. " + UNIT_CURE
PYTHON_OTHER = "The unit {path} runs with {python}, and this command runs with another Python. " + UNIT_CURE
PYTHON_GONE = "The unit {path} runs with {python}, which is no longer there. " + UNIT_CURE
# `join` leaves a helper that answers as it is, so one that began before its unit was made anew goes on as it began.
HELPER_OLD = ("The helper {unit} still runs from {folder} with {python}, and its unit names this folder already. "
              "To start it again from this folder, run: systemctl --user restart {unit}")
# A Claude Code session that was switched on for page answers before an update keeps the settings file that it was given
# then, and that file holds the tools of that day: a question and a plan have no entry in it, so they stay in the
# terminal. The check is the one that `claude_permissions.status_of` makes: the mark is on, and the file names another
# list than the tools of this version. The cure is the two commands that `permissions on` itself prints: it writes the
# file anew, and then that one session must be started again with it.
PERMISSIONS_OLD = ("{name} was switched on for page answers, but its settings file holds no entry for a question or a "
                   "plan, so they stay in the terminal. Run parlor-room permissions on {short} once more, then start "
                   "that one session again in the same pane with: claude --continue --settings {path}")
# The answers of `Links.helper`, beside the words of `link_health.SENTENCES`. UNSEEN: it runs, and no gate answers us.
RUNS, UNSEEN, RESTARTED, FAILED, STRANGE_SCREEN = "runs", "unseen", "restarted", "failed", "strange_screen"
# Beside the powers in the answers of `Links.powers`: the owner's stop file for messages, and the states of an agent that
# the person at the page did not allow, each with its sentence.
STOPPED = "stopped"
WAITING = {"asks": "waits", "not_now": "join_not_now", "taken_back": "join_taken_back"}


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
        """RESTARTED (no helper runs), FAILED (its unit gave up), or what the gate of the helper that runs says: RUNS,
        UNSEEN, STRANGE_SCREEN or a word of `link_health.SENTENCES`. A helper finds an agent that was started again by
        itself, so another process is no fault while a helper runs."""
        record = self.records.get(agent.pid)
        if record is None:
            return None
        if record.read("helper.json").get("registration") is None:
            # It is only read, and that needs no helper. So nothing links its new process either.
            return None if record.process == member_files.process_of(agent) else RESTARTED
        if not self.join.helpers(record.id):
            return FAILED if unit_failed(record.id) else RESTARTED
        gate = record.read("session.json").get("gate_socket")
        if not isinstance(gate, str):
            return UNSEEN
        word = link_health.look("gate", gate, os.geteuid())
        if word == link_health.UNKNOWN:
            return STRANGE_SCREEN if is_strange(gate, os.geteuid()) else RUNS
        return word or (RUNS if self.is_answered(record) else UNSEEN)

    @staticmethod
    def is_answered(record):
        """Whether the page runs as this account. A helper answers the account of its page and no other."""
        return record.read("member.json").get("console_uid") == os.geteuid()

    def ask_socket(self, record, kind, path):
        """An empty text when nothing is wrong, a word of `link_health.SENTENCES`, or None: nothing to say."""
        if not isinstance(path, str):
            return None
        return link_health.look(kind, path, os.geteuid()) or ("" if self.is_answered(record) else None)

    def wake(self, agent):
        """What the wake socket of the helper says, as `ask_socket`."""
        record = self.records.get(agent.pid)
        wake = None if record is None else record.read("helper.json").get("wake")
        return self.ask_socket(record, "wake", wake.get("wake_socket")) if isinstance(wake, dict) else None

    def bridge(self, agent):
        """What the bridge of a Codex agent says, as `ask_socket`."""
        record = self.records.get(agent.pid)
        return None if record is None else self.ask_socket(record, "bridge", record.read("session.json").get("read_socket"))

    def kept(self, agent):
        """What `join` said about the place that keeps the helper, as sentences."""
        record = self.records.get(agent.pid)
        told = {} if record is None else record.read("helper.json")
        if told.get("registration") is None:
            return []
        if told.get(units.MARK) == units.NOTHING:
            return [say("nothing_keeps")]
        return units.advice(units.USER, record) if units.is_enabled(record.id) else []

    def rule(self, agent):
        """The sentence when the helper cannot add the rule for the member command of a Claude Code agent, else None."""
        record = self.records.get(agent.pid)
        # The folder of the record: there the helper adds it.
        return None if record is None or record.program != "claude" else permission_rule.fault(record.work)

    def answers_old(self, agent):
        """The sentence when a Claude Code agent was switched on for page answers while its settings file held another
        list of tools than this version, so that a question and a plan stay in the terminal, else None."""
        record = self.records.get(agent.pid)
        if (record is None or record.program != "claude"
                or not os.path.lexists(record.path(claude_permissions.MARK))
                or claude_permissions.named_tools(record) == set(claude_permissions.TOOLS)):
            return None
        return PERMISSIONS_OLD.format(name=agent.name, short=short(agent.name),
                                      path=shlex.quote(str(record.path(claude_permissions.SETTINGS))))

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


def is_strange(path, uid):
    """Whether a gate that just did not know its screen says so a second time: once can be a moment between two
    screens."""
    time.sleep(0.5)
    return link_health.look("gate", path, uid) == link_health.UNKNOWN


def unit_failed(identifier):
    """Whether the unit of the helper gave up. It only asks."""
    return units.is_enabled(identifier) and units.succeeds("systemctl", "--user", "is-failed", units.instance(identifier))


def away_line(name, check, word):
    """The line of one look: the sentence that the row of the page has for this word, or ok without a word."""
    sentence = say("away", name=name, sentence=link_health.SENTENCES[word]) if word else None
    return Line(f"{name}, {check}", sentence)


def default_site():
    """The configuration when no path was given, and how a command names it. A second copy is named too: without its path
    a command, or the user service, would be that of the everyday one."""
    own, path = own_folder(), site_file()
    # `setup` and `serve` take `site.json`. A site from before has the other name.
    before = own / "config.json" if own else Path(DEFAULT_CONFIG).expanduser()
    if before.exists() and not path.exists():
        return before, f" {shlex.quote(str(before))}"
    return path, f" {shlex.quote(str(path))}" if own else ""


def add_arguments(commands):
    doctor = commands.add_parser("doctor", help="say what is wrong and which command cures it; it changes nothing")
    doctor.add_argument("config", type=Path, nargs="?",
                        help=f"the configuration (default: ~/.config/parlor-room/site.json, else {DEFAULT_CONFIG})")
    doctor.add_argument("--screen", metavar="NAME",
                        help="write the frame of this agent's screen to a file, with every letter and digit masked")


def listening_sockets(address, port):
    """Linux records TCP listeners by address, port and socket inode."""
    address = ipaddress.ip_address(address)
    table = "tcp6" if address.version == 6 else "tcp"
    words = struct.unpack("=" + "I" * (len(address.packed) // 4), address.packed)
    endpoint = "".join(f"{word:08X}" for word in words) + f":{port:04X}"
    try:
        rows = Path("/proc/net", table).read_text().splitlines()[1:]
    except OSError:
        return set()
    return {f"socket:[{fields[9]}]" for row in rows if len(fields := row.split()) > 9
            and fields[1] == endpoint and fields[3] == "0A" and fields[9] != "0"}


def serves_site(process, path):
    argv = process.argv
    if len(argv) < 4 or argv[-2] != "serve" or not Path(argv[0]).name.startswith("python"):
        return False
    launcher = argv[1:-2]
    module = launcher[-2:] == ("-m", "parlor_room") and set(launcher[:-2]) <= {"-s", "-P", "-B", "-I", "-u"}
    if not module and not (len(launcher) == 1 and Path(launcher[0]).name == find.COMMAND):
        return False
    config = Path(argv[-1])
    if not config.is_absolute():
        folder = find.working_folder("/proc", process.pid)
        if folder is None:
            return False
        config = Path(folder) / config
    try:
        return config.samefile(path)
    except OSError:
        return False


def owns_listener(address, port, path):
    """Identify the listener locally when the site's network gate prevents an HTTP answer."""
    sockets = listening_sockets(address, port)
    if not sockets:
        return False
    for process in find.read_processes("/proc").values():
        if process.uid != os.geteuid() or not serves_site(process, path):
            continue
        try:
            for descriptor in Path("/proc", str(process.pid), "fd").iterdir():
                try:
                    sockets.discard(os.readlink(descriptor))
                except OSError:
                    continue  # The process can close a descriptor while we look.
        except OSError:
            continue
        if not sockets:
            return True
    return False


def ask_port(settings, address, *, path=None):
    """Who holds the site's port at one address: FREE, OURS, OTHER or UNVERIFIED. The question carries no token; our
    server refuses it in words of its own."""
    try:
        channel = socket.create_connection((str(address), settings.port), timeout=ANSWER_SECONDS)
    except OSError:
        return FREE
    try:
        own = ipaddress.ip_address(channel.getsockname()[0])
        if not any(own in network for network in settings.clients):
            if path is not None and owns_listener(address, settings.port, path):
                return OURS
            return UNVERIFIED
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


def server_down(site, *, implicit):
    if implicit and own_folder() is None and Path(SERVICE_FILE).expanduser().exists():
        return say("service_down")
    return say("server_down", site=site)


def port_lines(settings, path, site, *, implicit):
    answers = {ask_port(settings, address, path=path) for address in settings.binds}
    if UNVERIFIED in answers:
        # A listener that was not verified counts as another program's port, and no running room is reported.
        return [Line("port", UNCHECKED_PORT.format(port=settings.port))]
    if OTHER in answers:
        return [Line("port", say("port_taken", path=shlex.quote(str(path)), port=settings.port))]
    down = server_down(site, implicit=implicit) if FREE in answers else None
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


def checkout():
    """The folder of the checkout that runs this command: the folder that holds the package, as a unit names it."""
    return str(Path(__file__).resolve().parents[2])


def unit_files():
    """The unit files of the copy that runs this command: the one of the server, when that is not a second copy, and
    each helper unit whose name the agents folder of that copy gives."""
    try:
        # The one name of the service belongs to the everyday copy, which alone writes it, and a second copy has no
        # user service (docs/two-copies.md). A helper unit stands under the name that its own copy gives.
        if own_folder() is None:
            yield Path(SERVICE_FILE).expanduser()
        yield from sorted(units.user_folder().glob(f"{units.stem()}@*.service"))
    except ValueError:
        return  # A PARLOR_ROOM_HOME that cannot be used names no copy, so no unit is compared here.


def unit_folder(text):
    """The folder of the package that a unit names, or None when it names none. The words of an `Environment=` line
    are quoted, and the first entry of `PYTHONPATH` is the folder of the package."""
    for line in text.splitlines():
        if not line.startswith("Environment="):
            continue
        try:
            words = shlex.split(line[len("Environment="):].replace("%%", "%"))  # As `wizard.service_word` writes it.
        except ValueError:
            continue  # A quote that never ends: this line says nothing that can be used.
        for word in words:
            if word.startswith("PYTHONPATH="):
                return word[len("PYTHONPATH="):].split(os.pathsep, 1)[0] or None
    return None


def unit_python(text):
    """The Python that a unit names, the first word of its command, or None when it names none."""
    line = next((line for line in text.splitlines() if line.startswith("ExecStart=")), "")
    try:
        return next(iter(shlex.split(line[len("ExecStart="):].replace("%%", "%").replace("$$", "$"))), None)
    except ValueError:
        return None


def made_unit(path):
    """The text of a unit that Parlor Room made, or None: no unit, one that cannot be read, or one of another program."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    return text if text.startswith(UNIT_MARKS) else None


def is_this_folder(folder):
    return os.path.realpath(folder) == os.path.realpath(checkout())


def python_place(path):
    """The Python behind a path, and the virtual environment that the path belongs to, or None. The Python of a virtual
    environment is mostly a link to that of the system, so the file alone does not tell two of them apart."""
    folder = Path(os.path.abspath(path)).parent
    home = next((place for place in (folder, folder.parent) if (place / "pyvenv.cfg").is_file()), None)
    return os.path.realpath(path), home and os.path.realpath(home)


def is_this_python(path):
    return python_place(path) == python_place(sys.executable)


def unit_lines(paths=None):
    """One line for each unit of this copy that Parlor Room made and that runs another folder or another Python than this
    command, or one that is gone: it names the old one and the cure that makes the units of this folder. A unit of
    another program is left alone. Of a unit that names no folder only the Python is compared."""
    lines = []
    for path in unit_files() if paths is None else paths:
        text = made_unit(path)
        if text is None:
            continue
        folder, python = unit_folder(text), unit_python(text)
        if folder is not None and (not os.path.exists(folder) or not is_this_folder(folder)):
            sentence = UNIT_OTHER if os.path.exists(folder) else UNIT_GONE
        elif python and (not os.path.exists(python) or not is_this_python(python)):
            sentence = PYTHON_OTHER if os.path.exists(python) else PYTHON_GONE
        else:
            continue
        lines.append(Line("units", sentence.format(path=path, folder=folder, python=python)))
    return lines


def running_lines():
    """One line for each helper that still runs from another folder or Python although its unit is right. While the unit
    itself is old, a new start would take the old folder again, so `unit_lines` speaks first."""
    from . import join  # `join` looks for the site with `default_site` of this file.
    path, lines = units.user_file(), []
    if made_unit(path) is None or unit_lines([path]):
        return lines
    for record in member_files.records():
        if not units.is_enabled(record.id):
            continue  # No unit keeps this helper.
        for process in join.helpers(record.id):
            folder = (find.environment("/proc", process.pid) or {}).get("PYTHONPATH", "").split(os.pathsep, 1)[0]
            # Without a folder the process ended, or cannot be read: nothing can be said of it.
            if folder and not (is_this_folder(folder) and is_this_python(process.argv[0])):
                lines.append(Line("units", HELPER_OLD.format(unit=units.instance(record.id), folder=folder,
                                                             python=process.argv[0])))
    return lines


def site_lines(path, site, *, implicit):
    try:
        settings = validated(read_served_config(path), sessions.Settings)
    except (FileNotFoundError, NotADirectoryError):
        return [Line("site", say("lost_site" if last_good_path(path).exists() else "no_site", site=site))]
    except (OSError, ConfigError):
        return [Line("site", say("bad_site", site=site or f" {shlex.quote(str(path))}"))]
    lines = [Line("site"), *port_lines(settings, path, site, implicit=implicit), *sign_in_lines(settings, site),
             browser_line(settings, site), *folder_lines(settings)]
    if not settings.certificate:
        lines += [Line("address", say("open_site", address=address))
                  for address in settings.binds if not address.is_loopback]
    return lines + hand_lines(settings)


def hand_lines(settings):
    """The agents that were linked with `link`. Only the site knows where their links lie. The files are read here and not
    by the registry of the site, which would write records."""
    lines = []
    if not hasattr(socket, "SO_PEERCRED"):
        return lines  # No helper can be asked on this system.
    for grant in settings.registry.grants:
        if not registry.safe_folder(grant):
            continue
        try:
            files = sorted(filter(registry.FILE_NAME.fullmatch, os.listdir(grant.dir)))
        except OSError:
            continue
        for file in files[:registry.MAX_FILES]:
            lines += hand_link_lines(grant, file)
    return lines


def hand_link_lines(grant, file):
    """The lines of one link, or none for a link of `join`, which has `asks`."""
    name = file.removesuffix(".json")
    try:
        raw = json.loads(registry.read_file(grant, os.path.join(grant.dir, file)) or b"")
        if isinstance(raw, dict) and "asks" in raw:
            return []
        # Its process and its sockets can be gone: the looks say that better.
        row = registry.verify(grant, raw, away=True)
    except (ValueError, TypeError, KeyError, OSError, RecursionError):
        return [Line(f"{name}, link", say("bad_link", name=name))]
    name = row["label"] or name
    lines = []
    for kind, path, _ in link_health.helpers(row):
        word = link_health.look(kind, path, grant.uid)
        if word == link_health.UNKNOWN:
            strange = is_strange(path, grant.uid)
            lines.append(Line(f"{name}, {kind}", say("strange_by_hand", name=name) if strange else None))
        else:
            lines.append(away_line(name, kind, word))
    gone = None
    if not any(line.sentence for line in lines):
        # No helper writes a new process into such a link, so the page takes it only while the one that it names lives.
        try:
            registry.verify(grant, raw)
        except ValueError:
            gone = link_health.NONE
    return [away_line(name, "link", gone), *lines]


def full_path():
    script = Path(__file__).resolve().parents[2] / find.COMMAND
    return shutil.which(find.COMMAND) or (str(script) if script.is_file() else f"{sys.executable} -m parlor_room")


def command_line(found):
    missing = any(agent.has_command is False for agent in found)
    return Line("command", say("full_path", path=full_path()) if missing else None, fault=False)


def agent_lines(agent, links):
    name = agent.name
    helper = links.helper(agent)
    notes = [Line(f"{name}, kept", sentence, fault=False) for sentence in links.kept(agent)]
    # `join` renews the rest too, so the other checks would only repeat these two.
    if helper == RESTARTED:
        return [Line(f"{name}, helper", say("restarted", name=name)), *notes]
    if helper == FAILED:
        return [away_line(name, "helper", link_health.NO_HELPER), *notes]
    lines = []
    if helper is not None:
        lines += [Line(f"{name}, helper"), *notes]
        if helper in link_health.SENTENCES:
            lines.append(away_line(name, "session", helper))
        elif helper != UNSEEN:
            strange = say("strange_screen", name=name, short=short(name)) if helper == STRANGE_SCREEN else None
            lines.append(Line(f"{name}, screen", strange))
        for check, word in (("wake", links.wake(agent)), ("bridge", links.bridge(agent))):
            # Both gates of a helper look at one session: the same word is said once.
            if word is not None and word != helper:
                lines.append(away_line(name, check, word))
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
        # Without the rule a wake can wait at a permission question in the terminal.
        rule = links.rule(agent) if "wake" in powers and not waits else None
        if rule is not None:
            lines.append(Line(f"{name}, rule", rule, fault=False))
    # Its own settings file, whether or not the page answers us now.
    answers = links.answers_old(agent)
    if answers is not None:
        lines.append(Line(f"{name}, page answers", answers))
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
        found, known = named(agents())
    except ValueError as error:
        print(error)
        return 1
    if args.screen is not None:
        return write_screen(args.screen, found)
    lines = site_lines(config, site, implicit=args.config is None)
    lines.append(command_line(found))
    lines += unit_lines() + running_lines()
    links = links or Links(found)
    for agent in found:
        lines += agent_lines(agent, links)
        if agent.pid in known:
            # Also for an agent without a helper: the lines do not depend on one.
            lines += [Line(f"{agent.name}, instructions", sentence, fault=False)
                      for sentence in rule_prompt.faults(known[agent.pid])]
    for line in lines:
        print(line.sentence or f"ok: {line.check}")
    return int(any(line.sentence and line.fault for line in lines))
