"""The shape of each field of an envelope (docs/designs/v05-exchange-room.md, section 3.2), as plain checks for
`tests/exchange_fakes.py`."""

from parlor_room.exchange import records


def _whole(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _epoch(value):
    return _whole(value) and 1 <= value <= records.MAX_EPOCH


def _place(value):
    """An `{"epoch", "n"}` object as a `Position`, or None when it is none."""
    if (isinstance(value, dict) and set(value) == set(records.POSITION_FIELDS)
            and _epoch(value["epoch"]) and _whole(value["n"]) and value["n"] >= 0):
        return records.Position(value["epoch"], value["n"])
    return None


# --- The shape of each field (section 3.2) ---

def _from(low):
    return lambda value: _whole(value) and value >= low


def _like(pattern):
    return lambda value: isinstance(value, str) and pattern.fullmatch(value) is not None


def _object(value, names):
    return isinstance(value, dict) and set(value) == set(names)


def _list(check, most=None):
    return lambda value: (isinstance(value, list) and (most is None or len(value) <= most)
                          and all(check(item) for item in value))


def _is_text(value):
    return isinstance(value, str)


def _is_flag(value):
    return isinstance(value, bool)


def _is_label(value):
    return (isinstance(value, str) and 1 <= len(value) <= records.MAX_LABEL and value.strip() != ""
            and value.isprintable())


def _is_body(value):
    """The check of the room itself: not blank, bounded, printable characters with newline and tab."""
    return (isinstance(value, str) and value.strip() != "" and len(value) <= records.MAX_BODY
            and all(char.isprintable() or char in "\n\t" for char in value))


def _is_place(value):
    return _place(value) is not None


def _is_envelope(value):
    """The place of one envelope: its number is from 1."""
    return _is_place(value) and value["n"] >= 1


def _is_proposal(value):
    return (_object(value, records.ROSTER_CONFIRMED_FIELDS) and _like(records.CROSSING_ID)(value["id"])
            and _from(1)(value["rev"]))


def _is_member(value):
    return (_object(value, records.ROSTER_MEMBER_FIELDS) and value["role"] in records.MEMBER_ROLES
            and _is_proposal({name: value[name] for name in records.ROSTER_CONFIRMED_FIELDS})
            and (value["handle"] is None and value["role"] == "operator"
                 or _like(records.ROOM_HANDLE)(value["handle"])
                 and value["handle"] not in records.RESERVED_HANDLES)
            and _is_text(value["name"]) and all(value[name] is None or _is_text(value[name])
                                                for name in ("look", "kind", "provider", "model")))


def _is_answered(value):
    return (_object(value, records.FOR_FIELDS) and _like(records.SITE_ID)(value["origin"])
            and _is_envelope({name: value[name] for name in records.POSITION_FIELDS}))


def _is_reference(value):
    return (_object(value, records.REF_FIELDS) and _like(records.REF_KIND)(value["kind"])
            and _like(records.REF_ID)(value["id"]))


def _is_outcome(value):
    return _object(value, ("state", "key")) and value["state"] == "uncertain" and _is_text(value["key"])


def _is_refusal(value):
    return (_object(value, records.NOT_TAKEN_FIELDS) and _is_text(value["why"])
            and _is_envelope({name: value[name] for name in records.POSITION_FIELDS}))


def _is_counts(value):
    return isinstance(value, dict) and all(_from(0)(count) for count in value.values())


FIELD_CHECKS = {
    "hello": {"label": _is_label, "site_slug": _like(records.SITE_SLUG), "release": _is_text,
              "formats": _list(_whole), "features": _list(_is_text), "confirmed": _is_flag,
              "prev_last": _from(0)},
    "roster": {"members": _list(_is_member, records.ROOM_MEMBERS), "confirmed": _list(_is_proposal),
               "takes": lambda value: value is None or isinstance(value, dict)},
    "message": {"sender": _like(records.CROSSING_ID), "msg_id": _like(records.MSG_ID), "kind": _is_text,
                "body": _is_body, "seen": _is_place, "for": _is_answered, "ref": _is_reference,
                "image": lambda value: _object(value, ("withheld",)) and value["withheld"] is True,
                "outcome": _is_outcome},
    "receipt": {"through": _is_place, "not_taken": _list(_is_refusal, records.RECEIPT_NOT_TAKEN),
                "listed_from": _is_place, "counts": _is_counts},
    "tombstone": {"target": _is_envelope},
    "checkpoint": {"oldest": _is_envelope},
    "gone": {},
}
