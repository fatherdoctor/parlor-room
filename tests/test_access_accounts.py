"""Sign-in, revocation and recovery across accounts."""

import json
import secrets
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from parlor_room.access import Access, digest


class AccountsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "access.json"
        self.access = Access(self.path)
        self.value = self.access.redeem(self.access.issue())
        self.owner = self.access.principal(self.value).account_id

    def add(self):
        self.access.change(lambda data: data["accounts"].append({"id": "moss", "label": "Moss"}))

    def update(self, **fields):
        self.access.change(lambda data: data["accounts"][-1].update(fields))

    def test_one_winner(self):
        pending = self.access.issue()
        start = threading.Barrier(2)

        def redeem():
            start.wait(timeout=5)
            return Access(self.path).redeem(pending)

        with ThreadPoolExecutor(2) as pool:
            tries = [pool.submit(redeem) for _ in range(2)]
            results = [attempt.result() for attempt in tries]
        self.assertEqual(results.count(None), 1)
        self.assertEqual(sum(map(self.access.allows, results)), 1)

    def test_expiry_and_daily_use(self):
        now = time.time()
        pending = self.access.issue()
        first, = self.access.accounts()["devices"]
        with patch("parlor_room.access.time.time", return_value=now + 601):
            self.assertIsNone(self.access.redeem(pending))
        with patch("parlor_room.access.time.time", return_value=now + 86400):
            with self.access.locked():
                self.assertTrue(self.access.allows(self.value))
            later, = self.access.accounts()["devices"]
            self.assertGreater(later["last_used_day"], first["last_used_day"])
            self.assertEqual(later["expires"], first["expires"])
        with patch("parlor_room.access.time.time", return_value=first["issued"] + 30 * 86400):
            self.assertFalse(self.access.allows(self.value))
            self.assertEqual(self.access.accounts()["devices"], [])

    def test_fifth_device_waits_for_space(self):
        values = [self.value] + [self.access.redeem(self.access.issue()) for _ in range(3)]
        pending = self.access.issue()
        self.assertIsNone(self.access.redeem(pending))
        self.assertTrue(all(map(self.access.allows, values)))
        self.add()
        self.assertTrue(self.access.allows(self.access.redeem(self.access.issue(account="moss"))))
        self.access.sign_out(digest(values.pop()))
        self.assertTrue(self.access.allows(self.access.redeem(pending)))
        self.assertTrue(all(map(self.access.allows, values)))

    def test_last_enabled_owner(self):
        self.add()
        self.update(role="owner", enabled=False)
        for edit in (lambda rows: rows.pop(0), lambda rows: rows[0].update(enabled=False),
                     lambda rows: rows[0].update(role="viewer")):
            with self.subTest(edit=edit):
                before = self.path.read_bytes()
                with self.assertRaises(ValueError):
                    self.access.change(lambda data: edit(data["accounts"]))
                self.assertEqual(self.path.read_bytes(), before)
                self.assertTrue(self.access.allows(self.value))

    def test_policy_changes_end_links_and_devices(self):
        self.add()
        for fields in ({"role": "operator"}, {"mail": ["box-1"]}, {"enabled": False}):
            with self.subTest(fields=fields):
                value = self.access.redeem(self.access.issue(account="moss"))
                pending = self.access.issue(account="moss")
                before = self.access.principal(value)
                self.update(label="Kite")
                self.assertEqual(self.access.principal(value), before)
                self.update(**fields)
                self.assertEqual(self.access.accounts()["accounts"][-1]["revision"], before.revision + 1)
                if "enabled" in fields:
                    with self.assertRaises(ValueError):
                        self.access.issue(account="moss")
                    self.update(enabled=True)
                self.assertIsNone(self.access.principal(value))
                self.assertIsNone(self.access.redeem(pending))
                self.assertTrue(self.access.allows(self.value))

    def test_account_selection_and_global_reset(self):
        self.add()
        earlier = self.access.issue(account="moss")
        pending = self.access.issue(account="moss")
        self.assertIsNone(self.access.redeem(earlier))
        owner_link = self.access.issue(account=self.owner)
        for options in ({}, {"account": "kite"}, {"reset": True, "account": "moss"}):
            with self.assertRaises(ValueError):
                self.access.issue(**options)
        value = self.access.redeem(pending)
        self.assertEqual(self.access.principal(value).role, "viewer")
        before = self.access.accounts()["accounts"]
        fresh = self.access.issue(reset=True)
        self.assertEqual(self.access.accounts()["accounts"], before)
        self.assertIsNone(self.access.redeem(owner_link))
        self.assertFalse(self.access.allows(value))
        self.assertFalse(self.access.allows(self.value))
        self.assertEqual(self.access.principal(self.access.redeem(fresh)).account_id, self.owner)
        self.update(role="owner")
        with self.assertRaises(ValueError):
            self.access.issue(reset=True)
        fresh = self.access.issue(reset=True, account="moss")
        self.assertEqual(self.access.principal(self.access.redeem(fresh)).account_id, "moss")

    def test_switch_is_atomic(self):
        self.add()
        pending = self.access.issue(account="moss")
        with patch("parlor_room.access.os.replace", side_effect=OSError):
            with self.assertRaises(OSError):
                self.access.redeem(pending, previous=self.value)
        self.assertTrue(self.access.allows(self.value))
        value = self.access.redeem(pending, previous=self.value)
        self.assertFalse(self.access.allows(self.value))
        self.assertEqual(self.access.principal(value).account_id, "moss")

    def test_private_values_and_account_limit(self):
        pending = self.access.issue()
        listing = self.access.accounts()
        for value in (self.value, pending):
            self.assertNotIn(value, self.path.read_text())
            self.assertNotIn(value, json.dumps(listing))
            self.assertNotIn(digest(value), json.dumps(listing))
        listing["accounts"][0]["mail"].append("box-1")
        self.assertEqual(self.access.principal(self.value).mail, ())
        self.access.change(lambda data: data["accounts"].extend(
            {"id": secrets.token_hex(6), "label": "Kite"} for _ in range(15)))
        with self.assertRaises(ValueError):
            self.add()
        self.assertEqual(len(self.access.accounts()["accounts"]), 16)
