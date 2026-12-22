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
from parlor_room.routes import Response, Route
from parlor_room.server import Server, main
from parlor_room.sessions import Settings

ORIGIN = "http://parlor-room.test"
GENERATION = "a" * 32
PAGE = {"events": [], "earlier": None}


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
        self.assertEqual({key: route.action for key, route in routes.load_table().items()
                          if not key[1].startswith("/api/room/")}, {
            ("GET", "/api/sessions"): None, ("GET", "/api/events"): None, ("GET", "/api/history"): None,
            ("POST", "/api/send"): "send", ("POST", "/api/control"): "turn_control",
            ("POST", "/api/decision"): "decision", ("POST", "/api/settings/color"): "set_color",
            ("POST", "/api/settings/chat"): "set_chat", ("GET", "/api/usage"): None,
            ("GET", "/api/rooms"): None, ("POST", "/api/rooms"): "room_create",
            ("POST", "/api/rooms/rename"): "room_rename", ("POST", "/api/rooms/delete"): "room_delete",
            # The tap of the person at the page (design first-install.md, sections 4.1 and 4.2).
            ("GET", "/api/agents"): None, ("POST", "/api/agents/allow"): "agent_allow",
            ("POST", "/api/agents/not-now"): "agent_not_now", ("POST", "/api/agents/powers"): "agent_powers",
            ("POST", "/api/agents/take-back"): "agent_take_back",
            ("GET", "/api/picture"): None, ("POST", "/api/picture"): "picture"})

    def test_the_table_is_built_from_the_room_modules_too(self):
        self.assertEqual(routes.MODULES, ("sessions_api", "approvals_api", "settings_api", "usage_api", "room.api",
                                          "room.settings_api", "room.api_images", "room.rooms_api", "onboard.allow_api",
                                          "pictures_api"))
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

    def test_every_route_is_refused_before_its_handler(self):
        handler = self.record_handlers()
        self.assertTrue(self.server.routes)
        for method, path in self.server.routes:
            with self.subTest(method=method, path=path):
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

    def test_every_write_leaves_its_action_when_it_is_refused(self):
        for path, action in (("/api/enroll", "enroll"), ("/api/send", "send"), ("/api/control", "turn_control"),
                             ("/api/decision", "decision")):
            for origin, result in ((ORIGIN, "unauthorized"), ("http://unrelated.test", "origin_refused")):
                with self.subTest(path=path, result=result):
                    self.log.seek(0)
                    self.log.truncate()
                    self.call("POST", path, origin=origin)
                    record = json.loads(self.log.getvalue())
                    self.assertEqual((record["action"], record["result"]), (action, result))

    def test_each_entry_of_the_list_has_a_kind(self):
        row = {"id": "demo", "label": "Demo", "provider": "fake", "send": True, "approvals": True,
               "multiline": True, "kind": "session"}
        status, answer = self.call("GET", "/api/sessions", cookie=self.cookie)
        self.assertEqual((status, answer),
                         (200, {"sessions": [row], "site": self.settings.site.description()}))
        status, answer = self.call("GET", "/api/sessions?summary=1", cookie=self.cookie)
        summary = {"status": "Connected", "working": False, "pending": 0, "lastActivity": None}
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
