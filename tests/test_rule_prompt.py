"""The question of `join` about the project instructions, `leave`, and what `doctor` says of them.

The commands run as a person types them, over real files in a temporary home. Only the link itself is invented.
"""

import argparse
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room.onboard import agent_rules, doctor, find, join, member_files, person
from test_onboard_join import OWN_VARIABLES


@unittest.skipUnless(os.name == "posix", "requires POSIX folders")
class RulePromptTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="prompt-"))).resolve()
        environ = {key: value for key, value in os.environ.items() if key not in OWN_VARIABLES}
        self.enterContext(patch.dict(os.environ, {**environ, "HOME": str(self.root)}, clear=True))
        member_files.agents_folder().mkdir(mode=0o700, parents=True)
        # By ID an invented process, by which `doctor` finds the record of its agent. No two agents share one.
        self.processes = {}
        # No helper runs here, and no server answers `leave`.
        for name in ("end_helper", "end_running", "ask"):
            self.enterContext(patch.object(join, name, return_value=None))

    def new_folder(self, name, program="codex"):
        """A project with two agents of one program, Rivet and Moss."""
        self.work = self.root / name
        self.work.mkdir()
        self.agents = {}
        for agent in ("Rivet", "Moss"):
            identifier = f"{name}-{agent.lower()}"
            folder = member_files.agents_folder() / identifier
            folder.mkdir(mode=0o700)
            member_files.put(folder / "agent.json", {"id": identifier, "program": program, "name": f"{agent} {name}",
                                                     "folder": str(self.work)})
            self.processes[identifier] = {"pid": 20 + len(self.processes), "start_ticks": 200}
            self.agents[agent] = next(record for record in member_files.records() if record.id == identifier)

    def files(self):
        return {str(path): path.read_bytes() for path in self.work.rglob("*") if path.is_file()}

    def linked(self, record):
        """What the steps of `join` leave behind, as far as the instructions need it."""
        link = self.root / f"{record.id}.json"
        link.write_text("{}")
        member_files.put(record.path("helper.json"), {"id": record.id, "link": str(link), "page_decides": True})
        member_files.put(record.path("member.json"), {"owner_process": self.processes[record.id]})
        member_files.make_once(record.path("token"), "x" * 40 + "\n")
        return record

    def command(self, words, typed=(), *, terminal=True, under_agent=False, status=0):
        """Run `COMMAND AGENT [OPTION]`. `(exit code, number of questions)`; None in `typed` ends the input."""
        verb, name, *options = words.split()
        record = self.agents[name]
        parser = argparse.ArgumentParser()
        join.add_arguments(parser.add_subparsers(dest="command"))
        args = parser.parse_args([verb, record.id, *options])
        answers, asked = iter(typed), []

        def answer(question):
            asked.append(question)
            typed_now = next(answers)
            if typed_now is None:
                raise EOFError
            return typed_now

        agent = SimpleNamespace(program=record.program)
        with (patch.object(join, "Site"), patch.object(join, "choose_agent", return_value=(agent, [agent])),
              patch.object(join, "with_conversation", return_value=agent),
              patch.object(join, "Join", return_value=SimpleNamespace(run=lambda: self.linked(record))),
              patch.object(join, "report", return_value=status), patch.object(join, "at_terminal", return_value=terminal),
              patch.object(person, "is_terminal", return_value=terminal),
              patch.object(person, "agent_above", return_value=under_agent),
              patch.object(join, "agent_above", return_value=under_agent), patch("builtins.input", answer),
              contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO())):
            return join.run(args), len(asked)

    def doctor(self):
        """`(exit status, output)` of `doctor` for Rivet alone; the checks of the site and the link are left out."""
        record = self.agents["Rivet"]
        process = self.processes[record.id]
        agent = find.Agent(record.program, process["pid"], process["start_ticks"], record.work, "Rivet", None,
                           find.NOT_NAMED, None, None, None, True)
        with (patch.object(doctor, "site_lines", return_value=[]), patch.object(doctor, "unit_lines", return_value=[]),
              patch.object(doctor, "running_lines", return_value=[]), patch.object(doctor, "agent_lines", return_value=[]),
              contextlib.redirect_stdout(io.StringIO()) as output):
            status = doctor.run(SimpleNamespace(config=None, screen=None), links=object(), agents=lambda: [agent])
        return status, output.getvalue()

    def test_the_choice_and_the_way_back(self):
        again = "join Rivet --review-rules"
        cases = {
            # Each step: the command, what the person types, the number of questions, whether the lines are there after it.
            "yes": [("join Rivet", ["yes"], 1, True), ("join Rivet", [], 0, True), ("leave Rivet", [], 0, False),
                    ("join Rivet", ["no"], 1, False)],
            "no": [("join Rivet", ["no"], 1, False), ("join Rivet", [], 0, False), (again, ["yes"], 1, True),
                   (again, [""], 1, True), (again, ["yes"], 1, True), (again, ["no"], 1, False)],
            "nothing": [("join Rivet", [""], 1, False), ("join Rivet", [None], 1, False),
                        ("join Rivet", ["perhaps", "Y"], 2, True)],
            "both": [("join Rivet", ["yes"], 1, True), ("join Moss", ["yes"], 1, True), ("leave Rivet", [], 0, True),
                     ("leave Moss", [], 0, False)],
            "one": [("join Rivet", ["yes"], 1, True), ("join Moss", ["no"], 1, True), ("leave Rivet", [], 0, False)],
        }
        for case, steps in cases.items():
            self.new_folder(case)
            for number, (words, typed, questions, there) in enumerate(steps):
                with self.subTest(case, step=number, words=words):
                    self.assertEqual(self.command(words, typed), (0, questions))
                    self.assertEqual(bool(self.files()), there)

    def test_a_refused_note_is_offered_again(self):
        self.new_folder("retry")
        path = self.work / agent_rules.CATALOG["codex"][0][0]
        path.symlink_to(self.root / "missing")
        self.assertEqual(self.command("join Rivet", ["yes"]), (0, 1))
        self.assertTrue(path.is_symlink())
        self.assertIn(str(path), self.doctor()[1])
        path.unlink()
        self.assertEqual(self.command("join Rivet", ["yes"]), (0, 1))
        self.assertIn(agent_rules.CATALOG["codex"][0][1], path.read_text())
        self.assertNotIn(str(path), self.doctor()[1])
        self.assertEqual(self.command("join Rivet"), (0, 0))

    def test_without_a_person_or_a_link_nothing_changes(self):
        for case, options in (("automation", {"terminal": False}), ("shell", {"under_agent": True}),
                              ("failed", {"status": 1})):
            self.new_folder(case)
            for before in ("no answer", "yes"):
                if before == "yes":
                    self.assertEqual(self.command("join Rivet", ["yes"]), (0, 1))
                files = self.files()
                for words, code in (("join Rivet", options.get("status", 0)), ("join Rivet --review-rules", 1)):
                    with self.subTest(case, before=before, words=words):
                        self.assertEqual(self.command(words, **options), (code, 0))
                        self.assertEqual(self.files(), files)

    def test_a_join_that_broke_off_is_finished_by_the_next_one(self):
        self.new_folder("broken")
        real = member_files.put

        def put(path, value, *rest):
            if "answer" in value:
                raise OSError("It broke off.")
            real(path, value, *rest)

        with patch.object(member_files, "put", put):
            self.assertEqual(self.command("join Rivet", ["yes"]), (1, 1))
        files = self.files()
        self.assertEqual(self.command("join Rivet", ["yes"]), (0, 1))
        self.assertEqual(self.files(), files)
        self.assertEqual(self.command("leave Rivet"), (0, 0))
        self.assertEqual(self.files(), {})

    def test_doctor_names_each_file_without_its_lines(self):
        for program, catalog in agent_rules.CATALOG.items():
            self.new_folder(program, program)
            paths = [self.work / path for path, _, _ in catalog]
            self.assertEqual(self.command("join Rivet", ["yes"]), (0, 1))
            for path in (None, *paths):
                with self.subTest(program, gone=path):
                    if path is not None:
                        path.write_text(json.dumps({}))
                    files = self.files()
                    status, output = self.doctor()
                    self.assertEqual(status, 0)
                    gone = paths[:paths.index(path) + 1] if path else []
                    self.assertEqual([str(one) in output for one in paths], [one in gone for one in paths])
                    self.assertEqual(self.files(), files)
            # After a no, their absence is right.
            self.assertEqual(self.command("join Rivet --review-rules", ["no"]), (0, 1))
            self.assertFalse(any(str(path) in self.doctor()[1] for path in paths))


if __name__ == "__main__":
    unittest.main()
