"""`GET /api/search`: what the route answers for a text that cannot be searched, for a chat the list does not hold,
and when two searches are already running; then one call over the real server.

`search_chats` is patched into the module and keeps every ask, so no test reads a transcript or a room. All names, IDs
and text are invented.
"""

import contextlib
import http.client
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import routes
from parlor_room.access import COOKIE
from parlor_room.routes import Request
from parlor_room.search import api
from parlor_room.server import Server
from parlor_room.sessions import Settings
from v03_fakes import FakeAccess


WORD = "quokka"
ANSWER = {"results": [{"chat": "alpha", "id": "e1", "match": WORD}], "more": False, "unread": []}
TOO_SHORT = {"error": "Search for 2 to 100 characters."}
UNKNOWN = {"error": "Unknown chat"}
BUSY = (429, {"error": "search_busy", "retry_after": 1}, 1)


def of(response):
    """The answer of a handler as `(code, data, retry_after)`."""
    return response.code, response.data, response.retry_after


class SearchCase(unittest.TestCase):
    def setUp(self):
        self.asked = []  # `(query, chat)` of every ask the fake `search_chats` took, in order

    def request(self, query):
        """A `Request` as `server.py` makes one: the query as `parse_qs` returns it, and no body for a GET."""
        return Request(settings=SimpleNamespace(), query=query, body=None,
                       device=routes.Device(None, "", identify=False))

    def search(self, query, found=ANSWER, trouble=None):
        """One call of the handler with `search_chats` patched: it keeps every ask as `(query, chat)`, answers
        `found`, or raises `trouble`."""
        def answer(settings, query, chat=None):
            self.asked.append((query, chat))
            if trouble is not None:
                raise trouble
            return found
        with patch.object(api, "search_chats", answer):
            return api.search(self.request(query))

    def ask(self, query):
        """One call of the handler, as `(code, data, retry_after)`."""
        return of(self.search(query))

    def free(self):
        """Take every place at once without waiting, then give them back. False when one of them was not free."""
        taken = 0
        try:
            for _ in range(api.SEARCHES_AT_ONCE):
                if not api.PLACES.acquire(blocking=False):
                    return False
                taken += 1
            return True
        finally:
            for _ in range(taken):
                api.PLACES.release()


class AnswerTests(SearchCase):
    def test_a_text_that_cannot_be_searched_is_refused_before_any_search(self):
        """(the text, the answer). Every one of these costs no place and no read of a chat."""
        cases = (("no text at all", {}), ("an empty list of values", {"q": []}), ("an empty text", {"q": [""]}),
                 ("only spaces", {"q": ["   "]}), ("one character", {"q": ["q"]}),
                 ("too long", {"q": ["x" * 101]}), ("no text of its own", {"q": [7]}))
        for name, query in cases:
            with self.subTest(text=name):
                self.asked.clear()
                self.assertEqual(self.ask(query), (422, TOO_SHORT, None))
                self.assertEqual(self.asked, [])
        self.assertTrue(self.free())

    def test_the_query_names_every_chat_of_the_list_or_the_one_chat(self):
        """(the query, the chat that `search_chats` was asked for, the answer)."""
        cases = (("no chat is every chat", {"q": [WORD]}, None, (200, ANSWER, None)),
                 ("one chat by its ID", {"q": [WORD], "chat": ["alpha"]}, "alpha", (200, ANSWER, None)),
                 ("a name asked twice gives its first value",
                  {"q": [WORD, "other"], "chat": ["alpha", "beta"]}, "alpha", (200, ANSWER, None)))
        for name, query, chat, expected in cases:
            with self.subTest(query=name):
                self.asked.clear()
                self.assertEqual(self.ask(query), expected)
                self.assertEqual([(type(query_of).__name__, chat_of) for query_of, chat_of in self.asked],
                                 [("Query", chat)])
        # An unknown chat is the KeyError of `search_chats`, and the page gets one plain 404.
        self.asked.clear()
        self.assertEqual(of(self.search({"q": [WORD], "chat": ["nowhere"]}, trouble=KeyError("nowhere"))),
                         (404, UNKNOWN, None))
        self.assertEqual([chat_of for _, chat_of in self.asked], ["nowhere"])


class BusyTests(SearchCase):
    def test_a_third_search_does_not_wait_for_two_that_are_running(self):
        """Both places are held, so the third is refused at once. A text that cannot be searched is still checked
        first, so it is a 422 and no 429."""
        held, two = threading.Event(), threading.Event()
        lock = threading.Lock()
        running = 0

        def slow(settings, query, chat=None):
            nonlocal running
            with lock:
                running += 1
                if running == api.SEARCHES_AT_ONCE:
                    two.set()
            self.assertTrue(held.wait(5), "the test never let the searches end")
            return ANSWER

        answers = []
        with patch.object(api, "search_chats", slow):
            threads = [threading.Thread(target=lambda: answers.append(api.search(self.request({"q": [WORD]}))))
                       for _ in range(api.SEARCHES_AT_ONCE)]
            for thread in threads:
                thread.start()
            try:
                self.assertTrue(two.wait(5), "the two searches did not both start")
                self.assertEqual(of(api.search(self.request({"q": [WORD]}))), BUSY)
                self.assertEqual(of(api.search(self.request({"q": ["x"]}))), (422, TOO_SHORT, None))
            finally:
                held.set()
                for thread in threads:
                    thread.join(5)
        self.assertEqual(len(answers), api.SEARCHES_AT_ONCE)
        self.assertTrue(self.free(), "a search kept its place")

    def test_the_place_comes_back_on_every_way_out(self):
        """(what the search does, the answer). An unknown chat gives its 404, and a search that raises gives its
        place back too."""
        cases = (("an unknown chat", {"q": [WORD], "chat": ["nowhere"]}, KeyError("nowhere"), None),
                 ("a search that raises", {"q": [WORD]}, RuntimeError("the read failed"), RuntimeError))
        for name, query, trouble, raised in cases:
            with self.subTest(way=name):
                self.assertTrue(self.free(), "a place was left before this case")
                self.asked.clear()
                if raised is None:
                    self.assertEqual(of(self.search(query, trouble=trouble)), (404, UNKNOWN, None))
                else:
                    with self.assertRaises(raised):
                        self.search(query, trouble=trouble)
                self.assertTrue(self.free(), "the search kept its place")


class TableTests(SearchCase):
    def test_the_route_is_one_read_of_the_search_module(self):
        self.assertEqual({key for key in api.ROUTES}, {("GET", "/api/search")})
        self.assertIs(routes.load_table()[("GET", "/api/search")].handler, api.search)
        # A read has no action word, so no audit record names it.
        self.assertIsNone(api.ROUTES[("GET", "/api/search")].action)
        self.assertEqual(routes.PERMISSIONS[("GET", "/api/search")], "viewer")
        self.assertIn("search.api", routes.MODULES)


class ServedTests(unittest.TestCase):
    """The route over the real server, with a signed-in viewer and a fake `search_chats`."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.access = FakeAccess([{"id": "pebble", "label": "Pebble", "role": "viewer", "enabled": True,
                                   "mail": [], "revision": 1},
                                  {"id": "rivet", "label": "Rivet", "role": "owner", "enabled": True,
                                   "mail": [], "revision": 1}])
        self.access.path = Path(temp.name) / "access.json"
        self.settings = Settings({"bind": "127.0.0.1", "port": 0, "hosts": ["parlor-room.test"],
                                  "clients": ["127.0.0.1/32"], "access_file": str(self.access.path),
                                  "sessions": []})
        self.settings.access = self.access
        self.token = self.access.sign_in("pebble")
        self.log = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.server = Server(self.settings)
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(self.server.shutdown)

    def call(self, path, token=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        self.addCleanup(connection.close)
        headers = {"Host": "parlor-room.test", "Origin": "http://parlor-room.test"}
        if token is not None:
            headers["Cookie"] = f"{COOKIE}={token}"
        try:
            connection.request("GET", path, None, headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def test_a_signed_in_viewer_gets_the_answer_and_the_text_is_in_no_record(self):
        # No `new` here: the patch makes a mock of `search_chats`, so the test can count the calls.
        with patch.object(api, "search_chats", return_value=ANSWER) as searched:
            self.assertEqual(self.call(f"/api/search?q={WORD}&chat=alpha", self.token), (200, ANSWER))
            self.assertEqual(self.call("/api/search", None),
                             (401, {"error": "Open a one-time Parlor Room link"}))
        # The read reached the handler once, the request without a cookie not at all.
        searched.assert_called_once()
        # A read leaves no audit record, so the text of the search is nowhere in what the server writes.
        self.assertEqual([line for line in self.log.getvalue().splitlines() if line.startswith("{")], [])
        self.assertNotIn(WORD, self.log.getvalue())


if __name__ == "__main__":
    unittest.main()
