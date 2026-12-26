"""Synthetic registrations and owner process snapshots."""

import os
import tempfile
import unittest
from pathlib import Path

from parlor_room import registry
from parlor_room.remote.local_chats import LocalChats
from test_history_paging import claude_row, encode


class LocalReads(unittest.TestCase):
    def test_live_owner_in_allowed_root_and_refuse_bad_registration(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            registrations = folder / "registrations"
            registrations.mkdir(mode=0o700)
            transcript = folder / "conversation.jsonl"
            with transcript.open("wb") as target:
                target.seek(34 * 1024 * 1024)
                target.write(b"\n" + encode(claude_row(["Newest synthetic answer"], 1)) + b"\n")
            registry.link(registrations, "claude", transcript=str(transcript), pid=os.getpid(), identifier="example")
            binding = {"provider": "claude", "local_id": "example"}
            local = LocalChats(folder, [folder])
            alive, snapshot = local.read(binding)
            self.assertTrue(alive)
            self.assertIn("Newest synthetic answer", [row["text"] for row in snapshot["events"]])
            self.assertFalse(snapshot["send"])
            self.assertNotIn("earlier", snapshot)
            self.assertFalse(LocalChats(folder, [folder / "elsewhere"]).read(binding)[0])
            registration = registrations / "example.json"
            registration.rename(registrations / "other.json")
            registration.symlink_to(registrations / "other.json")
            self.assertFalse(local.read(binding)[0])
