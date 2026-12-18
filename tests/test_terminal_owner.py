import json
import os
import socket
import tempfile
import unittest
from pathlib import Path

from parlor_room.terminal_owner import RegisteredGate, read_registration
from parlor_room.transcript import process_start


@unittest.skipIf(os.geteuid() == 0, "owner gate must run without root")
class RegisteredGateTests(unittest.TestCase):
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

    def test_gate_refuses_replaced_process_and_socket(self):
        with tempfile.TemporaryDirectory() as tmp, socket.socket(socket.AF_UNIX) as original:
            root = Path(tmp)
            socket_path = root / "native.sock"
            original.bind(str(socket_path))
            pid = os.getpid()
            ticks = process_start(pid)
            config = {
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
                    "phase_offset": 0,
                    "profiles": {},
                    "queues_while_busy": False,
                },
            }
            gate = RegisteredGate(config)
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
