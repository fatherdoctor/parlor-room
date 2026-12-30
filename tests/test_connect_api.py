"""Connection by number over HTTP with a synthetic authenticator."""

import json
import secrets
from dataclasses import replace
from unittest.mock import patch

from parlor_room import access_history, audit, connect_requests, enroll_limit, routes
from parlor_room import server  # Import the dispatcher with its full ceremony list before the fixture below.
from parlor_room.access import digest, public_id
from parlor_room.connect_requests import POLL_FIELD, VALUE_FIELD
from passkey_fakes import text

# The shared authenticator fixture unpacks exactly the three passkey paths at import.
# Restore all six paths before any server starts.
with patch.object(routes, "CEREMONIES", routes.PASSKEY_CEREMONIES):
    from passkey_site import OPTIONS, ORIGIN, PasskeySite


START, POLL, CANCEL, WAITING, APPROVE, DENY = (
    "/api/connect/" + path for path in ("start", "poll", "cancel", "waiting", "approve", "deny"))
BROWSER = "Mozilla/5.0 (X11; Linux x86_64) Gecko/20100101 Firefox/126.0"


def claim(row):
    return {"id": row["id"], POLL_FIELD: row[POLL_FIELD]}


def body(row, account, wrong=False):
    number = row["number"]
    if wrong:
        number = str(10 + (int(number) - 9) % 90)
    return {"id": row["id"], "account": account, "number": number}


class ConnectTests(PasskeySite):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(audit, "_STRICT_FIELDS", True))
        self.phone, self.cookie = self.turn_on()

    def start(self, **kwargs):
        status, row, fresh, _ = self.call(START, **kwargs)
        self.assertEqual((status, fresh), (200, None))
        self.assertEqual(set(row), {"id", POLL_FIELD, "number", "seconds", "canonical_origin"})
        self.assertEqual((row["canonical_origin"], row["seconds"]), (ORIGIN, 180))
        return row

    def waiting(self):
        status, data, _, _ = self.call(WAITING, method="GET", cookie=self.cookie)
        self.assertEqual(status, 200)
        return data

    def approve(self, data):
        _, proof = self.touch_for(APPROVE, data, self.cookie, self.phone)
        status, answer, fresh, _ = self.call(APPROVE, data, cookie=self.cookie, touch=proof)
        self.assertIsNotNone(fresh)
        self.cookie = fresh
        return status, answer

    def check_record(self, action, result, reason=None, **fields):
        record = self.records()[-1]
        self.assertEqual((record["action"], record["result"], record.get("code")), (action, result, reason))
        for name, value in fields.items():
            self.assertEqual(record[name], value)

    def test_roles_and_modes(self):
        roles = [(None, None), ("viewer", self.add_person("moss", "viewer", 2)[1]),
                 ("operator", self.add_person("kite", "operator", 3)[1]), ("owner", self.cookie)]
        for mode in ("passkey", "link"):
            if mode == "link":
                self.access.set_link_mode()
            for role, cookie in roles:
                refused = 403 if role else 401
                owner = role == "owner"
                for path, status in (
                    (START, 200 if mode == "passkey" else 409), (POLL, 401), (CANCEL, 401),
                    (WAITING, 200 if owner else refused), (DENY, 404 if owner else refused),
                    (APPROVE, (401 if mode == "passkey" else 409) if owner else refused),
                ):
                    with self.subTest(mode=mode, role=role, path=path):
                        method = "GET" if path == WAITING else "POST"
                        answer = self.call(path, cookie=cookie, method=method)
                        self.assertEqual(answer[0], status)
                        if status == 409:
                            self.assertEqual(answer[1]["error"], "link_mode")
                            self.check_record("connect_" + path.split("/")[-1], "refused", "link_mode")

    def test_ceremony_body_limits_and_site_name(self):
        data = claim(self.start())
        for path, size, payload in ((START, 256, {}), (POLL, 512, data), (CANCEL, 512, data)):
            with self.subTest(path=path):
                raw = json.dumps(payload).encode().ljust(size)
                self.assertEqual(self.call(path, raw + b" ")[0], 409)
                self.assertEqual(self.call(path, raw)[0], 200)
        self.assertEqual(self.call(START, {"extra": True})[0], 409)
        with patch.object(self.settings, "site", replace(self.settings.site, sign_in=None)):
            self.assertEqual(self.call(START)[0], 409)
            self.check_record("connect_start", "refused", "name")

    def test_owner_list_and_deny(self):
        _, self.cookie = self.add_person("moss", "owner", 2)
        row = self.start(headers={"User-Agent": BROWSER})
        self.check_record("connect_start", "accepted", correlation_id=row["id"])
        listing = self.waiting()
        self.assertEqual([item["id"] for item in listing["accounts"]], ["moss", self.owner])
        self.assertEqual(listing["default_account"], "moss")
        card, = listing["waiting"]
        self.assertEqual(set(card), {"id", "name", "kind", "age_seconds", "expires_in", "choices"})
        self.assertEqual((card["id"], card["name"], card["kind"]), (row["id"], "Linux computer", "computer"))
        self.assertEqual(card["age_seconds"] + card["expires_in"], 180)
        self.assertIn(row["number"], card["choices"])
        self.assertEqual(len(set(card["choices"])), 4)
        self.assertNotIn(row[POLL_FIELD], json.dumps(listing))
        for status, result, code in ((200, "accepted", None), (404, "refused", "unknown_request")):
            before = len(self.records())
            self.assertEqual(self.call(DENY, {"id": row["id"]}, cookie=self.cookie)[0], status)
            self.assertEqual(len(self.records()), before + 1)
            self.check_record("connect_deny", result, code, correlation_id=row["id"])
        before = self.records()
        self.assertEqual(self.call(POLL, claim(row))[1], {"status": "denied"})
        self.assertEqual(self.records(), before)
        self.assertEqual(self.call(POLL, claim(row))[0], 401)

    def test_only_wrong_words_keep_a_place(self):
        row = self.start()
        value = secrets.token_hex(32)
        wrong = {**claim(row), POLL_FIELD: value}
        with patch.object(enroll_limit, "PEER_PLACES", 2):
            self.assertEqual(self.call(CANCEL, wrong)[0], 401)
            self.check_record("connect_cancel", "unauthorized")
            before = self.records()
            for _ in range(90):
                status, data, _, _ = self.call(POLL, claim(row))
                self.assertEqual((status, data["status"]), (200, "waiting"))
                self.assertTrue(0 < data["seconds_left"] <= 180)
            self.assertEqual(self.records(), before)
            self.assertEqual(self.call(POLL, wrong)[0], 401)
            self.check_record("connect_poll", "unauthorized")
            status, data, _, _ = self.call(POLL, claim(row))
            self.assertEqual(status, 429)
            self.assertGreater(data["retry_after"], 0)
            self.check_record("connect_poll", "throttled")
        self.assertEqual(self.call(CANCEL, claim(row))[:2], (200, {"ok": True}))
        self.check_record("connect_cancel", "accepted", correlation_id=row["id"])
        self.assertEqual(self.call(POLL, claim(row))[0], 401)
        self.assertNotIn(value, self.log.getvalue())

    def test_start_limits(self):
        with patch.object(connect_requests, "NUMBERS", tuple(str(n) for n in range(10, 14))):
            first = self.start()
            self.assertEqual(self.call(START)[0], 429)
            self.check_record("connect_start", "throttled", "numbers")
        rows = [first] + [self.start() for _ in range(3)]
        self.assertEqual(self.call(START)[0], 429)
        self.check_record("connect_start", "throttled", "places")
        for row in rows:
            self.assertEqual(self.call(CANCEL, claim(row))[0], 200)
        for _ in range(6):
            self.assertEqual(self.call(CANCEL, claim(self.start()))[0], 200)
        self.assertEqual(self.call(START)[0], 429)
        self.check_record("connect_start", "throttled", "hour")

    def test_no_lookup_before_touch_and_exact_body_required(self):
        row = self.start()
        right, wrong = body(row, self.owner), body(row, self.owner, wrong=True)
        missing = {**right, "id": secrets.token_hex(8)}
        _, old = self.add_person("moss", "owner", 2, make_passkey=False)
        self.assertEqual(self.call(APPROVE, right, cookie=old)[:2], (403, {"error": "passkey_needed"}))
        before = self.access.read()
        offers = []
        for data in (right, wrong, missing):
            offer, proof = self.touch_for(APPROVE, data, self.cookie, self.phone)
            offer.pop("challenge")
            offers.append(offer)
        self.assertEqual(offers, [offers[0]] * 3)
        self.assertEqual(self.call(APPROVE, right, cookie=self.cookie, touch=proof)[0], 401)
        self.assertEqual(self.access.read(), before)
        self.assertEqual(self.call(POLL, claim(row))[1]["status"], "waiting")
        self.assertEqual(self.approve(missing), (404, {"error": "unknown_request"}))
        self.check_record("connect_approve", "refused", "unknown_request")
        self.assertEqual(self.approve(right), (200, {"ok": True}))
        self.assertEqual(self.approve(right)[0], 404)

    def test_wrong_number_before_account_and_hour_before_lookup(self):
        for _ in range(3):
            row = self.start()
            self.assertEqual(self.approve(body(row, "kite", wrong=True)), (409, {"error": "wrong_number"}))
            self.check_record("connect_approve", "refused", "wrong_number")
            self.assertEqual(self.call(POLL, claim(row))[1], {"status": "denied"})
        self.closed()

    def closed(self):
        row = self.start()
        data = body(row, self.owner)
        for attempt in ({**data, "id": secrets.token_hex(8)}, data):
            self.assertEqual(self.approve(attempt), (429, {"error": "connect_closed"}))
            self.check_record("connect_approve", "throttled", "connect_closed")
        self.assertEqual(self.call(POLL, claim(row))[1]["status"], "waiting")
        self.phone, self.cookie = self.add_person("rivet", "owner", 4)
        self.assertEqual(self.approve(data)[0], 200)

    def test_six_approvals_and_one_live_link_per_account(self):
        value = None
        for _ in range(6):
            row = self.start()
            self.assertEqual(self.approve(body(row, self.owner))[0], 200)
            if value:
                self.assertEqual(self.call(OPTIONS, {VALUE_FIELD: value})[0], 401)
            value = self.call(POLL, claim(row))[1][VALUE_FIELD]
        self.assertEqual(self.call(OPTIONS, {VALUE_FIELD: value})[0], 200)
        self.closed()

    def test_account_checks_deny_and_filter_the_list(self):
        self.add_person("moss", "viewer", 2)
        self.add_person("kite", "operator", 3)
        self.access.change(lambda data: data["accounts"][1].update(enabled=False))
        for number in range(4, 11):
            value = self.access.issue(account="kite")
            self.assertEqual(self.enroll_with_link(value, self.device("kite", number))[0], 200)
        self.assertEqual([a["id"] for a in self.waiting()["accounts"]], [self.owner])
        maker = {"session": self.access.principal(self.cookie).device_id,
                 "account": self.owner, "passkey": text(self.phone.ident)}
        self.access.change(lambda data: data["acts"].extend(
            access_history.account_act(maker, "kite", {"enabled": True}, data["sign_in"]["changed"], f"s{n}")
            for n in range(access_history.MAX_ACTS)))
        for account, code in (("scout", "account_off"), ("moss", "account_off"),
                              ("kite", "passkeys_full"), (self.owner, "history_full")):
            with self.subTest(account=account):
                row = self.start()
                self.assertEqual(self.approve(body(row, account)), (409, {"error": code}))
                self.check_record("connect_approve", "refused", code)
                self.assertEqual(self.call(POLL, claim(row))[1], {"status": "denied"})
        self.assertEqual(self.access.read()["invitations"], [])

    def test_link_maker_history_and_audit(self):
        self.add_person("moss", "viewer", 2)
        row = self.start(headers={"User-Agent": BROWSER})
        maker = {"session": self.access.principal(self.cookie).device_id,
                 "account": self.owner, "passkey": text(self.phone.ident)}
        self.assertEqual(self.approve(body(row, "moss")), (200, {"ok": True}))
        self.check_record("connect_approve", "accepted", correlation_id=row["id"], actor_id=self.owner,
                          device_id=maker["session"], subject_id="moss", passkey=public_id(maker["passkey"]))
        record = self.access.read()
        link, = record["invitations"]
        self.assertEqual((link["by"], link["purpose"], link["account"], record["acts"]),
                         (maker, "passkey", "moss", []))
        status, answer, fresh, _ = self.call(POLL, claim(row))
        self.assertEqual((status, answer["status"], fresh), (200, "approved", None))
        self.check_record("connect_poll", "accepted", "claimed", correlation_id=row["id"])
        value = answer[VALUE_FIELD]
        self.assertEqual(self.call(POLL, claim(row))[0], 401)
        computer = self.device("moss", 3)
        self.assertEqual(self.enroll_with_link(value, computer)[0], 200)
        act, = self.access.read()["acts"]
        self.assertEqual((act["kind"], act["by"], act["account"], act["passkey"]),
                         ("link", maker, "moss", text(computer.ident)))
        for private in (row[POLL_FIELD], digest(row[POLL_FIELD]), value, digest(value), BROWSER,
                        json.dumps(row["number"]), maker["passkey"], self.server.server_address[0]):
            self.assertNotIn(private, self.log.getvalue())
