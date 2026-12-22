"""The mail room routes over a real server, FakeAccess and FakeReader (design card-172.md, section 7.3).

All accounts, mailboxes and messages are invented. No test opens a mailbox folder or sends to a real agent.
"""

import contextlib
import http.client
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

from parlor_room import audit, mail_api, routes
from parlor_room.server import Server
from parlor_room.sessions import Settings
from v03_fakes import FakeAccess, FakeReader, PAGE_ROWS, REFRESHED


ORIGIN = "http://parlor-room.test"


def sample_items(count=60):
    return [
        {
            "id": f"m{number:03}",
            "title": f"Note {number}",
            "body": "about the shelf" if number % 2 else "about the door",
            "time": 1000 + number,
            "status": "new" if number < 55 else "completed",
        }
        for number in range(count)
    ]


class MailApiCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.access = FakeAccess([
            {"id": "kite", "label": "Kite", "role": "viewer", "enabled": True,
             "mail": ["box-1", "box-2"], "revision": 1},
            {"id": "moss", "label": "Moss", "role": "viewer", "enabled": True,
             "mail": ["box-1"], "revision": 1},
            {"id": "scout", "label": "Scout", "role": "viewer", "enabled": True,
             "mail": [], "revision": 1},
            # The access file always keeps an enabled owner: without one, `change` refuses every edit.
            {"id": "rivet", "label": "Rivet", "role": "owner", "enabled": True,
             "mail": [], "revision": 1},
        ])
        self.access.path = Path(self.temp.name) / "access.json"
        self.reader = FakeReader({
            "box-1": sample_items(60),
            "box-2": [{"id": "b1", "title": "Box two", "body": "second box", "time": 500, "status": "new"}],
            "box-3": [{"id": "s1", "title": "Private note", "body": "hidden", "time": 900, "status": "new"}],
        })
        self.settings = Settings({
            "bind": "127.0.0.1", "port": 0, "hosts": ["parlor-room.test"],
            "clients": ["127.0.0.1/32"],
            "access_file": str(self.access.path),
            "sessions": [],
        })
        self.settings.access = self.access
        self.settings.mail = self.reader
        self.enterContext(patch.object(audit, "_STRICT_FIELDS", True))
        self.log = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.server = Server(self.settings)
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.cookies = {
            name: f"parlor_room_operator={self.access.sign_in(name)}"
            for name in ("kite", "moss", "scout")
        }

    def raw_call(self, method, path, who="kite"):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        headers = {"Host": "parlor-room.test", "Origin": ORIGIN}
        if who is not None:
            headers["Cookie"] = self.cookies[who]
        try:
            connection.request(method, path, None, headers)
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()

    def call(self, path, who="kite", method="GET"):
        status, raw = self.raw_call(method, path, who=who)
        return status, json.loads(raw)

    def test_only_get_routes_exist_for_mail(self):
        self.assertEqual(set(mail_api.ROUTES), {
            ("GET", "/api/mail"), ("GET", "/api/mail/list"), ("GET", "/api/mail/item"),
        })
        self.assertTrue(all(method == "GET" for method, _ in routes.PERMISSIONS
                            if _ == "/api/mail" or _.startswith("/api/mail/")))
        for path in ("/api/mail", "/api/mail/list?pair=box-1", "/api/mail/item?pair=box-1&item=m001"):
            with self.subTest(path=path):
                self.assertEqual(self.call(path, who=None)[0], 401)
                self.assertEqual(self.call(path, method="POST")[0], 404)

    def test_404s_match_byte_for_byte_without_asking_reader(self):
        self.access.change(lambda record: record["accounts"][0]["mail"].append("box-missing"))
        self.cookies["kite"] = f"parlor_room_operator={self.access.sign_in('kite')}"
        expected = self.raw_call("GET", "/api/mail/list?pair=box-3", who="kite")
        self.assertEqual(expected[0], 404)

        with (patch.object(self.reader, "counts", wraps=self.reader.counts) as counts,
              patch.object(self.reader, "page", wraps=self.reader.page) as page,
              patch.object(self.reader, "item", wraps=self.reader.item) as item):
            outside = [
                "/api/mail/list?pair=box-3",
                "/api/mail/list?pair=box-2",
                "/api/mail/list",
                "/api/mail/item?pair=box-3&item=s1",
                "/api/mail/item?pair=box-2&item=b1",
                "/api/mail/item",
                "/api/mail/item?pair=box-1",
            ]
            for path in outside:
                with self.subTest(who="moss", path=path):
                    self.assertEqual(self.raw_call("GET", path, who="moss"), expected)
            counts.assert_not_called()
            page.assert_not_called()
            item.assert_not_called()

        for path in ("/api/mail/list?pair=box-missing", "/api/mail/item?pair=box-missing&item=m001",
                     "/api/mail/item?pair=box-1&item=missing"):
            with self.subTest(who="kite", path=path):
                self.assertEqual(self.raw_call("GET", path, who="kite"), expected)

    def test_missing_mail_reader_returns_empty_list_and_404(self):
        expected = self.raw_call("GET", "/api/mail/list?pair=box-3", who="kite")
        delattr(self.settings, "mail")
        self.assertEqual(self.call("/api/mail"), (200, {"pairs": []}))
        self.assertEqual(self.raw_call("GET", "/api/mail/list?pair=box-1"), expected)
        self.assertEqual(self.raw_call("GET", "/api/mail/item?pair=box-1&item=m001"), expected)

    def test_filters_search_and_pages(self):
        status, pairs_answer = self.call("/api/mail", who="moss")
        self.assertEqual(status, 200)
        self.assertEqual(pairs_answer["pairs"], [{
            "id": "box-1", "label": "box-1",
            "counts": {"new": 55, "completed": 5},
            "refreshed_at": REFRESHED, "incomplete": False, "failed": False,
        }])

        status, page1 = self.call("/api/mail/list?pair=box-1&status=all", who="moss")
        self.assertEqual(status, 200)
        self.assertEqual(len(page1["rows"]), PAGE_ROWS)
        self.assertEqual(page1["rows"][0]["id"], "m059")
        self.assertNotIn("body", page1["rows"][0])
        cursor = page1["cursor"]
        self.assertIsInstance(cursor, str)
        self.assertNotEqual(cursor, str(PAGE_ROWS))

        status, page2 = self.call(f"/api/mail/list?pair=box-1&status=all&cursor={cursor}", who="moss")
        self.assertEqual(status, 200)
        self.assertIsNone(page2["cursor"])
        self.assertEqual([row["id"] for row in page1["rows"] + page2["rows"]],
                         [f"m{number:03}" for number in reversed(range(60))])

        for query, expected_ids in (
            ({"pair": "box-1", "status": "completed"}, [f"m{number:03}" for number in reversed(range(55, 60))]),
            ({"pair": "box-1", "status": "completed", "search": "SHELF"}, ["m059", "m057", "m055"]),
            ({"pair": "box-1", "status": "new", "search": "x" * 128}, []),
        ):
            with self.subTest(query=query):
                code, answer = self.call("/api/mail/list?" + urlencode(query), who="moss")
                self.assertEqual(code, 200)
                self.assertEqual([row["id"] for row in answer["rows"]], expected_ids)

    def test_validation_422_and_cursor_refresh_409(self):
        bad_queries = (
            "/api/mail?extra=1&extra=2",
            "/api/mail/list?pair=box-1&status=archived",
            "/api/mail/list?pair=box-1&status=New",
            "/api/mail/list?pair=box-1&pair=box-2",
            "/api/mail/list?pair=box-1&status=new&status=completed",
            "/api/mail/list?pair=box-1&search=a&search=b",
            "/api/mail/list?pair=box-1&cursor=a&cursor=b",
            f"/api/mail/list?pair=box-1&search={'x' * 129}",
            "/api/mail/item?pair=box-1&item=m001&item=m002",
        )
        for path in bad_queries:
            with self.subTest(path=path):
                self.assertEqual(self.call(path)[0], 422)

        cursor = self.call("/api/mail/list?pair=box-1&status=all")[1]["cursor"]
        refresh_cases = (
            ("pair", "/api/mail/list?pair=box-2&status=all", "kite"),
            ("status", "/api/mail/list?pair=box-1&status=new", "kite"),
            ("search", "/api/mail/list?pair=box-1&status=all&search=door", "kite"),
            ("account", "/api/mail/list?pair=box-1&status=all", "moss"),
            ("unknown_cursor", "/api/mail/list?pair=box-1&status=all", "kite"),
        )
        for name, base, who in refresh_cases:
            with self.subTest(case=name):
                word = "50" if name == "unknown_cursor" else cursor
                code, answer = self.call(f"{base}&cursor={word}", who=who)
                self.assertEqual((code, answer), (409, {"error": "refresh"}))

        cursor_moss = self.call("/api/mail/list?pair=box-1&status=all", who="moss")[1]["cursor"]
        self.access.change(lambda record: record["accounts"][1].update(revision=2))
        self.cookies["moss"] = f"parlor_room_operator={self.access.sign_in('moss')}"
        self.assertEqual(self.call(f"/api/mail/list?pair=box-1&status=all&cursor={cursor_moss}", who="moss"),
                         (409, {"error": "refresh"}))

        cursor_kite = self.call("/api/mail/list?pair=box-1&status=all", who="kite")[1]["cursor"]
        self.reader.refreshed = REFRESHED + 60
        self.assertEqual(self.call(f"/api/mail/list?pair=box-1&status=all&cursor={cursor_kite}", who="kite"),
                         (409, {"error": "refresh"}))

        with patch.object(mail_api, "MAX_CURSORS", 2):
            c1 = self.call("/api/mail/list?pair=box-1&status=all", who="kite")[1]["cursor"]
            _c2 = self.call("/api/mail/list?pair=box-1&status=all", who="kite")[1]["cursor"]
            _c3 = self.call("/api/mail/list?pair=box-1&status=all", who="kite")[1]["cursor"]
            self.assertEqual(self.call(f"/api/mail/list?pair=box-1&status=all&cursor={c1}", who="kite"),
                             (409, {"error": "refresh"}))

    def test_grant_ending_between_pages(self):
        cursor = self.call("/api/mail/list?pair=box-1&status=all", who="moss")[1]["cursor"]

        def drop_grant(record):
            record["accounts"][1]["mail"] = []
            record["accounts"][1]["revision"] += 1

        self.access.change(drop_grant)
        # Old device cookie stops at auth; a fresh cookie for the updated account gets 404 without asking the reader.
        self.assertEqual(self.call(f"/api/mail/list?pair=box-1&status=all&cursor={cursor}", who="moss")[0], 401)
        self.cookies["moss"] = f"parlor_room_operator={self.access.sign_in('moss')}"
        with patch.object(self.reader, "page", wraps=self.reader.page) as page:
            status, body = self.raw_call("GET", f"/api/mail/list?pair=box-1&status=all&cursor={cursor}", who="moss")
            self.assertEqual((status, body), self.raw_call("GET", "/api/mail/list?pair=box-3", who="moss"))
            page.assert_not_called()

    def test_empty_incomplete_and_one_failed_folder_of_two(self):
        self.reader.pairs["box-2"] = []
        empty_pairs = self.call("/api/mail", who="kite")[1]["pairs"]
        empty_list = self.call("/api/mail/list?pair=box-2&status=all", who="kite")

        self.reader.trouble["box-2"] = "incomplete"
        incomplete_pairs = self.call("/api/mail", who="kite")[1]["pairs"]
        incomplete_list = self.call("/api/mail/list?pair=box-2&status=all", who="kite")

        self.assertEqual(empty_pairs[1]["counts"], {"new": 0, "completed": 0})
        self.assertFalse(empty_pairs[1]["incomplete"])
        self.assertEqual(incomplete_pairs[1]["counts"], {"new": None, "completed": None})
        self.assertTrue(incomplete_pairs[1]["incomplete"])
        self.assertFalse(incomplete_pairs[1]["failed"])
        self.assertFalse(empty_list[1]["incomplete"])
        self.assertTrue(incomplete_list[1]["incomplete"])
        self.assertNotEqual(empty_list, incomplete_list)

        self.reader.trouble["box-2"] = "failed"
        self.reader.refreshed = REFRESHED + 300
        status, after_fail = self.call("/api/mail", who="kite")
        self.assertEqual(status, 200)
        first, second = after_fail["pairs"]
        self.assertEqual(first["id"], "box-1")
        self.assertEqual(first["counts"], {"new": 55, "completed": 5})
        self.assertEqual(first["refreshed_at"], REFRESHED + 300)
        self.assertFalse(first["failed"])
        self.assertEqual(second["id"], "box-2")
        self.assertEqual(second["counts"], {"new": None, "completed": None})
        self.assertEqual(second["refreshed_at"], REFRESHED)
        self.assertTrue(second["failed"])
        self.assertEqual(self.call("/api/mail/list?pair=box-2&status=all", who="kite")[0], 503)
        self.assertEqual(self.call("/api/mail/item?pair=box-2&item=b1", who="kite")[0], 503)
        self.assertEqual(self.call("/api/mail/list?pair=box-1&status=all", who="kite")[0], 200)

    def test_one_failed_folder_inside_a_pair_keeps_the_rows_of_the_other(self):
        self.call("/api/mail")
        folder = f"{self.temp.name}/completed"
        rows = self.reader.page("box-1", "new", "", None)["items"]
        page = {"items": rows, "cursor": None, "incomplete": False, "failed": ["completed", folder]}
        counts = {"new": 55, "completed": None, "refreshed": None, "incomplete": False, "failed": [folder]}
        with (patch.object(self.reader, "page", return_value=page),
              patch.object(self.reader, "counts", return_value=counts)):
            status, raw = self.raw_call("GET", "/api/mail/list?pair=box-1", who="moss")
            _, raw_pairs = self.raw_call("GET", "/api/mail", who="moss")
        answer = json.loads(raw)
        self.assertEqual((status, answer["rows"], answer["failed"]), (200, rows, ["completed"]))
        pair = json.loads(raw_pairs)["pairs"][0]
        self.assertEqual((pair["counts"], pair["failed"], pair["refreshed_at"]),
                         ({"new": 55, "completed": None}, True, REFRESHED))
        self.assertNotIn(self.temp.name.encode(), raw + raw_pairs)

    def test_a_refresh_during_the_read_of_a_page_ends_its_cursor(self):
        read = self.reader.page

        def refresh_during_read(*args):
            result = read(*args)
            self.reader.refreshed += 60
            return result

        with patch.object(self.reader, "page", side_effect=refresh_during_read):
            cursor = self.call("/api/mail/list?pair=box-1")[1]["cursor"]
        self.assertEqual(self.call(f"/api/mail/list?pair=box-1&cursor={cursor}"), (409, {"error": "refresh"}))

    def test_open_item_audits_pair_id_and_answers_hide_paths(self):
        self.reader.pairs["box-1"][0]["title"] = "Private Title"
        self.reader.pairs["box-1"][0]["body"] = "Body text"
        search_word = "DoorQuery"
        self.call(f"/api/mail/list?pair=box-1&search={search_word}", who="moss")
        self.log.seek(0)
        self.log.truncate()

        status, answer = self.call("/api/mail/item?pair=box-1&item=m000", who="moss")
        self.assertEqual(status, 200)
        self.assertEqual(answer, {"title": "Private Title", "body": "Body text", "time": 1000, "status": "new"})
        record = json.loads(self.log.getvalue().strip())
        self.assertEqual(record["pair_id"], "box-1")
        self.assertEqual(record["actor_id"], "moss")

        logged = self.log.getvalue()
        for forbidden in ("Private Title", "Body text", search_word, self.temp.name, "m000"):
            self.assertNotIn(forbidden, logged)

        # Paths never appear in any answer.
        for path in ("/api/mail", "/api/mail/list?pair=box-1", "/api/mail/item?pair=box-1&item=m000",
                     "/api/mail/list?pair=box-3", "/api/mail/list?pair=box-1&search=" + search_word):
            _, raw = self.raw_call("GET", path, who="moss")
            self.assertNotIn(self.temp.name.encode(), raw)


if __name__ == "__main__":
    unittest.main()
