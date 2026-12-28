"""The wiring of the exchange room: its routes and their roles, its place in the start of a site, and its command
(docs/designs/v05-exchange-room.md, section 7, task 5).

Every site and value is invented, and the only server listens on this computer.
"""

import contextlib
import io
import json
import tempfile
import unittest
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import exchange, routes
from parlor_room.exchange import records
from parlor_room.main import main
from parlor_room.room import service
from parlor_room.server import api_table
from passkey_site import PasskeySite


DESIGNED = {(method, path) for method, path, _ in records.ROUTES}
MODULES = [import_module(f"parlor_room.exchange.{name}") for name in ("api", "api_members", "api_settings")]
# The page can neither make nor show nor take any of these.
NEVER = ("invite", "secret", "key")


def run(*argv):
    """The exit status, the output and the error output of one command."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            main([str(word) for word in argv])
            code = 0
        except SystemExit as exc:
            code = exc.code
    return code, out.getvalue(), err.getvalue()


class TableTests(unittest.TestCase):
    def test_every_route_of_the_design_is_in_the_table_with_its_role(self):
        table = api_table()
        routes.check_permissions(table)
        self.assertEqual({key for key in table if key[1].startswith("/api/exchange/")}, DESIGNED)
        self.assertEqual({(*key, routes.permission_role(routes.PERMISSIONS[key])) for key in DESIGNED},
                         set(records.ROUTES))
        for method, path in DESIGNED:
            with self.subTest(method=method, path=path):
                # A write leaves an audit record.
                self.assertEqual(table[method, path].action is not None, method == "POST")
                self.assertFalse([word for word in NEVER if word in path])


class AnswerTests(PasskeySite):
    def test_every_route_needs_a_cookie_and_the_origin_of_the_site(self):
        for module in MODULES:
            for method, path in module.ROUTES:
                with self.subTest(method=method, path=path):
                    self.assertEqual(self.call(path, method=method)[0], 401)
                    self.assertEqual(self.call(path, method=method, cookie=self.old,
                                               headers={"Origin": "http://unrelated.test"})[0], 403)
                    status, answer, _, _ = self.call(path, method=method, cookie=self.old)
                    self.assertFalse([word for word in NEVER if word in json.dumps(answer).lower()])
                    if getattr(module, "BUILT", True) is False:
                        self.assertEqual((status, answer), (503, {"error": "exchange_unavailable"}))

    def test_what_gives_asks_for_a_touch_and_the_cut_never_does(self):
        _, cookie = self.turn_on()
        for path, data, asks in (("confirm", {}, True), ("asks", {"on": True}, True), ("asks", {}, True),
                                 ("asks", {"on": False}, False), ("cut", {}, False)):
            with self.subTest(path=path, data=data):
                answer = self.call(f"/api/exchange/{path}", data, cookie=cookie)[1]
                self.assertEqual(answer.get("error") == "touch_needed", asks)


class SiteCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="exchange-wiring-")
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "config.json"
        self.path.write_text(json.dumps({
            "binds": ["127.0.0.1"], "port": 0, "hosts": ["parlor-room.test"], "clients": ["127.0.0.1/32"],
            "access_file": str(Path(folder.name) / "access.json"), "sessions": []}), encoding="utf-8")
        self.path.chmod(0o600)


class StartTests(SiteCase):
    def serve(self, start):
        """Record the order in which the room service opens and closes the exchange around the page."""
        events = []

        def part(name):
            @contextlib.contextmanager
            def opened(*_):
                events.append(name)
                yield SimpleNamespace(serve_forever=lambda: None)
                events.append(f"{name} closed")
            return opened

        real_service = service.running

        @contextlib.contextmanager
        def rooms(settings):
            events.append("room")
            with real_service(settings):
                yield
            events.append("room closed")

        with (patch("parlor_room.exchange.start", side_effect=start or part("exchange")),
              patch("parlor_room.room.WINDOWS", False),
              patch("parlor_room.room.service.running", rooms),
              patch("parlor_room.main.Server", side_effect=part("page"))):
            return events, run("serve", self.path)

    def test_the_room_hosts_the_exchange_for_the_lifetime_of_the_page(self):
        events, (code, _, _) = self.serve(None)
        self.assertEqual((code, events), (0, ["room", "exchange", "page", "page closed", "exchange closed",
                                              "room closed"]))

    def test_an_exchange_that_does_not_start_stops_the_site(self):
        for problem in (ValueError("an invented reason"), OSError("an invented reason")):
            with self.subTest(problem=type(problem).__name__):
                events, (code, _, err) = self.serve(problem)
                self.assertEqual((code, events), (1, ["room"]))
                self.assertIn("an invented reason", err)


class CommandTests(SiteCase):
    def test_each_action_reaches_the_module_of_the_commands(self):
        calls = []

        def acts(args, settings):
            calls.append((args, settings))
            return 3

        with patch("parlor_room.exchange.module", return_value=SimpleNamespace(run=acts)) as module:
            for action, more in (("invite", ()), ("accept", ()), ("rekey", ()), ("rekey", ("--distrust",)),
                                 ("cut", ()), ("setup-check", ())):
                with self.subTest(action=action, more=more):
                    self.assertEqual(run("exchange", action, self.path, "exchange", *more)[0], 3)
                    args, settings = calls.pop()
                    self.assertEqual((args.exchange_action, args.config, args.room), (action, self.path, "exchange"))
                    self.assertEqual(getattr(args, "distrust", False), bool(more))
                    self.assertEqual(settings.access.path, self.path.with_name("access.json"))
            # The account of the carrier reads its own file and never the configuration of the site.
            with patch("parlor_room.main.read_served_config", side_effect=AssertionError("read")):
                self.assertEqual(run("exchange", "carrier", "carrier.json")[0], 3)
            args, settings = calls.pop()
            self.assertEqual((args.exchange_action, args.file, settings), ("carrier", Path("carrier.json"), None))
            module.assert_called_with("cli")

    def test_an_invitation_as_an_argument_is_refused_and_not_repeated(self):
        value = records.INVITATION_PREFIX + "x" * 40
        for name, words in (("one argument too many", ("accept", self.path, "exchange", value)),
                            ("in place of the action", (value,)),
                            ("as an option", ("rekey", self.path, "exchange", f"--{value}"))):
            with self.subTest(name):
                code, out, err = run("exchange", *words)
                self.assertEqual(code, 2)
                self.assertNotIn(value, out + err)

    def test_the_command_says_when_it_is_not_built(self):
        with patch("parlor_room.exchange.module", side_effect=exchange.NotBuilt("cli")):
            code, _, err = run("exchange", "cut", self.path, "exchange")
        self.assertEqual(code, 1)
        self.assertIn("not built", err)


if __name__ == "__main__":
    unittest.main()
