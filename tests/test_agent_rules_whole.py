"""A real join, a Settings answer with the test authenticator, and leave."""

import json
import unittest
from pathlib import Path

import test_onboard_join
from parlor_room.onboard import paths, rule_prompt
from passkey_site import NAME, ORIGIN, PasskeySite, encode_touch, raw
from test_rule_api import PATH


@unittest.skipIf(getattr(test_onboard_join.JoinTests, "__unittest_skip__", False), "requires the join test environment")
class AgentRulesWholeTests(PasskeySite):
    def config(self, folder):
        config = json.loads(paths.site_file().read_text())
        return {**super().config(folder), "schema": 1, "registrations": config["registrations"]}

    def setUp(self):
        self.site = test_onboard_join.JoinTests()
        self.addCleanup(self.site.doCleanups)
        self.site.setUp()
        super().setUp()

    def test_join_answer_leave(self):
        device, cookie = self.turn_on()
        self.site.agent("rivet")
        for choice in ("yes", "no"):
            with self.subTest(choice):
                self.site.join()
                record = self.site.record("claude-rivet")
                url = f"{PATH}?agent={record.id}"
                status, preview, *_ = self.call(url, method="GET", cookie=cookie)
                self.assertEqual(status, 200, preview)
                self.assertIsNone(preview["answer"])
                files = [Path(item["path"]) for item in preview["additions"]]
                self.assertTrue(files)
                self.assertFalse(any(path.exists() for path in files))
                body = {"agent": record.id, "version": preview["version"], "answer": choice}
                status, data, *_ = self.call(PATH, body, cookie=cookie)
                if choice == "yes":
                    self.assertEqual(status, 401)
                    proof = device.assertion(raw(data["publicKey"]["challenge"]), ORIGIN, NAME)
                    status, data, cookie, _ = self.call(PATH, body, cookie=cookie, touch=encode_touch(proof))
                self.assertEqual(status, 200, data)
                self.assertEqual(record.read(rule_prompt.ANSWER), {"answer": choice})
                for path, item in zip(files, preview["additions"]):
                    self.assertEqual(path.exists(), choice == "yes")
                    if choice == "yes":
                        self.assertIn(item["text"], path.read_text())
                self.assertEqual(self.site.run_command("leave", record.id)[0], 0)
                self.assertFalse(record.path(rule_prompt.ANSWER).exists())
                self.assertFalse(any(path.exists() for path in files))
