"""The enrollment codes, the tombstones and the grant drift of the private host store, moved out of
`test_remote_hosts.py` so that each part stays under 600 working lines: the codes of one chat and their expiry,
what a removed host or a removed chat leaves behind, and the drift a changed grant makes.

The helpers, the module constants and the base case stay in `test_remote_hosts.py` and are imported from there,
and nothing is imported back into that file, so no test runs twice; the base case holds no test of its own.
Every value here is invented, every secret is captured and never printed, and every file lives in the temporary
private folder the base case makes.
"""

import json
import threading
import unittest

from parlor_room.remote import hosts as module
from parlor_room.remote import interfaces
from parlor_room.remote.hosts import Conflict, Hosts
from test_remote_hosts import (GRANT, HOST, HOST2, HOST3, KEY1, KEY2, NOW, Base, body)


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


if __name__ == "__main__":
    unittest.main()
