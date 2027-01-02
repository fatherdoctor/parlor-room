"""Terminal commands for one exchange room (design 3.3, 3.10 and 3.11)."""

import getpass
import os
import sys
import warnings

from ..onboard import person
from . import NotBuilt, keys, module, records


_OK, _, _, _, _, _FORCE_REFUSED, *_ = records.CARRIER_RESULTS
_PENDING = records.LINK_WORDS[-1]


def _refuse(message):
    print(message, file=sys.stderr)
    return 1


def _invitation():
    if not person.is_terminal(sys.stdin):
        # Only the configured enrollment account can reach this with redirected input.
        return sys.stdin.readline(records.MAX_LINE + 2).rstrip("\r\n")
    with warnings.catch_warnings():
        # Never fall back to echoing the invitation on a terminal.
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass("Paste the private invitation here: ")


def _pair(args, settings, room):
    uid = settings.enrollment_uid
    person.need_person(terminal=uid is None)
    if uid is not None and uid != os.geteuid():
        return _refuse("Use the configured enrollment account.")

    block = room.exchange
    label = settings.site.name[:records.MAX_LABEL].rstrip()
    pairing = keys.Keys(block.pair_file, room.id, block.site_slug, label)
    action = args.exchange_action
    if action == "cut":
        pairing.cut()
        print("The link is cut. An operation already allowed may still finish.")
    elif action == "accept":
        try:
            pairing.accept(_invitation())
        except ValueError:
            return _refuse("Cannot use this invitation. Ask the other site for a new one.")
        print("Invitation accepted. Compare the check digits before confirming.")
    elif action in ("invite", "rekey"):
        value = pairing.invite() if action == "invite" else pairing.rekey(distrust=args.distrust)
        print("Give this invitation privately to the other site's owner. It is shown only once.", file=sys.stderr)
        print(value)
    else:
        return _refuse("Unknown exchange command.")
    return 0


def _setup(block):
    if os.geteuid() != block.carrier_uid:
        return _refuse("Run the setup check as the configured carrier account.")

    # The carrier gets the repository and branch IDs from need. Only it owns the
    # push journal. Its setup try returns the same reports as the status verb.
    try:
        # Only the carrier file names the state folder. Guessing it could bypass a running carrier's lock.
        print("Path to the file used by exchange carrier:", file=sys.stderr)
        loop = module("carrier").configured(input(), socket_path=block.carrier_socket)
        report = loop.setup_check()
        fetch, push = report["fetch"], report["push"]
        if (fetch["result"] not in records.CARRIER_RESULTS or push["result"] not in records.CARRIER_RESULTS
                or type(report["rewrite_supported"]) is not bool):
            raise ValueError
    except (KeyError, TypeError, ValueError, OSError, RuntimeError):
        return _refuse("Could not check repository access. Check the carrier connection and sign-in.")
    readable = fetch["result"] == _OK
    writable = push["result"] in (_OK, _FORCE_REFUSED)
    print("Can write this site's branch." if writable else "Could not write this site's branch.")
    if readable and fetch.get("detail") == _PENDING:
        print("Repository reachable. Reading the other site's branch is pending.")
    else:
        print("Can read the other site's branch." if readable else "Could not read the other site's branch.")
    if not (readable and writable):
        print("Could not verify whether cleanup is allowed.")
        return 1
    if push["result"] == _FORCE_REFUSED or report["rewrite_supported"] is False:
        print("Cleanup was refused. Chat can continue, but old messages stay longer.")
    else:
        print("Can rewrite this site's branch for cleanup.")
    return 0


def run(args, settings):
    """Return the process status without repeating private input or carrier diagnostics."""
    try:
        if args.exchange_action == "carrier":
            return module("carrier").run(args.file)
        room = next((room for room in settings.rooms if room.id == args.room), None)
        if room is None or room.exchange is None:
            return _refuse("Choose a shared room with an exchange.")
        if args.exchange_action == "setup-check":
            return _setup(room.exchange)
        return _pair(args, settings, room)
    except person.NoPerson as error:
        return _refuse(str(error))
    except NotBuilt:
        return _refuse("The exchange carrier is unavailable in this version.")
    except (EOFError, KeyboardInterrupt, getpass.GetPassWarning):
        return _refuse("Exchange command canceled.")
    except (ValueError, OSError, RuntimeError):
        return _refuse("Exchange command failed. Check the pairing state and file permissions.")
