"""Classify a single tmux capture for safe terminal input without width or footer matching."""

import re


# Horizontal divider lines drawn by terminal composers at any pane width.
RULE_ROW = re.compile(r"^\s*[─━═\-—]{3,}\s*$")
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


def plain_rows(captured):
    """The rows of `capture-pane -e -p` as `capture-pane -p` gives them, without the dim text behind a prompt.

    An empty composer can show a dim suggestion, which is no draft. Dim text on any other row stays. A row with
    a sequence that is cut off stays as it is, so the classifiers cannot read it.
    """
    rows = []
    dim = False  # tmux writes only changes, so an attribute goes on into the next row.
    for raw in captured.decode("utf-8", errors="replace").splitlines():
        pieces, end = [], 0
        for found in SEQUENCE.finditer(raw):
            pieces.append((raw[end:found.start()], dim))
            end = found.end()
            if found["sgr"] is not None:
                dim = _dim_after(found["sgr"], dim)
        pieces.append((raw[end:], dim))
        text = "".join(piece for piece, _ in pieces)
        if "\x1b" in text:
            rows.append(raw)
            dim = False  # Not known: text that is not surely dim counts as typed.
            continue
        if text.startswith(PROMPT_PREFIXES):
            # The blank after the sign belongs to the prompt.
            start = 2 if text[1:2] in (" ", "\u00a0") else 1
            drawn = [(char, faint) for piece, faint in pieces for char in piece]
            text = text[:start] + "".join(char for char, faint in drawn[start:] if not faint)
        # `capture-pane -p` cuts spaces at the end; with -e a sequence can stand behind them.
        rows.append(text.rstrip(" "))
    return rows


# How Antigravity CLI 1.5.30 shows a message that waits: above the box, and with this hint below it.
QUEUED_ROW = re.compile(r"^▸ (.+) \(alt\+m to send immediately\)$")
QUEUED_HINT = "Press up to edit queued messages"


def queued_messages(rows):
    """The texts that the queue of Antigravity CLI shows whole. Any other screen, and a text that is cut, give nothing."""
    end = next((at for at in range(len(rows) - 1, -1, -1) if rows[at].strip()), None)
    if (end is None or end < 3 or not rows[end].strip().startswith(QUEUED_HINT) or not is_rule_line(rows[end - 1])
            or not rows[end - 2].startswith(PROMPT_PREFIXES) or not is_rule_line(rows[end - 3])):
        return []
    texts = []
    for row in reversed(rows[:end - 3]):
        found = QUEUED_ROW.match(row)
        if not found:
            break
        texts.append(found[1])
    return texts


def _line(value):
    return isinstance(value, str) and value.replace("\u00a0", " ").isprintable() and "\ufffd" not in value


def _lines(values):
    return isinstance(values, (list, tuple)) and bool(values) and all(map(_line, values))


def is_rule_line(line):
    return isinstance(line, str) and bool(RULE_ROW.match(line))


def _anchor_matches(actual, expected):
    if is_rule_line(expected):
        return is_rule_line(actual)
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
    """
    if (not isinstance(rows, (list, tuple)) or not rows
            or type(cursor_x) is not int or cursor_x < 0
            or type(cursor_y) is not int or cursor_y < 0):
        return "unknown"

    band_start = max(0, cursor_y - 3) if cursor_y < len(rows) else 0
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
    if cursor_y + 1 >= len(rows) or not is_rule_line(rows[cursor_y + 1]):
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


def classify(rows, cursor_x, cursor_y, profile, phase="idle", queues_while_busy=False):
    """Return ready, draft, dialog, busy, or unknown. Only ready permits input.

    Use plain, unjoined capture-pane lines and zero-based tmux coordinates.
    Horizontal rule anchors match regardless of pane width. A busy phase,
    spinner, or busy marker never permits terminal input.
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
    return "ready"
