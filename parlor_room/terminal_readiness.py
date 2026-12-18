"""Classify a single tmux capture against a locally reviewed composer."""


def _line(value):
    return isinstance(value, str) and value.replace("\u00a0", " ").isprintable() and "\ufffd" not in value


def _lines(values):
    return isinstance(values, (list, tuple)) and bool(values) and all(map(_line, values))


def classify(rows, cursor_x, cursor_y, profile, phase, queues_while_busy):
    """Return ready, draft, dialog, busy, or unknown. Only ready permits input.

    Use plain, unjoined capture-pane lines and zero-based tmux coordinates.
    The two anchor blocks are in screen order, directly above and below the
    cursor. The inclusive band offsets are relative to the cursor row.
    The caller verifies the native phase and queue capability independently.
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

    if (list(rows[top:cursor_y]) != list(above)
            or list(rows[cursor_y + 1:bottom + 1]) != list(below)):
        return "unknown"
    if rows[cursor_y] not in empty or cursor_x != column:
        return "draft"
    if phase == "busy" and not queues_while_busy:
        return "busy"
    return "ready"
