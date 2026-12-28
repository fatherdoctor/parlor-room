"""Exchange commands with temporary pairings and a local carrier socket."""

import io
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from exchange_fakes import FakeSite, ROOM, StandInServer, ask
from parlor_room.exchange import keys, records
from parlor_room.site_config import RoomConfig, RoomExchange
from test_exchange_wiring import run


class CommandTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.site = FakeSite()
        self.uid = os.geteuid()
        self.block = RoomExchange(self.site.site_slug, self.site.repository, str(self.root / "pair"),
                                  str(self.root / "carrier.sock"), self.uid, self.site.label)
        room = RoomConfig(ROOM, ROOM, "", "", (), kind="shared", exchange=self.block)
        self.settings = SimpleNamespace(rooms=(room,), site=SimpleNamespace(name=self.site.label),
                                        enrollment_uid=self.uid)
        self.local = keys.Keys(self.block.pair_file, ROOM, self.site.site_slug, self.site.label)
        self.other = keys.Keys(self.root / "other", ROOM, self.site.partner_slug, self.site.partner_label)

    def command(self, action, *extra, value="", terminal=False, agent=False):
        with (patch("parlor_room.main.read_served_config", return_value={}),
              patch("parlor_room.main.validated", return_value=self.settings),
              patch("parlor_room.onboard.person.agent_above", return_value=agent),
              patch("sys.stdin", io.StringIO("" if terminal else value + "\n")),
              patch("parlor_room.onboard.person.is_terminal", return_value=terminal),
              patch("getpass.getpass", return_value=value if terminal else "")):
            return run("exchange", action, "config", ROOM, *extra)

    def test_person_and_enrollment_account(self):
        value = self.other.invite()
        for action in ("invite", "accept", "cut", "rekey"):
            if action == "cut":
                self.settings.enrollment_uid = self.uid
                self.assertEqual(self.command("accept", value=value)[0], 0)
                row = self.local.record()
                self.local.confirm(row["pair"], row["revision"], through=0, apply=lambda *_: None)
            for uid, terminal, agent in ((None, False, False), (self.uid + 1, True, False), (self.uid, True, True)):
                with self.subTest(action=action, uid=uid, agent=agent):
                    self.settings.enrollment_uid = uid
                    code, out, err = self.command(action, value=value, terminal=terminal, agent=agent)
                    self.assertNotEqual(code, 0)
                    self.assertFalse(out)
                    self.assertNotIn(value, err)
        self.settings.enrollment_uid = self.uid
        code, out, err = self.command("rekey", "--distrust")
        self.assertEqual(code, 0, err)
        self.assertTrue(out.startswith(records.INVITATION_PREFIX))
        self.assertTrue(self.local.record()["next"]["distrust"])

    def test_private_terminal_input_and_indistinguishable_refusals(self):
        self.settings.enrollment_uid = None
        value = self.other.invite()
        code, out, err = self.command("accept", value, terminal=True)
        self.assertNotEqual(code, 0)
        self.assertNotIn(value, out + err)
        code, out, err = self.command("accept", value=value, terminal=True)
        self.assertEqual(code, 0, err)
        self.assertNotIn(value, out + err)
        self.assertEqual(self.local.record()["partner"], self.other.record()["site"])
        used = self.command("accept", value=value, terminal=True)
        self.assertNotEqual(used[0], 0)
        self.assertTrue(used[2])
        self.assertNotIn(value, used[1] + used[2])
        expired = keys.Keys(self.root / "old", ROOM, self.site.partner_slug, self.site.partner_label,
                            clock=lambda: time.time() - records.INVITATION_SECONDS).invite()
        self.assertEqual(self.command("cut", terminal=True)[0], 0)
        self.assertEqual(self.command("accept", value=expired, terminal=True), used)

    def test_invite_and_cut_with_no_server(self):
        code, out, err = self.command("invite")
        self.assertEqual(code, 0, err)
        self.other.accept(out.strip())
        self.assertNotIn(out.strip(), err)
        self.assertEqual(self.command("cut")[0], 0)
        self.assertEqual(self.local.record()["state"], records.PAIR_STATES[-1])
        self.assertNotEqual(self.command("rekey")[0], 0)

    def test_setup_as_carrier_reports_access_and_cleanup(self):
        def setup_check(path):
            self.assertEqual(ask(path, {"type": "need"})["pair"], self.site.pair)
            report = self.site.sample_requests()["status"]
            report["fetch"].update(result=read, detail=detail)
            report["push"].update(result=write)
            report["rewrite_supported"] = rewrite
            ask(path, report)
            return report

        ok, _, refused, _, _, force, *_ = records.CARRIER_RESULTS
        pending = records.LINK_WORDS[-1]
        carrier = SimpleNamespace(setup_check=setup_check)
        with (StandInServer(self.site, self.block.carrier_socket),
              patch.dict("sys.modules", {"parlor_room.exchange.carrier_git": carrier})):
            with patch("os.geteuid", return_value=self.uid + 1):
                self.assertNotEqual(self.command("setup-check")[0], 0)
            self.assertFalse(self.site.reports)
            answers = set()
            for read, detail, write, rewrite, success in (
                    (ok, None, ok, True, True), (ok, pending, ok, True, True),
                    (ok, None, force, False, True), (refused, None, ok, True, False),
                    (ok, None, refused, False, False)):
                with self.subTest(read=read, detail=detail, write=write):
                    code, out, err = self.command("setup-check")
                    self.assertEqual(code == 0, success, err)
                    self.assertTrue(out)
                    self.assertNotIn("_", out)
                    self.assertNotIn(out, answers)
                    answers.add(out)
            self.assertEqual(len(self.site.reports), len(answers))
            carrier.setup_check = lambda path: {"error": records.SOCKET_ERRORS[-1]}
            self.assertNotEqual(self.command("setup-check")[0], 0)
