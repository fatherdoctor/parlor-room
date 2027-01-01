"""Add the approved project instructions and remove only what this agent added.

Both calls return a word per destination in catalog order. Use words.say("rules_" + word, path=path)
for a destination that needs attention.
"""

import os
import re
from pathlib import Path

from . import agent_rules, member_files, words
from . import permission_rule as files


def add(program, folder, note):
    """Apply the catalog after approval, keeping earlier entries on a repeat call."""
    return _apply(program, folder, Path(note), removing=False)


def remove(program, folder, note):
    """Take out the additions in the private note for this project."""
    return _apply(program, folder, Path(note), removing=True)


def _apply(program, folder, note, removing):
    if not isinstance(program, str) or program not in agent_rules.CATALOG:
        raise ValueError("Unknown program")
    folder = os.fspath(folder)
    targets = agent_rules.CATALOG[program]
    if not os.path.isabs(folder) or os.path.normpath(folder) != folder:
        return (files.FAILED,) * len(targets)
    results = []
    for path, text, under in targets:
        try:
            entries = member_files.read_private(note)
            if entries is None and os.path.lexists(note):
                raise files.Stays(files.FAILED)
            result = _target(folder, path, text, under, note, entries or {}, removing)
        except files.Stays as stays:
            result = str(stays)
        except (OSError, ValueError):
            result = files.FAILED
        results.append(result)
    return tuple(results)


def _target(folder, path, text, under, note, entries, removing):
    destination = os.path.join(folder, path)
    entry = entries.get(destination)
    if removing and entry is None:
        return "absent"
    *parts, name = Path(path).parts
    try:
        place = files.open_folder(folder, make=not removing, parts=parts)
    except FileNotFoundError:
        if not removing:
            raise
        _forget(note, entries, destination)
        return "absent"
    try:
        original, seen, mode = files.read_text(place, name)
        if not removing:
            updated, record = _add(original, seen is None, text, under)
            after = {**entries, destination: record}
            if files.replace_noted(place, name, updated, seen, mode, note, entries or None, after):
                return files.ADDED
            return files.FAILED
        if seen is not None:
            updated = _remove(original, entry, under)
            if not files.replace_text(place, name, updated, seen, mode):
                return files.FAILED
        _forget(note, entries, destination)
        return "removed" if seen is not None else "absent"
    finally:
        os.close(place)


def _forget(note, entries, destination):
    del entries[destination]
    if entries:
        member_files.put(note, entries)
    else:
        note.unlink()


def _add(original, created, text, under):
    record = {"created": created, "text": text}
    if under:
        updated, record["field"] = files.edit_rule("{}" if created else original, text)
        return updated, record
    if not text.startswith(words.INSTRUCTIONS_BEGIN):
        if not created:
            raise files.Stays("occupied")
        return text, record

    begin, end = words.INSTRUCTIONS_BEGIN, words.INSTRUCTIONS_END
    if begin in original or end in original:
        if (original.count(begin) == original.count(end) == 1
                and any(text.replace("\n", ending) in original for ending in ("\n", "\r\n", "\r"))):
            raise files.Stays(files.THERE)
        raise files.Stays("changed")
    match = re.search(r"\r\n?|\n", original)
    ending = match.group() if match else "\n"
    if original.lstrip("\ufeff") and not original.endswith(("\r", "\n")):
        original += ending
    record["text"] = text.replace("\n", ending)
    return original + record["text"], record


def _remove(original, entry, under):
    if not isinstance(entry, dict) or not isinstance(entry.get("text"), str) or not entry["text"]:
        raise files.Stays(files.FAILED)
    text = entry["text"]
    created = entry.get("created") is True
    if under:
        if text != agent_rules.SHOW_RULE:
            raise files.Stays("changed")
        updated, _ = files.edit_rule(original, text, remove=True, made=entry.get("field"))
        return None if created and updated == "{}" else updated
    if original.count(text) != 1:
        raise files.Stays("changed")
    updated = original.replace(text, "", 1)
    return None if created and not updated else updated
