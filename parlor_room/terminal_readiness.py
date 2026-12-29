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
            return "draft"
    else:
        if not line.startswith(PROMPT_PREFIXES):
            return "busy" if screen_busy(rows) else "unknown"
        if stripped not in PROMPT_PREFIXES or cursor_x > len(stripped) + 1:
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
# the results for 2.1.356). The last row names the keys; the choices stand under the question.
QUESTION_END = "esc to cancel"
QUESTION_KEYS = ("tab to amend", "enter to confirm", "enter to select")
QUESTION_HEAD = "Do you want to"
# A question of the agent itself has free text for its question. Its head row, under the rule line, reads
# " Ask · Color", and its last row holds this key.
OWN_QUESTION_KEY = "enter to select"
OWN_QUESTION_SIGN = " · "
# The row "Do you want to …" can go over more rows in a narrow pane.
QUESTION_HEAD_ROWS = 3
CHOICE_SIGN = "❯"
# A choice from the column of the sign on: the sign or a blank, a blank, and "N. text".
CHOICE = re.compile(r"[❯ ] (?P<number>[1-9][0-9]{0,2})\. \S")


def on_question(rows, cursor_x, cursor_y):
    """True when the screen shows a question of Claude Code that one Escape answers with no.

    All of this must hold, and in doubt the answer is False:
    - the last row that is not blank ends in "esc to cancel" and holds "tab to amend", "enter to confirm" or
      "enter to select";
    - the cursor stands on the sign of a row "❯ N. text" above that row. The rows around it are one list: each
      choice starts in the same column, the numbers go from 1 up with no gap, a further row of a choice has its
      text right of the numbers, and no other row has the sign. Only blank rows stand between the list and the
      last row;
    - right above the first choice stands a row that starts with "Do you want to" (the question can go over
      `QUESTION_HEAD_ROWS` rows), with a rule line somewhere above it; or, only with "enter to select", the first
      row under the nearest rule line above holds " · ": the head of a question of the agent itself;
    - every row from that rule line on can be read.

    The words of a question in a reply, or in a message in the box, do not pass: the cursor of a composer stands
    on no "❯ N." row, and a rule line and a footer stand under it. A menu that a person opened (`/model`), and
    the trust question of a new folder, have the list and the last row, but neither head.
    """
    if (not isinstance(rows, (list, tuple)) or not all(isinstance(row, str) for row in rows)
            or type(cursor_x) is not int or cursor_x < 0 or type(cursor_y) is not int or cursor_y < 0):
        return False
    end = next((at for at in range(len(rows) - 1, -1, -1) if rows[at].strip()), None)
    if end is None or cursor_y >= end:
        return False
    foot = rows[end].rstrip()
    if not foot.endswith(QUESTION_END) or not any(key in foot for key in QUESTION_KEYS):
        return False

    def choice(at):
        """The number of the choice that starts in row `at`, or None."""
        row = rows[at]
        found = None if row[:cursor_x].strip(" ") else CHOICE.match(row, cursor_x)
        return int(found["number"]) if found else None

    def further(at):
        """True for a further row of a choice."""
        row = rows[at]
        return bool(row.strip()) and not row[:cursor_x + 3].strip(" ")

    if rows[cursor_y][cursor_x:cursor_x + 1] != CHOICE_SIGN or choice(cursor_y) is None:
        return False
    first = last = cursor_y
    while first > 0 and (choice(first - 1) is not None or further(first - 1)):
        first -= 1
    while last + 1 < end and (choice(last + 1) is not None or further(last + 1)):
        last += 1
    numbers = [number for number in map(choice, range(first, last + 1)) if number is not None]
    if (choice(first) != 1 or len(numbers) < 2 or numbers != list(range(1, len(numbers) + 1))
            or [at for at in range(first, last + 1) if rows[at][cursor_x:cursor_x + 1] == CHOICE_SIGN] != [cursor_y]
            or any(row.strip() for row in rows[last + 1:end])):
        return False

    rule = None
    head = first
    while (head > 0 and first - head < QUESTION_HEAD_ROWS and rows[head - 1].strip()
           and not is_rule_line(rows[head - 1])):
        head -= 1
        if rows[head].lstrip(" ").startswith(QUESTION_HEAD):
            rule = next((at for at in range(head - 1, -1, -1) if is_rule_line(rows[at])), None)
            break
    if rule is None and OWN_QUESTION_KEY in foot:
        above = next((at for at in range(first - 1, -1, -1) if is_rule_line(rows[at])), None)
        under = None if above is None else next((at for at in range(above + 1, first) if rows[at].strip()), None)
        if under is not None and OWN_QUESTION_SIGN in rows[under]:
            rule = above
    if rule is None:
        return False
    return all(row == "" or _line(row) for row in rows[rule:end + 1])


# The words of two screens of Claude Code that still draw an empty box: a menu that lost its keys to a text in
# the box, and a question of the agent (docs/designs/send-during-a-turn.md, the result of try T3).
OPEN_DIALOG_WORDS = ("send or clear your message to answer", "claude has a question for you")


def has_dialog_word(rows, modal_markers=()):
    """True when a row holds a known dialog word: the default ones, those of T3, or one of `modal_markers`."""
    rows = without_helpers(rows)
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
