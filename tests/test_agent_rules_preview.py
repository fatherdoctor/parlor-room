"""The preview of the project instructions: what each program gets, and where."""

import json
import os
import tempfile
import unittest
from pathlib import Path

from parlor_room.onboard import agent_rules


RULES, SETTINGS = ".claude/rules/parlor-room.md", ".claude/settings.local.json"
MAX_LINES = 10
# The ways in which a picture can reach the person, by a part of the instruction for each.
COMMAND, GENERATED, USUAL = "parlor-room show", "PNG", "usual way"
# The program, its destinations, and the ways that its instructions name. No destinations: the program is refused.
PROGRAMS = (
    ("claude", (RULES, SETTINGS), {COMMAND, USUAL}),
    ("codex", ("AGENTS.md",), {GENERATED}),
    ("agy", ("GEMINI.md",), {USUAL}),
    ("gemini", ("GEMINI.md",), {USUAL}),
    ("unknown", None, None),
    ("", None, None),
    (None, None, None),
)
PRIVATE = "Words that only the project knows"


class PreviewTests(unittest.TestCase):
    def setUp(self):
        place = tempfile.TemporaryDirectory(prefix="agent-rules-")
        self.addCleanup(place.cleanup)
        self.work = Path(os.path.realpath(place.name), "Juniper")
        self.work.mkdir()

    def write(self, name, text):
        path = self.work / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def files(self):
        return {path: path.read_bytes() for path in self.work.rglob("*") if path.is_file()}

    def test_each_program_gets_its_own_additions(self):
        for name in (RULES, "AGENTS.md", "GEMINI.md"):
            self.write(name, PRIVATE)
        self.write(SETTINGS, json.dumps({"permissions": {"allow": [PRIVATE]}}))
        before = self.files()
        for program, destinations, ways in PROGRAMS:
            with self.subTest(program=program):
                if destinations is None:
                    with self.assertRaises(ValueError):
                        agent_rules.preview(program, str(self.work))
                    continue
                found = agent_rules.preview(program, str(self.work))
                self.assertEqual([addition.path for addition in found.additions],
                                 [str(self.work / name) for name in destinations])
                for addition in found.additions:
                    self.assertIn(addition.path, found.text)
                    self.assertIn(addition.text, found.text)
                    self.assertLessEqual(len(addition.text.splitlines()), MAX_LINES)
                    self.assertNotIn(str(self.work), addition.text)
                instructions = "".join(addition.text for addition in found.additions if addition.under is None)
                self.assertEqual({way for way in (COMMAND, GENERATED, USUAL) if way in instructions}, ways)
                self.assertEqual([addition.text for addition in found.additions if addition.under],
                                 [agent_rules.SHOW_RULE] if program == "claude" else [])
                self.assertEqual(agent_rules.SHOW_RULE in found.text, program == "claude")
                self.assertNotIn(PRIVATE, repr(found))
        self.assertEqual(self.files(), before)

    def test_it_says_whether_the_allowance_exists(self):
        texts = set()
        for what, settings, expected in (
            ("no file", None, False),
            ("no list", "{}", False),
            ("another rule", json.dumps({"permissions": {"allow": ["Bash(ls:*)"]}}), False),
            ("the rule", json.dumps({"permissions": {"allow": ["Bash(ls:*)", agent_rules.SHOW_RULE]}}), True),
            ("a damaged file", "{", None),
            ("a list of another form", json.dumps({"permissions": {"allow": agent_rules.SHOW_RULE}}), None),
        ):
            with self.subTest(what):
                if settings is not None:
                    self.write(SETTINGS, settings)
                found = agent_rules.preview("claude", str(self.work))
                self.assertIs(found.additions[1].exists, expected)
                texts.add((expected, found.text))
        # Each of the three answers reads differently.
        self.assertEqual(len(texts), 3)
        self.assertEqual(len({text for _, text in texts}), 3)

    def test_a_folder_that_is_not_verified_is_refused(self):
        (self.work / "link").symlink_to(self.work)
        (self.work / "two\nlines").mkdir()
        self.write("file", "")
        for folder in (None, "", "Juniper", str(self.work / "gone"), str(self.work / "file"), str(self.work / "link"),
                       str(self.work / ".." / "Juniper"), str(self.work / "two\nlines")):
            with self.subTest(folder=folder), self.assertRaises(ValueError):
                agent_rules.preview("codex", folder)


if __name__ == "__main__":
    unittest.main()
