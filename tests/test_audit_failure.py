import errno
import io
import json
import unittest
from contextlib import redirect_stderr
from unittest.mock import patch

from parlor_room.audit import audit


class FullStream(io.StringIO):
    def write(self, text):
        raise OSError(errno.ENOSPC, "No space left on device")


class FullDisk(io.RawIOBase):
    """A raw file that fails while `full` is set, to put under a real buffered text stream."""

    def __init__(self):
        self.full = True
        self.data = b""

    def writable(self):
        return True

    def write(self, data):
        if self.full:
            raise OSError(errno.ENOSPC, "No space left on device")
        self.data += bytes(data)
        return len(data)


def records(text):
    found = [json.loads(line) for line in text.splitlines()]
    for record in found:
        del record["time"]
    return found


class AuditFailureTests(unittest.TestCase):
    def setUp(self):
        # Each test starts with no lost records and leaves none for the other tests.
        lost = patch("parlor_room.audit._lost", 0)
        lost.start()
        self.addCleanup(lost.stop)

    def test_full_disk_does_not_raise(self):
        with redirect_stderr(FullStream()):
            self.assertIsNone(audit("send", "accepted"))

    def test_closed_stream_does_not_raise(self):
        stream = io.StringIO()
        stream.close()
        with redirect_stderr(stream):
            self.assertIsNone(audit("send", "accepted"))

    def test_lost_records_are_reported_once(self):
        with redirect_stderr(FullStream()):
            for _ in range(3):
                audit("send", "accepted")
        output = io.StringIO()
        with redirect_stderr(output):
            audit("enroll", "accepted")
            audit("send", "failed")
        self.assertEqual(records(output.getvalue()), [
            {"action": "audit", "result": "lost", "count": 3},
            {"action": "enroll", "result": "accepted"},
            {"action": "send", "result": "failed"},
        ])

    def test_buffered_stream_reports_once_after_recovery(self):
        disk = FullDisk()
        stream = io.TextIOWrapper(io.BufferedWriter(disk), encoding="utf-8", line_buffering=True)
        with redirect_stderr(stream):
            for _ in range(3):
                audit("send", "accepted")
            disk.full = False
            audit("enroll", "accepted")
        found = records(disk.data.decode("utf-8"))
        self.assertEqual([record for record in found if record["action"] == "audit"],
                         [{"action": "audit", "result": "lost", "count": 3}])
        self.assertEqual(found[-1], {"action": "enroll", "result": "accepted"})

    def test_strict_field_still_raises(self):
        output = io.StringIO()
        with patch("parlor_room.audit._STRICT_FIELDS", True), redirect_stderr(output):
            with self.assertRaisesRegex(ValueError, "body"):
                audit("send", "accepted", body="example message")
        self.assertEqual(output.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
