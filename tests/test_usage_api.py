"""The usage file: what reaches the page, and what a missing, damaged or foreign file gives."""

import json
import os
import unittest
from unittest.mock import patch

from parlor_room import usage_api
from parlor_room.sessions import Settings
from parlor_room.usage_api import KEEP_SECONDS, MAX_BYTES, Kept
from test_logout import UNAUTHORIZED, ServedCase

METER = {"label": "All models", "window": "week", "used": 76, "resets_at": 1798340400}
FAMILY = {"read_at": 1798000000, "meters": [METER, {"label": "5 hours", "window": "5h", "used": 0, "resets_at": None}]}
GOOD = {"version": 1, "families": {"claude": FAMILY}}


class UsageTests(ServedCase):
    def setUp(self):
        super().setUp()
        self.file = self.folder / "usage.json"
        self.settings.usage_file = str(self.file)
        self.now = 1000.0
        self.enterContext(patch.object(usage_api, "CLOCK", lambda: self.now))
        self.enterContext(patch.multiple(Kept, path=None, until=0, families={}, trouble=None))

    def usage(self, token=None):
        """A question a minute after the last one, so the file is read again."""
        self.now += KEEP_SECONDS
        return self.ask(token)

    def ask(self, token=None):
        return self.call("GET", "/api/usage", token or self.token)

    def lines(self):
        return [line for line in self.log.getvalue().splitlines() if line.startswith("Parlor Room") and "usage" in line]

    def test_only_a_signed_in_page_gets_the_numbers_and_only_the_known_fields(self):
        noisy = {**GOOD, "token": "x", "families": {"claude": {**FAMILY, "plan": "x", "meters": [{**METER, "note": "x"},
                                                                                             FAMILY["meters"][1]]}}}
        self.file.write_text(json.dumps(noisy))
        self.assertEqual(self.usage(), (200, {"families": {"claude": FAMILY}}))
        self.assertEqual(self.call("GET", "/api/usage"), UNAUTHORIZED)
        self.assertEqual(self.lines(), [])

    def test_the_file_is_read_at_most_once_a_minute(self):
        self.file.write_text(json.dumps(GOOD))
        self.assertEqual(self.usage()[1]["families"], GOOD["families"])
        self.file.write_text(json.dumps({**GOOD, "families": {}}))
        self.now += KEEP_SECONDS - 1
        self.assertEqual(self.ask()[1]["families"], GOOD["families"])
        self.now += 1
        self.assertEqual(self.ask()[1]["families"], {})

    def test_no_name_is_no_usage_and_a_missing_file_has_one_line(self):
        self.settings.usage_file = None
        self.assertEqual(self.usage(), (200, {"families": {}}))
        self.assertEqual(self.lines(), [])
        self.settings.usage_file = str(self.file)
        self.assertEqual([self.usage(), self.usage()], [(200, {"families": {}})] * 2)
        self.assertEqual(len(self.lines()), 1)
        self.assertIn("FileNotFoundError", self.lines()[0])
        # A good file ends the trouble, so the next one is told again.
        self.file.write_text(json.dumps(GOOD))
        self.assertEqual(self.usage()[1]["families"], GOOD["families"])
        self.file.unlink()
        self.usage()
        self.assertEqual(len(self.lines()), 2)

    def test_another_file_is_no_usage_and_one_line_without_its_content(self):
        for text in ("", "{", "[]", "7", "null", "[" * 8000, '{"secret-word": 1}', "secret-word", json.dumps({**GOOD, "version": 2}),
                     json.dumps({"version": 1, "families": ["secret-word"]}), json.dumps(GOOD) + " " * MAX_BYTES, "\ud800"):
            with self.subTest(text=text[:60]):
                Kept.trouble = None
                before = len(self.lines())
                self.file.write_bytes(text.encode("utf-8", "surrogatepass"))
                self.assertEqual([self.usage(), self.usage()], [(200, {"families": {}})] * 2)
                self.assertEqual(len(self.lines()), before + 1, "one line for the same trouble")
        self.assertNotIn("secret-word", self.log.getvalue())

    def test_a_wrong_value_stays_out_and_the_others_count(self):
        def families(value):
            self.file.write_text(json.dumps({"version": 1, "families": value}))
            return self.usage()[1]["families"]
        for fields in ({"used": 101}, {"used": -1}, {"used": 7.5}, {"used": True}, {"used": "7"}, {"window": "month"}, {"window": []},
                       {"label": ""}, {"label": "a\u202eb"}, {"label": "x" * 41}, {"label": 7}, {"resets_at": -1}, {"resets_at": "soon"}):
            with self.subTest(fields=fields):
                rows = [{**METER, **fields}, FAMILY["meters"][1]]
                self.assertEqual(families({"claude": {**FAMILY, "meters": rows}})["claude"]["meters"], [FAMILY["meters"][1]])
        for wrong in (7, None, {}, {"read_at": "now", "meters": []}, {"read_at": 1, "meters": 7}, {"read_at": 1, "meters": {"a": 1}}):
            with self.subTest(wrong=wrong):
                self.assertEqual(families({"claude": wrong, "codex": FAMILY, "juniper": FAMILY}), {"codex": FAMILY})
        self.assertEqual(len(families({"gemini": {**FAMILY, "meters": [METER] * 9}})["gemini"]["meters"]), 8)

    def test_the_log_names_what_is_left_out_once_for_each_change(self):
        other = FAMILY["meters"][1]
        rest = {"claude": {**FAMILY, "meters": [other]}}
        for field, value, families, shown in (
                ("read_at", "1798000000.5", {"claude": {**FAMILY, "read_at": 1798000000.5}}, {}),
                ("resets_at", "1798340400.5", {"claude": {**FAMILY, "meters": [{**METER, "resets_at": 1798340400.5}, other]}}, rest),
                ("families", "Claude", {"Claude": FAMILY}, {}),
                ("used", "101", {"claude": {**FAMILY, "meters": [{**METER, "used": 101}, other]}}, rest)):
            with self.subTest(field=field):
                before = len(self.lines())
                self.file.write_text(json.dumps({"version": 1, "families": families}))
                self.assertEqual([self.usage(), self.usage()], [(200, {"families": shown})] * 2)
                new = self.lines()[before:]
                self.assertEqual(len(new), 1, "one line for the same trouble")
                self.assertIn("claude", new[0])
                self.assertIn(field, new[0])
                self.assertNotIn(value, new[0])
        # A good file ends the trouble without a line, and the same trouble after it is told again.
        wrong, before = self.file.read_text(), len(self.lines())
        self.file.write_text(json.dumps(GOOD))
        self.usage()
        self.assertEqual(len(self.lines()), before)
        self.file.write_text(wrong)
        self.usage()
        self.assertEqual(len(self.lines()), before + 1)

    @unittest.skipIf(os.name == "nt", "links and pipes of POSIX")
    def test_a_link_a_folder_and_a_pipe_are_not_read(self):
        real = self.folder / "real.json"
        real.write_text(json.dumps(GOOD))
        for make in (lambda: self.file.symlink_to(real), self.file.mkdir, lambda: os.mkfifo(self.file)):
            make()
            self.assertEqual(self.usage(), (200, {"families": {}}))
            self.file.rmdir() if self.file.is_dir() else self.file.unlink()
        self.assertTrue(self.lines())

    def test_the_configuration_takes_an_absolute_path_only(self):
        config = {"bind": "127.0.0.1", "port": 0, "hosts": ["parlor-room.test"], "clients": ["127.0.0.1/32"],
                  "access_file": str(self.path), "sessions": []}
        self.assertIsNone(Settings(config).usage_file)
        self.assertEqual(Settings({**config, "usage_file": str(self.file)}).usage_file, str(self.file))
        for bad in ("usage.json", "", 7, ["/x"], "/x\0y"):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "usage file"):
                Settings({**config, "usage_file": bad})
