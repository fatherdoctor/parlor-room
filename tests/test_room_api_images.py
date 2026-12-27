"""The operator's image routes over a real server, with the real store, rate counter and image store in a temporary
folder. All pictures, devices, rooms and messages are invented."""

import hashlib
import http.client
import json
import unittest
from unittest.mock import patch

from parlor_room.room import api_images, images, store
from parlor_room.routes import Device

from test_room_api import IMAGE, ORIGIN, UNKNOWN_ROOM, ApiCase
from test_room_images import JPEG, WEBP, chunk, png

PATH = "/api/room/image"
UNAUTHORIZED = (401, {"error": "Open a one-time Parlor Room link"})


def refused(code, error, retry_after=None):
    return code, {"error": error, "retry_after": retry_after}


class ImageRouteCase(ApiCase):
    def setUp(self):
        super().setUp()
        self.gates.images = images
        self.enterContext(patch.object(images.Folder, "unsettled", {}))
        self.files = self.folder / "rooms" / "images" / "desk.sqlite3"

    def raw(self, method, path, data=None, **headers):
        """One request of the page. A header with the value None is left out."""
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        self.addCleanup(connection.close)
        headers = {"Host": "parlor-room.test", "Origin": ORIGIN, "Cookie": f"parlor_room_operator={self.token}",
                   **headers}
        connection.request(method, path, data, {name: value for name, value in headers.items() if value is not None})
        response = connection.getresponse()
        return response, response.read()

    def upload(self, number=1, data=None, declared="image/png", query=None, **headers):
        query = f"room=desk&client_msg_id={number:032x}" if query is None else query
        response, answer = self.raw("POST", f"{PATH}?{query}", png(number) if data is None else data,
                                    **{"Content-Type": declared, **headers})
        return response.status, json.loads(answer)

    def uploaded(self, *args, **fields):
        status, record = self.upload(*args, **fields)
        self.assertEqual(status, 200, record)
        return record

    def fetch(self, image_id):
        return self.raw("GET", f"{PATH}?room=desk&id={image_id}")

    def fetch_refusal(self, image_id):
        response, answer = self.fetch(image_id)
        return response.status, json.loads(answer)

    def other_device(self):
        """The rest of the block runs as a second enrolled device."""
        return patch.object(self, "token", self.access.redeem(self.access.issue()))

    def image_rows(self):
        with store.transaction("desk") as tx:
            return [tuple(row) for row in tx.execute("SELECT image_id, seq FROM images ORDER BY created_at, seq")]

    def record(self):
        """The newest audit record, without its time."""
        record = json.loads(self.log.getvalue().splitlines()[-1])
        del record["time"]
        return record


class TableTests(unittest.TestCase):
    def test_the_module_has_two_routes(self):
        self.assertEqual({key: route.action for key, route in api_images.ROUTES.items()},
                         {("POST", PATH): "room_image", ("GET", PATH): None})

    def test_the_upload_declares_its_limit_and_its_types(self):
        route = api_images.ROUTES[("POST", PATH)]
        self.assertEqual((route.body, route.max_bytes, set(route.types)),
                         ("bytes", 10_485_760, {"image/png", "image/jpeg", "image/webp"}))


class UploadTests(ImageRouteCase):
    def test_the_answer_is_the_record_of_the_stored_image(self):
        # The text chunk is metadata, so the record is that of the clean file.
        status, record = self.upload(data=png(1, chunk(b"tEXt", b"Comment\0Invented Person")))
        self.assertEqual(status, 200)
        self.assertRegex(record["image_id"], r"\A[0-9a-f]{32}\Z")
        self.assertEqual(record, {"image_id": record["image_id"], "type": "image/png", "bytes": len(png()),
                                  "width": 4, "height": 3, "sha256": hashlib.sha256(png()).hexdigest()})
        self.assertEqual((self.files / f"{record['image_id']}.png").read_bytes(), png())
        actor = self.access.principal(self.token)
        self.assertEqual(self.record(), {"action": "room_image", "result": "accepted", "room_id": "desk",
                                         "member_id": "operator", "correlation_id": record["image_id"],
                                         "actor_id": actor.account_id, "device_id": actor.device_id})

    def test_a_repeat_gets_the_first_record_and_other_bytes_are_a_conflict(self):
        first = self.uploaded()
        self.assertEqual(self.upload(), (200, first))
        self.assertEqual(self.upload(data=png(2)), refused(409, "image_conflict"))
        self.assertEqual(self.image_rows(), [(first["image_id"], None)])

    def test_an_unknown_room_is_404(self):
        for query in ("", "room=", "room=attic"):
            with self.subTest(query=query):
                self.assertEqual(self.upload(query=f"{query}&client_msg_id={1:032x}"), UNKNOWN_ROOM)
        self.assertFalse((self.folder / "rooms").exists())
        self.assertNotIn("attic", self.log.getvalue())

    def test_a_malformed_message_id_is_refused(self):
        for value in ("", "c1", "C1" * 16, "c1" * 17, "c1" * 16 + "%0A"):
            with self.subTest(value=value):
                self.assertEqual(self.upload(query=f"room=desk&client_msg_id={value}"),
                                 refused(422, "invalid_message"))
        self.assertEqual(self.upload(query="room=desk"), refused(422, "invalid_message"))
        self.assertEqual(self.image_rows(), [])

    def test_bad_bytes_are_refused_with_the_word_of_the_check(self):
        for expected, fields in ((refused(415, "image_type"), {"data": b"<svg/>"}),
                                 (refused(415, "image_type"), {"declared": "image/jpeg"}),
                                 (refused(422, "invalid_image"), {"data": png()[:-1]})):
            with self.subTest(fields=fields):
                self.assertEqual(self.upload(**fields), expected)
                actor = self.access.principal(self.token)
                self.assertEqual(self.record(), {
                    "action": "room_image", "result": "invalid_input", "room_id": "desk", "member_id": "operator",
                    "code": expected[1]["error"], "actor_id": actor.account_id, "device_id": actor.device_id})
        self.assertEqual(self.image_rows(), [])

    def test_the_length_and_the_declared_type_are_refused_by_the_server(self):
        self.assertEqual(self.head(length="10485761"), (413, {"error": "body_too_large"}))
        self.assertEqual(self.head(declared="image/gif"), (415, {"error": "body_type"}))

    def test_an_upload_needs_the_cookie_and_the_origin(self):
        self.assertEqual(self.head(Cookie=None), UNAUTHORIZED)
        self.assertEqual(self.head(Origin="http://unrelated.test")[0], 403)
        self.assertEqual(self.head(Origin=None)[0], 403)
        self.assertEqual(self.image_rows(), [])

    def head(self, length="64", **fields):
        """An upload whose body never comes: its answer shows that the server did not wait for one."""
        return self.upload(data=b"", **{"Content-Length": length, **fields})

    def test_a_device_revoked_while_its_upload_waits_stores_nothing(self):
        # The server asks once after the read; the second look is the one of the route, under the access lock.
        with patch.object(Device, "allowed", side_effect=[True, False]):
            self.assertEqual(self.upload(), UNAUTHORIZED)
        self.assertEqual(self.image_rows(), [])

    def test_a_fifth_waiting_upload_is_429_with_the_wait(self):
        for number in range(1, 5):
            self.uploaded(number)
        self.now += 100
        self.assertEqual(self.upload(5), refused(429, "rate_limited", 3500))
        self.assertEqual(len(self.image_rows()), 4)


class RateTests(ImageRouteCase):
    def setUp(self):
        super().setUp()
        # The limit of the waiting uploads is lower and would answer first.
        self.enterContext(patch.object(images, "MAX_WAITING", 100))

    def test_the_eleventh_upload_in_600_seconds_is_429_with_the_wait(self):
        records = [self.uploaded(number) for number in range(1, 11)]
        self.now += 100
        self.assertEqual(self.upload(11), refused(429, "rate_limited", 500))
        actor = self.access.principal(self.token)
        self.assertEqual(self.record(), {"action": "room_image", "result": "error", "room_id": "desk",
                                         "member_id": "operator", "code": "rate_limited",
                                         "actor_id": actor.account_id, "device_id": actor.device_id})
        self.assertEqual((len(self.image_rows()), len(list(self.files.iterdir()))), (10, 10))
        with self.other_device():
            self.assertEqual(self.upload(10), (200, records[9]))
            self.assertEqual(self.upload(11), refused(429, "rate_limited", 500))
        self.now += 500
        self.uploaded(11)

    def test_a_refused_upload_is_not_charged(self):
        self.use_accounts()
        with self.as_person("moss"):
            self.uploaded(1)
            for _ in range(11):
                self.assertEqual(self.upload(2, data=png()[:-1])[0], 422)
                self.assertEqual(self.upload(1, data=png(2))[0], 409)
            for number in range(2, 11):
                self.uploaded(number)
            self.assertEqual(self.upload(11)[0], 429)
        with self.as_person("kite"):
            self.uploaded(11)

    def test_an_upload_takes_nothing_from_the_posts(self):
        for number in range(1, 11):
            self.uploaded(number)
        self.assertEqual(self.send(1)[0], 200)


class SendTests(ImageRouteCase):
    def test_a_sent_image_is_in_the_snapshot_of_its_message(self):
        record = self.uploaded()
        status, answer = self.send(image=record["image_id"])
        self.assertEqual(status, 200)
        del record["sha256"]
        self.assertEqual(self.snapshot()["images"], {answer["id"]: record})

    def test_an_unknown_image_stores_nothing(self):
        self.assertEqual(self.send(image=IMAGE), refused(422, "invalid_image"))
        self.assertEqual(self.stored(), [])

    def test_only_devices_of_the_uploader_can_attach_an_image(self):
        self.use_accounts()
        with self.as_person("moss"):
            image_id = self.uploaded()["image_id"]
            record = self.record()
            self.assertEqual((record["actor_id"], record["member_id"]), ("moss", "operator"))
        with self.as_person("kite"):
            self.assertEqual(self.send(image=image_id), refused(422, "invalid_image"))
            self.assertEqual(self.stored(), [])
            self.assertEqual(self.image_rows(), [(image_id, None)])
        with self.as_person("moss"):
            self.assertEqual(self.send(image=image_id)[0], 200)

    def test_a_matching_post_id_does_not_grant_access_to_another_persons_image(self):
        self.use_accounts()
        with self.as_person("moss"):
            image_id = self.uploaded()["image_id"]
            self.assertEqual(self.send()[0], 200)
        with self.as_person("kite"):
            self.assertEqual(self.send(image=image_id), refused(422, "invalid_image"))
            self.assertNotEqual(self.uploaded()["image_id"], image_id)
        self.assertEqual(len(self.stored()), 1)

    def test_an_image_of_another_message_stores_nothing(self):
        image_id = self.uploaded()["image_id"]
        self.assertEqual(self.send(1, image=image_id)[0], 200)
        self.assertEqual(self.send(2, image=image_id), refused(422, "invalid_image"))
        self.assertEqual(len(self.stored()), 1)

    def test_a_repeated_send_returns_the_message_with_its_image(self):
        image_id = self.uploaded()["image_id"]
        first = self.send(image=image_id)
        self.assertEqual(first[0], 200)
        self.assertEqual(self.send(image=image_id), first)
        self.assertEqual(len(self.stored()), 1)
        self.assertEqual(self.image_rows(), [(image_id, first[1]["seq"])])
        self.assertEqual(self.snapshot()["images"][first[1]["id"]]["image_id"], image_id)


class FetchTests(ImageRouteCase):
    def test_each_type_is_served_with_its_stored_type_and_the_fixed_headers(self):
        for number, (kind, data, extension) in enumerate((
                ("image/png", png(), "png"), ("image/jpeg", JPEG, "jpg"), ("image/webp", WEBP, "webp")), 1):
            with self.subTest(kind=kind):
                record = self.uploaded(number, data, kind)
                # What the request says of a type changes nothing.
                response, body = self.raw("GET", f"{PATH}?room=desk&id={record['image_id']}&type=text/html",
                                          Accept="text/html")
                self.assertEqual((response.status, hashlib.sha256(body).hexdigest()), (200, record["sha256"]))
                # The http library puts Server and Date on every answer.
                sent = [pair for pair in response.getheaders() if pair[0] not in ("Server", "Date")]
                self.assertEqual(sorted(sent), sorted([
                    ("Content-Type", kind), ("Content-Length", str(record["bytes"])),
                    ("X-Content-Type-Options", "nosniff"),
                    ("Content-Security-Policy", "default-src 'none'; sandbox"),
                    ("Cross-Origin-Resource-Policy", "same-origin"),
                    ("Content-Disposition", f'inline; filename="image.{extension}"'),
                    ("Cache-Control", "no-store")]))

    def test_the_id_alone_opens_nothing(self):
        image_id = self.uploaded()["image_id"]
        for cookie in (None, "parlor_room_operator=" + "x" * 43):
            with self.subTest(cookie=cookie):
                response, body = self.raw("GET", f"{PATH}?room=desk&id={image_id}", Cookie=cookie)
                self.assertEqual((response.status, json.loads(body)), UNAUTHORIZED)

    def test_another_enrolled_device_sees_the_image(self):
        image_id = self.uploaded()["image_id"]
        with self.other_device():
            self.assertEqual(self.fetch(image_id)[1], png())

    def test_an_unknown_room_is_404(self):
        image_id = self.uploaded()["image_id"]
        for query in (f"id={image_id}", f"room=&id={image_id}", f"room=attic&id={image_id}"):
            with self.subTest(query=query):
                self.assertEqual(self.call("GET", f"{PATH}?{query}"), UNKNOWN_ROOM)

    def test_an_unknown_image_is_404(self):
        image_id = self.uploaded()["image_id"]
        for value in ("", IMAGE, image_id + ".png", image_id.upper() + "%00", "../../desk.sqlite3", "%25"):
            with self.subTest(value=value):
                self.assertEqual(self.fetch_refusal(value), refused(404, "no_image"))
        self.assertEqual(self.call("GET", f"{PATH}?room=desk"), refused(404, "no_image"))

    def test_an_image_without_its_file_is_410(self):
        image_id = self.uploaded()["image_id"]
        (self.files / f"{image_id}.png").unlink()
        self.assertEqual(self.fetch_refusal(image_id), refused(410, "image_gone"))

    def test_a_link_in_the_place_of_the_file_is_not_followed(self):
        image_id = self.uploaded()["image_id"]
        path = self.files / f"{image_id}.png"
        path.rename(self.folder / "elsewhere.png")
        path.symlink_to(self.folder / "elsewhere.png")
        self.assertEqual(self.fetch_refusal(image_id), refused(503, "policy_unavailable"))
        # The same when the link comes after the check of the store.
        with self.assertRaises(OSError):
            api_images.open_file(str(path))

    def test_a_file_that_cannot_be_opened_is_a_refusal(self):
        image_id = self.uploaded()["image_id"]
        for error, expected in ((FileNotFoundError("invented"), refused(410, "image_gone")),
                                (PermissionError("invented"), refused(503, "policy_unavailable"))):
            with self.subTest(error=error), patch.object(api_images, "open_file", side_effect=error):
                self.assertEqual(self.fetch_refusal(image_id), expected)

    def test_a_post_is_not_held_while_an_image_is_read(self):
        image_id = self.uploaded()["image_id"]
        real, answers = api_images.open_file, []

        class Slow:
            """The open file; a post arrives while it is read."""

            def __init__(self, path):
                self.source = real(path)

            def __enter__(self):
                return self

            def __exit__(self, *_):
                self.source.close()

            def read(slow):
                answers.append(self.send()[0])
                return slow.source.read()

        with patch.object(api_images, "open_file", Slow), patch.object(store, "BUSY_SECONDS", 0):
            self.assertEqual(self.fetch(image_id)[1], png())
        self.assertEqual(answers, [200])


if __name__ == "__main__":
    unittest.main()
