"""The project instructions of a linked agent are written into its folder and taken back: what the person has stays.

Every name is invented, and all files lie in the temporary folder of each test.
"""

import contextlib
import dataclasses
import errno
import json
import os
import shutil
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room.onboard import agent_rules, member_files, permission_rule, rule_files, words
from parlor_room.onboard.rule_files import (ADDED, BUSY, CONFLICT, DAMAGED, FAILED, NOTHING, REMOVED, STALE, THERE,
                                            UNFINISHED, UNSAFE, WAITS)


OWN_VARIABLES = ("XDG_CONFIG_HOME", "PARLOR_ROOM_HOME")
AGENTS, GEMINI = "AGENTS.md", "GEMINI.md"
RULES, SETTINGS = ".claude/rules/parlor-room.md", ".claude/settings.local.json"
SHOW = agent_rules.SHOW_RULE
BOM = b"\xef\xbb\xbf"
BEGIN, END = (mark.encode() + b"\n" for mark in (words.INSTRUCTIONS_BEGIN, words.INSTRUCTIONS_END))
BLOCK = agent_rules.CATALOG["codex"][0][1].encode()
CLAUDE_TEXT = agent_rules.CATALOG["claude"][0][1].encode()
OTHERS = {"env": {"A": "1"}, "permissions": {"deny": ["Bash(rm:*)"], "ask": ["Bash(git push:*)"],
                                             "allow": ["Bash(ls:*)"]}, "sandbox": {"enabled": True}, "model": "kite"}


def as_json(value):
    return json.dumps(value).encode()


def around(data):
    """What a person writes before and after the text of a file."""
    return b"Before\r\n" + data + b"After"


# What the folder holds, the additions that follow, and what the person changes before they are taken back.
ROUND_TRIPS = (
    ("a new file", "codex", {}, ADDED, None),
    ("an empty file", "codex", {AGENTS: b""}, ADDED, None),
    ("lines that end with LF", "codex", {AGENTS: b"One\n\n  Two \t\n"}, ADDED, None),
    ("lines that end with CRLF", "codex", {AGENTS: b"One\r\nTwo\r\n"}, ADDED, None),
    ("a BOM", "codex", {AGENTS: BOM + b"One\n"}, ADDED, None),
    ("a BOM alone", "codex", {AGENTS: BOM}, ADDED, None),
    ("a file of Gemini", "gemini", {GEMINI: b"One\n"}, ADDED, None),
    ("a last line with no end", "codex", {AGENTS: b"One\nTwo"}, UNFINISHED, None),
    ("changes around the block", "codex", {AGENTS: b"One\n"}, ADDED, around),
    ("changes in a file that Parlor made", "codex", {}, ADDED, around),
    ("a begin mark alone", "codex", {AGENTS: b"One\n" + BEGIN}, CONFLICT, None),
    ("an end mark alone", "codex", {AGENTS: END}, CONFLICT, None),
    ("the block with no receipt", "codex", {AGENTS: b"One\n" + BLOCK}, CONFLICT, None),
    ("the block twice", "codex", {AGENTS: BLOCK + BLOCK}, CONFLICT, None),
    ("a block in a block", "codex", {AGENTS: BEGIN + BLOCK + END}, CONFLICT, None),
    ("a block with another text", "codex", {AGENTS: BLOCK.replace(b"Parlor", b"parlor")}, CONFLICT, None),
    ("a mark with other spaces", "codex", {AGENTS: b"One\n" + BLOCK.replace(b"begin -->", b"begin-->")}, CONFLICT, None),
    ("marks in capitals", "codex", {AGENTS: BEGIN.upper() + b"One\n" + END.upper()}, CONFLICT, None),
    ("a mark that lost its end", "codex", {AGENTS: BEGIN.replace(b" -->", b"") + b"One\n"}, CONFLICT, None),
    ("a mark that lost its start", "codex", {AGENTS: b"One\n" + END.replace(b"<!-- ", b"")}, CONFLICT, None),
    ("the name of the program in a text", "codex", {AGENTS: b"Run parlor-room show.\n"}, ADDED, None),
    ("bytes that are no UTF-8", "codex", {AGENTS: b"\xff\xfe\n"}, DAMAGED, None),
    ("a file that is no text", "codex", {AGENTS: b"One\0Two\n"}, DAMAGED, None),
    ("more than 1 MiB", "codex", {AGENTS: b"x" * rule_files.MAX_BYTES + b"\n"}, DAMAGED, None),
    ("more than 1 MiB with the block", "codex", {AGENTS: b"x" * (rule_files.MAX_BYTES - 1) + b"\n"}, DAMAGED, None),
    ("no Claude folder", "claude", {}, ADDED, None),
    ("settings with other values", "claude", {SETTINGS: as_json(OTHERS)}, ADDED, None),
    ("empty settings", "claude", {SETTINGS: b"{}"}, ADDED, None),
    ("the permission is there", "claude", {SETTINGS: as_json({"permissions": {"allow": [SHOW, "Bash(ls:*)"]}})},
     ADDED, None),
    ("the same Claude file of the person", "claude", {RULES: CLAUDE_TEXT, SETTINGS: b"{}"}, CONFLICT, None),
    ("settings that are no JSON", "claude", {SETTINGS: b"{"}, DAMAGED, None),
    ("settings that are a list", "claude", {SETTINGS: b"[]"}, DAMAGED, None),
    ("a field that stands twice", "claude", {SETTINGS: b'{"model": "kite", "model": "moss"}'}, DAMAGED, None),
    ("an allow that is no list", "claude", {SETTINGS: as_json({"permissions": {"allow": SHOW}})}, DAMAGED, None),
    ("an allow with a number", "claude", {SETTINGS: as_json({"permissions": {"allow": [1]}})}, DAMAGED, None),
    ("settings that are no UTF-8", "claude", {SETTINGS: b'{"model": "\xff"}'}, DAMAGED, None),
    ("a number without end", "claude", {SETTINGS: b'{"size": 1e999}'}, DAMAGED, None),
    ("a number that would lose digits", "claude", {SETTINGS: b'{"size": 0.12345678901234567890123}'}, DAMAGED, None),
    ("half of a pair of characters", "claude", {SETTINGS: b'{"model": "\\ud800", "size": 1.50}'}, ADDED, None),
)


def state(work):
    """Everything below a folder: a file with its bytes and its mode."""
    found = {}
    for path in sorted(work.rglob("*")):
        name = str(path.relative_to(work))
        if path.is_symlink():
            found[name] = ("link", os.readlink(path))
        elif path.is_file():
            found[name] = (path.read_bytes(), stat.S_IMODE(path.stat().st_mode))
        else:
            found[name] = "other"
    return found


def content(found):
    """A state without the modes, and the settings as their JSON value: Parlor writes them in its own form."""
    return {name: value if value == "other" else json.loads(value[0]) if name == SETTINGS else value[0]
            for name, value in found.items()}


def modes(found):
    return {name: value[1] for name, value in found.items() if value != "other"}


@unittest.skipUnless(os.name == "posix", "requires POSIX folders")
class RuleFileTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="rule-files-"))).resolve()
        home = self.root / "home"
        home.mkdir(mode=0o700)
        environ = {key: value for key, value in os.environ.items() if key not in OWN_VARIABLES}
        self.enterContext(patch.dict(os.environ, {**environ, "HOME": str(home)}, clear=True))
        self.count = 0

    def project(self, files=()):
        """A working folder with these files. No other account may write to it, whatever the mask of the test is."""
        self.count += 1
        work = self.root / f"project-{self.count}"
        work.mkdir()
        for relative, data in dict(files).items():
            path = work / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            path.chmod(0o640)
        for folder in (work, *(path for path in work.rglob("*") if path.is_dir())):
            folder.chmod(0o755)
        return work

    def agent(self, program, files=(), name="rivet", work=None):
        """The private record of a linked agent. Without `work` it gets a project of its own."""
        work = str(self.project(files)) if work is None else work
        identifier = f"{name}-{self.count}"
        folder, link = member_files.agents_folder() / identifier, self.root / "links" / f"{identifier}.json"
        folder.mkdir(mode=0o700, parents=True)
        link.parent.mkdir(exist_ok=True)
        link.write_text("{}")
        member_files.put(folder / "agent.json", {"id": identifier, "program": program, "name": name, "folder": work})
        member_files.put(folder / "helper.json", {"id": identifier, "link": str(link)})
        return next(record for record in member_files.records() if record.id == identifier)

    def can_exchange(self):
        folder = self.root / "exchange"
        folder.mkdir(exist_ok=True)
        for name in ("one", "two"):
            (folder / name).write_text(name)
        descriptor = os.open(folder, os.O_RDONLY)
        try:
            return rule_files.exchange(descriptor, "one", "two")
        finally:
            os.close(descriptor)

    def add(self, record):
        """The person says yes to the preview of this moment. A folder that has none gets the one of another folder."""
        try:
            shown = agent_rules.preview(record.program, record.work)
        except ValueError:
            shown = agent_rules.preview(record.program, str(self.project()))
        return agent_rules.add(record, shown)

    def test_what_is_added_goes_again_and_everything_else_stays(self):
        for name, program, files, word, edit in ROUND_TRIPS:
            with self.subTest(name):
                record = self.agent(program, files)
                work = Path(record.work)
                before = state(work)
                found = self.add(record)
                self.assertEqual(found.word, word)
                if word != ADDED:
                    # Neither destination changed, and nothing waits.
                    self.assertEqual((state(work), found.changed, agent_rules.fault(record)), (before, (), None))
                    self.assertEqual((agent_rules.remove(record).word, state(work)), (NOTHING, before))
                    continue

                after = state(work)
                for relative, text, under in agent_rules.CATALOG[program]:
                    old = before.get(relative, (None, None))[0]
                    data, mode = after[relative]
                    if under:
                        wanted = json.loads(old or b"{}")
                        allowed = wanted.setdefault("permissions", {}).setdefault("allow", [])
                        if text not in allowed:
                            allowed.append(text)
                        written = json.loads(data)
                        self.assertEqual((written, list(written)), (wanted, list(wanted)))
                    else:
                        # Every old byte, then the addition with the line ends of the file, and nothing between.
                        addition = text.replace("\n", "\r\n") if (old or b"").endswith(b"\r\n") else text
                        self.assertEqual(data, (old or b"") + addition.encode())
                    if old is not None:
                        self.assertEqual(mode, before[relative][1])
                self.assertEqual(set(found.changed), {str(work / relative) for relative, value in after.items()
                                                      if value != before.get(relative) and value != "other"})
                self.assertEqual((self.add(record).word, state(work)), (THERE, after))

                target = agent_rules.CATALOG[program][0][0]
                wanted = content(before)
                if edit:
                    (work / target).write_bytes(edit((work / target).read_bytes()))
                    wanted[target] = edit(before.get(target, (b"",))[0])
                gone = agent_rules.remove(record)
                final = state(work)
                self.assertEqual((gone.word, gone.unresolved, content(final)), (REMOVED, (), wanted))
                self.assertEqual({relative: mode for relative, mode in modes(final).items() if relative in before},
                                 modes(before))
                self.assertEqual((agent_rules.remove(record).word, agent_rules.fault(record)), (NOTHING, None))

    def test_an_unsafe_place_is_refused_and_nothing_changes(self):
        elsewhere = self.project({"file": b"Moss\n"})

        def linked(work, stack):
            link = self.root / f"link-{work.name}"
            link.symlink_to(work)
            return str(link)

        def open_rules(work, stack):
            (work / ".claude" / "rules").mkdir(parents=True)
            (work / ".claude" / "rules").chmod(0o777)

        def second_name(work, stack):
            (work / AGENTS).write_bytes(b"One\n")
            os.link(work / AGENTS, work / "other.md")

        def remote(work, stack):
            info, table = work.stat(), self.root / "mounts"
            table.write_text(f"1 1 {os.major(info.st_dev)}:{os.minor(info.st_dev)} / /mnt rw - nfs4 kite:/x rw\n")
            stack.enter_context(patch.object(rule_files, "MOUNTS", str(table)))

        rows = (
            ("the home folder", "codex", lambda work, stack: str(Path.home())),
            ("the root folder", "codex", lambda work, stack: "/"),
            ("a path that is not whole", "codex", lambda work, stack: work.name),
            ("a path with a step back", "codex", lambda work, stack: str(work / ".." / work.name)),
            ("a link to the folder", "codex", linked),
            ("a folder that every account may write", "codex", lambda work, stack: work.chmod(0o777)),
            ("a folder that its group may write", "codex", lambda work, stack: work.chmod(0o775)),
            ("a Claude folder that is a link", "claude", lambda work, stack: (work / ".claude").symlink_to(elsewhere)),
            ("a rules folder that others may write", "claude", open_rules),
            ("a destination that is a link", "codex",
             lambda work, stack: (work / AGENTS).symlink_to(elsewhere / "file")),
            ("a destination with a second name", "codex", second_name),
            ("a destination that is a pipe", "codex", lambda work, stack: os.mkfifo(work / AGENTS)),
            ("a disk of another computer", "codex", remote),
        )
        for name, program, change in rows:
            with self.subTest(name), contextlib.ExitStack() as stack:
                work = self.project()
                record = self.agent(program, work=change(work, stack) or str(work))

                def watched():
                    return [state(folder) for folder in (work, elsewhere, Path.home())]

                before = watched()
                found = self.add(record)
                self.assertEqual((found.word, found.changed, watched(), agent_rules.fault(record)),
                                 (UNSAFE, (), before, None))

    def test_a_preview_of_another_state_is_refused(self):
        def permitted(record, shown):
            Path(record.work, SETTINGS).write_bytes(as_json({"permissions": {"allow": [SHOW]}}))
            return shown

        def edited(record, shown):
            Path(record.work, SETTINGS).write_bytes(b'{"model": "moss"}')
            return shown

        def edited_with_the_old_time(record, shown):
            path = Path(record.work, SETTINGS)
            info = path.stat()
            path.write_bytes(b"[]")
            os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
            return shown

        def replaced(record, shown):
            old = Path(record.work).with_name(f"old-{record.id}")
            os.rename(record.work, old)
            shutil.copytree(old, record.work)
            return shown

        for name, change in (
            ("the person added the permission since", permitted),
            ("the person changed the settings since", edited),
            ("a change that kept the size and the time", edited_with_the_old_time),
            ("another folder with the same files", replaced),
            ("another program", lambda record, shown: agent_rules.preview("codex", record.work)),
            ("another version", lambda record, shown: dataclasses.replace(shown, version=shown.version + 1)),
            ("no preview", lambda record, shown: None),
        ):
            with self.subTest(name):
                record = self.agent("claude", {SETTINGS: b"{}"})
                shown = change(record, agent_rules.preview("claude", record.work))
                before = state(Path(record.work))
                found = agent_rules.add(record, shown)
                self.assertEqual((found.word, state(Path(record.work)), agent_rules.fault(record)),
                                 (STALE, before, None))

        with self.subTest("a change right after the last look"):
            record = self.agent("claude", {SETTINGS: b"{}"})
            real, path = agent_rules.preview, Path(record.work, SETTINGS)
            shown = real("claude", record.work)

            def meddle(*arguments):
                found = real(*arguments)
                path.write_bytes(b'{"model": "moss"}')
                return found

            with patch.object(agent_rules, "preview", meddle):
                self.assertEqual(agent_rules.add(record, shown).word, STALE)
            self.assertEqual(content(state(Path(record.work))), {".claude": "other", SETTINGS: {"model": "moss"}})

        with self.subTest("a record from before, with another folder"):
            record = self.agent("codex", {AGENTS: b"One\n"})
            old = dataclasses.replace(record, work=str(self.project({AGENTS: b"One\n"})))
            self.assertEqual((self.add(old).word, Path(old.work, AGENTS).read_bytes()), (UNSAFE, b"One\n"))

    def test_a_file_that_a_program_still_writes_stays_its_file(self):
        record = self.agent("codex", {AGENTS: b"One\n"})
        path = Path(record.work, AGENTS)
        with path.open("r+b", buffering=0) as writer:
            folder = os.open(record.work, os.O_RDONLY)
            try:
                seen = rule_files.has_writer(folder, AGENTS)
            finally:
                os.close(folder)
            if not seen or not self.can_exchange():
                self.skipTest("this system does not tell who writes, or cannot exchange two names")
            found = self.add(record)
            writer.write(b"Two\n")
        self.assertEqual((found.word, agent_rules.fault(record)), (STALE, None))
        self.assertEqual(content(state(Path(record.work))), {AGENTS: b"Two\n"})

    def test_a_system_that_cannot_exchange_two_names_changes_no_file_of_the_person(self):
        record = self.agent("claude", {SETTINGS: as_json(OTHERS)})
        before = state(Path(record.work))
        with patch.object(rule_files, "exchange", return_value=False):
            found = self.add(record)
        self.assertEqual((found.word, state(Path(record.work)), agent_rules.fault(record)), (UNSAFE, before, None))

    def test_the_member_rule_keeps_what_another_hand_writes_in_that_moment(self):
        if not self.can_exchange():
            self.skipTest("this system cannot exchange two names")
        work = self.project({SETTINGS: b"{}"})
        real, calls = rule_files.exchange, []

        def meddle(*arguments):
            calls.append(arguments)
            if len(calls) == 1:
                (work / SETTINGS).write_bytes(b'{"model": "moss"}')
            return real(*arguments)

        with patch.object(rule_files, "exchange", meddle):
            self.assertEqual(permission_rule.add(str(work), self.root / "rule.json"), permission_rule.ADDED)
        self.assertEqual(content(state(work)), {".claude": "other", SETTINGS: {
            "model": "moss", "permissions": {"allow": [permission_rule.RULE]}}})

    def test_a_file_that_another_hand_replaces_during_the_write_stays(self):
        for name, program, relative, function, when in (
            ("before it is read again", "claude", SETTINGS, "read_target", 2),
            ("right before the rename", "codex", AGENTS, "read_target", 3),
            ("after the last check", "codex", AGENTS, "exchange", 1),
            ("after the last check of the second file", "claude", SETTINGS, "exchange", 1),
        ):
            with self.subTest(name):
                if function == "exchange" and not self.can_exchange():
                    self.skipTest("this system cannot exchange two names")
                record = self.agent(program, {relative: b"{}\n"})
                path = Path(record.work, relative)
                before, foreign = state(Path(record.work)), b'{"model": "moss"}\n'
                real, calls = getattr(rule_files, function), []

                def meddle(folder, *names):
                    calls.append(names[-1])
                    if names[-1] == path.name and calls.count(path.name) == when:
                        path.with_name("new").write_bytes(foreign)
                        path.with_name("new").chmod(0o640)
                        os.replace(path.with_name("new"), path)
                    return real(folder, *names)

                with patch.object(rule_files, function, meddle):
                    found = self.add(record)
                # The first destination is as it was again, and the second has what the other hand wrote.
                self.assertEqual((found.word, found.changed, found.unresolved, agent_rules.fault(record)),
                                 (STALE, (), (str(path),), None))
                self.assertEqual(state(Path(record.work)), {**before, relative: (foreign, 0o640)})

    def test_a_second_write_that_fails_takes_the_first_one_back(self):
        record = self.agent("claude", {SETTINGS: as_json(OTHERS)})
        before = state(Path(record.work))
        real, calls = rule_files.put_target, []

        def fail(*arguments):
            calls.append(arguments)
            if len(calls) == 2:
                raise OSError(errno.EIO, "the disk does not answer")
            return real(*arguments)

        with patch.object(rule_files, "put_target", fail):
            found = self.add(record)
        self.assertEqual((found.word, found.changed, state(Path(record.work)), agent_rules.fault(record)),
                         (FAILED, (), before, None))

    def test_a_folder_that_is_replaced_during_the_change_gets_nothing(self):
        for name, program, files in (
            ("before the second write", "claude", {SETTINGS: as_json(OTHERS)}),
            ("before the commit", "codex", {AGENTS: b"One\n"}),
        ):
            with self.subTest(name):
                record = self.agent(program, files)
                work = Path(record.work)
                old, copy, before = work.with_name(f"old-{record.id}"), work.with_name(f"copy-{record.id}"), state(work)
                shutil.copytree(work, copy)
                real = rule_files.put_target

                def meddle(*arguments):
                    real(*arguments)
                    if not old.exists():
                        os.rename(work, old)
                        os.rename(copy, work)

                with patch.object(rule_files, "put_target", meddle):
                    found = self.add(record)
                self.assertEqual((found.word, found.changed, state(old), state(work), agent_rules.fault(record)),
                                 (STALE, (), before, before, None))

    def test_a_file_that_the_person_made_is_never_deleted(self):
        """The person's file has the very text that Parlor writes, and only the private note can tell them apart."""
        for name, broken, unresolved in (
            ("instead of the file of Parlor", None, True),
            ("after a stop before the write", (rule_files, "put_target"), False),
            ("after a stop before the file got its name", (os, "link"), True),
        ):
            with self.subTest(name):
                record = self.agent("claude", {SETTINGS: as_json(OTHERS)})
                work = Path(record.work)
                before = content(state(work))
                if broken is None:
                    self.assertEqual(self.add(record).word, ADDED)
                    (work / RULES).unlink()
                else:
                    with patch.object(*broken, side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                        self.add(record)
                    self.assertEqual(content(state(work)), before)
                    self.assertIsNotNone(agent_rules.fault(record))
                (work / RULES).parent.mkdir(exist_ok=True)
                (work / RULES).parent.chmod(0o755)  # Whatever the mask of the test is.
                (work / RULES).write_bytes(CLAUDE_TEXT)
                found = (agent_rules.cleanup if broken else agent_rules.remove)(record)
                self.assertEqual((found.unresolved, agent_rules.fault(record)),
                                 ((str(work / RULES),) if unresolved else (), None))
                self.assertEqual(content(state(work)), {**before, ".claude/rules": "other", RULES: CLAUDE_TEXT})

    def test_a_stop_between_the_two_names_of_a_file_is_cleaned_up(self):
        for program, files in (("codex", {}), ("codex", {AGENTS: b"One\n"}), ("claude", {})):
            with self.subTest(program=program, files=files):
                record = self.agent(program, files)
                before = state(Path(record.work))
                with patch.object(rule_files, "sweep", side_effect=KeyboardInterrupt), \
                        self.assertRaises(KeyboardInterrupt):
                    self.add(record)
                self.assertNotEqual(state(Path(record.work)), before)
                found = agent_rules.cleanup(record)
                self.assertEqual((found.unresolved, state(Path(record.work)), agent_rules.fault(record)),
                                 ((), before, None))

    def test_what_was_added_can_go_later_too(self):
        with self.subTest("settings that were damaged for a while"):
            record = self.agent("claude", {SETTINGS: as_json(OTHERS)})
            work = Path(record.work)
            before = content(state(work))
            self.add(record)
            written = (work / SETTINGS).read_bytes()
            (work / SETTINGS).write_bytes(b"{")
            found = agent_rules.remove(record)
            self.assertEqual((found.unresolved, (work / SETTINGS).read_bytes()), ((str(work / SETTINGS),), b"{"))
            (work / SETTINGS).write_bytes(written)
            self.assertEqual((agent_rules.remove(record).word, content(state(work))), (REMOVED, before))

        with self.subTest("a block of an older version"):
            record = self.agent("codex", {AGENTS: b"One\n"})
            older = {"codex": ((AGENTS, agent_rules.block("An older line."), None),)}
            with patch.dict(agent_rules.CATALOG, older):
                self.assertEqual(self.add(record).word, ADDED)
            written = state(Path(record.work))
            # It is not made new without a word, and it still goes.
            self.assertEqual((self.add(record).word, state(Path(record.work))), (CONFLICT, written))
            self.assertEqual(agent_rules.remove(record).word, REMOVED)
            self.assertEqual(Path(record.work, AGENTS).read_bytes(), b"One\n")

        with self.subTest("the member rule came after the instructions"):
            record = self.agent("claude", {SETTINGS: as_json(OTHERS)})
            self.add(record)
            self.assertEqual(permission_rule.add(record.work, record.path("rule.json")), permission_rule.ADDED)
            self.assertEqual(agent_rules.remove(record).unresolved, ())
            self.assertEqual(json.loads(Path(record.work, SETTINGS).read_text())["permissions"]["allow"],
                             ["Bash(ls:*)", permission_rule.RULE])

    def test_an_addition_that_another_hand_changed_is_named_and_stays(self):
        for name, program, relative, data in (
            ("the person wrote the permission again", "claude", SETTINGS,
             as_json({"model": "moss", "permissions": {"allow": [SHOW]}})),
            ("the permission twice", "claude", SETTINGS, as_json({"permissions": {"allow": [SHOW, SHOW]}})),
            ("a changed mark", "codex", AGENTS, BLOCK.replace(b"begin -->", b"begin-->")),
            ("both marks changed", "codex", AGENTS, BLOCK.replace(b"<!-- ", b"<!--")),
            ("another text in the block", "codex", AGENTS, BLOCK.replace(b"Parlor", b"parlor")),
        ):
            with self.subTest(name):
                record = self.agent(program, {relative: b"{}\n"})
                path = Path(record.work, relative)
                self.assertEqual(self.add(record).word, ADDED)
                path.write_bytes(data)
                found = agent_rules.remove(record)
                self.assertEqual((found.unresolved, path.read_bytes()), ((str(path),), data))

    def test_a_removal_that_broke_off_waits_for_a_cleanup(self):
        for stop in ("put_target", "sweep", "drop_target", "forget"):
            with self.subTest(stop):
                record = self.agent("claude", {SETTINGS: as_json(OTHERS)})
                work = Path(record.work)
                before = content(state(work))
                self.assertEqual(self.add(record).word, ADDED)
                with patch.object(rule_files, stop, side_effect=KeyboardInterrupt), \
                        self.assertRaises(KeyboardInterrupt):
                    agent_rules.remove(record)
                self.assertIsNotNone(agent_rules.fault(record))
                self.assertEqual([act(record).word for act in (self.add, agent_rules.remove)], [WAITS, WAITS])
                found = agent_rules.cleanup(record)
                self.assertEqual((found.unresolved, content(state(work)), agent_rules.fault(record)), ((), before, None))

        with self.subTest("the person wrote the block again since"):
            record = self.agent("codex", {AGENTS: b"One\n"})
            path = Path(record.work, AGENTS)
            self.assertEqual(self.add(record).word, ADDED)
            with patch.object(rule_files, "forget", side_effect=KeyboardInterrupt), \
                    self.assertRaises(KeyboardInterrupt):
                agent_rules.remove(record)
            path.write_bytes(b"Two\n" + BLOCK)
            found = agent_rules.cleanup(record)
            self.assertEqual((found.unresolved, path.read_bytes(), agent_rules.fault(record)),
                             ((str(path),), b"Two\n" + BLOCK, None))

    def test_a_write_that_broke_off_at_its_end_waits_for_a_cleanup(self):
        for name, edited in (("nothing changed since", False), ("the person wrote into one file", True)):
            with self.subTest(name):
                record = self.agent("claude", {SETTINGS: as_json(OTHERS)})
                work = Path(record.work)
                before = content(state(work))
                with patch.object(rule_files, "commit", side_effect=KeyboardInterrupt), \
                        self.assertRaises(KeyboardInterrupt):
                    self.add(record)
                written = state(work)
                self.assertEqual(set(written) - set(before), {".claude/rules", RULES})
                self.assertIn(record.work, agent_rules.fault(record))
                # The note alone is no receipt: nothing more is added, and nothing is taken away on its word.
                for act in (self.add, agent_rules.remove):
                    self.assertEqual((act(record).word, state(work)), (WAITS, written))

                wanted, unresolved = before, ()
                if edited:
                    mine = written[RULES][0] + b"Mine\n"
                    (work / RULES).write_bytes(mine)
                    wanted, unresolved = {**before, ".claude/rules": "other", RULES: mine}, (str(work / RULES),)
                found = agent_rules.cleanup(record)
                self.assertEqual((found.word, found.unresolved, content(state(work)), agent_rules.fault(record)),
                                 (REMOVED, unresolved, wanted, None))
                # A file that the person changed is the person's own from now on.
                self.assertEqual(self.add(record).word, CONFLICT if edited else ADDED)

    def test_the_block_goes_with_the_last_agent_of_the_folder(self):
        rivet = self.agent("codex", {AGENTS: b"One\n"})
        moss = self.agent("codex", name="moss", work=rivet.work)
        path = Path(rivet.work, AGENTS)
        self.assertEqual([self.add(record).word for record in (rivet, moss)], [ADDED, THERE])
        for record, stays in ((rivet, True), (moss, False)):
            with self.subTest(record.name):
                found = agent_rules.remove(record)
                self.assertEqual((found.unresolved, path.read_bytes()), ((), b"One\n" + BLOCK if stays else b"One\n"))

    def test_one_command_at_a_time_writes_in_a_folder_also_the_member_rule(self):
        import fcntl
        record = self.agent("claude")
        work, note = Path(record.work), record.path("rule.json")
        holder = os.open(work, os.O_RDONLY)
        try:
            fcntl.flock(holder, fcntl.LOCK_EX)
            with patch.object(rule_files, "LOCK_SECONDS", 0):
                found = (self.add(record).word, permission_rule.add(record.work, note))
            self.assertEqual((found, state(work), note.exists()), ((BUSY, permission_rule.FAILED), {}, False))
        finally:
            os.close(holder)

        # The rule for the member command keeps its own note, and stays when the instructions go.
        self.assertEqual(permission_rule.add(record.work, note), permission_rule.ADDED)
        (work / ".claude").chmod(0o755)  # Whatever the mask of the test is.
        self.assertEqual(self.add(record).word, ADDED)
        self.assertEqual(json.loads((work / SETTINGS).read_text()),
                         {"permissions": {"allow": [permission_rule.RULE, SHOW]}})
        self.assertEqual(agent_rules.remove(record).word, REMOVED)
        self.assertEqual((content(state(work)), json.loads(note.read_text())["rule"]),
                         ({".claude": "other", SETTINGS: {"permissions": {"allow": [permission_rule.RULE]}}},
                          permission_rule.RULE))


if __name__ == "__main__":
    unittest.main()
