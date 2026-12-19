import json
import os
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room.terminal_owner import RegisteredGate, read_registration
from parlor_room.transcript import process_start


@unittest.skipIf(os.geteuid() == 0, "owner gate must run without root")
class RegisteredGateTests(unittest.TestCase):
    def make_config(self, root, socket_path, pid, ticks, **extra):
        return {
            "provider": "claude",
            "owner_tag": "1" * 32,
            "owner_process": {"pid": pid, "start_ticks": ticks},
            "tmux_socket": str(socket_path),
            "gate_socket": str(root / "bridge.sock"),
            "transcript": str(root / "view.jsonl"),
            "input_lock": str(root / "input.lock"),
            "caller_uid": os.geteuid(),
            "pane": "%1",
            "automatic": {
                "pane_pid": pid,
                "pane_start_ticks": ticks,
                "enable_file": str(root / "enable"),
            },
            **extra,
        }

    def test_owner_registration_refuses_other_users_permissions_and_links(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "registration.json"
            path.write_text(json.dumps({"provider": "claude"}))
            path.chmod(0o600)
            self.assertEqual(read_registration(path), {"provider": "claude"})
            path.chmod(0o640)
            with self.assertRaises(ValueError):
                read_registration(path)
            link = Path(tmp) / "link"
            link.symlink_to(path)
            with self.assertRaises(OSError):
                read_registration(link)

    @patch("parlor_room.terminal_owner.foreground_in_pane", new=lambda *args: True)
    def test_gate_refuses_replaced_process_and_socket(self):
        with tempfile.TemporaryDirectory() as tmp, socket.socket(socket.AF_UNIX) as original:
            root = Path(tmp)
            socket_path = root / "native.sock"
            original.bind(str(socket_path))
            pid = os.getpid()
            ticks = process_start(pid)
            gate = RegisteredGate(self.make_config(root, socket_path, pid, ticks))
            self.assertEqual(gate.tag_option, "@parlor_room_owner")
            self.assertTrue(gate.owner_current())
            gate.owner_ticks = ticks + 1
            self.assertFalse(gate.owner_current())
            gate.owner_ticks = ticks
            socket_path.unlink()
            with socket.socket(socket.AF_UNIX) as replacement:
                replacement.bind(str(socket_path))
                self.assertFalse(gate.owner_current())
                self.assertEqual(gate.status()["reason"], "unavailable")

    @patch("parlor_room.terminal_owner.foreground_in_pane", new=lambda *args: True)
    def test_rediscover_finds_restarted_pane_and_refuses_unrelated_or_wrong_owner(self):
        with tempfile.TemporaryDirectory() as tmp, socket.socket(socket.AF_UNIX) as native:
            root = Path(tmp)
            socket_path = root / "native.sock"
            native.bind(str(socket_path))
            pid = os.getpid()
            ticks = process_start(pid)
            gate = RegisteredGate(self.make_config(
                root, socket_path, pid, ticks,
                session_name="claude-desk", session_id="desk-01",
            ))
            old_generation = gate.generation
            # Simulate the original process dying.
            gate.owner_ticks = ticks + 99
            self.assertFalse(gate.owner_current())

            panes = [
                f"%1\t{pid}\t1\tclaude-desk\tdesk-01\tclaude",
                f"%2\t{pid}\t0\tclaude-desk\tdesk-01\tclaude",
                f"%3\t{pid + 100}\t0\tother-session\tother-01\tbash",
            ]
            tag = "1" * 32

            def fake_call(command, *args, **kwargs):
                if command == "show-options":
                    return (tag + "\n").encode()
                if command == "list-panes":
                    return ("\n".join(panes) + "\n").encode()
                raise AssertionError(command)

            gate.call = fake_call
            with patch("parlor_room.terminal_owner.pane_descendants", return_value=[(pid, ticks, 0)]), \
                    patch("parlor_room.terminal_owner.process_command", return_value=("claude", ["claude"])):
                self.assertTrue(gate.rediscover())
            self.assertEqual(gate.pane, "%2")
            self.assertEqual(gate.owner_ticks, ticks)
            self.assertNotEqual(gate.generation, old_generation)

            # Unrelated process (bash) in the same session must never be rediscovered.
            gate.owner_ticks = ticks + 99
            with patch("parlor_room.terminal_owner.pane_descendants", return_value=[(pid, ticks, 0)]), \
                    patch("parlor_room.terminal_owner.process_command", return_value=("bash", ["bash"])):
                self.assertFalse(gate.rediscover())

            # Process owned by another UID (process_identity returns None) must never be rediscovered.
            with patch("parlor_room.terminal_owner.process_identity", return_value=None):
                self.assertFalse(gate.rediscover())

            # Ambiguous match (two live matching panes) must fail closed.
            panes = [
                f"%2\t{pid}\t0\tclaude-desk\tdesk-01\tclaude",
                f"%4\t{pid}\t0\tclaude-desk\tdesk-01\tclaude",
            ]
            with patch("parlor_room.terminal_owner.pane_descendants", return_value=[(pid, ticks, 0)]), \
                    patch("parlor_room.terminal_owner.process_command", return_value=("claude", ["claude"])):
                self.assertFalse(gate.rediscover())

            # Wrong server owner tag must fail closed.
            panes = [f"%2\t{pid}\t0\tclaude-desk\tdesk-01\tclaude"]
            tag = "0" * 32
            with patch("parlor_room.terminal_owner.pane_descendants", return_value=[(pid, ticks, 0)]), \
                    patch("parlor_room.terminal_owner.process_command", return_value=("claude", ["claude"])):
                self.assertFalse(gate.rediscover())

    def test_rediscover_requires_session_identity_and_foreground(self):
        with tempfile.TemporaryDirectory() as tmp, socket.socket(socket.AF_UNIX) as native:
            root = Path(tmp)
            socket_path = root / "native.sock"
            native.bind(str(socket_path))
            pid = os.getpid()
            ticks = process_start(pid)
            gate = RegisteredGate(self.make_config(root, socket_path, pid, ticks))
            gate.owner_ticks = ticks + 99
            self.assertFalse(gate.owner_current())

            retagged = []
            panes = [f"%0\t{pid}\t0\tfixture-desk\t\tbash"]

            def fake_call(command, *args, **kwargs):
                if command == "show-options":
                    self.assertIn("-q", args)
                    return b"\n"
                if command == "list-panes":
                    return ("\n".join(panes) + "\n").encode()
                if command == "set-option":
                    retagged.append(args)
                    return b""
                raise AssertionError(command)

            gate.call = fake_call

            gate.session_name = "fixture-desk"
            # Background child on a real PTY (pgrp != tpgid) must be refused.
            bg_stat = lambda p, uid: (1, 200, 34823, 100, ticks) if p == pid else None
            with patch("parlor_room.terminal_owner.pane_descendants", return_value=[(pid, ticks, 0)]), \
                    patch("parlor_room.terminal_owner.process_command", return_value=("claude", ["claude"])), \
                    patch("parlor_room.terminal_owner.process_stat", side_effect=bg_stat):
                self.assertFalse(gate.rediscover())
                self.assertEqual(retagged, [])

            # Foreground provider (pgrp == tpgid on same PTY) on a restarted untagged owner socket recovers and re-tags.
            fg_stat = lambda p, uid: (1, 100, 34823, 100, ticks) if p == pid else None
            with patch("parlor_room.terminal_owner.pane_descendants", return_value=[(pid, ticks, 0)]), \
                    patch("parlor_room.terminal_owner.process_command", return_value=("claude", ["claude"])), \
                    patch("parlor_room.terminal_owner.process_stat", side_effect=fg_stat):
                gate.session_name = None
                self.assertFalse(gate.rediscover())
                self.assertEqual(retagged, [])
                gate.session_name = "fixture-desk"
                self.assertTrue(gate.rediscover())
            with patch("parlor_room.terminal_owner.process_stat", side_effect=bg_stat):
                self.assertFalse(gate.owner_current())
            with patch("parlor_room.terminal_owner.process_stat", return_value=(1, 100, 0, -1, ticks)):
                self.assertFalse(gate.owner_current())
            self.assertEqual(gate.pane, "%0")
            self.assertEqual(gate.session_name, "fixture-desk")
            self.assertEqual(retagged, [("-s", "@parlor_room_owner", "1" * 32)])

            # Status advertises live owner_process when available.
            with patch.object(gate, "inspect", return_value=("ready", ("fp",))):
                st = gate.status()
            self.assertTrue(st["available"])
            self.assertEqual(st["owner_process"], {"pid": pid, "start_ticks": ticks})
