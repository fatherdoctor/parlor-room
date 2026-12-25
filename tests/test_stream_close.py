"""An open stream ends at once when its right is lost, and a request from another site is refused (design sign-in.md,
section 8)."""

import http.client
import itertools
import json
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room.access import COOKIE, public_id
from parlor_room.routes import ENROLL, Response, Route, Stream
from passkey_fakes import text
from passkey_site import HOST, ORIGIN, PasskeySite

# The old code looks once a second. A busy machine gets half a second, far more than the 50 ms of one look.
LIMIT = 0.5
EVENTS = ("GET", "/api/events")
KEY = "import sys; from parlor_room.access import Access; Access(sys.argv[1]).reset_passkeys(sys.argv[2])"


class StreamCloseTests(PasskeySite):
    def listen(self, cookie):
        """An open stream that has just delivered: each of its snapshots is the time at which it was made."""
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        self.addCleanup(connection.close)
        connection.request("GET", EVENTS[1], headers={"Host": HOST, "Cookie": f"{COOKIE}={cookie}"})
        response = connection.getresponse()
        self.assertEqual(response.status, 200)
        self.next_snapshot(response)
        return response

    def next_snapshot(self, stream):
        while not (line := stream.readline()).startswith(b"data: "):
            self.assertTrue(line, "the stream ended")
        return float(line[6:])

    def act(self, path, data, cookie, device):
        # Turning access off asks for no touch.
        touch = None if data.get("enabled") is False else self.touch_for(path, data, cookie, device)[1]
        self.assertEqual(self.call(path, data, cookie=cookie, touch=touch)[0], 200)

    def test_a_lost_right_ends_the_stream_at_once_and_no_other(self):
        def session():
            return self.access.principal(self.moss).device_id

        def update(**change):
            self.act("/api/accounts/update", {"account": "moss", "revision": 1, **change}, self.cookie, self.owner_key)

        cases = {
            "passkey removed": lambda: self.act("/api/passkeys/remove", {"passkey": public_id(text(self.key.ident))},
                                                self.cookie, self.owner_key),
            "device signed out": lambda: self.act("/api/devices/revoke", {"device": session()}, self.cookie,
                                                  self.owner_key),
            "role changed": lambda: update(role="operator"),
            "account off": lambda: update(enabled=False),
            "a touch of its own session": lambda: self.act("/api/devices/link", {}, self.moss, self.key),
            "key at the terminal": lambda: subprocess.run(
                [sys.executable, "-c", KEY, str(self.access.path), self.owner], check=True,
                cwd=Path(__file__).parent.parent),
        }
        for name, lose in cases.items():
            with self.subTest(name):
                self.setUp()
                self.owner_key, self.cookie = self.turn_on()
                self.key, self.moss = self.add_person("moss", "viewer", 2, second_key=True)
                second = self.device(account="moss", number=3)
                self.enroll_with_link(self.access.issue(account="moss"), second)  # So that one can be removed.
                _, third = self.add_person("pebble", "viewer", 4)  # The other person, whom no act is about.
                self.server.routes[EVENTS] = Route(handler=lambda request: Stream(
                    iter(lambda: str(time.monotonic()).encode(), None)))
                # `key` takes the passkeys of an owner: there the owner is the one who loses.
                other = self.listen(third)
                stream = self.listen(self.cookie if name.startswith("key") else self.moss)
                last = self.next_snapshot(other)
                lose()
                acted = time.monotonic()
                stream.read()
                self.assertLess(time.monotonic() - acted, LIMIT)
                # A write that is not about this person keeps the pace of one snapshot a second.
                while last < acted:
                    before, last = last, self.next_snapshot(other)
                    self.assertGreater(last - before, 0.9)

    def post(self, path, sites, cookie):
        """A POST with one Sec-Fetch-Site header for each value of `sites`."""
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        self.addCleanup(connection.close)
        connection.putrequest("POST", path, skip_host=True)
        for name, value in (("Host", HOST), ("Origin", ORIGIN), ("Cookie", f"{COOKIE}={cookie}"),
                            ("Content-Type", "application/json"), ("Content-Length", "2"),
                            *(("Sec-Fetch-Site", site) for site in sites)):
            connection.putheader(name, value)
        connection.endheaders(b"{}")
        response = connection.getresponse()
        return response.status, json.loads(response.read())

    def test_every_post_from_another_site_is_refused(self):
        refused = (403, {"error": "Request origin is not allowed"})
        for sites in (["cross-site"], ["same-site"], ["none"], ["same-origin", "same-origin"], ["same-origin"], []):
            for path, passes in (("/api/passkeys/label", 409), (ENROLL, 401), ("/api/logout", 200)):
                with self.subTest(sites=sites, path=path):
                    answer = self.post(path, sites, self.access.redeem(self.access.issue(reset=True)))
                    if sites in ([], ["same-origin"]):
                        self.assertEqual(answer[0], passes)
                    else:
                        self.assertEqual(answer, refused)

    def test_no_answer_of_any_route_lets_another_origin_read_it(self):
        for method, path in (*self.server.routes, ("POST", ENROLL)):
            for signed_in in (True, False):
                with self.subTest(method=method, path=path, signed_in=signed_in):
                    cookie = self.access.redeem(self.access.issue(reset=True)) if signed_in else "none"
                    connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
                    connection.request(method, path, b"{}" if method == "POST" else None, {
                        "Host": HOST, "Origin": ORIGIN, "Cookie": f"{COOKIE}={cookie}",
                        "Content-Type": "application/json"})
                    names = [name.lower() for name, _ in connection.getresponse().getheaders()]
                    connection.close()
                    self.assertEqual([name for name in names if name.startswith("access-control-")], [])


if __name__ == "__main__":
    unittest.main()
