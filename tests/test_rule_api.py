"""Settings reads a preview and sends a choice through the real HTTP and passkey checks."""

import os
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room import registry
from parlor_room.onboard import agent_rules, member_files, powers, rule_prompt
from passkey_site import PasskeySite
from test_agent_tokens import TapCase, open_gate, value_of
from test_registry import OWNER, Room


PATH = "/api/agents/rules"
GET = PATH + "?agent=rivet"


@unittest.skipUnless(os.name == "posix", "requires POSIX folders")
class RuleApiTests(PasskeySite):
    link = TapCase.link

    def config(self, folder):
        self.room = Room(send=True)
        self.addCleanup(self.room.temp.cleanup)
        return {**super().config(folder), "schema": 1, "registrations": [self.room.grant]}

    def setUp(self):
        self.enterContext(patch.object(registry, "SCAN_SECONDS", 0))
        self.enterContext(patch.object(powers, "own_account", return_value=OWNER))
        super().setUp()
        open_gate(self, self.room)
        home = Path(self.room.temp.name)
        self.enterContext(patch.dict(os.environ, {"HOME": str(home), "PARLOR_ROOM_HOME": ""}))
        self.work = home / "work" / "rivet"
        self.work.mkdir(parents=True)
        self.link("rivet")
        with member_files.locked():
            folder = member_files.agents_folder() / "rivet"
            folder.mkdir(mode=0o700)
            member_files.put(folder / "agent.json", {"id": "rivet", "program": "claude", "name": "Rivet",
                                                     "folder": str(self.work)})
            member_files.put(folder / "helper.json", {"link": str(self.room.folder / "rivet.json")})
            member_files.make_once(folder / "token", value_of("rivet"))
        self.kept = folder / rule_prompt.ANSWER
        self.body = {"agent": "rivet", "version": agent_rules.VERSION, "answer": "no"}

    def unchanged(self):
        self.assertFalse(self.kept.exists())
        self.assertFalse(list(self.work.iterdir()))

    def test_only_the_agent_version_and_choice(self):
        _, cookie = self.turn_on()
        for query in ("", "?agent=rivet&agent=moss", "?agent=rivet&path=elsewhere"):
            with self.subTest(query):
                self.assertEqual(self.call(PATH + query, method="GET", cookie=cookie)[0], 422)
        for change, status in [
                ({"path": "elsewhere"}, 422), ({"text": "other"}, 422), ({"rule": "other"}, 422),
                ({"agent": []}, 422), ({"answer": True}, 422), ({"answer": "y"}, 422),
                ({"version": True}, 422), ({"version": agent_rules.VERSION + 1}, 409), ({"agent": "moss"}, 404)]:
            with self.subTest(change):
                self.assertEqual(self.call(PATH, {**self.body, **change}, cookie=cookie)[0], status)
                self.unchanged()

    def test_both_calls_require_the_owner_and_the_same_local_agent(self):
        _, owner = self.turn_on()
        _, operator = self.add_person("moss", "operator", 2)
        for case, cookie, expected in (("role", operator, 403), ("account", owner, 403),
                                       ("replaced", owner, 409), ("gone", owner, 404)):
            with self.subTest(case):
                if case == "replaced":
                    self.link("rivet", turn=1)
                if case == "gone":
                    (self.room.folder / "rivet.json").unlink()
                with patch.object(powers, "own_account", return_value=OWNER + int(case == "account")):
                    self.assertEqual(self.call(GET, method="GET", cookie=cookie)[0], expected)
                    self.assertEqual(self.call(PATH, self.body, cookie=cookie)[0], expected)
                self.unchanged()

    def test_yes_cannot_use_a_link_or_an_untouched_session(self):
        body = {**self.body, "answer": "yes"}
        self.assertEqual(self.call(PATH, body, cookie=self.old)[0], 403)
        _, cookie = self.turn_on()
        self.assertEqual(self.call(PATH, body, cookie=cookie)[0], 401)
        self.unchanged()

    def test_retry_after_the_answer_write_breaks_and_then_change_to_no(self):
        device, cookie = self.turn_on()
        body = {**self.body, "answer": "yes"}
        put = member_files.put

        def interrupted(path, value, *args, **kwargs):
            if path == self.kept:
                raise OSError
            return put(path, value, *args, **kwargs)

        with patch.object(member_files, "put", interrupted):
            _, proof = self.touch_for(PATH, body, cookie, device)
            status, _, cookie, _ = self.call(PATH, body, cookie=cookie, touch=proof)
        self.assertEqual(status, 503)
        self.assertFalse(self.kept.exists())
        added = {path: path.read_bytes() for path in self.work.rglob("*") if path.is_file()}
        self.assertTrue(added)
        _, proof = self.touch_for(PATH, body, cookie, device)
        status, _, cookie, _ = self.call(PATH, body, cookie=cookie, touch=proof)
        self.assertEqual(status, 200)
        self.assertEqual({path: path.read_bytes() for path in added}, added)
        self.assertEqual(self.call(GET, method="GET", cookie=cookie)[1]["answer"], "yes")
        self.assertEqual(self.call(PATH, self.body, cookie=cookie)[0], 200)
        self.assertFalse(any(path.exists() for path in added))

    def test_refused_files_survive_a_fresh_preview_until_retry(self):
        device, cookie = self.turn_on()
        body = {**self.body, "answer": "yes"}
        note, settings = [self.work / path for path, _, _ in agent_rules.CATALOG["claude"]]
        note.parent.mkdir(parents=True)
        for destination in (note, settings):
            destination.write_text("Private project notes")
        for answer, refused in [(None, [(note, "occupied"), (settings, "damaged")]),
                                ("yes", [(settings, "damaged")]), ("yes", [])]:
            with self.subTest(refused=refused):
                _, proof = self.touch_for(PATH, body, cookie, device)
                status, result, cookie, _ = self.call(PATH, body, cookie=cookie, touch=proof)
                self.assertEqual(status, 200)
                for data in (result, self.call(GET, method="GET", cookie=cookie)[1]):
                    self.assertEqual(data["answer"], answer)
                    self.assertEqual(data["attention"], [{"path": str(p), "code": c} for p, c in refused])
                    self.assertNotIn("Private project notes", str(data))
                for destination, _ in refused:
                    self.assertEqual(destination.read_text(), "Private project notes")
                if refused:
                    refused[0][0].unlink()
        self.assertEqual(note.read_text(), agent_rules.CATALOG["claude"][0][1])
        self.assertTrue(agent_rules.rule_exists(str(self.work)))

    def test_preview_checks_files_after_an_earlier_yes(self):
        _, cookie = self.turn_on()
        catalog = agent_rules.CATALOG["claude"]
        note, settings = [self.work / path for path, _, _ in catalog]
        note.parent.mkdir(parents=True)
        note.write_text("Private project notes")
        member_files.put(self.kept, {"answer": "yes"})
        status, data, *_ = self.call(GET, method="GET", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertEqual(data["answer"], "yes")
        self.assertEqual(data["attention"], [
            {"path": str(path), "code": "missing"} for path in (note, settings)
        ])
        self.assertEqual(note.read_text(), "Private project notes")

        member_files.put(self.kept, {"answer": "yes", "attention": {str(note): "occupied"}})
        note.write_text(catalog[0][1])
        status, data, *_ = self.call(GET, method="GET", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertEqual(data["attention"], [{"path": str(settings), "code": "missing"}])

    def test_preview_returns_the_catalog_and_choice_without_project_content(self):
        path = self.work / agent_rules.CATALOG["claude"][0][0]
        path.parent.mkdir(parents=True)
        path.write_text("Private project notes")
        for answer in (None, "no"):
            with self.subTest(answer):
                if answer:
                    self.assertEqual(self.call(PATH, self.body, cookie=self.old)[0], 200)
                status, data, *_ = self.call(GET, method="GET", cookie=self.old)
                self.assertEqual(status, 200)
                found = agent_rules.preview("claude", str(self.work))
                self.assertEqual((data["version"], data["text"], data["answer"]), (found.version, found.text, answer))
                self.assertNotIn(path.read_text(), str(data))
                self.assertEqual(self.kept.exists(), bool(answer))
