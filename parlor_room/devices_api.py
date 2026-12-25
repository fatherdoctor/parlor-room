"""The routes of passkeys, of a lost device and of an owner's sign-in link (docs/designs/sign-in.md, sections 3 and 4).

    POST /api/passkeys/label  {passkey, label}  one of the caller's own passkeys
    POST /api/passkeys/remove {passkey}         one of the caller's own; an owner: of any person
    POST /api/passkeys/lost   {passkey}         one of the caller's own: {report, entries}
    POST /api/passkeys/lost/clean {report, remove: [entry IDs]}  {ok, entries}
    POST /api/accounts/link   {account}         {link, seconds}, as /api/devices/link gives it

All are of passkey mode only. A passkey is named by its short public ID, as `/api/me` gives it. The entries are what
the lost passkey authorized (`access_history.entries`); the clean-up removes only entries of that list and only takes
away, so it leaves no act.
"""

import time

from . import access_history
from .access import public_id
from .access_api import CHECKS, Refused, change, passkey_link, with_accounts
from .passkey_api import challenges_of
from .routes import Response, Route, capabilities


LABEL = ("POST", "/api/passkeys/label")
REMOVE = ("POST", "/api/passkeys/remove")
LOST = ("POST", "/api/passkeys/lost")
CLEAN = ("POST", "/api/passkeys/lost/clean")
ACCOUNT_LINK = ("POST", "/api/accounts/link")


def _text(value):
    return isinstance(value, str)


def _entry_ids(value):
    return isinstance(value, list) and bool(value) and all(map(_text, value)) and len(set(value)) == len(value)


GOOD = {"passkey": _text, "account": _text, "label": CHECKS["label"], "report": _text, "remove": _entry_ids}


def _check_body(body, *names):
    if not isinstance(body, dict) or set(body) != set(names):
        raise Refused(422, "invalid_key")
    for name in names:
        if not GOOD[name](body[name]):
            raise Refused(422, f"invalid_{name}")


def _change(request, key, audit, names, edit):
    """One change in passkey mode: `edit(record, actor)` runs under the lock, after every check."""
    def checked(record, actor):
        if record["sign_in"]["mode"] != "passkey":
            raise Refused(409, "link_mode")
        _check_body(request.body, *names)
        edit(record, actor)

    return change(request, key, audit, checked)


def _change_passkey(request, key, audit, names, act, missing=None):
    """One change to the passkey that the body names: `act(record, row)` runs under the lock. An owner reaches another
    person's passkey only where the route removes it. `missing(record, actor)` is asked before the 404."""
    def edit(record, actor):
        others = key == REMOVE and "administer" in capabilities(actor["role"])
        # Another person's passkey is, for everybody who may not reach it, the same as one that does not exist.
        row = next((row for row in record["passkeys"] if public_id(row["id"]) == request.body["passkey"]
                    and (others or row["account"] == actor["id"])), None)
        if row is None:
            if missing:
                missing(record, actor)
            raise Refused(404, "unknown_passkey")
        audit.update(passkey=public_id(row["id"]), subject_id=row["account"])
        act(record, row)

    return _change(request, key, audit, names, edit)


def label(request, audit):
    def rename(record, row):
        row["label"] = request.body["label"]

    return _change_passkey(request, LABEL, audit, ("passkey", "label"), rename)


def _drop(record, rows, gone):
    """Remove these passkeys and note their IDs in `gone`. `access.change` ends their sessions and the links that they
    made in the same write. Only `parlor-room key` removes the last one of an account: it gives the new link too."""
    for row in rows:
        record["passkeys"].remove(row)
    if {row["account"] for row in rows} - {row["account"] for row in record["passkeys"]}:
        raise Refused(409, "last_passkey")
    gone.extend(row["id"] for row in rows)


def _end_challenges(request, gone):
    """After the write: end what waits for a removed passkey."""
    for ident in gone:
        challenges_of(request.settings.access).end(passkey=ident)


def remove(request, audit):
    gone = []
    response = _change_passkey(request, REMOVE, audit, ("passkey",), lambda record, row: _drop(record, [row], gone))
    _end_challenges(request, gone)
    return response


def _session_passkey(request):
    """The passkey of the session that asks, read before a write that can end it."""
    return (request.device.maker() or {}).get("passkey")


class _Again(Exception):
    """A report that is made already: the answer stands, and nothing is written."""


def lost(request, audit):
    answer, gone = {}, []
    session_passkey, now = _session_passkey(request), time.time()

    def answered(record, report):
        audit.update(passkey=public_id(report["passkey"]), subject_id=report["account"])
        answer.update(report=report["id"], entries=access_history.entries(
            record, report, report["account"], session_passkey, public_id))

    def report_it(record, row):
        _drop(record, [row], gone)
        report = access_history.new_report(row["account"], row["id"], row["label"], now)
        record["reports"] = [*access_history.living(record["reports"], now), report]
        answered(record, report)

    def again(record, actor):
        # The first answer was lost, and the passkey is gone by now.
        for report in reversed(access_history.living(record["reports"], now)):
            if report["account"] == actor["id"] and public_id(report["passkey"]) == request.body["passkey"]:
                answered(record, report)
                raise _Again()

    try:
        _change_passkey(request, LOST, audit, ("passkey",), report_it, missing=again)
    except _Again:
        pass
    _end_challenges(request, gone)
    return Response(200, answer, audit=audit)


def clean(request, audit):
    answer, gone = {}, []
    session_passkey, now = _session_passkey(request), time.time()

    def edit(record, actor):
        report = next((row for row in access_history.living(record["reports"], now)
                       if row["id"] == request.body["report"] and row["account"] == actor["id"]), None)
        if report is None:
            raise Refused(404, "unknown_report")

        def listed():
            return access_history.entries(record, report, actor["id"], session_passkey, public_id)

        wanted = set(request.body["remove"])
        # An only passkey is let through, so that the guard of the last passkey answers for it and names the reason.
        if not wanted <= {entry["id"] for entry in listed() if entry["removable"] or entry.get("only")}:
            raise Refused(409, "stale")
        acts = [act for act in record["acts"] if act["id"] in wanted]
        for account in record["accounts"]:
            changes = [act["change"] for act in acts if act["kind"] == "account" and act["account"] == account["id"]]
            if changes:
                account.update(access_history.taken_back(account, changes))
        passkeys = {act["passkey"] for act in acts if act["kind"] == "link"}
        _drop(record, [row for row in record["passkeys"] if row["id"] in passkeys], gone)
        audit.update(passkey=public_id(report["passkey"]), count=len(wanted))
        answer.update(ok=True, entries=listed())

    _change(request, CLEAN, audit, ("report", "remove"), edit)
    _end_challenges(request, gone)
    return Response(200, answer, audit=audit)


def account_link(request, audit):
    # In link mode `passkey_link` answers 409 whatever the body holds, as the two other routes do.
    if request.device.mode != "link":
        _check_body(request.body, "account")
    return passkey_link(request, audit, ACCOUNT_LINK, request.body.get("account"))


ROUTES = {
    LABEL: Route(handler=with_accounts(label), action="passkey_label"),
    REMOVE: Route(handler=with_accounts(remove), action="passkey_remove"),
    LOST: Route(handler=with_accounts(lost), action="passkey_lost"),
    CLEAN: Route(handler=with_accounts(clean), action="passkey_clean"),
    ACCOUNT_LINK: Route(handler=with_accounts(account_link), action="account_link"),
}
