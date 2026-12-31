"""How long a reply of the send gate may be for the real client. All names and texts are invented."""

import contextlib
import json
import os
import socket
import socketserver
import tempfile
import threading
import unittest
from pathlib import Path

from parlor_room.local_socket import unix_server
from parlor_room.transcript import MAX_GATE_REPLY, MAX_PERMISSION_LIST, TranscriptAdapter


WAIT = 10


@unittest.skipUnless(hasattr(socket, "SO_PEERCRED") and os.geteuid(), "requires Linux and an unprivileged account")
class ReplyLimitTests(unittest.TestCase):
    def test_only_the_list_may_be_longer_than_the_other_replies(self):
        class Sized(socketserver.BaseRequestHandler):
            def handle(self):
                with self.request.makefile("rb") as stream:
                    request = json.loads(stream.readline())
                empty = len(json.dumps({"id": request["id"], "pad": ""})) + 1
                with contextlib.suppress(OSError):
                    self.request.sendall(json.dumps(
                        {"id": request["id"], "pad": "x" * (self.server.size - empty)}).encode() + b"\n")

        with tempfile.TemporaryDirectory(prefix="relay-", dir="/tmp") as folder, \
                unix_server(Path(folder) / "gate.sock", Sized) as server:
            threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
            client = TranscriptAdapter(Path(folder) / "view.jsonl", str(Path(folder) / "gate.sock"),
                                       input_uid=os.geteuid())
            try:
                for kind, limit in (("status", MAX_GATE_REPLY), ("permission_answer", MAX_GATE_REPLY),
                                    ("permission_list", MAX_PERMISSION_LIST)):
                    with self.subTest(kind):
                        server.size = limit
                        self.assertIn("pad", client.exchange({"type": kind}, timeout=WAIT))
                        server.size = limit + 1
                        with self.assertRaises(RuntimeError):
                            client.exchange({"type": kind}, timeout=WAIT)
            finally:
                server.shutdown()


if __name__ == "__main__":
    unittest.main()
