"""What keeps the helper of an agent, and `parlor-room unit ID` (docs/designs/relink-after-a-restart.md, section 5).

| The computer has | What keeps the helper |
|---|---|
| `USER`: a systemd user manager | One unit file for each copy of Parlor Room, with one instance for each agent |
| `ADMINISTRATOR`: systemd, and no user manager for this account | The small parent, until the administrator installs the unit that `unit ID --system` prints |
| `NO_MANAGER`: no such service manager | The small parent |

**The small parent** is `unit ID --keep`. It starts the helper again by the numbers of the unit.

**The mark** is `kept_by` in `helper.json`: `"system"` for a unit of the administrator, `"nothing"` for a helper under the
small parent, and no such key for a user unit. `unit ID --take-over` is the first command of the administrator's unit. It
runs as the account of the agent, ends the helper and the small parent of that ID, and writes `"system"`. From then on
`join` starts no helper in the background for this agent, until `systemctl` says that there is no such unit.

Nothing here asks for administrator rights. Commands that need them are printed.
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
SYSTEM, NOTHING = "system", "nothing"
RESTART_SECONDS = 5
STARTS = 5
STARTS_SECONDS = 300
CALL_SECONDS = 30
# This folder is there when systemd runs the computer.
BOOTED = Path("/run/systemd/system")
SYSTEM_FOLDER = Path("/etc/systemd/system")
ANY = "%i"  # In the unit file of the account systemd puts the ID of the agent here.


def add_arguments(commands):
    unit = commands.add_parser("unit", help="what keeps the helper of one linked agent; `join` and a service use it")
    unit.add_argument("id", metavar="ID", help="the ID of the agent, as `join` gave it")
    what = unit.add_mutually_exclusive_group(required=True)
    what.add_argument("--system", action="store_true", help="print the unit that an administrator can install")
    what.add_argument("--take-over", action="store_true",
                      help="end the helper in the background, and note that the unit of the administrator keeps it now")
    what.add_argument("--keep", action="store_true", help="run the helper, and start it again when it ends")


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


def system_unit_exists(identifier):
    """Whether the administrator's unit of this ID is there. None: `systemctl` did not say it."""
    answer = call("systemctl", "cat", system_unit(identifier))
    if answer is None:
        return None
    if answer.returncode == 0:
        return True
    # Another error, such as a bus that does not answer, says nothing about the unit.
    return False if "no files found" in answer.stderr.lower() else None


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


def system_unit(identifier):
    return f"{stem()}-{identifier}.service"


def account():
    import pwd  # Not on Windows, where this file is imported too.
    try:
        return pwd.getpwuid(os.geteuid()).pw_name
    except KeyError:
        return str(os.geteuid())


def unit_text(identifier, user=None):
    """The unit of one agent, or with `ANY` the one for each agent of this account. With `user` it is for the
    administrator, and takes over the helper of `join` first."""
    from .join import helper_command, helper_environment  # `join` imports this file.
    from .wizard import service_word

    def command(words):
        return " ".join(f'"{ANY}"' if word == ANY else service_word(word, command=True) for word in words)

    log = f"append:{str(member_files.agents_folder()).replace('%', '%%')}/{identifier}/helper.log"
    system = [] if user is None else [
        f"User={user}", f"ExecStartPre={command(own_command('unit', identifier, '--take-over'))}"]
    return "\n".join([
        "# Made by parlor-room.", "[Unit]", f"Description=Parlor Room, the helper of {identifier}",
        f"StartLimitIntervalSec={STARTS_SECONDS}", f"StartLimitBurst={STARTS}", "", "[Service]", *system,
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


# What the person or the administrator does.

def with_environment(words):
    from .join import helper_environment
    return shlex.join(["env", "-i", *(f"{key}={value}" for key, value in helper_environment().items()), *words])


def advice(what, record):
    """What `join` says about the place that keeps the helper."""
    if what == USER:
        answer = call("loginctl", "show-user", str(os.geteuid()), "--property=Linger")
        # An account that is not signed in and does not linger is an error of `loginctl`.
        return [] if answer is None or "Linger=yes" in answer.stdout else [say("no_linger", name=record.name)]
    if what == ADMINISTRATOR:
        unit = system_unit(record.id)
        printed = with_environment(own_command("unit", record.id, "--system"))
        return [say("no_user_manager", name=record.name,
                    first=f"runuser -u {shlex.quote(account())} -- {printed} > {SYSTEM_FOLDER / unit}",
                    second=f"systemctl daemon-reload && systemctl enable --now {unit}")]
    # `cron` reads a bare % as the end of the line.
    return [say("nothing_keeps"),
            say("at_reboot", line="@reboot " + with_environment(parent_command(record.id)).replace("%", "\\%"))]


def system_start(record):
    unit = system_unit(record.id)
    return say("system_start", name=record.name, first=f"systemctl reset-failed {unit}", second=f"systemctl restart {unit}")


def system_end(record):
    unit = system_unit(record.id)
    return say("system_end", name=record.name, first=f"systemctl disable --now {unit}",
               second=f"rm {SYSTEM_FOLDER / unit} && systemctl daemon-reload")


# The command.

def take_over(record):
    """End what `join` started in the background for this agent, and write the mark. When there is nothing to do it takes
    no lock: `join` can hold it while it waits for the very unit that runs this."""
    from . import join
    if record.read("helper.json").get(MARK) == SYSTEM and not join.runs(record.id):
        return 0
    with member_files.locked():
        join.end_running(record.id)
        # Read again: `leave` can have taken it away in between.
        told = record.read("helper.json")
        if not told:
            raise join.Stop(say("not_linked", name=record.id))
        if told.get(MARK) != SYSTEM:
            member_files.put(record.path("helper.json"), {**told, MARK: SYSTEM})
    return 0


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
    from . import join
    try:
        record = next((record for record in member_files.records() if record.id == args.id), None)
        if record is None or not record.read("helper.json"):
            raise join.Stop(say("not_linked", name=args.id))
        if args.system:
            print(unit_text(record.id, account()), end="")
            return 0
        return take_over(record) if args.take_over else keep(record)
    except (join.Stop, ValueError, OSError) as error:
        print(error, file=sys.stderr)
        return 1
