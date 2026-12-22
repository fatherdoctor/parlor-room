"""`parlor-room doctor`: say what is wrong and which command cures it (docs/designs/first-install.md, section 6).

It needs no running server, changes nothing and wakes nobody. It prints no token, no link and no text of a
conversation. Only `--screen` writes, and only one new file: the frame of an agent's screen without its words.
"""

import http.client
import os
import shutil
import ssl
import stat
import sys
import unicodedata
from pathlib import Path

from .. import sessions
from ..config_store import ConfigError, read_served_config, validated
from ..terminal_readiness import classify_terminal, plain_rows
from . import find, words


DEFAULT_CONFIG = Path(".config/parlor-room/config.json")
AGENTS_FOLDER = Path(".config/parlor-room/agents")
SERVICE_FILE = Path(".config/systemd/user/parlor-room.service")
ANSWER_SECONDS = 3


class AgentChecks:
    """What the later commands know of one agent. None says nothing, so an answer that is not built yet prints no
    line. True is good. For `helper` and `powers` False is the fault; for `member` it is the reason as text."""

    def helper(self, agent):
        return None

    def powers(self, agent):
        return None

    def member(self, agent):
        return None


def add_arguments(commands):
    doctor = commands.add_parser("doctor", help="say what is wrong and which command cures it")
    doctor.add_argument("config", nargs="?", type=Path, help=f"default: ~/{DEFAULT_CONFIG}")
    doctor.add_argument("--screen", metavar="NAME",
                        help="write the frame of this agent's screen to a new file here, without its words")


# The site

def answer_of(settings, address):
    """Who answers on the port: "ours", "other", or "nobody"."""
    if settings.certificate:
        # The certificate names a host, not this address. Nothing secret is sent, so it is not checked.
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        channel = http.client.HTTPSConnection(str(address), settings.port, timeout=ANSWER_SECONDS, context=context)
    else:
        channel = http.client.HTTPConnection(str(address), settings.port, timeout=ANSWER_SECONDS)
    try:
        try:
            channel.connect()
        except ssl.SSLError:
            return "other"
        except OSError:
            return "nobody"
        # With no cookie Parlor Room refuses this in words of its own, and it leaves no record.
        channel.request("GET", "/api/sessions", headers={"Host": min(settings.hosts)})
        response = channel.getresponse()
        return "ours" if response.status == 401 and b"Parlor Room link" in response.read(4096) else "other"
    except TimeoutError:
        return "nobody"
    except (OSError, http.client.HTTPException):
        return "other"
    finally:
        channel.close()


def check_server(settings, home):
    answers = {answer_of(settings, address) for address in settings.binds}
    if "other" in answers:
        # Only this line: to start the server would fail on the same port.
        free = settings.port + 1 if settings.port < 65535 else settings.port - 1
        return [words.say("port", port=settings.port, free=free)]
    if "nobody" in answers:
        service = (home / SERVICE_FILE).exists()
        return [words.say("server", start=words.START_SERVICE if service else words.START_SERVER)]
    return [words.good("server"), words.good("port")]


def check_open(settings):
    address = next((address for address in settings.binds if not address.is_loopback), None)
    return [words.good("open") if address is None or settings.certificate else words.say("open", address=address)]


def check_device(settings):
    try:
        signed_in = settings.access.valid_sessions(settings.access.read())
    except OSError:
        signed_in = []
    return [words.good("device") if signed_in else words.say("device")]


def check_folders(config, settings, home):
    folders = [settings.access.path.parent, *(Path(room.database).parent for room in settings.rooms),
               home / AGENTS_FOLDER]
    if isinstance(config.get("room_data"), str):
        folders.append(Path(config["room_data"]))
    lines = []
    for folder in dict.fromkeys(folders):
        try:
            mode = folder.stat().st_mode
        except (OSError, ValueError):
            continue  # It is made, private, when it is needed.
        if stat.S_IMODE(mode) & 0o077:
            lines.append(words.say("folder", folder=folder))
    return lines or [words.good("folder")]


def check_site(path, home):
    try:
        config = read_served_config(path)
        settings = validated(config, sessions.Settings)
    except (OSError, ConfigError):
        return [words.say("site")]
    return [words.good("site"), *check_server(settings, home), *check_open(settings), *check_device(settings),
            *check_folders(config, settings, home)]


# The agents

def look(agent):
    """The rows of the agent's pane and the place of its cursor, or None."""
    cursor = find.ask_tmux(agent.tmux_socket, "display-message", "-p", "-t", agent.pane, "#{cursor_x} #{cursor_y}")
    screen = find.ask_tmux(agent.tmux_socket, "capture-pane", "-e", "-p", "-t", agent.pane)
    place = (cursor or b"").split()
    if screen is None or len(place) != 2 or not all(part.isdigit() for part in place):
        return None
    return plain_rows(screen), int(place[0]), int(place[1])


def check_agent(agent, checks):
    lines = []

    def add(key, answer, **values):
        if answer is not None:
            line = words.good if answer is True else words.say
            lines.append(line(key, name=agent.name, **values))

    add("helper", checks.helper(agent))
    # Codex takes a message through its app-server and needs no pane.
    if agent.program != "codex":
        add("write", agent.pane is not None, program=agent.program)
    elif agent.conversation is not None:
        add("write", True)
    add("powers", checks.powers(agent))
    if agent.program != "codex" and agent.pane is not None:
        seen = look(agent)
        add("screen", seen is not None and classify_terminal(*seen) != "unknown")
    member = checks.member(agent)
    add("member", member, reason=member)
    return lines


def check_command(agents):
    known = [agent.on_path for agent in agents if agent.on_path is not None]
    if not known:
        return []
    if all(known):
        return [words.good("command")]
    return [words.say("command", path=shutil.which("parlor-room") or os.path.abspath(sys.argv[0]))]


# The frame of a screen

def masked(char):
    kind = unicodedata.category(char)
    if char.isnumeric():
        shown = "0"
    elif char.isalpha():
        shown = "x"
    # Marks and characters that print as nothing could carry text that nobody sees in the report.
    elif kind[0] in "MC":
        return ""
    else:
        return char
    return shown * (2 if unicodedata.east_asian_width(char) in "WF" else 1)


def frame(rows):
    """The screen with its rules, its signs and the form of the prompt row, and no word. The prompt row is masked
    too: a draft that waits there is text of the conversation."""
    return "".join("".join(map(masked, row)).rstrip() + "\n" for row in rows)


def write_frame(wanted, agents, folder):
    agent = next((agent for agent in agents
                  if wanted.casefold() in (agent.name.casefold(), words.handle(agent.name))), None)
    if agent is None:
        names = ", ".join(agent.name for agent in agents) or "none"
        print(f"No agent of this name runs. Agents that run: {names}")
        return 1
    if agent.pane is None:
        print(words.say("write", name=agent.name, program=agent.program).text)
        return 1
    seen = look(agent)
    if seen is None:
        print(f"{agent.name}'s screen cannot be read now. Run the command again.")
        return 1
    base, number = f"parlor-room-screen-{words.handle(agent.name)}", 1
    while True:
        path = Path(folder) / (f"{base}.txt" if number == 1 else f"{base}-{number}.txt")
        try:
            # A new file each time: it never replaces one that is there.
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            break
        except FileExistsError:
            number += 1
        except OSError as error:
            print(f"The file cannot be written here: {error.strerror}. Run the command in a folder of your own.")
            return 1
    with os.fdopen(descriptor, "w", encoding="utf-8") as target:
        target.write(frame(seen[0]))
    print(f"Wrote {path}. It has no words of the conversation. Look at it before you send it.")
    return 0


def run(args, *, checks=None, home=None, folder="."):
    """Print the checks and return the exit status: 0 when nothing is wrong."""
    home = Path(home) if home else Path.home()
    agents = find.agents(home=home)
    if args.screen is not None:
        return write_frame(args.screen, agents, folder)
    lines = check_site(args.config or home / DEFAULT_CONFIG, home)
    for agent in agents:
        lines += check_agent(agent, checks or AgentChecks())
    lines += check_command(agents)
    for line in lines:
        print(line.text)
    return max(line.status for line in lines)
