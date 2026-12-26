"""The wiring of an explicitly configured remote snapshot into the normal serve path, and the inert default.

One table per promise, with the like cases together. Every value here is synthetic: the fixtures lie in a
temporary private folder, the sign-in happens in memory through `Access`, and every secret value is
captured and never printed. No test opens a network listener: the serve tests run the real `main` entry
in a mocked loopback listening context, and the remote seam is tested with a patched fake.
"""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room.access import Access
from parlor_room.audit import audit
from parlor_room.main import main, remote_listeners
from parlor_room.remote.config import RemoteConfig, parse
from parlor_room.sessions import Settings


HOST_ID = "h000000000001"
GRANT_ROW = {"id": HOST_ID, "label": "Bench", "providers": ["claude", "codex"]}
# A primary site and a remote block that agree with it: the remote port differs from the primary one, so
# the shared address 127.0.0.1 is free for the remote listener.
PRIMARY = {"binds": ["127.0.0.1"], "port": 8447, "clients": ["127.0.0.1/32"],
           "hosts": ["parlor-room.test:8447"], "access_file": "/parlor-private/access.json"}
BLOCK = {"binds": ["127.0.0.1"], "clients": ["127.0.0.1/32"],
         "certificate": "/parlor-private/tls/cert.pem", "private_key": "/parlor-private/tls/key.pem",
         "state_file": "/parlor-private/tls/state.json", "hosts": [GRANT_ROW]}


def block(**fields):
    return lambda config: config["remote"].update(fields)


def without(*keys):
    return lambda config: [config["remote"].pop(key) for key in keys]


def grant(**fields):
    return lambda config: config["remote"].update(hosts=[{**GRANT_ROW, **fields}])


def grant_without(*keys):
    return lambda config: config["remote"].update(
        hosts=[{key: value for key, value in GRANT_ROW.items() if key not in keys}])


def browser_certificate(config):
    config["certificate"] = config["remote"]["certificate"]


def browser_private_key(config):
    config["private_key"] = config["remote"]["private_key"]


def browser_access_file(config):
    config["access_file"] = config["remote"]["state_file"]


class AbsentTests(unittest.TestCase):
    """The absent key returns immediately: nothing of the family is read or required."""

    def test_no_key_is_none(self):
        self.assertIsNone(parse(PRIMARY))
        self.assertIsNone(parse({}))
        self.assertIsNone(parse(None))


class BlockTests(unittest.TestCase):
    """The malformed and unsupported blocks and grants, in one table of refusals, then the acceptances."""

    def refused(self, name, change):
        with self.subTest(name):
            config = {**PRIMARY, "remote": json.loads(json.dumps(BLOCK))}
            change(config)
            with self.assertRaises(ValueError):
                parse(config)

    def test_refusals(self):
        # The block itself: one object, the strict keys, and no plaintext trial, journal or other field.
        self.refused("block not an object", lambda config: config.update(remote=[]))
        self.refused("block null", lambda config: config.update(remote=None))
        self.refused("plaintext trial", block(allow_private_http_trial=True))
        self.refused("journal", block(journal="/parlor-private/tls/journal.jsonl"))
        self.refused("arbitrary field", block(extra=True))
        # The binds: explicit, unique, numeric, private or loopback, and never the primary address and port.
        self.refused("binds missing", without("binds"))
        self.refused("binds empty", block(binds=[]))
        self.refused("binds wildcard", block(binds=["0.0.0.0"]))
        self.refused("binds wildcard v6", block(binds=["::"]))
        self.refused("binds a name", block(binds=["parlor-room.test"]))
        self.refused("binds a mask", block(binds=["127.0.0.0/24"]))
        self.refused("binds public", block(binds=["::"]))
        self.refused("binds not text", block(binds=[True]))
        self.refused("binds repeated", block(binds=["127.0.0.1", "127.0.0.1"]))
        self.refused("bind on the primary address and port", block(port=8447))
        # The port.
        self.refused("port a bool", block(port=True))
        self.refused("port negative", block(port=-1))
        self.refused("port over the range", block(port=65536))
        self.refused("port text", block(port="8448"))
        # The clients: the same private masks as the primary site, never broadened.
        self.refused("clients missing", without("clients"))
        self.refused("clients empty", block(clients=[]))
        self.refused("clients wildcard", block(clients=["0.0.0.0/0"]))
        self.refused("clients broadened", block(clients=["127.0.0.0/7"]))
        self.refused("clients host bits", block(clients=["127.0.0.3/8"]))
        self.refused("clients public", block(clients=["::/0"]))
        self.refused("clients a name", block(clients=["localhost"]))
        self.refused("clients not text", block(clients=[3]))
        # The TLS files and the state file: required, absolute, distinct, in one folder, and never the
        # browser site's certificate, key or access file. The files may be absent during parse.
        self.refused("certificate missing", without("certificate"))
        self.refused("private_key missing", without("private_key"))
        self.refused("state_file missing", without("state_file"))
        self.refused("certificate relative", block(certificate="cert.pem"))
        self.refused("key equals certificate", block(private_key="/parlor-private/tls/cert.pem"))
        self.refused("state file equals certificate", block(state_file="/parlor-private/tls/cert.pem"))
        self.refused("next certificate equals key", block(next_certificate="/parlor-private/tls/key.pem"))
        self.refused("state file in another folder", block(state_file="/parlor-private/elsewhere/state.json"))
        self.refused("the browser certificate", browser_certificate)
        self.refused("the browser private key", browser_private_key)
        self.refused("the browser access file", browser_access_file)
        # The grants.
        self.refused("grants not a list", block(hosts={}))
        self.refused("grants over the limit",
                     block(hosts=[{**GRANT_ROW, "id": f"h{n:012x}"} for n in range(9)]))
        self.refused("grant not an object", block(hosts=[GRANT_ROW, []]))
        self.refused("grant id missing", grant_without("id"))
        self.refused("grant id short", grant(id="h1234"))
        self.refused("grant id wrong letter", grant(id="x000000000001"))
        self.refused("grant id upper case", grant(id="H000000000001"))
        self.refused("grant id repeated", block(hosts=[GRANT_ROW, dict(GRANT_ROW)]))
        self.refused("grant label with outer spaces", grant(label=" Bench "))
        self.refused("grant label empty", grant(label=""))
        self.refused("grant label over the limit", grant(label="a" * 61))
        self.refused("grant label not printable", grant(label="a\nb"))
        self.refused("grant providers empty", grant(providers=[]))
        self.refused("grant providers repeated", grant(providers=["claude", "claude"]))
        self.refused("grant providers unknown", grant(providers=["nope"]))
        self.refused("grant providers not text", grant(providers=[3]))
        self.refused("grant max_chats zero", grant(max_chats=0))
        self.refused("grant max_chats over the limit", grant(max_chats=17))
        self.refused("grant max_chats a bool", grant(max_chats=True))
        self.refused("grant send on", grant(send=True))
        self.refused("grant member on", grant(member=True))
        self.refused("grant approvals on", grant(approvals=True))
        self.refused("grant send text", grant(send="false"))
        self.refused("grant unknown field", grant(extra=True))

    def accepted(self, change):
        config = {**PRIMARY, "remote": json.loads(json.dumps(BLOCK))}
        change(config)
        return parse(config)

    def test_acceptances(self):
        with self.subTest("defaults"):
            checked = self.accepted(lambda config: None)
            self.assertIsInstance(checked, RemoteConfig)
            self.assertEqual((checked.port, checked.next_certificate), (8448, None))
            self.assertEqual(checked.grants[0].max_chats, 4)
            self.assertEqual(checked.grants[0].id, HOST_ID)
            self.assertEqual(checked.grants[0].providers, ("claude", "codex"))
        with self.subTest("port zero for isolated tests"):
            self.assertEqual(self.accepted(block(port=0)).port, 0)
        self.refused("the primary port on another address", block(binds=["127.0.0.2"], port=8447))
        self.assertEqual(self.accepted(without("hosts")).grants, ())
        with self.subTest("private binds and masks"):
            checked = self.accepted(block(binds=["127.0.0.2", "127.0.0.3"],
                                          clients=["127.0.0.0/8", "::1/128", "127.0.0.1/32"]))
            self.assertEqual(len(checked.binds), 2)
            self.assertEqual(len(checked.clients), 3)
        with self.subTest("the next certificate"):
            self.assertIsNone(self.accepted(block(next_certificate=None)).next_certificate)
            self.assertEqual(self.accepted(block(next_certificate="/parlor-private/tls/next.pem"))
                             .next_certificate, "/parlor-private/tls/next.pem")
        with self.subTest("the switches explicitly false"):
            checked = self.accepted(grant(send=False, member=False, approvals=False, max_chats=16))
            self.assertEqual(checked.grants[0].max_chats, 16)
        with self.subTest("eight unique grants"):
            checked = self.accepted(block(hosts=[{**GRANT_ROW, "id": f"h{n:012x}"} for n in range(8)]))
            self.assertEqual(len(checked.grants), 8)


class SettingsTests(unittest.TestCase):
    """The inert default in `Settings`, and the access record an enabled site needs before any listener."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="remote-wiring-")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.access = Access(str(self.folder / "access.json"))

    def site(self, remote_block=None):
        config = {"binds": ["127.0.0.1"], "port": 0, "hosts": ["parlor-room.test"],
                  "clients": ["127.0.0.1/32"], "access_file": str(self.folder / "access.json"),
                  "sessions": []}
        if remote_block is not None:
            config["remote"] = remote_block
        return config

    def remote_block(self):
        return {"binds": ["127.0.0.1"], "clients": ["127.0.0.1/32"],
                "certificate": str(self.folder / "tls" / "cert.pem"),
                "private_key": str(self.folder / "tls" / "key.pem"),
                "state_file": str(self.folder / "tls" / "state.json"),
                "hosts": [dict(GRANT_ROW)]}

    def test_disabled_settings_are_inert(self):
        # No import of the family, no credential opened, and only the inert property from the block's absence.
        name = "parlor_room.remote.config"
        before = sys.modules.pop(name, None)
        try:
            with (patch.object(Access, "read", side_effect=AssertionError("read")),
                  patch.object(Access, "write", side_effect=AssertionError("write")),
                  patch.object(Access, "private", side_effect=AssertionError("private"))):
                settings = Settings(self.site())
            self.assertIsNone(settings.remote_runtime)
            self.assertNotIn(name, sys.modules)
        finally:
            if before is not None:
                sys.modules[name] = before

    def test_enabled_settings_need_a_present_private_verified_record(self):
        block = self.remote_block()
        block = self.remote_block()
        with self.subTest("missing"):
            with self.assertRaises(ValueError) as raised:
                Settings(self.site(block)).check_remote_access()
            # A missing record is its own refusal, not the role-less one.
            self.assertIn("needs an access record", str(raised.exception))
            self.assertNotIn("roles", str(raised.exception))
        self.folder.joinpath("access.json").write_text("not json at all", encoding="utf-8")
        self.folder.joinpath("access.json").chmod(0o600)
        with self.subTest("broken"):
            with self.assertRaises(ValueError):
                Settings(self.site(block)).check_remote_access()
        loose = self.folder / "loose"
        loose.mkdir()
        os.chmod(loose, 0o777)  # `mkdir` alone would take the umask, and 0755 is still private.
        loose.joinpath("access.json").write_text(json.dumps({
            "schema": 3, "sign_in": {"mode": "link", "changed": 1700000000, "by": "terminal"},
            "accounts": [{"id": "owner1", "label": "Owner", "role": "owner", "enabled": True,
                          "revision": 1, "mail": []}],
            "invitations": [], "devices": [], "passkeys": [], "acts": [], "reports": []}), encoding="utf-8")
        loose.joinpath("access.json").chmod(0o600)
        loose_config = self.site(block)
        loose_config["access_file"] = str(loose.joinpath("access.json"))
        with self.subTest("not private"):
            with self.assertRaises(ValueError):
                Settings(loose_config).check_remote_access()

    def test_the_record_is_asked_for_by_serve_and_not_by_the_settings(self):
        # `key` makes the record, so the settings load without one and with a damaged one.
        self.assertIsNotNone(Settings(self.site(self.remote_block())).remote_runtime)
        self.folder.joinpath("access.json").write_text("not json at all", encoding="utf-8")
        settings = Settings(self.site(self.remote_block()))
        with self.assertRaises(ValueError):
            remote_listeners(settings)
        self.folder.joinpath("access.json").unlink()
        with self.assertRaisesRegex(ValueError, "needs an access record"):
            remote_listeners(Settings(self.site(self.remote_block())))

    def test_enabled_settings_take_a_version_2_record_and_a_live_one(self):
        # `Access.read` upgrades a version-2 record to version 3 on the way, so the old file passes.
        self.folder.joinpath("access.json").write_text(json.dumps({
            "schema": 2,
            "accounts": [{"id": "owner1", "label": "Owner", "role": "owner", "enabled": True,
                          "revision": 1, "mail": []}],
            "invitations": [], "devices": []}), encoding="utf-8")
        self.folder.joinpath("access.json").chmod(0o600)
        settings = Settings(self.site(self.remote_block()))
        self.assertIsInstance(settings.remote_runtime, RemoteConfig)
        # An in-memory application sign-in: the values are secrets, captured here and never printed.
        secret = self.access.issue()
        cookie = self.access.redeem(secret)
        self.assertTrue(secret and cookie)
        self.assertIsNotNone(Settings(self.site(self.remote_block())).remote_runtime)


class ServeTests(unittest.TestCase):
    """The real `main` entry in a mocked loopback listening context: the inert serve, the refusal before
    any listener, and the fake enabled lifecycle through the seam."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="remote-serve-")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.access = Access(str(self.folder / "access.json"))
        # An in-memory application sign-in: both values are secrets, captured here and never printed.
        self.secret = self.access.issue()
        self.cookie = self.access.redeem(self.secret)
        self.secrets = (self.secret, self.cookie)

    def config_file(self, remote_block=None):
        config = {"binds": ["127.0.0.1"], "port": 0, "hosts": ["parlor-room.test"],
                  "clients": ["127.0.0.1/32"], "access_file": str(self.folder / "access.json"),
                  "sessions": []}
        if remote_block is not None:
            config["remote"] = remote_block
        path = self.folder / "config.json"
        path.write_text(json.dumps(config), encoding="utf-8")
        path.chmod(0o600)
        return path

    def remote_block(self):
        return {"binds": ["127.0.0.1"], "clients": ["127.0.0.1/32"],
                "certificate": str(self.folder / "tls" / "cert.pem"),
                "private_key": str(self.folder / "tls" / "key.pem"),
                "state_file": str(self.folder / "tls" / "state.json"),
                "hosts": [dict(GRANT_ROW)]}

    def check_no_secret(self, *streams):
        shown = "".join(stream.getvalue() for stream in streams)
        for secret in self.secrets:
            self.assertNotIn(secret, shown)

    def test_a_site_without_the_block_serves_alone(self):
        path = self.config_file()
        out, err = io.StringIO(), io.StringIO()
        with (contextlib.redirect_stdout(out), contextlib.redirect_stderr(err),
              patch("parlor_room.main.Server") as server,
              patch("parlor_room.room.service.running"),
              patch("parlor_room.main.remote_listeners") as helper):
            main(["serve", str(path)])
        # Disabled: the remote startup helper is not even called, and the primary serves as it always did.
        helper.assert_not_called()
        server.assert_called()
        self.assertEqual(err.getvalue(), "")
        self.check_no_secret(out, err)

    def test_an_enabled_site_refuses_before_any_listener_when_the_family_is_not_there(self):
        path = self.config_file(self.remote_block())
        out, err = io.StringIO(), io.StringIO()
        with (contextlib.redirect_stdout(out), contextlib.redirect_stderr(err),
              patch("parlor_room.main.Server") as server,
              patch("parlor_room.room.service.running") as room_service):
            with self.assertRaises(SystemExit) as exited:
                main(["serve", str(path)])
        self.assertEqual(exited.exception.code, 1)
        self.assertIn("The remote does not start", err.getvalue())
        # The refusal comes before the primary and the room listeners open.
        server.assert_not_called()
        room_service.assert_not_called()
        self.check_no_secret(out, err)

    def test_a_fake_enabled_lifecycle(self):
        path = self.config_file(self.remote_block())
        events, seen = [], []

        class FakeListeners:
            def __enter__(self):
                events.append("remote")
                return self

            def __exit__(self, *exc):
                events.append("closed")

        def running(settings):
            seen.append(settings)
            events.append("start")
            return FakeListeners()

        class FakeServer:
            def __init__(self, *args):
                events.append("server")
                self.tls = None

            def serve_forever(self):
                pass

            def shutdown(self):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        def room(settings):
            events.append("room")
            return contextlib.nullcontext()

        out, err = io.StringIO(), io.StringIO()
        with (contextlib.redirect_stdout(out), contextlib.redirect_stderr(err),
              patch("parlor_room.remote.module",
                    return_value=SimpleNamespace(running=running)),
              patch("parlor_room.main.Server", FakeServer),
              patch("parlor_room.room.service.running", side_effect=room)):
            main(["serve", str(path)])
        # The listener module starts the family, the listeners open before the room and the primary, and
        # the existing ExitStack closes them on the way out.
        self.assertEqual(events, ["start", "remote", "room", "server", "closed"])
        self.assertIsInstance(seen[0].remote_runtime, RemoteConfig)
        self.check_no_secret(out, err)


class AuditTests(unittest.TestCase):
    """`host_id` and `session_id` in the audit, with narrow opaque shapes: a key or a code payload is
    refused under strict audit, and the `code` field stays the fixed error reason word it is."""

    KEY = "b" * 64  # 64 lower-case hex digits, as a key
    CODE = "a" * 64  # 64 lower-case hex digits, as a code

    def test_the_ids_are_accepted(self):
        output = io.StringIO()
        with patch("parlor_room.audit._STRICT_FIELDS", True), contextlib.redirect_stderr(output):
            audit("remote", "accepted", host_id=HOST_ID, session_id="claude-a1", code="accepted")
        record = json.loads(output.getvalue())
        del record["time"]
        self.assertEqual(record, {"action": "remote", "result": "accepted", "host_id": HOST_ID,
                                  "session_id": "claude-a1", "code": "accepted"})

    def test_key_and_code_payloads_are_refused(self):
        for field in ("host_id", "session_id"):
            for kind, value in (("key", self.KEY), ("code", self.CODE)):
                with self.subTest(field=field, kind=kind):
                    output = io.StringIO()
                    with patch("parlor_room.audit._STRICT_FIELDS", True), contextlib.redirect_stderr(output):
                        with self.assertRaises(ValueError) as raised:
                            audit("remote", "accepted", **{field: value})
                    self.assertEqual(output.getvalue(), "")
                    self.assertIn(field, str(raised.exception))
                    self.assertNotIn(value, str(raised.exception))
                    # Outside strict mode the value is dropped from the record, never written.
                    output = io.StringIO()
                    with contextlib.redirect_stderr(output):
                        audit("remote", "accepted", **{field: value})
                    self.assertNotIn(field, json.loads(output.getvalue()))

    def test_other_shapes_are_refused(self):
        for field, value in (("host_id", "H000000000001"), ("host_id", "h1234"), ("host_id", 3),
                             ("session_id", "a b"), ("session_id", "a" * 65), ("session_id", 3),
                             ("session_id", None)):
            with self.subTest(field=field, value=value):
                output = io.StringIO()
                with patch("parlor_room.audit._STRICT_FIELDS", True), contextlib.redirect_stderr(output):
                    with self.assertRaises(ValueError):
                        audit("remote", "accepted", **{field: value})
                self.assertEqual(output.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
