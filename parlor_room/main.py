"""Open Parlor Room without starting a provider process."""

import argparse
import os
import ssl
import sys
import threading
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace

from . import sessions
from .audit import audit
from .config_store import ConfigError, read_served_config, validated
from .first_setup import add_arguments as add_setup_arguments, run_check, run_setup
from .registry import confirm, join, link, unlink
from .room import cli as member_cli
from .server import UPLOADS_AT_ONCE, ClientSlots, HistoryLimits, Server


def main(argv=None):
    # The docstring of this module is the first text of --help.
    parser = argparse.ArgumentParser(prog="parlor-room", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("serve", help="serve the configured private room").add_argument("config", type=Path)
    for command, help_text in (("key", "reset access and create a one-use link"),
                               ("enroll-device", "create an additional one-use device link")):
        enrollment = commands.add_parser(command, help=help_text)
        enrollment.add_argument("config", type=Path)
        enrollment.add_argument("origin")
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
    args = parser.parse_args(argv)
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
    if args.command in ("setup", "check"):
        try:
            (run_setup if args.command == "setup" else run_check)(args, sessions.Settings)
        except (OSError, ConfigError) as exc:
            parser.exit(1, f"parlor-room: {exc}\n")
        return
    try:
        settings = validated(read_served_config(args.config), sessions.Settings)
    except ConfigError as exc:
        parser.exit(1, f"parlor-room: Refused: {exc}. Run: parlor-room check {args.config}\n")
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
    if args.command != "serve":
        origin = args.origin
        can_enroll = (sys.stdout.isatty() if settings.enrollment_uid is None
                      else os.geteuid() == settings.enrollment_uid)
        if not can_enroll or origin not in {f"{settings.scheme}://{host}" for host in settings.hosts}:
            parser.error("Use the configured enrollment account and origin")
        action = "reset_access" if args.command == "key" else "create_enrollment"
        try:
            key = settings.access.issue(reset=args.command == "key")
        except (OSError, ValueError):
            audit(action, "failed")
            raise
        audit(action, "accepted")
        print(f"{origin}/#key={key}")
        return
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
        # A site without a room can make its first one on the page. A Windows host runs no room at all.
        from . import room
        if not room.WINDOWS:
            from .room import service
            try:
                listeners.enter_context(service.running(settings))
            except (OSError, ValueError) as exc:
                parser.exit(1, f"parlor-room: The room does not start: {exc}\n")
        servers = [listeners.enter_context(Server(settings, address, connections, streams, client_slots,
                                                  history_limits, uploads))
                   for address in settings.binds]
        for server in servers:
            server.tls = tls
        for server in servers[1:]:
            threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            servers[0].serve_forever()
        finally:
            for server in servers[1:]:
                server.shutdown()
