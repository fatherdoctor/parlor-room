"""Synthetic registrations and owner process snapshots."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room import registry
from parlor_room.remote import local_chats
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

    def test_one_adapter_for_each_binding_until_its_registration_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            registrations = folder / "registrations"
            registrations.mkdir(mode=0o700)

            def write(name, text, number=1):
                with (folder / name).open("ab") as target:
                    target.write(encode(claude_row([text], number)) + b"\n")

            def link(identifier, name):
                registry.link(registrations, "claude", transcript=str(folder / name), pid=os.getpid(),
                              identifier=identifier)

            local = LocalChats(folder, [folder])

            def texts(identifier):
                alive, snapshot = local.read({"provider": "claude", "local_id": identifier})
                self.assertTrue(alive)
                return [row["text"] for row in snapshot["events"]]

            for name in ("rivet", "moss"):
                write(name, f"First of {name}")
                link(name, name)
            with patch.object(local_chats, "TranscriptAdapter", wraps=local_chats.TranscriptAdapter) as made:
                for _ in range(3):
                    for name in ("rivet", "moss"):
                        self.assertIn(f"First of {name}", texts(name))
                self.assertEqual(made.call_count, 2)
                write("rivet", "Second of rivet", 2)
                self.assertIn("Second of rivet", texts("rivet"))
                self.assertEqual(made.call_count, 2)
                write("kite", "Another conversation")
                link("rivet", "kite")
                self.assertIn("Another conversation", texts("rivet"))
                self.assertNotIn("First of rivet", texts("rivet"))
                self.assertEqual(made.call_count, 3)
                (registrations / "moss.json").unlink()
                self.assertFalse(local.read({"provider": "claude", "local_id": "moss"})[0])
                self.assertEqual(set(local.adapters), {"rivet"})
