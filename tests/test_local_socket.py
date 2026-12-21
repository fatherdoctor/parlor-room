import os
import socketserver
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room.local_socket import unix_server


@unittest.skipUnless(hasattr(socketserver, "UnixStreamServer"), "requires Unix domain sockets")
class LocalSocketTests(unittest.TestCase):
    def current_umask(self):
        value = os.umask(0o022)
        os.umask(value)
        return value

    def test_unix_server_binds_without_wider_mode_window_and_restores_umask(self):
        previous_umask = os.umask(0o022)
        self.addCleanup(os.umask, previous_umask)

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "s.sock"
            modes_at_bind = []
            original_bind = socketserver.UnixStreamServer.server_bind

            def record_mode_after_bind(server_self):
                original_bind(server_self)
                modes_at_bind.append(stat.S_IMODE(os.stat(path).st_mode))

            with patch.object(socketserver.UnixStreamServer, "server_bind", record_mode_after_bind):
                with unix_server(path, socketserver.BaseRequestHandler):
                    self.assertEqual(len(modes_at_bind), 1)
                    self.assertEqual(modes_at_bind[0] & ~0o660, 0)
                    self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o660)
                    self.assertEqual(self.current_umask(), 0o022)

    def test_unix_server_restores_umask_when_bind_fails(self):
        previous_umask = os.umask(0o022)
        self.addCleanup(os.umask, previous_umask)

        with tempfile.TemporaryDirectory() as tmp:
            missing_path = Path(tmp) / "missing" / "s.sock"
            with self.assertRaises(OSError):
                unix_server(missing_path, socketserver.BaseRequestHandler)
            self.assertEqual(self.current_umask(), 0o022)


if __name__ == "__main__":
    unittest.main()
