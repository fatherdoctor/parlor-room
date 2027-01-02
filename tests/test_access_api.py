"""The routes of the people and their devices, over the fake access file: who is shown what, who may change what,
and what a refused change leaves as it was. All people and devices are invented."""

import contextlib
import copy
import io
import json
import secrets
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import parlor_room.audit as records
from parlor_room import access_api, passkeys_command, routes
from parlor_room.access import MAX_MADE, Access, digest, public_id
from parlor_room.challenges import Pending
from parlor_room.passkey_verify import DEFAULT_OPENSSL
from parlor_room.sessions import Settings
from parlor_room.site_config import NO_OPENSSL, NO_PASSKEY_NAME
from v03_fakes import ISSUED, FakeAccess

ME = "/api/me"
ACCOUNTS = "/api/accounts"
UPDATE = "/api/accounts/update"
REVOKE = "/api/devices/revoke"
LINK = "/api/devices/link"
SIGNED_OUT = (401, {"error": "Open a one-time Parlor Room link"})
GARDEN = {"id": "box-1", "label": "Garden"}


def person(name, role):
    return {"id": name.lower(), "label": name, "role": role, "enabled": True, "mail": [], "revision": 1}


class AccessApiTests(unittest.TestCase):
    def setUp(self):
        self.start()

    def start(self, *accounts):
        """A site with one device for each person. Without accounts: one owner, one operator and one viewer."""
        accounts = accounts or (person("Kite", "owner"), person("Moss", "operator"), person("Pebble", "viewer"))
        self.access = FakeAccess(accounts)
        self.values = {account["id"]: self.access.sign_in(account["id"]) for account in accounts}
        self.answers = []

    def request(self, who, body=None):
        """What the server hands to a handler. `who` is a person, or the cookie value of a device."""
        return routes.Request(settings=SimpleNamespace(access=self.access), query={}, body=body,
                              device=routes.Device(self.access, self.values.get(who, who)))

    def send(self, path, request):
        response = access_api.ROUTES["GET" if request.body is None else "POST", path].handler(request)
        self.answers.append(response)
        return response

    def call(self, path, who, body=None):
        response = self.send(path, self.request(who, body))
        return response.code, response.data

    def device_id(self, who):
        return self.access.principal(self.values.get(who, who)).device_id

    def account(self, account_id):
        return next(row for row in self.access.accounts()["accounts"] if row["id"] == account_id)

    def written(self, path, response):
        """The line that the action history gets for an answer, with the check that refuses an unknown field."""
        log = io.StringIO()
        with patch.object(records, "_STRICT_FIELDS", True), contextlib.redirect_stderr(log):
            records.audit(access_api.ROUTES["POST", path].action, "accepted", **response.audit)
        return log.getvalue()

    def test_each_person_is_told_who_they_are_and_which_devices_are_theirs(self):
        for who, label, role in (("kite", "Kite", "owner"), ("moss", "Moss", "operator"), ("pebble", "Pebble", "viewer")):
            with self.subTest(role=role):
                second = self.access.sign_in(who)
                code, answer = self.call(ME, who)
                self.assertEqual(code, 200)
                self.assertEqual({key: answer[key] for key in ("account", "label", "role", "capabilities", "mail",
                                                               "mode", "has_passkey", "passkeys", "passkey_status")},
                                 {"account": who, "label": label, "role": role,
                                  "capabilities": list(routes.capabilities(role)), "mail": [],
                                  "mode": "link", "has_passkey": False, "passkeys": [],
                                  "passkey_status": "name_needed"})
                self.assertEqual({device["id"]: device["this"] for device in answer["devices"]},
                                 {self.device_id(who): True, self.device_id(second): False})
                for device in answer["devices"]:
                    self.assertEqual((device["issued"], device["last_used_day"]), (ISSUED, "2026-12-20"))
                    # A sign-in with a link, from before a device had a name.
                    self.assertEqual((device["name"], device["kind"], device["passkey"]), (None, None, None))
        self.assertEqual(self.call(ME, "x" * 43), SIGNED_OUT)

    def test_an_owner_is_shown_everybody_and_nobody_else_is(self):
        code, answer = self.call(ACCOUNTS, "kite")
        self.assertEqual(code, 200)
        self.assertEqual([{key: value for key, value in account.items() if key != "devices"}
                          for account in answer["accounts"]], self.access.accounts()["accounts"])
        own = {who: self.device_id(who) for who in self.values}
        self.assertEqual({account["id"]: [device["id"] for device in account["devices"]]
                          for account in answer["accounts"]}, {who: [device] for who, device in own.items()})
        self.assertEqual({device["account"]: device["id"] for device in answer["devices"]}, own)
        self.assertEqual((answer["mail"], answer["can_add"]), ([], False))
        for who in ("moss", "pebble"):
            with self.subTest(who=who):
                self.assertEqual(self.call(ACCOUNTS, who)[0], 403)
        self.assertEqual(self.call(ACCOUNTS, "x" * 43), SIGNED_OUT)

    def test_a_change_is_kept_and_all_but_a_label_ends_the_devices_of_that_person(self):
        cases = (
            ("a label", {"label": "Scout"}, 0),
            ("a label of the full length", {"label": "a" * 60}, 0),
            ("a role", {"role": "viewer"}, 1),
            ("the role that is there", {"role": "operator"}, 0),
            ("access off", {"enabled": False}, 1),
            ("a grant", {"mail": ["box-1"]}, 1),
            ("a label and a role", {"label": "Scout", "role": "owner"}, 1),
        )
        for name, change, step in cases:
            with self.subTest(name), patch.object(access_api, "mail_pairs", return_value=[GARDEN]):
                self.start()
                moss_device = self.device_id("moss")
                code, answer = self.call(UPDATE, "kite", {"account": "moss", "revision": 1, **change})
                self.assertEqual((code, answer["revision"]), (200, 1 + step))
                self.assertEqual(self.account("moss"), {**person("Moss", "operator"), **change, "revision": 1 + step})
                self.assertEqual(self.call(ME, "moss")[0], 401 if step else 200)
                self.assertEqual(self.call(ME, "pebble")[0], 200)
                listed = self.call(ACCOUNTS, "kite")[1]
                moss_devices = next(row["devices"] for row in listed["accounts"] if row["id"] == "moss")
                self.assertEqual([device["id"] for device in moss_devices], [] if step else [moss_device])
                self.assertEqual(any(device["id"] == moss_device for device in listed["devices"]), not step)

    def test_a_grant_shows_only_while_the_host_names_the_pair(self):
        with patch.object(access_api, "mail_pairs", return_value=[GARDEN]):
            self.assertEqual(self.call(UPDATE, "kite", {"account": "moss", "revision": 1, "mail": ["box-1"]})[0], 200)
            self.values["moss"] = self.access.sign_in("moss")
            me_answer = self.call(ME, "moss")[1]
            self.assertEqual(me_answer["mail"], [GARDEN])
            self.assertEqual([device["id"] for device in me_answer["devices"]], [self.device_id("moss")])
            self.assertEqual(self.call(ACCOUNTS, "kite")[1]["mail"], [GARDEN])
        # The site of today names no pair.
        self.assertEqual(self.call(ME, "moss")[1]["mail"], [])
        self.assertEqual(self.call(ACCOUNTS, "kite")[1]["mail"], [])
        # The grant can be taken away, and not given again.
        self.assertEqual(self.call(UPDATE, "kite", {"account": "moss", "revision": 2, "mail": []})[0], 200)
        self.assertEqual(self.call(UPDATE, "kite", {"account": "moss", "revision": 3, "mail": ["box-1"]})[0], 422)

    def test_a_refused_change_changes_nothing(self):
        moss = {"account": "moss", "revision": 1}
        kite = {"account": "kite", "revision": 1}
        # The error word is given where the page tells the cases apart.
        cases = (
            ("an old revision", "kite", {**moss, "revision": 0, "role": "viewer"}, 409, "stale"),
            ("a revision that is ahead", "kite", {**moss, "revision": 2, "label": "Scout"}, 409, "stale"),
            ("an operator who promotes himself", "moss", {**moss, "role": "owner"}, 403, None),
            ("a viewer who names another person", "pebble", {**moss, "label": "Scout"}, 403, None),
            ("the last owner turned off", "kite", {**kite, "enabled": False}, 409, "last_owner"),
            ("the last owner demoted", "kite", {**kite, "role": "operator"}, 409, "last_owner"),
            ("an unknown role", "kite", {**moss, "role": "admin"}, 422, None),
            ("a role in other letters", "kite", {**moss, "role": "Owner"}, 422, None),
            ("a pair that the host does not name", "kite", {**moss, "mail": ["box-1"]}, 422, None),
            ("a pair that is no text", "kite", {**moss, "mail": [1]}, 422, None),
            ("an unknown key", "kite", {**moss, "role": "viewer", "color": "red"}, 422, None),
            ("nothing to change", "kite", moss, 422, None),
            ("an empty label", "kite", {**moss, "label": ""}, 422, None),
            ("a label of spaces", "kite", {**moss, "label": "   "}, 422, None),
            ("a label that is too long", "kite", {**moss, "label": "a" * 61}, 422, None),
            ("a label with a line break", "kite", {**moss, "label": "Scout\nRivet"}, 422, None),
            ("a label that is no text", "kite", {**moss, "label": 7}, 422, None),
            ("a flag that is no flag", "kite", {**moss, "enabled": 0}, 422, None),
            ("a revision that is no number", "kite", {**moss, "revision": "1", "role": "viewer"}, 422, None),
            ("no revision", "kite", {"account": "moss", "role": "viewer"}, 422, None),
            ("an unknown account", "kite", {"account": "scout", "revision": 1, "role": "viewer"}, 404, None),
            ("a body that is no object", "kite", ["moss"], 422, None),
            ("a signed-out caller with a bad body", "x" * 43, ["moss"], 401, None),
            ("an operator with a bad body", "moss", ["moss"], 403, None),
        )
        before = copy.deepcopy(self.access.record)
        for name, who, body, code, error in cases:
            with self.subTest(name):
                answer = self.call(UPDATE, who, body)
                self.assertEqual(answer[0], code)
                if error:
                    self.assertEqual(answer[1], {"error": error})
                self.assertEqual(self.access.record, before)

    def test_a_person_who_was_demoted_in_between_changes_and_reads_nothing(self):
        bodies = {UPDATE: {"account": "moss", "revision": 1, "role": "owner"}, REVOKE: None, ACCOUNTS: None, ME: None}
        # With a new revision the device is gone. With the old one only the role of the record is lower.
        for revision, codes in ((2, {UPDATE: 401, REVOKE: 401, ACCOUNTS: 401, ME: 401}),
                                (1, {UPDATE: 403, REVOKE: 404, ACCOUNTS: 403, ME: 200})):
            self.start(person("Kite", "owner"), person("Rivet", "owner"), person("Moss", "operator"))
            bodies[REVOKE] = {"device": self.device_id("moss")}
            # Each request passed the checks of the server while Kite was an owner.
            requests = {path: self.request("kite", body) for path, body in bodies.items()}
            self.assertEqual({request.device.role for request in requests.values()}, {"owner"})
            self.access.change(lambda record: record["accounts"][0].update(role="operator", revision=revision))
            before = copy.deepcopy(self.access.record)
            for path, request in requests.items():
                with self.subTest(path=path, revision=revision):
                    self.assertEqual(self.send(path, request).code, codes[path])
                    self.assertEqual(self.access.record, before)

    def test_a_device_is_revoked_by_its_person_or_by_an_owner(self):
        cases = (
            ("one's own as viewer", "pebble", "spare", 200),
            ("the one that asks", "pebble", "pebble", 200),
            ("of another person as owner", "kite", "moss", 200),
            ("of another person as operator", "moss", "pebble", 404),
            ("of another person as viewer", "pebble", "moss", 404),
            ("of the owner as operator", "moss", "kite", 404),
            ("no device", "moss", "none", 404),
            ("no text", "moss", "number", 404),
            ("no object", "moss", "list", 404),
        )
        for name, who, target, code in cases:
            with self.subTest(name):
                self.start()
                ids = {key: self.device_id(key) for key in self.values}
                ids.update(spare=self.device_id(self.access.sign_in("pebble")), none=secrets.token_hex(6), number=7)
                unknown = self.call(REVOKE, who, {"device": secrets.token_hex(6)})
                before = {device["id"] for device in self.access.accounts()["devices"]}
                answer = self.call(REVOKE, who, ["moss"] if target == "list" else {"device": ids[target]})
                after = {device["id"] for device in self.access.accounts()["devices"]}
                self.assertEqual(answer[0], code)
                if code == 200:
                    # Only that one: every other device stays signed in.
                    self.assertEqual(before - after, {ids[target]})
                else:
                    self.assertEqual((answer, after), (unknown, before))

    def test_each_change_names_its_subject_in_the_action_history(self):
        moss = {"account": "moss", "revision": 1}
        cases = (
            ("a role", UPDATE, {**moss, "role": "viewer"},
             {"subject_id": "moss", "old_role": "operator", "new_role": "viewer"}),
            ("a label", UPDATE, {**moss, "label": "Scout"}, {"subject_id": "moss"}),
            ("access off", UPDATE, {**moss, "enabled": False}, {"subject_id": "moss"}),
            ("a refused change", UPDATE, {"account": "kite", "revision": 1, "enabled": False}, {"subject_id": "kite"}),
            ("a device", REVOKE, None, {"subject_id": "moss"}),
        )
        for name, path, body, expected in cases:
            with self.subTest(name):
                self.start()
                device = self.device_id("moss")
                response = self.send(path, self.request("kite", body or {"device": device}))
                line = self.written(path, response)
                record = json.loads(line)
                self.assertEqual({key: record.get(key) for key in ("subject_id", "old_role", "new_role")},
                                 {"subject_id": None, "old_role": None, "new_role": None, **expected})
                if path == REVOKE:
                    self.assertEqual(record["device_id"], device)
                self.assertNotIn("Scout", line)
                self.assertNotIn("Moss", line)
                for row in self.access.record["devices"]:
                    self.assertNotIn(row["digest"], line)

    def test_no_answer_holds_a_digest_a_link_or_a_cookie(self):
        link = secrets.token_urlsafe(32)
        self.access.record["invitations"].append(
            {"account": "moss", "revision": 1, "digest": digest(link), "expires": ISSUED + 600})
        hidden = [link, digest(link), *self.values.values(), *(digest(value) for value in self.values.values())]
        moss = {"account": "moss", "revision": 1}
        for who in self.values:
            self.call(ME, who)
            self.call(ACCOUNTS, who)
            self.call(UPDATE, who, {**moss, "revision": 0, "role": "viewer"})
            self.call(UPDATE, who, {**moss, "label": "Scout"})
            self.call(REVOKE, who, {"device": secrets.token_hex(6)})
            self.call(ACCOUNTS, who, {"label": "Juniper"})
        self.call(REVOKE, "kite", {"device": self.device_id("pebble")})
        self.call(UPDATE, "kite", {**moss, "role": "viewer"})
        self.call(ME, "moss")
        self.assertEqual({response.code for response in self.answers}, {200, 401, 403, 404, 409, 503})
        text = json.dumps([[response.code, response.data, response.audit] for response in self.answers])
        for value in hidden:
            self.assertNotIn(value, text)
        for word in ("digest", "expires", "invitation"):
            self.assertNotIn(word, text)

    def test_making_an_account_still_refuses(self):
        before = copy.deepcopy(self.access.record)
        for who in self.values:
            with self.subTest(who=who):
                self.assertEqual(self.call(ACCOUNTS, who, {"label": "Juniper"}), (503, {"error": "not_built"}))
        self.assertEqual(self.access.record, before)
        self.assertIs(self.call(ACCOUNTS, "kite")[1]["can_add"], False)

    @staticmethod
    def forget_answers():
        passkeys_command._proved.clear()
        passkeys_command._answers.clear()

    def link_mode_request(self):
        """A request of Kite on a site whose configuration has a name for passkeys."""
        folder = self.enterContext(tempfile.TemporaryDirectory())
        settings = Settings({
            "bind": "127.0.0.1", "port": 0, "hosts": ["parlor.localhost:8447"],
            "clients": ["127.0.0.1/32"], "sign_in": {"name": "parlor.localhost"},
            "access_file": str(Path(folder) / "access.json"), "sessions": [],
        })
        settings.access = self.access
        return routes.Request(settings=settings, query={}, body=None,
                              device=routes.Device(self.access, self.values["kite"]))

    def test_me_reports_passkey_status_in_link_mode(self):
        self.addCleanup(self.forget_answers)
        request = self.link_mode_request()
        for missing, proves, expected in (
                (NO_PASSKEY_NAME, True, "name_needed"),
                (NO_OPENSSL.format(path=DEFAULT_OPENSSL), True, "openssl_needed"),
                (None, False, "openssl_needed"),
                (None, True, "ready")):
            self.forget_answers()
            with (self.subTest(expected=expected, missing=missing, proves=proves),
                  patch.object(passkeys_command, "passkeys_missing", return_value=missing),
                  patch.object(passkeys_command, "openssl_proves", return_value=proves)):
                response = self.send(ME, request)
                self.assertEqual((response.code, response.data["mode"], response.data["passkey_status"]),
                                 (200, "link", expected))

    def test_two_requests_close_together_start_openssl_once(self):
        self.addCleanup(self.forget_answers)
        request = self.link_mode_request()
        for fit, proves, expected in ((True, True, "ready"), (True, False, "openssl_needed"),
                                      (False, True, "openssl_needed")):
            self.forget_answers()
            with (self.subTest(fit=fit, proves=proves),
                  patch("parlor_room.site_config.openssl_is_fit", return_value=fit) as version,
                  patch.object(passkeys_command, "openssl_proves", return_value=proves) as proof):
                found = [self.send(ME, request).data["passkey_status"] for _ in range(2)]
                self.assertEqual(found, [expected] * 2)
                self.assertEqual((version.call_count, proof.call_count), (1, int(fit)))
                # When the time is over, the next request looks again and sees what has changed.
                version.return_value = not fit
                proof.return_value = True
                with patch.object(passkeys_command, "ANSWER_SECONDS", 0):
                    self.assertEqual(self.send(ME, request).data["passkey_status"],
                                     "openssl_needed" if fit else "ready")
                self.assertEqual(version.call_count, 2)

    def test_me_lists_passkeys_and_marks_this_session(self):
        with tempfile.TemporaryDirectory() as folder:
            access = Access(Path(folder) / "access.json")
            owner_link = access.mode_change_link()
            row = next(row for row in access.read()["invitations"] if row["digest"] == digest(owner_link))
            pending = lambda item, ident: Pending(credential=ident, key=None, link=item["digest"],
                                                  account=item["account"], revision=item["revision"],
                                                  purpose=item["purpose"], link_row=item)
            judged = lambda ident, synced: {"id": ident, "algorithm": -7, "key": {"x": "KEYX", "y": "KEYY"},
                                            "count": 0, "backup_eligible": synced, "backed_up": synced}
            first_cookie = access.store_passkey(pending(row, "cred-1"), judged("cred-1", True), label="Phone")
            owner = access.principal(first_cookie).account_id
            access.change(lambda data: data["accounts"].append({"id": "moss", "label": "Moss"}))
            # Add a second passkey for owner and one for moss.
            second_link = access.issue(account=owner, purpose="passkey",
                                       by={"account": owner, "session": access.principal(first_cookie).device_id,
                                           "passkey": "cred-1"})
            second_row = next(item for item in access.read()["invitations"] if item["digest"] == digest(second_link))
            second_cookie = access.store_passkey(pending(second_row, "cred-2"), judged("cred-2", False), label="Laptop")
            moss_link = access.issue(account="moss", purpose="passkey",
                                     by={"account": owner, "session": access.principal(second_cookie).device_id,
                                         "passkey": "cred-2"})
            moss_row = next(item for item in access.read()["invitations"] if item["digest"] == digest(moss_link))
            # The first passkey of an account ends its old cookies, so the old session comes after it.
            moss_cookie = access.store_passkey(pending(moss_row, "cred-3"), judged("cred-3", True), label="Moss Key")
            # Simulate an old link-mode session that still exists in passkey mode without a passkey.
            now = time.time()
            today = datetime.now(timezone.utc).date().isoformat()
            moss_old = "L" * 43
            access.change(lambda data: data["devices"].append({
                "id": "d0d0d0d0d0d0", "account": "moss", "revision": 1, "digest": digest(moss_old),
                "issued": now, "expires": now + 30 * 86400, "last_used_day": today, "passkey": None,
            }))

            settings = SimpleNamespace(access=access)
            owner_req = routes.Request(settings=settings, query={}, body=None,
                                       device=routes.Device(access, second_cookie))
            owner_me = self.send(ME, owner_req)
            self.assertEqual(owner_me.code, 200)
            self.assertEqual(owner_me.data["mode"], "passkey")
            self.assertTrue(owner_me.data["has_passkey"])
            self.assertEqual(len(owner_me.data["devices"]), 2)
            # Neither of the two comes from a browser that says what it is, and both still name their passkey.
            self.assertEqual([row["passkey"] for row in owner_me.data["devices"]],
                             [public_id("cred-1"), public_id("cred-2")])
            self.assertNotIn("passkey_status", owner_me.data)
            self.assertEqual([(item["id"], item["label"], item["syncs"], item["this"])
                              for item in owner_me.data["passkeys"]],
                             [(public_id("cred-1"), "Phone", True, False),
                              (public_id("cred-2"), "Laptop", False, True)])

            old_req = routes.Request(settings=settings, query={}, body=None,
                                     device=routes.Device(access, moss_old))
            old_me = self.send(ME, old_req)
            self.assertEqual(old_me.code, 200)
            self.assertEqual(old_me.data["mode"], "passkey")
            self.assertFalse(old_me.data["has_passkey"])
            self.assertEqual([(item["id"], item["this"]) for item in old_me.data["passkeys"]],
                             [(public_id("cred-3"), False)])
            self.assertTrue(access.allows(moss_cookie))

    def test_a_sign_in_says_its_device_and_its_passkey_to_the_person_and_to_an_owner(self):
        android = ("Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 "
                   "Mobile Safari/537.36")
        with tempfile.TemporaryDirectory() as folder:
            access = Access(Path(folder) / "access.json")
            value = access.mode_change_link()
            row = next(row for row in access.read()["invitations"] if row["digest"] == digest(value))
            with access.browser(android):
                cookie = access.store_passkey(
                    Pending(credential="cred-0", key=None, link=row["digest"], account=row["account"],
                            revision=row["revision"], purpose=row["purpose"], link_row=row),
                    {"id": "cred-0", "algorithm": -7, "key": {"x": "KEYX", "y": "KEYY"}, "count": 0,
                     "backup_eligible": False, "backed_up": False})
            request = routes.Request(settings=SimpleNamespace(access=access), query={}, body=None,
                                     device=routes.Device(access, cookie))
            mine = self.send(ME, request).data
            self.assertEqual([(item["label"], item["kind"]) for item in mine["passkeys"]], [("Android phone", "phone")])
            everybody = self.send(ACCOUNTS, request).data
            for devices in (mine["devices"], everybody["devices"], everybody["accounts"][0]["devices"]):
                self.assertEqual([(device["name"], device["kind"], device["passkey"]) for device in devices],
                                 [("Android phone", "phone", public_id("cred-0"))])

    def test_every_sign_in_names_the_passkey_that_made_it(self):
        """The answer of a device names the public ID of the passkey that made the sign-in, also of one from before
        the device names. A sign-in with a link names none."""
        windows = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/126.0.0.0 Safari/537.36")
        cases = (
            ("a sign-in with a link", None, None, (None, None, None)),
            ("a sign-in from before the device names", None, "cred-plain", (None, None, public_id("cred-plain"))),
            ("a sign-in of a known browser", windows, "cred-known",
             ("Windows PC", "computer", public_id("cred-known"))),
            ("a sign-in of an unknown browser", "Zebra9", "cred-odd", (None, None, public_id("cred-odd"))),
        )
        for name, says, ident, named in cases:
            with self.subTest(name), tempfile.TemporaryDirectory() as folder:
                access = Access(Path(folder) / "access.json")
                link = access.mode_change_link()
                owner = next(row["id"] for row in access.read()["accounts"])
                now = time.time()
                if ident is None:
                    # A sign-in with a link holds no passkey, as a row that an older site wrote does.
                    cookie = secrets.token_urlsafe(32)
                    access.change(lambda data: data["devices"].append({
                        "id": "old-sign-in", "account": owner, "revision": 1, "digest": digest(cookie),
                        "issued": now, "expires": now + 30 * 86400,
                        "last_used_day": datetime.now(timezone.utc).date().isoformat(), "passkey": None}))
                else:
                    row = next(item for item in access.read()["invitations"] if item["digest"] == digest(link))
                    browser = access.browser(says) if says else contextlib.nullcontext()
                    with browser:
                        cookie = access.store_passkey(
                            Pending(credential=ident, key=None, link=row["digest"], account=row["account"],
                                    revision=row["revision"], purpose=row["purpose"], link_row=row),
                            {"id": ident, "algorithm": -7, "key": {"x": "KEYX", "y": "KEYY"}, "count": 0,
                             "backup_eligible": False, "backed_up": False})
                request = routes.Request(settings=SimpleNamespace(access=access), query={}, body=None,
                                         device=routes.Device(access, cookie))
                for devices in (self.send(ME, request).data["devices"], self.send(ACCOUNTS, request).data["devices"]):
                    self.assertEqual([(row["name"], row["kind"], row["passkey"]) for row in devices], [named])

    def test_the_browser_words_that_wait_are_bounded_and_the_oldest_go(self):
        android = ("Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 "
                   "Mobile Safari/537.36")
        windows = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/126.0.0.0 Safari/537.36")
        made = [f"cred-{number}" for number in range(MAX_MADE + 1)]
        # One more than the bound was made on the phone; each proof comes from the computer. The word of the oldest
        # is gone, so its passkey is named after the proof, and its sign-in works as that of the newest does.
        for name, ident, label in (("the oldest", made[0], "Windows PC"), ("the newest", made[-1], "Android phone")):
            with self.subTest(name), tempfile.TemporaryDirectory() as folder:
                access = Access(Path(folder) / "access.json")
                value = access.mode_change_link()
                row = next(row for row in access.read()["invitations"] if row["digest"] == digest(value))
                with access.browser(android):
                    for each in made:
                        access.registered(value, each)
                with access.browser(windows):
                    cookie = access.store_passkey(
                        Pending(credential=ident, key=None, link=row["digest"], account=row["account"],
                                revision=row["revision"], purpose=row["purpose"], link_row=row),
                        {"id": ident, "algorithm": -7, "key": {"x": "KEYX", "y": "KEYY"}, "count": 0,
                         "backup_eligible": False, "backed_up": False})
                self.assertTrue(access.allows(cookie))
                self.assertEqual([item["label"] for item in access.accounts()["passkeys"]], [label])

    def test_device_link_refuses_in_link_mode_and_without_passkey(self):
        for who in self.values:
            with self.subTest(who=who):
                self.assertEqual(self.call(LINK, who, {}), (409, {"error": "link_mode"}))
        self.assertEqual(self.call(LINK, "x" * 43, {}), SIGNED_OUT)

    def test_no_link_is_made_for_an_account_that_holds_eight_passkeys(self):
        with tempfile.TemporaryDirectory() as folder:
            access = Access(Path(folder) / "access.json")
            value = access.mode_change_link()
            row = next(row for row in access.read()["invitations"] if row["digest"] == digest(value))
            cookie = access.store_passkey(
                Pending(credential="cred-0", key=None, link=row["digest"], account=row["account"],
                        revision=row["revision"], purpose=row["purpose"], link_row=row),
                {"id": "cred-0", "algorithm": -7, "key": {"x": "KEYX", "y": "KEYY"}, "count": 0,
                 "backup_eligible": False, "backed_up": False})
            owner = access.principal(cookie).account_id
            access.change(lambda data: data["accounts"].append({"id": "moss", "label": "Moss"}))
            settings = SimpleNamespace(access=access, site=SimpleNamespace(
                sign_in=SimpleNamespace(origin="http://parlor.localhost:8447")))

            def ask(wanted):
                request = routes.Request(settings=settings, query={}, body={},
                                         device=routes.Device(access, cookie, touched="cred-0"))
                return access_api.with_accounts(
                    lambda request, audit: access_api.passkey_link(request, audit, access_api.LINK, wanted))(request)

            # The own account and another one: each is counted alone.
            for account, wanted, held in ((owner, None, 1), ("moss", "moss", 0)):
                with self.subTest(account=account):
                    access.change(lambda data: data["passkeys"].extend(
                        {**data["passkeys"][0], "id": f"{account}-{number}", "account": account}
                        for number in range(held, 7)))
                    self.assertEqual(ask(wanted).code, 200, "seven leave room for one")
                    access.change(lambda data: data["passkeys"].append(
                        {**data["passkeys"][0], "id": f"{account}-7", "account": account}))
                    before = access.path.read_bytes()
                    response = ask(wanted)
                    self.assertEqual((response.code, response.data), (409, {"error": "passkeys_full"}))
                    self.assertEqual(access.path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
