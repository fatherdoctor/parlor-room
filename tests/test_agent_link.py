"""`parlor-room link --room`: one link for every room. Three files at the first time, none of them changed later, and what
the server takes from the registration. Every name, token and path is invented.
"""

import contextlib
import hashlib
import io
import json
import os
import socket
import stat
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import registry
from parlor_room.room import agents, cli, members
from parlor_room.server import main
from test_registry import Room, current, own

DIGEST = "ab" * 32


class LinkCase(unittest.TestCase):
    def setUp(self):
        self.room = Room()
        self.addCleanup(self.room.temp.cleanup)
        self.home = Path(self.room.temp.name) / "home"
        self.home.mkdir(mode=0o700)
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.home)}))
        # A person can run the tests from an agent of a running copy. Its member file is not the one of this test.
        os.environ.pop("PARLOR_ROOM_MEMBER", None)
        os.environ.pop("PARLOR_ROOM_HOME", None)
        self.own = self.home / ".config" / "parlor-room"

    def link(self, name="rivet", *more, first=True, handle=True, pinned=True):
        """Run the command; return its exit status and all that it said."""
        out, status = io.StringIO(), 0
        argv = ["link", str(self.room.folder), "--provider", "claude", "--id", name, "--transcript", str(self.room.transcript),
                *(["--pid", str(os.getpid())] if pinned else []), "--room", *(["--handle", name] if handle else []),
                *(["--socket", "/run/parlor-room/agents.sock", "--console-uid", "4200"] if first else []), *more]
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                main(argv)
            except SystemExit as error:
                status = error.code
        for path in self.room.folder.iterdir():
            own(path)
        return status, out.getvalue()

    def files(self):
        return {path.name: (path.read_text(), stat.S_IMODE(path.stat().st_mode), path.stat().st_ino)
                for path in self.own.iterdir()} if self.own.exists() else {}

    def registration(self, name="rivet"):
        return json.loads((self.room.folder / f"{name}.json").read_text())


class OwnerTests(LinkCase):
    def test_the_first_link_makes_three_files_and_the_next_one_changes_none(self):
        status, said = self.link()
        self.assertEqual(status, 0, said)
        files = self.files()
        self.assertEqual({name: mode for name, (_, mode, _) in files.items()},
                         {"agent.token": 0o600, "member.json": 0o600, "wake.enabled": 0o600})
        token = files["agent.token"][0].strip()
        self.assertRegex(token, r"\A[0-9a-f]{64}\Z")
        self.assertEqual(json.loads(files["member.json"][0]), {
            "kind": "local", "socket": "/run/parlor-room/agents.sock", "console_uid": 4200,
            "token_file": str(self.own / "agent.token")})
        self.assertEqual(files["wake.enabled"][0], "enabled\n")
        row = self.registration()
        self.assertEqual({key: row[key] for key in registry.ROOM_KEYS}, {
            "handle": "rivet", "token_sha256": hashlib.sha256(token.encode()).hexdigest(),
            "wake_socket": str(self.room.folder / "rivet.wake.sock")})
        # The token stays in its file.
        self.assertNotIn(token, said + (self.room.folder / "rivet.json").read_text())
        self.assertIn("parlor_room.room.wake_owner", said)

        for name in ("rivet", "moss"):
            self.assertEqual(self.link(name, first=False)[0], 0)
        self.assertEqual(self.files(), files)
        self.assertEqual(self.registration("moss")["token_sha256"], row["token_sha256"])
        self.assertEqual((cli.load_member(shared=True).id, cli.load_member(shared=True).room), (None, None))

    def test_a_second_copy_leaves_the_files_of_the_everyday_one_alone(self):
        self.link()
        everyday, second = self.files(), self.home / "second"
        with patch.dict(os.environ, {"PARLOR_ROOM_HOME": str(second)}):
            # Not the member file that is there already: this copy has none, so its first link asks for the socket.
            self.assertIn("needs --socket", self.link("moss", first=False)[1])
            status, said = self.link("moss")
            self.assertEqual(status, 0, said)
            self.assertIn(f"Made {second}/member.json", said)
            self.assertEqual(cli.load_member(shared=True).token_file, str(second / "agent.token"))
            os.environ["PARLOR_ROOM_HOME"] = "second"
            status, said = self.link("ferry")
            self.assertIn("PARLOR_ROOM_HOME must be a whole path", said)
            self.assertNotEqual(status, 0)
        self.assertEqual(self.files(), everyday)

    def test_a_switch_that_the_owner_removed_stays_away(self):
        self.link()
        (self.own / "wake.enabled").unlink()
        for more in ((), ("--socket", "/run/other.sock", "--console-uid", "4200")):
            status, said = self.link("rivet", *more, first=False)
            self.assertEqual(status, 0)
            self.assertIn("Wakes are off", said)
            self.assertFalse((self.own / "wake.enabled").exists())
        self.assertEqual(json.loads((self.own / "member.json").read_text())["socket"], "/run/parlor-room/agents.sock")

    def test_no_wake_makes_no_switch(self):
        status, said = self.link("rivet", "--no-wake")
        self.assertEqual((status, sorted(self.files())), (0, ["agent.token", "member.json"]))
        self.assertIn("Wakes are off", said)

    def test_a_member_file_from_before_stays_as_it_is(self):
        self.own.mkdir(mode=0o700, parents=True)
        for name, text in (("desk.token", "cd" * 32), ("member.json", json.dumps({
                "id": "rivet", "room": "desk", "kind": "local", "socket": "/run/desk.sock", "console_uid": 4200,
                "token_file": str(self.own / "desk.token")}))):
            (self.own / name).write_text(text)
            (self.own / name).chmod(0o600)
        files = self.files()
        status, said = self.link(first=False)
        self.assertEqual((status, self.files()), (0, files))
        self.assertIn("Wakes are off", said)
        self.assertEqual(self.registration()["token_sha256"], hashlib.sha256(("cd" * 32).encode()).hexdigest())

    def test_what_is_missing_is_named_and_nothing_is_made(self):
        for more, first, handle, words in (((), False, True, "--socket"),
                                           (("--handle", "everyone"), True, False, "A handle is"),
                                           (("--handle", "x" * 25), True, False, "A handle is"),
                                           (("--handle", "Rivet"), True, False, "A handle is"),
                                           (("--socket", "agents.sock"), True, True, "absolute path"),
                                           (("--console-uid", "0"), True, True, "unprivileged")):
            with self.subTest(more=more, first=first, handle=handle):
                status, said = self.link("rivet", *more, first=first, handle=handle)
                self.assertNotEqual(status, 0)
                self.assertIn(words, said)
                self.assertEqual((self.files(), list(self.room.folder.iterdir())), ({}, []))
        with self.assertRaisesRegex(ValueError, "--room needs --id"):
            registry.join(self.room.folder, None, "rivet")

    def asked(self, answers, label=None, terminal=True):
        """One link without --handle by a person who gives these answers. Return the handle of the registration, or None."""
        label = ("--label", label) if label else ()
        with (patch.object(registry, "at_terminal", return_value=terminal),
              patch("builtins.input", side_effect=answers) as question):
            status, said = self.link("rivet", *label, handle=False)
        self.assertEqual((status, question.call_count), (0, len(answers)), said)
        return self.registration().get("handle")

    def test_a_suggestion_counts_only_after_a_yes(self):
        for label, answers, handle in (("Garden Helper", ["y"], "garden-helper"), ("Garden Helper", ["YES"], "garden-helper"),
                                       ("Garden Helper", [""], None), ("Garden Helper", ["n"], None),
                                       ("Garden Helper", [EOFError()], None), ("Garden Helper", ["@juniper"], "juniper"),
                                       ("Garden Helper", ["everyone", "x" * 25, "Scout", "scout"], "scout"),
                                       ("Everyone", ["y"], "rivet"), (None, ["y"], "rivet"),
                                       # A label that looks like another agent gives nothing by itself.
                                       ("Moss", [""], None)):
            with self.subTest(label=label, answers=answers):
                self.assertEqual(self.asked(answers, label), handle)
                (self.room.folder / "rivet.json").unlink()
        self.assertIsNone(self.asked([], "Garden Helper", terminal=False), "a script has nobody to ask")

    def test_a_later_link_without_the_flag_asks_nothing_and_keeps_the_handle(self):
        self.link("rivet", "--handle", "helper", handle=False)
        self.assertEqual(self.asked([], "Moss"), "helper")
        self.assertEqual(self.asked([], "Moss", terminal=False), "helper")
        self.link("rivet", "--handle", "scout", handle=False)
        self.assertEqual(self.asked([]), "scout")

    def test_a_stop_before_the_member_file_is_finished_by_the_next_link(self):
        real = registry.own_file

        def stop(path, text):
            if Path(path).name == "member.json":
                raise OSError("no space")
            return real(path, text)

        with patch.object(registry, "own_file", stop):
            self.assertNotEqual(self.link()[0], 0)
        token = self.files()["agent.token"]
        self.assertEqual(self.link()[0], 0)
        self.assertEqual((sorted(self.files()), self.files()["agent.token"]),
                         (["agent.token", "member.json", "wake.enabled"], token))

    def test_the_bridge_of_a_codex_session_answers_its_wakes(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            main(["link", str(self.room.folder), "--provider", "codex", "--id", "kite", "--read-socket", "/srv/kite/read.sock",
                  "--room", "--handle", "kite", "--socket", "/run/agents.sock", "--console-uid", "4200"])
        self.assertEqual(self.registration("kite")["wake_socket"], "/srv/kite/read.sock")
        self.assertIn("wake_enable_file", out.getvalue())
        self.assertIn(f"PARLOR_ROOM_MEMBER={self.own / 'agent-kite.json'}", out.getvalue())
        self.assertNotIn("wake_owner", out.getvalue())

    def test_an_agent_with_no_pinned_process_gets_a_token_of_its_own(self):
        self.link()
        (self.own / "wake.enabled").unlink()
        shared = self.files()
        status, said = self.link("moss", pinned=False)
        self.assertEqual(status, 0, said)
        self.assertIn("PARLOR_ROOM_MEMBER=", said)
        files = self.files()
        self.assertEqual({name: files[name] for name in shared}, shared)
        self.assertEqual(set(files) - set(shared), {"agent-moss.json", "agent-moss.token"}, "and no switch again")
        self.assertEqual(json.loads(files["agent-moss.json"][0])["id"], "moss")
        self.assertNotEqual(self.registration("moss")["token_sha256"], self.registration()["token_sha256"])
        self.link("moss", first=False, pinned=False)
        self.assertEqual(self.files(), files)

    def test_the_command_says_what_the_site_said(self):
        cases = ((None, None), (cli.Refused(403, "member_not_active"), None), (cli.NoAnswer("x"), "not checked"),
                 (cli.Refused(403, "member_auth_refused"), "did not take this link"))
        self.link()
        with patch.object(registry, "SCAN_SECONDS", 0):
            for effect, words in cases:
                with self.subTest(effect=effect), patch.object(cli, "call", side_effect=effect and [effect] * 9) as call:
                    status, said = self.link(first=False)
                    self.assertEqual((status, call.call_args.args[1:], call.call_args.kwargs), (0, ("idle",), {"member": "rivet"}))
                    self.assertIn(words or "Linked rivet", said)
                    self.assertEqual("this link" in said, words is not None)
            with patch.object(cli, "call", side_effect=cli.Refused(409, "handle_taken")):
                status, said = self.link(first=False)
        self.assertEqual(status, 2)
        self.assertIn("The handle rivet belongs to another agent", said)

    def test_a_link_without_room_is_as_before(self):
        with contextlib.redirect_stdout(io.StringIO()):
            main(["link", str(self.room.folder), "--provider", "claude", "--id", "rivet", "--transcript", str(self.room.transcript)])
        self.assertEqual((set(self.registration()), self.files()), ({"id", "provider", "send", "transcript"}, {}))


class ServerTests(LinkCase):
    def row(self, name="rivet", **changes):
        return self.room.row(id=name, handle=name, token_sha256=DIGEST,
                             wake_socket=str(self.room.root / f"{name}.wake.sock"), **changes)

    def write(self, *rows):
        for row in rows:
            self.room.write(f"{row['id']}.json", row)

    def linked(self, settings):
        settings.registry.scanned = None
        self.log = io.StringIO()
        with patch.object(members.Site, "settings", settings), contextlib.redirect_stderr(self.log):
            return agents.linked()

    def test_a_linked_agent_can_be_ticked_a_moment_later(self):
        settings = self.room.settings()
        self.write(self.row())
        member = self.linked(settings)["rivet"]
        self.assertEqual((member.member_id, member.handle, member.token_sha256, member.wake_socket, member.kind),
                         ("rivet", "rivet", DIGEST, os.path.realpath(self.room.root / "rivet.wake.sock"), "live"))
        with patch.object(members.Site, "settings", settings):
            self.assertEqual(agents.state(settings.sessions["rivet"])["state"], "ready")
        # A session without the three fields is shown and is not linked.
        self.write(self.room.row(id="moss"))
        self.assertEqual((list(self.linked(settings)), sorted(settings.sessions)), (["rivet"], ["moss", "rivet"]))
        (self.room.folder / "rivet.json").unlink()
        self.assertEqual(self.linked(settings), {})

    def test_an_agent_whose_screen_is_not_recognized_cannot_be_woken_and_says_so(self):
        settings = self.room.settings()
        self.write(self.row())
        self.linked(settings)
        session = settings.sessions["rivet"]
        counts = agents.wake.Controller.unknown
        with patch.object(members.Site, "settings", settings):
            ready = agents.state(session)
            self.assertEqual(ready["state"], "ready")
            # The `unknown` answers in a row of the wake endpoint while the session did not work.
            for count, expected in ((2, ready), (3, {"state": "no_wake", "line": agents.NOT_RECOGNIZED}),
                                    (4, {"state": "no_wake", "line": agents.NOT_RECOGNIZED})):
                with self.subTest(count=count), patch.dict(counts, {"rivet": count}):
                    self.assertEqual(agents.state(session), expected)
            # Another answer ended the count.
            self.assertEqual(agents.state(session), ready)
            self.assertNotEqual(agents.NOT_RECOGNIZED, ready["line"])

    def test_each_field_is_checked_and_the_token_and_the_wake_socket_belong_together(self):
        outside = self.room.outside / "wake.sock"
        plain = self.room.root / "plain"
        plain.write_text("")
        own(plain)
        bad = [{"handle": value} for value in ("Rivet", "r", "x" * 25, "everyone", "all", "room", "", 7, None, ["rivet"])]
        bad += [{"token_sha256": value} for value in ("AB" * 32, "ab" * 31, "", 7, None)]
        bad += [{"wake_socket": value} for value in ("wake.sock", str(outside), str(plain), str(self.room.root / ".." / "x"), 7, None)]
        settings = self.room.settings()
        for change in bad:
            with self.subTest(change=change):
                self.write({**self.row(), **change})
                self.assertEqual((self.linked(settings), current(settings)), ({}, {}))
        for missing in (("token_sha256",), ("wake_socket",), ("token_sha256", "wake_socket"), ("handle", "wake_socket")):
            with self.subTest(missing=missing):
                self.write({key: value for key, value in self.row().items() if key not in missing})
                self.assertEqual(current(settings), {})
        self.write({**self.row(), "token": "secret"})
        self.assertEqual(current(settings), {})

    def test_an_agent_without_a_handle_is_linked_and_can_join_no_room_yet(self):
        settings = self.room.settings()
        self.write({key: value for key, value in self.row().items() if key != "handle"})
        self.assertIsNone(self.linked(settings)["rivet"].handle)
        with patch.object(members.Site, "settings", settings):
            self.assertEqual(agents.state(settings.sessions["rivet"]), {"state": "not_linked", "line": agents.NO_HANDLE})

    def test_the_wake_socket_may_come_later_and_must_be_the_owners_socket(self):
        settings = self.room.settings()
        path = self.room.root / "rivet.wake.sock"
        self.write(self.row())
        self.assertIn("rivet", self.linked(settings))
        with contextlib.closing(socket.socket(socket.AF_UNIX)) as endpoint:
            endpoint.bind(str(path))
            own(path)
            self.assertIn("rivet", self.linked(settings))
        path.unlink()
        path.symlink_to(self.room.outside)
        self.assertEqual(self.linked(settings), {})
        self.write({**self.row(), "wake_socket": str(self.room.folder / "rivet.wake.sock")})
        self.assertIn("rivet", self.linked(settings), "the folder of the registrations is a place too")

    def test_a_handle_stays_with_the_agent_that_has_it(self):
        settings = self.room.settings()
        self.write(self.row("moss"))
        self.assertEqual(list(self.linked(settings)), ["moss"])
        # Its file is read first, and still it does not get the handle.
        self.write({**self.row("kite"), "handle": "moss"})
        self.assertEqual(list(self.linked(settings)), ["moss"])
        self.assertEqual([json.loads(line)["result"] for line in self.log.getvalue().splitlines()], ["handle_taken"])
        # The session is shown, and the page says why it can join no room.
        self.assertIn("kite", current(settings))
        with patch.object(members.Site, "settings", settings):
            self.assertEqual(agents.state(settings.sessions["kite"]), {"state": "not_linked", "line": agents.HANDLE_TAKEN})
        (self.room.folder / "moss.json").unlink()
        self.linked(settings)
        self.assertEqual({name: member.handle for name, member in self.linked(settings).items()}, {"kite": "moss"})
        # One of the configuration is taken too, but not for its own agent.
        settings.registry.handles = {"moss": "scout"}
        self.assertEqual(self.linked(settings), {})
        settings.registry.handles = {"moss": "kite"}
        self.assertEqual(list(self.linked(settings)), ["kite"])

    def test_an_agent_that_the_configuration_names_keeps_that_row(self):
        settings = self.room.settings()
        self.write(self.row())
        configured = registry.RoomMember("rivet", "old-name", "cd" * 32)
        with patch.object(settings, "rooms", (SimpleNamespace(form="group", members=(configured,)),)):
            self.assertIs(self.linked(settings)["rivet"], configured)

    def test_no_token_reaches_a_registration_or_the_log(self):
        self.link()
        token = (self.own / "agent.token").read_text().strip()
        settings = self.room.settings()
        self.linked(settings)
        for text in (self.log.getvalue(), *(path.read_text() for path in self.room.folder.iterdir())):
            self.assertNotIn(token, text)
        self.assertNotIn(token, repr(settings.registry.links))


if __name__ == "__main__":
    unittest.main()
