"""The private host store: its files and modes, its strict record, its codes, keys, bindings, tombstones and
grant drift. One table per promise, with the like cases together.

Every value here is invented. The secrets are captured by the tests and never printed: each promise that
handles one asserts that it stays out of the errors, the repr and the description. Every file lives in a
temporary private folder, and no test reaches a real host.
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
        good_host = {HOST: self.host_row()}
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


class CodeTests(Base):
    """The enrollment codes: 32 random bytes as 64 hex digits, ten minutes, one per chat, one use, and the
    digest-only storage."""

    def test_issue_and_redeem(self):
        code = self.store.issue_code(HOST, "claude")
        self.assertRegex(code, r"^[0-9a-f]{64}$")
        self.assertNotIn(code, self.raw().decode())  # the code itself is never stored
        self.assertIn(module.digest(code), self.raw().decode())
        binding = self.enroll(self.store, code)
        self.assertIsInstance(binding, interfaces.Binding)
        self.assertEqual((binding.host, binding.revision, binding.provider, binding.label),
                         (HOST, 1, "claude", "Bench"))
        self.assertEqual(binding.enrolled, int(NOW))
        self.assertRegex(binding.id, r"^[0-9a-f]{16}$")
        self.assertIsNotNone(self.store.authenticate(HOST, KEY1))
        self.assertEqual(self.store.binding(binding.id), binding)

    def test_the_chat_and_the_label_can_be_named_at_issue(self):
        code = self.store.issue_code(HOST, "codex", chat="chat-9", label="Night")
        binding = self.enroll(self.store, code, provider="codex")  # the body names the code's provider
        self.assertEqual(binding.id, "chat-9")
        self.assertEqual(binding.provider, "codex")
        # One valid code per chat: a second one for the same chat is refused while the first lives.
        with self.assertRaises(Conflict):
            self.store.issue_code(HOST, "codex", chat="chat-9")
        # A chat ID shape and a provider of the grant are checked at issue.
        for bad in (("claude", "chat 9"), ("claude", ""), ("bash", "chat-1"), ("nope", "chat-1")):
            with self.subTest(bad=bad), self.assertRaises(Conflict):
                self.store.issue_code(HOST, bad[0], chat=bad[1])
        with self.assertRaises(Conflict):
            self.store.issue_code("x000000000001", "claude")
        with self.assertRaises(Conflict):
            self.store.issue_code(HOST2, "claude")  # no grant for that host

    def test_the_ten_minute_expiry(self):
        code = self.store.issue_code(HOST, "claude")
        self.clock[0] = NOW + 599
        self.enroll(self.store, code)  # inside the ten-minute window
        second = self.store.issue_code(HOST, "claude", chat="chat-2")  # issued at NOW + 599
        self.clock[0] = NOW + 1198
        self.enroll(self.store, second)  # inside its own window, one second before the end
        third = self.store.issue_code(HOST, "claude", chat="chat-3")  # issued at NOW + 1198
        self.clock[0] = NOW + 1798  # the expiry moment of the third code: it has expired
        with self.assertRaises(Conflict):
            self.enroll(self.store, third)

    def test_the_code_bound_counts_only_unexpired_codes(self):
        for _ in range(module.MAX_CODES):
            self.store.issue_code(HOST, "claude")
        self.clock[0] = NOW + module.protocol.ENROLL_WINDOW_SECONDS + 1  # every issued code has expired
        code = self.store.issue_code(HOST, "claude")  # the bound counts unexpired codes: this one is issued
        self.assertRegex(code, r"^[0-9a-f]{64}$")
        record = json.loads(self.raw().decode())
        self.assertEqual(len(record["codes"]), 1)  # the expired codes were pruned, the new one stands

    def test_a_keyless_initial_enrollment_refuses_without_consuming_code(self):
        code = self.store.issue_code(HOST, "claude")
        with self.assertRaises(Conflict):
            self.store.redeem(body(code, None))
        self.assertEqual(self.store.bindings(), ())
        self.enroll(self.store, code)

    def test_the_enrollment_provider_must_match_the_code(self):
        code = self.store.issue_code(HOST, "codex", chat="chat-9")
        with self.assertRaises(Conflict):
            self.store.redeem(body(code, KEY1))  # the body claims claude; the code was issued for codex
        binding = self.enroll(self.store, code, provider="codex")
        self.assertEqual(binding.provider, "codex")

    def test_one_use_and_the_replay(self):
        code = self.store.issue_code(HOST, "claude")
        first = self.enroll(self.store, code)
        again = self.store.redeem(body(code, KEY1))  # retry after losing the initial answer
        self.assertEqual(again, first)
        for name, bad in (("another key", body(code, KEY2)), ("no key", body(code, None)),
                          ("an unknown code", body("c" * 64))):
            with self.subTest(name), self.assertRaises(Conflict):
                self.store.redeem(bad)
        # The exact binding: once the chat is gone, the used code no longer answers.
        chat = first.id
        self.store.remove_chat(chat, host=HOST)
        with self.assertRaises(Conflict):
            self.enroll(self.store, code)

    def test_a_code_alone_cannot_replace_an_enrolled_key(self):
        first = self.enroll(self.store, self.store.issue_code(HOST, "claude"))
        other = self.store.issue_code(HOST, "claude", chat="chat-2")
        with self.assertRaises(Conflict):
            self.enroll(self.store, other, KEY2)  # a different key: refused, the key stands
        with self.assertRaises(Conflict):
            self.store.redeem(body(other, None))
        second = self.enroll(self.store, other)
        self.assertNotEqual(second.id, first.id)
        self.assertIsNotNone(self.store.authenticate(HOST, KEY1))
        self.assertIsNone(self.store.authenticate(HOST, KEY2))

    def test_competing_first_enrollments(self):
        # Two stores over one file redeem two codes for one new host at the same moment: the flock lets one
        # transaction finish before the next reads, so exactly one key wins and the other is refused.
        first_store, second_store = self.store, self.make((GRANT,))
        code_a = first_store.issue_code(HOST, "claude", chat="chat-a")
        code_b = second_store.issue_code(HOST, "claude", chat="chat-b")
        results = {}

        def redeem(store, name, code, key):
            try:
                results[name] = store.redeem(body(code, key))
            except Conflict as error:
                results[name] = error

        threads = [threading.Thread(target=redeem, args=(store, name, code, key))
                   for store, name, code, key in ((first_store, "a", code_a, KEY1),
                                                  (second_store, "b", code_b, KEY2))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        won_a = isinstance(results.get("a"), interfaces.Binding)
        self.assertEqual(sum(isinstance(value, interfaces.Binding) for value in results.values()), 1)
        self.assertEqual(sum(isinstance(value, Conflict) for value in results.values()), 1)
        self.assertEqual(len(self.store.bindings()), 1)
        # The losing key is refused for the host afterwards: the enrolled key stands.
        losing = KEY2 if won_a else KEY1
        code_c = self.store.issue_code(HOST, "claude", chat="chat-c")
        with self.assertRaises(Conflict):
            self.enroll(self.store, code_c, losing)

    def test_the_chat_limits(self):
        small = interfaces.Grant(HOST, "Bench", ("claude",), 2)
        store = self.make((small,))
        for name in ("chat-1", "chat-2"):
            self.enroll(store, store.issue_code(HOST, "claude", chat=name))
        with self.assertRaises(Conflict):
            self.enroll(store, store.issue_code(HOST, "claude", chat="chat-3"))
        # The site holds at most 32 chats: two full grants of sixteen leave no room for a third host. The
        # site bound is its own file: the small part above left two chats of HOST in the first one.
        wide = (interfaces.Grant(HOST, "A", ("claude",), 16), interfaces.Grant(HOST2, "B", ("claude",), 16),
                interfaces.Grant(HOST3, "C", ("claude",), 16))
        full = Hosts(str(self.folder / "wide.json"), wide, now=lambda: self.clock[0])
        for host in (HOST, HOST2):
            for number in range(16):
                self.enroll(full, full.issue_code(host, "claude", chat=f"{host}-chat-{number}"), host=host)
        with self.assertRaises(Conflict):
            self.enroll(full, full.issue_code(HOST3, "claude", chat="one-too-many"))

    def test_no_secret_ever_leaves_the_store(self):
        code = self.store.issue_code(HOST, "claude")
        self.enroll(self.store, code)  # the host holds KEY1 now
        second = self.store.issue_code(HOST, "claude", chat="chat-2")
        errors = []
        try:
            self.enroll(self.store, second, KEY2)  # a different key: refused, and the refusal says nothing
        except Conflict as error:
            errors.append(str(error))
        try:
            self.store.redeem(body("d" * 64, KEY2))  # an unknown code: refused the same way
        except Conflict as error:
            errors.append(str(error))
        self.assertEqual(len(errors), 2)
        shown = repr(self.store) + "".join(errors) + json.dumps(self.store.describe())
        for secret in (code, KEY1, KEY2, module.digest(code), module.digest(KEY1)):
            self.assertNotIn(secret, shown)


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


class TombstoneTests(Base):
    """A removed ID stays a tombstone: the old codes, keys and chats are gone, and nothing comes back."""

    def enrolled(self, chat="chat-1"):
        code = self.store.issue_code(HOST, "claude", chat=chat)
        self.enroll(self.store, code)
        return code

    def test_remove_host(self):
        code = self.enrolled()
        revision = self.store.revision(HOST)
        self.assertEqual(revision, 1)
        self.store.remove_host(HOST, revision=revision)
        self.assertEqual(self.store.bindings(), ())
        self.assertIsNone(self.store.binding("chat-1"))
        self.assertIsNone(self.store.authenticate(HOST, KEY1))
        self.assertIsNone(self.store.grant(HOST))  # the tombstone hides the configured grant
        with self.assertRaises(Conflict):
            self.store.issue_code(HOST, "claude")
        with self.assertRaises(Conflict):
            self.enroll(self.store, code)  # the code died with the host
        shown = self.store.describe()
        self.assertEqual(shown["removed_hosts"], [HOST])
        self.assertEqual(shown["removed_chats"], ["chat-1"])
        # A new store over the same grants sees the tombstone: the removed binding never comes back.
        fresh = self.make((GRANT,))
        self.assertEqual(fresh.bindings(), ())
        self.assertIsNone(fresh.grant(HOST))
        with self.assertRaises(Conflict):
            fresh.issue_code(HOST, "claude")
        # A removal without a record, or with a moved revision, is a conflict; a second removal is not.
        with self.assertRaises(Conflict):
            fresh.remove_host(HOST2)
        with self.assertRaises(Conflict):
            fresh.remove_host(HOST, revision=2)
        fresh.remove_host(HOST)

    def test_remove_chat(self):
        code = self.enrolled()
        self.store.remove_chat("chat-1", host=HOST, revision=1)
        self.assertEqual(self.store.bindings(), ())
        self.assertIsNone(self.store.binding("chat-1"))
        self.assertIsNotNone(self.store.authenticate(HOST, KEY1))  # the host and its key stand
        with self.assertRaises(Conflict):
            self.store.issue_code(HOST, "claude", chat="chat-1")  # the ID stays removed
        with self.assertRaises(Conflict):
            self.enroll(self.store, code)
        self.store.remove_chat("chat-1")  # a second removal is not a conflict
        # The checks of the remover: another host, or a moved revision, refuses the removal.
        code2 = self.store.issue_code(HOST, "claude", chat="chat-2")
        self.enroll(self.store, code2)
        with self.assertRaises(Conflict):
            self.store.remove_chat("chat-2", host=HOST2)
        with self.assertRaises(Conflict):
            self.store.remove_chat("chat-2", revision=2)
        self.store.remove_chat("chat-2")

    def test_removal_at_the_file_bound_keeps_all_previously_removed_ids(self):
        for kind, remove, fits in (
            ("a host", lambda store: store.remove_host(HOST, revision=1), True),
            ("a chat", lambda store: store.remove_chat("chat-1", host=HOST, revision=1), True),
            ("a host without a record", lambda store: store.remove_host(HOST2, revision=1), False),
        ):
            with self.subTest(kind):
                self.state.unlink(missing_ok=True)
                store = self.make((GRANT, interfaces.Grant(HOST2, "Lab", ("claude",), 4)))
                self.enroll(store, store.issue_code(HOST, "claude", chat="chat-1"))
                record = json.loads(self.raw())
                chats = record["tombstones"]["chats"]
                record["tombstones"]["hosts"] = [HOST3]
                compact = lambda: json.dumps(record, separators=(",", ":"), sort_keys=True).encode()
                count = (module.MAX_STATE_BYTES - len(compact())) // 12
                chats.extend(f"old-{number:05d}" for number in range(count))
                before = compact()
                self.write_raw(before)
                self.assertGreater(len(before), module.MAX_STATE_BYTES - 12)

                if fits:
                    remove(store)
                else:
                    with self.assertRaises(Conflict):
                        remove(store)
                    self.assertEqual(self.raw(), before)
                shown = store.describe()
                self.assertEqual(set(shown["removed_chats"]), set(chats) | ({"chat-1"} if fits else set()))
                self.assertEqual(set(shown["removed_hosts"]), {HOST3, HOST} if kind == "a host" else {HOST3})
                self.assertEqual(store.authenticate(HOST, KEY1) is None, kind == "a host")
                self.assertEqual(store.binding("chat-1") is None, fits)

    def test_previously_removed_ids_stay_reserved_as_new_removals_arrive(self):
        self.enrolled()
        self.store.remove_host(HOST)
        made = [f"h{number:012x}" for number in range(100, 170)]
        for host in made:
            self.store.save_grant(interfaces.Grant(host, "Lab", ("claude",), 4))
            if host == made[0]:
                used = self.store.issue_code(host, "claude", chat="chat-old")
                self.enroll(self.store, used, KEY2, host=host)
            self.store.remove_host(host)
        reopened = self.make(()).check()
        shown = reopened.describe()
        self.assertEqual(shown["removed_hosts"], sorted([HOST, *made]))
        self.assertIn("chat-old", shown["removed_chats"])
        for host in (HOST, made[0], made[-1]):
            with self.subTest(host=host), self.assertRaises(Conflict):
                reopened.save_grant(interfaces.Grant(host, "Lab", ("claude",), 4))
        self.assertIsNone(reopened.authenticate(made[0], KEY2))
        self.assertEqual(reopened.bindings(), ())
        with self.assertRaises(Conflict):
            self.enroll(reopened, used, KEY2, host=made[0])


class DriftTests(Base):
    """Grant drift: a changed grant moves the host to a new revision and drops the bindings outside it; a
    dropped grant fails closed and never makes a binding visible again."""

    def enrolled_three(self, store):
        pairs = (("chat-1", "claude"), ("chat-2", "codex"), ("chat-3", "claude"))
        codes = [store.issue_code(HOST, provider, chat=name) for name, provider in pairs]
        for (name, provider), code in zip(pairs, codes):
            self.enroll(store, code, provider=provider)  # each body names its code's provider
        self.clock[0] += 1
        return codes

    def test_a_changed_provider_moves_the_revision_and_drops(self):
        self.enrolled_three(self.store)
        narrowed = interfaces.Grant(HOST, "Bench", ("codex",), 4)
        moved = self.make((narrowed,))
        moved.check()
        self.assertEqual(moved.revision(HOST), 2)
        shown = [binding.id for binding in moved.bindings()]
        self.assertEqual(shown, ["chat-2"])  # the claude bindings are outside the new grant
        self.assertIsNone(moved.binding("chat-1"))

    def test_a_shrunken_max_chats_drops_the_oldest(self):
        self.enrolled_three(self.store)
        self.clock[0] += 1
        self.enroll(self.store, self.store.issue_code(HOST, "claude", chat="chat-4"))
        shrunken = interfaces.Grant(HOST, "Bench", ("claude", "codex"), 2)
        moved = self.make((shrunken,))
        moved.check()
        self.assertEqual(moved.revision(HOST), 2)
        self.assertEqual(sorted(binding.id for binding in moved.bindings()), ["chat-3", "chat-4"])

    def test_a_changed_label_alone_moves_the_revision(self):
        self.enrolled_three(self.store)
        renamed = interfaces.Grant(HOST, "Workbench", ("claude", "codex"), 4)
        moved = self.make((renamed,))
        moved.check()
        self.assertEqual(moved.revision(HOST), 2)
        self.assertEqual(len(moved.bindings()), 3)

    def test_a_dropped_grant_fails_closed(self):
        self.enrolled_three(self.store)
        before = self.raw()
        hidden = self.make(())
        self.assertEqual(hidden.bindings(), ())
        self.assertIsNone(hidden.binding("chat-1"))
        self.assertIsNone(hidden.authenticate(HOST, KEY1))
        self.assertIsNone(hidden.grant(HOST))
        # Reads refuse the absent grant. A validated startup commits its retirement.
        self.assertEqual(self.raw(), before)
        hidden.check()
        back = self.make((GRANT,))
        self.assertEqual(back.bindings(), ())
        self.assertIsNone(back.authenticate(HOST, KEY1))

    def test_a_removed_binding_never_comes_back_with_the_grant(self):
        self.enrolled_three(self.store)
        self.store.remove_host(HOST)
        back = self.make((GRANT,))
        self.assertEqual(back.bindings(), ())
        self.assertIsNone(back.grant(HOST))
        self.assertEqual(back.describe()["removed_hosts"], [HOST])

    def test_describe_hides_a_dropped_grant_host_like_every_read(self):
        self.enrolled_three(self.store)
        shown = self.make(()).describe()
        self.assertEqual(shown["hosts"], [])  # the dropped grant hides the host on every surface
        self.assertEqual(shown["codes"], [])  # and its codes, which it could never redeem again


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
