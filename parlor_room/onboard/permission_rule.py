"""The permission rule that lets a Claude Code session run `parlor-room member` with no dialog
(docs/designs/first-install.md, section 4 and try T3).

The helper calls `add` before the first allowed wake of its agent. The rule goes into `permissions.allow` of
`.claude/settings.local.json` in the working folder of the agent. The project instructions use these helpers
for SHOW_RULE too.

- The file is read and replaced through the open folder `.claude`. Neither that folder nor the file may be a link.
- The new file takes the place of the old one in one rename, and only while the old one is still the file that was
  read: Claude Code writes this file too.
- A file that is no JSON object, or whose `permissions` or `allow` have another form, stays as it is. `fault` gives the
  sentence for it without a change, and `doctor` prints it for an agent that may be woken.
- A rule that this file added is noted in the agent's folder as `{"file", "rule"}` (`rule.json`), so that `leave` takes
  back that rule and no other. A rule that was there is the person's own, and gets no note.
"""

import contextlib
import json
import os
import secrets
import stat

from .member_files import put, read_private


RULE = "Bash(parlor-room member:*)"
SHOW_RULE = "Bash(parlor-room show:*)"
FOLDER, NAME = ".claude", "settings.local.json"
MAX_SETTINGS = 1024 * 1024
TRIES = 3

# The words of `add`.
ADDED, THERE, DAMAGED, LINK, FAILED = "added", "there", "damaged", "link", "failed"
SENTENCES = {
    DAMAGED: "The rule for the member command cannot be added: {path} is no JSON object with a list "
             "permissions.allow, so it stays as it is. Repair the file, or add the rule yourself: {rule}",
    LINK: "The rule for the member command cannot be added: {path} or its folder is a link, and a link is not "
          "followed. Add the rule yourself: {rule}",
    FAILED: "The rule for the member command cannot be added: {path} cannot be read or written. "
            "Add the rule yourself: {rule}",
}


class Stays(Exception):
    """The file stays as it is. The text is the word of `add`."""


def settings_path(work):
    return os.path.join(work, FOLDER, NAME)


def sentence(word, work):
    """The sentence of a word of `add`, or None for a word that names no fault."""
    text = SENTENCES.get(word)
    return None if text is None else text.format(path=settings_path(work), rule=RULE)


def open_folder(work, make, parts=(FOLDER,)):
    """Open the project and each directory below it without following a link."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    above = os.open(os.sep, flags)
    try:
        project = os.path.abspath(work).split(os.sep)
        for index, name in enumerate([*project, *parts]):
            if not name:
                continue
            if make and index >= len(project):
                with contextlib.suppress(FileExistsError):
                    os.mkdir(name, dir_fd=above)
            try:
                child = os.open(name, flags, dir_fd=above)
            except OSError:
                if is_link(name, above):
                    raise Stays(LINK) from None
                raise
            os.close(above)
            above = child
        return above
    except BaseException:
        os.close(above)
        raise


def is_link(name, folder):
    try:
        return stat.S_ISLNK(os.stat(name, dir_fd=folder, follow_symlinks=False).st_mode)
    except OSError:
        return False


def read_text(folder, name):
    """`(text, identity, mode)` of a regular file, or `("", None, None)` when there is none."""
    try:
        descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    except FileNotFoundError:
        return "", None, None
    except OSError:
        if is_link(name, folder):
            raise Stays(LINK) from None
        raise
    with os.fdopen(descriptor, "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_SETTINGS:
            raise Stays(DAMAGED)
        raw = source.read(MAX_SETTINGS)
    if len(raw) != info.st_size:
        raise Stays(DAMAGED)
    try:
        return raw.decode("utf-8"), identity(info), stat.S_IMODE(info.st_mode)
    except UnicodeError:
        raise Stays(DAMAGED) from None


def read(folder, name=NAME):
    text, seen, mode = read_text(folder, name)
    try:
        return json.loads(text) if seen else {}, seen, mode
    except (ValueError, RecursionError):
        raise Stays(DAMAGED) from None


def identity(info):
    return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size


def allow_list(settings):
    """The list `permissions.allow` of the settings, or None when there is none yet. Any other form is `Stays`."""
    if not isinstance(settings, dict):
        raise Stays(DAMAGED)
    permissions = settings.get("permissions", {})
    if not isinstance(permissions, dict):
        raise Stays(DAMAGED)
    allowed = permissions.get("allow")
    if "allow" in permissions and not isinstance(allowed, list):
        raise Stays(DAMAGED)
    return allowed


def present(folder, name=NAME):
    try:
        return identity(os.stat(name, dir_fd=folder, follow_symlinks=False))
    except FileNotFoundError:
        return None


def replace(folder, settings, seen, mode):
    return replace_text(folder, NAME, json.dumps(settings, indent=2, ensure_ascii=False) + "\n", seen, mode)


def replace_text(folder, name, text, seen, mode):
    """Put the new text in the place of the file that was read, in one rename. False when another file stands there
    by now: then nothing was changed."""
    if text is None:
        if present(folder, name) != seen:
            return False
        os.unlink(name, dir_fd=folder)
        os.fsync(folder)
        return True
    temporary = f".{name}.{secrets.token_hex(6)}"
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o666, dir_fd=folder)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as target:
            target.write(text)
            target.flush()
            if mode is not None:
                os.fchmod(target.fileno(), mode)
            os.fsync(target.fileno())
        if present(folder, name) != seen:
            return False
        os.replace(temporary, name, src_dir_fd=folder, dst_dir_fd=folder)
        os.fsync(folder)
        return True
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary, dir_fd=folder)


def _field(text, start, field):
    """Position of a field's value in a validated JSON object. Skip nested values whole."""
    decode = json.JSONDecoder().raw_decode
    pos = start + 1
    while True:
        name, end = decode(text, _next(text, pos))
        pos = _next(text, text.index(":", end) + 1)
        if name == field:
            return pos
        _, end = decode(text, pos)
        pos = _next(text, end) + 1


def _next(text, pos):
    while text[pos].isspace():
        pos += 1
    return pos


def _unique(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise Stays(DAMAGED)
    return fields


def edit_rule(text, rule, *, remove=False, made=None):
    """Return the edited JSON and the field added, if any. Keep other values and whitespace byte for byte."""
    if rule not in (RULE, SHOW_RULE):
        raise ValueError("Unknown permission rule")
    try:
        settings = json.loads(text, object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        raise Stays(DAMAGED) from None
    allowed = allow_list(settings) or []
    if not remove and rule in allowed:
        raise Stays(THERE)
    if remove and allowed.count(rule) != 1:
        raise Stays("changed")

    # Insert just inside the existing container. On removal prune only fields we made and still own in full.
    pos = _next(text, 0)
    permissions = settings.get("permissions", {})
    if "permissions" not in settings or (made == "permissions" and permissions == {"allow": [rule]}):
        field, container = "permissions", settings
        item = '"permissions": ' + json.dumps({"allow": [rule]})
    else:
        pos = _field(text, pos, "permissions")
        if "allow" not in permissions or (made in ("permissions", "allow") and allowed == [rule]):
            field, container = "allow", permissions
            item = '"allow": ' + json.dumps([rule])
        else:
            pos = _field(text, pos, "allow")
            field, container = None, allowed
            item = json.dumps(rule)
    if not remove:
        _, end = json.JSONDecoder().raw_decode(text, pos)
        pos = len(text[:end - 1].rstrip())
        return text[:pos] + ("," if container else "") + item + text[pos:], field
    pos += 1

    # A settings editor may have moved the entry. Locate it within this container only.
    decode = json.JSONDecoder().raw_decode
    previous = None
    for _ in container:
        start = _next(text, pos)
        value, end = decode(text, start)
        if field:
            _, end = decode(text, _next(text, text.index(":", end) + 1))
        if value == (field or rule):
            if previous is not None:
                start = previous
            elif len(container) > 1:
                end = _next(text, end) + 1
            return text[:start] + text[end:], field
        previous = _next(text, end)
        pos = previous + 1
    raise Stays("changed")


def add(work, note):
    """Add `RULE` for the agent that works in the folder `work`, and note it in the file `note` of the agent's folder.

    The word: `added`; `there` when the rule stands in the file already, by whose hand ever; else `damaged`, `link` or
    `failed`, and then the file is as it was.
    """
    try:
        return _add(work, note)
    except Stays as stays:
        return str(stays)
    except (OSError, ValueError, TypeError):
        return FAILED


def _add(work, note):
    if not isinstance(work, str) or not os.path.isabs(work):
        return FAILED
    folder = open_folder(work, make=True)
    try:
        for _ in range(TRIES):
            text, seen, mode = read_text(folder, NAME)
            updated, _ = edit_rule(text if seen else "{}", RULE)
            entry = {"file": settings_path(work), "rule": RULE}
            if replace_noted(folder, NAME, updated, seen, mode, note, read_private(note), entry):
                return ADDED
        return FAILED
    finally:
        os.close(folder)


def replace_noted(folder, name, text, seen, mode, note, before, after):
    """Save ownership first so a repeat add after a stop recognizes our own addition."""
    if len(text.encode("utf-8")) > MAX_SETTINGS:
        raise Stays(DAMAGED)
    put(note, after)
    try:
        if replace_text(folder, name, text, seen, mode):
            return True
    except BaseException:
        restore(note, before)
        raise
    restore(note, before)
    return False


def restore(note, before):
    """The rule was not written, so the note says again what it said before."""
    with contextlib.suppress(OSError):
        if before is None:
            os.unlink(note)
        else:
            put(note, before)


def is_behind_link(work):
    """Whether the rule stands in the file behind a link: the person can add it there, as the sentence says."""
    try:
        place, name = os.path.split(os.path.realpath(settings_path(work)))
        folder = os.open(place, os.O_RDONLY | os.O_DIRECTORY)
        try:
            return RULE in (allow_list(read(folder, name)[0]) or [])
        finally:
            os.close(folder)
    except (OSError, Stays):
        return False


def fault(work):
    """For `doctor`: the sentence when the rule is missing and cannot be added, else None. It changes nothing."""
    try:
        folder = open_folder(work, make=False)
        try:
            allow_list(read(folder)[0])
        finally:
            os.close(folder)
    except FileNotFoundError:
        return None  # No folder yet: the helper makes it.
    except Stays as stays:
        return None if str(stays) == LINK and is_behind_link(work) else sentence(str(stays), work)
    except (OSError, TypeError, ValueError):
        return sentence(FAILED, work)
    return None
