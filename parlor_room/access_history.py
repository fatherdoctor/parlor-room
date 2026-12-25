"""The history of the access file: what a touch of a passkey did in the last 30 days, and the reports of a lost
passkey that read it (design, section 4).

Pure rules without I/O, stored by `access`. It is a list of its own and is not read from the passkeys, so that what a
lost passkey authorized is still known after that passkey is removed.
"""

import re
import secrets
from collections import Counter
from operator import itemgetter


ACT_SECONDS = 30 * 24 * 60 * 60
# The history has a limit for each account, so that no person can grow the file without end, or push out what another did.
MAX_ACTS = 100  # by the account that made them
MAX_REPORTS = 16  # by the account that made them
ROLES = ("viewer", "operator", "owner")  # each one may do what the one before it may


def _identifier(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]+", value)


def _number(value):
    return type(value) in (int, float) and 0 <= value < 253402300800


def _label(value):
    return isinstance(value, str) and 1 <= len(value) <= 60 and value.isprintable() and bool(value.strip())


def _touch(by):
    """Whether `by` names the account, session and passkey of a touch."""
    return isinstance(by, dict) and set(by) == {"account", "session", "passkey"} and all(map(_identifier, by.values()))


def link_act(by, account, passkey, now, session_passkey):
    """The act of a used link: `by` made the link, and `passkey` of `account` was made with it. `by` names the passkey
    that touched, and `session_passkey` is that of the session that asked: the loss of either one lists the act."""
    return {"id": secrets.token_hex(6), "kind": "link", "at": now, "by": by, "session_passkey": session_passkey,
            "account": account, "passkey": passkey}


def account_act(by, account, change, now, session_passkey):
    """The act of a changed account: `change` holds what `by` gave or moved, as `_change` says."""
    return {"id": secrets.token_hex(6), "kind": "account", "at": now, "by": by, "session_passkey": session_passkey,
            "account": account, "change": change}


def _change(value):
    """One or more of: the role before and after, `enabled` of an account that was off, the added mail pairs."""
    checks = {
        "role": lambda roles: (isinstance(roles, list) and len(roles) == 2 and all(r in ROLES for r in roles)
                               and roles[0] != roles[1]),
        "enabled": lambda on: on is True,
        "mail": lambda pairs: (isinstance(pairs, list) and bool(pairs) and all(map(_identifier, pairs))
                               and len(set(pairs)) == len(pairs)),
    }
    return (isinstance(value, dict) and bool(value) and set(value) <= set(checks)
            and all(checks[name](item) for name, item in value.items()))


def _bounded(rows, new, limit, account):
    """`rows` and `new`, without the oldest rows beyond `limit` of the account of `new`. No row of another one goes."""
    rows = [*rows, new]
    own = [row for row in rows if account(row) == account(new)]
    gone = {row["id"] for row in own[:max(0, len(own) - limit)]}
    return [row for row in rows if row["id"] not in gone]


def _within(rows, limit, account):
    return all(count <= limit for count in Counter(map(account, rows)).values())


def _maker(act):
    return act["by"]["account"]


def added(acts, act, reports, now):
    """The history with one more act, without those that are older than the history reaches. A living report reaches
    back from its own day, so it keeps its entries for as long as it lives."""
    since = min([now, *(row["at"] for row in living(reports, now))]) - ACT_SECONDS
    return _bounded((row for row in acts if row["at"] > since), act, MAX_ACTS, _maker)


def new_report(account, passkey, label, now):
    """The report that `passkey` of `account` is lost. It keeps the name, since the passkey is gone."""
    return {"id": secrets.token_hex(6), "account": account, "passkey": passkey, "label": label, "at": now}


def living(reports, now):
    return [row for row in reports if row["at"] > now - ACT_SECONDS]


def reported(reports, report, now):
    """The living reports with one more."""
    return _bounded(living(reports, now), report, MAX_REPORTS, itemgetter("account"))


def taken_back(account, changes):
    """The role, the access and the mail grants of the account without what these changes gave. It only takes away: the
    role is the lowest of the one now and the earlier ones, and nothing is turned on."""
    added_pairs = {pair for change in changes for pair in change.get("mail", ())}
    roles = [account["role"], *(change["role"][0] for change in changes if "role" in change)]
    return {"role": min(roles, key=ROLES.index),
            "enabled": account["enabled"] and not any("enabled" in change for change in changes),
            "mail": [pair for pair in account["mail"] if pair not in added_pairs]}


def entries(record, report, asking, session_passkey, short):
    """What the lost passkey of `report` authorized, as the account `asking` may see and take back now: its acts from
    30 days before the report on, those of each passkey that was made through one of its links, and so on. An act about
    another account is for an owner only. `session_passkey` is that of the session that asks, and `short` gives the
    public ID of a passkey."""
    accounts = {row["id"]: row for row in record["accounts"]}
    names = {row["id"]: row["label"] for row in record["passkeys"]}
    held = Counter(row["account"] for row in record["passkeys"])
    acts = [act for act in record["acts"] if act["at"] >= report["at"] - ACT_SECONDS]
    chain, more = {report["passkey"]}, True

    def chained(act):
        return act["by"]["passkey"] in chain or act["session_passkey"] in chain

    while more:  # A set only grows, so a loop of passkeys ends too.
        made = {act["passkey"] for act in acts if act["kind"] == "link" and chained(act)}
        more = not made <= chain
        chain |= made
    found = []
    for act in acts:
        account = accounts[act["account"]]
        if not chained(act) or account["id"] != asking and accounts[asking]["role"] != "owner":
            continue
        entry = {"id": act["id"], "kind": act["kind"], "account": account["id"], "label": account["label"],
                 "at": act["at"], "this": False}
        if act["kind"] == "link":
            ident = act["passkey"]
            # The only passkey of a person stays: the page does not remove the last one (devices_api._drop).
            only = ident in names and held[account["id"]] == 1
            entry.update(kind="passkey", passkey=short(ident), name=names.get(ident), removable=ident in names and not only,
                         only=only, this=ident == session_passkey)
        else:
            without = taken_back(account, [act["change"]])
            entry.update(change=act["change"], removable=any(account[key] != without[key] for key in without))
        found.append(entry)
    # Where the list holds every passkey of a person, all the ticks together would be refused: one of them is kept.
    by_person = {}
    for entry in found:
        if entry["kind"] == "passkey" and entry["removable"]:
            by_person.setdefault(entry["account"], []).append(entry)
    for account, rows in by_person.items():
        if len(rows) == held[account]:
            min(rows, key=lambda entry: (not entry["this"], entry["at"]))["only"] = True
    return found


def valid(acts, accounts):
    """Check every row, for the accounts with these IDs. The maker of an act is a touch, never the terminal."""
    def known(value):
        return isinstance(value, str) and value in accounts

    # The fields of each kind beside those of every act, each with its check.
    kinds = {"link": {"account": known, "passkey": _identifier}, "account": {"account": known, "change": _change}}
    if not isinstance(acts, list):
        return False
    seen = set()
    for row in acts:
        kind = row.get("kind") if isinstance(row, dict) else None
        fields = kinds.get(kind) if isinstance(kind, str) else None
        if fields is None or set(row) != {"id", "kind", "at", "by", "session_passkey", *fields}:
            return False
        if (not isinstance(row["id"], str) or not re.fullmatch("[0-9a-f]{12}", row["id"]) or row["id"] in seen
                or not _number(row["at"]) or not _touch(row["by"]) or not known(row["by"]["account"])
                or not _identifier(row["session_passkey"])
                or not all(check(row[name]) for name, check in fields.items())):
            return False
        seen.add(row["id"])
    return _within(acts, MAX_ACTS, _maker)


def valid_reports(reports, accounts):
    """Check every report, for the accounts with these IDs."""
    if not isinstance(reports, list):
        return False
    seen = set()
    for row in reports:
        if (not isinstance(row, dict) or set(row) != {"id", "account", "passkey", "label", "at"}
                or not isinstance(row["id"], str) or not re.fullmatch("[0-9a-f]{12}", row["id"]) or row["id"] in seen
                or not isinstance(row["account"], str) or row["account"] not in accounts
                or not _identifier(row["passkey"]) or not _label(row["label"]) or not _number(row["at"])):
            return False
        seen.add(row["id"])
    return _within(reports, MAX_REPORTS, itemgetter("account"))
