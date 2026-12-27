"""The setup that tests/test_picture_delivery.py and tests/test_picture_delivery_more.py share. It holds no test."""

import contextlib
import io
import os
import secrets
import struct
import tempfile
import threading
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

from test_room_images import chunk
from parlor_room import pictures
from parlor_room.local_socket import unix_server


def value():
    return secrets.token_hex(16)


def picture(shade):
    """A picture of 2 by 2 pixels in one gray."""
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes((0, shade, shade)) * 2)) + chunk(b"IEND"))


PNG = picture(0)


def batch(count=1):
    return [({"id": value(), "type": "image/png", "size": len(PNG)}, PNG) for _ in range(count)]


def shades(*numbers):
    return [({"id": value(), "type": "image/png", "size": len(data)}, data) for data in map(picture, numbers)]


class DeliveryRig(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.owner = self.root / "owner"
        self.enterContext(patch.dict(os.environ, {pictures.FOLDER_VARIABLE: str(self.owner)}))
        self.store = pictures.Pictures(self.root)
        self.transcript = self.root / "view"
        self.transcript.touch()
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))

    def serve(self, path, handler, **fields):
        server = self.enterContext(unix_server(path, handler))
        vars(server).update(fields)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        return server

    def send(self, gate, records, text="Moss", submission=None):
        info = gate.transcript.stat()
        request = {"text": text, "submission": submission or value(), "owner_generation": gate.generation,
                   "transcript": f"{info.st_dev}:{info.st_ino}"}
        return gate.send_pictures(request, gate.caller_uid, records)
