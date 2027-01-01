"""The project instructions that Parlor proposes for a linked agent, and their preview.

The terminal and the page both show what `preview` returns, so a person sees the same words in both. It only looks: it
writes no file, and nothing that a file of the project holds goes into its answer.

`add` writes what a preview showed, for the agent of a private record (`member_files.Record`), and `remove` takes back
what the receipt of that agent proves. Both give a `rule_files.Outcome`: a word and paths, never the text of a file.
`rule_files.py` says how a file of the person is kept whole. A write that broke off leaves a journal that `fault`
names for `doctor`, and that only `cleanup` ends.
"""

import hashlib
import os
import re
import stat
from dataclasses import dataclass

from . import permission_rule, rule_files, words


# The version of `CATALOG`. Every change of a destination or of an added text raises it.
VERSION = 1
SHOW_RULE = permission_rule.SHOW_RULE
ALLOW = "permissions.allow"
BOM = b"\xef\xbb\xbf"
# A mark of Parlor in any form that a hand can give it: other spaces, other letters, one of its ends gone. Each of the
# two right marks is found once. The gaps are bounded, so a long file takes no long time.
ANY_MARK = re.compile(rb"<!--[\W_]{0,8}parlor[\W_]{0,3}room|parlor[\W_]{0,3}room[\W_]{0,8}(?:begin|end)[\W_]{0,8}-->",
                      re.IGNORECASE)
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


def glance(path):
    """What names this file and its content at this moment, or None when there is none. The digest is there because two
    writes right after each other can leave the same times."""
    try:
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode):
            return rule_files.identity(info)
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as source:
            raw = source.read(rule_files.MAX_BYTES + 1)
            return *rule_files.identity(os.fstat(source.fileno())), hashlib.sha256(raw).hexdigest()
    except OSError:
        return None


def look(program, folder):
    """Which folder this is, and which file stands at each destination: numbers and digests only, so that `add` can
    refuse an answer about another folder at the same path, or about files that changed since."""
    try:
        info = os.stat(folder)
    except OSError:
        raise ValueError("The working folder is not known") from None
    return ((info.st_dev, info.st_ino), *(glance(os.path.join(folder, path)) for path, _, _ in CATALOG[program]))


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


def starts_line(raw, start):
    return raw[:start] in (b"", BOM) or raw[start - 1:start] == b"\n"


class Block:
    """A part between two marks at the end of a file that the person shares with other programs, as a destination of
    `rule_files`."""

    kind = "block"

    def __init__(self, text, begin, end):
        self.forms = [text.replace("\n", newline).encode("utf-8") for newline in ("\n", "\r\n")]
        self.marks = [begin.encode("utf-8"), end.encode("utf-8")]

    def marked(self, raw):
        """Whether the two marks stand in the file, each once and as Parlor writes it. None: no mark at all. False: in
        part, more than once, or changed by another hand."""
        number = len(ANY_MARK.findall(raw))
        return None if number == 0 else number == 2 and [raw.count(mark) for mark in self.marks] == [1, 1]

    def place(self, raw):
        """The bytes of the one whole block, or None when no mark stands in the file."""
        marked = self.marked(raw)
        if marked is None:
            return None
        for form in self.forms:
            start = raw.find(form)
            if marked and start >= 0 and starts_line(raw, start):
                return form
        raise rule_files.Stop(rule_files.CONFLICT,
                              "the marks of Parlor stand there in part, changed, more than once or with another text")

    def add(self, raw, proof):
        if raw is None:
            return self.forms[0], self.forms[0], {}
        try:
            is_text = "\0" not in raw.decode("utf-8")
        except ValueError:
            is_text = False
        if not is_text:
            raise rule_files.Stop(rule_files.DAMAGED, "the destination is no text in UTF-8")
        found = self.place(raw)
        if found is not None:
            if rule_files.proved(proof, found):
                return None
            raise rule_files.Stop(rule_files.CONFLICT, "the block stands there, and no receipt says that Parlor wrote it")
        body = raw[len(BOM):] if raw.startswith(BOM) else raw
        if body and not body.endswith(b"\n"):
            raise rule_files.Stop(rule_files.UNFINISHED,
                                  "the last line has no end: finish that line, and Parlor adds its block after it")
        form = self.forms[body.endswith(b"\r\n")]
        return raw + form, form, {}

    def take(self, raw, target, made):
        """It goes by the receipt and not by the text of today, so a block of an older version can go too."""
        marked = self.marked(raw)
        if marked is None:
            return None
        start = raw.find(self.marks[0])
        part = raw[start:start + target["length"]]
        if not marked or not starts_line(raw, start) or rule_files.measure(part) != rule_files.owned(target):
            raise rule_files.Stop(rule_files.CONFLICT, "the block is not the one that Parlor wrote")
        return raw[:start] + raw[start + len(part):]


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
            how = Block(text, words.INSTRUCTIONS_BEGIN, words.INSTRUCTIONS_END)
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
