"""The HostileRegistrationTests, AsksTests and GrantTests of test_registry.py, split so that each file stays under 600 working lines."""

import json
import os
import socket
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import registry
from parlor_room.onboard import attend
from parlor_room.registry import Grant, link, parse_grants, verify
from test_registry import OTHER, OWNER, ROOT, Room, current, own


class HostileRegistrationTests(unittest.TestCase):
    """Each file here must be refused: the room lists nothing, and keeps serving."""

    def setUp(self):
        self.room = Room()
        self.addCleanup(self.room.temp.cleanup)

    def refused(self, row, name="helper.json", **write):
        settings = self.room.settings()
        self.room.write(name, row, **write)
        self.assertEqual(current(settings), {})

    def test_fields_a_file_may_not_set(self):
        for extra in ({"input_uid": OWNER}, {"owner_uid": OWNER}, {"approvals": True}, {"socket": "/x"},
                      {"thread": "t"}, {"read_socket": str(self.room.root / "r.sock")}):
            with self.subTest(extra=extra):
                self.refused(self.room.row(**extra))

    def test_values_outside_the_grant(self):
        outside = self.room.make_transcript("x.jsonl", self.room.outside)
        link_out = self.room.root / "link.jsonl"
        link_out.symlink_to(outside)
        rows = [self.room.row(provider="codex"), self.room.row(provider="shell"),
                self.room.row(send=True), self.room.row(transcript=str(outside)),
                self.room.row(transcript=str(link_out)), self.room.row(transcript="agents/one.jsonl"),
                self.room.row(transcript=str(self.room.root / "missing.jsonl")),
                self.room.row(transcript=str(self.room.root)),
                self.room.row(input_socket=str(self.room.root / "gate.sock")),
                self.room.row(owner_process={"pid": 1}), self.room.row(owner_process={"pid": -1, "start_ticks": 1})]
        for row in rows:
            with self.subTest(row=row):
                self.refused(row)

    def test_values_of_the_wrong_json_type(self):
        for changes in ({"provider": []}, {"provider": {}}, {"provider": 7}, {"provider": None},
                        {"send": []}, {"transcript": []}, {"transcript": {}}, {"owner_process": []},
                        {"owner_process": {"pid": [], "start_ticks": 1}}, {"owner_process": {"pid": True,
                                                                                            "start_ticks": 1}}):
            with self.subTest(changes=changes):
                self.refused(self.room.row(**changes))

    def test_one_malformed_file_does_not_stop_other_grants(self):
        folder, grant = self.room.second_folder()
        self.room.write("bad.json", self.room.row(id="bad", provider=[]))
        good = folder / "good.json"
        good.write_text(json.dumps(self.room.row(id="good")))
        os.chmod(good, 0o640)
        own(good)
        self.assertEqual(list(current(self.room.settings(grants=[self.room.grant, grant]))), ["good"])

    def test_send_needs_the_grant_even_with_a_live_gate(self):
        gate = socket.socket(socket.AF_UNIX)
        self.addCleanup(gate.close)
        gate.bind(str(self.room.root / "gate.sock"))
        own(self.room.root / "gate.sock")
        self.refused(self.room.row(send=True, input_socket=str(self.room.root / "gate.sock")))

    def test_approvals_need_sends_and_a_supported_provider(self):
        gate = socket.socket(socket.AF_UNIX)
        self.addCleanup(gate.close)
        gate.bind(str(self.room.root / "gate.sock"))
        own(self.room.root / "gate.sock")
        grant = Grant({**self.room.grant, "send": True})
        sends = {"send": True, "input_socket": str(self.room.root / "gate.sock")}
        # What the link says, and what the session row says: True, no key, or None for a refusal.
        cases = [("on", {**sends, "approvals": True}, True),
                 ("off", {**sends, "approvals": False}, "absent"),
                 ("absent", sends, "absent"),
                 ("off with no sends", {"approvals": False}, "absent"),
                 ("no sends", {"approvals": True}, None),
                 ("sends off", {"send": False, "approvals": True}, None),
                 ("Gemini with sends", {**sends, "provider": "gemini", "approvals": True}, True),
                 ("Gemini without sends", {"provider": "gemini", "send": False, "approvals": True}, None),
                 ("Codex with sends", {"provider": "codex", "send": True,
                                       "read_socket": sends["input_socket"], "approvals": True}, True),
                 ("Codex without sends", {"provider": "codex", "send": False,
                                          "read_socket": sends["input_socket"], "approvals": True}, None),
                 *((f"the word {value!r}", {**sends, "approvals": value}, None) for value in (1, 0, "yes", None, []))]
        for name, changes, expected in cases:
            with self.subTest(name):
                row = ({"id": "helper", **changes} if changes.get("provider") == "codex"
                       else self.room.row(**changes))
                if expected is None:
                    with self.assertRaises(ValueError):
                        verify(grant, row)
                else:
                    self.assertEqual(verify(grant, row).get("approvals", "absent"), expected)
        # A change of it is a new session.
        self.room.grant["send"] = True
        settings = self.room.settings()
        self.room.write("helper.json", self.room.row(**sends))
        first = current(settings)["helper"]
        self.room.write("helper.json", self.room.row(**sends, approvals=True))
        second = current(settings)["helper"]
        self.assertIsNot(second, first)
        self.assertIs(current(settings)["helper"], second)

    def test_renewed_gemini_link_registers_with_approvals(self):
        gate = socket.socket(socket.AF_UNIX)
        self.addCleanup(gate.close)
        endpoint = self.room.root / "gate.sock"
        gate.bind(str(endpoint))
        own(endpoint)
        self.room.grant["send"] = True
        target = self.room.write("helper.json", self.room.row(provider="gemini", send=True,
                                                            input_socket=str(endpoint)))
        helper = attend.Helper.__new__(attend.Helper)
        helper.id, helper.program = "helper", "agy"
        helper.folder, helper.told, helper.permissions = self.room.root, {"link": str(target)}, None
        attend.Helper.open_permissions(helper, SimpleNamespace(uid=OWNER, caller_uid=OWNER + 1))
        (helper.folder / attend.PERMISSIONS_MARK).touch()
        self.assertTrue(helper.renew_link())
        own(target)
        row = verify(Grant(self.room.grant), json.loads(target.read_text()))
        self.assertTrue(row["approvals"])
        self.assertTrue(current(self.room.settings())["helper"].approvals_enabled)

    def test_codex_takes_only_an_owner_read_socket(self):
        self.room.grant["providers"] = ["codex"]
        for row in ({"id": "c", "provider": "codex", "socket": "/x", "thread": "t"},
                    {"id": "c", "provider": "codex", "read_socket": str(self.room.root / "absent.sock")},
                    {"id": "c", "provider": "codex", "read_socket": str(self.room.root / "r.sock"),
                     "transcript": str(self.room.transcript)}):
            with self.subTest(row=row):
                self.refused(row)

    def test_bad_ids_and_labels(self):
        for changes in ({"id": " helper"}, {"id": ""}, {"id": "x" * 65}, {"id": 7}, {"label": ""},
                        {"label": "line\nbreak"}, {"label": "y" * 61}):
            with self.subTest(changes=changes):
                self.refused(self.room.row(**changes))

    def test_files_that_are_not_the_owners(self):
        for row, write in (("{not json", {}), ("[]", {}), (self.room.row(), {"mode": 0o662}),
                           (json.dumps(self.room.row()) + " " * registry.MAX_FILE, {})):
            with self.subTest(write=write, size=len(row)):
                self.refused(row, **write)
        if ROOT:
            self.refused(self.room.row(), uid=OTHER)
            other = self.room.make_transcript("theirs.jsonl", uid=OTHER)
            self.refused(self.room.row(transcript=str(other)))

    def test_a_linked_registration_file_is_refused(self):
        target = self.room.outside / "planted.json"
        target.write_text(json.dumps(self.room.row()))
        own(target)
        settings = self.room.settings()
        (self.room.folder / "helper.json").symlink_to(target)
        self.assertEqual(current(settings), {})

    def test_a_folder_named_like_a_registration_is_refused(self):
        settings = self.room.settings()
        self.room.write("helper.json", self.room.row())
        (self.room.folder / "a.json").mkdir()
        own(self.room.folder / "a.json")
        self.assertEqual(list(current(settings)), ["helper"])
        before = len(os.listdir("/proc/self/fd"))
        for _ in range(5):
            self.assertEqual(list(current(settings)), ["helper"])
        self.assertEqual(len(os.listdir("/proc/self/fd")), before, "each scan closes what it opened")

    def test_a_file_that_cannot_be_read_is_refused(self):
        settings = self.room.settings()
        self.room.write("helper.json", self.room.row())
        before = len(os.listdir("/proc/self/fd"))
        with patch.object(registry.os, "fdopen", side_effect=OSError("The disk does not answer")):
            self.assertEqual(current(settings), {})
        self.assertEqual(len(os.listdir("/proc/self/fd")), before)
        self.assertEqual(list(current(settings)), ["helper"])

    def test_file_names_outside_the_pattern_are_ignored(self):
        for name in (".helper.json", "helper.json.tmp", "helper", "he lper.json"):
            with self.subTest(name=name):
                self.refused(self.room.row(), name=name)
                (self.room.folder / name).unlink()

    def test_duplicate_ids_and_the_session_count(self):
        settings = self.room.settings()
        self.room.write("a.json", self.room.row())
        self.room.write("b.json", self.room.row())
        self.assertEqual(list(current(settings)), ["helper"])
        self.room.grant["max_sessions"] = 1
        settings = self.room.settings()
        self.room.write("b.json", self.room.row(id="second"))
        self.assertEqual(list(current(settings)), ["helper"])

    def test_a_folder_others_can_change_is_not_read(self):
        settings = self.room.settings()
        self.room.write("helper.json", self.room.row())
        os.chmod(self.room.folder, 0o770)
        self.assertEqual(current(settings), {})
        os.chmod(self.room.folder, 0o700)
        self.assertEqual(list(current(settings)), ["helper"])


class AsksTests(unittest.TestCase):
    """The field `asks` of a link that waits for the tap of the person at the page (design first-install.md, 4.1)."""

    def setUp(self):
        self.room = Room()
        self.addCleanup(self.room.temp.cleanup)

    def row(self, name="rivet", **changes):
        """A link as `join` writes it. A change of None takes a field away."""
        row = self.room.row(**{"id": name, "handle": "rivet", "token_sha256": f"{len(name):064x}",
                               "wake_socket": str(self.room.folder / f"{name}.wake.sock"),
                               "asks": {"program": "claude", "folder": "~/work/shop", "wake": True}, **changes})
        return {key: value for key, value in row.items() if value is not None}

    def test_each_field_has_its_rule_and_a_wrong_one_refuses_the_link(self):
        grant = Grant(self.room.grant)
        good = self.row()["asks"]
        for program in ("claude", "codex", "agy", "gemini"):
            with self.subTest(program=program):
                self.assertEqual(verify(grant, self.row(asks={**good, "program": program}))["asks"]["program"], program)
        longest = {"program": "claude", "folder": "x" * 200, "wake": False}
        self.assertEqual(verify(grant, self.row(asks=longest))["asks"], longest)
        bad = [{**good, "program": value} for value in ("shell", "Claude", "", 7, None, ["claude"])]
        bad += [{**good, "folder": value} for value in ("", "x" * 201, " ~", "a\nb", 7, None)]
        bad += [{**good, "wake": value} for value in ("yes", 1, 0, None)]
        bad += [{**good, "write": True}, {"program": "claude", "folder": "~"}, {}, "claude", [], True]
        for asks in bad:
            with self.subTest(asks=asks), self.assertRaises(ValueError):
                verify(grant, self.row(asks=asks))
        # The answer is kept by the hash of the link, so a link that asks holds the fields of the rooms.
        with self.assertRaises(ValueError):
            verify(grant, self.row(handle=None, token_sha256=None, wake_socket=None))

    def test_a_link_that_asks_only_suggests_its_handle(self):
        settings = self.room.settings()
        self.room.write("rivet.json", self.row())
        # Its file is read first, and the handle that it suggests still belongs to nobody.
        self.room.write("scout.json", self.row("scout", asks=None))
        current(settings)
        self.assertEqual(({name: member.handle for name, member in settings.registry.links.items()}, settings.registry.taken),
                         ({"rivet": None, "scout": "rivet"}, {}))
        # Until the person at the page allows it, it is in no list. The link that never asked is as before.
        self.assertEqual(list(current(settings)), ["scout"])


class GrantTests(unittest.TestCase):
    def test_refused_grants(self):
        good = {"uid": 4242, "dir": "/srv/links", "providers": ["claude"], "roots": ["/srv/agents"]}
        for changes in ({"uid": 0}, {"uid": "4242"}, {"uid": True}, {"dir": "links"}, {"providers": []},
                        {"providers": ["claude", "claude"]}, {"providers": ["shell"]}, {"roots": []},
                        {"roots": ["agents"]}, {"max_sessions": 0}, {"max_sessions": 17}, {"send": "yes"},
                        {"input_uid": 1}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                parse_grants([dict(good, **changes)])
        with self.assertRaises(ValueError):
            parse_grants([good, dict(good, uid=4243)])
        self.assertEqual(parse_grants(None), ())

    def test_link_refuses_unsafe_ids(self):
        with tempfile.TemporaryDirectory() as folder:
            for identifier in ("../escape", "a/b", "", ".hidden", "x" * 65):
                with self.subTest(identifier=identifier), self.assertRaises(ValueError):
                    link(folder, "claude", transcript="/x.jsonl", identifier=identifier)
            self.assertEqual(os.listdir(folder), [])


if __name__ == "__main__":
    unittest.main()
