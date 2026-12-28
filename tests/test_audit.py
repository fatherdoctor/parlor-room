import io
import json
import unittest
from contextlib import redirect_stderr
from unittest.mock import patch

from parlor_room.audit import audit


class AuditTests(unittest.TestCase):
    def test_allowed_fields(self):
        fields = dict(room_id="room-example", member_id="member-example",
                      correlation_id="request-example", code="accepted",
                      duration_ms=0, count=2)
        output = io.StringIO()
        with redirect_stderr(output):
            audit("send", "ok", **fields)
        record = json.loads(output.getvalue())
        self.assertIn("time", record)
        del record["time"]
        self.assertEqual(record, dict(action="send", result="ok", **fields))

    def test_unknown_field_raises_before_writing(self):
        output = io.StringIO()
        with patch("parlor_room.audit._STRICT_FIELDS", True), redirect_stderr(output):
            with self.assertRaisesRegex(ValueError, "body"):
                audit("send", "ok", count=1, body="example message")
        self.assertEqual(output.getvalue(), "")

    def test_service_drops_unknown_field(self):
        output = io.StringIO()
        with redirect_stderr(output):
            audit("send", "ok", count=1, body="example message")
        record = json.loads(output.getvalue())
        self.assertEqual(record["count"], 1)
        self.assertNotIn("body", record)

    def test_actor_fields(self):
        for old_role, new_role in ((None, "viewer"), ("viewer", "operator"), ("operator", "owner"), ("owner", None)):
            fields = dict(actor_id="actor-example", subject_id="subject-example", device_id="device-example",
                          pair_id="pair-example", old_role=old_role, new_role=new_role, passkey="0a1b2c3d4e5f")
            output = io.StringIO()
            with self.subTest(old_role=old_role, new_role=new_role), \
                    patch("parlor_room.audit._STRICT_FIELDS", True), redirect_stderr(output):
                audit("change_role", "ok", **fields)
                record = json.loads(output.getvalue())
                del record["time"]
                self.assertEqual(record, dict(action="change_role", result="ok", **fields))

    def test_refused_values(self):
        for field, value in (("old_role", "secret-example"), ("new_role", "secret-example"), ("new_role", "Owner"),
                             ("new_role", ""), ("new_role", ["owner"]), ("key", "secret-example"),
                             # A passkey is named by its short public ID only: no credential ID and no key.
                             ("passkey", "secret-example"), ("passkey", "0a1b2c3d4e5f" * 2),
                             ("passkey", {"x": "secret-example"}),
                             ("permissions", "a secret-example"), ("permissions", "0a" * 32), ("permissions", None)):
            with self.subTest(field=field, value=value):
                output = io.StringIO()
                with patch("parlor_room.audit._STRICT_FIELDS", True), redirect_stderr(output):
                    with self.assertRaises(ValueError) as raised:
                        audit("change_role", "ok", actor_id="actor-example", **{field: value})
                self.assertEqual(output.getvalue(), "")
                self.assertIn(field, str(raised.exception))
                self.assertNotIn("secret-example", str(raised.exception))

                with redirect_stderr(output):
                    audit("change_role", "ok", actor_id="actor-example", **{field: value})
                record = json.loads(output.getvalue())
                del record["time"]
                self.assertEqual(record, {"action": "change_role", "result": "ok", "actor_id": "actor-example"})

    def test_legacy_call(self):
        output = io.StringIO()
        with redirect_stderr(output):
            audit("send", "ok")
        record = json.loads(output.getvalue())
        self.assertIn("time", record)
        del record["time"]
        self.assertEqual(record, {"action": "send", "result": "ok"})
