"""The project instructions that Parlor proposes for a linked agent, and their preview.

The terminal and the page both show what `preview` returns, so a person sees the same words in both. It only looks: it
writes no file, and nothing that a file of the project holds goes into its answer.
"""

import os
from dataclasses import dataclass

from . import permission_rule, words


# The version of `CATALOG`. Every change of a destination or of an added text raises it.
VERSION = 1
SHOW_RULE = "Bash(parlor-room show:*)"
ALLOW = "permissions.allow"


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
                   (words.say("rules_yes"), words.say("rules_no")), additions)
