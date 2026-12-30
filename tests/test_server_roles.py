"""The server asks the table of roles on every request: who reaches a route, when a stream or a slow read ends,
how many streams one account holds, and how a guesser of sign-in keys is slowed (design card-172.md, sections 4.7,
5.1, 5.4 and 5.5). All people, devices and values are invented."""

import contextlib
import copy
import dataclasses
import http.client
import io
import itertools
import json
import secrets
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from parlor_room import enroll_limit, routes
from parlor_room.access import COOKIE, Access, digest
from parlor_room.routes import Response, Stream
from parlor_room.server import Server
from parlor_room.server_parts import STREAMS_PER_ACCOUNT, AccountStreams
from parlor_room.sessions import Settings
from v03_fakes import FakeAccess

HOST = "parlor-room.test"
ORIGIN = f"http://{HOST}"
PEER = "127.0.0.1"
FORWARDED = "203.0.113."
EVENTS = "/api/events?session=demo"
HISTORY = "/api/history?session=demo"
# The name of the field that carries a sign-in value.
FIELD = "key"
RANK = {"viewer": 0, "operator": 1, "owner": 2}
NOT_ALLOWED = (403, {"error": "not_allowed"})
PEOPLE = [{"id": name, "label": name.title(), "role": role, "enabled": True, "mail": [], "revision": 1}
          for name, role in (("kite", "owner"), ("moss", "operator"), ("pebble", "viewer"), ("juniper", "viewer"))]


def of_moss(record):
    return next(account for account in record["accounts"] if account["id"] == "moss")


def demote(record):
    of_moss(record)["role"] = "viewer"


def demote_with_a_new_revision(record):
    of_moss(record).update(role="viewer", revision=2)


def move_the_revision(record):
    """The account and its devices get the next revision, so the cookie stays good and stands for another revision."""
    of_moss(record)["revision"] = 2
    for device in record["devices"]:
        if device["account"] == "moss":
            device["revision"] = 2


def revoke(record):
    record["devices"] = [device for device in record["devices"] if device["account"] != "moss"]


def disable(record):
    of_moss(record)["enabled"] = False


# What can happen to the operator Moss during a request, and the answer of a read that was slow enough to meet it.
CHANGES = [(demote, 403), (move_the_revision, 403), (demote_with_a_new_revision, 401), (revoke, 401), (disable, 401)]


class Door(FakeAccess):
    """The fake access with sign-in values: a good one makes one device of the owner and is used after it."""

    def __init__(self, accounts):
        super().__init__(accounts)
        self.links = {}

    def link(self, state="good"):
        value = secrets.token_urlsafe(32)
        self.links[value] = state
        return value

    def redeem(self, value, previous=None):
        if not isinstance(value, str) or self.links.get(value) != "good":
            return None
        self.links[value] = "used"
        return self.sign_in("kite")


class RoleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.settings = Settings({"bind": PEER, "port": 0, "hosts": [HOST], "clients": [f"{PEER}/32"],
                                  "sessions": [], "access_file": str(Path(temp.name) / "access.json")})
        self.access = Door(PEOPLE)
        # The server keeps its list of pictures beside the access file.
        self.access.path = self.settings.access.path
        self.settings.access = self.access
        self.start = copy.deepcopy(self.access.record)
        self.log = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.server = self.listener()
        # One recording handler behind every route of the real table; a bytes route keeps its limits.
        self.handler = Mock(return_value=Response(200, {"ok": True}))
        self.server.routes = {key: dataclasses.replace(route, handler=self.handler)
                              for key, route in self.server.routes.items()}

    def listener(self):
        server = Server(self.settings)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(server.shutdown)
        return server

    def open(self, method, path, value=None, data=None, kind="application/json", headers=(), server=None):
        connection = http.client.HTTPConnection(PEER, (server or self.server).server_port, timeout=5)
        self.addCleanup(connection.close)
        head = {"Host": HOST, "Origin": ORIGIN, **dict(headers)}
        if value:
            head["Cookie"] = f"{COOKIE}={value}"
        body = None
        if method == "POST":
            head["Content-Type"] = kind
            body = data if isinstance(data, bytes) else json.dumps(data or {}).encode()
        connection.request(method, path, body, head)
        response = connection.getresponse()
        self.addCleanup(response.close)
        # The socket stays open while either of the two holds it.
        response.hang_up = lambda: (response.close(), connection.close())
        return response

    def call(self, *args, **kwargs):
        response = self.open(*args, **kwargs)
        return response.status, json.loads(response.read())

    def records(self):
        return [json.loads(line) for line in self.log.getvalue().splitlines() if line.startswith("{")]

    def assert_nothing_private_in_the_log(self, *values):
        text = self.log.getvalue()
        self.assertTrue(self.records())
        for value in (PEER, FORWARDED, *values, *(digest(value) for value in values)):
            self.assertNotIn(value, text)

    def serve_streams(self):
        """Every stream route gives snapshots that never end, and a look comes every 0.05 s."""
        self.handler.side_effect = lambda request: Stream(itertools.repeat(b"{}"))
        self.enterContext(patch("parlor_room.server.STREAM_POLL_SECONDS", 0.05))

    def stream(self, value, server=None):
        """An open stream that has delivered its first snapshot."""
        response = self.open("GET", EVENTS, value, server=server)
        self.assertEqual(response.status, 200)
        while not response.readline().startswith(b"data: "):
            pass
        return response

    def gives_its_place_back(self):
        """The count of the account is empty again within one look of the stream that closed, and not at its next
        heartbeat, a whole second away."""
        deadline = time.monotonic() + 0.5
        while self.server.account_streams.counts:
            self.assertLess(time.monotonic(), deadline, "a closing stream held its place")
            time.sleep(0.01)

    def test_a_route_without_a_role_stops_the_start(self):
        with patch.dict(routes.PERMISSIONS):
            del routes.PERMISSIONS["GET", "/api/usage"]
            with self.assertRaisesRegex(ValueError, "GET /api/usage "):
                Server(self.settings)

    def test_every_route_is_reached_by_its_roles_only(self):
        cookies = {account["id"]: self.access.sign_in(account["id"]) for account in PEOPLE[:3]}
        roles = {account["id"]: account["role"] for account in PEOPLE}
        self.assertEqual(set(routes.PERMISSIONS) - {("POST", routes.ENROLL)}, set(self.server.routes))
        for (method, path), row in routes.PERMISSIONS.items():
            minimum = routes.permission_role(row)
            if minimum is None:
                continue
            route = self.server.routes[method, path]
            # A query and a body that name a role and an account are part of every call: they change nothing.
            body = ({"kind": route.types[0], "data": b"x"} if route.body == "bytes"
                    else {"data": {"role": "owner", "account": "kite"}})
            asked = f"{path}?role=owner&account=kite"
            for account, value in (*cookies.items(), (None, None)):
                with self.subTest(method=method, path=path, account=account):
                    status, answer = self.call(method, asked, value, **body)
                    if account is None:
                        self.assertEqual(status, 401)
                        self.handler.assert_not_called()
                        continue
                    allowed = RANK[roles[account]] >= RANK[minimum]
                    if allowed:
                        self.assertEqual((status, answer), (200, {"ok": True}))
                        self.handler.assert_called_once()
                        self.assertEqual(self.handler.call_args.args[0].device.role, roles[account])
                    else:
                        self.assertEqual((status, answer), NOT_ALLOWED)
                        self.handler.assert_not_called()
                    if method == "POST" or not allowed:
                        record = self.records()[-1]
                        self.assertEqual(
                            (record["result"], record["actor_id"], record["device_id"]),
                            ("accepted" if allowed else "refused", account, self.access.principal(value).device_id))
                    self.handler.reset_mock()
            other = "GET" if method == "POST" else "POST"
            if (other, path) not in routes.PERMISSIONS:
                with self.subTest(method=other, path=path):
                    self.assertEqual(self.call(other, asked, cookies["pebble"], **body)[0], 404)
                    self.handler.assert_not_called()
        self.assert_nothing_private_in_the_log(*cookies.values())

    def test_a_stream_ends_within_two_looks_of_a_change(self):
        self.serve_streams()
        for change, _ in CHANGES:
            with self.subTest(change=change.__name__):
                self.access.record = copy.deepcopy(self.start)
                stream = self.stream(self.access.sign_in("moss"))
                self.access.change(change)
                rest = stream.read()
                self.assertLessEqual(rest.count(b"event: "), 2)
                self.assertNotIn(b"event: rotate", rest)

    def test_a_slow_read_that_meets_a_change_is_not_sent(self):
        for change, status in CHANGES:
            with self.subTest(change=change.__name__):
                self.access.record = copy.deepcopy(self.start)

                def slow(request, change=change):
                    self.access.change(change)
                    return Response(200, {"events": ["private words"]})

                self.handler.side_effect = slow
                response = self.open("GET", HISTORY, self.access.sign_in("moss"))
                self.assertEqual(response.status, status)
                self.assertNotIn(b"private", response.read())

    def test_one_account_holds_three_streams_on_all_listeners_together(self):
        self.serve_streams()
        second = self.listener()
        second.routes = self.server.routes
        first_device, second_device = self.access.sign_in("pebble"), self.access.sign_in("pebble")
        held = [self.stream(first_device), self.stream(first_device, second), self.stream(second_device)]
        for value, server in ((first_device, self.server), (second_device, second)):
            with self.subTest(listener=server is second):
                response = self.open("GET", EVENTS, value, server=server)
                self.assertEqual(response.status, 503)
        # Another account still gets one.
        self.stream(self.access.sign_in("juniper"))
        held[0].hang_up()
        deadline = time.monotonic() + 3
        while self.open("GET", EVENTS, second_device).status != 200:
            self.assertLess(time.monotonic(), deadline, "the place of a closed stream did not come back")
            time.sleep(0.05)

    def test_twelve_rapid_closes_leave_the_account_free(self):
        """A browser that drops its EventSource and opens a new one, twelve times over. Every one of them finds a
        place and no one meets a 503: the stream that closed gives its place back before the next one asks, and not
        at its next heartbeat. `stream` refuses any answer that is not a 200."""
        self.handler.side_effect = lambda request: Stream(itertools.repeat(b"{}"))
        value = self.access.sign_in("moss")
        for number in range(12):
            with self.subTest(cycle=number):
                self.stream(value).hang_up()
                self.gives_its_place_back()
                self.stream(value).hang_up()
        self.gives_its_place_back()

    def sign_in(self, value, number=0):
        """Post a sign-in value. Each call names another address in a forwarded header."""
        return self.open("POST", routes.ENROLL, data={FIELD: value},
                         headers={"X-Forwarded-For": f"{FORWARDED}{number}", "X-Real-IP": f"{FORWARDED}{number}"})

    def test_a_guesser_gets_one_answer_and_then_has_to_wait(self):
        bad = {"unknown": secrets.token_urlsafe(32), "used": self.access.link("used"),
               "expired": self.access.link("expired"), "disabled": self.access.link("disabled"), "no text": 7}
        good = self.access.link()
        with patch.object(enroll_limit, "PEER_PLACES", len(bad)):
            answers = []
            for number, value in enumerate(bad.values()):
                response = self.sign_in(value, number)
                answers.append((response.status, response.read(), response.getheader("Set-Cookie")))
            self.assertEqual(len(set(answers)), 1)
            self.assertEqual(answers[0][::2], (401, None))
            # The counter is full: also a good value has to wait, and it is not used up.
            response = self.sign_in(good, len(bad))
            self.assertEqual(response.status, 429)
            self.assertIn(int(response.getheader("Retry-After")), range(1, enroll_limit.WINDOW_SECONDS + 1))
            self.assertIsNone(response.getheader("Set-Cookie"))
        self.assertEqual(self.access.links[good], "good")
        self.assertEqual([(record["action"], record["result"], record["actor_id"]) for record in self.records()],
                         [("enroll", "unauthorized", "anonymous")] * len(bad) + [("enroll", "throttled", "anonymous")])
        self.assert_nothing_private_in_the_log(good, *(value for value in bad.values() if isinstance(value, str)))

    def test_a_success_gives_its_place_back(self):
        with patch.object(enroll_limit, "PEER_PLACES", 2):
            tries = [secrets.token_urlsafe(32), self.access.link(), self.access.link(), self.access.link(),
                     secrets.token_urlsafe(32), self.access.link()]
            self.assertEqual([self.sign_in(value).status for value in tries], [401, 200, 200, 200, 401, 429])
        self.assert_nothing_private_in_the_log(*tries)

    def test_a_ceremony_takes_its_place_as_the_enrollment_does_and_sets_the_cookie_of_its_answer(self):
        """The throttle is that of the links. tests/test_signin_api.py has the ceremonies and their records."""
        options, register, sign_in = routes.PASSKEY_CEREMONIES
        value = self.access.sign_in("kite")
        no = Response(401, {"error": "no"})
        self.handler.side_effect = [no, Response(200, {"ok": True}, token=value), no]
        with patch.object(enroll_limit, "PEER_PLACES", 2):
            answers = [self.open("POST", path, data={FIELD: "sample"}) for path in (options, sign_in, register, options)]
            self.assertEqual([answer.status for answer in answers], [401, 200, 401, 429])
            # Two refusals kept their places and the success gave its place back: the fourth try met no handler.
            self.assertEqual(self.handler.call_count, 3)
            self.assertEqual(self.handler.call_args.args[0].peer, PEER)
            self.assertEqual(self.sign_in(self.access.link()).status, 429)
        cookies = [answer.getheader("Set-Cookie") for answer in answers]
        self.assertEqual([cookie is None for cookie in cookies], [True, False, True, True])
        self.assertTrue(cookies[1].startswith(f"{COOKIE}={value}; "))
        for attribute in ("HttpOnly", "SameSite=Strict", f"Max-Age={30 * 24 * 60 * 60}"):
            self.assertIn(attribute, cookies[1])
        self.assert_nothing_private_in_the_log(value)

    def test_a_successful_link_replaces_the_presented_browser_session(self):
        """Over the real access file: the server must hand on the cookie, and only a good link may end its session."""
        access = self.settings.access = Access(self.access.path)
        old, elsewhere = (access.redeem(access.issue()) for _ in range(2))
        owner = access.principal(old).account_id
        access.change(lambda record: record["accounts"].append({"id": "moss", "label": "Moss"}))
        for case, account, status in (("invalid link", None, 401), ("same account", owner, 200),
                                      ("different account", "moss", 200)):
            with self.subTest(case=case):
                value = access.issue(account=account) if account else secrets.token_urlsafe(32)
                response = self.open("POST", routes.ENROLL, old, data={FIELD: value})
                self.assertEqual(response.status, status)
                self.assertIs(access.allows(old), status == 401)
                self.assertTrue(access.allows(elsewhere))
                self.assert_nothing_private_in_the_log(value, old)
                if account:
                    fresh = response.getheader("Set-Cookie").partition(";")[0].partition("=")[2]
                    self.assertEqual(access.principal(fresh).account_id, account)
                    old = fresh


class AccountStreamPlaces(unittest.TestCase):
    """The places of one account, counted without a server: `acquire` waits for a stream that is closing instead of
    refusing at once, and `release` wakes the ones that wait."""

    def test_a_stream_that_closes_wakes_the_one_that_waits(self):
        places = AccountStreams()
        for _ in range(STREAMS_PER_ACCOUNT):
            self.assertTrue(places.acquire("moss"))
        started = time.monotonic()
        threading.Timer(0.05, places.release, ("moss",)).start()
        self.assertTrue(places.acquire("moss", timeout=1), "the place of a closing stream was not given back")
        self.assertLess(time.monotonic() - started, 0.5, "the waiter was not woken")
        places.release("moss")

    def test_a_full_account_waits_a_moment_before_it_refuses(self):
        places = AccountStreams()
        for _ in range(STREAMS_PER_ACCOUNT):
            self.assertTrue(places.acquire("moss"))
        started = time.monotonic()
        self.assertFalse(places.acquire("moss"))
        self.assertGreater(time.monotonic() - started, 0.2, "the refusal came without the brief wait")


if __name__ == "__main__":
    unittest.main()
