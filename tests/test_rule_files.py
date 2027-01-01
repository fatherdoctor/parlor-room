"""Project files before installation, after two adds, and on departure."""

import json
import os
import tempfile
import unittest
from pathlib import Path

from parlor_room.onboard import agent_rules, rule_files


AGENTS, GEMINI = "AGENTS.md", "GEMINI.md"
CLAUDE, SETTINGS = ".claude/rules/parlor-room.md", ".claude/settings.local.json"
CODEX = agent_rules.CATALOG["codex"][0][1].encode()
OTHER = agent_rules.CATALOG["gemini"][0][1].encode()
INSTRUCTIONS = agent_rules.CATALOG["claude"][0][1].encode()
SHOW = json.dumps(agent_rules.SHOW_RULE).encode()
ALLOW = b'{"permissions": {"allow": [' + SHOW + b']}}'
BOM = b"\xef\xbb\xbf"


class RuleFilesTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.note = self.root / "instructions.json"
        self.work = self.root / "Moss"
        self.work.mkdir()

    def check_files(self, expected):
        self.assertEqual({str(path.relative_to(self.work)): path.read_bytes()
                          for path in self.work.rglob("*") if path.is_file()}, expected)

    def test_round_trip(self):
        changed = CODEX.replace(b"PNG", b"another format")
        other = b'{"permissions":{"allow":["Bash(ls:*)"]}, "size": 1.00}\r\n'
        deny = b'{\n  "permissions": {"deny": [] },\n  "size": 1.00\n}\n'
        with_show = deny.replace(b"[]", b'[],"allow": [' + SHOW + b']')
        for case, program, before, after in (
            ("missing", "codex", {}, {AGENTS: CODEX}),
            ("empty", "gemini", {GEMINI: b""}, {GEMINI: OTHER}),
            ("text", "agy", {GEMINI: b"Moss\n"}, {GEMINI: b"Moss\n" + OTHER}),
            ("CRLF", "codex", {AGENTS: b"Kite\r\n"}, {AGENTS: b"Kite\r\n" + CODEX.replace(b"\n", b"\r\n")}),
            ("unfinished", "codex", {AGENTS: b"Kite"}, {AGENTS: b"Kite\n" + CODEX}),
            ("BOM", "codex", {AGENTS: BOM + b"Moss\n"}, {AGENTS: BOM + b"Moss\n" + CODEX}),
            ("already", "codex", {AGENTS: CODEX}, {AGENTS: CODEX}),
            ("changed", "codex", {AGENTS: changed}, {AGENTS: changed}),
            ("new files", "claude", {}, {CLAUDE: INSTRUCTIONS, SETTINGS: ALLOW}),
            ("own file", "claude", {CLAUDE: b"Kite"}, {CLAUDE: b"Kite", SETTINGS: ALLOW}),
            ("own allowance", "claude", {SETTINGS: ALLOW}, {CLAUDE: INSTRUCTIONS, SETTINGS: ALLOW}),
            ("new list", "claude", {SETTINGS: deny}, {CLAUDE: INSTRUCTIONS, SETTINGS: with_show}),
            ("other settings", "claude", {SETTINGS: other},
             {CLAUDE: INSTRUCTIONS, SETTINGS: other.replace(b"]", b"," + SHOW + b"]")}),
        ):
            with self.subTest(case=case):
                self.work = self.root / case
                self.work.mkdir()
                self.note = self.root / (case + ".json")
                for name, content in before.items():
                    path = self.work / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(content)
                    path.chmod(0o640)
                for _ in range(2):
                    result = rule_files.add(program, self.work, self.note)
                    self.assertEqual(len(result), len(after))
                    self.check_files(after)
                for _ in range(2):
                    rule_files.remove(program, self.work, self.note)
                    self.check_files({AGENTS: b"Kite\n"} if case == "unfinished" else before)
                for name in before:
                    path = self.work / name
                    self.assertEqual(path.stat().st_mode & 0o777, 0o640)

    def test_edits_after_add(self):
        path = self.work / AGENTS
        rule_files.add("codex", self.work, self.note)
        for content in (CODEX + CODEX, CODEX.replace(b"PNG", b"another format")):
            path.write_bytes(content)
            rule_files.remove("codex", self.work, self.note)
            self.assertEqual(path.read_bytes(), content)
        elsewhere = self.root / "Kite"
        elsewhere.write_bytes(CODEX)
        path.unlink()
        path.symlink_to(elsewhere)
        rule_files.remove("codex", self.work, self.note)
        self.assertTrue(path.is_symlink())
        self.assertEqual(elsewhere.read_bytes(), CODEX)
        path.unlink()
        path.write_bytes(b"Moss\n" + CODEX + b"Kite")
        rule_files.remove("codex", self.work, self.note)
        self.assertEqual(path.read_bytes(), b"Moss\nKite")

    def test_other_allowances_stay(self):
        rule_files.add("claude", self.work, self.note)
        path = self.work / SETTINGS
        path.write_text(json.dumps({"permissions": {"allow": ["Bash(ls:*)", agent_rules.SHOW_RULE]}}))
        rule_files.remove("claude", self.work, self.note)
        self.assertEqual(json.loads(path.read_text()), {"permissions": {"allow": ["Bash(ls:*)"]}})

    def test_links_and_unsafe_files(self):
        path = self.work / AGENTS
        elsewhere = self.root / "Kite"
        elsewhere.write_bytes(b"Moss")
        path.symlink_to(elsewhere)
        rule_files.add("codex", self.work, self.note)
        self.assertTrue(path.is_symlink())
        self.assertEqual(elsewhere.read_bytes(), b"Moss")
        path.unlink()
        (self.work / ".claude").symlink_to(self.root)
        rule_files.add("claude", self.work, self.note)
        self.assertFalse((self.root / "rules").exists())
        self.assertFalse((self.root / "settings.local.json").exists())
        for content in (b"\xff", b"x" * (1024 * 1024 + 1)):
            path.write_bytes(content)
            rule_files.add("codex", self.work, self.note)
            self.assertEqual(path.read_bytes(), content)
        path.unlink()
        os.mkfifo(path)
        rule_files.add("codex", self.work, self.note)
        self.assertTrue(path.is_fifo())
