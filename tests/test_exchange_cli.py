"""Exchange commands with temporary pairings and a local carrier socket."""

from dataclasses import replace
import io
import json
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import test_exchange_carrier_git as git
from test_exchange_running import configure
from parlor_room.room import store
from parlor_room.exchange import carrier, carrier_socket, keys, records
from parlor_room.site_config import RoomConfig, RoomExchange
from test_exchange_wiring import run


ROOM = "exchange"


class CommandTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.uid = os.geteuid()
        self.block = RoomExchange("north", git.URL, str(self.root / "pair"),
                                  str(self.root / "carrier.sock"), self.uid, "Moss")
        room = RoomConfig(ROOM, ROOM, "", "", (), kind="shared", exchange=self.block)
        self.settings = SimpleNamespace(rooms=(room,), site=SimpleNamespace(name="Moss"),
                                        enrollment_uid=self.uid)
        self.local = keys.Keys(self.block.pair_file, ROOM, "north", "Moss")
        self.other = keys.Keys(self.root / "other", ROOM, "south", "Kite")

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
        expired = keys.Keys(self.root / "old", ROOM, "south", "Kite",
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


class SetupTests(git.GitCase):
    def site(self, name, label):
        folder = self.top / name
        folder.mkdir(mode=0o700)
        settings = configure(folder)
        room = settings.rooms[0]
        block = replace(room.exchange, site_slug=name, operator_name=label, repository=git.URL)
        settings.rooms = (replace(room, id=name, exchange=block),)
        path = folder / "carrier.json"
        path.write_text(json.dumps(dict(carrier_socket=block.carrier_socket, state_folder=str(folder / "state"))))
        return settings, keys.Keys(block.pair_file, name, name, label), path

    def test_setup_does_not_replace_a_lost_journal(self):
        self.addCleanup(store.configure, ())
        north, local, path = self.site("north", "Moss")
        store.configure(north.rooms)
        self.enterContext(carrier_socket.running(north))
        local.invite()
        first = carrier.configured(path)
        self.assertEqual(first.once(), "ok")
        first.carrier.close()
        # The journal and the branch are gone, and the server knows that something was published.
        (path.parent / "state" / f"{local.record()['pair']}.json").unlink()
        for name in self.git("for-each-ref", "--format=%(refname)", where="remote").decode().split():
            self.git("update-ref", "-d", name, where="remote")
        report = carrier.configured(path).setup_check()
        self.assertEqual((report["fetch"]["result"], report["fetch"]["detail"], report["rewrite_supported"]),
                         ("habit_broken", "journal_lost", False))
        self.assertFalse(self.git("for-each-ref", where="remote"))
        self.assertEqual(carrier.configured(path).once(), "habit_broken")

    def test_setup_stops_if_pair_is_cut_before_push(self):
        self.addCleanup(store.configure, ())
        north, local, path = self.site("north", "Moss")
        store.configure(north.rooms)
        self.enterContext(carrier_socket.running(north))
        local.invite()
        build = git.GitCarrier._build

        def cut_after_build(instance, *args, **kwargs):
            tip = build(instance, *args, **kwargs)
            local.cut()
            return tip

        with patch.object(git.GitCarrier, "_build", cut_after_build):
            with self.assertRaises(ValueError):
                carrier.configured(path).setup_check()
        self.assertFalse(self.git("for-each-ref", where="remote"))

    def test_a_pass_goes_on_after_a_setup_push_that_did_not_arrive(self):
        self.addCleanup(store.configure, ())
        north, local, path = self.site("north", "Moss")
        store.configure(north.rooms)
        self.enterContext(carrier_socket.running(north))
        local.invite()
        ssh = self.home / "ssh"
        works = ssh.read_text()
        for case in ("no branch yet", "a published branch"):
            with self.subTest(case=case):
                before = self.git("for-each-ref", where="remote")
                ssh.write_text(works.replace("exec git receive-pack", "exit 1; exec git receive-pack"))
                self.assertEqual(carrier.configured(path).setup_check()["push"]["result"], "no_remote")
                self.assertEqual(self.git("for-each-ref", where="remote"), before)
                ssh.write_text(works)
                loop = carrier.configured(path)
                self.assertEqual(loop.once(), "ok")
                self.assertEqual((loop.journal.pending, loop.journal.stopped), (None, None))
                loop.carrier.close()
                need = carrier.ask(north.rooms[0].exchange.carrier_socket, {"type": "need"})
                self.assertEqual(need["out_after"], {"epoch": 1, "n": 1})

    def test_setup_as_carrier_reports_access_and_cleanup(self):
        self.addCleanup(store.configure, ())
        north, local, path = self.site("north", "Moss")
        south, other, second = self.site("south", "Kite")
        store.configure(north.rooms + south.rooms)
        self.enterContext(carrier_socket.running(north))
        self.enterContext(carrier_socket.running(south))
        other.accept(local.invite())

        def command(file=path):
            with (patch("parlor_room.main.read_served_config", return_value={}),
                  patch("parlor_room.main.validated", return_value=north),
                  patch("sys.stdin", io.StringIO(str(file) + "\n"))):
                return run("exchange", "setup-check", "config", "north")

        with patch("os.geteuid", return_value=os.getuid() + 1):
            self.assertNotEqual(command()[0], 0)
        self.assertNotEqual(command(second)[0], 0)
        self.assertFalse(self.git("for-each-ref", where="remote"))
        hook = self.remote / "hooks/pre-receive"
        ssh = self.home / "ssh"
        works = ssh.read_text()
        for case, rule, read, detail, write, success in (
                ("absent", None, "ok", "pending", "ok", True),
                ("present", None, "ok", None, "ok", True),
                ("forward only", git.ONLY_FORWARD, "ok", None, "force_refused", True),
                ("cleanup restored", None, "ok", None, "ok", True),
                ("read refused after write", None, "refused", None, "ok", False),
                ("no push", "exit 1", "ok", None, "refused", False),
                ("no fetch", None, "no_remote", None, "error", False)):
            with self.subTest(case=case):
                if rule:
                    self.script(hook, rule)
                else:
                    hook.unlink(missing_ok=True)
                if case == "read refused after write":
                    self.script(hook, f'echo denied > "{self.server}"')
                    ssh.write_text(works.replace("exec git $(cat",
                        f'if [ -s "{self.server}" ]; then echo "Permission denied" >&2; exit 1; fi; exec git $(cat'))
                if case == "no fetch":
                    self.server.write_text("--invalid-option")
                code, out, err = command()
                if case == "read refused after write":
                    ssh.write_text(works)
                    self.server.write_text("")
                self.assertEqual(code == 0, success, err)
                self.assertTrue(out)
                report = carrier_socket.REPORTS["north"]
                self.assertEqual((report["fetch"]["result"], report["fetch"]["detail"],
                                  report["push"]["result"], report["rewrite_supported"]),
                                 (read, detail, write, write == "ok"))
                if case in ("forward only", "cleanup restored"):
                    loop = carrier.configured(path)
                    try:
                        self.assertEqual(loop.once(), "ok")
                        self.assertEqual(carrier_socket.REPORTS["north"]["rewrite_supported"], write == "ok")
                    finally:
                        loop.carrier.close()
                if case == "absent":
                    # The first push must recognize the probe's tip. A live loop excludes a second probe.
                    first = carrier.configured(path)
                    self.assertEqual(first.once(), "ok")
                    self.assertNotEqual(command()[0], 0)
                    first.carrier.close()
                    self.assertEqual(carrier.configured(second).once(), "ok")
                    self.assertEqual(carrier.configured(path).once(), "ok")
                    self.assertEqual(local.record()["partner"], other.record()["site"])
                    for settings in (north, south):
                        need = carrier.ask(settings.rooms[0].exchange.carrier_socket, {"type": "need"})
                        self.assertEqual(need["out_after"], {"epoch": 1, "n": 1})
        self.server.write_text("")
        setup_check = carrier.Loop.setup_check

        def incomplete_report(loop):
            report = setup_check(loop)
            del report["rewrite_supported"]
            return report

        with patch.object(carrier.Loop, "setup_check", incomplete_report):
            code, out, err = command()
        self.assertEqual(code, 1)
        self.assertFalse(out)
        self.assertTrue(err)
        local.cut()
        self.assertNotEqual(command()[0], 0)
        self.assertEqual(carrier.configured(path).once(), "cut")
