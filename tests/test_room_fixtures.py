"""Shape tests for the two room fixtures (design card-171, section 4.7)."""
import json
import re
import unittest
from pathlib import Path

FIXTURES = Path(__file__).resolve().parent / "fixtures"

SNAPSHOT_KEYS = {
    "room_generation", "room", "messages", "earlier", "receipts", "allowance", "automation",
    "policy", "mute", "members", "images",
}
READ_KEYS = {
    "room", "room_generation", "you", "acked_through", "unread", "policy", "items", "triggers", "more",
}
WORDS = {
    "muted", "replied", "declined", "failed", "timeout", "stopped", "working", "read", "delivered",
    "no_response", "not_confirmed", "woken", "offline", "left_to_mailbox", "waiting",
}
MESSAGE_KEYS = ("id", "kind", "role", "text")


def load(name):
    with open(FIXTURES / name, encoding="utf-8") as handle:
        return json.load(handle)


def bad_words(snapshot):
    return [r["word"] for per in snapshot["receipts"].values() for r in per.values()
            if r["word"] not in WORDS]


def bad_messages(snapshot):
    return [m for m in snapshot["messages"] if any(k not in m for k in MESSAGE_KEYS)]


class SnapshotFixture(unittest.TestCase):
    def setUp(self):
        self.snap = load("room_snapshot.json")

    def test_exact_keys(self):
        # The file may still hold the key `turn`, always null, which the server no longer sends.
        self.assertIsNone(self.snap.pop("turn", None))
        self.assertEqual(set(self.snap), SNAPSHOT_KEYS)

    def test_fifteen_words(self):
        self.assertEqual(len(WORDS), 15)
        self.assertEqual(bad_words(self.snap), [])
        self.assertTrue(self.snap["receipts"])

    def test_unknown_word_is_caught(self):
        self.snap["receipts"]["x"] = {"m": {"word": "bogus"}}
        self.assertEqual(bad_words(self.snap), ["bogus"])

    def test_messages_have_row_keys(self):
        self.assertEqual(len(self.snap["messages"]), 4)
        self.assertEqual(bad_messages(self.snap), [])
        for m in self.snap["messages"]:
            self.assertIn("timestamp", m)

    def test_missing_message_key_is_caught(self):
        del self.snap["messages"][0]["role"]
        self.assertEqual(len(bad_messages(self.snap)), 1)

    def test_messages_in_seq_order(self):
        seqs = [m["seq"] for m in self.snap["messages"]]
        self.assertEqual(seqs, sorted(seqs))

    def test_receipt_keys_name_messages(self):
        ids = {m["id"] for m in self.snap["messages"]}
        self.assertLessEqual(set(self.snap["receipts"]), ids)


class ReadFixture(unittest.TestCase):
    def setUp(self):
        self.read = load("room_read.json")

    def test_nine_keys(self):
        self.assertEqual(set(self.read), READ_KEYS)
        self.assertEqual(len(self.read), 9)

    def test_you(self):
        self.assertEqual(self.read["you"], {"id": "planner-b", "handle": "planner-b"})

    def test_one_trigger_two_items(self):
        self.assertEqual(len(self.read["triggers"]), 1)
        self.assertEqual(len(self.read["items"]), 2)
        trig = self.read["triggers"][0]
        self.assertEqual(trig["seq"], 412)
        self.assertEqual(trig["ask"], "mention")
        self.assertRegex(trig["trigger"], r"^[a-f0-9]{32}$")
        self.assertRegex(trig["image"]["sha256"], r"^[a-f0-9]{64}$")
        self.assertEqual(trig["standing"], "local")

    def test_items(self):
        working, reply = self.read["items"]
        self.assertEqual(working["kind"], "working")
        self.assertEqual(working["for_seq"], 412)
        self.assertNotIn("trigger", working)
        self.assertEqual(reply["seq"], 414)
        self.assertEqual(reply["ref"], {"kind": "mail", "id": "t-4821a"})
        self.assertEqual(reply["outcome"]["state"], "uncertain")
        self.assertTrue(re.match(r"^k-[a-f0-9]{32}$", reply["outcome"]["key"]))

    def test_items_come_from_the_stored_sender(self):
        # A member's feed holds the messages of others only (section 6.1).
        snap = load("room_snapshot.json")
        handles = {m["id"]: m["handle"] for m in snap["members"]}
        stored = {m["id"]: m for m in snap["messages"]}
        for item in self.read["items"]:
            message = stored[item["msg_id"]]
            self.assertEqual(item["from"], handles[message["sender_id"]])
            self.assertNotEqual(item["from"], self.read["you"]["handle"])
            self.assertEqual((item["seq"], item["body"], item["time"]),
                             (message["seq"], message["text"], message["timestamp"]))

    def test_agrees_with_snapshot(self):
        snap = load("room_snapshot.json")
        self.assertEqual(self.read["room_generation"], snap["room_generation"])
        for key in ("id", "label", "kind", "form"):
            self.assertEqual(self.read["room"][key], snap["room"][key])


if __name__ == "__main__":
    unittest.main()
