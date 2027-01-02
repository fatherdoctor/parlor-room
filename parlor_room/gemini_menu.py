"""Read a menu of Antigravity CLI from the rows of one look at its terminal.

It presses nothing. Each version of the CLI has its own list of menus, and a screen that does not fit that list row by
row is no menu: the question then stays in the terminal. The rules are in docs/designs/gemini-permission-menu.md,
section 4.
"""

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from parlor_room.gemini_terminal_parts import EFFORTS
from parlor_room.masking import mask_text
from parlor_room.onboard.claude_permissions import visible
from parlor_room.terminal_readiness import cells


# The lists lie in the checkout that this module runs from. An installed package has no `probes/` beside it, so it finds
# no list and offers no buttons.
SCREENS = Path(__file__).resolve().parent.parent / "probes" / "screens"
VERSION = re.compile(r"[0-9]+(?:\.[0-9]+)+")

RULE = "─"
MAX_MODEL_FOOTER_CELLS = 60
# What the footer of every menu ends with while a background task runs.
TASKS_PART = re.compile(r" · [1-9][0-9]* task\(s\) · /tasks\Z")
NUMBERED_START = re.compile(r"(?:> )?\d+\. ")
# The CLI breaks a long row at a blank, at least this many columns before the edge of the pane.
WRAP_MARGIN = 4
NUMBERED_ROW = re.compile(r"([> ]) ([1-9])\. (\S.*)")
FILE_ROW = re.compile(r"\S.*  \+(\d+)(?: -(\d+))?")
CHANGED_ROW = re.compile(r" {2,}\d+  ([+-])(?:  .*)?")
# The CLI wraps a long line of a file and cuts nothing. The rest of the line stands behind exactly this many blanks.
FURTHER_INDENT = 8
FURTHER_ROW = re.compile(rf" {{{FURTHER_INDENT}}}\S.*")


@dataclass(frozen=True)
class Menu:
    kind: str
    header: str
    text: str  # the thing asked, for the page: the rows as the terminal shows them
    allow: str  # the number of "allow once"
    deny: str
    labels: dict  # number -> the words of its row
    rows: tuple  # as captured, from the header to the footer
    above: tuple  # as captured, the rows over the header
    places: tuple  # the rows of the screen, from 0, with the header, the thing asked, the question and the footer
    numbered: dict  # number -> the row of the screen, from 0, that starts with it


def load_menus(version, folder=SCREENS):
    """The list of menus of this version of the CLI, or None: then there are no buttons."""
    if not isinstance(version, str) or not VERSION.fullmatch(version):
        return None
    try:
        listed = json.loads((Path(folder) / f"agy-{version}-menus.json").read_text(encoding="utf-8"))
        if listed["version"] != version:
            return None
        for menu in listed["menus"].values():
            allow, deny = (
                [row["words"] for row in menu["rows"] if row.get("answer") == answer] for answer in ("allow", "deny"))
            if (len(allow) != 1 or len(deny) != 1 or not deny[0].startswith("No, ")
                    or any(word in allow[0] for word in ("always", "Persist"))):
                return None
            footer = menu["footer"]
            if not isinstance(footer, list) or len(footer) != 2:
                return None
            keys, left = footer
            key_rows = [keys] if isinstance(keys, str) else keys
            if (not isinstance(left, str) or not left or not isinstance(key_rows, list) or not key_rows
                    or not all(isinstance(row, str) and row for row in key_rows)):
                return None
        return listed
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def read_menu(rows, columns, listed):
    """The menu that ends this screen, or None. `listed` comes from `load_menus`."""
    if listed is None:
        return None
    rows = list(rows)
    while rows and not rows[-1].strip():
        rows.pop()
    # The header stands on the last full-width rule. Under a message box that rule is an edge of the box.
    rule = next((at for at in range(len(rows) - 1, 0, -1) if rows[at] == RULE * columns), None)
    if rule is None:
        return None
    for kind, menu in listed["menus"].items():
        if rows[rule - 1] == menu["header"] and columns >= menu["least_columns"]:
            break
    else:
        return None

    body = rows[rule + 1:]
    top = ["", *menu["above_thing"]]
    keys, left = menu["footer"]
    key_rows = (keys,) if isinstance(keys, str) else tuple(keys)
    if (body[:len(top)] != top or len(body) < len(top) + 3 or body[-3] != "" or body[-2] not in key_rows
            or not footer_fits(body[-1], left, columns, listed)):
        return None
    body = body[len(top):-3]
    ask = ["", *menu["above_question"], menu["question"]]
    end = max((at for at, row in enumerate(body, 1) if row == menu["question"]), default=0)
    start = end - len(ask)
    if start < 1 or body[start:end] != ask:
        return None
    thing = body[:start]
    labels = read_labels(body[end:], columns, menu["rows"])
    if (labels is None or not THINGS[menu["thing"]](thing, columns)
            or is_cut(thing, columns, listed)):
        return None
    # A thing that draws a menu itself is not told apart from the real one with enough certainty.
    if any(row in menu["not_in_thing"] or any(words in row for words in menu_words(listed)) for row in thing):
        return None
    numbers = {row.get("answer"): str(number) for number, row in enumerate(menu["rows"], 1)}
    first = rule + 1 + len(top)  # the first row of the thing asked
    asked = first + end - 1
    places = (rule - 1, *range(first, first + start), asked, len(rows) - 2, len(rows) - 1)
    numbered = {found[2]: at for at, row in enumerate(rows[asked + 1:-3], asked + 1)
                if (found := NUMBERED_ROW.fullmatch(row))}
    return Menu(kind, menu["header"], visible("\n".join(thing)), numbers["allow"], numbers["deny"], labels,
                tuple(rows[rule - 1:]), tuple(rows[:rule - 1]), places, numbered)


def fingerprint(menu, *, pane, version, columns, height):
    """The name of this one question on this one screen. `pane`: the pane fields and the generation of the gate."""
    parts = [list(pane), version, columns, height, menu.kind, menu.rows, menu.above]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def footer_fits(row, left, columns, listed):
    """Check the cancel hint and the model and effort at the opposite edge. The count of background tasks can follow."""
    if not row.startswith(left + "  ") or cells(row) != columns:
        return False
    right = TASKS_PART.sub("", row[len(left):].lstrip(" "))
    name, separator, effort = right.partition(" · ")
    # Two blanks inside the name mean that another part stands between the hint and the model.
    return (bool(separator) and effort in EFFORTS and bool(name) and name == name.strip() and "  " not in name
            and "·" not in name and right.isprintable() and cells(right) <= MAX_MODEL_FOOTER_CELLS
            and not NUMBERED_START.match(name) and not any(words in right for words in menu_words(listed)))


def wraps(previous, row, columns):
    """True when `row` can only be the rest of the row before it: its first word had no place there."""
    return (bool(row) and not row[0].isspace()
            and cells(previous) + 1 + cells(row.split(" ", 1)[0]) > columns - WRAP_MARGIN)


def read_labels(rows, columns, listed):
    """`{number: words}` when the numbered rows are the listed ones in their order, with one of them marked."""
    found, previous = [], None
    for row in rows:
        numbered = NUMBERED_ROW.fullmatch(row)
        if numbered:
            found.append([*numbered.groups(), False])
        elif found and wraps(previous, row, columns):
            found[-1][2] += " " + row
            found[-1][3] = True
        else:
            return None
        previous = row
    if len(found) != len(listed) or [mark for mark, *_ in found].count(">") != 1:
        return None
    labels, starts = {}, set()
    for place, ((_, number, words, wrapped), row) in enumerate(zip(found, listed), 1):
        pattern = re.escape(row["words"]).replace(re.escape("{start}"), "(.+)")
        match = re.fullmatch(pattern, words)
        # Only a row that the page never offers may take two rows of the screen.
        if number != str(place) or match is None or (wrapped and "answer" in row):
            return None
        starts.update(match.groups())
        labels[number] = words
    return labels if len(starts) <= 1 else None


def is_cut(thing, columns, listed):
    """A row at the edge may be clipped even when it has no cut sign."""
    return any(cells(row) >= columns or any(re.search(sign, row) for sign in listed["signs_of_a_cut"])
               for row in thing)


def menu_words(listed):
    for menu in listed["menus"].values():
        yield from menu["above_thing"]
        yield menu["question"]
        for number, row in enumerate(menu["rows"], 1):
            if "answer" in row:
                yield f"{number}. {row['words']}"


# The thing asked: which rows it can have.

def command_fits(thing, columns):
    return (all((row.startswith("   ") and bool(row.strip())) or (at > 0 and wraps(thing[at - 1], row, columns))
                for at, row in enumerate(thing))
            and not splits_a_token(thing))


def splits_a_token(thing):
    """True when a token may go on in the next row: `visible` masks row by row and would show a part or all of it."""
    # From each row on: a word that was before the break can hide the start of a token.
    return any(mask_text("".join(thing[at:])) != "".join(map(mask_text, thing[at:])) for at in range(len(thing)))


def diff_fits(thing, columns):
    """The file with its two counts, then exactly that many numbered rows, each with the further rows of its line. Rows
    that did not change were never captured."""
    head = FILE_ROW.fullmatch(thing[0])
    if head is None:
        return False
    signs, lines = [], []
    for row in thing[1:]:
        if changed := CHANGED_ROW.fullmatch(row):
            signs.append(changed[1])
            lines.append([row])
        elif lines and FURTHER_ROW.fullmatch(row):
            lines[-1].append(row[FURTHER_INDENT:])
        else:
            return False
    return (bool(signs) and (signs.count("+"), signs.count("-")) == (int(head[1]), int(head[2] or 0))
            and not any(map(splits_a_token, lines)))


def access_fits(thing, columns):
    return (len(thing) == 2 and re.fullmatch(r"Read: \S.*", thing[0]) is not None
            and re.fullmatch(r"Reason: \S.*", thing[1]) is not None)


THINGS = {"command": command_fits, "diff": diff_fits, "access": access_fits}


# The trial found only an idle prompt for plans. The artifact overlay has no inline plan to approve.
QUESTION_MENUS = {"1.5.30": "  ↑/↓ Navigate · enter Select · esc Skip"}
PROCESS_STOP_RELEASES = {"1.5.30"}
QUESTION_FOOTER = re.compile(
    r"esc to cancel {2,}auto · Gemini Neon · (?:low|medium|high|xhigh)(?: · [1-9][0-9]* task\(s\) · /tasks)?")


def waiting_menu(lines):
    """Recognize the bottom panel independently of whether its contents are safe to answer."""
    rows = [row for row in lines if row.strip()]
    if len(rows) < 2 or rows[-1].startswith("? for shortcuts"):
        return False
    if any(row.startswith("Keyboard: ↑/↓ Navigate") for row in rows[-3:]):
        return True
    # A previous prompt in scrollback is no evidence when a normal input box follows it.
    rule = next((i for i in range(len(rows) - 1, 0, -1) if not rows[i].strip(RULE)), None)
    hint = rows[-2].startswith(("  ↑/↓ Navigate", "  enter Submit · esc Back"))
    question = rule is not None and rows[rule - 1] == "Question"
    if rows[-1].startswith("esc to cancel"):
        start = rule + 1 if rule is not None else 0
        body = rows[start:-1]
        # A clipped panel can lose its header and key hint while leaving the prompt and write-in row.
        clipped = (any(re.match(r"Question [1-9][0-9]*/[1-9][0-9]*: ", row) for row in body)
                   and any(re.fullmatch(r"(?:> |  )[1-9][0-9]*\. Write-in\.\.\.", row) for row in body))
        return question or hint or clipped
    return hint and question


def read_question(lines, columns, version):
    """One complete screen suffix, including the repeated prompt and the nonselectable write-in row."""
    rows = list(lines)
    while rows and not rows[-1].strip():
        rows.pop()
    if (columns < 80 or len(rows) < 8 or rows[-2] != QUESTION_MENUS.get(version)
            or not QUESTION_FOOTER.fullmatch(rows[-1]) or cells(rows[-1]) != columns):
        return None
    rule = next((i for i in range(len(rows) - 1, 1, -1) if rows[i] == RULE * columns), None)
    if rule is None or rows[rule - 1] != "Question" or rule + 5 >= len(rows):
        return None
    prompt = rows[rule - 2].removeprefix("? ")
    if not prompt.strip() or rows[rule - 2] != "? " + prompt or rows[rule + 1] != "Question 1/1: " + prompt:
        return None
    choices = rows[rule + 2:-3]
    if not choices or len(choices) > 8 or rows[-3] != f"  {len(choices) + 1}. Write-in...":
        return None
    labels, numbered = {}, {}
    marks = 0
    for index, row in enumerate(choices, 1):
        found = NUMBERED_ROW.fullmatch(row)
        if not found or found[2] != str(index) or found[3].startswith(("[", "Write-in")):
            return None
        marks += found[1] == ">"
        labels[found[2]] = found[3]
        numbered[found[2]] = rule + 1 + index
    if (marks != 1 or len(set(labels.values())) != len(labels)
            or any(word in label.casefold() for label in labels.values() for word in ("always", "persist"))):
        return None
    for text in (prompt, *labels.values()):
        if (not text.isprintable() or visible(text) != text
                or re.search(r"…|\.\.\.|\[token hidden\]|\d+ lines? hidden|�", text)):
            return None
    if any(cells(row) >= columns for row in rows[rule + 1:-3]):
        return None
    start = rule - 2
    # Not the rule: one higher on the screen is equal to it, and tmux can name only the first of equal rows.
    return Menu("question", "Question", prompt, "", "", labels, tuple(rows[start:]), tuple(rows[:start]),
                (start, rule - 1, *range(rule + 1, len(rows))), numbered)
