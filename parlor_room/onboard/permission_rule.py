"""The one permission rule that lets a Claude Code session run `parlor-room member` with no dialog
(docs/designs/first-install.md, section 4 and try T3).

The helper calls `add` before the first allowed wake of its agent. The rule goes into `permissions.allow` of
`.claude/settings.local.json` in the working folder of the agent. The rule is the constant `RULE`: no caller names
another one, and nothing else of the file changes. Every other key stays, in its order.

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


def open_folder(work, make):
    """The open folder `.claude` of the working folder. It is never a link."""
    flags = os.O_RDONLY | os.O_DIRECTORY
    above = os.open(work, flags)
    try:
        if make:
            with contextlib.suppress(FileExistsError):
                os.mkdir(FOLDER, dir_fd=above)
        try:
            return os.open(FOLDER, flags | os.O_NOFOLLOW, dir_fd=above)
        except OSError:
            if is_link(FOLDER, above):
                raise Stays(LINK) from None
            raise
    finally:
        os.close(above)


def is_link(name, folder):
    try:
        return stat.S_ISLNK(os.stat(name, dir_fd=folder, follow_symlinks=False).st_mode)
    except OSError:
        return False


def read(folder, name=NAME):
    """`(settings, identity, mode)` of the file in the open folder; `({}, None, None)` when there is none."""
    try:
        descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    except FileNotFoundError:
        return {}, None, None
    except OSError:
        if is_link(name, folder):
            raise Stays(LINK) from None
        raise
    with os.fdopen(descriptor, "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise Stays(DAMAGED)
        raw = source.read(MAX_SETTINGS + 1)
    if len(raw) > MAX_SETTINGS:
        raise Stays(DAMAGED)
    try:
        settings = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        raise Stays(DAMAGED) from None
    return settings, identity(info), stat.S_IMODE(info.st_mode)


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
    if allowed is not None and not isinstance(allowed, list):
        raise Stays(DAMAGED)
    return allowed


def present(folder):
    try:
        return identity(os.stat(NAME, dir_fd=folder, follow_symlinks=False))
    except FileNotFoundError:
        return None


def replace(folder, settings, seen, mode):
    """Put the new text in the place of the file that was read, in one rename. False when another file stands there
    by now: then nothing was changed."""
    temporary = f".{NAME}.{secrets.token_hex(6)}"
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o666, dir_fd=folder)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as target:
            if mode is not None:
                os.fchmod(target.fileno(), mode)
            target.write(json.dumps(settings, indent=2, ensure_ascii=False) + "\n")
            target.flush()
            os.fsync(target.fileno())
        if present(folder) != seen:
            return False
        os.replace(temporary, NAME, src_dir_fd=folder, dst_dir_fd=folder)
        os.fsync(folder)
        return True
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary, dir_fd=folder)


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
            settings, seen, mode = read(folder)
            allowed = allow_list(settings)
            if allowed is not None and RULE in allowed:
                return THERE
            if allowed is None:
                allowed = settings.setdefault("permissions", {})["allow"] = []
            allowed.append(RULE)
            # The note first: a rule with no note would stay for good.
            before = read_private(note)
            put(note, {"file": settings_path(work), "rule": RULE})
            try:
                done = replace(folder, settings, seen, mode)
            except BaseException:
                restore(note, before)
                raise
            if done:
                return ADDED
            restore(note, before)
        return FAILED
    finally:
        os.close(folder)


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
