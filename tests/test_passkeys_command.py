"""The terminal in both modes of sign-in: `passkeys on`, `passkeys off`, `key` and `enroll-device`. All data is invented.

Who may run them is in tests/test_onboard_person.py, with real processes. Here the check for a person is not the subject.
"""

import contextlib
import http.server
import io
import json
import os
import re
import socket
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import passkey_api, passkeys_command
from parlor_room.access import MAX_PASSKEYS, Access, digest
from parlor_room.challenges import Pending
from parlor_room.first_setup import new_config
from parlor_room.main import is_loopback, main
from parlor_room.onboard.person import NoPerson
from parlor_room.passkey_verify import DEFAULT_OPENSSL
from parlor_room.server import Server
from parlor_room.sessions import Settings
from parlor_room.site_config import NO_OPENSSL, NO_PASSKEY_NAME
from passkey_keys import openssl_of_root

# In passkey mode an empty line stands above the link of `key`: the proof that it can print.
LINK = re.compile(r"\A\n?http://parlor\.localhost:8447/#(key|passkey)=(\S+)\n\Z")
FIELD = "key"  # The member of a request that holds the value of a link.
PROOFS = {"passkeys_missing": None, "openssl_proves": True, "page_answers": True}
ROOT = os.geteuid() == 0  # Root writes into every folder.


class FullDisk(io.StringIO):
    """An output that takes no byte. A write of nothing passes, as on a real full disk or a closed pipe."""

    def write(self, text):
        if text:
            raise OSError("no space")
        return 0


class OtherProgram(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"<title>Another program</title>")

    def log_message(self, *_):
        pass


class TerminalTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.site = Path(folder.name) / "site.json"
        self.site.write_text(json.dumps(new_config(self.site, 8447, None)))
        self.path = Path(folder.name) / "access" / "access.json"
        self.path.parent.mkdir(mode=0o700)
        self.addCleanup(self.path.parent.chmod, 0o700)
        self.access = Access(self.path)
        self.cookie = self.access.redeem(self.access.rotate())
        self.owner = self.access.principal(self.cookie).account_id
        self.values = []  # Each link value that a command printed.
        self.errors = ""

    def run_command(self, command, *more, answer="", out=None, **proofs):
        """Run the command on the site. Return its exit code, its output, its audit records and whether the access
        file changed. `answer` is what the person types; a proof that is named gets this result."""
        before = self.path.read_bytes() if self.path.exists() else None
        out, err = out or io.StringIO(), io.StringIO()
        code = 0
        with contextlib.ExitStack() as stack:
            for name, result in {**PROOFS, **proofs}.items():
                stack.enter_context(patch.object(passkeys_command, name, return_value=result))
            stack.enter_context(patch.object(passkeys_command, "_proved", set()))  # Each command is a new process.
            stack.enter_context(patch.object(passkeys_command, "_answers", {}))
            stack.enter_context(patch.object(passkeys_command, "need_person"))
            stack.enter_context(patch("parlor_room.main.need_person"))
            stack.enter_context(patch("sys.stdin", io.StringIO(answer)))
            stack.enter_context(contextlib.redirect_stdout(out))
            stack.enter_context(contextlib.redirect_stderr(err))
            try:
                main([*command.split(), str(self.site), *more])
            except SystemExit as exc:
                code = exc.code
        found = LINK.match(out.getvalue())
        if found:
            self.values.append(found[2])
        self.errors += err.getvalue()
        records = [json.loads(line) for line in err.getvalue().splitlines() if line.startswith("{")]
        after = self.path.read_bytes() if self.path.exists() else None
        return code, out.getvalue(), records, after != before

    def test_serve_says_once_that_passkeys_are_off_and_no_failure_stops_it(self):
        cases = [  # what is missing, a failure of the look, how often the line comes
            (None, None, 1),
            (NO_PASSKEY_NAME, None, 0),
            (None, OSError("no"), 0),
        ]
        for missing, failure, count in cases:
            with self.subTest(missing=missing, failure=failure):
                self.errors = ""
                # The first thing that `serve` does after the line.
                with patch("parlor_room.main.ClientSlots", side_effect=SystemExit(7)), \
                        patch.object(Access, "mode", side_effect=failure, return_value="link"):
                    code = self.run_command("serve", passkeys_missing=missing)[0]
                # "Passkeys are off" begins the sentences about what is missing too: none of them comes.
                self.assertEqual((code, self.errors.count("Passkeys are off"),
                                  self.errors.count("Turn them on: parlor-room passkeys on")), (7, count, count), self.errors)

    def stored(self):
        return json.loads(self.path.read_text(encoding="utf-8"))

    def link_row(self, out):
        """The stored row of the printed link, and the word before its value."""
        word, value = LINK.match(out).groups()
        return next(row for row in self.stored()["invitations"] if row["digest"] == digest(value)), word

    def make_passkey(self, out, ident, row=None, previous=None):
        """What the page does with a printed link, or with its row as the page saw it: store a proved passkey.
        Returns the cookie of its session."""
        row = row or self.link_row(out)[0]
        pending = Pending(credential=ident, key=None, link=row["digest"], account=row["account"],
                          revision=row["revision"], purpose=row["purpose"], link_row=row)
        judged = {"id": ident, "algorithm": -7, "key": {"x": "KEYX", "y": "KEYY"}, "count": 0,
                  "backup_eligible": True, "backed_up": True}
        return self.access.store_passkey(pending, judged, previous=previous)

    def passkeys_on(self):
        """The site in passkey mode with one passkey of the owner. Returns the cookie of its session."""
        code, out, _, _ = self.run_command("passkeys on")
        self.assertEqual(code, 0, self.errors)
        return self.make_passkey(out, "cred-0")

    def add_owner(self):
        self.access.change(lambda data: data["accounts"].append({"id": "moss", "label": "Moss", "role": "owner"}))

    def refused(self, command, *more, **options):
        """The command stops: status 1, nothing on standard output, one audit record, and the file as it was."""
        code, out, records, changed = self.run_command(command, *more, **options)
        self.assertEqual((code, out, changed, len(records)), (1, "", False, 1), self.errors)
        return records[0]["result"]

    def test_each_proof_of_passkeys_on_fails_alone_and_changes_nothing(self):
        def no_file():
            self.path.unlink()

        def closed_folder():
            self.path.parent.chmod(0o500)

        for what, prepare, proofs in (
                ("the name", None, {"passkeys_missing": NO_PASSKEY_NAME}),
                ("the signatures of openssl", None, {"openssl_proves": False}),
                ("the page at the canonical origin", None, {"page_answers": False}),
                *([] if ROOT else [("a file that cannot be written", closed_folder, {})]),
                ("two owners and no choice", self.add_owner, {}),
                ("no owner", no_file, {})):
            with self.subTest(what):
                if prepare:
                    prepare()
                self.assertEqual(self.refused("passkeys on", **proofs), "failed")
                self.assertGreater(len(self.errors.splitlines()[-1]), 20, "a sentence names the cure")
                self.path.parent.chmod(0o700)

    def test_a_disk_that_fills_during_the_proof_leaves_the_file(self):
        with patch("parlor_room.access.os.fsync", side_effect=[None, OSError("no space"), OSError("no space")]):
            self.assertEqual(self.refused("passkeys on"), "failed")
        self.assertTrue(self.access.allows(self.cookie))

    def test_only_the_page_of_this_program_at_the_canonical_origin_counts(self):
        with socket.create_server(("127.0.0.1", 0)) as free:
            port = free.getsockname()[1]
        config = new_config(self.site, port, None)
        settings = Settings(config)
        elsewhere = Settings({**config, "hosts": [f"127.0.0.1:{port}", f"other.localhost:{port}"],
                              "sign_in": {"name": "other.localhost"}})
        self.assertFalse(passkeys_command.page_answers(settings), "no server")
        for what, make, asked, expected in (
                ("the server of the site", lambda: Server(settings), settings, True),
                ("a server that does not know the name", lambda: Server(settings), elsewhere, False),
                ("another program", lambda: http.server.HTTPServer(("127.0.0.1", port), OtherProgram), settings, False)):
            with self.subTest(what), make() as server:
                threading.Thread(target=server.serve_forever, daemon=True).start()
                try:
                    self.assertEqual(passkeys_command.page_answers(asked), expected)
                finally:
                    server.shutdown()

    def test_passkeys_on_prints_the_one_link_that_changes_the_mode(self):
        self.add_owner()
        code, out, records, changed = self.run_command("passkeys on", "--account", self.owner)
        self.assertEqual((code, changed, [row["result"] for row in records]), (0, True, ["accepted"]), self.errors)
        row, word = self.link_row(out)
        self.assertEqual((row["purpose"], row["account"], word), ("mode-change", self.owner, "passkey"))
        self.assertEqual(self.stored()["sign_in"]["mode"], "link", "the link alone changes no mode")
        self.assertTrue(self.access.allows(self.cookie))
        self.assertTrue(self.access.allows(self.make_passkey(out, "cred-0")))
        self.assertEqual(self.stored()["sign_in"]["mode"], "passkey")
        self.assertEqual(self.refused("passkeys on"), "failed", "it is on already")

    def test_key_in_each_state(self):
        with self.subTest("link mode: no question, and every session ends as before"):
            code, out, _, _ = self.run_command("key")
            row, word = self.link_row(out)
            self.assertEqual((code, row["purpose"], word), (0, "session", "key"), self.errors)
            self.assertFalse(self.access.allows(self.cookie))

        session = self.passkeys_on()
        _, out, _, _ = self.run_command("enroll-device")
        row, word = self.link_row(out)
        self.assertEqual((row["purpose"], word), ("passkey", "passkey"), "the terminal stays a second way")
        self.make_passkey(out, "cred-1")
        self.add_owner()
        waiting = self.link_row(self.run_command("enroll-device", "--account", "moss")[1])[0]

        def held(account):
            return sum(row["account"] == account for row in self.stored()["passkeys"])

        for what, more, answer in (("the answer n", ("--account", self.owner), "n\n"),
                                   ("no answer", ("--account", self.owner), ""),
                                   ("two owners and no choice", (), "y\n")):
            with self.subTest(what):
                self.assertEqual(self.refused("key", *more, answer=answer), "failed" if answer == "y\n" else "cancelled")
        self.assertIn("2 passkeys", self.errors, "the question says what goes")
        for what, options in (("an output that takes nothing", {"out": FullDisk()}),
                              ("a site with no name for a passkey", {"passkeys_missing": NO_PASSKEY_NAME}),
                              ("no openssl", {"passkeys_missing": NO_OPENSSL.format(path=DEFAULT_OPENSSL)}),
                              ("an openssl that fails", {"openssl_proves": False})):
            with self.subTest(what):
                self.assertEqual(self.refused("key", "--account", self.owner, answer="y\n", **options), "failed")
        with self.subTest("enroll-device with an openssl that fails"):
            self.assertEqual(self.refused("enroll-device", "--account", self.owner, openssl_proves=False), "failed")
        with self.subTest("the mode changes while key runs"), patch.object(Access, "mode", return_value="link"):
            self.assertEqual(self.refused("key", "--account", self.owner), "failed")
        if not ROOT:
            with self.subTest("a file that cannot be written"):
                self.path.parent.chmod(0o500)
                self.assertEqual(self.refused("key", "--account", self.owner, answer="y\n"), "failed")
                self.path.parent.chmod(0o700)
        self.assertTrue(self.access.allows(session))

        with self.subTest("an owner with no passkey"):
            code, out, _, _ = self.run_command("key", "--account", "moss", answer="y\n")
            row, word = self.link_row(out)
            self.assertEqual((code, row["purpose"], row["account"], word), (0, "passkey", "moss", "passkey"), self.errors)
            self.assertIsNone(self.make_passkey(None, "cred-2", waiting), "the link from before has ended")
            self.assertEqual((held(self.owner), self.access.allows(session)), (2, True), "the other owner keeps all")

        with self.subTest("an owner with two passkeys"):
            code, out, records, _ = self.run_command("key", "--account", self.owner, answer="yes\n")
            row, word = self.link_row(out)
            self.assertEqual((code, row["purpose"], row["account"], word), (0, "passkey", self.owner, "passkey"))
            self.assertEqual([row["result"] for row in records], ["accepted"])
            self.assertEqual((held(self.owner), self.access.allows(session)), (0, False))
            self.assertEqual(len(self.stored()["invitations"]), 2, "the link of the other owner lives on")
            self.assertTrue(self.access.allows(self.make_passkey(out, "cred-3")))

        self.assertGreaterEqual(len(self.values), 6)
        for value in self.values:
            self.assertNotIn(value, self.errors, "no link in an audit record or a message")

    def test_passkeys_off_and_on_again(self):
        session = self.passkeys_on()
        self.assertEqual(self.refused("passkeys off", answer="n\n"), "cancelled")
        code, out, records, _ = self.run_command("passkeys off", answer="y\n")
        self.assertEqual((code, [row["result"] for row in records]), (0, ["accepted"]), self.errors)
        self.assertGreater(len(out), 20, "it says what that opens")
        self.assertEqual(self.stored()["sign_in"], {**self.stored()["sign_in"], "mode": "link", "by": "terminal"})
        self.assertEqual(self.refused("passkeys off", answer="y\n"), "failed", "it is off already")

        _, out, _, _ = self.run_command("enroll-device")
        row, word = self.link_row(out)
        self.assertEqual((row["purpose"], word), ("session", "key"))
        from_link = self.access.redeem(LINK.match(out)[2])
        self.assertTrue(self.access.allows(from_link))

        code, out, _, _ = self.run_command("passkeys on")
        self.assertEqual((code, self.link_row(out)[0]["purpose"]), (0, "mode-change"), self.errors)
        # The device that holds the kept passkey may make the new one.
        request = SimpleNamespace(body={FIELD: LINK.match(out)[2]}, peer="127.0.0.1",
                                  settings=Settings(json.loads(self.site.read_text())))
        offer = passkey_api.options(request, self.access).data
        self.assertEqual(offer["publicKey"]["excludeCredentials"], [])
        self.assertTrue(self.access.allows(self.make_passkey(out, "cred-9")))
        self.assertEqual(self.stored()["sign_in"]["mode"], "passkey")
        self.assertFalse(self.access.allows(from_link), "a session that has no passkey ends with the mode")
        self.assertTrue(self.access.allows(session), "a session that a passkey made stays")

    def test_full_owner_can_recover_from_emergency_link_mode(self):
        session = self.passkeys_on()
        for number in range(1, MAX_PASSKEYS):
            code, out, _, _ = self.run_command("enroll-device")
            self.assertEqual(code, 0, self.errors)
            session = self.make_passkey(out, f"cred-{number}", previous=session)
        self.assertTrue(self.access.allows(session))
        self.refused("passkeys off", answer="y\n")
        code, _, _, _ = self.run_command("passkeys off", "--emergency", answer="y\n")
        self.assertEqual((code, self.access.mode()), (0, "link"), self.errors)
        code, out, _, _ = self.run_command("enroll-device")
        self.assertEqual(code, 0, self.errors)
        from_link = self.access.redeem(LINK.match(out)[2])
        self.assertTrue(self.access.allows(from_link))

        self.refused("passkeys on")
        self.refused("passkeys on", "--reset-passkeys", answer="n\n")
        self.assertTrue(self.access.allows(session))
        self.assertTrue(self.access.allows(from_link))

        code, out, _, _ = self.run_command("passkeys on", "--reset-passkeys", answer="y\n")
        self.assertEqual((code, self.access.mode()), (0, "link"), self.errors)
        self.assertFalse(self.access.allows(session))
        self.assertTrue(self.access.allows(from_link))
        self.assertTrue(self.access.allows(self.make_passkey(out, "cred-new")))
        self.assertEqual(self.access.mode(), "passkey")
        self.assertEqual(self.access.account_passkeys(self.owner), ("cred-new",))
        self.assertFalse(self.access.allows(from_link))

    @staticmethod
    def forget_answers():
        passkeys_command._proved.clear()
        passkeys_command._answers.clear()

    def test_the_status_for_a_page_asks_for_no_person(self):
        settings = Settings(json.loads(self.site.read_text()))
        self.forget_answers()  # Another test of the same process can have left the path.
        self.addCleanup(self.forget_answers)
        for missing, proves, word in ((NO_PASSKEY_NAME, True, "name_needed"),
                                      (NO_OPENSSL.format(path=DEFAULT_OPENSSL), True, "openssl_needed"),
                                      (None, False, "openssl_needed"), (None, True, "ready")):
            self.forget_answers()
            with (self.subTest(word, missing=missing, proves=proves),
                  patch.object(passkeys_command, "need_person", side_effect=NoPerson("no person")),
                  patch.object(passkeys_command, "passkeys_missing", return_value=missing),
                  patch.object(passkeys_command, "openssl_proves", return_value=proves)):
                found, sentence = passkeys_command.readiness(settings)
                self.assertEqual((found, sentence is None), (word, word == "ready"))

    def test_requests_at_one_moment_share_one_look_at_each_path(self):
        self.forget_answers()
        self.addCleanup(self.forget_answers)
        config = json.loads(self.site.read_text())
        other = "/nonexistent/openssl"
        sites = [Settings(config), Settings({**config, "sign_in": {**config["sign_in"], "openssl": other}})]
        looked = []

        def slow_look(path):
            looked.append(path)
            time.sleep(0.1)  # The other requests come while this one still looks.
            return path != other

        with (patch("parlor_room.site_config.openssl_is_fit", side_effect=slow_look),
              patch.object(passkeys_command, "openssl_proves", return_value=True),
              ThreadPoolExecutor(6) as pool):
            answers = list(pool.map(passkeys_command.readiness, sites * 3))
        self.assertEqual([word for word, _ in answers], ["ready", "openssl_needed"] * 3)
        self.assertEqual(sorted(looked), sorted([DEFAULT_OPENSSL, other]))

    def test_the_known_signatures_and_the_local_names(self):
        with openssl_of_root(), contextlib.redirect_stderr(io.StringIO()):  # A refusal leaves its audit record.
            self.assertFalse(passkeys_command.openssl_proves("/nonexistent/openssl"))
            if Path(DEFAULT_OPENSSL).is_file() and os.path.isdir("/dev/fd"):  # As tests/test_passkey_verify.py asks.
                self.assertTrue(passkeys_command.openssl_proves(DEFAULT_OPENSSL))
        for host, local in (("parlor.localhost:8447", True), ("localhost", True), ("127.0.0.1:8447", True),
                            ("[::1]:8447", True), ("localhost.example.net", False), ("room.test:8447", False)):
            with self.subTest(host):
                self.assertEqual(is_loopback(host), local)


if __name__ == "__main__":
    unittest.main()
