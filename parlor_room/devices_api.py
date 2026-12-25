"""The routes of passkeys and of an owner's sign-in link (docs/designs/sign-in.md, sections 3 and 4).

    POST /api/passkeys/label  {passkey, label}  one of the caller's own passkeys
    POST /api/passkeys/remove {passkey}         one of the caller's own; an owner: of any person
    POST /api/accounts/link   {account}         {link, seconds}, as /api/devices/link gives it

All three are of passkey mode only. A passkey is named by its short public ID, as `/api/me` gives it.
"""

from .access import public_id
from .access_api import CHECKS, Refused, change, passkey_link, with_accounts
from .passkey_api import challenges_of
from .routes import Route, capabilities


LABEL = ("POST", "/api/passkeys/label")
REMOVE = ("POST", "/api/passkeys/remove")
ACCOUNT_LINK = ("POST", "/api/accounts/link")


def _text(value):
    return isinstance(value, str)


GOOD = {"passkey": _text, "account": _text, "label": CHECKS["label"]}


def _check_body(body, *names):
    if not isinstance(body, dict) or set(body) != set(names):
        raise Refused(422, "invalid_key")
    for name in names:
        if not GOOD[name](body[name]):
            raise Refused(422, f"invalid_{name}")


def _change_passkey(request, key, audit, names, act):
    """One change to the passkey that the body names: `act(record, row)` runs under the lock, after every check. An
    owner reaches another person's passkey only where the route removes it."""
    def edit(record, actor):
        if record["sign_in"]["mode"] != "passkey":
            raise Refused(409, "link_mode")
        _check_body(request.body, *names)
        others = key == REMOVE and "administer" in capabilities(actor["role"])
        # Another person's passkey is, for everybody who may not reach it, the same as one that does not exist.
        row = next((row for row in record["passkeys"] if public_id(row["id"]) == request.body["passkey"]
                    and (others or row["account"] == actor["id"])), None)
        if row is None:
            raise Refused(404, "unknown_passkey")
        audit.update(passkey=public_id(row["id"]), subject_id=row["account"])
        act(record, row)

    return change(request, key, audit, edit)


def label(request, audit):
    def rename(record, row):
        row["label"] = request.body["label"]

    return _change_passkey(request, LABEL, audit, ("passkey", "label"), rename)


def remove(request, audit):
    gone = []

    def drop(record, row):
        # Only `parlor-room key` removes the last one: it gives the new link in the same step.
        if sum(other["account"] == row["account"] for other in record["passkeys"]) == 1:
            raise Refused(409, "last_passkey")
        # `access.change` ends its sessions and the links that it made in the same write.
        record["passkeys"].remove(row)
        gone.append(row["id"])

    response = _change_passkey(request, REMOVE, audit, ("passkey",), drop)
    challenges_of(request.settings.access).end(passkey=gone[0])
    return response


def account_link(request, audit):
    # In link mode `passkey_link` answers 409 whatever the body holds, as the two other routes do.
    if request.device.mode != "link":
        _check_body(request.body, "account")
    return passkey_link(request, audit, ACCOUNT_LINK, request.body.get("account"))


ROUTES = {
    LABEL: Route(handler=with_accounts(label), action="passkey_label"),
    REMOVE: Route(handler=with_accounts(remove), action="passkey_remove"),
    ACCOUNT_LINK: Route(handler=with_accounts(account_link), action="account_link"),
}
