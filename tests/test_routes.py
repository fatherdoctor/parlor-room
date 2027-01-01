"""The route table: what it holds, what is checked before a handler, and that the v0.1 answers stay the same."""

import contextlib
import http.client
import io
import json
import sys
import tempfile
import threading
import types
import unittest
from importlib import import_module
from pathlib import Path
from unittest.mock import Mock, patch

from parlor_room import routes, sessions
from parlor_room.__main__ import main
from parlor_room.access import Principal, digest
from parlor_room.routes import Response, Route
from parlor_room.server import Server, api_table
from parlor_room.sessions import Settings
from v03_fakes import FakeAccess, FakeReader

ORIGIN = "http://parlor-room.test"
GENERATION = "a" * 32
PAGE = {"events": [], "earlier": None}
# The routes of the people, with their action words. Only account creation is still unavailable.
PEOPLE = {
    ("GET", "/api/me"): None, ("POST", "/api/devices/revoke"): "device_revoke",
    ("POST", "/api/devices/link"): "device_link",
    ("GET", "/api/accounts"): None, ("POST", "/api/accounts"): "account_create",
    ("POST", "/api/accounts/update"): "account_change", ("POST", "/api/passkeys/label"): "passkey_label",
    ("POST", "/api/passkeys/remove"): "passkey_remove", ("POST", "/api/accounts/link"): "account_link",
    ("POST", "/api/passkeys/lost"): "passkey_lost", ("POST", "/api/passkeys/lost/clean"): "passkey_clean"}


class FakeAdapter:
    multiline = True
    supports_approvals = True

    def __init__(self):
        self.calls = []

    def snapshot(self):
        return {"events": [], "pending": [], "status": "Connected", "send": True,
                "generation": GENERATION, "delivery": None, "phase": "idle"}

    def earlier_page(self, generation, before):
        if generation != GENERATION:
            raise ValueError("The transcript changed")
        self.calls.append(("earlier_page", before))
        return PAGE

    def send(self, *args):
        self.calls.append(("send", *args))

    def control(self, *args):
        self.calls.append(("control", *args))

    def decide(self, *args):
        self.calls.append(("decide", *args))


def api_module(name, *keys):
    module = types.ModuleType(name)
    module.ROUTES = {key: Route(handler=Mock()) for key in keys}
    return module


class TableTests(unittest.TestCase):
    def test_the_table_holds_the_v01_routes_with_their_actions(self):
        # The room modules fill their tables in later steps, each with its own tests.
        # One route per line, in alphabetical order of the path.
        self.assertEqual({key: route.action for key, route in routes.load_table().items()
                          if not key[1].startswith("/api/room/")}, {
            # The tap of the person at the page (design first-install.md, sections 4.1 and 4.2).
            ("GET", "/api/agents"): None,
            ("POST", "/api/agents/allow"): "agent_allow",
            ("POST", "/api/agents/not-now"): "agent_not_now",
            ("POST", "/api/agents/powers"): "agent_powers",
            ("GET", "/api/agents/rules"): None,
            ("POST", "/api/agents/rules"): "agent_rules",
            ("POST", "/api/agents/take-back"): "agent_take_back",
            ("POST", "/api/connect/approve"): "connect_approve",
            ("POST", "/api/connect/cancel"): "connect_cancel",
            ("POST", "/api/connect/deny"): "connect_deny",
            ("POST", "/api/connect/poll"): "connect_poll",
            ("POST", "/api/connect/start"): "connect_start",
            ("GET", "/api/connect/waiting"): None,
            ("POST", "/api/control"): "turn_control",
            ("POST", "/api/decision"): "decision",
            ("GET", "/api/events"): None,
            # The exchange room: tests/test_exchange_wiring.py has what they answer.
            ("POST", "/api/exchange/asks"): "exchange_asks",
            ("POST", "/api/exchange/confirm"): "exchange_confirm",
            ("POST", "/api/exchange/cut"): "exchange_cut",
            ("POST", "/api/exchange/delete"): "exchange_delete",
            ("POST", "/api/exchange/hold"): "exchange_hold",
            ("GET", "/api/exchange/members"): None,
            ("POST", "/api/exchange/purge-external"): "exchange_purge",
            ("GET", "/api/exchange/settings"): None,
            ("POST", "/api/exchange/settings"): "exchange_settings",
            ("GET", "/api/exchange/status"): None,
            ("POST", "/api/file"): "file",
            ("GET", "/api/history"): None,
            # The mail of the people it was granted to: tests/test_mail_api.py has what they answer.
            ("GET", "/api/mail"): None,
            ("GET", "/api/mail/item"): None,
            ("GET", "/api/mail/list"): None,
            # The two passkey ceremonies: tests/test_signin_api.py has what they answer.
            ("POST", "/api/passkey/options"): "passkey_options",
            ("POST", "/api/passkey/register"): "passkey_register",
            ("POST", "/api/passkey/sign-in"): "passkey_sign_in",
            ("GET", "/api/picture"): None,
            ("POST", "/api/picture"): "picture",
            ("GET", "/api/rooms"): None,
            ("POST", "/api/rooms"): "room_create",
            ("POST", "/api/rooms/delete"): "room_delete",
            ("POST", "/api/rooms/rename"): "room_rename",
            ("GET", "/api/search"): None,
            ("POST", "/api/send"): "send",
            ("POST", "/api/session-setting"): "session_setting",
            ("GET", "/api/sessions"): None,
            ("POST", "/api/settings/chat"): "set_chat",
            ("POST", "/api/settings/color"): "set_color",
            ("POST", "/api/settings/hidden"): "set_hidden",
            ("POST", "/api/settings/links"): "set_links",
            ("POST", "/api/settings/order"): "set_order",
            ("POST", "/api/trophies/give"): "trophy_give",
            ("POST", "/api/trophies/take"): "trophy_take",
            ("GET", "/api/usage"): None,
            **PEOPLE,
        })

    def test_the_table_is_built_from_the_room_modules_too(self):
        for name in ("api", "settings_api", "api_images", "rooms_api"):
            key = ("GET", "/api/room/sample")
            route = Route(handler=Mock())
            with (self.subTest(module=name),
                  patch.object(import_module(f"parlor_room.room.{name}"), "ROUTES", {key: route})):
                self.assertIs(routes.load_table()[key], route)

    def test_a_route_with_an_unbounded_body_cannot_be_made(self):
        self.assertEqual((Route(Mock()).body, Route(Mock()).max_bytes, Route(Mock()).types), ("json", None, ()))
        good = {"body": "bytes", "max_bytes": 10, "types": ("image/png",)}
        self.assertEqual(Route(Mock(), **good).max_bytes, 10)
        for change in ({"max_bytes": None}, {"max_bytes": 0}, {"max_bytes": -1}, {"types": ()},
                       {"types": "image/png"}, {"body": "text"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                Route(Mock(), **{**good, **change})

    def test_a_path_named_by_two_modules_is_refused(self):
        first = api_module("first", ("GET", "/api/sample"))
        for method in ("GET", "POST"):
            with self.subTest(method=method), self.assertRaisesRegex(ValueError, "/api/sample.*first.*second"):
                routes.build_table([first, api_module("second", (method, "/api/sample"))])

    def test_one_module_may_read_and_write_one_path(self):
        module = api_module("sample", ("GET", "/api/sample"), ("POST", "/api/sample"))
        self.assertEqual(routes.build_table([module]), module.ROUTES)

    def test_no_module_can_take_the_enrollment_route(self):
        with self.assertRaisesRegex(ValueError, "server.py"):
            routes.build_table([api_module("sample", ("POST", "/api/enroll"))])

    def test_a_path_named_twice_stops_the_start(self):
        copy = api_module("parlor_room.copy_api", ("POST", "/api/send"))
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / "config.json"
            config.write_text(json.dumps({"bind": "127.0.0.1", "port": 0, "hosts": ["parlor-room.test"],
                                          "clients": ["127.0.0.1/32"], "sessions": [],
                                          "access_file": str(Path(folder) / "access.json")}))
            with (patch.dict(sys.modules, {copy.__name__: copy}),
                  patch.object(routes, "MODULES", (*routes.MODULES, "copy_api")),
                  patch.object(Server, "serve_forever") as serve,
                  self.assertRaisesRegex(ValueError, "/api/send is named twice")):
                main(["serve", str(config)])
            serve.assert_not_called()


class PermissionTests(unittest.TestCase):
    def test_every_route_of_the_real_table_has_its_row(self):
        table = api_table()
        routes.check_permissions(table)
        self.assertEqual(set(routes.PERMISSIONS) - set(table), {("POST", "/api/enroll")})
        self.assertIsNone(routes.PERMISSIONS["POST", "/api/enroll"])
        # No cookie: the enrollment, and the passkey and connection ceremonies by name.
        self.assertEqual({key for key, role in routes.PERMISSIONS.items() if role is None},
                         {("POST", "/api/enroll"), ("POST", "/api/passkey/options"),
                          ("POST", "/api/passkey/register"), ("POST", "/api/passkey/sign-in"),
                          ("POST", "/api/connect/start"), ("POST", "/api/connect/poll"),
                          ("POST", "/api/connect/cancel")})

    def test_a_table_and_rows_that_differ_are_an_error_that_names_the_route(self):
        table = api_table()
        sample = {("GET", "/api/sample"): Route(handler=Mock())}
        enroll = {("POST", "/api/enroll"): Route(handler=Mock())}
        without_me = {key: route for key, route in table.items() if key != ("GET", "/api/me")}
        without_options = {key: route for key, route in table.items() if key != ("POST", "/api/passkey/options")}
        cases = [
            ("a route without a row", {**table, **sample}, {}, "GET /api/sample"),
            ("a row without a route", without_me, {}, "GET /api/me"),
            ("a row without a route, of a path that has another", table, {("GET", "/api/send"): "viewer"},
             "GET /api/send"),
            ("an unknown role word", table, {("GET", "/api/usage"): "admin"}, "GET /api/usage"),
            ("a role in other letters", table, {("GET", "/api/usage"): "Owner"}, "GET /api/usage"),
            ("no role for a route with a cookie", table, {("POST", "/api/send"): None}, "POST /api/send"),
            ("the enrollment in a module", {**table, **enroll}, {}, "POST /api/enroll"),
            ("a role for the enrollment", table, {("POST", "/api/enroll"): "viewer"}, "POST /api/enroll"),
            ("a role for a ceremony", table, {("POST", "/api/passkey/sign-in"): "viewer"},
             "POST /api/passkey/sign-in"),
            ("a ceremony in no module", without_options, {}, "POST /api/passkey/options"),
            ("a touch row with an unknown role", table, {("POST", "/api/send"): ("admin", "touch")}, "POST /api/send"),
            ("a touch row on GET", table, {("GET", "/api/me"): ("viewer", "touch")}, "GET /api/me"),
            ("a touch row on a bytes route", table,
             {("POST", "/api/picture"): ("viewer", "touch")}, "POST /api/picture"),
            ("a touch row on logout", table, {("POST", "/api/logout"): ("viewer", "touch")}, "POST /api/logout"),
            ("a row with an unknown second word", table, {("POST", "/api/send"): ("viewer", "other")},
             "POST /api/send"),
        ]
        for name, routes_of_case, rows, named in cases:
            with (self.subTest(name), patch.dict(routes.PERMISSIONS, rows),
                  self.assertRaisesRegex(ValueError, f"{named} ")):
                routes.check_permissions(routes_of_case)

    def test_a_role_may_do_what_the_roles_below_it_may_and_an_unknown_one_nothing(self):
        words = {"viewer": ("read",), "operator": ("read", "write"), "owner": ("read", "write", "administer")}
        no_roles = (None, "", "admin", "Owner", "owner ", 2, True, ("owner",), ["owner"])
        for role, expected in words.items():
            with self.subTest(role=role):
                self.assertEqual(routes.capabilities(role), expected)
                # A role is enough for a minimum exactly when it has every word of that minimum.
                self.assertEqual({minimum: routes.permitted(role, minimum) for minimum in words},
                                 {minimum: set(words[minimum]) <= set(expected) for minimum in words})
        for value in no_roles:
            with self.subTest(value=value):
                self.assertEqual(routes.capabilities(value), ())
                for role in words:
                    self.assertIs(routes.permitted(value, role), False)
                    self.assertIs(routes.permitted(role, value), False)
                self.assertIs(routes.permitted(value, value), False)


class FakeTests(unittest.TestCase):
    """The fakes of tests/v03_fakes.py, against which the later tests are written."""

    def test_the_fake_access_knows_people_and_keeps_the_last_owner(self):
        kite = {"id": "kite", "label": "Kite", "role": "owner", "enabled": True, "mail": [], "revision": 1}
        moss = {"id": "moss", "label": "Moss", "role": "viewer", "enabled": True, "mail": ["box-1"], "revision": 1}
        access = FakeAccess([kite, moss])
        value = access.sign_in("moss")
        principal = access.principal(value)
        self.assertIsInstance(principal, Principal)
        self.assertEqual((principal.account_id, principal.role, principal.revision, principal.mail),
                         ("moss", "viewer", 1, ("box-1",)))
        self.assertIsNone(access.principal("x" * 43))

        listed = access.accounts()
        self.assertEqual(listed["accounts"], [kite, moss])
        self.assertEqual([(device["id"], device["account"], device["revision"]) for device in listed["devices"]],
                         [(principal.device_id, "moss", 1)])
        self.assertEqual(set(listed["devices"][0]),
                         {"id", "account", "revision", "issued", "expires", "last_used_day", "passkey"})
        self.assertNotIn(digest(value), json.dumps(listed))

        def promote(record):
            record["accounts"][1].update(role="operator", revision=2)

        def no_owner(change):
            return lambda record: record["accounts"][0].update(change)

        access.change(promote)
        self.assertEqual(access.accounts()["accounts"][1]["role"], "operator")
        # The cookie is of the revision before.
        self.assertIsNone(access.principal(value))
        for change in ({"enabled": False}, {"role": "operator"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                access.change(no_owner(change))
        self.assertEqual(access.accounts()["accounts"][0], kite)

    def test_the_fake_reader_answers_the_three_reads(self):
        items = [{"id": f"m{number:02}", "title": f"Note {number}", "time": number,
                  "body": "about the shelf" if number % 2 else "about the door",
                  "status": "new" if number < 55 else "completed"} for number in range(60)]
        reader = FakeReader({"box-1": items})
        self.assertEqual(reader.counts("box-1"),
                         {"new": 55, "completed": 5, "refreshed": reader.refreshed, "incomplete": False})
        first = reader.page("box-1", "all", "", None)
        rest = reader.page("box-1", "all", "", first["cursor"])
        self.assertEqual([row["id"] for row in first["items"] + rest["items"]],
                         [f"m{number:02}" for number in reversed(range(60))])
        self.assertEqual((len(first["items"]), rest["cursor"], first["incomplete"]), (50, None, False))
        self.assertEqual(first["items"][0], {"id": "m59", "title": "Note 59", "time": 59, "status": "completed"})
        self.assertEqual([row["id"] for row in reader.page("box-1", "completed", "SHELF", None)["items"]],
                         ["m59", "m57", "m55"])
        self.assertEqual(reader.item("box-1", "m03"),
                         {"title": "Note 3", "body": "about the shelf", "time": 3, "status": "new"})
        with self.assertRaises(LookupError):
            reader.item("box-1", "m99")

        reads = (lambda: reader.counts("box-1"), lambda: reader.page("box-1", "new", "", None),
                 lambda: reader.item("box-1", "m03"))
        reader.trouble["box-1"] = "incomplete"
        self.assertEqual(reader.counts("box-1"),
                         {"new": None, "completed": None, "refreshed": reader.refreshed, "incomplete": True})
        self.assertIs(reader.page("box-1", "new", "", None)["incomplete"], True)
        reader.trouble["box-1"] = "failed"
        for read in reads:
            with self.assertRaises(OSError):
                read()


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.adapter = FakeAdapter()
        with patch.dict(sessions.ADAPTERS, {"fake": lambda config: self.adapter}):
            self.settings = Settings({"bind": "127.0.0.1", "port": 0, "hosts": ["parlor-room.test"],
                                      "clients": ["127.0.0.1/32"],
                                      "access_file": str(Path(self.temp.name) / "access.json"),
                                      "sessions": [{"id": "demo", "provider": "fake", "label": "Demo",
                                                    "send": True, "approvals": True}]})
        self.access = self.settings.access
        self.cookie = f"parlor_room_operator={self.access.redeem(self.access.issue())}"
        # The audit records of the writes go to standard error.
        self.log = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.server = Server(self.settings)
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(self.server.shutdown)

    def call(self, method, path, data=None, cookie=None, origin=ORIGIN, content_type="application/json"):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        headers = {"Host": "parlor-room.test"}
        if origin:
            headers["Origin"] = origin
        if cookie:
            headers["Cookie"] = cookie
        body = None
        if method == "POST":
            headers["Content-Type"] = content_type
            body = json.dumps(data if data is not None else {"session": "demo"})
        try:
            connection.request(method, path, body, headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def record_handlers(self):
        """Put one recording handler behind every route of the real table."""
        handler = Mock(return_value=Response(200, {"ok": True}))
        self.server.routes = {key: Route(handler=handler, action=route.action)
                              for key, route in self.server.routes.items()}
        return handler

    def test_the_member_decision_route_is_gone(self):
        self.assertEqual(self.call("POST", "/api/exchange/handle", cookie=self.cookie)[0], 404)

    def test_every_route_is_refused_before_its_handler(self):
        handler = self.record_handlers()
        self.assertTrue(self.server.routes)
        for method, path in self.server.routes:
            with self.subTest(method=method, path=path):
                # The ceremonies have no cookie; every other check comes before them too.
                if routes.PERMISSIONS[method, path] is not None:
                    self.assertEqual(self.call(method, path),
                                     (401, {"error": "Open a one-time Parlor Room link"}))
                refused = (403, {"error": "Request origin is not allowed"})
                self.assertEqual(self.call(method, path, cookie=self.cookie, origin="http://unrelated.test"), refused)
                if method == "POST":
                    self.assertEqual(self.call(method, path, cookie=self.cookie, origin=None), refused)
                    self.assertEqual(self.call(method, path, cookie=self.cookie, content_type="text/plain")[0], 409)
                handler.assert_not_called()
                # The same route with every check passed does reach the handler.
                self.assertEqual(self.call(method, path, cookie=self.cookie), (200, {"ok": True}))
                handler.assert_called_once()
                handler.reset_mock()

    def test_a_handler_receives_the_checked_request(self):
        handler = self.record_handlers()
        self.call("GET", "/api/history?before=one", cookie=self.cookie)
        read = handler.call_args.args[0]
        self.call("POST", "/api/send", {"session": "demo", "text": "Hello"}, cookie=self.cookie)
        write = handler.call_args.args[0]
        self.assertIs(read.settings, self.settings)
        self.assertEqual((read.query, read.body), ({"before": ["one"]}, None))
        self.assertEqual((read.raw, read.content_type, write.raw, write.content_type), (None,) * 4)
        self.assertEqual((write.query, write.body), ({}, {"session": "demo", "text": "Hello"}))
        self.assertEqual(read.device.id, write.device.id)
        other = f"parlor_room_operator={self.access.redeem(self.access.issue())}"
        self.call("GET", "/api/sessions", cookie=other)
        self.assertNotEqual(handler.call_args.args[0].device.id, read.device.id)
        self.assertTrue(read.device.allowed())
        self.access.rotate()
        self.assertFalse(read.device.allowed())

    def test_a_device_names_who_asks_and_a_revoked_one_nobody(self):
        token = self.cookie.split("=", 1)[1]
        fields = ("device_id", "account_id", "role", "revision", "mail", "mode")
        listing = self.access.accounts()
        person, = listing["accounts"]
        browser, = listing["devices"]
        today = (browser["id"], person["id"], "owner", 1, (), "link")
        self.assertNotEqual(browser["id"], digest(token)[:12])
        self.assertEqual(browser["account"], person["id"])
        device = routes.Device(self.access, token)
        self.assertEqual(tuple(getattr(device, name) for name in fields), today)
        self.assertEqual(self.access.principal(token), Principal(*today))
        self.assertTrue(device.allowed())
        self.access.rotate()
        # A sign-out may arrive with such a cookie, so this must not raise.
        gone = routes.Device(self.access, token)
        self.assertEqual(tuple(getattr(gone, name) for name in fields), (None,) * 6)
        self.assertEqual((gone.id, gone.allowed(), device.allowed()), (digest(token), False, False))

    def test_a_cookie_is_allowed_exactly_when_it_has_a_principal(self):
        valid = self.cookie.split("=", 1)[1]
        folder = Path(self.temp.name)
        for value in (valid, "x" * 43, "", None, "é" * 43):
            with self.subTest(value=value):
                self.assertIs(self.access.allows(value), value is valid)
                self.assertEqual(self.access.principal(value) is not None, value is valid)
        # A folder that others can write admits nobody.
        folder.chmod(0o777)
        self.addCleanup(folder.chmod, 0o700)
        self.assertEqual((self.access.allows(valid), self.access.principal(valid)), (False, None))

    def test_people_routes_require_a_cookie_and_creation_stays_closed(self):
        for method, path in PEOPLE:
            with self.subTest(method=method, path=path):
                status, body = self.call(method, path, cookie=self.cookie)
                if method == "GET":
                    self.assertEqual(status, 200)
                    self.assertNotIn("digest", json.dumps(body))
                elif path == "/api/accounts":
                    self.assertEqual((status, body), (503, {"error": "not_built"}))
                elif path.endswith("link") or path.startswith("/api/passkeys/"):
                    self.assertEqual((status, body), (409, {"error": "link_mode"}))
                else:
                    self.assertEqual(status, 404 if path.endswith("revoke") else 422)
                self.assertEqual(self.call(method, path), (401, {"error": "Open a one-time Parlor Room link"}))

    def test_every_write_leaves_its_action_when_it_is_refused(self):
        for path, action in (("/api/enroll", "enroll"), ("/api/send", "send"), ("/api/control", "turn_control"),
                             ("/api/decision", "decision"), ("/api/session-setting", "session_setting")):
            for origin, result in ((ORIGIN, "unauthorized"), ("http://unrelated.test", "origin_refused")):
                with self.subTest(path=path, result=result):
                    self.log.seek(0)
                    self.log.truncate()
                    self.call("POST", path, origin=origin)
                    record = json.loads(self.log.getvalue())
                    self.assertEqual((record["action"], record["result"]), (action, result))

    def test_session_setting(self):
        from unittest.mock import Mock, patch
        from parlor_room.routes import PERMISSIONS, permitted
        from parlor_room.sessions_api import viewer_snapshot

        path = "/api/session-setting"
        body = {"session": "demo", "field": "model", "offer": "a" * 32, "choice": "b", "confirmed": False}
        self.assertFalse(permitted("viewer", PERMISSIONS["POST", path]))
        self.assertNotIn("setting_offers", json.loads(viewer_snapshot(b'{"setting_offers":{"model":{}}}')))
        change = Mock(return_value="sent")
        with patch.object(self.adapter, "supports_settings", True, create=True), \
                patch.object(self.adapter, "change_setting", change, create=True):
            for bad in ({**body, "confirmed": 1}, {**body, "extra": True}, {**body, "choice": []},
                        {**body, "field": "effort"}, {k: v for k, v in body.items() if k != "offer"}):
                self.assertEqual(self.call("POST", path, bad, cookie=self.cookie)[0], 409)
            self.assertEqual(self.call("POST", path, {**body, "session": "missing"}, cookie=self.cookie)[0], 404)
            change.assert_not_called()
            self.assertEqual(self.call("POST", path, body, cookie=self.cookie), (200, {"ok": True, "result": "sent"}))
            change.assert_called_once_with("model", body["offer"], "b", unittest.mock.ANY, False)
            change.reset_mock()
            for confirmed in (False, True):
                self.call("POST", path, {**body, "field": "permission_mode", "confirmed": confirmed}, cookie=self.cookie)
                change.assert_called_with("permission_mode", body["offer"], "b", unittest.mock.ANY, confirmed)
            change.reset_mock()
            self.assertEqual(self.call("POST", path, body, cookie=self.cookie)[0], 200)
            session = self.settings.sessions["demo"]
            with patch.object(session, "away_status", return_value="Away"):
                self.assertEqual(self.call("POST", path, body, cookie=self.cookie)[0], 409)
            change.assert_called_once()
            offers = json.dumps({"events": [], "setting_offers": {"model": {}}}).encode()
            with patch.object(session, "cached", offers), patch.object(session, "shown", offers):
                self.assertNotIn("setting_offers", json.loads(session.slow_snapshot()))
                self.assertNotIn("setting_offers", session.stay({}, "Away"))

    def test_the_record_of_a_setting_names_the_permissions(self):
        from unittest.mock import Mock, patch

        body = {"session": "demo", "field": "permission_mode", "offer": "a" * 32, "choice": ":workspace", "confirmed": True}
        for word, extra, named in (("sent", {}, ":workspace"), ("uncertain", {}, ":workspace"), ("sent", {"choice": "own"}, "own"),
                                   # Codex listed neither of these, so the value is only text of the request.
                                   ("refused", {}, None), ("gone", {}, None),
                                   ("sent", {"field": "model", "choice": "b"}, None)):
            with self.subTest(word=word, extra=extra), patch.object(self.adapter, "supports_settings", True, create=True), \
                    patch.object(self.adapter, "change_setting", Mock(return_value=word), create=True):
                self.log.seek(0)
                self.log.truncate()
                self.call("POST", "/api/session-setting", {**body, **extra}, cookie=self.cookie)
                record = json.loads(self.log.getvalue())
                self.assertEqual((record["action"], record.get("code"), record.get("permissions")),
                                 ("session_setting", word, named))

    def test_each_entry_of_the_list_has_a_kind(self):
        row = {"id": "demo", "label": "Demo", "provider": "fake", "send": True, "approvals": True,
               "multiline": True, "kind": "session"}
        status, answer = self.call("GET", "/api/sessions", cookie=self.cookie)
        self.assertEqual((status, answer),
                         (200, {"sessions": [row], "site": self.settings.site.description()}))
        status, answer = self.call("GET", "/api/sessions?summary=1", cookie=self.cookie)
        summary = {"status": "Connected", "working": False, "pending": 0, "lastActivity": None, "lastReply": None}
        self.assertEqual((status, answer["sessions"]), (200, [{**row, "summary": summary}]))

    def test_the_v01_answers_are_unchanged(self):
        unknown_route = (404, {"error": "Unknown route"})
        unknown_session = (404, {"error": "Unknown session"})
        refused = (409, {"error": "The input was invalid, disabled, or no longer current"})
        done = (200, {"ok": True})
        draft = {"session": "demo", "text": "Hello", "generation": GENERATION}
        stop = {"session": "demo", "action": "stop", "token": "b" * 32, "generation": GENERATION}
        decision = {"session": "demo", "id": "one", "decision": "accept"}
        history = f"/api/history?session=demo&generation={GENERATION}&before=row"
        cases = [
            ("GET", "/api/none", None, unknown_route),
            ("GET", "/api/send", None, unknown_route),
            ("GET", "/api/enroll", None, unknown_route),
            ("POST", "/api/none", None, unknown_route),
            ("POST", "/api/sessions", None, unknown_route),
            ("GET", "/api/events?session=none", None, unknown_session),
            ("GET", "/api/history?session=none", None, unknown_session),
            ("GET", "/api/history?session=demo", None, (409, {"error": "Refresh the conversation"})),
            ("GET", history, None, (200, PAGE)),
            ("POST", "/api/send", draft, done),
            ("POST", "/api/send", {**draft, "generation": "short"}, refused),
            ("POST", "/api/send", {**draft, "session": "none"}, unknown_session),
            ("POST", "/api/send", {**draft, "session": ["demo"]}, unknown_session),
            ("POST", "/api/send", ["demo"], refused),
            ("POST", "/api/control", stop, done),
            ("POST", "/api/control", {**stop, "action": "run"}, refused),
            ("POST", "/api/control", {**stop, "token": None}, refused),
            ("POST", "/api/decision", decision, done),
            ("POST", "/api/decision", {**decision, "decision": "maybe"}, refused),
            ("POST", "/api/decision", {**decision, "id": "x" * 257}, refused),
        ]
        for method, path, data, expected in cases:
            with self.subTest(method=method, path=path, data=data):
                self.assertEqual(self.call(method, path, data, cookie=self.cookie), expected)
        self.assertEqual(self.adapter.calls, [("earlier_page", "row"), ("send", "Hello", GENERATION),
                                              ("control", "stop", "b" * 32, GENERATION),
                                              ("decide", "one", "accept")])
        # An unknown route answers the same without a cookie.
        self.assertEqual(self.call("GET", "/api/none"), unknown_route)
        self.assertEqual(self.call("POST", "/api/none"), unknown_route)

    def test_a_provider_failure_is_unconfirmed(self):
        with patch.object(self.adapter, "send", side_effect=OSError("invented")):
            self.assertEqual(self.call("POST", "/api/send", cookie=self.cookie,
                                       data={"session": "demo", "text": "Hello", "generation": GENERATION}),
                             (503, {"error": "Provider unavailable or delivery unconfirmed"}))

    def test_a_page_read_while_the_device_is_revoked_is_not_sent(self):
        def revoke(generation, before):
            self.access.rotate()
            return PAGE

        with patch.object(self.adapter, "earlier_page", side_effect=revoke):
            self.assertEqual(self.call("GET", "/api/history?session=demo", cookie=self.cookie),
                             (401, {"error": "Open a one-time Parlor Room link"}))


if __name__ == "__main__":
    unittest.main()
