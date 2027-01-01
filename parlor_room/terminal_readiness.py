"""Classify a single tmux capture for safe terminal input without width or footer matching."""

import re
import unicodedata


# Horizontal divider lines drawn by terminal composers at any pane width.
RULE_ROW = re.compile(r"^\s*[─━═\-—]{3,}\s*$")
# A profile anchor can match a named divider with one rule character after the title.
TITLED_RULE_ROW = re.compile(r"^\s*[─━═\-—]{3,}(?P<title>.*?)[─━═\-—]+\s*$")
# Active background-task row ("● [time] command") that does not block an idle composer.
ACTIVITY_ROW = re.compile(r"^\s*●\s+\[(?:[01]?\d|2[0-3]):[0-5]\d(?::[0-5]\d)?\]\s+\S")
SPINNER_CHARS = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏⣾⣽⣻⢿⡿⣟⣯⣷◐◓◑◒"
LEADING_SPINNERS = "✢✳✶✻✽"
BUSY_PHRASES = ("esc to interrupt", "esc to cancel")
BUSY_STATUS_RE = re.compile(
    r"^(?:working|thinking|compacting|generating|streaming|running)(?:\b|[.…])",
    re.IGNORECASE,
)
DEFAULT_MODAL_MARKERS = (
    "allow?",
    "allow once?",
    "do you want to proceed?",
    "upgrade to antigravity cli",
)
PROMPT_PREFIXES = ("❯", ">")
# Claude Code shows its effort level for some seconds after its start, as "◐ medium · /effort".
EFFORT_SIGN = re.compile(r"[◐◓◑◒]\s+\w+\s+·\s+/effort\b")
# What `capture-pane -e` adds to the text: SGR, other CSI, strings such as OSC 8 links, short escapes, and the
# two charset shifts. A sequence that is cut off matches nothing, so its escape character stays.
SEQUENCE = re.compile(
    r"\x1b\[(?P<sgr>[0-9;:]*)m"
    r"|\x1b\[[0-?]*[ -/]*[@-~]"
    r"|\x1b[\]PX^_][^\x07\x1b]*(?:\x07|\x1b\\)"
    r"|\x1b[ -/]*[0-OQ-WYZ\\`-~]"
    r"|[\x0e\x0f]"
)


def _dim_after(numbers, dim):
    """The dim attribute after one SGR sequence with these numbers."""
    codes = [code.lstrip("0") for code in numbers.split(";")]
    at = 0
    while at < len(codes):
        if codes[at] == "2":
            dim = True
        elif codes[at] in ("", "22"):
            dim = False
        elif codes[at] in ("38", "48", "58"):
            # A color has its own numbers: 5;n or 2;r;g;b. After any other form the rest says nothing sure.
            kind = codes[at + 1] if at + 1 < len(codes) else ""
            at += {"5": 2, "2": 4}.get(kind, len(codes))
        at += 1
    return dim


def _gray_after(numbers, gray):
    """Whether the text color is the gray of a hint (SGR 90) after one SGR sequence with these numbers."""
    codes = [code.lstrip("0") for code in numbers.split(";")]
    at = 0
    while at < len(codes):
        code = codes[at]
        if code == "90":
            gray = True
        elif code in ("", "39") or (code.isdecimal() and (30 <= int(code) <= 37 or 91 <= int(code) <= 97)):
            gray = False
        elif code in ("38", "48", "58"):
            kind = codes[at + 1] if at + 1 < len(codes) else ""
            if code == "38":
                gray = False
            at += {"5": 2, "2": 4}.get(kind, len(codes))
        elif not code.isdecimal():
            # A form with colons or another sign: the color is not known, and text that is not surely gray counts
            # as typed.
            gray = False
        at += 1
    return gray


class Rows(list):
    """The rows of `plain_rows`. `hints` holds, for a prompt row whose whole text behind the sign is gray or dim,
    the column where that text starts. Only a reader that knows the cursor can say whether it is a hint."""

    def __init__(self, rows=(), hints=None):
        super().__init__(rows)
        self.hints = dict(hints or {})


def without_hint(rows, cursor_x, cursor_y):
    """The rows without the gray hint of an empty composer.

    The text behind the prompt sign goes when all of it is gray (SGR 90) or dim and the cursor stands right after
    the sign. Gray text with the cursor elsewhere stays: it reads as a draft. Rows from another source than
    `plain_rows` come back as they are.
    """
    hints = getattr(rows, "hints", None)
    if not isinstance(hints, dict) or type(cursor_x) is not int or type(cursor_y) is not int:
        return rows
    start = hints.get(cursor_y)
    if type(start) is not int or not 0 <= cursor_y < len(rows) or not 1 <= cursor_x <= start:
        return rows
    cleared = list(rows)
    cleared[cursor_y] = rows[cursor_y][:start].rstrip(" ")
    return cleared


def plain_rows(captured, cursor=None):
    """The rows of `capture-pane -e -p` as `capture-pane -p` gives them, without the dim text behind a prompt.

    An empty composer can show a dim suggestion, which is no draft. Dim text on any other row stays. A row with
    a sequence that is cut off stays as it is, so the classifiers cannot read it.

    A fresh composer can also show a hint in gray (SGR 90). It is a hint only while the cursor stands right after
    the prompt sign, so the rows keep it and note where it starts (`Rows.hints`); `without_hint` and the
    classifiers take it away when they know the cursor. With `cursor` as `(cursor_x, cursor_y)` it is taken away
    here.
    """
    rows = Rows()
    dim = gray = False  # tmux writes only changes, so an attribute goes on into the next row.
    for raw in captured.decode("utf-8", errors="replace").splitlines():
        pieces, end = [], 0
        for found in SEQUENCE.finditer(raw):
            pieces.append((raw[end:found.start()], dim, gray))
            end = found.end()
            if found["sgr"] is not None:
                dim = _dim_after(found["sgr"], dim)
                gray = _gray_after(found["sgr"], gray)
        pieces.append((raw[end:], dim, gray))
        text = "".join(piece for piece, _, _ in pieces)
        if "\x1b" in text:
            rows.append(raw)
            dim = gray = False  # Not known: text that is not surely dim counts as typed.
            continue
        if text.startswith(PROMPT_PREFIXES):
            # The blank after the sign belongs to the prompt.
            start = 2 if text[1:2] in (" ", "\u00a0") else 1
            drawn = [(char, faint, hint) for piece, faint, hint in pieces for char in piece]
            behind = [(char, hint) for char, faint, hint in drawn[start:] if not faint]
            text = text[:start] + "".join(char for char, _ in behind)
            # Spaces at the end have no color to read.
            shown = "".join(char for char, _ in behind).rstrip(" ")
            if shown and all(hint for _, hint in behind[:len(shown)]):
                rows.hints[len(rows)] = start
        # `capture-pane -p` cuts spaces at the end; with -e a sequence can stand behind them.
        rows.append(text.rstrip(" "))
    if cursor is not None:
        cleared = without_hint(rows, *cursor)
        return cleared if isinstance(cleared, Rows) else Rows(cleared)
    return rows


# How Antigravity CLI 1.5.30 shows its background helpers, at 120 and 200 columns: under the box stand one row for
# each helper and one more full rule, and the footer ends in their number.
HELPER_ROW = re.compile(
    r"  ● Agent\(self: \S.*?\) · \S.*?  \S.* · (?:(?:[0-9]+h)?[0-9]{1,2}m)?[0-9]{1,2}s")
HELPER_FOOTER = re.compile(r"(?P<rest>.* · .*) · (?P<count>[1-9][0-9]*) subagent\(s\)")
# A row of a draft starts with the prompt sign or two spaces, so it is never such a rule.
FULL_RULE = re.compile(r"─{3,}")


def without_helpers(rows, cursor_y=None):
    """The rows as Antigravity CLI draws them with no helper: no helper rows, no rule under them, and no number in
    the footer.

    The state of a helper is free text of a model, so no reader may take it for a prompt, a menu or a sign of work.
    Only the exact block goes: the rule under the box, as many helper rows as the footer says, an equal rule, and
    the footer as the last row with text. With `cursor_y` the block must also follow the box of the cursor. All
    other rows come back as they are.
    """
    if not isinstance(rows, (list, tuple)) or not all(isinstance(row, str) for row in rows):
        return rows
    end = next((at for at in range(len(rows) - 1, -1, -1) if rows[at].strip()), None)
    footer = None if end is None else HELPER_FOOTER.fullmatch(rows[end])
    if footer is None:
        return rows
    start = end - 2
    while start >= 0 and _line(rows[start]) and HELPER_ROW.fullmatch(rows[start]):
        start -= 1
    if (start < 0 or str(end - 2 - start) != footer["count"] or not FULL_RULE.fullmatch(rows[start])
            or rows[end - 1] != rows[start]):
        return rows
    if cursor_y is not None and (cursor_y >= start or any(map(FULL_RULE.fullmatch, rows[cursor_y + 1:start]))):
        return rows
    # The right part of the footer stands at the edge of the pane, so the blanks before it grow again.
    rest = footer["rest"]
    gap = rest.rfind("  ")
    if gap >= 0:
        rest = rest[:gap] + " " * (len(rows[end]) - len(rest)) + rest[gap:]
    return [*rows[:start + 1], rest, *rows[end + 1:]]


def _helpers_left(rows, cursor_y):
    """True when `without_helpers` left a sign of helpers under the cursor: a shape that nobody has seen."""
    return any(isinstance(row, str) and (HELPER_FOOTER.fullmatch(row) or HELPER_ROW.fullmatch(row))
               for row in rows[cursor_y + 1:])


# How Antigravity CLI 1.5.30 shows a message that waits: above the box, and with this hint below it.
QUEUED_ROW = re.compile(r"^▸ (.+) \(alt\+m to send immediately\)$")
QUEUED_HINT = "Press up to edit queued messages"


def queued_messages(rows):
    """The texts that the queue of Antigravity CLI shows whole. Any other screen, and a text that is cut, give nothing."""
    rows = without_helpers(rows)
    end = next((at for at in range(len(rows) - 1, -1, -1) if rows[at].strip()), None)
    if (end is None or end < 3 or not rows[end].strip().startswith(QUEUED_HINT) or not is_rule_line(rows[end - 1])
            or not rows[end - 2].startswith(PROMPT_PREFIXES) or not is_rule_line(rows[end - 3])):
        return []
    texts = []
    for row in reversed(rows[:end - 3]):
        found = QUEUED_ROW.match(row)
        if not found:
            break
        if not found[1].endswith(("...", "…")):
            texts.append(found[1])
    return texts


def _line(value):
    return isinstance(value, str) and value.replace("\u00a0", " ").isprintable() and "\ufffd" not in value


def _lines(values):
    return isinstance(values, (list, tuple)) and bool(values) and all(map(_line, values))


def is_rule_line(line):
    return isinstance(line, str) and bool(RULE_ROW.match(line))


def _titled_rule(line):
    """Match three or more rule characters before a title and one or more after it.

    The title of a session changes, so a profile cannot name it.
    """
    found = TITLED_RULE_ROW.match(line) if isinstance(line, str) else None
    return found is not None and bool(found["title"].strip())


def _anchor_matches(actual, expected):
    if is_rule_line(expected):
        return is_rule_line(actual) or _titled_rule(actual)
    return actual.rstrip() == expected.rstrip()


def has_spinner(line):
    if not isinstance(line, str):
        return False
    # The effort sign of an idle Claude Code is no sign of work.
    line = EFFORT_SIGN.sub("", line)
    if any(ch in line for ch in SPINNER_CHARS):
        return True
    stripped = line.lstrip()
    # Claude reuses the spinner glyph on completed turn summaries.
    if re.match(r"^[✢✳✶✻✽]\s+\w+ed for \d+(?:\.\d+)?[smh]\b", stripped):
        return False
    return bool(stripped) and stripped[0] in LEADING_SPINNERS


def has_busy_marker(line, *, check_status_words=True):
    if not isinstance(line, str) or ACTIVITY_ROW.match(line) or is_rule_line(line):
        return False
    if has_spinner(line):
        return True
    folded = line.casefold()
    if any(marker in folded for marker in BUSY_PHRASES):
        return True
    if check_status_words and BUSY_STATUS_RE.match(line.strip()):
        return True
    return False


def screen_busy(rows, cursor_y=None):
    """Return True when the active region shows a spinner or busy marker."""
    if not isinstance(rows, (list, tuple)) or not rows:
        return False
    rows = without_helpers(rows, cursor_y if cursor_y is not None and 0 <= cursor_y < len(rows) else None)
    if cursor_y is not None and 0 <= cursor_y < len(rows):
        above = rows[max(0, cursor_y - 4):cursor_y]
        if any(has_busy_marker(row, check_status_words=False)
               or re.fullmatch(r"(?:working|thinking|compacting|generating|streaming|running)[.…]*",
                               row.strip(), re.IGNORECASE) for row in above):
            return True
        below = rows[cursor_y + 1:]
        return any(has_busy_marker(row, check_status_words=True) for row in below)
    tail = [row for row in rows if isinstance(row, str) and row.strip()][-8:]
    return any(has_busy_marker(row, check_status_words=True) or ACTIVITY_ROW.match(row) for row in tail)


def classify_terminal(rows, cursor_x, cursor_y, *, modal_markers=(), empty_rows=None, prompt_cursor_x=None):
    """Classify a live terminal capture as ready, draft, dialog, busy, or unknown.

    Does not depend on terminal width or exact footer text. Only an idle empty
    prompt with no dialog, draft, spinner, or busy marker returns ready.
    The rows of background helpers are skipped (`without_helpers`).
    """
    if (not isinstance(rows, (list, tuple)) or not rows
            or type(cursor_x) is not int or cursor_x < 0
            or type(cursor_y) is not int or cursor_y < 0):
        return "unknown"

    rows = without_helpers(without_hint(rows, cursor_x, cursor_y), cursor_y)
    band_start =max(0, cursor_y - 3) if cursor_y < len(rows) else 0
    controls = rows[band_start:]
    if not all(row == "" or _line(row) for row in controls):
        return "unknown"

    busy_folded = {phrase.casefold() for phrase in BUSY_PHRASES}
    markers = [marker.casefold() for marker in (*DEFAULT_MODAL_MARKERS, *modal_markers)
               if isinstance(marker, str) and marker.strip() and marker.strip().casefold() not in busy_folded]
    for row in controls:
        folded = row.casefold()
        if any(marker in folded for marker in markers):
            return "dialog"

    if cursor_y >= len(rows):
        return "busy" if screen_busy(rows) else "unknown"

    line = rows[cursor_y]
    stripped = line.rstrip()
    if empty_rows:
        stripped_empty = {row.rstrip() for row in empty_rows}
        on_prompt = (line in empty_rows or stripped in stripped_empty
                     or line.startswith(PROMPT_PREFIXES))
        if not on_prompt:
            return "busy" if screen_busy(rows) else "unknown"
        if stripped in PROMPT_PREFIXES:
            is_empty = cursor_x <= len(stripped) + 1
        else:
            is_empty = ((line in empty_rows or stripped in stripped_empty)
                        and (prompt_cursor_x is None or cursor_x == prompt_cursor_x))
        if not is_empty:
            if claude_menu(rows, cursor_x, cursor_y) is not None:
                return "busy" if screen_busy(rows) else "dialog"
            return "draft"
    else:
        if not line.startswith(PROMPT_PREFIXES):
            return "busy" if screen_busy(rows) else "unknown"
        if stripped not in PROMPT_PREFIXES or cursor_x > len(stripped) + 1:
            if claude_menu(rows, cursor_x, cursor_y) is not None:
                return "busy" if screen_busy(rows) else "dialog"
            return "draft"

    if screen_busy(rows, cursor_y=cursor_y):
        return "busy"
    # The cursor can sit on a blank first line of a multiline draft.
    if cursor_y + 1 >= len(rows) or not is_rule_line(rows[cursor_y + 1]) or _helpers_left(rows, cursor_y):
        return "unknown"
    return "ready"


def on_empty_prompt(rows, cursor_x, cursor_y, *, empty_rows=None, prompt_cursor_x=None):
    """True when the cursor stands on a prompt row that is exactly an empty prompt, with a rule line under it.

    `classify_terminal` says `busy` also with the cursor on no prompt row (a pager, a question, an unknown menu),
    when a turn marker is drawn. So a key that must reach the composer needs this test too. The rules for an empty
    row are those of `classify_terminal`.
    """
    if (not isinstance(rows, (list, tuple)) or type(cursor_x) is not int or cursor_x < 0
            or type(cursor_y) is not int or not 0 <= cursor_y < len(rows) - 1):
        return False
    rows = without_hint(rows, cursor_x, cursor_y)
    line = rows[cursor_y]
    if not _line(line) or not is_rule_line(rows[cursor_y + 1]):
        return False
    stripped = line.rstrip()
    if stripped in PROMPT_PREFIXES:
        return cursor_x <= len(stripped) + 1
    if not empty_rows:
        return False
    return ((line in empty_rows or stripped in {row.rstrip() for row in empty_rows})
            and (prompt_cursor_x is None or cursor_x == prompt_cursor_x))


# A question of Claude Code that Stop may answer with Escape (docs/designs/stop-a-turn.md, section 4, step 2, and
# the results for 2.1.356 and 2.1.358). The last row names the keys; the choices stand under the question.
QUESTION_END = "esc to cancel"
QUESTION_KEYS = ("tab to amend", "enter to confirm", "enter to select")
QUESTION_HEAD = "Do you want to"
# A question of the agent itself has free text for its question. Its head row, under the rule line, reads
# " Ask · Color" (one question) or " Ask  Note   Cover   Submit" (several questions).
OWN_QUESTION_KEY = "enter to select"
OWN_QUESTION_SIGN = " · "
MULTI_QUESTION_HEAD = re.compile(r"^(?:←\s+)?Ask\s+\S.*\s+(?:[☐☑☒✓✔]\s+)?Submit(?:\s+→)?$")
SUBMIT_HEADS = ("Ready to submit your answers?", "Submit your answers?")
PLAN_HEADS = ("Would you like to proceed?", "Ready to code?")
PLAN_FOOTER = "ctrl+g to edit"
PLAN_HINTS = (
    "yes, and use auto mode",
    "manually approve edits",
    "tell claude what to change",
    "approve with this feedback",
    "keep planning",
    "yes, and accept edits",
    "yes, clear context",
)
# The row "Do you want to …" or "Would you like to proceed?" can go over more rows in a narrow pane.
QUESTION_HEAD_ROWS = 3
CHOICE_SIGN = "❯"
# A choice from the column of the sign on: the sign or a blank, a blank, and "N. text".
CHOICE = re.compile(r"[❯ ] (?P<number>[1-9][0-9]{0,2})\. \S")
NUMBERED_LINE = re.compile(r"^(?P<indent> *)(?P<mark>[❯ ]) (?P<number>[1-9][0-9]{0,2})\. \S")
CHECKBOX_LINE = re.compile(r"^(?P<indent> *)(?P<mark>[❯ ]) (?:\[[ xX✓✔]\]|[☐☑☒✓✔]) \S")
NUMBERED_TICK = re.compile(r"[❯ ] [1-9][0-9]{0,2}\. (?:\[[ xX✓✔]\]|[☐☑☒✓✔])")
ACTION_LINE = re.compile(r"^(?P<indent> *)(?P<mark>[❯ ]) (?:Submit(?:\s+\w+){0,2}|Next)\s*$")
SUBMIT_CHOICE = re.compile(r"[❯ ] [1-9][0-9]{0,2}\. (?:Submit|Next)\b", re.IGNORECASE)
OTHER_LINE = re.compile(r"^(?P<indent> *)(?P<mark>[❯ ]) (?:Type something else|Other)\b")


def _head_above(rows, first, prefixes):
    """Find a heading row within `QUESTION_HEAD_ROWS` non-blank rows above `first`, before any rule line."""
    head = first
    while (head > 0 and first - head < QUESTION_HEAD_ROWS and rows[head - 1].strip()
           and not is_rule_line(rows[head - 1])):
        head -= 1
        stripped = rows[head].lstrip(" ")
        if any(stripped.startswith(prefix) for prefix in prefixes):
            return head
    return None


def _parse_numbered_list(rows, last, action):
    """Parse a numbered choice list ending at `last` (with optional trailing `action`).

    Returns `(first, sign_col, chosen_y, has_ticks, has_submit)` or `None`.
    """
    scan = last
    while scan >= 0 and rows[scan].strip() and not NUMBERED_LINE.match(rows[scan]):
        scan -= 1
    if scan < 0 or not rows[scan].strip():
        return None
    found = NUMBERED_LINE.match(rows[scan])
    sign_col = len(found["indent"])
    if action is not None and action[1] != sign_col:
        return None

    def choice(at):
        row = rows[at]
        matched = None if row[:sign_col].strip(" ") else CHOICE.match(row, sign_col)
        return int(matched["number"]) if matched else None

    def further(at):
        row = rows[at]
        return bool(row.strip()) and not row[:sign_col + 3].strip(" ")

    if not all(further(at) for at in range(scan + 1, last + 1)):
        return None
    first = scan
    while first > 0:
        if choice(first - 1) is not None or further(first - 1):
            first -= 1
        elif first >= 2 and not rows[first - 1].strip() and SUBMIT_CHOICE.match(rows[first], sign_col):
            # A multi-select Submit row can sit after one blank row below the last option.
            prev = first - 2
            while prev > 0 and further(prev):
                prev -= 1
            if choice(prev) == choice(first) - 1:
                first = prev
            else:
                break
        else:
            break
    numbers = [number for number in map(choice, range(first, last + 1)) if number is not None]
    if choice(first) != 1 or len(numbers) < 2 or numbers != list(range(1, len(numbers) + 1)):
        return None
    marked = [at for at in range(first, last + 1) if rows[at][sign_col:sign_col + 1] == CHOICE_SIGN]
    if action is not None and action[2]:
        marked.append(action[0])
    if len(marked) != 1:
        return None
    has_ticks = any(NUMBERED_TICK.match(rows[at], sign_col) for at in range(first, last + 1))
    has_submit = action is not None or bool(SUBMIT_CHOICE.match(rows[scan], sign_col))
    return first, sign_col, marked[0], has_ticks, has_submit


def _parse_checkbox_list(rows, last, action):
    """Parse an unnumbered checkbox list (`[ ] ...`, `☐ ...`) ending at `last` (with optional trailing `action`).

    Returns `(first, sign_col, chosen_y, True, has_submit)` or `None`.
    """
    scan = last
    while scan >= 0 and rows[scan].strip() and not (CHECKBOX_LINE.match(rows[scan]) or OTHER_LINE.match(rows[scan])):
        scan -= 1
    if scan < 0 or not rows[scan].strip():
        return None
    found = CHECKBOX_LINE.match(rows[scan]) or OTHER_LINE.match(rows[scan])
    sign_col = len(found["indent"])
    if action is not None and action[1] != sign_col:
        return None

    def item(at):
        row = rows[at]
        if row[:sign_col].strip(" "):
            return None
        matched = CHECKBOX_LINE.match(row) or OTHER_LINE.match(row)
        return matched if matched and len(matched["indent"]) == sign_col else None

    def further(at):
        row = rows[at]
        return bool(row.strip()) and not row[:sign_col + 3].strip(" ")

    if not all(further(at) for at in range(scan + 1, last + 1)):
        return None
    first = scan
    while first > 0 and (item(first - 1) is not None or further(first - 1)):
        first -= 1
    boxes = [at for at in range(first, last + 1)
             if (matched := CHECKBOX_LINE.match(rows[at])) and len(matched["indent"]) == sign_col]
    if len(boxes) < 2 or boxes[0] != first:
        return None
    marked = [at for at in range(first, last + 1) if rows[at][sign_col:sign_col + 1] == CHOICE_SIGN]
    if action is not None and action[2]:
        marked.append(action[0])
    if len(marked) != 1:
        return None
    return first, sign_col, marked[0], True, action is not None


def _claude_menu_match(rows):
    """Find a Claude question, multi-select, multi-question, plan, or permission menu at the bottom of `rows`.

    Returns `(kind, sign_col, chosen_y)` where `kind` is `"permission"`, `"question"`, or `"plan"`, or `None`.
    """
    if not isinstance(rows, (list, tuple)) or not all(isinstance(row, str) for row in rows):
        return None
    end = next((at for at in range(len(rows) - 1, -1, -1) if rows[at].strip()), None)
    if end is None:
        return None
    foot_start = end
    foot = rows[end].rstrip()
    if not foot.endswith(QUESTION_END):
        return None
    if PLAN_FOOTER not in foot.casefold() and end > 0 and PLAN_FOOTER in rows[end - 1].casefold():
        foot_start = end - 1
        foot = rows[end - 1].rstrip() + " " + foot.lstrip()
    foot_folded = foot.casefold()

    last = next((at for at in range(foot_start - 1, -1, -1) if rows[at].strip()), None)
    if last is None:
        return None
    action = None
    found_action = ACTION_LINE.match(rows[last])
    if found_action:
        action = (last, len(found_action["indent"]), found_action["mark"] == CHOICE_SIGN)
        last = next((at for at in range(last - 1, -1, -1) if rows[at].strip() and not is_rule_line(rows[at])), None)
        if last is None:
            return None

    parsed = _parse_numbered_list(rows, last, action) or _parse_checkbox_list(rows, last, action)
    if parsed is None:
        return None
    first, sign_col, chosen_y, has_ticks, has_submit = parsed

    if action is None:
        plan_head = _head_above(rows, first, PLAN_HEADS)
        if plan_head is not None:
            body = "\n".join(rows[first:last + 1]).casefold()
            if (PLAN_FOOTER in foot_folded
                    or (any(key in foot_folded for key in QUESTION_KEYS)
                        and any(hint in body for hint in PLAN_HINTS))):
                rule = next((at for at in range(plan_head - 1, -1, -1) if is_rule_line(rows[at])), None)
                start = plan_head if rule is None else rule
                if all(row == "" or _line(row) for row in rows[start:end + 1]):
                    return "plan", sign_col, chosen_y

    if action is None and not has_ticks and any(key in foot_folded for key in QUESTION_KEYS):
        perm_head = _head_above(rows, first, (QUESTION_HEAD,))
        if perm_head is not None:
            rule = next((at for at in range(perm_head - 1, -1, -1) if is_rule_line(rows[at])), None)
            if rule is not None and all(row == "" or _line(row) for row in rows[rule:end + 1]):
                return "permission", sign_col, chosen_y

    above = next((at for at in range(first - 1, -1, -1) if is_rule_line(rows[at])), None)
    floor = (above + 1) if above is not None else 0
    under = next((at for at in range(floor, first) if rows[at].strip()), None)
    head_at, multi, single = None, False, False
    if above is not None and under is not None:
        head_row = rows[under]
        if MULTI_QUESTION_HEAD.match(head_row.strip()):
            head_at, multi = under, True
        elif OWN_QUESTION_SIGN in head_row:
            head_at, single = under, True
    if head_at is None:
        for at in range(first - 1, max(floor, first - 16) - 1, -1):
            row = rows[at]
            if MULTI_QUESTION_HEAD.match(row.strip()):
                head_at, multi = at, True
                break
            if first - at <= 6 and row.lstrip(" ").startswith("Ask" + OWN_QUESTION_SIGN):
                head_at, single = at, True
                break
    if head_at is not None:
        if multi:
            footer_ok = any(key in foot_folded for key in ("enter to select", "enter to confirm", "space to toggle"))
        elif single:
            footer_ok = (OWN_QUESTION_KEY in foot_folded or "space to toggle" in foot_folded
                         or ("enter to confirm" in foot_folded and (has_ticks or has_submit)))
        else:
            footer_ok = False
        if footer_ok:
            start = head_at if above is None else above
            if all(row == "" or _line(row) for row in rows[start:end + 1]):
                return "question", sign_col, chosen_y

    submit_head = _head_above(rows, first, SUBMIT_HEADS)
    if submit_head is not None and any(key in foot_folded for key in ("enter to select", "enter to confirm")):
        start = submit_head if above is None else above
        if all(row == "" or _line(row) for row in rows[start:end + 1]):
            return "question", sign_col, chosen_y

    return None


def claude_menu(rows, cursor_x=None, cursor_y=None):
    """The kind of Claude interactive menu open at the bottom of `rows` (`"question"` or `"plan"`), or `None`.

    Recognizes single questions, multi-select questions, multi-question tabs (including the Submit page),
    and plan approval menus. A quoted menu in a reply above a composer returns `None`.
    """
    if cursor_x is not None and cursor_y is not None and on_empty_prompt(rows, cursor_x, cursor_y):
        return None
    found = _claude_menu_match(rows)
    return found[0] if found is not None and found[0] in ("question", "plan") else None


def on_question(rows, cursor_x, cursor_y):
    """True when the screen shows a question or plan menu of Claude Code that one Escape answers with no.

    The cursor must stand on the `❯` sign of the chosen row so `press_stop` can bind Escape to that cursor.
    The words of a question in a reply, `/model`, and the trust prompt of a new folder return False.
    """
    if type(cursor_x) is not int or cursor_x < 0 or type(cursor_y) is not int or cursor_y < 0:
        return False
    found = _claude_menu_match(rows)
    return found is not None and (cursor_x, cursor_y) == (found[1], found[2])


# The words of two screens of Claude Code that still draw an empty box: a menu that lost its keys to a text in
# the box, and a question of the agent (docs/designs/send-during-a-turn.md, the result of try T3).
OPEN_DIALOG_WORDS = ("send or clear your message to answer", "claude has a question for you")


def has_dialog_word(rows, modal_markers=()):
    """True when a row holds a known dialog word or an open Claude menu stands at the bottom."""
    rows = without_helpers(rows)
    if claude_menu(rows) is not None:
        return True
    busy = {phrase.casefold() for phrase in BUSY_PHRASES}
    words = [marker.casefold() for marker in (*DEFAULT_MODAL_MARKERS, *OPEN_DIALOG_WORDS, *modal_markers)
             if isinstance(marker, str) and marker.strip() and marker.strip().casefold() not in busy]
    return any(word in row.casefold() for row in rows if isinstance(row, str) for word in words)


def open_for_wake(rows, cursor_x, cursor_y, *, modal_markers=(), empty_rows=None, prompt_cursor_x=None, band=-3):
    """True when a session at work shows an empty composer that takes one typed line.

    `classify_terminal` says `busy` for this screen, and also for a permission menu, a plan, a question, a list
    and a pager. So `busy` proves nothing here. This is true only with all of it: the cursor on the prompt row;
    that row exactly an empty prompt; a rule line under it; every row of the band readable; no dialog word in the
    band; a turn marker drawn; no row of the screen that says "compacting" or holds one of `OPEN_DIALOG_WORDS`.
    The band starts `band` rows above the cursor (3, as in `classify_terminal`) and ends with the screen. The
    row of the turn marker can stand above the band, with a tip or a list under it, so the last test reads every
    row. A chat that only names such a word keeps the screen closed until the turn ends, which is the safe side.

    It cannot prove that no menu without a known word is open. The caller pastes without Enter and reads the
    composer again before any Enter.
    """
    if (not isinstance(rows, (list, tuple)) or type(cursor_x) is not int or type(cursor_y) is not int
            or type(band) is not int or band > 0):
        return False
    if claude_menu(rows, cursor_x, cursor_y) is not None:
        return False
    if not on_empty_prompt(rows, cursor_x, cursor_y, empty_rows=empty_rows, prompt_cursor_x=prompt_cursor_x):
        return False
    rows = without_hint(rows, cursor_x, cursor_y)
    controls = without_helpers(rows, cursor_y)[max(0, cursor_y + band):]
    if not all(row == "" or _line(row) for row in controls):
        return False
    if has_dialog_word(controls, modal_markers) or _helpers_left(controls, cursor_y - max(0, cursor_y + band)):
        return False
    # Also the rows of helpers: the look after the paste reads every row for these words, and it must not be the
    # first one to refuse, with the line already in the box.
    drawn = [row.casefold() for row in rows if isinstance(row, str)]
    if any(word in row for row in drawn for word in ("compacting", *OPEN_DIALOG_WORDS)):
        return False
    return screen_busy(rows, cursor_y=cursor_y)


def classify(rows, cursor_x, cursor_y, profile, phase="idle", queues_while_busy=False):
    """Return ready, draft, dialog, busy, or unknown. Only ready permits input.

    Use plain, unjoined capture-pane lines and zero-based tmux coordinates.
    Horizontal rule anchors match regardless of pane width. A busy phase,
    spinner, or busy marker never permits terminal input. The rows of background
    helpers are skipped (`without_helpers`), so the profile needs no row for them.
    """
    if (not isinstance(profile, dict) or not isinstance(rows, (list, tuple))
            or type(cursor_x) is not int or cursor_x < 0
            or type(cursor_y) is not int or not 0 <= cursor_y < len(rows)
            or phase not in ("idle", "busy") or type(queues_while_busy) is not bool):
        return "unknown"

    column = profile.get("cursor_x")
    empty = profile.get("empty_rows")
    above = profile.get("above")
    below = profile.get("below")
    band = profile.get("band")
    markers = profile.get("modal_markers")
    if (type(column) is not int or column < 0
            or not _lines(empty) or not all(row.strip() for row in empty)
            or not _lines(above) or not any(row.strip() for row in above)
            or not _lines(below) or not any(row.strip() for row in below)
            or not _lines(markers) or not all(marker.strip() for marker in markers)
            or not isinstance(band, (list, tuple)) or len(band) != 2
            or any(type(offset) is not int for offset in band)):
        return "unknown"

    rows = without_helpers(without_hint(rows, cursor_x, cursor_y), cursor_y)
    first, last = cursor_y + band[0], cursor_y + band[1]
    top, bottom = cursor_y - len(above), cursor_y + len(below)
    if not 0 <= first <= top < cursor_y < bottom <= last < len(rows):
        return "unknown"
    controls = rows[first:last + 1]
    if not all(row == "" or _line(row) for row in controls):
        return "unknown"
    folded = [marker.casefold() for marker in markers]
    for row in controls:
        line = row.casefold()
        if any(marker in line for marker in folded):
            return "dialog"

    if (not all(_anchor_matches(a, e) for a, e in zip(rows[top:cursor_y], above, strict=True))
            or not all(_anchor_matches(a, e) for a, e in zip(rows[cursor_y + 1:bottom + 1], below, strict=True))):
        return "unknown"
    stripped_empty = {row.rstrip() for row in empty}
    if (rows[cursor_y] not in empty and rows[cursor_y].rstrip() not in stripped_empty) or cursor_x != column:
        return "draft"
    if phase == "busy" or screen_busy(rows, cursor_y=cursor_y):
        return "busy"
    if _helpers_left(rows, cursor_y):
        return "unknown"
    return "ready"


def cells(row):
    return len(row) + sum(unicodedata.east_asian_width(char) in "WF" for char in row)


def shows(box, wanted):
    """Whether the box holds `wanted`: a row break of the screen stands for nothing, a space or a line break."""
    pattern = "[ \n]?".join(map(re.escape, box.split("\n")))
    return re.fullmatch(pattern, wanted) is not None


BOX_TOP_ROW = re.compile(r"[─━═\-—]{3,}(?:.*[─━═\-—])?")


def is_box_top(line, width):
    """Match a full-width divider starting in the first cell, with or without a title."""
    return isinstance(line, str) and cells(line) == width and bool(BOX_TOP_ROW.fullmatch(line))


def box_top(rows, y):
    """Find the composer top above cursor row y, using the bottom divider for width."""
    if not 0 < y < len(rows) - 1 or not is_rule_line(rows[y + 1]):
        return None
    width = cells(rows[y + 1])
    top = y - 1
    # Draft rows start with two spaces or the prompt sign, so they cannot match.
    while top >= 0 and not is_box_top(rows[top], width):
        top -= 1
    return top if top >= 0 else None


def picture_box(rows, x, y, *, empty_rows=None, prompt_cursor_x=None):
    """Read the whole ruled composer. Refuse a clipped prompt or a cursor inside the text."""
    top = box_top(rows, y)
    if top is None:
        return None
    first = rows[top + 1]
    if top == y - 1 and on_empty_prompt(rows, x, y, empty_rows=empty_rows, prompt_cursor_x=prompt_cursor_x):
        return ""
    end = cells(rows[y])
    if not rows[y] and top + 1 < y:
        end = 2
    if not first.startswith(("❯ ", "❯\u00a0", "> ")) or x not in (end, end + 1):
        return None
    lines = [first[2:]]
    for line in rows[top + 2:y + 1]:
        if line and not line.startswith("  "):
            return None
        lines.append(line[2:])
    return "\n".join(lines) + (" " if x == end + 1 else "")
