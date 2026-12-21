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

    def test_legacy_call(self):
        output = io.StringIO()
        with redirect_stderr(output):
            audit("send", "ok")
        record = json.loads(output.getvalue())
        self.assertIn("time", record)
        del record["time"]
        self.assertEqual(record, {"action": "send", "result": "ok"})
