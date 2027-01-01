"""The private host store: its files and modes, its strict record, its keys, the one exclusive transaction and
the constructor. One table per promise, with the like cases together.

Every value here is invented. The secrets are captured by the tests and never printed: each promise that
handles one asserts that it stays out of the errors, the repr and the description. Every file lives in a
temporary private folder, and no test reaches a real host.

This file holds the helpers, the module constants and the base case, so that the other part imports them from
here and each file stays under 600 working lines: the enrollment codes, the tombstones and the grant drift stand
in `test_remote_hosts_more.py`. No test case is imported back into this file, so none runs twice.
"""

import json
import os
import tempfile
import threading
import unittest
from pathlib import Path

from parlor_room.remote import hosts as module
from parlor_room.remote import interfaces
from parlor_room.remote.hosts import Conflict, Hosts, Untrusted


HOST = "h000000000001"
HOST2 = "h000000000002"
HOST3 = "h000000000003"
GRANT = interfaces.Grant(HOST, "Bench", ("claude", "codex"), 4)
KEY1 = "a" * 64  # 64 lower-case hex digits, as a key: a secret, captured here and never printed
KEY2 = "b" * 64
NOW = 1_700_000_000.0
DAY = 24 * 3600
ROTATION = 30 * DAY


def body(code, key=KEY1, **fields):
    """One checked enrollment body of the protocol, with the code and the optional key."""
    checked = {"code": code, "provider": "claude", "label": "Lab", "release": "0.3.0-beta.1",
               "protocol": {"low": 1, "high": 1}}
    if key is not None:
        checked["key"] = key
    checked.update(fields)
    return checked


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="remote-hosts-")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        os.chmod(self.folder, 0o700)  # `mkdir` alone would take the umask
        self.state = self.folder / "state.json"
        self.clock = [NOW]
        self.store = self.make((GRANT,))

    def make(self, grants):
        return Hosts(str(self.state), grants, now=lambda: self.clock[0])

    def raw(self):
        return self.state.read_bytes()

    def write_raw(self, data):
        self.state.write_bytes(data)
        os.chmod(self.state, 0o600)

    def enroll(self, store, code, key=KEY1, *, host=HOST, **fields):
        auth = store.authenticate(host, key) if key is not None else None
        return store.redeem(body(code, None if auth else key, **fields), auth)


class EmptyTests(Base):
    """A missing file is the empty record, and the folder and the files must be exact and owned."""

    def test_missing_file_is_empty(self):
        self.store.check()
        self.assertFalse(self.state.exists())  # a read never creates the state file
        self.assertEqual(self.store.bindings(), ())
        self.assertIsNone(self.store.binding("chat-1"))
        self.assertIsNone(self.store.authenticate(HOST, KEY1))
        self.assertEqual(self.store.revision(HOST), None)
        shown = self.store.describe()
        self.assertEqual((shown["hosts"], shown["codes"], shown["removed_hosts"]), ([], [], []))

    def test_the_folder_must_be_an_exact_0700_directory(self):
        for mode in (0o755, 0o700 | 0o022, 0o600):
            with self.subTest(mode=oct(mode)):
                os.chmod(self.folder, mode)
                with self.assertRaises(Untrusted):
                    self.store.check()
        os.chmod(self.folder, 0o700)
        self.store.check()

    def test_the_state_file_must_be_an_exact_0600_single_link_file(self):
        code = self.store.issue_code(HOST, "claude")
        self.enroll(self.store, code)
        for mode in (0o644, 0o600 | 0o022):
            with self.subTest(mode=oct(mode)):
                os.chmod(self.state, mode)
                with self.assertRaises(Untrusted):
                    self.store.check()
                with self.assertRaises(Untrusted):
                    self.store.bindings()
        os.chmod(self.state, 0o600)
        self.store.check()
        # A hard link is a second name for the same bytes: one of the two links can change behind the store.
        link = self.folder / "elsewhere.json"
        os.link(self.state, link)
        with self.assertRaises(Untrusted):
            self.store.check()
        os.unlink(link)
        self.store.check()
        # A symlink at the state path is not the state file at all.
        os.unlink(self.state)
        os.symlink(self.folder / "nowhere", self.state)
        with self.assertRaises(Untrusted):
            self.store.check()

    def test_the_lock_file_must_be_an_exact_0600_single_link_file(self):
        self.store.check()  # the first transaction made the lock
        lock = Path(str(self.state) + ".lock")
        self.assertTrue(lock.exists())
        os.chmod(lock, 0o666)
        with self.assertRaises(Untrusted):
            self.store.check()
        os.chmod(lock, 0o600)
        self.store.check()

    def test_the_lock_name_never_overlaps_the_state(self):
        self.store.check()
        self.assertEqual(Path(str(self.state) + ".lock").name, "state.json.lock")
        self.assertNotEqual(self.store._lock_path, str(self.state))


class MalformedTests(Base):
    """A malformed file refuses the whole record and is never mutated: every bad shape below leaves the exact
    bytes it came with, and no operation writes over it."""

    def record(self, **fields):
        base = {"schema": 1, "hosts": {}, "codes": [], "tombstones": {"hosts": [], "chats": []}}
        base.update(fields)
        return base

    def host_row(self, **fields):
        base = {"revision": 1, "grant": {"label": "Bench", "providers": ["claude"], "max_chats": 4},
                "key": None, "key_made": None, "pending": None, "chats": {}}
        base.update(fields)
        return base

    def cases(self):
        self.host_row()          # the call of the row that stood here stays on its own: its value was never read
        return (
            ("not json", b"{"),
            ("empty file", b""),
            ("a repeated key", b'{"schema": 1, "schema": 1, "hosts": {}, "codes": [], "tombstones": {"hosts": [], "chats": []}}'),
            ("unknown schema", json.dumps(self.record(schema=2)).encode()),
            ("schema a bool", json.dumps(self.record(schema=True)).encode()),
            ("unknown field", json.dumps(self.record(extra=1)).encode()),
            ("hosts not an object", json.dumps(self.record(hosts=[])).encode()),
            ("host id shape", json.dumps(self.record(hosts={"H1": self.host_row()})).encode()),
            ("host row field", json.dumps(self.record(hosts={HOST: self.host_row(extra=1)})).encode()),
            ("revision a bool", json.dumps(self.record(hosts={HOST: self.host_row(revision=True)})).encode()),
            ("revision zero", json.dumps(self.record(hosts={HOST: self.host_row(revision=0)})).encode()),
            ("grant providers unknown", json.dumps(self.record(hosts={HOST: self.host_row(
                grant={"label": "Bench", "providers": ["nope"], "max_chats": 4})})).encode()),
            ("key not hex", json.dumps(self.record(hosts={HOST: self.host_row(key="A" * 64)})).encode()),
            ("key without its moment", json.dumps(self.record(hosts={HOST: self.host_row(
                key="a" * 64)})).encode()),
            ("chat provider unknown", json.dumps(self.record(hosts={HOST: self.host_row(chats={
                "chat-1": {"provider": "bash", "label": "Lab", "enrolled": 1}})})).encode()),
            ("chat label with spaces", json.dumps(self.record(hosts={HOST: self.host_row(chats={
                "chat-1": {"provider": "claude", "label": " Lab ", "enrolled": 1}})})).encode()),
            ("a chat in two hosts", json.dumps(self.record(hosts={
                HOST: self.host_row(chats={"chat-1": {"provider": "claude", "label": "L", "enrolled": 1}}),
                HOST2: self.host_row(chats={"chat-1": {"provider": "claude", "label": "L", "enrolled": 1}})}
            )).encode()),
            ("a dangling code", json.dumps(self.record(
                hosts={},
                codes=[{"digest": "a" * 64, "host": HOST, "chat": "chat-1", "provider": "claude",
                        "label": "Lab", "issued": 1, "expires": 2, "used": None}])).encode()),
            ("a code for a removed chat", json.dumps(self.record(
                hosts={HOST: self.host_row()},
                codes=[{"digest": "a" * 64, "host": HOST, "chat": "chat-1", "provider": "claude",
                        "label": "Lab", "issued": 1, "expires": 2, "used": None}],
                tombstones={"hosts": [], "chats": ["chat-1"]})).encode()),
            ("a repeated code digest", json.dumps(self.record(
                hosts={HOST: self.host_row()},
                codes=[{"digest": "a" * 64, "host": HOST, "chat": "chat-1", "provider": "claude",
                        "label": "Lab", "issued": 1, "expires": 2, "used": None},
                       {"digest": "a" * 64, "host": HOST, "chat": "chat-2", "provider": "claude",
                        "label": "Lab", "issued": 1, "expires": 2, "used": None}])).encode()),
            ("a tombstone that is bound", json.dumps(self.record(
                hosts={HOST: self.host_row(chats={"chat-1": {"provider": "claude", "label": "L",
                                                             "enrolled": 1}})},
                tombstones={"hosts": [], "chats": ["chat-1"]})).encode()),
            ("a tombstone that is a host", json.dumps(self.record(
                hosts={HOST: self.host_row()}, tombstones={"hosts": [HOST], "chats": []})).encode()),
            ("a tombstone item that is a list", json.dumps(self.record(
                hosts={}, tombstones={"hosts": [[]], "chats": []})).encode()),
            ("a repeated host tombstone", json.dumps(self.record(
                hosts={}, tombstones={"hosts": [HOST, HOST], "chats": []})).encode()),
            ("over the bound", json.dumps(self.record()).encode() + b" " * (module.MAX_STATE_BYTES + 1)),
        )

    def test_the_whole_record_is_refused_and_never_mutated(self):
        for name, data in self.cases():
            with self.subTest(name):
                self.write_raw(data)
                with self.assertRaises(Untrusted):
                    self.store.check()
                with self.assertRaises(Untrusted):
                    self.store.bindings()
                with self.assertRaises(module.HostsError):
                    self.store.issue_code(HOST, "claude")
                self.assertEqual(self.raw(), data)  # never mutated, not even by a refused write

    def test_a_good_record_passes_the_same_table(self):
        snapshot = {"label": GRANT.label, "providers": list(GRANT.providers), "max_chats": GRANT.max_chats}
        self.write_raw(json.dumps(self.record(hosts={HOST: self.host_row(grant=snapshot)})).encode())
        self.store.check()
        self.assertEqual(self.store.revision(HOST), 1)


class KeyTests(Base):
    """The keys: authentication by digest only, the thirty-day rotation, the staged key, and the promotion
    that drops the old one."""

    def enrolled(self):
        code = self.store.issue_code(HOST, "claude")
        self.enroll(self.store, code)
        auth = self.store.authenticate(HOST, KEY1)
        self.assertIsNotNone(auth)
        return auth

    def test_authenticate_is_by_key_digest_alone(self):
        self.enrolled()
        self.assertIsNone(self.store.authenticate(HOST, KEY2))
        self.assertIsNone(self.store.authenticate(HOST2, KEY1))
        self.assertIsNone(self.store.authenticate("h000000000099", KEY1))
        self.assertIsNone(self.store.authenticate(HOST, "not-a-key"))
        self.store.remove_host(HOST)
        self.assertIsNone(self.store.authenticate(HOST, KEY1))

    def test_the_key_is_due_at_thirty_days(self):
        auth = self.enrolled()
        self.clock[0] = NOW + ROTATION - 1
        self.assertFalse(self.store.rekey_due(auth))
        self.clock[0] = NOW + ROTATION
        self.assertTrue(self.store.rekey_due(auth))
        # A stale authentication is never due.
        stale = interfaces.Auth(HOST, 2, module.digest(KEY1))
        self.assertFalse(self.store.rekey_due(stale))

    def test_stage_retry_and_promotion(self):
        auth = self.enrolled()
        self.store.stage_key(auth, KEY2)
        self.store.stage_key(auth, KEY2)  # a retry of the same stage is accepted
        with self.assertRaises(Conflict):
            self.store.stage_key(auth, "c" * 64)  # a second, different stage is not
        # The old key still works until the first valid request under the new one.
        self.assertIsNotNone(self.store.authenticate(HOST, KEY1))
        promoted = self.store.authenticate(HOST, KEY2)
        self.assertIsNotNone(promoted)
        self.assertIsNone(self.store.authenticate(HOST, KEY1))  # the old key is dropped
        self.assertFalse(self.store.rekey_due(promoted))  # and the age restarted
        self.clock[0] = NOW + ROTATION
        self.assertTrue(self.store.rekey_due(promoted))
        # The staged digest was stored, never the key.
        self.assertIn(module.digest(KEY2), self.raw().decode())
        self.assertNotIn(KEY2, self.raw().decode())

    def test_stage_needs_the_current_authentication(self):
        auth = self.enrolled()
        with self.assertRaises(Conflict):
            self.store.stage_key(interfaces.Auth(HOST, 2, module.digest(KEY1)), KEY2)  # a moved revision
        with self.assertRaises(Conflict):
            self.store.stage_key(interfaces.Auth(HOST, 1, "c" * 64), KEY2)  # another key
        with self.assertRaises(Conflict):
            self.store.stage_key(None, KEY2)
        with self.assertRaises(Conflict):
            self.store.stage_key(auth, "short")
        # The code of a promoted host cannot bring the old key back.
        self.store.stage_key(auth, KEY2)
        self.store.authenticate(HOST, KEY2)
        with self.assertRaises(Conflict):
            self.enroll(self.store, self.store.issue_code(HOST, "claude", chat="chat-2"), KEY1)


class TransactionTests(Base):
    """The one exclusive flock: a transaction held by one store blocks another store over the same file, and
    the revision check answers what a listener rechecks under its own transaction."""

    def test_the_revision_answers(self):
        self.assertIsNone(self.store.revision(HOST))
        self.enroll(self.store, self.store.issue_code(HOST, "claude"))
        self.assertEqual(self.store.revision(HOST), 1)

    def test_a_held_transaction_blocks_another_store(self):
        released = threading.Event()
        started = threading.Event()

        def holder():
            with self.store.transaction():
                self.store.issue_code(HOST, "claude")  # re-entrant inside the held transaction
                started.set()
                released.wait(10)

        thread = threading.Thread(target=holder)
        thread.start()
        self.assertTrue(started.wait(10))
        other = self.make((GRANT,))
        outcome = []

        def worker():
            try:
                other.issue_code(HOST, "claude")
                outcome.append("done")
            except module.HostsError:
                outcome.append("refused")

        blocked = threading.Thread(target=worker)
        blocked.start()
        blocked.join(0.3)
        self.assertTrue(blocked.is_alive())  # the second store waits on the flock, it is not refused
        self.assertEqual(outcome, [])  # and it has not written anything yet
        released.set()
        thread.join(10)
        blocked.join(10)
        self.assertEqual(outcome, ["done"])
        # Both writes landed: the file holds both codes, each in its own atomic replace.
        self.assertEqual(len(json.loads(self.raw().decode())["codes"]), 2)

    def test_two_stores_see_each_others_writes(self):
        self.enroll(self.store, self.store.issue_code(HOST, "claude"))
        other = self.make((GRANT,))
        self.assertEqual(len(other.bindings()), 1)
        other.remove_host(HOST)
        self.assertEqual(self.store.bindings(), ())


class ConstructionTests(unittest.TestCase):
    """The constructor: the state path is absolute, and the grants are family grants."""

    def test_the_state_file_is_absolute(self):
        for bad in ("state.json", "", None, 3, "/x\x00y"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                Hosts(bad, (GRANT,))

    def test_the_grants_are_checked(self):
        for bad in (None, (interfaces.Grant("x1", "L", ("claude",)),),
                    (GRANT, GRANT),
                    (interfaces.Grant(HOST, " Bench ", ("claude",)),),
                    (interfaces.Grant(HOST, "Bench", ("nope",)),),
                    (interfaces.Grant(HOST, "Bench", (),),),
                    (interfaces.Grant(HOST, "Bench", ("claude",), 17),),
                    (interfaces.Grant(HOST, "Bench", ("claude",), True),)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                Hosts("/tmp/state.json", bad)
        # Eight grants is the family bound; a ninth is refused.
        many = tuple(interfaces.Grant(f"h{n:012x}", "L", ("claude",)) for n in range(8))
        Hosts("/tmp/state.json", many)
        with self.assertRaises(ValueError):
            Hosts("/tmp/state.json", (*many, interfaces.Grant("h000000000008", "L", ("claude",))))


if __name__ == "__main__":
    unittest.main()
