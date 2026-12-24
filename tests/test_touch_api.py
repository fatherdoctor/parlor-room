"""One touch of a passkey for one act, and POST /api/devices/link (docs/designs/sign-in.md, sections 3 and 8).

All people, devices, keys and values are invented; the authenticator is tests/passkey_fakes.py.
"""

import base64
import contextlib
import http.client
import io
import json
import re
import secrets
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from parlor_room import enroll_limit, routes, touch
from parlor_room.access import COOKIE, SESSION_SECONDS, digest, public_id
from parlor_room.challenges import LINK_SECONDS
from parlor_room.passkey_verify import ES256, verification_slot
from parlor_room.routes import CEREMONIES, Response, Route
from parlor_room.server import Server
from parlor_room.sessions import Settings
from passkey_fakes import Authenticator, text
from passkey_keys import generate_key, sign

NAME = "parlor.localhost"
HOST = f"{NAME}:8447"
ORIGIN = f"http://{HOST}"
OPTIONS, REGISTER, SIGN_IN = CEREMONIES
LINK = "/api/devices/link"


def raw(value):
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def encode_touch(credential):
    return text(json.dumps(credential).encode("utf-8"))


class TouchApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.private, public = generate_key(ES256)
        cls.cose = {1: 2, 3: ES256, -1: 1, -2: public["x"], -3: public["y"]}
        cls.second_private, second_public = generate_key(ES256)
        cls.second_cose = {1: 2, 3: ES256, -1: 1, -2: second_public["x"], -3: second_public["y"]}

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.settings = Settings({
            "bind": "127.0.0.1", "port": 0, "hosts": [HOST], "clients": ["127.0.0.1/32"],
            "sign_in": {"name": NAME}, "sessions": [],
            "access_file": str(Path(folder.name) / "access.json"),
        })
        self.access = self.settings.access
        self.old = self.access.redeem(self.access.issue())
        self.owner = self.access.principal(self.old).account_id
        for limit in ("PEER_PLACES", "SITE_PLACES"):
            self.enterContext(patch.object(enroll_limit, limit, 1000))
        self.log = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.server = Server(self.settings)
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(self.server.shutdown)

    def call(self, path, data=None, *, cookie=None, touch=None, headers=None, method="POST"):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=20)
        self.addCleanup(connection.close)
        head = {"Host": HOST, "Origin": ORIGIN, **(headers or {})}
        if cookie:
            head["Cookie"] = f"{COOKIE}={cookie}"
        if touch is not None:
            head["Parlor-Touch"] = touch
        body = None
        if method == "POST":
            head.setdefault("Content-Type", "application/json")
            body = data if isinstance(data, bytes) else json.dumps({} if data is None else data).encode()
        connection.request(method, path, body, head)
        response = connection.getresponse()
        set_cookie = response.getheader("Set-Cookie")
        token = set_cookie.partition(";")[0].partition("=")[2] if set_cookie else None
        match = re.search(r"Max-Age=(\d+)", set_cookie or "")
        max_age = int(match[1]) if match else None
        parsed = json.loads(response.read())
        return response.status, parsed, token, max_age

    def device(self, account=None, number=1, second_key=False):
        key = self.second_private if second_key else self.private
        cose = self.second_cose if second_key else self.cose
        return Authenticator(lambda data: sign(key, data), account=account or self.owner,
                             ident=bytes([number]) * 16, key=cose)

    def enroll_with_link(self, link, device):
        offer = self.call(OPTIONS, {"key": link})[1]
        made = device.registration(raw(offer["publicKey"]["challenge"]), ORIGIN, NAME)
        proof = self.call(REGISTER, {"key": link, "credential": made})[1]
        answer = device.assertion(raw(proof["publicKey"]["challenge"]), ORIGIN, NAME)
        return self.call(SIGN_IN, {"key": link, "credential": answer})

    def turn_on(self):
        device = self.device()
        status, _, cookie, _ = self.enroll_with_link(self.access.mode_change_link(), device)
        self.assertEqual(status, 200)
        return device, cookie

    def sign_in(self, device):
        offer = self.call(OPTIONS, {})[1]
        answer = device.assertion(raw(offer["publicKey"]["challenge"]), ORIGIN, NAME)
        status, _, cookie, _ = self.call(SIGN_IN, {"credential": answer})
        self.assertEqual(status, 200)
        return cookie

    def add_person(self, account_id, role, number, *, make_passkey=True, second_key=False):
        self.access.change(lambda data: data["accounts"].append({
            "id": account_id, "label": account_id.title(), "role": role, "enabled": True, "mail": [], "revision": 1,
        }))
        if not make_passkey:
            # A session from before the site changed to passkeys. No link makes one now, so its row is written here.
            old_cookie, now = secrets.token_urlsafe(32), time.time()
            self.access.change(lambda data: data["devices"].append({
                "id": secrets.token_hex(6), "account": account_id, "revision": 1, "digest": digest(old_cookie),
                "issued": now, "expires": now + SESSION_SECONDS, "passkey": None,
                "last_used_day": datetime.fromtimestamp(now, timezone.utc).date().isoformat(),
            }))
            return None, old_cookie
        device = self.device(account=account_id, number=number, second_key=second_key)
        status, _, cookie, _ = self.enroll_with_link(self.access.issue(account=account_id), device)
        self.assertEqual(status, 200)
        return device, cookie

    def touch_for(self, path, data, cookie, device, **fault):
        status, body, fresh, _ = self.call(path, data, cookie=cookie)
        self.assertEqual((status, body["error"], fresh), (401, "touch_needed", None))
        assertion = device.assertion(raw(body["publicKey"]["challenge"]), ORIGIN, NAME, **fault)
        return body["publicKey"], encode_touch(assertion)

    def records(self):
        return [json.loads(line) for line in self.log.getvalue().splitlines() if line.startswith("{")]

    def register_route(self, path, role="viewer", handler=None, touch=None):
        mock = handler or Mock(return_value=Response(200, {"ok": True}))
        self.enterContext(patch.dict(routes.PERMISSIONS, {("POST", path): (role, "touch")}))
        self.enterContext(patch.dict(self.server.routes, {
            ("POST", path): Route(handler=mock, action="test_touch", touch=touch),
        }))
        return mock

    def test_touch_is_bound_to_route_body_session_and_role_and_works_once(self):
        device, cookie = self.turn_on()
        other_session = self.sign_in(device)
        moss_device, moss_cookie = self.add_person("moss", "operator", 2, second_key=True)
        second_owner_device, _ = self.add_person("rivet", "owner", 3)

        route_a = self.register_route("/api/test/a", "viewer")
        route_b = self.register_route("/api/test/b", "viewer")

        # First request asks for touch with allowCredentials containing only this account's passkeys.
        public_key, touch_a = self.touch_for("/api/test/a", b'{"x":1}', cookie, device)
        self.assertEqual(public_key["allowCredentials"], [{"type": "public-key", "id": text(device.ident)}])
        route_a.assert_not_called()

        # Refused for another route (also consumes the challenge).
        self.assertEqual(self.call("/api/test/b", b'{"x":1}', cookie=cookie, touch=touch_a)[:3],
                         (401, {"error": "Touch was refused"}, None))
        route_b.assert_not_called()
        # The spent challenge does not work on its own route either.
        self.assertEqual(self.call("/api/test/a", b'{"x":1}', cookie=cookie, touch=touch_a)[0], 401)
        route_a.assert_not_called()

        # Refused for another body (even identical JSON with different bytes).
        _, touch_bytes = self.touch_for("/api/test/a", b'{"x":1}', cookie, device)
        self.assertEqual(self.call("/api/test/a", b'{"x": 1}', cookie=cookie, touch=touch_bytes)[0], 401)
        route_a.assert_not_called()

        # Refused for another session (same account or another account).
        _, touch_sess = self.touch_for("/api/test/a", b'{"x":1}', cookie, device)
        self.assertEqual(self.call("/api/test/a", b'{"x":1}', cookie=other_session, touch=touch_sess)[0], 401)
        self.assertEqual(self.call("/api/test/a", b'{"x":1}', cookie=moss_cookie, touch=touch_sess)[0], 401)
        route_a.assert_not_called()

        # Refused when signed with another account's passkey.
        _, wrong_key_touch = self.touch_for("/api/test/a", b'{"x":1}', cookie, moss_device)
        self.assertEqual(self.call("/api/test/a", b'{"x":1}', cookie=cookie, touch=wrong_key_touch)[0], 401)
        route_a.assert_not_called()

        _, query_touch = self.touch_for("/api/test/a?target=one", b'{"x":1}', cookie, device)
        self.assertEqual(self.call("/api/test/a?target=two", b'{"x":1}', cookie=cookie, touch=query_touch)[0], 401)
        route_a.assert_not_called()

        pending_status, pending, _, _ = self.call("/api/test/a", b'{"x":1}', cookie=cookie)
        self.assertEqual(pending_status, 401)
        # Valid touch succeeds once and rotates the cookie; replaying the same answer fails.
        _, good_touch = self.touch_for("/api/test/a", b'{"x":1}', cookie, device)
        status, body, rotated, _ = self.call("/api/test/a", b'{"x":1}', cookie=cookie, touch=good_touch)
        self.assertEqual((status, body), (200, {"ok": True}))
        route_a.assert_called_once()
        self.assertIsNotNone(rotated)
        self.assertNotEqual(rotated, cookie)
        self.assertFalse(self.access.allows(cookie))
        self.assertTrue(self.access.allows(rotated))
        self.assertEqual(self.call("/api/test/a", b'{"x":1}', cookie=rotated, touch=good_touch)[0], 401)
        pending_assertion = device.assertion(raw(pending["publicKey"]["challenge"]), ORIGIN, NAME)
        self.assertEqual(self.call("/api/test/a", b'{"x":1}', cookie=rotated,
                                   touch=encode_touch(pending_assertion))[0], 401)
        route_a.assert_called_once()

        # Refused after a role change (both before request 2 and while judging).
        _, role_touch = self.touch_for("/api/test/a", b'{"x":1}', rotated, device)
        self.access.change(lambda data: data["accounts"][0].update(role="operator"))
        self.assertEqual(self.call("/api/test/a", b'{"x":1}', cookie=rotated, touch=role_touch)[0], 401)
        new_owner_cookie = self.sign_in(device)
        self.assertEqual(self.call("/api/test/a", b'{"x":1}', cookie=new_owner_cookie, touch=role_touch)[0], 401)
        route_a.assert_called_once()

        # Demoting during assertion check leaves the handler uncalled.
        _, mid_touch = self.touch_for("/api/test/a", b'{"x":1}', new_owner_cookie, device)
        from parlor_room import passkey as passkey_mod
        real_assertion = passkey_mod.assertion

        def demote_during_judge(*args, **kwargs):
            result = real_assertion(*args, **kwargs)
            self.access.change(lambda data: data["accounts"][0].update(role="viewer"))
            return result

        with patch.object(passkey_mod, "assertion", side_effect=demote_during_judge):
            self.assertEqual(self.call("/api/test/a", b'{"x":1}', cookie=new_owner_cookie, touch=mid_touch)[0], 401)
        route_a.assert_called_once()
        self.assertTrue(self.access.allows(self.sign_in(second_owner_device)))

        # Demoting below a route's minimum role without a revision bump is also refused (403).
        owner_route = self.register_route("/api/test/owner", "owner")
        sec_cookie = self.sign_in(second_owner_device)
        _, owner_touch = self.touch_for("/api/test/owner", b'{}', sec_cookie, second_owner_device)
        record = json.loads(self.access.path.read_text(encoding="utf-8"))
        for row in record["accounts"]:
            # The file needs an owner, so the first account is one again.
            row["role"] = {"rivet": "viewer", self.owner: "owner"}.get(row["id"], row["role"])
        self.access.path.write_text(json.dumps(record), encoding="utf-8")
        self.assertEqual(self.call("/api/test/owner", b'{}', cookie=sec_cookie, touch=owner_touch)[0], 403)
        owner_route.assert_not_called()

    def test_refused_assertions_and_old_cookies_leave_handler_uncalled(self):
        device, cookie = self.turn_on()
        _, old_moss = self.add_person("moss", "viewer", 2, make_passkey=False)
        handler = self.register_route("/api/test/act", "viewer")

        # An old link-mode cookie cannot perform a touch act.
        self.assertEqual(self.call("/api/test/act", {}, cookie=old_moss)[:3],
                         (403, {"error": "passkey_needed"}, None))
        handler.assert_not_called()

        # Sign-in challenge cannot authorize a touch.
        sign_in_offer = self.call(OPTIONS, {})[1]
        sign_in_touch = encode_touch(device.assertion(raw(sign_in_offer["publicKey"]["challenge"]), ORIGIN, NAME))
        self.assertEqual(self.call("/api/test/act", {}, cookie=cookie, touch=sign_in_touch)[0], 401)

        # Bad signature, wrong origin, malformed header, duplicate header.
        _, bad_sig = self.touch_for("/api/test/act", {}, cookie, device, signature=sign(self.private, b"other"))
        self.assertEqual(self.call("/api/test/act", {}, cookie=cookie, touch=bad_sig)[0], 401)
        _, bad_origin = self.touch_for("/api/test/act", {}, cookie, device, client={"origin": "http://other.localhost:8447"})
        self.assertEqual(self.call("/api/test/act", {}, cookie=cookie, touch=bad_origin)[0], 401)
        self.assertEqual(self.call("/api/test/act", {}, cookie=cookie, touch="not-valid-base64!")[0], 401)
        handler.assert_not_called()

        # Link mode asks for nothing.
        self.access.set_link_mode()
        self.assertEqual(self.call("/api/test/act", {}, cookie=old_moss)[:2], (200, {"ok": True}))
        handler.assert_called_once()

    def test_exemption_function_is_checked_under_lock(self):
        device, cookie = self.turn_on()
        _, old_moss = self.add_person("moss", "viewer", 2, make_passkey=False)
        lock_state = []

        def exempt_unless_flag(request):
            lock_state.append(self.access._local.locked)
            return bool(request.body.get("need_touch"))

        def check_lock_in_handler(request):
            lock_state.append(self.access._local.locked)
            return Response(200, {"ok": True})

        self.register_route("/api/test/exempt", "viewer", handler=check_lock_in_handler, touch=exempt_unless_flag)

        # Exempt call succeeds without a touch, even for an old link-mode cookie, under the access lock.
        self.assertEqual(self.call("/api/test/exempt", {"need_touch": False}, cookie=old_moss)[:3],
                         (200, {"ok": True}, None))
        self.assertEqual(lock_state, [True, True])

        # Non-exempt call requires a touch and passes rotated session under the access lock.
        lock_state.clear()
        _, touch = self.touch_for("/api/test/exempt", {"need_touch": True}, cookie, device)
        status, _, rotated, _ = self.call("/api/test/exempt", {"need_touch": True}, cookie=cookie, touch=touch)
        self.assertEqual(status, 200)
        self.assertIsNotNone(rotated)
        self.assertEqual(lock_state, [True, True, True])

    def test_mode_is_rechecked_after_the_body(self):
        device, cookie = self.turn_on()
        self.access.set_link_mode()
        handler = self.register_route("/api/test/mode")
        authorize = touch.authorize

        def enable_before_authorize(*args, **kwargs):
            self.access.change(lambda record: record["sign_in"].update(mode="passkey"))
            return authorize(*args, **kwargs)

        with patch.object(touch, "authorize", side_effect=enable_before_authorize):
            self.touch_for("/api/test/mode", {}, cookie, device)
        handler.assert_not_called()

    def test_device_link_requires_same_origin_fetch_when_sent(self):
        status, _, fresh, _ = self.call(LINK, {}, cookie=self.old, headers={"Sec-Fetch-Site": "same-site"})
        self.assertEqual((status, fresh), (403, None))
        self.assertTrue(self.access.allows(self.old))

    def test_an_act_that_fails_after_its_touch_still_hands_over_the_new_cookie(self):
        device, cookie = self.turn_on()
        handler = self.register_route("/api/test/fails")
        for error, expected in ((ValueError("invented"), 409), (OSError("invented"), 503)):
            with self.subTest(expected=expected):
                handler.side_effect = error
                _, touch = self.touch_for("/api/test/fails", {}, cookie, device)
                status, _, fresh, _ = self.call("/api/test/fails", {}, cookie=cookie, touch=touch)
                self.assertEqual(status, expected)
                self.assertFalse(self.access.allows(cookie))
                self.assertTrue(self.access.allows(fresh))
                cookie = fresh

    def test_devices_link_for_each_role_mode_and_lifetime(self):
        # Signed out and link mode.
        self.assertEqual(self.call(LINK, {})[0], 401)
        self.assertEqual(self.call(LINK, {}, cookie=self.old)[:3], (409, {"error": "link_mode"}, None))

        owner_dev, owner_cookie = self.turn_on()
        op_dev, op_cookie = self.add_person("moss", "operator", 2, second_key=True)
        viewer_dev, viewer_cookie = self.add_person("pebble", "viewer", 3)
        _, old_viewer = self.add_person("juniper", "viewer", 4, make_passkey=False)

        # Old link-mode cookie cannot make a device link in passkey mode.
        self.assertEqual(self.call(LINK, {}, cookie=old_viewer)[:3], (403, {"error": "passkey_needed"}, None))

        # Each role can make a device link for their own account after a touch.
        for role, account_id, dev, cookie, new_num in (
                ("owner", self.owner, owner_dev, owner_cookie, 10),
                ("operator", "moss", op_dev, op_cookie, 11),
                ("viewer", "pebble", viewer_dev, viewer_cookie, 12)):
            with self.subTest(role=role):
                before_id = self.access.principal(cookie).device_id
                _, touch = self.touch_for(LINK, {}, cookie, dev)
                status, body, fresh, _ = self.call(LINK, {}, cookie=cookie, touch=touch)
                self.assertEqual((status, body["seconds"]), (200, LINK_SECONDS))
                self.assertTrue(body["link"].startswith(f"{ORIGIN}/#passkey="))
                self.assertFalse(self.access.allows(cookie))
                self.assertTrue(self.access.allows(fresh))
                # Device keeps its public ID.
                self.assertEqual(self.access.principal(fresh).device_id, before_id)
                link_key = body["link"].split("#passkey=", 1)[1]
                # One audit record, with no link or cookie in it.
                record = self.records()[-1]
                self.assertEqual((record["action"], record["result"], record["actor_id"],
                                  record["device_id"], record["subject_id"], record["passkey"]),
                                 ("device_link", "accepted", account_id, before_id, account_id,
                                  public_id(text(dev.ident))))
                self.assertNotIn(link_key, self.log.getvalue())
                self.assertNotIn(fresh, self.log.getvalue())

                # A second touch on the same device keeps the waiting link alive!
                second_act = self.register_route("/api/test/second", "viewer")
                _, touch2 = self.touch_for("/api/test/second", {}, fresh, dev)
                status2, _, fresh2, _ = self.call("/api/test/second", {}, cookie=fresh, touch=touch2)
                self.assertEqual(status2, 200)
                second_act.assert_called_once()
                self.assertEqual(self.access.principal(fresh2).device_id, before_id)

                # New device enrolls with the link and gets the caller's own account.
                new_device = self.device(account=account_id, number=new_num)
                enroll_status, _, new_cookie, _ = self.enroll_with_link(link_key, new_device)
                self.assertEqual(enroll_status, 200)
                self.assertEqual(self.access.principal(new_cookie).account_id, account_id)

        # The link ends when its session is signed out or when its passkey is removed.
        live_viewer = self.sign_in(viewer_dev)
        _, link_touch = self.touch_for(LINK, {}, live_viewer, viewer_dev)
        _, made_a, live_viewer_2, _ = self.call(LINK, {}, cookie=live_viewer, touch=link_touch)
        key_a = made_a["link"].split("#passkey=", 1)[1]
        self.access.sign_out(digest(live_viewer_2))
        self.assertEqual(self.call(OPTIONS, {"key": key_a})[0], 401)

        live_op = self.sign_in(op_dev)
        _, op_touch = self.touch_for(LINK, {}, live_op, op_dev)
        _, made_b, _, _ = self.call(LINK, {}, cookie=live_op, touch=op_touch)
        key_b = made_b["link"].split("#passkey=", 1)[1]
        op_ident = text(op_dev.ident)
        self.access.change(lambda data: [data["passkeys"].remove(row)
                                         for row in list(data["passkeys"]) if row["id"] == op_ident])
        self.assertEqual(self.call(OPTIONS, {"key": key_b})[0], 401)

    def test_rotation_preserves_original_deadline_through_day_29(self):
        device, cookie = self.turn_on()
        row, = self.access.accounts()["devices"]
        issued, original_expires = row["issued"], row["expires"]
        self.assertEqual(original_expires, issued + SESSION_SECONDS)

        with patch("parlor_room.access.time.time", return_value=issued + 29 * 86400):
            _, touch = self.touch_for(LINK, {}, cookie, device)
            status, body, rotated, max_age = self.call(LINK, {}, cookie=cookie, touch=touch)
            self.assertEqual(status, 200)
            self.assertIn("#passkey=", body["link"])
            self.assertEqual(max_age, 86400)
            self.assertFalse(self.access.allows(cookie))
            self.assertTrue(self.access.allows(rotated))
            after, = self.access.accounts()["devices"]
            self.assertEqual((after["id"], after["issued"], after["expires"]),
                             (row["id"], issued, original_expires))

        with patch("parlor_room.access.time.time", return_value=original_expires):
            self.assertFalse(self.access.allows(rotated))
            self.assertEqual(self.call(LINK, {}, cookie=rotated)[0], 401)

    def test_limits_answer_429_and_leave_handler_uncalled(self):
        device, cookie = self.turn_on()
        handler = self.register_route("/api/test/limit", "viewer")

        _, touch = self.touch_for("/api/test/limit", {}, cookie, device)
        taken, done = threading.Barrier(5), threading.Event()

        def hold():
            with verification_slot():
                taken.wait(timeout=10)
                done.wait(timeout=30)

        threads = [threading.Thread(target=hold, daemon=True) for _ in range(4)]
        for thread in threads:
            thread.start()
        try:
            taken.wait(timeout=10)
            self.assertEqual(self.call("/api/test/limit", {}, cookie=cookie, touch=touch)[:3],
                             (429, {"error": "Too many tries"}, None))
            self.assertEqual(self.records()[-1]["result"], "throttled")
            handler.assert_not_called()
        finally:
            done.set()
            for thread in threads:
                thread.join(timeout=10)

        # Challenge was not spent by the 429 and still succeeds now.
        self.assertEqual(self.call("/api/test/limit", {}, cookie=cookie, touch=touch)[0], 200)
        handler.assert_called_once()


if __name__ == "__main__":
    unittest.main()
