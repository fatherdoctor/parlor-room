"""The terminal's side of sign-in with passkeys: `parlor-room passkeys on` and `off`, and the link of `key` and of
`enroll-device` in each mode (docs/designs/sign-in.md, sections 4 and 9).

The server runs in another process and its challenges are not reached from here. They end by themselves: each commit
reads the access file anew and finds no passkey and no link.
"""

import http.client
import os
import socket
import ssl
import sys
import threading
import time
from contextlib import suppress
from pathlib import Path
from urllib.parse import urlsplit

from .access import RECOVERY
from .audit import audit
from .first_setup import CONFIG_HELP
from .onboard.words import say
from .onboard.person import NoPerson, is_terminal, need_person
from .passkey_verify import ES256, verify
from .site_config import NO_OPENSSL, NO_PASSKEY_NAME, passkeys_missing


PAGE_SECONDS = 5
PAGE_BYTES = 64 * 1024
PAGE_MARK = b"<title>Parlor Room</title>"  # In web/index.html, the same for every site.
# A public test vector: RFC 6979, appendix A.2.5 (https://www.rfc-editor.org/rfc/rfc6979), the curve P-256 with
# SHA-256 and the message "sample". The key pair is printed there, so nothing here is private.
VECTOR_KEY = {
    "x": bytes.fromhex("60FED4BA255A9D31C961EB74C6356D68C049B8923B61FA6CE669622E60F29FB6"),  # guard: allow the public key of RFC 6979
    "y": bytes.fromhex("7903FE1008B8BC99A41AE9E95628BC64F2F1B20C2D7E9F5177A3C294D4462299"),  # guard: allow the public key of RFC 6979
}
VECTOR_DATA = b"sample"
# The two numbers r and s in DER. Each has its first bit set, so each gets a zero byte in front.
VECTOR_SIGNATURE = bytes.fromhex(
    "3046"
    "022100" "EFD48B2AACB6A8FD1140DD9CD45E81D69D2C877B56AAF991C34D0EA84EAF3716"  # guard: allow the public signature of RFC 6979
    "022100" "F7CB1C942D657C41D436C7A1B6E29F65F3E900DBB9AFF4064DC4AB2F843ACDA8")  # guard: allow the public signature of RFC 6979
# The programs that `readiness` has seen pass. It proves the signatures of each only once.
_proved = set()
# How long `readiness` keeps an answer, good or bad, so that a page which asks again soon starts no process.
ANSWER_SECONDS = 10
# The block sign_in, which holds the path of the program and the name: when it was answered, and the answer.
_answers = {}
_answers_lock = threading.Lock()


class Stopped(Exception):
    """The command ends and changes nothing. The text is for the person; `result` is for the audit record."""

    def __init__(self, text, result="failed"):
        super().__init__(text)
        self.result = result


def add_arguments(commands):
    passkeys = commands.add_parser("passkeys", help="turn sign-in with passkeys on, or go back to links")
    passkeys.add_argument("switch", choices=("on", "off"))
    passkeys.add_argument("config", type=Path, nargs="?", help=CONFIG_HELP)
    passkeys.add_argument("--account", metavar="ID", help="with on: the owner who makes the first passkey")
    passkeys.add_argument("--reset-passkeys", action="store_true",
                          help="with on: confirm removal of the chosen owner's passkeys if their slots are full")
    passkeys.add_argument("--emergency", action="store_true",
                          help="with off: allow link sign-in even when no enabled owner has a free passkey slot")


def openssl_proves(path):
    """Whether the program at `path` takes a known true signature and refuses a known false one. The false one leaves
    the audit record of every refused signature."""
    return (verify(ES256, VECTOR_KEY, VECTOR_DATA, VECTOR_SIGNATURE, openssl=path) is True
            and verify(ES256, VECTOR_KEY, VECTOR_DATA + b".", VECTOR_SIGNATURE, openssl=path) is False)


def readiness(settings):
    """For the one line of Settings and of `doctor` in link mode: "ready", "name_needed" or "openssl_needed", and the
    sentence that says what is missing (None when ready). It only reads, so it asks for no person at a terminal.

    The answer is kept for ANSWER_SECONDS. Requests that come together wait for one look and share its answer."""
    sign_in = settings.site.sign_in
    with _answers_lock:
        kept = _answers.get(sign_in)
        if kept is not None and time.monotonic() - kept[0] < ANSWER_SECONDS:
            return kept[1]
        answer = _look(settings)
        _answers[sign_in] = time.monotonic(), answer
        return answer


def _look(settings):
    """The answer of `readiness`, made anew. It starts `openssl`."""
    missing = passkeys_missing(settings.site)
    if missing:
        return ("name_needed" if missing == NO_PASSKEY_NAME else "openssl_needed"), missing
    path = settings.site.sign_in.openssl
    if path not in _proved:
        if not openssl_proves(path):
            return "openssl_needed", NO_OPENSSL.format(path=path)
        _proved.add(path)
    return "ready", None


def page_answers(settings):
    """Whether the running server gives the page of a link at the canonical origin, as a browser asks for it."""
    sign_in = settings.site.sign_in
    url = urlsplit(sign_in.origin)
    # A browser takes every name under localhost for this computer. Not every resolver does.
    places = map(str, settings.binds) if sign_in.is_local else (url.hostname,)
    return any(_page_at(place, url) for place in places)


def _page_at(place, url):
    port = url.port or (443 if url.scheme == "https" else 80)
    connection = http.client.HTTPConnection(url.hostname, port)
    try:
        sock = socket.create_connection((place, port), timeout=PAGE_SECONDS)
        if url.scheme == "https":
            # The name and the certificate, as a browser checks them. This takes `sock` over, also when it fails.
            sock = ssl.create_default_context().wrap_socket(sock, server_hostname=url.hostname)
        with sock:
            connection.sock = sock
            connection.request("GET", "/", headers={"Host": url.netloc})
            answer = connection.getresponse()
            # Another program on this port, or a sign-in page in front of the site, can answer 200 too.
            return answer.status == 200 and PAGE_MARK in answer.read(PAGE_BYTES)
    except (OSError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def say_off(settings, site):
    """The line of `serve` at its start on a site in link mode that can turn passkeys on. Where something is missing it
    says nothing: `doctor` and Settings say what. It starts `openssl` once at most, and no failure here keeps the server
    from starting."""
    try:
        if settings.access.mode() == "link" and not passkeys_missing(settings.site):
            print(say("passkeys_off", site=site), file=sys.stderr, flush=True)
    except Exception:  # A hint only. What is wrong with the site shows where the server itself needs it.
        pass


def agreed(question):
    """Ask on standard error, so that a link stays alone on standard output. Only "y" or "yes" is a yes."""
    answer = ""
    try:
        print(question, end="", file=sys.stderr, flush=True)
        answer = sys.stdin.readline()
    except (AttributeError, OSError, ValueError):  # No input, or a closed stream.
        pass
    if not (answer.endswith("\n") and is_terminal(sys.stdin) and is_terminal(sys.stderr)):
        # No terminal showed the end of the line here, and the audit record that follows needs a line of its own.
        with suppress(OSError, ValueError):
            print(file=sys.stderr, flush=True)
    return answer.strip().lower() in ("y", "yes")


def can_print():
    """Prove it with an empty line above the link: a write of nothing passes on a closed pipe and on a full disk."""
    try:
        sys.stdout.write("\n")
        sys.stdout.flush()
    except (AttributeError, OSError, ValueError):
        return False
    return True


def terminal_link(settings, reset, account):
    """The value of the link of `key` (`reset`) or of `enroll-device`, and the word before it in the printed link:
    `passkey` in passkey mode, where the page makes a passkey, else `key`. The server never trusts that word.

    In link mode both commands do what they did. In passkey mode both stop while the site is not ready for a passkey.
    `key` then asks, proves that it can write and print, and removes the owner's passkeys, sessions and links in the
    write that makes the new link."""
    access = settings.access
    try:
        mode = access.mode()
    except OSError:
        mode = None  # `issue` says what is wrong with the file.
    if mode != "passkey":
        # The purpose is named: when the mode changes at this moment, `issue` refuses and removes nothing unasked.
        return access.issue(reset=reset, account=account, purpose="session"), "key"
    state, _ = readiness(settings)
    if state == "name_needed":
        # No browser could make a passkey with this link, and `key` would have removed the ones that are there.
        raise Stopped("This site signs in with passkeys, and its configuration has no name for them. Put the block "
                      "sign_in back, or run: parlor-room passkeys off. Nothing was changed.")
    if state != "ready":
        # The server could not check the proof of a new passkey, so this link could not be used either.
        raise Stopped("This site signs in with passkeys, and they need a working program openssl at "
                      f"{settings.site.sign_in.openssl}. Put OpenSSL 1.1.1 or newer there, as a file of root that no "
                      "other account can write, or run: parlor-room passkeys off. Nothing was changed.")
    if not reset:
        return access.issue(reset=False, account=account, purpose="passkey"), "passkey"
    who, label, count = access.owner_passkeys(account)
    cannot = Stopped("Cannot update the access file or print the link. Nothing was changed.")
    if not access.can_write():
        raise cannot
    if not agreed(f"This removes {label}'s {count} passkey{'' if count == 1 else 's'} and signs {label} out "
                  "everywhere. Go on? [y/N] "):
        raise Stopped("Nothing was changed.", "cancelled")
    if not can_print():
        raise cannot
    return access.reset_passkeys(who), "passkey"


def turn_on(settings, account, *, reset_passkeys=False):
    """Prove the four things, in this order, and then make the one link that changes the mode. Returns its line."""
    access, site = settings.access, settings.site
    if access.mode() == "passkey":
        raise Stopped("Passkeys are on already. For a new passkey of an owner, run: parlor-room key")
    missing = passkeys_missing(site)
    if missing:
        raise Stopped(missing)
    if not openssl_proves(site.sign_in.openssl):
        raise Stopped(f"Passkeys stay off: the program at {site.sign_in.openssl} does not tell a true signature from "
                      "a false one; put OpenSSL 1.1.1 or newer there, as a file of root that no other account can write")
    try:
        owner = access.try_way_back(account, reset_passkeys=reset_passkeys)
    except OSError:
        raise Stopped("Passkeys stay off: the access file cannot be written; give its folder to this account "
                      "with mode 0700") from None
    except ValueError as exc:
        raise Stopped(f"Passkeys stay off: {exc}") from None
    if not page_answers(settings):
        raise Stopped(f"Passkeys stay off: Parlor Room does not answer at {site.sign_in.origin}; start "
                      "its server (parlor-room serve) at that address and run this again")
    if reset_passkeys:
        _, label, count = access.owner_passkeys(owner)
        if not agreed(f"This removes all {count} of {label}'s passkeys and ends the sign-ins they made. "
                      "Go on? [y/N] "):
            raise Stopped("Nothing was changed.", "cancelled")
        if not can_print():
            raise Stopped("Cannot print the link. Nothing was changed.")
    value = access.mode_change_link(owner, reset_passkeys=reset_passkeys)
    return f"{site.sign_in.origin}/#passkey={value}"


def turn_off(settings, account, *, emergency=False):
    access = settings.access
    mode = access.mode()
    if mode != "passkey":
        raise Stopped("Passkeys are off already." if mode else RECOVERY)
    warning = (" If no enabled owner has a free passkey slot, turning passkeys back on will require a reset."
               if emergency else "")
    if not agreed("This turns passkeys off. A link from this terminal then signs a browser in, and whoever holds a "
                  f"session's cookie does every act of its role with no touch.{warning} Go on? [y/N] "):
        raise Stopped("Nothing was changed.", "cancelled")
    access.set_link_mode(emergency=emergency)
    return ("Passkeys are off. A link of parlor-room key or enroll-device signs a browser in again, and a session's "
            "cookie alone does every act of its role. The passkeys are kept. Turn them on again: parlor-room passkeys on")


def run(args, settings):
    """`passkeys on` or `passkeys off`, for the same person as `key`: no agent above, and a terminal or the configured
    enrollment account. A refusal leaves one audit record and prints and changes nothing. Returns the exit status."""
    action = f"passkeys_{args.switch}"
    try:
        # A configured enrollment account stands in for the terminal, and never for the check for an agent.
        need_person(terminal=settings.enrollment_uid is None)
    except NoPerson as exc:
        audit(action, "refused")
        print(exc, file=sys.stderr)
        return 1
    if settings.enrollment_uid not in (None, os.geteuid()):
        audit(action, "refused")
        print("Use the configured enrollment account", file=sys.stderr)
        return 2
    try:
        emergency = getattr(args, "emergency", False)
        reset_passkeys = getattr(args, "reset_passkeys", False)
        if args.switch == "on":
            if emergency:
                raise Stopped("--emergency is only for passkeys off")
            line = turn_on(settings, args.account, reset_passkeys=reset_passkeys)
        else:
            if reset_passkeys:
                raise Stopped("--reset-passkeys is only for passkeys on")
            line = turn_off(settings, args.account, emergency=emergency)
    except Stopped as exc:
        audit(action, exc.result)
        print(exc, file=sys.stderr)
        return 1
    except (OSError, ValueError) as exc:
        audit(action, "failed")
        print(exc if isinstance(exc, ValueError) else "Cannot update the access file", file=sys.stderr)
        return 1
    audit(action, "accepted")
    print(line)
    return 0
