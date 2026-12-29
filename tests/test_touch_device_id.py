"""What a waiting picture or a waiting file keeps as its owner: the public ID of the device, not the digest of its
cookie.

A passkey touch turns the cookie (`access.store_touch`) and keeps the device row, so `Device.id` is new while
`Device.device_id` stays. Six rows of the table each upload a picture and a file, store one touch that turns the
cookie, and then do one act. While the owner was that digest, the act met a device that no longer existed. The seventh
row keeps the cookie it signed in with and stores no touch: a device that carries no public ID must still keep the
digest of its cookie, as it always did. Every person, device, name and value here is invented; the authenticator is
tests/passkey_fakes.py.
"""

import http.client
import json
import re
import secrets
import unittest
from dataclasses import replace
from unittest.mock import patch
from urllib.parse import quote

from parlor_room import files, pictures, sessions
from parlor_room.access import COOKIE, digest
from parlor_room.routes import Device
from passkey_site import HOST, ORIGIN, PasskeySite

from test_room_images import png


SESSION = "rivet"
TEXT = "What is in it?"
GENERATION = "a" * 32
FILE_NAME = "Kite notes.md"
FILE_DATA = b"# Moss\nAnd a second line\n"
LINK = "/api/devices/link"


def value():
    """An invented ID of 32 hex digits, made at run time: no key-like text is written out."""
    return secrets.token_hex(16)


class Adapter:
    """A stand-in agent: it takes the pictures and the file that the page sends, and answers what it got."""

    multiline = True
    supports_approvals = False
    pictures = True
    files = True

    def __init__(self):
        self.took_pictures, self.took_files = [], []

    def snapshot(self):
        return {"events": [], "pending": [], "status": "Connected", "send": True,
                "generation": GENERATION, "delivery": None, "phase": "idle"}

    def earlier_page(self, generation, before):
        return {"events": [], "earlier": None}

    def send(self, text, generation, message_id=None):
        # The send of a file names its submission as well (`Session.cross_file`). The reply of this stand-in says
        # nothing, so a file stays "asked" until a transcript shows its line.
        return None

    def control(self, action, token, generation):
        return None

    def decide(self, request_id, decision):
        return None

    def send_pictures(self, message, generation, submission, records):
        # Each record is a pair of the row of the list and its bytes (`pictures.packet` unpacks them so).
        self.took_pictures.extend((row["id"], data) for row, data in records)
        return {"state": "delivered", "message_id": "message-1"}

    def put_file(self, generation, record, data):
        name = record["name"]
        self.took_files.append((record["id"], data))
        return f"/invented/files/{record['id']}/{name}"


class TouchOwnerTests(PasskeySite):
    """A real server over a real access file, with one invented session and one invented passkey."""

    def config(self, folder):
        return {**super().config(folder),
                "sessions": [{"id": SESSION, "provider": "fake", "label": "Rivet", "send": True}]}

    def setUp(self):
        with patch.dict(sessions.ADAPTERS, {"fake": lambda config: Adapter()}):
            super().setUp()

    # What a request does.

    def ask(self, method, path, body=None, kind=None, cookie=""):
        """One request, with the cookie of this device and no header of a real machine."""
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=20)
        self.addCleanup(connection.close)
        head = {"Host": HOST, "Origin": ORIGIN}
        if cookie:
            head["Cookie"] = f"{COOKIE}={cookie}"
        if body is not None:
            head["Content-Type"] = kind
        connection.request(method, path, body, head)
        response = connection.getresponse()
        return response.status, response.read()

    def picture(self, cookie, number=1):
        """Upload one invented picture. Its `client_id` is made at run time."""
        status, body = self.ask("POST", f"/api/picture?session={SESSION}&client_id={value()}", png(number),
                                "image/png", cookie)
        return status, json.loads(body)

    def file(self, cookie):
        """Upload one invented file."""
        status, body = self.ask("POST", f"/api/file?session={SESSION}&client_id={value()}",
                                quote(FILE_NAME).encode() + b"\n" + FILE_DATA, "application/octet-stream", cookie)
        return status, json.loads(body)

    def waiting(self, cookie, number=1):
        """Upload one picture and one file, as every row of the table does, and answer with their IDs."""
        picture, upload = self.picture(cookie, number), self.file(cookie)
        self.assertEqual((picture[0], upload[0]), (200, 200))
        return picture[1]["id"], upload[1]["id"]

    def fetch(self, cookie, picture_id):
        return self.ask("GET", f"/api/picture?session={SESSION}&id={picture_id}", cookie=cookie)

    def send(self, cookie, more, submission=None):
        """One send of the invented session, with `more` naming what waits."""
        body = {"session": SESSION, "text": TEXT, "generation": GENERATION,
                "submission": submission or value(), **more}
        status, raw = self.ask("POST", "/api/send", json.dumps(body).encode(), "application/json", cookie)
        return status, json.loads(raw)

    # What the site holds.

    def agent(self):
        """The stand-in agent of the invented session."""
        return self.settings.sessions[SESSION].adapter

    def ids(self, cookie):
        """The two IDs that a request of this cookie carries: the digest of the cookie, and the public ID of its
        device."""
        device = Device(self.access, cookie)
        return device.id, device.device_id

    def turn(self, cookie, device):
        """Store one touch of a passkey, as `POST /api/devices/link` does, and answer with the cookie it turns to."""
        before = self.ids(cookie)
        _, proof = self.touch_for(LINK, {}, cookie, device)
        status, _, fresh, _ = self.call(LINK, {}, cookie=cookie, touch=proof)
        self.assertEqual(status, 200)
        after = self.ids(fresh)
        # The proof of the fault: the cookie turns and its digest is new, while the device keeps its public ID.
        self.assertNotEqual(after[0], before[0])
        self.assertEqual(after[1], before[1])
        self.assertIsNotNone(before[1])
        return fresh

    def stored_owner(self, store, table, row_id):
        """The device that one row of `table` of `store` keeps as its owner."""
        with store.transaction() as work:
            return work.execute(f"SELECT device FROM {table} WHERE id = ?", (row_id,)).fetchone()[0]

    # The rows of the table.

    def the_picture_fetch(self):
        device, cookie = self.turn_on()
        picture_id, _ = self.waiting(cookie)
        fresh = self.turn(cookie, device)
        self.assertEqual(self.fetch(fresh, picture_id), (200, png(1)))

    def the_picture_begin(self):
        device, cookie = self.turn_on()
        picture_id, _ = self.waiting(cookie)
        fresh = self.turn(cookie, device)
        self.assertEqual(self.send(fresh, {"pictures": [picture_id]}), (200, {"ok": True, "state": "delivered"}))
        self.assertEqual(self.agent().took_pictures, [(picture_id, png(1))])

    def the_file_take(self):
        device, cookie = self.turn_on()
        _, file_id = self.waiting(cookie)
        fresh = self.turn(cookie, device)
        self.assertEqual(self.send(fresh, {"file": file_id}), (200, {"ok": True, "state": "sent"}))
        self.assertEqual(self.agent().took_files, [(file_id, FILE_DATA)])

    def the_upload_limit(self):
        device, cookie = self.turn_on()
        for number in range(1, pictures.MAX_WAITING + 1):
            self.waiting(cookie, number)
        fresh = self.turn(cookie, device)
        # The limit counts the device, not the cookie: a touch turns nothing of what waits.
        self.assertEqual((self.picture(fresh)[0], self.file(fresh)[0]), (429, 429))

    def the_sessions_owner(self):
        device, cookie = self.turn_on()
        public = self.ids(cookie)[1]
        picture_id, file_id = self.waiting(cookie)
        fresh = self.turn(cookie, device)
        picture_submission, file_submission = value(), value()
        self.assertEqual(self.send(fresh, {"pictures": [picture_id]}, picture_submission)[0], 200)
        self.assertEqual(self.send(fresh, {"file": file_id}, file_submission)[0], 200)
        # Both send paths keep the public ID of the device as the owner of the upload and of the submission.
        pictures_list, files_list = pictures.of(self.access), files.of(self.access)
        self.assertEqual(
            (self.stored_owner(pictures_list, "pictures", picture_id),
             self.stored_owner(pictures_list, "submissions", picture_submission),
             self.stored_owner(files_list, "pictures", file_id),
             self.stored_owner(files_list, "submissions", file_submission)),
            (public, public, public, public),
        )

    def two_touches_in_a_row(self):
        device, cookie = self.turn_on()
        picture_id, file_id = self.waiting(cookie)
        once = self.turn(cookie, device)
        twice = self.turn(once, device)
        self.assertEqual(self.fetch(twice, picture_id)[0], 200)
        self.assertEqual(self.send(twice, {"pictures": [picture_id]})[0], 200)
        self.assertEqual(self.send(twice, {"file": file_id})[0], 200)

    def no_public_id(self):
        """A device that carries no public ID keeps the digest of its cookie as the owner, as it always did."""
        _, cookie = self.turn_on()
        real = self.access.principal

        def without_public_id(presented):
            principal = real(presented)
            return None if principal is None else replace(principal, device_id=None)

        with patch.object(self.access, "principal", without_public_id):
            picture_id, file_id = self.waiting(cookie)
            # Both lists keep the same table name for their rows; the file is in the list of files.
            self.assertEqual(self.stored_owner(pictures.of(self.access), "pictures", picture_id), digest(cookie))
            self.assertEqual(self.stored_owner(files.of(self.access), "pictures", file_id), digest(cookie))
            self.assertEqual(self.fetch(cookie, picture_id)[0], 200)
            self.assertEqual(self.send(cookie, {"pictures": [picture_id]})[0], 200)
            self.assertEqual(self.send(cookie, {"file": file_id})[0], 200)


# One test per row, so that each row gets a site of its own: what one row waits with is none of the next.
for name, row in (("the fetch of a picture", TouchOwnerTests.the_picture_fetch),
                  ("the begin of a picture", TouchOwnerTests.the_picture_begin),
                  ("the take of a file", TouchOwnerTests.the_file_take),
                  ("the limit of uploads", TouchOwnerTests.the_upload_limit),
                  ("the owner that a send stores", TouchOwnerTests.the_sessions_owner),
                  ("two touches in a row", TouchOwnerTests.two_touches_in_a_row),
                  ("a device with no public ID", TouchOwnerTests.no_public_id)):
    setattr(TouchOwnerTests, "test_" + re.sub(r"\W+", "_", name), row)


if __name__ == "__main__":
    unittest.main()
