"""The carrier's own file, and what of a key stays in its state folder: nothing."""

import json
import unittest
from types import SimpleNamespace
from unittest import mock

from parlor_room.exchange import carrier
from test_exchange_carrier import Carrier, CarrierCase, Ending


class SecretTests(CarrierCase):
    def test_the_configuration_has_no_place_for_a_key(self):
        path = self.root / "carrier.json"
        good = {"carrier_socket": self.north.server.path, "state_folder": str(self.north.state)}
        path.write_text(json.dumps(good))
        self.assertEqual(good, carrier.read_config(path))
        marked = "/marked-value"
        for wrong in (*({**good, name: marked} for name in ("secret", "local_secret", "key", "token", "pair_file")),
                      {"carrier_socket": good["carrier_socket"]}, {**good, "state_folder": "state"}, [], 1):
            with self.subTest(wrong=wrong):
                path.write_text(json.dumps(wrong))
                with self.assertRaises(ValueError) as refused:
                    carrier.read_config(path)
                self.assertNotIn(marked, str(refused.exception))

    def test_run_reads_the_file_and_uses_the_carrier_it_is_given(self):
        path = self.root / "carrier.json"
        path.write_text(json.dumps({"carrier_socket": self.north.server.path,
                                    "state_folder": str(self.north.state)}))
        self.north.site.api = 2
        with mock.patch.object(carrier, "threading", SimpleNamespace(Event=lambda: Ending(1))):
            self.assertEqual("unsupported_api", carrier.run(path, Carrier))

    def test_no_key_reaches_the_state_of_the_carrier(self):
        self.say(self.north, "one")
        self.say(self.south, "two")
        for house in (self.north, self.south, self.north):
            house.once()
        kept = b"".join(path.read_bytes() for path in self.north.state.rglob("*") if path.is_file())
        self.assertIn(b"two", kept)
        for key in (self.north.site.pairing, self.north.site.keys.local):
            self.assertNotIn(key.hex().encode(), kept)
            self.assertNotIn(key, kept)
        self.assertEqual(0o600, (self.north.state / f"{self.north.site.pair}.json").stat().st_mode & 0o777)


if __name__ == "__main__":
    unittest.main()
