"""The routes of the people and their devices: `GET /api/me`, `POST /api/devices/revoke`, `GET` and
`POST /api/accounts` and `POST /api/accounts/update` (design card-172.md, sections 2, 4.5, 5.2 and 6).

    GET  /api/me              {account, label, role, revision, capabilities, mail: [{id, label}], devices: [device]}
                              and `lost` in passkey mode: [{passkey, label, at}] of the own reports
    GET  /api/accounts        {accounts: [{id, label, role, enabled, mail: [pair ID], revision, devices: [device]}],
                               devices: [device with `account`], mail: [{id, label}], can_add}
    POST /api/accounts/update {account, revision} and one or more of label, role, enabled and mail
    POST /api/devices/revoke  {device}

A device is `{id, issued, last_used_day, name, kind, passkey, this, this_device}`: the public ID, the time of issue in
seconds, of which the page shows the day, the last day of use, and whether it is the one that asks. Both last keys say
the same. `name` is one of seven fixed names of the device that signed in ("Windows PC", "iPhone"), `kind` is
`computer`, `phone` or `tablet`, and both are null for an unknown browser and for a sign-in from before they existed.
`passkey` is the public ID of the passkey that made the sign-in, as the list of passkeys names it, or null for a
sign-in with a link, which has no passkey. A sign-in that a passkey made names it too, also when it is from before
the device names. A passkey of `/api/me` has the same `kind`, of the browser that made it; its name is its label.

Every answer is made from `access.accounts()`, which holds no digest, and names its keys one by one. Every change goes
through `access.change`: the person who asks is looked up again in the record that the change is made on, under the lock,
so a person who was demoted or signed out a moment ago changes nothing.

In passkey mode a change that gives something asks for a touch first (design sign-in.md, section 8): the rule of each
route is beside its handler, and reads the record under the same lock. What a touch gave an account stays in the history.

While the access file holds no accounts (`access` has no `accounts` and no `change`), each route answers `503 not_built`
as before: it reads no file and its answer holds no data.
"""

import time

from . import access_history, passkeys_command
from .access import MAX_PASSKEYS, public_id
from .challenges import LINK_SECONDS
from .routes import PERMISSIONS, ROLES, Response, Route, capabilities, permission_role, permitted


ME = ("GET", "/api/me")
REVOKE = ("POST", "/api/devices/revoke")
LINK = ("POST", "/api/devices/link")
LIST = ("GET", "/api/accounts")
CREATE = ("POST", "/api/accounts")
UPDATE = ("POST", "/api/accounts/update")

SIGN_IN = "Open a one-time Parlor Room link"
MAX_LABEL = 60
# What an update may change. The last three end every device and link of the person: they add one to the revision.
CHANGES = ("label", "role", "enabled", "mail")
WITH_REVISION = ("role", "enabled", "mail")
CHECKS = {
    "label": lambda value: (isinstance(value, str) and 1 <= len(value) <= MAX_LABEL and value.isprintable()
                            and not value.isspace()),
    "role": lambda value: isinstance(value, str) and value in ROLES,
    "enabled": lambda value: type(value) is bool,
    "mail": lambda value: (isinstance(value, list) and all(isinstance(pair, str) for pair in value)
                           and len(set(value)) == len(value)),
}


class Refused(Exception):
    """An answer that is no success. It is not a ValueError: that one is the last-owner rule of `access.change`."""

    def __init__(self, code, error):
        super().__init__(error)
        self.code = code
        self.error = error


def not_built(request):
    return Response(503, {"error": "not_built"})


def mail_pairs(settings):
    """The mailbox pairs that the host names, as `[{"id", "label"}]`. Until the mail block of the configuration exists
    there are none, so nobody is shown a pair and no pair can be granted."""
    return []


def with_accounts(handler):
    """A route over the accounts: `handler(request, audit)`, where `audit` collects the fields of the record."""
    def route(request):
        access = request.settings.access
        if not (callable(getattr(access, "accounts", None)) and callable(getattr(access, "change", None))):
            return not_built(request)
        audit = {}
        try:
            return handler(request, audit)
        except Refused as refused:
            if refused.code != 401:
                audit["code"] = refused.error
            return Response(refused.code, {"error": refused.error}, audit=audit)
    return route


def one(rows, wanted):
    return next((row for row in rows if row["id"] == wanted), None) if isinstance(wanted, str) else None


def caller(record, device, key):
    """The account that `device` stands for in `record`, by the rule of `access.principal`: the device is there, its
    account is enabled and both have one revision. The role is the one of the record, not of the request, and must be
    enough for the route `key`."""
    row = one(record["devices"], device.device_id)
    account = one(record["accounts"], row["account"]) if row else None
    if (not account or account["id"] != device.account_id or account["enabled"] is not True
            or account["revision"] != row["revision"]):
        raise Refused(401, SIGN_IN)
    if not permitted(account["role"], permission_role(PERMISSIONS[key])):
        raise Refused(403, "forbidden")
    return account


def shown(device, here, **more):
    this = device["id"] == here
    return {"id": device["id"], "issued": device.get("issued"), "last_used_day": device.get("last_used_day"),
            "name": device.get("name"), "kind": device.get("kind"), "passkey": device.get("passkey"),
            "this": this, "this_device": this, **more}


def live_devices(listing, account=None):
    """Devices whose account is enabled and at the same revision: a revision bump ends all earlier ones."""
    by_id = {account["id"]: account} if account else {row["id"]: row for row in listing["accounts"]}
    return [device for device in listing["devices"]
            if (owner := by_id.get(device["account"]))
            and owner["enabled"] is True and owner["revision"] == device["revision"]]


def passkey_status(settings):
    """Why passkeys are off, or "ready", for Settings in link mode."""
    if getattr(settings, "site", None) is None:
        return "name_needed"
    return passkeys_command.readiness(settings)[0]


def me(request, audit):
    listing = request.settings.access.accounts()
    account = caller(listing, request.device, ME)
    here = request.device.device_id
    current = one(listing["devices"], here)
    session_passkey = current.get("passkey") if current else None
    mode = request.device.mode or "link"
    answer = {
        "account": account["id"], "label": account["label"], "role": account["role"],
        "revision": account["revision"], "capabilities": list(capabilities(account["role"])),
        "mail": [pair for pair in mail_pairs(request.settings) if pair["id"] in account["mail"]],
        "devices": [shown(device, here) for device in live_devices(listing, account)],
        "mode": mode,
        "has_passkey": session_passkey is not None,
        "passkeys": [
            {
                "id": row["id"], "label": row["label"], "made": row["made"],
                "last_used_day": row["last_used_day"],
                "backup_eligible": row["backup_eligible"], "backed_up": row["backed_up"],
                "syncs": bool(row["backup_eligible"]),
                "kind": row.get("kind"),
                "this": row["id"] == session_passkey,
            }
            for row in listing.get("passkeys", ()) if row["account"] == account["id"]
        ],
    }
    if mode == "link":
        answer["passkey_status"] = passkey_status(request.settings)
    else:
        # The way back to the list of a lost passkey: the own reports, the newest for each passkey, newest first.
        own = sorted((row for row in listing.get("reports", ()) if row["account"] == account["id"]),
                     key=lambda row: row["at"])
        newest = {row["passkey"]: {key: row[key] for key in ("passkey", "label", "at")} for row in own}
        answer["lost"] = sorted(newest.values(), key=lambda row: row["at"], reverse=True)
    return Response(200, answer)


def accounts(request, audit):
    listing = request.settings.access.accounts()
    caller(listing, request.device, LIST)
    here = request.device.device_id
    devices = live_devices(listing)
    return Response(200, {
        "accounts": [{"id": account["id"], "label": account["label"], "role": account["role"],
                      "enabled": account["enabled"], "mail": list(account["mail"]), "revision": account["revision"],
                      "devices": [shown(device, here) for device in devices
                                  if device["account"] == account["id"]]}
                     for account in listing["accounts"]],
        "devices": [shown(device, here, account=device["account"]) for device in devices],
        "mail": mail_pairs(request.settings),
        # False while making an account refuses.
        "can_add": ROUTES[CREATE].handler is not not_built})


def change(request, key, audit, edit):
    """One change of the access record: `edit(record, actor)` runs under the lock, after the check of who asks. What it
    returns joins the answer. When it raises, nothing is written."""
    answer = {}

    def checked(record):
        answer.update(edit(record, caller(record, request.device, key)) or {})

    try:
        request.settings.access.change(checked)
    except ValueError:
        raise Refused(409, "last_owner") from None
    return Response(200, {"ok": True, **answer}, audit=audit)


def update(request, audit):
    body = request.body
    named = {pair["id"] for pair in mail_pairs(request.settings)}

    def edit(record, actor):
        if not isinstance(body, dict) or not set(body) <= {"account", "revision", *CHANGES} or not set(body) & set(CHANGES):
            raise Refused(422, "invalid_key")
        if type(body.get("revision")) is not int:
            raise Refused(422, "invalid_revision")
        for key, good in CHECKS.items():
            if key in body and not good(body[key]):
                raise Refused(422, f"invalid_{key}")
        account = one(record["accounts"], body.get("account"))
        if account is None:
            raise Refused(404, "unknown_account")
        audit["subject_id"] = account["id"]
        if account["revision"] != body["revision"]:
            raise Refused(409, "stale")
        # A grant that the host no longer names can stay or go. It cannot be given.
        if "mail" in body and not set(body["mail"]) <= named | set(account["mail"]):
            raise Refused(422, "invalid_mail")
        gave = {}  # What the change gives or moves, for the history.
        if "role" in body and body["role"] != account["role"]:
            gave["role"] = [account["role"], body["role"]]
        if body.get("enabled") is True and not account["enabled"]:
            gave["enabled"] = True
        if pairs := sorted(set(body.get("mail", ())) - set(account["mail"])):
            gave["mail"] = pairs
        if "label" in body:
            account["label"] = body["label"]
        moved = [key for key in WITH_REVISION if key in body
                 and (sorted(account[key]) != sorted(body[key]) if key == "mail" else account[key] != body[key])]
        if "role" in moved:
            audit.update(old_role=account["role"], new_role=body["role"])
        for key in moved:
            account[key] = body[key]
        if moved:
            account["revision"] += 1
        # Written after the change: the history asks what is left to take back now. A refusal stores none of this.
        # In link mode nothing is touched, so nothing is an act.
        if gave and record["sign_in"]["mode"] == "passkey":
            now = time.time()
            by = request.device.maker()
            if by is None:
                raise Refused(403, "passkey_needed")
            act = access_history.account_act(by, account["id"], gave, now, request.device.session_passkey())
            try:
                record["acts"] = access_history.added(record, act, now)
            except access_history.Full:
                raise Refused(409, "history_full") from None
        return {"account": account["id"], "revision": account["revision"]}

    return change(request, UPDATE, audit, edit)


def update_gives(request):
    """Whether an update needs a touch: it names a role, turns access on or adds a mail grant. A label, turning access
    off and taking a grant away never do. Every doubt does."""
    body = request.body
    account = one(request.settings.access.accounts()["accounts"], body.get("account"))
    if account is None or "role" in body or body.get("enabled", False) is not False:
        return True
    mail = body.get("mail", [])
    return not CHECKS["mail"](mail) or not set(mail) <= set(account["mail"])


def revokes_another(request):
    """Whether an owner signs out the device of another person, which needs a touch. Everybody else gets no touch for
    such a device: the handler answers as for one that does not exist."""
    device = one(request.settings.access.accounts()["devices"], request.body.get("device"))
    return (device is not None and device["account"] != request.device.account_id
            and "administer" in capabilities(request.device.role))


def revoke(request, audit):
    wanted = request.body.get("device") if isinstance(request.body, dict) else None

    def edit(record, actor):
        device = one(record["devices"], wanted)
        # A device of another person is, for everybody but an owner, the same as one that does not exist.
        if device is None or (device["account"] != actor["id"] and "administer" not in capabilities(actor["role"])):
            raise Refused(404, "unknown_device")
        audit.update(subject_id=device["account"], device_id=device["id"])
        record["devices"].remove(device)

    return change(request, REVOKE, audit, edit)


def passkey_link(request, audit, key, wanted):
    """Make a one-use passkey link for the account `wanted`, or the caller's own for None, bound to the touched
    session. The answer of both routes that make a link."""
    access = request.settings.access
    with access.locked():
        listing = access.accounts()
        actor = caller(listing, request.device, key)
        account = one(listing["accounts"], actor["id"] if wanted is None else wanted)
        if account:
            audit["subject_id"] = account["id"]
        if request.device.mode == "link" or (hasattr(access, "mode") and access.mode() == "link"):
            raise Refused(409, "link_mode")
        if account is None:
            raise Refused(404, "unknown_account")
        if account["enabled"] is not True:
            raise Refused(409, "account_off")
        sign_in = getattr(getattr(request.settings, "site", None), "sign_in", None)
        if sign_in is None:
            raise Refused(409, "name_needed")
        by = request.device.maker()
        if by is None:
            raise Refused(403, "passkey_needed")
        # A link that could not be used is not made: the account has room for one more passkey, and the history for
        # the act of its use.
        if sum(row["account"] == account["id"] for row in listing["passkeys"]) >= MAX_PASSKEYS:
            raise Refused(409, "passkeys_full")
        if not access_history.has_room(access.read(), by["account"], time.time()):
            raise Refused(409, "history_full")
        try:
            value = access.issue(account=account["id"], purpose="passkey", by=by)
        except ValueError:
            raise Refused(401, SIGN_IN) from None
    audit["passkey"] = public_id(by["passkey"])
    return Response(200, {"link": f"{sign_in.origin}/#passkey={value}", "seconds": LINK_SECONDS}, audit=audit)


def link(request, audit):
    return passkey_link(request, audit, LINK, None)


ROUTES = {
    ME: Route(handler=with_accounts(me)),
    REVOKE: Route(handler=with_accounts(revoke), action="device_revoke", touch=revokes_another),
    LINK: Route(handler=with_accounts(link), action="device_link"),
    LIST: Route(handler=with_accounts(accounts)),
    # This one keeps the refusal until every other check exists: the roles on every route, the projections by role,
    # the versioned access file. An account made before that would be a second person whom no route can tell from
    # the owner.
    CREATE: Route(handler=not_built, action="account_create"),
    UPDATE: Route(handler=with_accounts(update), action="account_change", touch=update_gives),
}
