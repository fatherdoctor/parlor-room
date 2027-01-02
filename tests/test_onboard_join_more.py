"""`ChosenWordTests` and `TakeBackRuleTests` of `test_onboard_join.py`, split so that each file stays under 600
working lines.

Every name is invented, and all files lie in the temporary folder of each test.
"""

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room.onboard import find, join, member_files, permission_rule
from test_onboard_join import OWN_VARIABLES


@unittest.skipUnless(os.name == "posix", "requires POSIX folders")
class ChosenWordTests(unittest.TestCase):
    """`join` links a chat on the word the person typed in the session of the chosen agent, and never on a file that
    only grew because another agent works."""

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="word-"))).resolve()
        self.home = root / "home"
        self.home.mkdir(mode=0o700)
        environ = {key: value for key, value in os.environ.items() if key not in OWN_VARIABLES}
        self.enterContext(patch.dict(os.environ, {**environ, "HOME": str(self.home)}, clear=True))
        self.gemini = self.home / ".gemini"
        self.gemini.mkdir(mode=0o700)

    def agent(self, pid, name):
        return find.Agent("gemini", pid, pid, str(self.home), name, None, find.NOT_NAMED, None, None, None, True)

    def test_the_word_links_the_chosen_chat_and_no_growing_log_of_another(self):
        old_phrase = "pebble-phrase"
        cases = [
            ("the phrase is in the chosen chat alone", True, False, "", "chosen.jsonl"),
            ("the phrase is in both chats", True, True, "", None),
            ("the phrase is in neither chat", False, False, "", None),
            ("an old phrase is entered from the other chat", False, False, old_phrase, None),
            ("the window closes at the prompt", False, False, None, None),
        ]
        for name, chosen_matches, other_matches, reply, expected in cases:
            with self.subTest(name):
                chosen_log = self.gemini / "chosen.jsonl"
                other_log = self.gemini / "other.jsonl"
                chosen_log.write_text(json.dumps({"content": "kite"}) + "\n")
                other_log.write_text(json.dumps({"content": old_phrase}) + "\n")
                chosen, other = self.agent(101, "Kite"), self.agent(102, "Moss")
                output = io.StringIO()

                def answer(_prompt):
                    if reply is None:
                        raise EOFError
                    phrase = output.getvalue().strip().split()[-1]
                    if chosen_matches:
                        with chosen_log.open("a", encoding="utf-8") as target:
                            target.write(json.dumps({"content": phrase}) + "\n")
                    with other_log.open("a", encoding="utf-8") as target:
                        target.write(json.dumps({"content": phrase if other_matches else "moss works"}) + "\n")
                    return reply

                with (patch.object(join, "at_terminal", return_value=True),
                      patch.object(join, "under_agent", return_value=False),
                      patch("builtins.input", answer), contextlib.redirect_stdout(output)):
                    if expected is None:
                        with self.assertRaises(join.Stop):
                            join.with_conversation(chosen, [chosen, other], [self.gemini])
                    else:
                        agent = join.with_conversation(chosen, [chosen, other], [self.gemini])
                        self.assertEqual(agent.conversation, str(self.gemini / expected))

    def test_a_new_chat_made_at_the_prompt_is_found_through_overlapping_roots(self):
        output = io.StringIO()
        sub = self.gemini / "brain"
        sub.mkdir()
        other_log = self.gemini / "other.jsonl"
        other_log.write_text(json.dumps({"content": "moss works"}) + "\n")
        chosen, other = self.agent(101, "Kite"), self.agent(102, "Moss")

        def answer(_prompt):
            with other_log.open("a", encoding="utf-8") as target:
                target.write(json.dumps({"content": "moss keeps working"}) + "\n")
            phrase = output.getvalue().strip().split()[-1]
            (sub / "chosen.jsonl").write_text(json.dumps({"content": phrase}) + "\n")
            return ""

        with (patch.object(join, "at_terminal", return_value=True),
              patch.object(join, "under_agent", return_value=False),
              patch("builtins.input", answer), contextlib.redirect_stdout(output)):
            agent = join.with_conversation(chosen, [chosen, other], [self.gemini, sub])
        self.assertEqual(agent.conversation, str(sub / "chosen.jsonl"))


@unittest.skipUnless(os.name == "posix", "requires POSIX folders")
class TakeBackRuleTests(unittest.TestCase):
    """What `leave` does with the settings file of the working folder."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="rule-"))).resolve()
        environ = {key: value for key, value in os.environ.items() if key not in OWN_VARIABLES}
        self.enterContext(patch.dict(os.environ, {**environ, "HOME": str(self.root)}, clear=True))

    def linked(self, identifier, work):
        """A linked agent of this working folder."""
        folder, link = member_files.agents_folder() / identifier, self.root / f"{identifier}.json"
        folder.mkdir(mode=0o700, parents=True)
        link.write_text("{}")
        member_files.put(folder / "agent.json", {"id": identifier, "program": "claude", "name": identifier,
                                                 "folder": str(work)})
        member_files.put(folder / "helper.json", {"id": identifier, "link": str(link)})
        return next(record for record in member_files.records() if record.id == identifier)

    def ruled(self, identifier):
        """An agent alone in its folder, with the rule that the helper added and noted there."""
        work = self.root / f"work-{identifier}"
        work.mkdir()
        record = self.linked(identifier, work)
        self.assertEqual(permission_rule.add(str(work), record.path("rule.json")), permission_rule.ADDED)
        return record, work / ".claude" / "settings.local.json"

    def take_back(self, record):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            join.take_back_rule(record)
        return out.getvalue()

    def test_a_file_that_is_damaged_or_behind_a_link_stays(self):
        def file_link(path):
            path.rename(path.with_name("real.json"))
            path.symlink_to("real.json")

        def folder_link(path):
            path.parent.rename(path.parent.with_name("real"))
            path.parent.symlink_to("real")

        cases = {"no-json": lambda path: path.write_text("{"), "a-list": lambda path: path.write_text("[]"),
                 "other-form": lambda path: path.write_text('{"permissions": {"allow": "all"}}'),
                 "file-link": file_link, "folder-link": folder_link}
        for name, change in cases.items():
            with self.subTest(name):
                record, path = self.ruled(name)
                change(path)
                before = path.read_bytes()
                self.assertIn(str(path), self.take_back(record))
                self.assertEqual(path.read_bytes(), before)
                self.assertEqual((path.is_symlink(), path.parent.is_symlink()), (name == "file-link", name == "folder-link"))
                # The note stays for a later run.
                self.assertTrue(record.path("rule.json").exists())

    def test_what_claude_code_writes_in_between_stays(self):
        real = permission_rule.read
        for name, writes, goes in (("once", 1, True), ("each-time", 100, False)):
            with self.subTest(name):
                record, path = self.ruled(name)
                entries = []

                def read(folder):
                    found = real(folder)
                    if len(entries) < writes:
                        entries.append(f"Bash(tool-{len(entries)}:*)")
                        path.write_text(json.dumps({"permissions": {"allow": [permission_rule.RULE, *entries]}}))
                    return found

                with patch.object(permission_rule, "read", read):
                    said = self.take_back(record)
                self.assertEqual(json.loads(path.read_text())["permissions"]["allow"],
                                 entries if goes else [permission_rule.RULE, *entries])
                self.assertEqual((str(path) in said, record.path("rule.json").exists()), (not goes, not goes))

    def test_the_rule_goes_with_the_last_agent_of_the_folder(self):
        rivet, path = self.ruled("rivet")
        moss = self.linked("moss", rivet.work)
        for record, rule_stays in ((rivet, True), (moss, False)):
            with self.subTest(record.id):
                record.link.unlink()  # `leave` takes the link away first.
                self.assertEqual(self.take_back(record), "")
                self.assertEqual(permission_rule.RULE in json.loads(path.read_text())["permissions"]["allow"], rule_stays)
                self.assertEqual((record.path("rule.json").exists(), moss.path("rule.json").exists()), (False, rule_stays))


if __name__ == "__main__":
    unittest.main()
