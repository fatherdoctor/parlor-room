"""The project instructions that Parlor proposes for a linked agent, and their preview.

The terminal and the page both show what `preview` returns, so a person sees the same words in both. It only looks: it
writes no file, and nothing that a file of the project holds goes into its answer.

`add` writes what a preview showed, for the agent of a private record (`member_files.Record`), and `remove` takes back
what the receipt of that agent proves. Both give a `rule_files.Outcome`: a word and paths, never the text of a file.
`rule_files.py` says how a file of the person is kept whole. A write that broke off leaves a journal that `fault`
names for `doctor`, and that only `cleanup` ends.
"""

import os
from dataclasses import dataclass

from . import permission_rule, rule_files, words


# The version of `CATALOG`. Every change of a destination or of an added text raises it.
VERSION = 1
SHOW_RULE = permission_rule.SHOW_RULE
ALLOW = "permissions.allow"
PENDING = ("Parlor did not finish a change of the project instructions in {folder}. Nothing more is written there "
           "until the change is checked and cleaned up.")


def block(line):
    """The part of a shared file that is Parlor's own, with its marks."""
    return "\n".join((words.INSTRUCTIONS_BEGIN, words.SHARED_INSTRUCTION, line, words.INSTRUCTIONS_END)) + "\n"


# For each program its additions: (the path below the working folder, the exact text, the list in a settings file that
# takes the text as one entry, or None when the text goes into the file as it is).
GEMINI = (("GEMINI.md", block(words.GEMINI_INSTRUCTION), None),)
CATALOG = {
    "claude": ((os.path.join(".claude", "rules", "parlor-room.md"), "\n".join(words.CLAUDE_INSTRUCTIONS) + "\n", None),
               (os.path.join(permission_rule.FOLDER, permission_rule.NAME), SHOW_RULE, ALLOW)),
    "codex": (("AGENTS.md", block(words.CODEX_INSTRUCTION), None),),
    "agy": GEMINI,
    "gemini": GEMINI,
}


@dataclass(frozen=True)
class Addition:
    path: str  # the full destination
    text: str  # exactly what is added, with the marks
    under: str | None  # the list in the settings that takes the text as an entry; None: the text goes into the file
    exists: bool | None  # whether that list has the entry; None: not known, or the text is no entry


@dataclass(frozen=True)
class Preview:
    version: int
    program: str
    question: str
    text: str  # everything that the person reads with the question, as plain text
    answers: tuple[str, str]  # yes, no
    additions: tuple[Addition, ...]
    seen: tuple  # the folder and its files at this moment, as `look` names them


def rule_exists(folder):
    """Whether `SHOW_RULE` stands in the settings of this folder. None: they cannot be read, or have another form."""
    try:
        place = permission_rule.open_folder(folder, make=False)
        try:
            return SHOW_RULE in (permission_rule.allow_list(permission_rule.read(place)[0]) or [])
        finally:
            os.close(place)
    except FileNotFoundError:
        return False
    except (OSError, permission_rule.Stays):
        return None


def check_folder(folder):
    """Refuse a folder that is not the real path of a folder, as `/proc` gives it for a process. A character that
    does not print could make the person read another destination."""
    if (not isinstance(folder, str) or not folder.isprintable() or not os.path.isabs(folder)
            or os.path.realpath(folder) != folder or not os.path.isdir(folder)):
        raise ValueError("The working folder is not known")


def shown(addition):
    """The part of the plain text about one addition."""
    if addition.under is None:
        return f"{addition.path}:\n{addition.text}"
    state = {True: "rules_there", False: "rules_missing", None: "rules_unchecked"}[addition.exists]
    return "\n".join((words.say("rules_under", path=addition.path, under=addition.under), addition.text,
                      words.say(state), words.say("rules_allowance"), ""))


def look(program, folder):
    """Which folder this is, and which file stands at each destination: numbers only, so that `add` can refuse an answer
    about another folder at the same path, or about files that changed since."""
    try:
        info = os.stat(folder)
    except OSError:
        raise ValueError("The working folder is not known") from None
    found = [(info.st_dev, info.st_ino)]
    for path, _, _ in CATALOG[program]:
        try:
            found.append(rule_files.identity(os.lstat(os.path.join(folder, path))))
        except OSError:
            found.append(None)
    return tuple(found)


def preview(program, folder):
    """What Parlor would add for this program in `folder`, the working folder that the caller verified for the agent.
    ValueError: an unknown program, or no such folder."""
    if not isinstance(program, str) or program not in CATALOG:
        raise ValueError(f"The program is one of: {', '.join(CATALOG)}")
    check_folder(folder)
    additions = tuple(Addition(os.path.join(folder, path), text, under, rule_exists(folder) if under else None)
                      for path, text, under in CATALOG[program])
    return Preview(VERSION, program, words.say("rules_question"),
                   "\n".join((*map(shown, additions), words.say("rules_notice"))),
                   (words.say("rules_yes"), words.say("rules_no")), additions, look(program, folder))


def plans(record):
    """`(path below the working folder, how it is written)` for each addition of the agent's program, from the
    catalog alone. None: the record names no program of the catalog."""
    program = getattr(record, "program", None)
    if not isinstance(program, str) or program not in CATALOG:
        return None
    found = []
    for path, text, under in CATALOG[program]:
        if under:
            how = permission_rule.Show()
        elif text.startswith(words.INSTRUCTIONS_BEGIN):
            how = rule_files.Block(text, words.INSTRUCTIONS_BEGIN, words.INSTRUCTIONS_END)
        else:
            how = rule_files.Whole(text)
        found.append((path, how))
    return found


def unknown():
    return rule_files.Outcome(rule_files.UNSAFE, reason="the record names no program that Parlor has instructions for")


def add(record, shown):
    """Write the additions that the preview `shown` showed to the person who said yes. A preview of another version,
    program or state of the folder is refused with `stale`: the person answers a new one."""
    found = plans(record)
    if found is None:
        return unknown()

    def fresh(info):
        try:
            return (isinstance(shown, Preview) and shown.seen[0] == (info.st_dev, info.st_ino)
                    and shown == preview(record.program, record.work))
        except ValueError:
            return False

    return rule_files.add(record, VERSION, found, fresh)


def remove(record):
    """Take back the additions that the receipt of this agent proves, and nothing that the person wrote."""
    found = plans(record)
    return unknown() if found is None else rule_files.remove(record, found)


def cleanup(record):
    """End a change that broke off, when the person asks for it: what is proven unchanged goes, the rest is named."""
    found = plans(record)
    return unknown() if found is None else rule_files.cleanup(record, found)


def fault(record):
    """For `doctor`: the sentence when a change of this agent broke off and is not checked yet, else None."""
    return PENDING.format(folder=record.work) if rule_files.pending(record) else None
