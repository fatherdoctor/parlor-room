"""`parlor-room setup` with no option: three questions, and then the page runs (docs/designs/first-install.md, section 2).

1. The name of the site. The configuration is written after it, whole, so a run that broke off later goes on from there.
2. Whether to start the server. A yes makes a user service when the system has one, else a process in the background.
3. For each agent that runs, whether to show it on the page. A yes links it as `join` does, and gives it no power.

`--yes` asks nothing and takes each default. An explicit path selects configuration-only setup, as do options given
without `--yes`. With no path, setup uses this account's existing site, or creates one with the same agent registration
settings as interactive setup.
"""

import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path

from .. import passkeys_command, sessions
from ..audit import audit
from ..config_store import ConfigError, read_config, save_config, validated, write_atomic
from ..first_setup import DEFAULT_PORT, apply_site, hosts_line, new_config, prepare_access_folder, run_setup
from ..registry import MAX_SESSIONS, at_terminal, suggestion, unique_label
from ..site_config import DEFAULT_SITE, DISPLAY_CHOICES, MAX_NAME, ROOM_DATA_NAME, handle_from, parse_site, valid_time_zone
from . import attend, browser_place, doctor, find, join, member_files, start_agent, units
from .paths import config_folder, link_folder, own_folder, socket_folder
from .person import NoPerson, need_person
from .words import say


WORDS = {
    # The questions.
    "name": "Name of your site [{name}]: ",
    "start": "Start Parlor Room now, and each time you sign in to this Linux system? [Y/n] ",
    "agent": 'Found: {title} in {folder}. Show it on the page as "{name}"{handle}? [Y/n/other name] ',
    "yes_or_no": "Answer y or n.",
    "bad_name": f"A name is 1 to {MAX_NAME} printable characters.",
    # What was done.
    "saved": "Your site is in {path}",
    "linked_name": "The command parlor-room is in {folder} now.",
    "foreign": "{path} is a file of yours, so it stays as it is. For Parlor Room use the full path: {command}",
    "full_path": "A new terminal does not find parlor-room by its name. Use the full path: {command}",
    "runs": "Parlor Room runs at {address}",
    "no_door": "The member socket {path} cannot be opened, so the page can read the agents that setup links, but it cannot "
               "write to them or wake them, and rooms do not work.",
    "service": "It starts each time you sign in to this Linux system, by the file {path}\n"
               "To take that away: systemctl --user disable --now parlor-room && rm {path}",
    "rollback_failed": "The change to the user service could not be taken back, so its file, its start at the sign-in "
                       "and any start of it may not be as they were. Check it: systemctl --user status parlor-room",
    "no_linger": "The page ends when a user signs out of the last session for this account. "
                 "To keep it while this Linux system runs, and to start it with the system, run:\nloginctl enable-linger",
    "no_service": "This Linux system has no user service that can start it. After a restart, run this and leave its "
                  "terminal open: parlor-room serve{site}",
    "foreign_service": "{path} is a file of yours, so it stays as it is. After a restart, run this and leave its "
                       "terminal open: parlor-room serve{site}",
    "more": "Not asked for: {count} more. To link one, run: parlor-room join",
    "no_agent": "No agent runs yet. In the folder of your work, run: parlor-room start-agent {program}",
    "other_account": "Agents of another account: see docs/linking-agents.md",
    "one_waits": "1 agent waits for you on the page. Open it and press Allow.",
    "wait": "{count} agents wait for you on the page. Open it and press Allow.",
    "key": "For a sign-in link, run this yourself, in a terminal of your own. Run: parlor-room key{site}",
    "signed_in": "A browser is signed in already. The page is at {address}\n"
                 "For one more browser, run: parlor-room enroll-device{site}",
    # Where setup stops.
    "not_here": "Parlor Room needs Linux. On Windows, run it inside WSL 2: parlor-room setup",
    "root": "Run this as your normal user, not as root: parlor-room setup",
    "no_terminal": "The three questions need a terminal. To take each default without them, run: parlor-room setup --yes",
    "broken_off": "Setup stopped here, and keeps what it did. To go on, run: parlor-room setup",
    "ports": "Other programs hold {ports}. Run: parlor-room setup --yes --port {free}",
    "port_held": "Another program holds port {port} of your site. End it, then run: parlor-room setup",
    "not_new": "--port and --access-file apply only to a new site. To change the others, run: parlor-room setup",
    "not_started": "Parlor Room did not start. Its last words are in {log}. To see what is wrong, run: parlor-room doctor",
    "service_silent": "Parlor Room did not start. To see its last words, run: journalctl --user -u parlor-room. "
                      "To see what is wrong, run: parlor-room doctor",
}
# `main` knows the functions of the new commands by their names, and `setup` is one of before. So the parser of `setup`
# gives this name, which is also a second way to write it.
OTHER_NAME = "set-up"
VERBS = "setup|serve|check|key|enroll-device|join|leave|stop|start-agent|doctor|passkeys"
LAST_PORT = DEFAULT_PORT + 10
MAX_QUESTIONS = 8
SERVICE = "parlor-room"
MARK = "# Made by parlor-room setup."
START_SECONDS = 20
SHELL_SECONDS = 5
OPTIONS = ("config", "name", "time_zone", *DISPLAY_CHOICES, "port", "access_file")


def add_arguments(commands):
    parser = commands.choices["setup"]
    parser.description = ("With no option: ask three questions, start Parlor Room and link the agents that run. "
                          "With options: create a site or update the existing site's fields. "
                          "Omit the path to use the site this account already has.")
    parser.add_argument("--yes", action="store_true", help="ask nothing and take each default; the options count too")
    parser.set_defaults(command=OTHER_NAME)
    commands.choices[OTHER_NAME] = parser


def as_before(args):
    args.command = "setup"
    try:
        make_config = new_config
        if args.config is None:
            args.config, _ = doctor.default_site()
            if os.name == "posix" and os.geteuid() != 0:
                make_config = own_config
        run_setup(args, sessions.Settings, make_config=make_config)
    except (OSError, ValueError) as error:
        print(f"parlor-room: {error}", file=sys.stderr)
        return 1
    return 0


# Small looks at this computer.

def system_time_zone():
    """The time zone of this computer, or UTC when it does not say one that Python knows."""
    try:
        written = Path("/etc/timezone").read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        written = ""
    names = (os.environ.get("TZ", "").lstrip(":"), os.path.realpath("/etc/localtime").partition("/zoneinfo/")[2], written)
    return next((name for name in names if name and valid_time_zone(name)), DEFAULT_SITE["time_zone"])


def is_free(port):
    """Whether the server could take this port. Nothing listens in between: the port is given back at once."""
    with socket.socket() as probe:
        # As the server itself does: a connection that has just ended does not hold the port.
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(("127.0.0.1", port))
        except (OSError, OverflowError):
            return False
    return True


def own_grant():
    """What the agents of this account may ask for: their conversations, and the folders for the sockets of the helpers."""
    home = Path.home()
    roots = [find.own_folder(os.environ, "CLAUDE_CONFIG_DIR", home / ".claude") / "projects", home / ".gemini",
             socket_folder(), config_folder() / "run"]
    return {"uid": os.geteuid(), "dir": str(link_folder()), "providers": sorted(set(join.PROVIDERS.values())),
            "roots": list(dict.fromkeys(map(str, roots))), "max_sessions": MAX_SESSIONS, "send": True}


def own_config(path, port, access_file):
    """Build a site for this account with the grant and paths its agents use."""
    config = new_config(path, port, access_file)
    folder = Path(config["access_file"]).parent
    config.update(registrations=[own_grant()], room_data=str(folder / ROOM_DATA_NAME))
    door = str(folder / "agents.sock")
    if len(os.fsencode(door)) <= join.MAX_SOCKET:
        # Use the server default when the socket beside the access file is too long.
        config["agent_socket"] = door
    return config


# The command's name.

def launcher_text():
    """The command of this very copy, with the Python that runs it now. The script of a clone finds its folder by its own
    path, so a link to it would not work."""
    root = start_agent.ROOT
    path = f"PYTHONPATH={shlex.quote(str(root))} " if (root / find.COMMAND).is_file() else ""
    words = shlex.join([sys.executable, "-s", "-P", "-m", "parlor_room"])
    return f'#!/bin/sh\n{MARK}\n{path}exec {words} "$@"\n'


def folder_for_link():
    """The first folder of the PATH that lies in the home folder and can be written, else ~/.local/bin."""
    home = Path.home()
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        folder = Path(os.path.normpath(entry)) if os.path.isabs(entry) else None
        if folder is not None and folder != home and folder.is_relative_to(home) and folder.is_dir() and os.access(folder, os.W_OK):
            return folder
    return home / ".local" / "bin"


def found_by_new_shell():
    """The path of our name in a new login shell, which starts with nothing of this terminal, or None."""
    shell = os.environ.get("SHELL") or "/bin/sh"
    environ = {name: os.environ[name] for name in ("HOME", "USER", "LOGNAME", "LANG") if name in os.environ}
    environ.update(SHELL=shell, TERM="dumb", PATH="/usr/local/bin:/usr/bin:/bin")
    try:
        done = subprocess.run([shell, "-l", "-c", f"command -v {find.COMMAND}"], stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, errors="replace", timeout=SHELL_SECONDS, env=environ)
    except (OSError, subprocess.SubprocessError):
        return None
    # What the start files of the person print comes first.
    return done.stdout.strip().splitlines()[-1] if done.returncode == 0 and done.stdout.strip() else None


# The user service.

def service_word(text, command=False):
    """A word of a unit file, in quotes. `%` is special everywhere there, and `$` in a command."""
    text = text.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    return '"' + (text.replace("$", "$$") if command else text) + '"'


def service_text(words, environ):
    lines = [MARK, "[Unit]", "Description=Parlor Room", "", "[Service]",
             "ExecStart=" + " ".join(service_word(word, command=True) for word in words)]
    if environ.get("PYTHONPATH"):
        lines.append("Environment=" + service_word(f"PYTHONPATH={environ['PYTHONPATH']}"))
    return "\n".join([*lines, "Restart=on-failure", "", "[Install]", "WantedBy=default.target", ""])


def service_place():
    return Path(doctor.SERVICE_FILE).expanduser()


def service_enabled_link():
    """The link that `systemctl --user enable` makes, which starts the service when the person signs in."""
    return units.user_folder() / "default.target.wants" / f"{SERVICE}.service"


def is_ours(path):
    try:
        return path.read_text(encoding="utf-8").startswith(MARK)
    except (OSError, UnicodeDecodeError):
        return False


# The agents.

class NamedJoin(join.Join):
    """`join` with the name that the person gave."""

    def __init__(self, agent, found, place, name):
        super().__init__(agent, found, place)
        self.name = name

    def make_folder(self):
        super().make_folder()
        if self.record.name != self.name:
            member_files.put(self.record.path("agent.json"), {**self.record.read("agent.json"), "name": self.name})
            self.record = replace(self.record, name=self.name)


def end_lines(answers):
    """The lines for the linked agents, from `(name, answer of the page)`. How many wait comes last."""
    states = [(name, None if answer is None else answer["answer"]) for name, answer in answers]
    lines = [say(f"join_{state}", name=name) for name, state in states if state not in (None, "asks")]
    count = sum(state == "asks" for _, state in states)
    if count:
        lines.append(WORDS["one_waits"] if count == 1 else WORDS["wait"].format(count=count))
    return lines


class Setup:
    """One run. The steps are the methods in `run`, in that order."""

    def __init__(self, args):
        self.args, self.asks = args, not args.yes
        self.second = own_folder() is not None
        self.path, self.site = doctor.default_site()
        self.command = find.COMMAND
        self.config = self.settings = None

    def tell(self, text):
        """Print it, with the full path of our command where its name alone would not be found."""
        print(self.named(text), flush=True)

    def named(self, text):
        return re.sub(rf"(?<![\w/.-])parlor-room(?= (?:{VERBS})\b)", lambda _: self.command, text)

    def run(self):
        if os.name != "posix":
            raise join.Stop(WORDS["not_here"])
        if os.geteuid() == 0:
            raise join.Stop(WORDS["root"])
        if self.asks and not at_terminal():
            raise join.Stop(WORDS["no_terminal"])
        self.make_site()
        self.make_command()
        runs = self.start()
        no_door = self.has_agents() and self.door() is None
        if no_door:
            self.tell(WORDS["no_door"].format(path=self.settings.site.agent_socket))
        linked = self.link_agents()
        if runs:
            # Without the member socket no question about an agent gets an answer, and each one would wait for it.
            for line in end_lines([] if no_door else [(record.name, join.ask(record)) for record in linked]):
                self.tell(line)
            self.sign_in()
        else:
            self.tell(say("server_down", site=self.site))
            self.tell(WORDS["key"].format(site=self.site))
        return 0

    # Question 1, and the site.

    def make_site(self):
        try:
            current = read_config(self.path)
            validated(current, sessions.Settings)
        except FileNotFoundError:
            current = None
        except ConfigError:
            raise join.Stop(say("bad_site", site=self.site)) from None
        if current is not None and (self.args.port is not None or self.args.access_file is not None):
            raise join.Stop(WORDS["not_new"])
        answers = {field: getattr(self.args, field) for field in ("name", "time_zone", *DISPLAY_CHOICES)}
        if self.asks:
            answers["name"] = self.ask_name((current or {}).get("site", {}).get("name", DEFAULT_SITE["name"]))
        if current is None:
            answers["time_zone"] = answers["time_zone"] or system_time_zone()
            self.config = self.new_site(answers)
            self.tell(WORDS["saved"].format(path=self.path))
        elif any(value is not None for value in answers.values()):
            self.config = apply_site(current, answers)
            save_config(self.path, self.config, sessions.Settings)
        else:
            self.config = current
        self.settings = sessions.Settings(self.config)

    def ask_name(self, name):
        """The new name, or None when it stays."""
        while True:
            answer = input(WORDS["name"].format(name=name)).strip()
            if answer in ("", name):
                return None
            try:
                return parse_site({"name": answer}).name
            except ValueError as error:
                print(error)

    def new_site(self, answers):
        config = apply_site(own_config(self.path, self.free_port(), self.args.access_file), answers)
        # A refused configuration leaves nothing behind.
        validated(config, sessions.Settings)
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        prepare_access_folder(config["access_file"])
        link_folder().mkdir(mode=0o700, parents=True, exist_ok=True)
        save_config(self.path, config, sessions.Settings)
        return config

    def free_port(self):
        given = self.args.port
        ports = range(DEFAULT_PORT, LAST_PORT + 1) if given is None else (given,)
        port = next(filter(is_free, ports), None)
        if port is None:
            free = next(filter(is_free, range(LAST_PORT + 1, 65536)), LAST_PORT + 1)
            named = f"the ports {DEFAULT_PORT} to {LAST_PORT}" if given is None else f"port {given}"
            raise join.Stop(WORDS["ports"].format(ports=named, free=free))
        return port

    # The command's name.

    def make_command(self):
        launcher = start_agent.launcher()
        text = launcher_text()
        if not launcher.is_file() or launcher.read_text(encoding="utf-8", errors="replace") != text:
            launcher.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            write_atomic(launcher, text, mode=0o700)
        self.command = shlex.quote(str(launcher))
        if self.second:
            return  # The name belongs to the everyday copy (docs/two-copies.md).
        ours = {os.path.realpath(place) for place in (launcher, start_agent.ROOT / find.COMMAND,
                                                      Path(sys.executable).parent / find.COMMAND)}

        def is_our_command(path):
            return path is not None and os.path.realpath(path) in ours

        if not is_our_command(shutil.which(find.COMMAND)):
            link = folder_for_link() / find.COMMAND
            if link.is_symlink() and os.readlink(link) == str(launcher):
                pass
            elif os.path.lexists(link):
                self.tell(WORDS["foreign"].format(path=link, command=self.command))
                return
            else:
                link.parent.mkdir(parents=True, exist_ok=True)
                link.symlink_to(launcher)
                self.tell(WORDS["linked_name"].format(folder=link.parent))
        # This terminal and the next one: the commands that we name are for both.
        if is_our_command(shutil.which(find.COMMAND)) and is_our_command(found_by_new_shell()):
            self.command = find.COMMAND
        else:
            self.tell(WORDS["full_path"].format(command=self.command))

    # Question 2, and the server.

    def holders(self):
        return {doctor.ask_port(self.settings, address, path=self.path) for address in self.settings.binds}

    def has_agents(self):
        """Whether the site can have agents, which then need its member socket."""
        return bool(self.settings.registry.grants or self.settings.static_sessions)

    def door(self):
        """The member socket that the server opens for this site, by the server's own rule, or None when it opens none."""
        from ..room import service  # Not at the top: a Windows host cannot import it.
        if service.has_default_socket(self.settings):
            return service.default_socket(self.settings)
        return self.settings.site.agent_socket

    def serves(self):
        """Whether the server of this very site answers: another copy of Parlor Room can hold the port. The member socket
        tells the two apart. For a site that opens none, the answer at the port is all that there is to see."""
        if self.holders() != {doctor.OURS}:
            return False
        door = self.door() if self.has_agents() else None
        return door is None or join.listens(door)

    def loopback(self):
        """The first host of the site that is this computer, or None."""
        from ..main import is_loopback  # `main` imports this package.
        return next(filter(is_loopback, self.config["hosts"]), None)

    def address(self):
        """What setup prints: the one origin of `sign_in`, where a passkey can be used, else the loopback host."""
        sign_in, host = self.settings.site.sign_in, self.loopback()
        if sign_in is not None:
            return sign_in.origin
        return None if host is None else f"{self.settings.scheme}://{host}"

    def start(self):
        """Whether the server runs after this step."""
        if not self.serves():
            if self.asks and not self.confirm(WORDS["start"]):
                return False
            held = self.holders()
            if held != {doctor.FREE}:
                if doctor.UNVERIFIED in held:
                    # A listener that was not verified: no running room is reported, and the person checks the port.
                    raise join.Stop(doctor.UNCHECKED_PORT.format(port=self.settings.port))
                raise join.Stop(WORDS["port_held"].format(port=self.settings.port))
            self.start_server()
            self.tell_wsl()
        else:
            # A server that runs already needs nothing here, unless its unit runs another folder or Python than this
            # command: then the unit is made anew. The helper units that differ are said, for `join` makes them, and so
            # are the helpers that still run from the old folder.
            if self.service_is_old() and (not self.asks or self.confirm(WORDS["start"])):
                self.renew_service()
            for line in doctor.unit_lines() + doctor.running_lines():
                self.tell(line.sentence)
        self.tell(WORDS["runs"].format(address=self.address() or f"port {self.settings.port}"))
        return True

    @staticmethod
    def confirm(question):
        while True:
            answer = input(question).strip().lower()
            if answer in ("", "y", "yes", "n", "no"):
                return not answer.startswith("n")
            print(WORDS["yes_or_no"])

    def service_is_old(self):
        service = service_place()
        return not self.second and is_ours(service) and bool(doctor.unit_lines([service]))

    def renew_service(self):
        """Make the unit of the server anew. Only a server that the unit runs is started again: another one holds the
        port, so for that one the unit is written for its next start. With no clear answer nothing is changed."""
        answer = units.call("systemctl", "--user", "is-active", SERVICE)
        if answer is not None and answer.returncode == 0:
            self.start_server()
            self.tell_wsl()
        elif answer is not None and answer.returncode == 3:  # systemd: the unit does not run.
            write_atomic(service_place(), service_text(self.server_words(), join.helper_environment()), mode=0o600)
            units.call("systemctl", "--user", "daemon-reload")

    def tell_wsl(self):
        """After what `start_server` says of a restart: on WSL none of it starts the Linux system itself."""
        if units.on_wsl():
            self.tell(units.WSL_NOTE)

    def server_words(self):
        return [sys.executable, "-s", "-P", "-m", "parlor_room", "serve", str(self.path)]

    def start_server(self):
        words, environ = self.server_words(), join.helper_environment()
        service = service_place()
        foreign = not self.second and os.path.lexists(service) and not is_ours(service)
        # The one name of the service belongs to the everyday copy.
        use_service = not self.second and not foreign
        before = doctor.made_unit(service) if use_service else None
        old_folder = doctor.unit_folder(before) if before else None
        if use_service and self.start_service(service, service_text(words, environ)):
            self.wait_for_server(WORDS["service_silent"])
            if old_folder is not None and not doctor.is_this_folder(old_folder):
                self.tell(f"The service ran from {old_folder} and now runs from {doctor.checkout()}.")
            self.tell(WORDS["service"].format(path=shlex.quote(str(service))))
            # The same look as in `units.advice`, which speaks of a helper.
            answer = units.call("loginctl", "show-user", str(os.geteuid()), "--property=Linger")
            if answer is not None and "Linger=yes" not in answer.stdout:
                self.tell(WORDS["no_linger"])
            return
        log = config_folder() / "server.log"
        descriptor = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        try:
            # Only here: the server writes to the file directly, so a log can grow over this while one server runs.
            if os.fstat(descriptor).st_size > attend.MAX_LOG:
                os.ftruncate(descriptor, 0)
            subprocess.Popen(words, cwd="/", env=environ, stdin=subprocess.DEVNULL, stdout=descriptor, stderr=descriptor,
                             start_new_session=True)
        finally:
            os.close(descriptor)
        self.wait_for_server(WORDS["not_started"].format(log=log))
        self.tell(WORDS["foreign_service" if foreign else "no_service"].format(path=service, site=self.site))

    @staticmethod
    def start_service(service, text):
        """Write the file and start it. False when the system has no user services or this one cannot start; the change
        is then taken back: a file that was made for it is away again, a failed update puts the old text back, the unit
        starts at the sign-in again or stays off as it was, and the start that failed is ended, so the process in the
        background can take the port. When the taking back itself fails, that is said."""
        if not shutil.which("systemctl") or not units.succeeds("systemctl", "--user", "show-environment"):
            return False
        new = not service.exists()
        before = None if new else service.read_text(encoding="utf-8")
        # Whether the unit started at the sign-in, taken note of before any change is made.
        enabled = os.path.lexists(service_enabled_link())
        if new or before != text:
            service.parent.mkdir(parents=True, exist_ok=True)
            write_atomic(service, text, mode=0o600)
        # `restart` also starts one that does not run, and gives a running one the new file.
        if all(units.succeeds("systemctl", "--user", *words)
               for words in (("daemon-reload",), ("enable", SERVICE), ("restart", SERVICE))):
            return True
        # Not half a start: the process in the background and this one would want the same port.
        taken = units.succeeds("systemctl", "--user", "disable", "--now", SERVICE)
        try:
            if new:
                service.unlink(missing_ok=True)
            elif before != text:
                # The update failed, so the unit goes back to the text it had.
                write_atomic(service, before, mode=0o600)
        except OSError:
            taken = False
        if enabled and not units.succeeds("systemctl", "--user", "enable", SERVICE):
            # It started at the sign-in before this run, so it does again. This does not start it now.
            taken = False
        # The last reload gives systemd the state taken back; without it the manager can still hold the failed run.
        if not units.succeeds("systemctl", "--user", "daemon-reload"):
            taken = False
        if not taken:
            print(WORDS["rollback_failed"], file=sys.stderr)
        return False

    def wait_for_server(self, sentence):
        end = time.monotonic() + START_SECONDS
        while not self.serves():
            if time.monotonic() > end:
                raise join.Stop(sentence)
            time.sleep(0.1)

    # Question 3, and the agents.

    def link_agents(self):
        """The records of the linked agents that run."""
        found, known = join.named(find.agents())
        if not found:
            self.say_no_agent()
        linked = {pid: record for pid, record in known.items() if record.link is not None
                  and any(agent.pid == pid and record.process == member_files.process_of(agent) for agent in found)}
        new = [agent for agent in found if agent.pid not in linked]
        for agent in new[:MAX_QUESTIONS]:
            # Looked up for each agent anew: the name of the one before can be this one's.
            own = known.get(agent.pid)
            used = {record.name.casefold() for record in member_files.records() if own is None or record.id != own.id}
            others = {other.name.casefold() for other in found if other.pid != agent.pid and other.pid not in linked}
            agent = replace(agent, name=unique_label(agent.name, used | others))
            name = self.ask_agent(agent, used, None if own is None else own.id) if self.asks else agent.name
            if name is None:
                continue
            try:
                record, agent, _ = start_agent.link(replace(agent, name=name), found, ask=self.asks, made=(
                    lambda *values, name=name: NamedJoin(*values, name)))
            except start_agent.FAULTS as error:
                # One agent that cannot be linked stops neither the others nor the page.
                self.tell(str(error))
                continue
            linked[agent.pid] = record
            if agent.pane is None and agent.program != "codex":
                self.tell(say("plain_terminal", name=name, program=agent.program))
        if len(new) > MAX_QUESTIONS:
            self.tell(WORDS["more"].format(count=len(new) - MAX_QUESTIONS))
        return list(linked.values())

    def say_no_agent(self):
        programs = [program for program in start_agent.PROGRAMS if shutil.which(program)]
        for program in programs or start_agent.PROGRAMS[:1]:
            self.tell(WORDS["no_agent"].format(program=program))
        if any(process.program and process.uid not in (None, os.geteuid()) for process in find.read_processes("/proc").values()):
            self.tell(WORDS["other_account"])

    def ask_agent(self, agent, used, identifier=None):
        """The name for the page, or None for a no. The name of `agent` is free; another one is made free of `used`. The @
        name in the question comes from this name, with the agent ID (`Join.new_record`) as a fallback."""
        base = find.suggested_name(agent.folder, agent.program)
        fallback = identifier or f"{agent.program}-{handle_from(base) or 'agent'}"
        handle = suggestion(agent.name, fallback)
        question = WORDS["agent"].format(title=find.PROGRAMS[agent.program], folder=join.shown_folder(agent.folder),
                                         name=agent.name, handle=f", @{handle}" if handle else "")
        while True:
            answer = input(question).strip()
            if answer.lower() in ("", "y", "yes"):
                return agent.name
            if answer.lower() in ("n", "no"):
                return None
            if len(answer) <= MAX_NAME and answer.isprintable():
                return unique_label(answer, used)
            print(WORDS["bad_name"])

    # The sign-in.

    def sign_in(self):
        settings, address = self.settings, self.address()
        try:
            # The same two checks as in `parlor-room key`.
            need_person(terminal=settings.enrollment_uid is None)
            allowed = settings.enrollment_uid in (None, os.geteuid()) and self.loopback() is not None
        except NoPerson:
            allowed = False
        if not allowed:
            self.tell(WORDS["key"].format(site=self.site))
            return
        hosts = hosts_line(settings)
        if settings.access.valid_sessions(settings.access.read()):
            self.tell(WORDS["signed_in"].format(address=address, site=self.site))
            return
        if hosts:
            self.tell(hosts)

        def make_link():
            try:
                value, word = passkeys_command.terminal_link(settings, False, None)
            except passkeys_command.Stopped as error:
                audit("create_enrollment", "failed")
                raise join.Stop(str(error)) from None
            except (OSError, ValueError):
                audit("create_enrollment", "failed")
                raise
            audit("create_enrollment", "accepted")
            if word == "key":
                # The session link stands first, as the way back that `turn_on` asks for. Where its proofs hold, its
                # link replaces this one; else the access file is as before and this one stays good.
                try:
                    line = passkeys_command.turn_on(settings, None)
                except (passkeys_command.Stopped, OSError, ValueError) as error:
                    self.tell(str(error))
                else:
                    audit("passkeys_on", "accepted")
                    return line
            return f"{address}/#{word}={value}"

        browser_place.show_link(settings.port, make_link, wait=self.asks)


def run(args):
    if not args.yes and any(getattr(args, option) is not None for option in OPTIONS) or args.config is not None:
        return as_before(args)
    setup = None
    try:
        setup = Setup(args)
        return setup.run()
    except (EOFError, KeyboardInterrupt):
        print()
        error = WORDS["broken_off"]
    except (join.Stop, OSError, ValueError, subprocess.SubprocessError) as failure:
        error = str(failure)
    print(error if setup is None else setup.named(error), file=sys.stderr)
    return 1
