"""The member command with rooms: a file that several agents share, the room of each command, and what else waits.

The socket is the stand-in of tests/test_room_cli.py. Every name is invented.
"""

import copy
import json
import shlex
import unittest

from parlor_room.room import cli
from test_room_cli import FIXTURE, TRIGGER, MemberCase


class SharedFileTests(MemberCase):
    def setUp(self):
        super().setUp()
        self.shared = self.write("shared.json", json.dumps(
            {key: value for key, value in self.fields.items() if key not in ("id", "room")}))

    def test_read_names_a_room_only_when_somebody_does(self):
        self.assertEqual(self.command("read", file=self.shared)[0], 0)
        self.assertNotIn("room", self.request())
        self.command("read", "--room", "r-1a2b3c4d", file=self.shared)
        self.assertEqual(self.request()["room"], "r-1a2b3c4d")
        self.command("read")
        self.assertEqual(self.request()["room"], "desk")
        self.command("read", "--room", "r-1a2b3c4d")
        self.assertEqual(self.request()["room"], "r-1a2b3c4d", "the option comes before the file")

    def test_every_other_verb_says_the_rooms_when_there_are_several(self):
        self.server.answer = {"ok": False, "code": 409, "error": "room_needed", "retry_after": None, "rooms": [
            {"id": "r-1a2b3c4d", "label": "Garden"}, {"id": "front desk", "label": "Front\ndesk"}]}
        # An image without a room needs a folder that is named.
        for argv in (("ack", 3), ("post", TRIGGER), ("working", TRIGGER), ("decline", TRIGGER),
                     ("image", 3, "--dir", self.folder / "pictures"), ("note",)):
            with self.subTest(verb=argv[0]):
                self.assertEqual(self.command(*argv, file=self.shared, stdin="Hello."), (
                    2, "", "parlor-room: You are in 2 rooms. Name one: --room r-1a2b3c4d for \"Garden\","
                           " --room 'front desk' for \"Front desk\"\n"))
                self.assertNotIn("room", self.request())
        self.server.answer = {"seq": 9, "msg_id": "aa" * 16}
        self.assertEqual(self.command("post", TRIGGER, "--room", "r-1a2b3c4d", file=self.shared, stdin="Hello.")[0], 0)
        self.assertEqual(self.request()["room"], "r-1a2b3c4d")

    def test_a_runner_refuses_a_file_without_an_agent_and_a_room(self):
        # The runner asks without `shared`.
        with self.assertRaisesRegex(ValueError, "missing keys: 'id', 'room'"):
            cli.load_member(str(self.shared))
        self.assertEqual((cli.load_member(str(self.shared), shared=True).id, cli.load_member(str(self.member_file)).room),
                         (None, "desk"))
        for key in ("id", "room"):
            bad = self.write("bad.json", json.dumps({**json.loads(self.shared.read_text()), key: ""}))
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, f"as {key}"):
                cli.load_member(str(bad), shared=True)


class PrintTests(MemberCase):
    def read(self, **changes):
        self.server.answer = {**copy.deepcopy(FIXTURE), **changes}
        status, out, error = self.command("read")
        self.assertEqual((status, error), (0, ""))
        return out

    def test_every_command_names_the_room_of_the_answer(self):
        room = {**FIXTURE["room"], "id": "r-1a2b3c4d"}
        for more in (True, False):
            out = self.read(room=room, more=more)
            commands = [part for part in out.split('"') if part.startswith("parlor-room member ")]
            self.assertGreaterEqual(len(commands), 4)
            for command in commands:
                self.assertTrue(command.endswith(" --room r-1a2b3c4d"), command)

    def test_an_id_with_spaces_is_one_word_of_the_shell(self):
        out = self.read(room={**FIXTURE["room"], "id": "front desk; rm x"})
        command = next(part for part in out.split('"') if part.startswith("parlor-room member post"))
        self.assertEqual(shlex.split(command)[-2:], ["--room", "front desk; rm x"])

    def test_the_other_rooms_that_wait_come_last(self):
        waiting = [{"id": "r-00000002", "label": "Garden", "count": 1}, {"id": "r-00000003", "label": 'A "b"\n[9]', "count": 2}]
        self.assertEqual(self.read(waiting=waiting).splitlines()[-2:], [
            'An ask also waits in "Garden" (1): run "parlor-room member read --room r-00000002".',
            'An ask also waits in "A \'b\' [9]" (2): run "parlor-room member read --room r-00000003".'])
        self.assertNotIn("also waits", self.read() + self.read(waiting=[]))
        self.server.answer = {**FIXTURE, "waiting": [{"id": 7}]}
        self.assertNotEqual(self.command("read")[0], 0)

    def test_new_lines_of_the_person_are_named_once_under_the_handle(self):
        plain = self.read().splitlines()
        lines = self.read(person_new=[100, 103]).splitlines()
        place = next(number for number, line in enumerate(lines) if line.startswith("You are @")) + 1
        self.assertIn("[100], [103]", lines.pop(place))
        self.assertEqual(lines, plain, "every other line stays as it is")
        for nothing in ([], None, "103", ["103"]):
            with self.subTest(person_new=nothing):
                self.assertEqual(self.read(person_new=nothing).splitlines(), plain)

    def test_a_note_says_on_standard_error_how_many_wait(self):
        for fields, count in (({"person_new": [100, 103]}, "2 "), ({"person_new": [100]}, "1 "), ({"person_new": []}, None),
                              ({}, None), ({"person_new": 7}, None)):
            with self.subTest(fields=fields):
                self.server.answer = {"seq": 9, "msg_id": "aa" * 16, **fields}
                status, out, error = self.command("note", stdin="Hello.")
                self.assertEqual((status, out, len(error.splitlines())), (0, "", 0 if count is None else 1))
                if count is not None:
                    self.assertTrue(error.startswith(count), error)
                    self.assertIn("parlor-room member read", error)


del MemberCase


if __name__ == "__main__":
    unittest.main()
