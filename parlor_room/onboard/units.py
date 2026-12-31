"""What keeps the helper of an agent, and `parlor-room unit ID` (docs/designs/relink-after-a-restart.md, section 5).

| The computer has | What keeps the helper |
|---|---|
| `USER`: a systemd user manager | One unit file for each copy of Parlor Room, with one instance for each agent |
| `ADMINISTRATOR`: systemd, and no user manager for this account | The small parent, until an administrator lets the account linger and `join` runs again |
| `NO_MANAGER`: no such service manager | The small parent |

**The small parent** is `unit ID --keep`. It starts the helper again by the numbers of the unit.

**The mark** is `kept_by` in `helper.json`: `"nothing"` for a helper under the small parent, and no such key for a user
unit.

Nothing here asks for administrator rights. The one command that needs them, `loginctl enable-linger ACCOUNT`, is printed.
"""

import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

from ..config_store import write_atomic
from ..registry import folder_tag
from . import member_files
from .words import say


USER, ADMINISTRATOR, NO_MANAGER = "user", "administrator", "no_manager"
MARK = "kept_by"
NOTHING = "nothing"
RESTART_SECONDS = 5
STARTS = 5
STARTS_SECONDS = 300
CALL_SECONDS = 30
# This folder is there when systemd runs the computer.
BOOTED = Path("/run/systemd/system")
ANY = "%i"  # In the unit file of the account systemd puts the ID of the agent here.
WSL = ("After Windows sign-in, open a terminal in the same WSL distribution under the same Linux account "
       "and leave it open. User services, linger and cron all need the distribution running.")
WINDOWS = (WSL + " Start the agent again there if it ended. Check the page and helper with: parlor-room doctor\n"
           "If the page is down, use the service or foreground command from setup.")
CRON = ("If cron does not start at boot, start the agent again after a Linux restart and run: parlor-room join")


def add_arguments(commands):
    unit = commands.add_parser("unit", usage="%(prog)s ID --keep",
                               help="what keeps the helper of one linked agent; `join` uses it")
    unit.add_argument("id", metavar="ID", help="the ID of the agent, as `join` gave it")
    unit.add_argument("--keep", action="store_true", help="run the helper, and start it again when it ends")
    unit.set_defaults(unit_error=unit.error)


def own_command(*words):
    # -P: a folder with the name of this package in the working folder is not this package.
    return [sys.executable, "-s", "-P", "-m", "parlor_room", *words]


def parent_command(identifier):
    return own_command("unit", identifier, "--keep")


# What systemd says.

def call(*words):
    """The answer of `systemctl` or `loginctl`, or None when none came."""
    environ = {**os.environ, "LC_ALL": "C"}
    runtime = f"/run/user/{os.geteuid()}"
    if not environ.get("XDG_RUNTIME_DIR") and os.path.isdir(runtime):
        # A shell of `su` or `cron` does not name it, and the user manager of the account runs all the same.
        environ["XDG_RUNTIME_DIR"] = runtime
    try:
        return subprocess.run(words, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
                              timeout=CALL_SECONDS, env=environ)
    except (OSError, subprocess.SubprocessError):
        return None


def succeeds(*words):
    answer = call(*words)
    return answer is not None and answer.returncode == 0


def kind(identifier):
    """What this computer has for the helper of this agent. A manager that is slow to answer is still there when the
    instance is enabled."""
    if succeeds("systemctl", "--user", "show-environment") or is_enabled(identifier):
        return USER
    return ADMINISTRATOR if BOOTED.is_dir() else NO_MANAGER


# The names and the text.

def stem():
    """With the tag of the folder a second copy has units of its own."""
    return f"parlor-room-attend-{folder_tag(member_files.agents_folder())}"


def user_folder():
    return Path.home() / ".config" / "systemd" / "user"


def user_file():
    return user_folder() / f"{stem()}@.service"


def instance(identifier):
    return f"{stem()}@{identifier}.service"


def account():
    import pwd  # Not on Windows, where this file is imported too.
    try:
        return pwd.getpwuid(os.geteuid()).pw_name
    except KeyError:
        return str(os.geteuid())


def unit_text(identifier):
    """The unit of one agent, or with `ANY` the one for each agent of this account."""
    from .join import helper_command, helper_environment  # `join` imports this file.
    from .wizard import service_word

    def command(words):
        return " ".join(f'"{ANY}"' if word == ANY else service_word(word, command=True) for word in words)

    log = f"append:{str(member_files.agents_folder()).replace('%', '%%')}/{identifier}/helper.log"
    return "\n".join([
        "# Made by parlor-room.", "[Unit]", f"Description=Parlor Room, the helper of {identifier}",
        f"StartLimitIntervalSec={STARTS_SECONDS}", f"StartLimitBurst={STARTS}", "", "[Service]",
        f"ExecStart={command(helper_command(identifier))}",
        *(f"Environment={service_word(f'{key}={value}')}" for key, value in helper_environment().items()),
        f"StandardOutput={log}", f"StandardError={log}", "Restart=always", f"RestartSec={RESTART_SECONDS}", "",
        "[Install]", "WantedBy=default.target", ""])


# The unit of the account.

def enabled_link(identifier):
    return user_folder() / "default.target.wants" / instance(identifier)


def is_enabled(identifier):
    return os.path.lexists(enabled_link(identifier))


def is_kept(identifier):
    """Whether the instance of this agent runs and starts again by itself. No answer is no proof that it does not."""
    answer = call("systemctl", "--user", "is-active", instance(identifier))
    return is_enabled(identifier) and (answer is None or answer.returncode == 0)


def write_user_unit():
    path, text = user_file(), unit_text(ANY)
    try:
        if path.read_text(encoding="utf-8") == text:
            return
    except (OSError, UnicodeDecodeError):
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(path, text, mode=0o600)
    call("systemctl", "--user", "daemon-reload")


def start_user_unit(identifier):
    write_user_unit()
    # After too many starts systemd refuses this one too. A unit that it does not know yet is an error, and is well.
    call("systemctl", "--user", "reset-failed", instance(identifier))
    return succeeds("systemctl", "--user", "enable", "--now", instance(identifier))


def end_user_unit(identifier, for_good=False):
    """Stop the instance of this agent. With `for_good` it does not start with the computer either."""
    if not user_file().exists():
        return
    call("systemctl", "--user", *(("disable", "--now") if for_good else ("stop",)), instance(identifier))
    if for_good:
        # `disable` takes this link away. Without an answer the instance would start again with the computer.
        enabled_link(identifier).unlink(missing_ok=True)


# What the person or an administrator does.

def with_environment(words):
    from .join import helper_environment
    return shlex.join(["env", "-i", *(f"{key}={value}" for key, value in helper_environment().items()), *words])


def advice(what, record):
    """What `join` says about the place that keeps the helper."""
    if what == USER:
        answer = call("loginctl", "show-user", str(os.geteuid()), "--property=Linger")
        if answer is None or answer.returncode != 0:
            return ["The helper needs a Linux session for this account unless linger is enabled.", WINDOWS]
        if "Linger=yes" in answer.stdout:
            return ["With linger enabled, the helper starts when Linux boots and stays up after Linux sign-out.", WINDOWS]
        return [f"The helper of {record.name} starts with the first Linux session of this account and stops when "
                "you sign out of the last Linux session. To start it when Linux boots and keep it after Linux sign-out, "
                "run:\nloginctl enable-linger", WINDOWS]
    # Cron reads a bare % as the end of the line.
    line = "@reboot " + with_environment(parent_command(record.id)).replace("%", "\\%")
    at_reboot = ("If cron is installed and starts inside this Linux environment at boot, add this line with "
                 f"crontab -e:\n{line}")
    if what == ADMINISTRATOR:
        command = f"loginctl enable-linger {shlex.quote(account())}"
        return [f"The helper of {record.name} runs in the background until Linux stops. To set up a user service, "
                f"ask an administrator to run:\n{command}\nThen run parlor-room join again.",
                at_reboot, CRON, WINDOWS]
    return [say("nothing_keeps"), at_reboot, CRON, WINDOWS]


# The command.

def keep(record):
    """The small parent: run the helper, and start it again when it ends. It gives up where the unit does, and when the
    files say that the helper is no longer its own."""
    from . import join
    starts = []
    log = join.open_log(record)
    try:
        while record.read("helper.json").get(MARK) == NOTHING:
            starts = [begun for begun in starts if time.monotonic() - begun < STARTS_SECONDS]
            if len(starts) >= STARTS:
                raise join.Stop(say("gave_up", name=record.name))
            starts.append(time.monotonic())
            subprocess.Popen(join.helper_command(record.id), cwd="/", env=join.helper_environment(),
                             stdin=subprocess.DEVNULL, stdout=log, stderr=log).wait()
            time.sleep(RESTART_SECONDS)
    finally:
        os.close(log)
    return 0


def run(args):
    # Check after parsing so an unknown option is reported before a missing --keep.
    if not args.keep:
        args.unit_error("the following arguments are required: --keep")
    from . import join
    try:
        record = next((record for record in member_files.records() if record.id == args.id), None)
        if record is None or not record.read("helper.json"):
            raise join.Stop(say("not_linked", name=args.id))
        return keep(record)
    except (join.Stop, ValueError, OSError) as error:
        print(error, file=sys.stderr)
        return 1
