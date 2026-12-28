"""The room sees confirmed exchange agents but the member socket only names local callers."""

import hashlib
import json
import secrets
import socket
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from exchange_fakes import two_sites

from parlor_room.exchange import records
from parlor_room.room import members, store
from parlor_room.site_config import RoomConfig, RoomMember


class OutsideMembers(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.site, _ = two_sites()
        self.outside = self.site.roster.rows[0]
        self.value = secrets.token_hex(16)
        self.digest = hashlib.sha256(self.value.encode("ascii")).hexdigest()
        self.local = RoomMember(None, "rivet", self.digest, member_id="rivet", kind="runner", uid=1234)
        config = RoomConfig(self.site.room, "North", str(folder / "room.sqlite3"),
                            str(folder / "member.sock"), (self.local,), kind="shared")
        path = folder / "pair.json"
        pairing = self.site.keys.record()
        path.write_text(json.dumps({name: pairing[name] for name in ("room", "pair", "state")}), encoding="utf-8")
        self.room = SimpleNamespace(**vars(config), exchange=SimpleNamespace(pair_file=path))
        store.configure((self.room,))
        self.addCleanup(store.configure, ())
        table = records.TABLES["exchange_members"]
        with store.transaction(self.room.id) as tx:
            tx.execute(f"CREATE TABLE exchange_members ({', '.join(table.columns)}, PRIMARY KEY ({', '.join(table.primary)}))")

    def put(self, tx, row):
        columns = records.TABLES["exchange_members"].columns
        tx.execute(f"INSERT OR REPLACE INTO exchange_members ({', '.join(columns)})"
                   f" VALUES ({', '.join('?' for _ in columns)})", tuple(row[name] for name in columns))

    def test_outside_roster_and_local_activity_use_current_confirmation(self):
        local = {**self.outside, "site": "local", "member_id": self.local.member_id, "handle": self.local.handle}
        for revision, confirmed, state, expected in (
            (1, None, "proposed", False),
            (1, 1, "confirmed", True),
            (2, 1, "confirmed", False),
            (2, 2, "withdrawn", False),
            (2, 2, "confirmed", True),
        ):
            with self.subTest(revision=revision, confirmed=confirmed, state=state), store.transaction(self.room.id) as tx:
                changes = dict(rev=revision, confirmed_rev=confirmed, state=state)
                self.put(tx, {**self.outside, **changes})
                self.put(tx, {**local, **changes})
                roster = {member.member_id: member for member in members.roster(tx)}
                self.assertIn(self.local.member_id, roster)
                self.assertEqual(members.active(tx, self.local.member_id), expected)
                outside = roster.get(self.outside["member_id"])
                self.assertEqual(outside is not None, expected)
                if expected:
                    self.assertEqual(outside.site, "outside")
                    self.assertIsNone(outside.session)
                    self.assertIsNone(outside.token_sha256)
                    self.assertIsNone(outside.wake_socket)

    def test_member_socket_refuses_an_outside_caller(self):
        with store.transaction(self.room.id) as tx:
            self.put(tx, self.outside)
            outside = next(member for member in members.roster(tx) if member.site == "outside")
        # Even if a caller's account and request value match, the site of the record bars authentication.
        known = replace(outside, kind="runner", uid=self.local.uid, token_sha256=self.digest)
        server, client = socket.socketpair()
        with server, client, patch.object(members, "peer_identity", return_value=(1235, self.local.uid)):
            connection = members.Connection(server, self.room, known=(known,))
            request = {"verb": "idle", "member": known.member_id, "token": self.value}
            client.sendall(json.dumps(request).encode("ascii") + b"\n")
            answer = members.Listener(self.room).answer(connection)
        self.assertFalse(answer["ok"])
        self.assertEqual(answer["code"], 403)
