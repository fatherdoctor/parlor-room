"""The block `sign_in`: which names a site may have, its canonical origin, and whether it is fit for a passkey."""

import os
import tempfile
import unittest
from pathlib import Path

from parlor_room.first_setup import new_config
from parlor_room.sessions import Settings
from parlor_room.site_config import passkeys_missing

REAL = {"hosts": ["parlor.example.net"], "sign_in": {"name": "parlor.example.net"}}
TLS = {"certificate": "/nonexistent/cert.pem", "private_key": "/nonexistent/key.pem"}


@unittest.skipIf(os.name == "nt", "the program in the place of openssl is a shell script")
class SignInNameTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def program(self, name, answer, status=0):
        path = self.root / name
        path.write_text(f"#!/bin/sh\necho '{answer}'\nexit {status}\n")
        path.chmod(0o700)
        return str(path)

    def site(self, changes, openssl=None):
        """The site of a new configuration with these changes; a change to None takes the key away."""
        config = {**new_config(self.root / "site.json", 8447, None), **changes}
        config = {key: value for key, value in config.items() if value is not None}
        if openssl is not None:
            config["sign_in"] = {**config["sign_in"], "openssl": openssl}
        return Settings(config).site

    def test_a_refused_block_stops_the_start(self):
        for what, changes in (
                ("no host of the site", {"sign_in": {"name": "other.localhost"}}),
                ("an IP address", {"sign_in": {"name": "127.0.0.1"}}),
                ("a short IP address", {"hosts": ["127.1:8447"], "sign_in": {"name": "127.1"}}),
                ("an IPv6 address", {"hosts": ["[::1]:8447"], "sign_in": {"name": "::1"}}),
                ("two origins", {"hosts": ["parlor.localhost:8447", "parlor.localhost:8448"]}),
                ("a bind outside loopback", {"binds": ["127.0.0.1", "10.0.0.0"], "allow_private_http_trial": True}),
                ("a client outside loopback", {"clients": ["127.0.0.1/32", "10.0.0.0/24"]}),
                ("openssl by its name", {"sign_in": {"name": "parlor.localhost", "openssl": "openssl"}}),
                ("the mode", {"sign_in": {"name": "parlor.localhost", "mode": "passkey"}}),
                ("no name", {"sign_in": {}}), ("no block", {"sign_in": []})):
            with self.subTest(what), self.assertRaises(ValueError):
                self.site(changes)

    def test_the_origin_and_what_is_missing_for_a_passkey(self):
        good = self.program("good", "OpenSSL 3.0.13 30 Jan 2024")
        first = self.program("first", "OpenSSL 1.1.1 11 Sep 2018")
        # The word of the sentence that names what is missing; None is a site that is fit.
        for what, changes, openssl, origin, missing in (
                ("a new site", {}, good, "http://parlor.localhost:8447", None),
                ("the oldest openssl", {}, first, "http://parlor.localhost:8447", None),
                ("a certificate", {**REAL, **TLS}, good, "https://parlor.example.net", None),
                ("a certificate and a port", {**REAL, **TLS, "hosts": ["parlor.example.net:8447"]}, good,
                 "https://parlor.example.net:8447", None),
                ("a real name without a certificate", REAL, good, "http://parlor.example.net", "certificate"),
                ("no openssl", {}, str(self.root / "none"), "http://parlor.localhost:8447", "openssl"),
                ("an old openssl", {}, self.program("old", "OpenSSL 1.1.0l 10 Sep 2019"),
                 "http://parlor.localhost:8447", "openssl"),
                ("an openssl that fails", {}, self.program("fails", "OpenSSL 3.0.13 30 Jan 2024", 1),
                 "http://parlor.localhost:8447", "openssl")):
            with self.subTest(what):
                site = self.site(changes, openssl)
                self.assertEqual(site.sign_in.origin, origin)
                sentence = passkeys_missing(site)
                if missing is None:
                    self.assertIsNone(sentence)
                else:
                    self.assertIn(missing, sentence)

    def test_a_configuration_from_before_reads_as_before(self):
        old = self.site({"sign_in": None, "hosts": ["127.0.0.1:8447"]})
        self.assertIsNone(old.sign_in)
        self.assertIn("certificate", passkeys_missing(old))
        self.assertEqual(old.description(), self.site({}).description(), "no browser gets the block")


if __name__ == "__main__":
    unittest.main()
