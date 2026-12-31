"""Open Parlor Room without starting a provider process."""

import argparse
import errno
import ipaddress
import os
import shlex
import ssl
import sys
import threading
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

from . import exchange, onboard, passkeys_command, sessions
from .access import RECOVERY
from .audit import audit
from .config_store import ConfigError, last_good_path, read_served_config, validated
from .first_setup import CONFIG_HELP, add_arguments as add_setup_arguments, run_check, run_setup
from .onboard.paths import site_file
from .onboard.person import NoPerson, need_person
from .onboard.words import say
from .registry import confirm, join, link, unlink
from .room import cli as member_cli
from .server import UPLOADS_AT_ONCE, ClientSlots, HistoryLimits, Server
from .version import version


def is_loopback(host):
    name = urlsplit(f"//{host}").hostname or ""
    try:
        # A browser takes every name under localhost for this computer.
        return name == "localhost" or name.endswith(".localhost") or ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def add_new_commands(commands):
    """Add the parsers of `onboard.commands()`; return the function of each new command by its name."""
    functions = {}
    for module in onboard.commands():
        known = set(commands.choices)
        module.add_arguments(commands)
        functions.update(dict.fromkeys(set(commands.choices) - known, module.run))
    return functions


# Check the enabled site's modules before either listener opens.
REMOTE_MODULES = ("config", "hosts", "pins", "hub", "listener", "adapter", "api")


def remote_listeners(settings):
    """The context manager that creates every remote listener of an enabled site, or refuses: the one of
    `remote.listener.running(settings)`, once every module above is built. A module whose file is not
    there yet is a generic startup refusal; a broken module is never hidden and travels on. The serve
    path enters the manager in its ExitStack, so the listeners close with it on the way out."""
    from . import remote
    try:
        for name in REMOTE_MODULES:
            remote.module(name)
    except remote.NotBuilt:
        raise ValueError("The remote listeners are not built in this version") from None
    settings.check_remote_access()
    return remote.module("listener").running(settings)


def add_exchange_arguments(commands):
    """The parser of `exchange` (docs/designs/v05-exchange-room.md, sections 3.3 and 3.14). `exchange/cli.py` runs each
    action: `run(args, settings)` returns the exit status. `carrier` can run as another account, which cannot read the
    configuration of the site, so its `settings` is None and `args.file` names its own file."""
    parser = commands.add_parser("exchange", help="pair the exchange room with another site, or run its carrier")
    actions = parser.add_subparsers(dest="exchange_action", required=True)
    for action, help_text in (("invite", "start a pairing and print its invitation once"),
                              ("accept", "read an invitation from the terminal, never from an argument"),
                              ("rekey", "start a key change of a confirmed pairing and print its invitation once"),
                              ("cut", "cut off the other site; needs no running server"),
                              ("setup-check", "try what the carrier can read and write in the shared repository")):
        sub = actions.add_parser(action, help=help_text)
        sub.add_argument("config", type=Path)
        sub.add_argument("room")
        if action == "rekey":
            sub.add_argument("--distrust", action="store_true", help="take nothing more of the time before the change")
    carrier = actions.add_parser("carrier", help="run the carrier of the exchange room")
    carrier.add_argument("file", type=Path)


# An argument of these can be a private value in the wrong place, so an error never repeats the arguments.
QUIET_COMMANDS = ("connector", "exchange")


def main(argv=None):
    # The docstring of this module is the first text of --help.
    raw = list(sys.argv[1:] if argv is None else argv)
    class SafeParser(argparse.ArgumentParser):
        def error(self, message):
            if raw and raw[0] in QUIET_COMMANDS:
                self.exit(2, f"parlor-room: Invalid {raw[0]} arguments\n")
            super().error(message)

    parser = SafeParser(prog="parlor-room", description=__doc__)
    parser.add_argument("--version", action="version", version=f"Parlor Room {version()}")
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="serve the configured private room")
    serve.add_argument("config", type=Path, nargs="?", help=CONFIG_HELP)
    for command, help_text in (("key", "reset access and create a one-use link; with passkeys on, replace an owner's passkeys"),
                               ("enroll-device", "create an additional one-use device link")):
        enrollment = commands.add_parser(command, help=help_text)
        enrollment.add_argument("config", type=Path, nargs="?", help=CONFIG_HELP)
        enrollment.add_argument("--account", metavar="ID", help="the account to sign in")
        enrollment.add_argument("origin", nargs="?", help="one address of the site; the link has the address of sign_in "
                                                          "(default for a site without it: its first loopback host)")
    passkeys_command.add_arguments(commands)
    linker = commands.add_parser("link", help="as an agent's owner, register its session in a grant folder")
    linker.add_argument("folder", type=Path)
    linker.add_argument("--provider", required=True)
    linker.add_argument("--transcript")
    linker.add_argument("--read-socket")
    linker.add_argument("--input-socket")
    linker.add_argument("--pid", type=int, help="the provider process, pinned by its start time")
    linker.add_argument("--id", help="a unique session ID; the default is the next free <provider>-<folder tag>-<n>")
    linker.add_argument("--label")
    linker.add_argument("--send", action="store_true", help="ask for sends; the grant must allow them")
    linker.add_argument("--room", action="store_true", help="also let the agent into the rooms of the site; needs --id and --handle")
    linker.add_argument("--handle", help="with --room: the name after the @, 2 to 24 characters of a-z, 0-9 and -")
    linker.add_argument("--no-wake", action="store_true", help="with --room: make no wake switch at the first link")
    linker.add_argument("--wake-socket", help="with --room: the socket of its wake endpoint; the default is FOLDER/ID.wake.sock, for Codex the read socket")
    linker.add_argument("--socket", help="with the first --room of an account: the member socket of the site")
    linker.add_argument("--console-uid", type=int, help="with the first --room of an account: the UID that runs Parlor Room")
    unlinker = commands.add_parser("unlink", help="as an agent's owner, remove its registration")
    unlinker.add_argument("folder", type=Path)
    unlinker.add_argument("id")
    notes = commands.add_parser("notes", help="say how many notes the members of each room wrote, and what they cost")
    notes.add_argument("config", type=Path)
    add_setup_arguments(commands)
    member_cli.add_arguments(commands)
    host = commands.add_parser("host", help="manage remote hosts")
    host_actions = host.add_subparsers(dest="host_action", required=True)
    code = host_actions.add_parser("code")
    code.add_argument("config", type=Path)
    code.add_argument("--host", required=True)
    code.add_argument("--provider", required=True)
    code.add_argument("--id")
    code.add_argument("--label")
    code.add_argument("--url")
    for action in ("list", "remove", "cert"):
        sub = host_actions.add_parser(action)
        sub.add_argument("config", type=Path)
        if action == "remove":
            sub.add_argument("id")
    connector = commands.add_parser("connector", help="manage an outbound connector")
    connector_actions = connector.add_subparsers(dest="connector_action", required=True)
    enroll = connector_actions.add_parser("enroll")
    enroll.add_argument("folder", type=Path)
    enroll.add_argument("code", nargs="?")
    enroll.add_argument("--session", required=True)
    enroll.add_argument("--root", action="append", required=True)
    run = connector_actions.add_parser("run")
    run.add_argument("folder", type=Path)
    run.add_argument("--root", action="append", required=True)
    for action in ("leave", "status"):
        sub = connector_actions.add_parser(action)
        sub.add_argument("folder", type=Path)
        if action == "leave":
            sub.add_argument("chat")
    add_exchange_arguments(commands)
    new_commands = add_new_commands(commands)
    # Argument errors must never repeat a private enrollment operand.
    if raw and raw[0] == "connector":
        args, unknown = parser.parse_known_args(raw)
        if unknown:
            parser.exit(2, "parlor-room: Invalid connector arguments\n")
    else:
        args = parser.parse_args(raw)
    if args.command == "connector":
        from .remote import connector_cli
        status = connector_cli.run(args)
        if status:
            parser.exit(status)
        return
    if args.command == "exchange":
        try:
            exchange_cli = exchange.module("cli")
        except exchange.NotBuilt:
            parser.exit(1, "parlor-room: The exchange commands are not built in this version\n")
        if args.exchange_action == "carrier":
            status = exchange_cli.run(args, None)
            if status:
                parser.exit(status)
            return
    if args.command in new_commands:
        status = new_commands[args.command](args)
        if status:
            parser.exit(status)
        return
    if args.command == "member":
        # The member command runs as an agent's own account. It reads no console configuration; room/cli.py
        # owns its options and its exit status.
        status = member_cli.run(args)
        if status:
            parser.exit(status)
        return
    if args.command in ("link", "unlink"):
        try:
            if args.command == "unlink":
                unlink(args.folder, args.id)
                print(f"Removed {args.id}. Parlor Room drops it on its next read.")
            else:
                room, lines = None, []
                if args.room:
                    member_file, room, lines = join(args.folder, args.id, args.handle, pinned=args.pid is not None,
                                                    wake_socket=args.wake_socket, read_socket=args.read_socket,
                                                    member_socket=args.socket, console_uid=args.console_uid, wake=not args.no_wake)
                identifier = link(args.folder, args.provider, transcript=args.transcript,
                                  read_socket=args.read_socket, input_socket=args.input_socket, pid=args.pid,
                                  identifier=args.id, label=args.label, send=args.send, room=room)
                print(f"Linked {identifier}. Parlor Room verifies it and adds it on its next read.")
                if args.room:
                    lines.append(confirm(member_file, args.id, args.handle))
                for line in filter(None, lines):
                    print(line)
        except (OSError, ValueError) as error:
            parser.error(str(error))
        return
    if args.config is None:
        try:
            args.config = site_file()
        except ValueError as error:
            parser.exit(1, f"parlor-room: {error}\n")
        # A lost file with a recovery copy is a case for `check`, which names --restore.
        if args.command != "setup" and not args.config.exists():
            restorable = last_good_path(args.config).exists()
            if not restorable or args.command != "check":
                parser.exit(1, say("lost_site" if restorable else "no_site") + "\n")
    if args.command in ("setup", "check"):
        try:
            (run_setup if args.command == "setup" else run_check)(args, sessions.Settings)
        except (OSError, ConfigError) as exc:
            parser.exit(1, f"parlor-room: {exc}\n")
        return
    try:
        config = read_served_config(args.config)
        settings = validated(config, sessions.Settings)
    except (OSError, ConfigError) as exc:
        # OSError too: an address typed alone lands in the place of the configuration.
        # The hint is a command for a shell to paste, so a path with a space or an apostrophe stays one word.
        parser.exit(1, f"parlor-room: Refused: {exc}. Run: parlor-room check {shlex.quote(str(args.config))}\n")
    if args.command == "host":
        from .remote import cli
        status = cli.run(args, settings)
        if status:
            parser.exit(status)
        return
    if args.command == "exchange":
        status = exchange_cli.run(args, settings)
        if status:
            parser.exit(status)
        return
    if args.command == "notes":
        # The server can run beside this, so nothing here opens a room as the server does.
        from .room import catalog, store
        try:
            rooms = catalog.Catalog.listed(settings)
        except store.DATABASE_ERRORS:
            parser.exit(1, "parlor-room: The list of the rooms cannot be read by this account\n")
        for label, database, notes in rooms:
            try:
                with store.Database(SimpleNamespace(id="", database=database)).look() as tx:
                    numbers = store.Notes.report(tx)
            except FileNotFoundError:
                numbers = "nothing is counted yet"
            except store.DATABASE_ERRORS:
                parser.exit(1, f"parlor-room: The database of {label} cannot be read by this account\n")
            print(f"{label}: {numbers}{'' if notes else ' (notes are off)'}")
        return
    if args.command == "passkeys":
        status = passkeys_command.run(args, settings)
        if status:
            parser.exit(status)
        return
    if args.command != "serve":
        action = "reset_access" if args.command == "key" else "create_enrollment"
        try:
            # A configured enrollment account stands in for the terminal, and never for the check for an agent.
            need_person(terminal=settings.enrollment_uid is None)
        except NoPerson as exc:
            audit(action, "refused")
            parser.exit(1, f"{exc}\n")
        origin, sign_in = args.origin, settings.site.sign_in
        if origin is None and sign_in is None:
            # From the file: `settings.hosts` has no order.
            host = next(filter(is_loopback, config["hosts"]), None)
            if host is None:
                parser.exit(1, "This site has no loopback address. Name one of its addresses: "
                               f"parlor-room {args.command} {args.config} ORIGIN\n")
            origin = f"{settings.scheme}://{host}"
        if (settings.enrollment_uid not in (None, os.geteuid())
                or origin is not None and origin not in {f"{settings.scheme}://{host}" for host in settings.hosts}):
            parser.error("Use the configured enrollment account and origin")
        if sign_in is not None:
            # The one canonical origin, as a browser shows it: a passkey belongs to this name and to no other.
            origin = sign_in.origin
        try:
            value, word = passkeys_command.terminal_link(settings, args.command == "key", args.account)
        except passkeys_command.Stopped as exc:
            audit(action, exc.result)
            parser.exit(1, f"{exc}\n")
        except ValueError as exc:
            audit(action, "failed")
            parser.exit(1, f"{exc}\n")
        except OSError:
            audit(action, "failed")
            parser.exit(1, "Cannot update the access file\n")
        audit(action, "accepted")
        # The page reads the word to choose its screen. The stored purpose of the link decides, never this word.
        print(f"{origin}/#{word}={value}")
        return
    if settings.access.needs_recovery():
        print(RECOVERY, file=sys.stderr)
    passkeys_command.say_off(settings, "" if args.config == site_file() else f" {shlex.quote(str(args.config))}")
    tls = None
    if settings.certificate:
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(settings.certificate, settings.private_key)
    connections = threading.BoundedSemaphore(16)
    streams = threading.BoundedSemaphore(8)
    client_slots = ClientSlots()
    history_limits = HistoryLimits()
    uploads = threading.BoundedSemaphore(UPLOADS_AT_ONCE)
    with ExitStack() as listeners:
        if settings.remote_runtime is not None:
            # The remote listeners come before the primary and the room: a site that cannot serve its
            # remote family opens no other listener. This same ExitStack closes them on the way out.
            try:
                listeners.enter_context(remote_listeners(settings))
                if (remote_service := getattr(settings, "remote_service", None)) is not None:
                    # `host remove` runs in another process: its removal clears the memory of this one too.
                    from .remote.hub import watching
                    listeners.enter_context(watching(remote_service))
            except (OSError, ValueError) as exc:
                parser.exit(1, f"parlor-room: The remote does not start: {exc}\n")
        # A site without a room can make its first one on the page. A Windows host runs no room at all.
        from . import room
        if not room.WINDOWS:
            from .room import service
            try:
                listeners.enter_context(service.running(settings))
            except (OSError, ValueError) as exc:
                parser.exit(1, f"parlor-room: The room does not start: {exc}\n")
        try:
            servers = [listeners.enter_context(Server(settings, address, connections, streams, client_slots,
                                                      history_limits, uploads))
                       for address in settings.binds]
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE:
                raise
            # The exit leaves through the ExitStack, which closes the listeners and the room that did open.
            parser.exit(1, f"parlor-room: Port {settings.port} is already in use. "
                           f"Run: parlor-room doctor {shlex.quote(str(args.config))}\n")
        for server in servers:
            server.tls = tls
        for server in servers[1:]:
            threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            servers[0].serve_forever()
        finally:
            for server in servers[1:]:
                server.shutdown()
