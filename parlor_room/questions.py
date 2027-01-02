"""The asks that are not a tool permission: a question of the agent, a plan, and the form or the link beside them.

An entry of this module is one row of `Approval` (`parlor_room/snapshot.py`) with its three new keys. Two shapes sit
beside the fields, and never together:

- `fields`: what the page draws as controls and the person answers, one field per control;
- `link`: an address that the page can show, with no text to answer and so with no values at all.

The choices are the buttons, and they are fixed by the kind: `answer` and `deny` for a question, `allow` and `deny`
for a plan, and the `deny` alone of a plan that is cut. A question whose protocol has no refusal has fields and the
`answer` alone; a link that the page only shows, and never opens, has the `deny` alone. A question is shown whole or
not at all, so it is never cut.

The limits are the ones of the last line on the way. `MAX_LINE` of `parlor_room/permission_relay.py` is 20 KiB and a
letter outside ASCII takes six bytes in the text that `json.dumps` writes, so the values of one answer are held to
16 KiB of that text; one text is held to 4000 characters; a form to 12 fields, one field to 50 options and one address
to 2000 characters.

Nothing here sends anything. `_check_answer` only says whether the values fit the entry that was offered, and raises
`MessageError` with a sentence that names the field by its label and says nothing of the value itself.
"""

import json
import re
from urllib.parse import urlsplit

from .messages import MessageError

# The kinds of an entry, and the types of one field.
KINDS = ("question", "plan")
TYPES = ("choice", "choices", "text", "number", "integer", "boolean")

MAX_FIELDS = 12  # the fields of one form
MAX_OPTIONS = 50  # the options of one field
MAX_ADDRESS = 2000  # one address, and the host beside it
MAX_TEXT = 4000  # one text: a typed answer, an option value, a label or a description
MAX_LABEL = 120  # a sentence names a field by at most this many characters of its label
MAX_NAME = 128  # the ID of an entry and the name of a field
# The values of one answer as `json.dumps` writes them. The last line on the way is 20 KiB and a letter outside ASCII
# takes six bytes there, so this is a little over half of it.
MAX_VALUES = 16 * 1024

# The buttons of each kind. A plan that is cut has the `deny` alone, as what is not all there can only be declined.
QUESTION_CHOICES = [{"id": "answer", "label": "Send answer"}, {"id": "deny", "label": "Decline"}]
ANSWER_CHOICES = [QUESTION_CHOICES[0]]  # Fields whose protocol has no refusal.
DECLINE_CHOICES = [QUESTION_CHOICES[1]]  # A link that is shown and not opened.
PLAN_CHOICES = [{"id": "allow", "label": "Approve plan"}, {"id": "deny", "label": "Keep planning"}]
CUT_PLAN_CHOICES = [PLAN_CHOICES[1]]

ENTRY_KEYS = frozenset(("id", "summary", "choices", "parts", "cut", "kind", "fields", "link"))
FIELD_KEYS = frozenset(("name", "label", "type", "required"))
OPTIONAL_FIELD_KEYS = frozenset(("description", "options", "other", "default", "low", "high"))
OPTION_KEYS = frozenset(("value", "label", "description"))
LINK_KEYS = frozenset(("address", "host"))
# A host as an entry names it: lower case, no scheme, no port and no user part.
HOST = re.compile(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?")


# Every function above `_is_number` is written for this repository: the limits, the buttons of each kind, the shape of
# an entry (`entry_problem`) and the small checks that the copied functions call.


# The characters that `str.isprintable()` refuses and that a person can still see: the no-break spaces that phone
# keyboards send, before the punctuation of French for one, the ideographic space of East Asian text, and a joiner
# between two visible characters, as a Persian or an Indic word and a joined emoji need. `display_text` of
# `parlor_room/messages.py` keeps one rule for a text that it only shows: a space becomes a plain space, and a joiner
# stays only between two characters that are not spaces.
JOINERS = "\u200c\u200d"
SPACES = "\u00a0\u202f\u3000"
# The three flags that Unicode recommends: a black flag, the tag letters of the region and the cancel tag. A tag is
# invisible on its own, so tags pass only as one of these three whole flags.
FLAGS = re.compile("\U0001f3f4(?:%s)\U000e007f" % "|".join(
    "".join(chr(0xE0000 + ord(letter)) for letter in region) for region in ("gbeng", "gbsct", "gbwls")))


def _joins(character):
    """True for a character that a joiner may stand beside: one that is neither a space nor a joiner itself."""
    return not character.isspace() and character not in JOINERS


def _shows(value, also=""):
    """True when a person can see every character of `value`: printable text, the spaces, the joiners and the flags
    above, and `also` on top of them. A joiner stands alone between two visible characters, and never at an end or
    beside a space, for one at an end and two in a row hide what they stand in."""
    # One pass, so that what stands behind a flag is never read as the rest of another one.
    value = FLAGS.sub("\U0001f3f4", value)
    if not all(character.isprintable() or character in also or character in SPACES or character in JOINERS
               for character in value):
        return False
    return all(character not in JOINERS or (0 < place < len(value) - 1 and _joins(value[place - 1])
               and _joins(value[place + 1])) for place, character in enumerate(value))


def _is_text(value):
    """True for a text of this shape: one that a person can see, not blank, and at most `MAX_TEXT` characters."""
    return isinstance(value, str) and bool(value.strip()) and _shows(value) and len(value) <= MAX_TEXT


def _text_problem(field, value):
    """None when a typed text fits `field`, else a short reason. A blank text is no answer."""
    if not isinstance(value, str):
        return "takes text"
    if not _shows(value):
        return "takes text without control characters"
    if len(value) > MAX_TEXT:
        return f"takes at most {MAX_TEXT:,} characters"
    if not value.strip():
        return "takes text that is not blank"
    return None


def _range_problem(field, value):
    """None when a number is within the low and the high of its field, else a short reason."""
    if "low" in field and value < field["low"]:
        return f"must be at least {field['low']:,}"
    if "high" in field and value > field["high"]:
        return f"must be at most {field['high']:,}"
    return None


def _choice_problem(field, value, options):
    """None when the answer of a `choice` or a `choices` field fits, else a short reason. A field that takes one option
    and has `other` also takes `{"other": TEXT}` in place of an option; `choices` takes a list, even with `other`."""
    if isinstance(value, dict):
        if field["type"] == "choice" and field.get("other") is True and set(value) == {"other"}:
            return _text_problem(field, value["other"])
        return ("takes the value of one option, or a typed text" if field["type"] == "choice"
                else "takes a list of the options of the question")
    if field["type"] == "choices":
        if not isinstance(value, list) or not value:
            return "takes a list of the options of the question"
        if not all(isinstance(item, str) for item in value):
            return "takes only the values of the options"
        if len(set(value)) != len(value):
            return "names one option twice"
        return None if all(item in options for item in value) else "names an option that is not offered"
    if not isinstance(value, str):
        return "takes the value of one option, or a typed text"
    return None if value in options else "names an option that is not offered"


def _named(field):
    """The name of a field in a sentence: its label, or at most `MAX_LABEL` characters of it."""
    label = field["label"]
    return label if len(label) <= MAX_LABEL else label[:MAX_LABEL - 1] + "\u2026"


def _offered_choices(entry):
    """The sets of buttons that an entry can have: the two of its kind, the `deny` alone of a plan that is cut, and for
    a question also the `answer` alone beside fields or the `deny` alone beside a link."""
    if entry.get("kind") == "plan":
        return (CUT_PLAN_CHOICES,) if entry.get("cut") is True else (PLAN_CHOICES,)
    if "fields" in entry:
        return QUESTION_CHOICES, ANSWER_CHOICES
    return (QUESTION_CHOICES, DECLINE_CHOICES) if "link" in entry else (QUESTION_CHOICES,)


def entry_problem(entry):
    """None when `entry` has the shape of this module, else a short reason.

    `kind` is `question` or `plan`, and without it the entry is a permission, as today. An entry has fields or a link,
    never both; a question is never cut; and the choices are the ones its kind offers.
    """
    if not isinstance(entry, dict) or not ENTRY_KEYS >= set(entry) or not {"id", "summary"} <= set(entry):
        return "is no entry of this shape"
    if (not _is_text(entry["id"]) or len(entry["id"]) > MAX_NAME or not isinstance(entry["summary"], str)
            or not entry["summary"].strip() or entry.get("kind") not in (None, *KINDS)
            or "cut" in entry and entry["cut"] is not True or "parts" in entry and not isinstance(entry["parts"], list)):
        return "is no entry of this shape"
    kind = entry.get("kind")
    if kind is not None:
        # A question is shown whole or not at all, so no cut stands beside it.
        if kind == "question" and "cut" in entry:
            return "cuts a question, which is shown whole or not at all"
        if entry.get("choices") not in _offered_choices(entry):
            return "has choices that this kind does not offer"
    elif "choices" in entry and not isinstance(entry["choices"], list):
        return "has choices that are no list"
    if "fields" in entry and "link" in entry:
        return "has fields and a link at once"
    if "fields" in entry and _question_fields(entry) is None:
        return "has fields that do not fit"
    if "link" in entry and _question_link(entry["link"]) is not None:
        return "has a link that does not fit"
    return None


# `_is_number`, `_value_problem`, `_question_options`, `_question_field`, `_question_fields`, `_question_link` and
# `_check_answer` are adapted from the add-on's `codex-cli-worker/approvals_parts.py`, with its three limits of 12
# fields, 50 options in one field and 2000 characters of an address. The type `choices`, the key `other`, the size of a
# whole answer and the entry check are new here.
# Source: https://github.com/fatherdoctor/ha_codex, codex-cli-worker/approvals_parts.py
# Revision: c2d381147c03, the revision of this add-on that parlor_room/codex_adapter_third.py records.
# License: MIT. Both copyright lines, the license text and the list of changes: notices/questions.txt.

def _is_number(value):
    """True for a number that a JSON body can hold: an int or a float, never a boolean, a string or None."""
    return type(value) is int or (type(value) is float and value == value and abs(value) != float("inf"))


def _value_problem(field, value):
    """None when `value` fits `field`, else a short reason in words that may be shown to the person."""
    kind = field["type"]
    if kind == "boolean":
        return None if type(value) is bool else "must be true or false"
    if kind in ("number", "integer"):
        if kind == "integer" and type(value) is not int:
            return "must be a whole number"
        if not _is_number(value):
            return "must be a number"
        return _range_problem(field, value)
    if kind in ("choice", "choices"):
        options = _question_options(field)
        return "has no options that fit" if options is None else _choice_problem(field, value, options)
    return _text_problem(field, value)


def _question_options(field):
    """The values of the options of a field that offers them, or None when it offers none that fit: no list, more than
    `MAX_OPTIONS` of them, one bad option, or the same value twice."""
    options = field.get("options")
    if not isinstance(options, list) or not 1 <= len(options) <= MAX_OPTIONS:
        return None
    values = []
    for option in options:
        if (not isinstance(option, dict) or not {"value", "label"} <= set(option) or set(option) - OPTION_KEYS
                or not _is_text(option["value"]) or not _is_text(option["label"])
                or not isinstance(option.get("description", ""), str)):
            return None
        values.append(option["value"])
    return values if len(set(values)) == len(values) else None


def _question_field(field):
    """None when one field has the shape of this module, else a short reason."""
    if (not isinstance(field, dict) or not FIELD_KEYS <= set(field)
            or set(field) - FIELD_KEYS - OPTIONAL_FIELD_KEYS or field["type"] not in TYPES
            or not _is_text(field["name"]) or len(field["name"]) > MAX_NAME or not _is_text(field["label"])
            or type(field["required"]) is not bool):
        return "is no field of this shape"
    if not isinstance(field.get("description", ""), str):
        return "has a description that is no text"
    if "other" in field and type(field["other"]) is not bool:
        return "has an `other` that is no true or false"
    if field["type"] in ("choice", "choices"):
        if _question_options(field) is None:
            return "offers no options that fit"
    elif "options" in field:
        return "has options and is no choice"
    if field["type"] in ("number", "integer"):
        if any(key in field and not _is_number(field[key]) for key in ("low", "high")):
            return "has a low or a high that is no number"
        if "low" in field and "high" in field and field["low"] > field["high"]:
            return "has a low over its high"
    elif "low" in field or "high" in field:
        return "has a low or a high and is no number"
    if "default" in field and (problem := _value_problem(field, field["default"])) is not None:
        return f"has a default that {problem}"
    return None


def _question_fields(entry):
    """The fields of an entry, or None when it has none that fit: not a list, none, more than `MAX_FIELDS` of them, a
    double name, or one field that does not fit."""
    fields = entry.get("fields")
    if not isinstance(fields, list) or not 1 <= len(fields) <= MAX_FIELDS:
        return None
    names = set()
    for field in fields:
        if _question_field(field) is not None or not _is_text(field.get("name")) or field["name"] in names:
            return None
        names.add(field["name"])
    return fields


def _question_link(link):
    """None when a link has the shape of this module, else a short reason.

    The address is `https` on the host that the entry names, and it holds no user part, no space and no control
    character: such an address is a credential or a shape that no page can draw.
    """
    if not isinstance(link, dict) or set(link) != LINK_KEYS:
        return "is no link of this shape"
    host, address = link["host"], link["address"]
    if not isinstance(host, str) or not HOST.fullmatch(host) or len(host) > MAX_ADDRESS:
        return "names no host"
    if (not isinstance(address, str) or not 1 <= len(address) <= MAX_ADDRESS
            or any(not character.isprintable() or character.isspace() for character in address)):
        return "has an address that is no printable text without a space"
    parts = urlsplit(address)
    if (parts.scheme != "https" or not parts.netloc or parts.username or parts.password or "@" in address
            or parts.hostname != host):
        return "is no https address on that host"
    return None


def _check_answer(entry, values):
    """Raise `MessageError` when `values` do not fit the entry that was offered. Nothing is sent, and no sentence says
    anything of a value: it names the field by its label, or the limit that the answer passed."""
    if (problem := entry_problem(entry)) is not None:
        raise MessageError(f"The question is not one of this shape: {problem}.")
    if values is None:
        values = {}
    if not isinstance(values, dict):
        raise MessageError("Send the values as one object of field names.")
    if "link" in entry:
        if values:
            raise MessageError("A link takes no values.")
        return
    fields = _question_fields(entry)
    if fields is None:
        raise MessageError("This question has no fields to answer.")
    # The whole answer is measured as `json.dumps` writes it, before any field: a letter outside ASCII takes six
    # bytes there, so one text inside the limit can still be over the limit of the answer.
    if len(json.dumps(values)) > MAX_VALUES:
        raise MessageError(f"Send at most {MAX_VALUES:,} characters of values.")
    known = {field["name"]: field for field in fields}
    if set(values) - set(known):
        raise MessageError("Send only the fields that the question offers.")
    for field in fields:
        if field["name"] not in values:
            if field["required"]:
                raise MessageError(f"{_named(field)} is required.")
            continue
        if (problem := _value_problem(field, values[field["name"]])) is not None:
            raise MessageError(f"{_named(field)} {problem}.")
