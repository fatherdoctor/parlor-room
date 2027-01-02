"""Connect a computer by number. Only the computer receives the one-use link."""

import re
import threading
import time
from weakref import WeakKeyDictionary

from . import access_history
from .access import MAX_PASSKEYS, SEEN, digest, public_id
from .audit import audit
from .connect_requests import POLL_FIELD, UNKNOWN, Requests
from .routes import CONNECT_CANCEL, CONNECT_POLL, CONNECT_START, Response, Route


_tables, _guard = WeakKeyDictionary(), threading.Lock()


def requests_of(access):
    """All listeners of one access file share the requests and their limits."""
    with _guard:
        if access not in _tables:
            _tables[access] = Requests()
        return _tables[access]


def _id(body):
    # Only a request ID can go in the record, even on a refusal.
    ident = body.get("id")
    return ident if isinstance(ident, str) and re.fullmatch("[0-9a-f]{16}", ident) else None


def _fields(ident):
    return {"correlation_id": ident} if ident else {}


def _no(status, reason, **fields):
    return Response(status, {"error": reason}, audit={"code": reason, **fields})


def _unknown(request, action, fields):
    # The ordinary 404 record says "error". Record the refusal once and suppress that default.
    audit(action, "refused", actor_id=request.device.account_id, device_id=request.device.device_id,
          code=UNKNOWN, **fields)
    return Response(404, {"error": UNKNOWN}, audit=())


def start(request):
    if request.body:
        return _no(409, "invalid_input")
    access = request.settings.access
    if not access.private() or access.mode() != "passkey":
        return _no(409, "link_mode")
    site = request.settings.site.sign_in
    if site is None:
        return _no(409, "name")
    # Requests.start normalizes the peer with the sign-in throttle's _one_form.
    result = requests_of(access).start(request.peer, access.browser_word())
    if isinstance(result, str):
        return _no(503 if result == "unavailable" else 429, result)
    return Response(200, {**result, "canonical_origin": site.origin}, audit=_fields(result["id"]))


def _claim(request, *, cancel):
    body = request.body
    ident = _id(body)
    fields = _fields(ident)
    if not ident or set(body) != {"id", POLL_FIELD}:
        return Response(401, {"error": "unauthorized"}, audit=fields)
    access = request.settings.access
    # A cancel cannot come between taking a request and publishing its answer.
    with access.locked():
        table = requests_of(access)
        claim = table.cancel if cancel else table.poll
        result = claim(ident, body[POLL_FIELD])
    if result == UNKNOWN:
        return Response(401, {"error": "unauthorized"}, audit=fields)
    if cancel:
        return Response(200, {"ok": True}, audit=fields)
    if result["status"] == "approved":
        return Response(200, result, audit={"code": "claimed", **fields})
    return Response(200, result, audit=())


def poll(request):
    return _claim(request, cancel=False)


def cancel(request):
    return _claim(request, cancel=True)


def _full(record, account):
    return sum(row["account"] == account for row in record["passkeys"]) >= MAX_PASSKEYS


def waiting(request):
    access = request.settings.access
    with access.locked():
        if not request.device.still_owner():
            return _no(403, "not_allowed")
        record = access.accounts()
        accounts = [{"id": row["id"], "label": row["label"]} for row in record["accounts"]
                    if row["enabled"] and not _full(record, row["id"])]
        accounts.sort(key=lambda row: row["id"] != request.device.account_id)
        rows = requests_of(access).waiting()
    for row in rows:
        row["name"], row["kind"] = SEEN.get(row.pop("seen"), (None, None))
    return Response(200, {"waiting": rows, "accounts": accounts,
                          "default_account": accounts[0]["id"] if accounts else None})


def deny(request):
    access = request.settings.access
    with access.locked():
        if not request.device.still_owner():
            return _no(403, "not_allowed")
        ident = _id(request.body)
        if requests_of(access).deny(ident) == UNKNOWN:
            return _unknown(request, "connect_deny", _fields(ident))
        return Response(200, {"ok": True}, audit=_fields(ident))


def approve(request):
    access = request.settings.access
    with access.locked():
        if access.mode() != "passkey":
            return _no(409, "link_mode")
        maker = request.device.maker()
        if maker is None:
            return _no(403, "passkey_needed")

        ident = _id(request.body)
        fields = {**_fields(ident), "passkey": public_id(maker["passkey"])}
        table = requests_of(access)
        # take checks both limits before looking up the request or comparing its number.
        ticket = table.take(ident, request.body.get("number"), maker["account"])
        if ticket == "closed":
            return _no(429, "connect_closed", **fields)
        if ticket == UNKNOWN:
            return _unknown(request, "connect_approve", fields)
        if ticket == "wrong_number":
            return _no(409, ticket, **fields)

        value = None
        try:
            record = access.read()
            wanted = request.body.get("account")
            account = next((row for row in record["accounts"] if row["id"] == wanted), None)
            if account is None or not account["enabled"]:
                return _no(409, "account_off", **fields)
            fields["subject_id"] = account["id"]
            if _full(record, wanted):
                return _no(409, "passkeys_full", **fields)
            if not access_history.has_room(record, maker["account"], time.time()):
                return _no(409, "history_full", **fields)
            # Keep the account's own link rows: if the request expires before the finish, they
            # go back where they were, for issue drops every link of the account.
            kept = [row for row in record["invitations"] if row["account"] == wanted]
            value = access.issue(account=wanted, purpose="passkey", by=maker)
        finally:
            # Any failure after a match must end the request, including an access file write failure.
            ended = table.finish(ticket, value)
        if ended == UNKNOWN:
            # The request expired between the take and the finish: nobody can reach the link
            # just issued. Take it back out and put the account's own links back.
            mark = digest(value)

            def take_back(record):
                rows = [row for row in record["invitations"] if row["digest"] != mark]
                record["invitations"] = rows + kept

            try:
                access.change(take_back)
            except (OSError, ValueError):
                pass  # The 404 stands without the take-back: a broken write cannot stop the answer.
            return _unknown(request, "connect_approve", fields)
        return Response(200, {"ok": True}, audit=fields)


ROUTES = {
    ("POST", CONNECT_START): Route(start, "connect_start", max_bytes=256),
    ("POST", CONNECT_POLL): Route(poll, "connect_poll", max_bytes=512),
    ("POST", CONNECT_CANCEL): Route(cancel, "connect_cancel", max_bytes=512),
    ("GET", "/api/connect/waiting"): Route(waiting),
    ("POST", "/api/connect/approve"): Route(approve, "connect_approve"),
    ("POST", "/api/connect/deny"): Route(deny, "connect_deny"),
}
