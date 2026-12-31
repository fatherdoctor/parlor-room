"""Connect by number through the site's HTTP routes, including the passkey ceremony."""

import json
import secrets
import threading
import time
from unittest.mock import patch

from parlor_room.access import public_id
from parlor_room.connect_api import requests_of
from parlor_room.connect_requests import POLL_FIELD, VALUE_FIELD
from parlor_room.routes import CONNECT_POLL, CONNECT_START
from parlor_room.server import Server
from parlor_room.sessions import Settings
from passkey_fakes import text
from passkey_site import NAME, OPTIONS, ORIGIN, REGISTER, SIGN_IN, PasskeySite, raw


WAITING = "/api/connect/waiting"
APPROVE = "/api/connect/approve"
DENY = "/api/connect/deny"
LOST = "/api/passkeys/lost"
NUMBER = "number"


class ConnectSite(PasskeySite):
    def setUp(self):
        super().setUp()
        self.numbers = set()
        self.private_values = set()
        self.phone, self.cookie = self.turn_on()

    def tearDown(self):
        records = self.records()
        self.assertIn("connect_start", [record["action"] for record in records])
        log = json.dumps(records)
        # Two digits can occur inside any timestamp or ID. Check the whole JSON string.
        for value in self.numbers:
            self.assertNotIn(json.dumps(value), log)
        for value in self.private_values:
            self.assertFalse(value in log, "Private connection value in audit records")

    def enroll_with_link(self, value, device):
        self.private_values.add(value)
        return super().enroll_with_link(value, device)

    def start(self):
        status, row, _, _ = self.call(CONNECT_START)
        self.assertEqual(status, 200)
        self.numbers.add(row[NUMBER])
        self.private_values.add(row[POLL_FIELD])
        return row

    def cards(self):
        status, body, _, _ = self.call(WAITING, method="GET", cookie=self.cookie)
        self.assertEqual(status, 200)
        return {card["id"]: card["choices"] for card in body["waiting"]}

    def choice(self, row, account=None, wrong=False):
        choices = self.cards()[row["id"]]
        self.assertIn(row[NUMBER], choices)
        value = row[NUMBER]
        if wrong:
            value = next(item for item in choices if item != value)
            self.numbers.add(value)
        return {"id": row["id"], "account": account or self.owner, NUMBER: value}

    def approve(self, row, account=None, *, wrong=False, expected=200):
        data = self.choice(row, account, wrong)
        _, proof = self.touch_for(APPROVE, data, self.cookie, self.phone)
        status, body, self.cookie, _ = self.call(APPROVE, data, cookie=self.cookie, touch=proof)
        self.assertEqual(status, expected)
        return body

    def poll(self, row, expected):
        data = {"id": row["id"], POLL_FIELD: row[POLL_FIELD]}
        status, body, _, _ = self.call(CONNECT_POLL, data)
        if expected == 401:
            self.assertEqual(status, 401)
        else:
            self.assertEqual(status, 200)
            self.assertEqual(body["status"], expected)
        if expected == "approved":
            value = body[VALUE_FIELD]
            self.private_values.add(value)
            return value
        self.assertNotIn(VALUE_FIELD, body)

    def connect(self, account):
        row = self.start()
        self.approve(row, account)
        value = self.poll(row, "approved")
        computer = self.device(account, 3, second_key=True)
        status, _, cookie, _ = self.enroll_with_link(value, computer)
        self.assertEqual(status, 200)
        self.assertEqual(self.access.principal(cookie).account_id, account)
        return computer, cookie

    def selected_account(self):
        self.add_person("moss", "viewer", 2, make_passkey=False)
        maker = {"account": self.owner, "session": self.access.principal(self.cookie).device_id,
                 "passkey": text(self.phone.ident)}
        computer, _ = self.connect("moss")
        ident = text(computer.ident)
        self.assertEqual(self.access.passkey(ident)["account"], "moss")
        act, = self.access.read()["acts"]
        self.assertEqual((act["kind"], act["by"], act["account"], act["passkey"]),
                         ("link", maker, "moss", ident))

    def not_me(self):
        row = self.start()
        self.assertEqual(self.call(DENY, {"id": row["id"]}, cookie=self.cookie)[0], 200)
        self.poll(row, "denied")
        self.assertEqual(self.access.read()["invitations"], [])

    def wrong_numbers(self):
        for _ in range(3):
            row = self.start()
            self.assertEqual(self.approve(row, wrong=True, expected=409)["error"], "wrong_number")
            self.poll(row, "denied")
            self.assertNotIn(row["id"], self.cards())
        row = self.start()
        self.assertEqual(self.approve(row, expected=429)["error"], "connect_closed")
        self.poll(row, "waiting")
        self.assertEqual(self.access.read()["invitations"], [])

    def expired(self):
        row = self.start()
        later = time.monotonic() + row["seconds"] + 1
        with patch.object(requests_of(self.access), "_clock", lambda: later):
            self.poll(row, 401)
            self.assertEqual(self.cards(), {})

    def two_computers(self):
        first, second = self.start(), self.start()
        cards = self.cards()
        self.assertNotEqual(first[NUMBER], second[NUMBER])
        for row, other in ((first, second), (second, first)):
            self.assertIn(row[NUMBER], cards[row["id"]])
            self.assertNotIn(other[NUMBER], cards[row["id"]])
        self.approve(first)
        self.poll(first, "approved")
        self.poll(second, "waiting")
        self.assertEqual(self.cards(), {second["id"]: cards[second["id"]]})

    def replaced_link(self):
        first = self.start()
        self.approve(first)
        value = self.poll(first, "approved")
        computer = self.device(number=3, second_key=True)
        status, offer, _, _ = self.call(OPTIONS, {VALUE_FIELD: value})
        self.assertEqual(status, 200)
        made = computer.registration(raw(offer["publicKey"]["challenge"]), ORIGIN, NAME)
        status, proof, _, _ = self.call(REGISTER, {VALUE_FIELD: value, "credential": made})
        self.assertEqual(status, 200)
        answer = computer.assertion(raw(proof["publicKey"]["challenge"]), ORIGIN, NAME)

        second = self.start()
        self.approve(second)
        status, _, cookie, _ = self.call(SIGN_IN, {VALUE_FIELD: value, "credential": answer})
        self.assertEqual((status, cookie), (401, None))
        self.assertEqual(self.call(OPTIONS, {VALUE_FIELD: value})[0], 401)
        self.assertIsNone(self.access.passkey(text(computer.ident)))
        self.assertEqual(self.call(OPTIONS, {VALUE_FIELD: self.poll(second, "approved")})[0], 200)

    def without_touch(self):
        row = self.start()
        right = self.choice(row)
        offers = []
        for data in (right, self.choice(row, wrong=True), {**right, "id": secrets.token_hex(8)}):
            status, body, fresh, _ = self.call(APPROVE, data, cookie=self.cookie)
            self.assertEqual((status, body["error"], fresh), (401, "touch_needed", None))
            self.assertTrue(body["publicKey"].pop("challenge"))
            offers.append(body)
            self.poll(row, "waiting")
        self.assertEqual(offers, [offers[0]] * 3)
        self.assertEqual(self.call(DENY, {"id": row["id"]}, cookie=self.cookie)[0], 200)
        self.poll(row, "denied")

    def other_roles(self):
        row = self.start()
        data = self.choice(row)
        for account, role, number in (("moss", "operator", 2), ("kite", "viewer", 3)):
            _, cookie = self.add_person(account, role, number)
            for path, body in ((WAITING, None), (APPROVE, data), (DENY, {"id": row["id"]})):
                with self.subTest(role=role, path=path):
                    method = "GET" if path == WAITING else "POST"
                    self.assertEqual(self.call(path, body, method=method, cookie=cookie)[0], 403)
        self.poll(row, "waiting")

    def lost_phone(self):
        computer, cookie = self.connect(self.owner)
        data = {"passkey": public_id(text(self.phone.ident))}
        _, proof = self.touch_for(LOST, data, cookie, computer)
        status, report, _, _ = self.call(LOST, data, cookie=cookie, touch=proof)
        self.assertEqual(status, 200)
        self.assertIn(public_id(text(computer.ident)), [item["passkey"] for item in report["entries"]])

    def restart(self):
        row = self.start()
        self.poll(row, "waiting")
        self.server.shutdown()
        self.server = Server(Settings(self.config(self.access.path.parent)))
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.poll(row, 401)
        self.assertEqual(self.cards(), {})
        self.poll(self.start(), "waiting")

    def link_mode(self):
        row = self.start()
        data = self.choice(row)
        self.access.set_link_mode()
        for path, body in ((CONNECT_START, {}), (APPROVE, data)):
            status, answer, _, _ = self.call(path, body, cookie=self.cookie if body else None)
            self.assertEqual((status, answer["error"]), (409, "link_mode"))


# Give every row its own PasskeySite, access file, limits and audit stream.
for case in (
    ConnectSite.selected_account,
    ConnectSite.not_me,
    ConnectSite.wrong_numbers,
    ConnectSite.expired,
    ConnectSite.two_computers,
    ConnectSite.replaced_link,
    ConnectSite.without_touch,
    ConnectSite.other_roles,
    ConnectSite.lost_phone,
    ConnectSite.restart,
    ConnectSite.link_mode,
):
    setattr(ConnectSite, "test_" + case.__name__, case)
