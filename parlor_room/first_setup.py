"""First setup and the configuration check, run by the owner from a terminal on the host.

Setup writes a working site with no sessions, or reopens an existing configuration and changes only the site
fields it was given: sessions, labels, grants and listeners stay as they were. Both paths save through
`config_store`, with the same validation that `serve` uses, so setup never writes a file the room would refuse.
"""

import copy
import os
import shlex
import stat
from pathlib import Path

from .config_store import (ConfigError, checked, last_good_path, read_config, read_served_config, restore_last_good, save_config,
                           validated)
from .onboard.paths import site_file
from .site_config import DEFAULT_SITE, DISPLAY_CHOICES, SCHEMA_VERSION, upgrade


SITE_OPTIONS = ("name", "time_zone")
DEFAULT_PORT = 8447
# A host of its own: under plain `localhost` every other program of this computer would share the cookie.
LOCAL_NAME = "parlor.localhost"
CONFIG_HELP = "the configuration (default: ~/.config/parlor-room/site.json)"


def add_arguments(commands):
    setup = commands.add_parser("setup", help="create a site with no sessions, or change site fields only")
    setup.add_argument("config", type=Path, nargs="?", help=CONFIG_HELP)
    setup.add_argument("--name", help="the site name shown in the page")
    setup.add_argument("--time-zone", dest="time_zone", help="an IANA name such as America/Chicago")
    for field, choices in DISPLAY_CHOICES.items():
        setup.add_argument(f"--{field.replace('_', '-')}", dest=field, choices=choices,
                           help=f"the site's default {field.replace('_', ' ')}")
    # No parser default: setup must tell a port that was given from one that was not.
    setup.add_argument("--port", type=int, help=f"loopback port for a new configuration (default: {DEFAULT_PORT})")
    setup.add_argument("--access-file", dest="access_file", type=Path,
                       help="access record for a new configuration (default: access/access.json beside it)")
    check = commands.add_parser("check", help="validate a configuration; --restore puts back the last good copy")
    check.add_argument("config", type=Path, nargs="?", help=CONFIG_HELP)
    check.add_argument("--restore", action="store_true", help="replace a refused file with its last good copy")


def new_config(path, port, access_file):
    """A loopback-only site with no sessions: it serves at once and shows the empty first-setup page."""
    if port is None:
        port = DEFAULT_PORT
    if type(port) is not int or not 0 < port < 65536:
        raise ConfigError("The port is a number from 1 to 65535")
    access_file = Path(access_file) if access_file else Path(path).absolute().parent / "access" / "access.json"
    # The address stays first: `key` and setup take the first loopback host.
    return {"schema": SCHEMA_VERSION, "site": copy.deepcopy(DEFAULT_SITE), "binds": ["127.0.0.1"], "port": port,
            "clients": ["127.0.0.1/32"], "hosts": [f"127.0.0.1:{port}", f"{LOCAL_NAME}:{port}"],
            "sign_in": {"name": LOCAL_NAME}, "access_file": str(access_file.absolute()), "sessions": []}


def apply_site(config, answers):
    """Return a copy with only the site fields that were given changed."""
    updated = upgrade(config)
    site = updated.setdefault("site", {})
    for field in SITE_OPTIONS:
        if answers.get(field) is not None:
            site[field] = answers[field]
    for field in DISPLAY_CHOICES:
        if answers.get(field) is not None:
            site.setdefault("display", {})[field] = answers[field]
    return updated


def access_readiness(access_file):
    """Say whether the access record's folder is private to this account, as enrollment needs."""
    folder = Path(access_file).parent
    try:
        info = folder.stat()
    except FileNotFoundError:
        return f"not ready: create {folder} with mode 0700"
    if not stat.S_ISDIR(info.st_mode):
        return f"not ready: {folder} is not a folder"
    if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
        return f"not ready: {folder} must belong to this account with mode 0700"
    return "ready"


def prepare_access_folder(access_file):
    folder = Path(access_file).parent
    if not folder.exists():
        folder.mkdir(mode=0o700, parents=True)


def run_setup(args, settings_type, *, make_config=new_config):
    # Reopening setup on a refused file would replace settings the owner still needs, so it stops instead.
    try:
        current = read_config(args.config)
        validated(current, settings_type)
    except FileNotFoundError:
        current = None
    except ConfigError as exc:
        # The hint is a command for a shell to paste, so a path with a space or an apostrophe stays one word.
        raise ConfigError(f"Refused: {exc}. Run: parlor-room check {shlex.quote(str(args.config))}") from exc
    if current is not None and (args.port is not None or args.access_file is not None):
        raise ConfigError("--port and --access-file apply only to a new configuration; edit the file to change them")
    if current is None:
        current_config = make_config(args.config, args.port, args.access_file)
    else:
        current_config = current
    config = apply_site(current_config, vars(args))
    if current is None and args.config == site_file():
        # Nobody typed this folder, so nobody made it. A refused configuration still leaves nothing behind.
        validated(config, settings_type)
        args.config.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    save_config(args.config, config, settings_type)
    if current is None:
        prepare_access_folder(config["access_file"])
    report(settings_type(config), config, "Saved")


def account_name(uid=None):
    """The name of an account, for the command that gives a file back to it and for the owner of a file."""
    import pwd  # Not on Windows, where the warning line is never printed.
    uid = os.geteuid() if uid is None else uid
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:  # An account of a container can have no name.
        return str(uid)


def openness_of(path, info, opens, closes):
    """Add what another account can do with `path` to the two lists, and the command that closes it."""
    if info.st_uid not in (os.geteuid(), 0):
        opens.append(f"{path} belongs to {account_name(info.st_uid)}")
        # As root, a chown would take the file from the account that serves it, so the line names the owner only.
        if os.geteuid():
            closes.append(f"chown {account_name()} {shlex.quote(str(path))}")
    # A folder with the sticky bit counts as closed: there nobody can rename a file over this one.
    if info.st_mode & 0o022 and not (stat.S_ISDIR(info.st_mode) and info.st_mode & stat.S_ISVTX):
        opens.append(f"{path} can be written by another account")
        closes.append(f"chmod go-w {shlex.quote(str(path))}")


def config_openness(path):
    """One line about a configuration that another account can change, or None when only this account and root can.

    The line names the paths it looked at and nothing of the file: the file as it was typed, the folder of that path,
    and the folder of the real file, so a link into an open folder is named too.
    """
    if os.name == "nt":
        return None
    typed = Path(path)
    try:
        info = typed.stat()
    except OSError:
        return None
    opens, closes = [], []
    openness_of(typed, info, opens, closes)
    folders = [typed.absolute().parent, Path(os.path.realpath(typed)).parent]
    for index, folder in enumerate(folders):
        if any(os.path.realpath(folder) == os.path.realpath(other) for other in folders[:index]):
            continue
        try:
            openness_of(folder, folder.stat(), opens, closes)
        except OSError:
            continue
    if not opens:
        return None
    line = f"Warning: {'; '.join(opens)}"
    # With nothing to close, as when root finds the file of a service account, the line names the owner only.
    return f"{line}. Close it: {'; '.join(closes)}" if closes else line


def run_check(args, settings_type):
    if args.restore:
        # The recovery copy is older than a valid file, so restoring over one would undo the owner's last change.
        if checked(args.config, settings_type) is not None:
            raise ConfigError("The configuration is valid; nothing was restored")
        config = restore_last_good(args.config, settings_type)
        settings = settings_type(config)
        report(settings, config, "Restored the last good copy")
        report_rooms(settings, config)
        return
    try:
        config = read_served_config(args.config)
        settings = validated(config, settings_type)
    except (OSError, ConfigError) as exc:
        # The hint is a command for a shell to paste, so a path with a space or an apostrophe stays one word.
        hint = (f" A last good copy exists: parlor-room check {shlex.quote(str(args.config))} --restore"
                if last_good_path(args.config).exists() else "")
        raise ConfigError(f"Refused: {exc}.{hint}") from exc
    report(settings, config, "Valid")
    # A warning only: a site that runs today must run after the update, so `serve` starts as before.
    warning = config_openness(args.config)
    if warning:
        print(warning)
    report_rooms(settings, config)


def report_rooms(settings, config):
    """At most one line: what the owner still has to know about the rooms of this configuration."""
    if settings.room is not None:
        print(f'Room "{settings.room.label}": after the first start the page owns it. Rename it, change its agents and '
              "delete it there; its block then gives only the rows of its agents.")
    elif config.get("registrations") and "agent_socket" not in config:
        # The default socket lies in the private folder `room_data`, so no other account can reach it.
        example = Path(config["access_file"]).absolute().parent / "agents.sock"
        print("Rooms: only agents of this account can reach them now. For agents of other accounts add the key "
              f'"agent_socket", for example "agent_socket": "{example}". Choose a folder that those accounts can enter '
              "when this one is private.")


def hosts_line(settings):
    """The sentence for a browser that does not find a name under localhost, or None for another name."""
    sign_in = settings.site.sign_in
    if sign_in is None or not sign_in.is_local or sign_in.name == "localhost":
        return None
    # Safari leaves the name to the system, and not every macOS knows it (bugs.webkit.org, bug 160504).
    address = next((bind for bind in settings.binds if bind.version == 4), settings.binds[0])
    return ("If a browser does not find this name (Safari on an older macOS), add this line to the hosts file of the "
            f"computer with the browser: {address} {sign_in.name}")


def report(settings, config, outcome):
    print(f"{outcome}: site \"{settings.site.name}\", {len(settings.sessions)} session(s)")
    sign_in = settings.site.sign_in
    if sign_in is not None:
        print(f"Address: {sign_in.origin}")
        if line := hosts_line(settings):
            print(line)
    print(f"Owner access: {access_readiness(config['access_file'])}")
    if not settings.sessions:
        print("No agents yet. The page offers Add an agent; see the README.")
    for session in settings.sessions.values():
        print(f"Session {session.id} ({session.provider}): {session.read()['status']}")
