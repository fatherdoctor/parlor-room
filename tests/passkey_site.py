"""A real server over a real access file, with invented people, for the tests of the routes behind a passkey.

The authenticator is tests/passkey_fakes.py.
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
from unittest.mock import patch

from parlor_room import enroll_limit
from parlor_room.access import COOKIE, SESSION_SECONDS, digest
from parlor_room.passkey_verify import ES256
from parlor_room.routes import PASSKEY_CEREMONIES
from parlor_room.server import Server
from parlor_room.sessions import Settings
from passkey_fakes import Authenticator, text
from passkey_keys import generate_key, openssl_of_root, sign

NAME = "parlor.localhost"
HOST = f"{NAME}:8447"
ORIGIN = f"http://{HOST}"
OPTIONS, REGISTER, SIGN_IN = PASSKEY_CEREMONIES


def raw(value):
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def encode_touch(credential):
    return text(json.dumps(credential).encode("utf-8"))


class PasskeySite(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.private, public = generate_key(ES256)
        cls.cose = {1: 2, 3: ES256, -1: 1, -2: public["x"], -3: public["y"]}
        cls.second_private, second_public = generate_key(ES256)
        cls.second_cose = {1: 2, 3: ES256, -1: 1, -2: second_public["x"], -3: second_public["y"]}

    def config(self, folder):
        return {"bind": "127.0.0.1", "port": 0, "hosts": [HOST], "clients": ["127.0.0.1/32"],
                "sign_in": {"name": NAME}, "sessions": [], "access_file": str(Path(folder) / "access.json")}

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.settings = Settings(self.config(folder.name))
        self.access = self.settings.access
        self.old = self.access.redeem(self.access.issue())
        self.owner = self.access.principal(self.old).account_id
        for limit in ("PEER_PLACES", "SITE_PLACES"):
            self.enterContext(patch.object(enroll_limit, limit, 1000))
        self.enterContext(openssl_of_root())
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
