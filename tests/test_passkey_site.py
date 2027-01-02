"""The whole way of a user of passkeys, over the real server, access file and `openssl`. All people are invented."""

import argparse
import contextlib
import io
import json
import secrets
import shutil
import socket
import time
import unittest
from dataclasses import replace
from unittest.mock import patch

from parlor_room import challenges, passkeys_command, registry, server
from parlor_room.access import SESSION_SECONDS, digest, public_id
from parlor_room.onboard import powers
from parlor_room.passkey_verify import DEFAULT_OPENSSL
from passkey_site import HOST, OPTIONS, PasskeySite
from test_agent_tokens import TapCase, open_gate
from test_registry import OWNER, Room

ALLOW, LINK, ADD, REMOVE = "/api/agents/allow", "/api/accounts/link", "/api/devices/link", "/api/passkeys/remove"


@unittest.skipUnless(shutil.which(DEFAULT_OPENSSL), "requires openssl")
class Agents(PasskeySite):
    """A site that agents can ask to join."""

    link_agent = TapCase.link

    def config(self, folder):
        self.room = Room(send=True, max_sessions=8)
        self.addCleanup(self.room.temp.cleanup)
        return {**super().config(folder), "schema": 1, "registrations": [self.room.grant]}

    def setUp(self):
        for owner, name, value in ((powers, "own_account", lambda: OWNER), (powers, "CHECK_SECONDS", 0),
                                   (registry, "SCAN_SECONDS", 0), (challenges, "PEER_LIMIT", 1000),
                                   (server, "STREAM_POLL_SECONDS", 0.05)):
            self.enterContext(patch.object(owner, name, value))
        super().setUp()
        open_gate(self, self.room)


class PasskeyStoryTests(Agents):
    def command(self, switch, answer=""):
        """`parlor-room passkeys on|off`, by a person: its exit status and what it printed."""
        out = io.StringIO()
        with patch.object(passkeys_command, "need_person"), patch("sys.stdin", io.StringIO(answer)), \
                contextlib.redirect_stdout(out):
            status = passkeys_command.run(argparse.Namespace(switch=switch, account=None), self.settings)
        return status, out.getvalue().strip()

    def version_2_file(self, role):
        """A file from before 0.4 with two people, each signed in. Returns their cookies."""
        now, cookies = int(time.time()), {name: secrets.token_urlsafe(32) for name in ("kite", "moss")}
        self.access.path.write_text(json.dumps({"schema": 2, "invitations": [], "accounts": [
            {"id": name, "label": name.title(), "role": role if name == "kite" else "viewer", "enabled": True,
             "revision": 1, "mail": []} for name in cookies], "devices": [
                 {"id": f"d-{name}", "account": name, "revision": 1, "digest": digest(cookie), "issued": now,
                  "expires": now + SESSION_SECONDS, "last_used_day": time.strftime("%Y-%m-%d", time.gmtime(now))}
                 for name, cookie in cookies.items()]}))
        return cookies

    def me(self, cookie):
        return self.call("/api/me", cookie=cookie, method="GET")[:2]

    def act(self, path, data, who):
        """An act of `who`, a list of device and cookie, with the touch that the site asks for."""
        _, proof = self.touch_for(path, data, who[1], who[0])
        status, body, fresh, _ = self.call(path, data, cookie=who[1], touch=proof)
        self.assertEqual(status, 200, body)
        who[1] = fresh or who[1]
        return body

    def new_device(self, answer, account, number, second_key=False):
        """Open the link of `answer` on a new device and make its passkey: the link, and who is signed in there."""
        link = answer["link"].partition("#passkey=")[2]
        device = self.device(account=account, number=number, second_key=second_key)
        status, _, cookie, _ = self.enroll_with_link(link, device)
        self.assertEqual(status, 200)
        return link, [device, cookie]

    def passkey_of(self, who):
        return public_id(self.access.session_passkey(who[1]))

    def test_from_a_version_2_file_to_passkeys_and_back(self):
        place = socket.create_connection
        running = patch.object(passkeys_command.socket, "create_connection",
                               lambda address, **options: place(("127.0.0.1", self.server.server_port), **options))

        # 1. A version-2 file is in link mode. Each proof of `passkeys on` that fails changes no byte.
        cookies = self.version_2_file("owner")
        self.assertEqual(self.me(cookies["kite"])[0], 200)
        site, sign_in = self.settings.site, self.settings.site.sign_in
        closed = patch.object(passkeys_command.socket, "create_connection", side_effect=ConnectionRefusedError)
        broken = {
            "name": [running, patch.object(self.settings, "site", replace(site, sign_in=None))],
            "openssl": [running, patch.object(self.settings, "site", replace(
                site, sign_in=replace(sign_in, openssl="/nonexistent/openssl")))],
            "owner": [running],
            "server": [closed],
        }
        for proof, patches in broken.items():
            with self.subTest(proof):
                cookies = self.version_2_file("viewer" if proof == "owner" else "owner")
                before = self.access.path.read_bytes()
                with contextlib.ExitStack() as stack:
                    for one in patches:
                        stack.enter_context(one)
                    self.assertEqual(self.command("on"), (1, ""))
                self.assertEqual(self.access.path.read_bytes(), before)

        # 2. The mode-change link: the first passkey and its proof turn passkeys on.
        cookies = self.version_2_file("owner")
        row = next(row for row in self.access.read()["devices"] if row["account"] == "moss")
        with running:
            status, line = self.command("on")
        self.assertEqual((status, self.access.mode()), (0, "link"))
        phone = self.new_device({"link": line}, "kite", 1)[1]
        self.assertEqual((self.access.mode(), self.me(cookies["kite"])[0]), ("passkey", 401))
        self.assertEqual(self.me(cookies["moss"])[0], 401)  # That write ends the sign-in of the second person too.
        # A file can still hold such a session, as one written before 0.5 does: put it back. It reads and gives nothing.
        self.access.change(lambda data: data["devices"].append(row))
        self.assertEqual(self.me(cookies["moss"])[0], 200)
        status, body = self.call(ADD, {}, cookie=cookies["moss"])[:2]
        self.assertEqual((status, body["error"]), (403, "passkey_needed"))

        # 3. "Add a device": one touch, a link that works once, a second passkey.
        used, laptop = self.new_device(self.act(ADD, {}, phone), "kite", 2, True)
        self.assertEqual(self.call(OPTIONS, {"key": used})[0], 401)

        # 4. One touch allows two agents. A copy of the cookie alone gives nothing, and dies at the next touch.
        for name in ("rivet", "scout", "wren"):
            self.link_agent(name, transcript=str(self.room.make_transcript(f"{name}.jsonl")))
        self.act(ALLOW, {"agents": [{"agent": name, "handle": name, "write": True, "wake": True}
                                    for name in ("rivet", "scout")]}, phone)
        states = lambda: {name: tap.state for name, tap in self.settings.powers.look().taps.items()}
        self.assertEqual((states()["rivet"], states()["scout"]), ("allowed", "allowed"))
        copy, before = phone[1], (self.access.path.read_bytes(), states())
        for path, data in ((ALLOW, {"agent": "wren", "handle": "wren", "write": True, "wake": True}),
                           (LINK, {"account": "moss"}), (REMOVE, {"passkey": self.passkey_of(laptop)})):
            status, body = self.call(path, data, cookie=copy)[:2]
            self.assertEqual((status, body["error"]), (401, "touch_needed"), path)
        self.assertEqual((self.access.path.read_bytes(), states()), before)

        # 5. A sign-in link for the second person: the first passkey ends the old cookie. (Its touch kills the copy.)
        answer = self.act(LINK, {"account": "moss"}, phone)
        self.assertEqual(self.me(copy)[0], 401)
        _, moss = self.new_device(answer, "moss", 3)
        self.assertEqual((self.me(moss[1])[0], self.me(cookies["moss"])[0]), (200, 401))

        # 6. A removed passkey: its session ends and its stream closes. The other devices go on.
        _, tablet = self.new_device(self.act(ADD, {}, laptop), "kite", 4)
        connection = socket.create_connection(("127.0.0.1", self.server.server_port), timeout=10)
        self.addCleanup(connection.close)
        connection.sendall(f"GET /api/events?session=rivet HTTP/1.1\r\nHost: {HOST}\r\n"
                           f"Cookie: parlor_room_operator={tablet[1]}\r\n\r\n".encode())
        stream = connection.makefile("rb")
        self.addCleanup(stream.close)  # The socket stays open while either of the two holds it.
        self.assertIn(b"200", stream.readline())
        while not stream.readline().startswith(b"data: "):
            pass
        self.act(REMOVE, {"passkey": self.passkey_of(tablet)}, phone)
        stream.read()  # It ends; a stream that stays open runs into the time limit of the socket.
        self.assertEqual([self.me(who[1])[0] for who in (tablet, phone, laptop)], [401, 200, 200])

        # 7. The lost phone. It made the laptop's link and Moss's, and it changes Moss before it is lost.
        role = lambda: next(row["role"] for row in self.access.read()["accounts"] if row["id"] == "moss")
        self.act("/api/accounts/update", {"account": "moss", "revision": 1, "role": "operator"}, phone)
        lost = self.act("/api/passkeys/lost", {"passkey": self.passkey_of(phone)}, laptop)
        self.assertEqual(self.me(phone[1])[0], 401)
        found = {(row["kind"], row["account"], row["removable"], row["this"]): row["id"] for row in lost["entries"]}
        theirs, change = found[("passkey", "moss", False, False)], found[("account", "moss", True, False)]
        self.assertIn(("passkey", "kite", False, True), found)  # The one in use here is now the only one.
        # The only passkey of Moss has no tick. Sent all the same, it is refused, and nothing else goes with it.
        wanted = {"report": lost["report"], "remove": [theirs, change]}
        _, proof = self.touch_for("/api/passkeys/lost/clean", wanted, laptop[1], laptop[0])
        status, body, fresh, _ = self.call("/api/passkeys/lost/clean", wanted, cookie=laptop[1], touch=proof)
        self.assertEqual((status, body["error"], role()), (409, "last_passkey", "operator"))
        laptop[1] = fresh or laptop[1]
        self.act("/api/passkeys/lost/clean", {**wanted, "remove": [change]}, laptop)
        passkeys = lambda: sorted(row["account"] for row in self.access.read()["passkeys"])
        self.assertEqual((role(), passkeys()), ("viewer", ["kite", "moss"]))

        out = io.StringIO()
        with patch("sys.stdin", io.StringIO("y\n")), contextlib.redirect_stdout(out):
            value, word = passkeys_command.terminal_link(self.settings, True, None)
        self.assertIn("This removes Kite's 1 passkey and signs Kite out everywhere.", self.log.getvalue())
        self.assertEqual((word, self.me(laptop[1])[0], passkeys()), ("passkey", 401, ["moss"]))
        _, again = self.new_device({"link": f"#passkey={value}"}, "kite", 5)
        self.assertEqual(self.me(again[1])[0], 200)

        # 8. `passkeys off`: a session link signs in, and no act asks for a touch.
        self.assertEqual(self.command("off", "y\n")[0], 0)
        status, _, cookie, _ = self.call("/api/enroll", {"key": self.access.issue(account="kite")})
        self.assertEqual(status, 200)
        status, body = self.call(ALLOW, {"agent": "wren", "handle": "wren", "write": True, "wake": True},
                                 cookie=cookie)[:2]
        self.assertEqual((status, states()["wren"]), (200, "allowed"), body)


@unittest.skipUnless(shutil.which(DEFAULT_OPENSSL), "requires openssl")
class OptionsWhereTheFileCannotSay(PasskeySite):
    """What the options of a sign-in answer where the site has no mode to say: the access file is damaged, or it is
    not private, so that no word of it is trusted.

    The page offers the passkey sign-in only where the site says `passkey`: it reads 409 `link_mode` as "no passkey
    here" and keeps the words of a link (parlor_room/web/access/sign-in.js, `isPassing`). Neither may answer as a
    refusal of a passkey, which the page would draw as "That passkey is not known here."."""

    def record_of_the_last(self):
        """The audit record of the last request of the options."""
        return next(row for row in reversed(self.records()) if row["action"] == "passkey_options")

    def test_no_passkey_is_offered_where_the_mode_cannot_be_had(self):
        # A new site is in link mode, and the file says so.
        self.assertEqual((self.access.mode(), self.access.private()), ("link", True))
        status, body = self.call(OPTIONS, {})[:2]
        self.assertEqual((status, body), (409, {"error": "link_mode"}))
        record = self.record_of_the_last()
        self.assertEqual((record["result"], record["code"]), ("refused", "link_mode"))

        self.turn_on()
        status, body = self.call(OPTIONS, {})[:2]
        self.assertEqual((status, body["purpose"]), (200, "sign-in"))

        whole = self.access.path.read_bytes()
        for name, content in (("half of the JSON", whole[:len(whole) // 2]),
                              ("not JSON at all", b'{"accounts": ['),
                              ("a record with no mode", b'{"schema": 3}')):
            with self.subTest(name):
                self.access.path.write_bytes(content)
                self.assertIsNone(self.access.mode())
                status, body = self.call(OPTIONS, {})[:2]
                self.assertEqual((status, body), (409, {"error": "link_mode"}), name)
                record = self.record_of_the_last()
                self.assertEqual((record["result"], record["code"]), ("refused", "mode"), name)
                # The answer reads the file and writes no byte of it: only `parlor-room key` repairs it.
                self.assertEqual(self.access.path.read_bytes(), content, name)

        # The other cause of a mode that cannot be had: a folder that others can write admits nobody, so the mode is
        # never asked for. The answer is the same, and the file is the one the site cannot trust.
        self.access.path.parent.chmod(0o777)
        self.addCleanup(self.access.path.parent.chmod, 0o700)
        self.assertIs(self.access.private(), False)
        status, body = self.call(OPTIONS, {})[:2]
        self.assertEqual((status, body), (409, {"error": "link_mode"}))
        record = self.record_of_the_last()
        self.assertEqual((record["result"], record["code"]), ("refused", "mode"))


if __name__ == "__main__":
    unittest.main()
