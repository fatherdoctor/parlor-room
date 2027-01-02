"""Fetch, read and push tests of `tests/test_exchange_carrier_git.py`, split to stay within the line limit."""

import json
import os
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import DEFAULT, patch

from parlor_room.exchange import records
from test_exchange_carrier_git import (
    ANY,
    BRANCHES,
    FIRST,
    LINE,
    NORTH,
    ONLY_FORWARD,
    PAIR,
    SECOND,
    SOUTH,
    URL,
    GitCase,
    Stopped,
)

if os.name != "nt":
    import fcntl
    import resource
    from parlor_room.exchange import carrier_git
    from parlor_room.exchange.carrier_git import CarrierError, GitCarrier


class FetchTests(GitCase):
    """What is on the partner's branch: a fetch is bounded before it is read, and only a finished one counts."""

    def test_what_is_no_chunk_file_is_passed_over(self):
        tip = self.branch([("100644", FIRST, LINE), ("100644", "v1/2/0000000001.jsonl", b"two"),
                     ("100644", "v1/10/0000000001.jsonl", b"ten"),
                     ("120000", "v1/1/0000000002.jsonl", b"/etc/hostname"),
                     ("160000", "v1/1/0000000003.jsonl", "1" * 40),
                     ("100755", "v1/1/0000000004.jsonl", LINE), ("100644", ".gitattributes", b"* filter=x\n"),
                     ("100644", "0000000001.jsonl", LINE), ("100644", "v2/1/0000000001.jsonl", LINE),
                     ("100644", "v1/01/0000000001.jsonl", LINE), ("100644", "v1/1/1.jsonl", LINE),
                     ("100644", "v1/1/0000000005.jsonl.lock", LINE), ("100644", "v1/1/x/0000000001.jsonl", LINE),
                     ("100644", "v1/big", b"a" * 9)])
        carrier = self.carrier()
        self.assertEqual(carrier.fetch(NORTH, ANY), {SOUTH: tip})
        self.assertEqual(carrier.files(tip), {FIRST: len(LINE), "v1/2/0000000001.jsonl": 3,
                                              "v1/10/0000000001.jsonl": 3})
        self.assertEqual(carrier.read(tip, FIRST), LINE)
        for path in ("v1/big", "../" + FIRST):
            self.says("error", "no_chunk", carrier.read, tip, path)
        self.assertFalse(carrier.has("1" * 40) or carrier.has("--help") or carrier.has(None))
        self.says("error", "no_commit", carrier.files, "--help")

    def test_a_chunk_file_at_the_read_limit_is_read_and_one_byte_more_is_not(self):
        full = b"a" * records.CHUNK_READ_MAX
        tip = self.branch([("100644", FIRST, full), ("100644", SECOND, full + b"a")])
        carrier = self.carrier()
        carrier.fetch(NORTH, ANY)
        self.assertEqual(carrier.files(tip), {FIRST: len(full), SECOND: len(full) + 1})
        self.assertEqual(carrier.read(tip, FIRST), full)
        with patch.object(carrier, "_blob", wraps=carrier._blob) as asked:
            self.says("too_large", "chunk", carrier.read, tip, SECOND)
            self.assertEqual(asked.call_args_list, [])      # its bytes were never asked for
            self.assertEqual(carrier.read(tip, FIRST), full)
            self.assertEqual(len(asked.call_args_list), 1)

    def test_a_pack_above_the_limit_ends_the_pass(self):
        # Each file alone is below the limit of one pack: only the whole pack is above it.
        self.branch([("100644", f"v1/1/{n:010}.jsonl", os.urandom(1 << 20)) for n in range(1, 35)])
        carrier = self.carrier()
        for _ in range(2):          # it fails in the same way each time, and what it leaves does not grow
            self.says("too_large", "pack", carrier.fetch, NORTH, ANY)
            self.assertEqual(carrier._here(), {})
            self.assertLess(self.used(), 2 * records.FETCH_PACK_BYTES)

    def test_too_many_files_or_branches_end_the_pass(self):
        blob = self.git("hash-object", "-w", "--stdin", data=LINE).decode().strip()
        tip = self.branch([("100644", f"v1/1/{n:010}.jsonl", blob) for n in range(1, 100_001)])
        carrier = self.carrier()
        carrier.fetch(NORTH, ANY)
        self.says("too_large", "files", carrier.files, tip)
        self.assertLess(self.used(), records.CLONE_BYTES)
        self.assertEqual(carrier_git.LIMITS["look"], records.PASS_BYTES)
        with patch.dict(carrier_git.LIMITS, look=50):
            self.says("too_large", "branches", carrier.fetch, NORTH, ANY)

    def test_the_branches_stay_within_the_size_of_the_clone(self):
        room, tip = 4 * 1024 * 1024, self.branch([("100644", FIRST, LINE)])

        def add(names):
            self.git("update-ref", "--stdin", where="remote",
                     data="".join(f"create {BRANCHES}{name} {tip}\n" for name in names).encode())
        carrier = self.carrier()
        with patch.object(records, "CLONE_BYTES", 2 * records.FETCH_PACK_BYTES + room):
            add(f"not-a-site-{n}" for n in range(1500))
            self.assertEqual(carrier.fetch(NORTH, ANY), {SOUTH: tip})
            self.assertLess(carrier._used(), 200_000)       # only a branch with the name of a site comes
            add(f"{n:016x}" for n in range(1500))
            self.says("too_large", "branches", carrier.fetch, NORTH, ANY)
            self.assertLess(carrier._used(), room)
        self.assertEqual(len(carrier.fetch(NORTH, ANY)), 1501)        # the real size has room for them
        self.assertLess(carrier._used(), 1501 * carrier_git.BRANCH_BYTES)

    def test_a_clone_above_its_size_after_the_fetch_goes_at_once(self):
        self.branch([("100644", FIRST, LINE)])
        carrier, real = self.carrier(), GitCarrier._git

        def grows(self, row, *more, **values):
            if row == "fetch":
                (self.clone / "ballast").write_bytes(b"a" * 9_000_000)
            return real(self, row, *more, **values)
        with patch.object(GitCarrier, "_git", grows), patch.object(records, "FETCH_PACK_BYTES", 1_000_000), \
                patch.object(records, "CLONE_BYTES", 8_000_000):
            self.says("too_large", "clone", carrier.fetch, NORTH, ANY)
        self.assertFalse(carrier.clone.exists())

    def test_all_steps_of_a_fetch_share_one_time_limit(self):
        self.branch([("100644", FIRST, LINE)])
        carrier, git = self.carrier(), shutil.which("git")
        self.script(self.top / "bin/git", f'case " $* " in *" ls-remote "*|*" fetch "*) sleep 3;; esac\n'
                    f'exec {git} "$@"')
        with patch.dict(os.environ, PATH=f"{self.top / 'bin'}:{os.environ['PATH']}"):
            with patch.object(records, "FETCH_SECONDS", 5):
                self.says("timeout", None, carrier.fetch, NORTH, ANY)       # each of the two alone is quick enough
                self.assertTrue(carrier.has(carrier.build(None, {FIRST: LINE})))    # it was the limit of the fetch
            self.assertEqual(len(carrier.fetch(NORTH, ANY)), 1)

    def test_a_clone_that_grew_too_large_is_fetched_again_without_history(self):
        carrier = self.carrier()
        tip = self.publish(carrier, {FIRST: LINE * 2}, self.publish(carrier, {FIRST: LINE}))
        (carrier.clone / "ballast").write_bytes(b"a" * 100_000)
        with patch.object(records, "CLONE_BYTES", 2 * records.FETCH_PACK_BYTES + 90_000):
            self.assertEqual(carrier.fetch(NORTH, ANY), {NORTH: tip})
        self.assertFalse((carrier.clone / "ballast").exists())
        self.assertEqual(carrier.read(tip, FIRST), LINE * 2)
        log = self.git("--git-dir", str(carrier.clone), "rev-list", tip, where=None).decode().split()
        self.assertEqual((log, len(self.history())), ([tip], 2))

    def test_a_fetch_that_stops_halfway_leaves_the_old_branch(self):
        old = self.branch([("100644", FIRST, LINE)])
        carrier = self.carrier()
        carrier.fetch(NORTH, ANY)
        new = self.branch([("100644", FIRST, os.urandom(200_000))])
        half = self.script(self.home / "half", '"$@" | head -c 100000')
        self.server.write_text(f"-c uploadpack.packObjectsHook={half}")
        self.says("error", None, carrier.fetch, NORTH, ANY)
        self.assertEqual(carrier._here(), {SOUTH: old})
        self.assertEqual(carrier.read(old, FIRST), LINE)
        self.server.write_text("")
        self.assertEqual(carrier.fetch(NORTH, ANY), {SOUTH: new})

    def test_a_fetch_that_hangs_ends_with_its_helpers(self):
        self.branch([("100644", FIRST, LINE)])
        carrier, pid = self.carrier(), self.top / "pid"
        self.script(self.home / "hang", f"trap '' TERM PIPE HUP; echo $$ > {pid}; sleep 30; sleep 30")
        self.server.write_text(f"-c uploadpack.packObjectsHook={self.home / 'hang'}")
        start = time.monotonic()
        with patch.object(records, "FETCH_SECONDS", 3):
            self.says("timeout", None, carrier.fetch, NORTH, ANY)
        self.assertLess(time.monotonic() - start, 20)
        process = Path(f"/proc/{pid.read_text().strip()}/stat")
        until = time.monotonic() + 5

        def runs():
            try:
                return process.read_text().rsplit(")", 1)[1].split()[0] != "Z"
            except OSError:
                return False
        while runs() and time.monotonic() < until:
            time.sleep(0.02)
        self.assertFalse(runs())

    def test_only_the_branches_of_the_pairing_come_and_a_removed_one_goes(self):
        tips = {site: self.branch([("100644", FIRST, LINE)], site=site) for site in (NORTH, SOUTH)}
        self.branch([("100644", FIRST, LINE)], site="not-a-site")
        self.branch([("100644", FIRST, LINE)], name=f"refs/heads/parlor-exchange/{'0' * 16}/{SOUTH}")
        self.branch([("100644", "README", LINE)], name="refs/heads/main")
        carrier = self.carrier()
        self.assertEqual(carrier.fetch(NORTH, ANY), tips)
        with patch.object(carrier, "_git", wraps=carrier._git) as ran:
            self.assertEqual(carrier.fetch(NORTH, ANY), tips)
        self.assertNotIn("fetch", [call.args[0] for call in ran.call_args_list])    # nothing is new
        self.git("update-ref", "-d", BRANCHES + "not-a-site", where="remote")
        for site, left in ((SOUTH, {NORTH: tips[NORTH]}), (NORTH, {})):
            self.git("update-ref", "-d", BRANCHES + site, where="remote")
            self.assertEqual(carrier.fetch(NORTH, ANY), left)

    def test_a_strange_tip_stops_the_fetch_before_anything_can_hide_it(self):
        carrier = self.carrier()
        old = self.publish(carrier, {FIRST: LINE})
        big = self.branch([("100644", FIRST, os.urandom(400_000))])
        strange = self.branch([("100644", FIRST, b"strange")], site=NORTH)
        with patch.object(records, "FETCH_PACK_BYTES", 100_000), \
                patch.object(carrier, "_git", wraps=carrier._git) as ran:
            # Advertised: the pack of the partner is too large, and nothing asks for it.
            self.says("habit_broken", "own_branch", carrier.fetch, NORTH, {old})
            self.assertNotIn("fetch", [call.args[0] for call in ran.call_args_list])
            self.git("update-ref", BRANCHES + NORTH, old, where="remote")
            self.says("too_large", "pack", carrier.fetch, NORTH, {old})
        # Fetched: the branch moved after the look, and what came is over the size and the time as well.
        with self.moved(NORTH, strange, late=True), patch.object(records, "CLONE_BYTES", 65 * 2 ** 20), \
                patch.object(GitCarrier, "_used", side_effect=[0, 0, 2 ** 40]):
            self.says("habit_broken", "own_branch", carrier.fetch, NORTH, {old})
        self.git("update-ref", BRANCHES + NORTH, old, where="remote")
        self.assertEqual(carrier.fetch(NORTH, {None, old}), {NORTH: old, SOUTH: big})
        self.git("update-ref", "-d", BRANCHES + NORTH, where="remote")
        self.says("habit_broken", "own_branch", carrier.fetch, NORTH, {old})
        self.assertEqual(carrier.fetch(NORTH, {None}), {SOUTH: big})
        # What an earlier fetch left here of a branch that is gone is nothing strange, also after a transfer.
        new = self.branch([("100644", FIRST, LINE * 2)])
        self.assertEqual(carrier.fetch(NORTH, {None}), {SOUTH: new})

    def test_a_remote_that_does_not_answer_has_its_own_word(self):
        carrier = self.carrier()
        shutil.rmtree(self.remote)
        self.says("no_remote", None, carrier.fetch, NORTH, ANY)
        said = {"git@host: Permission denied (publickey).\nfatal: Could not read from remote repository.":
                ("refused", "sign_in"),
                "fatal: could not read Username for 'https://host': terminal prompts disabled":
                ("refused", "sign_in"),
                "fatal: unable to access 'https://host/': The requested URL returned error: 403":
                ("refused", "sign_in"),
                "fatal: unable to access 'https://host/': Could not resolve host: host": ("no_remote", None),
                "something else": ("error", None)}
        for words, expected in said.items():
            (self.top / "words").write_text(words)
            self.script(self.top / "bin/git", f"cat {self.top / 'words'} >&2; exit 128")
            with self.subTest(words=words), patch.dict(os.environ, PATH=f"{self.top / 'bin'}:{os.environ['PATH']}"), \
                    patch.object(carrier, "_ready"), patch.object(carrier, "_mend"), \
                    patch.object(carrier, "_sign_in", return_value=[]):
                self.says(*expected, carrier.fetch, NORTH, ANY)


class ReadTests(GitCase):
    """One `git` answers all reads of a pass."""

    def setUp(self):
        super().setUp()
        self.texts = {f"v1/1/{n:010d}.jsonl": LINE * n for n in range(1, 30)}
        self.tips = {SOUTH: self.branch([("100644", path, data) for path, data in self.texts.items()])}
        self.north = self.carrier()
        self.north.fetch(NORTH, ANY)

    def reader(self):
        """The `git` that answers now."""
        self.assertEqual(self.north.read(self.tips[SOUTH], FIRST), LINE)
        return self.north.readers[0]

    def assertGone(self, reader):
        """Ended, and its parent took note of it: no such process is left, a dead one neither."""
        self.assertIsNotNone(reader.returncode)
        with self.assertRaises(ProcessLookupError):
            os.kill(reader.pid, 0)

    def fake(self, text):
        """A `git` that answers reads with this shell text, and is git for the rest."""
        self.script(self.top / "bin/git", f'case " $* " in *" --batch "*) {text};; esac\n'
                    f'exec {shutil.which("git")} "$@"')
        return patch.dict(os.environ, PATH=f"{self.top / 'bin'}:{os.environ['PATH']}")

    def test_all_reads_are_one_process_and_one_listing(self):
        real = subprocess.Popen
        with patch.object(carrier_git.subprocess, "Popen", side_effect=real) as started:
            sizes = {path: len(data) for path, data in self.texts.items()}
            for _ in range(2):
                self.assertEqual(self.north.files(self.tips[SOUTH]), sizes)
                for path, data in reversed(self.texts.items()):
                    self.assertEqual(self.north.read(self.tips[SOUTH], path), data)
            self.assertEqual(len(started.call_args_list), 2)
            self.assertNotIn("pass_fds", started.call_args_list[1].kwargs)      # it holds no lock
        # What came later is there too, and a path that is no file of the commit is asked of nobody.
        new = self.branch([("100644", FIRST, b"")])
        self.north.fetch(NORTH, ANY)
        self.assertEqual(self.north.read(new, FIRST), b"")
        self.says("error", "no_chunk", self.north.read, new, SECOND)
        self.north.files(new)
        self.assertEqual(self.north.read(self.tips[SOUTH], FIRST), LINE)    # a listing is that of its own commit

    def test_a_process_that_dies_between_or_in_reads_is_replaced(self):
        reader = self.reader()
        reader.kill()
        os.waitid(os.P_PID, reader.pid, os.WEXITED | os.WNOWAIT)
        self.says("error", "local", self.north.read, self.tips[SOUTH], SECOND.replace("101", "007"))
        self.assertGone(reader)
        self.assertIsNot(self.reader(), reader)
        self.north._forget()
        blob = self.git("hash-object", "--stdin", data=LINE).decode().strip()
        head = f"read id; printf '{blob} blob {len(LINE)}\\n"
        for name, text in {"half a head": f"read id; printf '{blob} bl'; exit",
                           "half the bytes": f"{head}0000'; exit",
                           "another object": f"read id; printf '{'0' * 40} blob {len(LINE)}\\n'; exec sleep 60",
                           "no such object": f"read id; echo '{blob} missing'; exec sleep 60",
                           "more than its size": f"{head}%0{len(LINE) + 5}d' 0; exec sleep 60"}.items():
            with self.subTest(answer=name), patch.object(carrier_git, "_end", wraps=carrier_git._end) as ended:
                seen = []
                ended.side_effect = lambda readers: seen.extend(readers) or DEFAULT
                with self.fake(text):
                    self.says("error", None, self.north.read, self.tips[SOUTH], FIRST)
                self.assertGone(seen[0])
                self.assertEqual(self.north.readers, [])
                self.assertTrue(self.north.clone.exists())
                self.reader()               # the next question has its own answer
                self.north._forget()

    def test_a_read_has_a_time_limit_and_a_stop_leaves_no_process(self):
        self.north._forget()
        with self.fake("exec sleep 60"), patch.object(records, "FETCH_SECONDS", 1):
            began = time.monotonic()
            self.says("timeout", None, self.north.read, self.tips[SOUTH], FIRST)
            self.assertLess(time.monotonic() - began, 20)
            self.assertEqual(self.north.readers, [])
        reader = self.reader()
        with patch.object(carrier_git.select, "poll", side_effect=Stopped), self.assertRaises(Stopped):
            self.north.read(self.tips[SOUTH], FIRST)
        self.assertGone(reader)
        self.reader()                       # the answer that was under way is not the next one

    def test_a_read_works_in_a_process_with_very_many_open_files(self):
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        if hard != resource.RLIM_INFINITY and hard < 2100:
            self.skipTest("this system allows too few open files")
        resource.setrlimit(resource.RLIMIT_NOFILE, (2100, hard))
        self.addCleanup(resource.setrlimit, resource.RLIMIT_NOFILE, (soft, hard))
        reader = self.reader()
        high = os.fdopen(fcntl.fcntl(reader.stdout, fcntl.F_DUPFD_CLOEXEC, 2000), "rb", buffering=0)
        reader.stdout.close()
        reader.stdout = high
        self.assertEqual(self.north.read(self.tips[SOUTH], FIRST), LINE)

    def test_no_process_is_left_after_a_failure_a_new_clone_or_the_end(self):
        for name, end in {"another failure": lambda: self.says("error", "no_chunk", self.north.read, "1" * 40, "x"),
                          "a new clone": self.north._discard, "a new pass": lambda: self.north.fetch(NORTH, ANY),
                          "close": lambda: self.north.close()}.items():
            with self.subTest(after=name):
                self.north.fetch(NORTH, ANY)
                reader = self.reader()
                end()
                self.assertGone(reader)
        self.north.fetch(NORTH, ANY)
        reader = self.reader()
        self.open.clear()
        self.north = None                   # dropped without `close`
        self.assertGone(reader)
        self.carrier().hold()

    def test_a_killed_carrier_leaves_neither_a_reader_nor_a_lock(self):
        self.north.close()
        code = ("import sys, time; from parlor_room.exchange.carrier_git import GitCarrier\n"
                "carrier = GitCarrier(*sys.argv[1:4]); carrier.read(*sys.argv[4:])\n"
                "print(carrier.readers[0].pid, flush=True); time.sleep(60)")
        process = subprocess.Popen([sys.executable, "-B", "-c", code, URL, str(self.north.folder), PAIR,
                                    self.tips[SOUTH], FIRST], stdout=subprocess.PIPE,
                                   cwd=Path(carrier_git.__file__).parents[2])
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        reader = Path("/proc", process.stdout.readline().decode().strip(), "cmdline")
        process.kill()
        process.wait()
        self.north.hold()                   # at once
        until = time.monotonic() + 20
        while reader.exists() and b"--batch" in reader.read_bytes() and time.monotonic() < until:
            time.sleep(0.02)
        self.assertLess(time.monotonic(), until)


class PushTests(GitCase):
    """The own branch: a push that is repeated, refused, blocked for a secret, or met by an unexpected commit."""

    def test_each_branch_starts_alone_and_grows_by_one_commit(self):
        main = self.branch([("100644", "README", b"x")], name="refs/heads/main")
        carrier, partner = self.carrier(), self.carrier("south")
        first = self.publish(carrier, {FIRST: LINE})
        other = self.publish(partner, {FIRST: LINE * 3}, site=SOUTH)
        second = self.publish(carrier, {FIRST: LINE * 2, SECOND: LINE}, first)
        self.assertEqual((self.history(), self.history(SOUTH)), ([second, first], [other]))
        self.assertEqual(self.files(), {FIRST: LINE * 2, SECOND: LINE})
        third = self.publish(carrier, {SECOND: LINE * 2}, second)
        self.assertEqual(self.files(), {FIRST: LINE * 2, SECOND: LINE * 2})
        # A rewrite holds its own files only, and has no parent.
        fresh = self.publish(carrier, {SECOND: LINE}, third, force=True)
        self.assertEqual((self.history(), self.files()), ([fresh], {SECOND: LINE}))
        self.assertEqual(self.git("rev-parse", "main", where="remote").decode().strip(), main)
        self.assertEqual(carrier.fetch(NORTH, ANY), {NORTH: fresh, SOUTH: other})

    def test_a_push_twice_is_one_commit(self):
        carrier = self.carrier()
        first = self.publish(carrier, {FIRST: LINE})
        for _ in range(2):
            tip = self.publish(carrier, {SECOND: LINE}, first)
        self.assertEqual(self.history(), [tip, first])

    def test_only_a_commit_as_the_carrier_builds_it_goes_out(self):
        leak = ("gh" + "p_" + "a1" * 18).encode()
        carrier = self.carrier()
        tip = self.publish(carrier, {FIRST: LINE})
        carrier._discard()
        carrier = self.carrier()        # a clone without history, as after a restart
        self.assertEqual(carrier.fetch(NORTH, ANY), {NORTH: tip})
        between = carrier._build(tip, tip, {SECOND: leak}, "x")
        harmless = carrier.build(between, {SECOND: LINE})
        both = carrier._git("commit", "-p", tip, "-p", between, message="x",
                            tree=self.git("--git-dir", str(carrier.clone), "rev-parse", harmless + "^{tree}",
                                          where=None).decode().strip()).decode().strip()
        with patch.object(carrier, "_git", wraps=carrier._git) as ran:
            for made, expected, force in ((harmless, tip, False), (both, tip, False), (harmless, tip, True),
                                          (harmless, None, False), (carrier.build(tip, {}), tip, True)):
                self.says("refused", "not_forward", carrier.push, NORTH, made, expected, force)
        self.assertNotIn("push", [call.args[0] for call in ran.call_args_list])
        self.assertEqual(self.tip(), tip)

    def test_a_push_that_does_not_follow_needs_force(self):
        carrier = self.carrier()
        tip = self.publish(carrier, {FIRST: LINE})
        self.says("refused", "not_forward", carrier.push, NORTH, carrier.build(None, {SECOND: LINE}), tip, False)
        self.assertEqual(self.tip(), tip)

    def test_a_lost_reply_is_read_from_the_remote(self):
        carrier, real = self.carrier(), GitCarrier._git

        def lost(self, row, *more, **values):
            answer = real(self, row, *more, **values)
            if row == "push":
                raise CarrierError("timeout")
            return answer
        with patch.object(GitCarrier, "_git", lost):
            tip = self.publish(carrier, {FIRST: LINE})
            self.assertEqual(self.tip(), tip)
            new = carrier.build(tip, {SECOND: LINE})
            with patch.object(GitCarrier, "_there", side_effect=CarrierError("no_remote")):
                self.says("timeout", None, carrier.push, NORTH, new, tip, False)    # unclear stays unclear
        self.assertEqual(carrier.fetch(NORTH, ANY), {NORTH: new})

    def test_a_race_stops_the_carrier_and_overwrites_nothing(self):
        for force in (False, True):
            with self.subTest(force=force):
                carrier, second = self.carrier(f"a{force}"), self.carrier(f"b{force}")
                old = carrier.fetch(NORTH, ANY).get(NORTH)
                tip = self.publish(carrier, {FIRST: LINE + bytes([65 + force])}, old)
                second.fetch(NORTH, ANY)
                new = carrier.build(None if force else tip, {FIRST: LINE * 2})
                other = self.publish(second, {SECOND: b"theirs"}, tip)
                self.says("habit_broken", "own_branch", carrier.push, NORTH, new, tip, force)
                self.assertEqual(self.tip(), other)
                # A branch that is there when none was expected, and one that went back, are the same stop.
                alone = carrier.build(None, {FIRST: LINE * 2})
                self.says("habit_broken", "own_branch", carrier.push, NORTH, alone, None, force)
                self.git("update-ref", BRANCHES + NORTH, tip, where="remote")
                later = second.build(None if force else other, {FIRST: LINE})
                self.says("habit_broken", "own_branch", second.push, NORTH, later, other, force)
                self.assertEqual(self.tip(), tip)

    def test_a_strange_tip_that_a_push_met_is_told_also_when_it_goes_at_once(self):
        carrier, real = self.carrier(), GitCarrier._there
        old = self.publish(carrier, {FIRST: LINE})
        new = carrier.build(old, {SECOND: LINE})
        self.branch([("100644", FIRST, b"strange")], site=NORTH)
        strange = self.tip()
        for after in (old, new):        # put back, or replaced by a second carrier's commit, which is the same
            def changed(carrier):
                self.git("fetch", "-q", carrier.clone, new, where="remote")
                self.git("update-ref", BRANCHES + NORTH, after, where="remote")
                return real(carrier)
            with self.subTest(after=after), patch.object(GitCarrier, "_there", changed):
                self.says("habit_broken", "own_branch", carrier.push, NORTH, new, old, False)
            self.git("update-ref", BRANCHES + NORTH, strange, where="remote")

    def test_a_new_clone_keeps_the_journal_and_makes_the_same_commit(self):
        carrier = self.carrier()
        journal = carrier.folder.with_name(f"{PAIR}.json")
        tip = self.publish(carrier, {FIRST: LINE})
        pending = carrier.build(tip, {FIRST: LINE * 2})
        journal.write_text(json.dumps([tip, pending]))
        (carrier.clone / "ballast").write_bytes(b"a" * 100_000)
        time.sleep(1.1)             # another second: the clock is no part of a commit
        with patch.object(records, "CLONE_BYTES", 2 * records.FETCH_PACK_BYTES + 90_000):
            carrier = self.carrier()
            self.assertEqual(carrier.fetch(NORTH, ANY), {NORTH: tip})
        self.assertEqual((carrier.has(tip), carrier.has(pending)), (True, False))
        self.assertEqual(json.loads(journal.read_text()), [tip, pending])
        self.assertEqual(self.publish(carrier, {FIRST: LINE * 2}, tip), pending)
        self.assertEqual(self.history(), [pending, tip])

    def test_a_refused_rewrite_keeps_the_chat_running(self):
        self.script(self.remote / "hooks/pre-receive", ONLY_FORWARD)
        carrier = self.carrier()
        tip = self.publish(carrier, {FIRST: LINE})
        self.says("force_refused", "rule", self.publish, carrier, {SECOND: LINE}, tip, True)
        self.assertEqual(self.tip(), tip)
        carrier.fetch(NORTH, {tip})
        tip = self.publish(carrier, {SECOND: LINE}, tip)
        self.assertEqual(self.files(), {FIRST: LINE, SECOND: LINE})
        # A rule against every push is another word, and so is a remote with trouble of its own.
        self.script(self.remote / "hooks/pre-receive", "exit 1")
        self.says("refused", "rule", self.publish, carrier, {FIRST: LINE * 2}, tip)
        for reason in ("unpacker error", "failed to update ref"):
            self.assertIsNone(carrier_git.RULE.search(f"!\ta:b\t[remote rejected] ({reason})"))

    def test_a_secret_never_reaches_the_repository(self):
        carrier = self.carrier()
        tip = self.publish(carrier, {FIRST: LINE})
        # Made here, so that no file of the repository holds the shape of one.
        leaks = {"a token": "gh" + "p_" + "a1" * 18, "another": "github" + "_pat_" + "a1" * 15,
                 "a service key": "sk" + "-" + "a1" * 20, "a private key": "-----BEGIN OPENSSH PRIVATE " + "KEY-----",
                 "a plain private key": "-----BEGIN PRIVATE " + "KEY-----",
                 "an invitation": records.INVITATION_PREFIX + "mfrgg"}
        for name, leak in leaks.items():
            line = json.dumps({"body": f"look:\n{leak}\n"}).encode()
            for force in (False, True):
                with self.subTest(leak=name, force=force):
                    self.says("secret_blocked", None, carrier.build, None if force else tip, {SECOND: line})
                    # A commit that was made elsewhere, or by an older release, is checked by the push itself.
                    made = carrier._build(None if force else tip, None if force else tip, {SECOND: line}, "x")
                    with patch.object(carrier, "_git", wraps=carrier._git) as ran:
                        self.says("secret_blocked", None, carrier.push, NORTH, made, tip, force)
                    self.assertNotIn("push", [call.args[0] for call in ran.call_args_list])
        self.assertEqual(self.tip(), tip)
        self.publish(carrier, {SECOND: b'{"body":"a private key, sk-short and ghp_ are words"}'}, tip)

    def test_only_chunk_files_go_out(self):
        for files in ({"README": b"x"}, {"v1/1/../../x": b"x"}, {FIRST: b"a" * (records.CHUNK_READ_MAX + 1)}):
            self.says("error", "no_chunk", self.carrier().build, None, files)

    def test_nothing_but_chunk_files_goes_out_whoever_made_the_commit(self):
        blob = self.git("hash-object", "-w", "--stdin", data=LINE).decode().strip()
        empty = self.git("hash-object", "-w", "-t", "tree", "--stdin", data=b"").decode().strip()
        carrier = self.carrier()
        carrier.fetch(NORTH, ANY)
        for name, row in {"a file beside the chunks": f"100644 blob {blob}\tREADME",
                          "another name": f"100644 blob {blob}\tv1/1/notes.txt",
                          "a name of other bytes": f"100644 blob {blob}\tv1/1/\udcff.jsonl",
                          "a program": f"100755 blob {blob}\t{SECOND}",
                          "a link": f"120000 blob {blob}\t{SECOND}",
                          "a submodule": f"160000 commit {'1' * 40}\t{SECOND}",
                          "a folder with the name of a file": f"040000 tree {empty}\t{SECOND}",
                          "an empty folder": f"040000 tree {empty}\tnotes"}.items():
            with self.subTest(outgoing=name):
                # One folder after another, as `mktree` wants them.
                parts = {"": [], "v1": [], "v1/1": [f"100644 blob {blob}\t0000000001.jsonl"]}
                about, _, path = row.partition("\t")
                folder, _, last = path.rpartition("/")
                parts[folder].append(f"{about}\t{last}")
                tree = None
                for folder, inner in (("v1/1", "1"), ("v1", "v1"), ("", "")):
                    data = "".join(f"{line}\0" for line in parts[folder]).encode("utf-8", "surrogateescape")
                    tree = self.git("mktree", "-z", "--missing", data=data).decode().strip()
                    parts[folder.rpartition("/")[0]].append(f"040000 tree {tree}\t{inner}")
                made = self.git("commit-tree", tree, "-m", "x").decode().strip()
                self.git("push", "-q", "-f", str(self.remote), f"{made}:{BRANCHES}{SOUTH}")
                self.git("--git-dir", str(carrier.clone), "fetch", "-q", str(self.remote), made, where=None)
                with patch.object(carrier, "_git", wraps=carrier._git) as ran:
                    self.says("refused", "strange_file", carrier.push, NORTH, made, None, False)
                    if "empty" not in name and "folder" not in name:    # an index holds no folders
                        self.says("refused", "strange_file", carrier.build, made, {FIRST: LINE * 2})
                rows = [call.args[0] for call in ran.call_args_list]
                self.assertFalse({"push", "commit"} & set(rows))
        self.assertIsNone(self.tip())

    def test_only_the_line_of_git_for_this_branch_says_that_the_tip_was_strange(self):
        carrier, git = self.carrier(), shutil.which("git")
        tip = carrier.build(None, {FIRST: LINE})
        line = "!\t{}:{}\t[rejected] (stale info)"
        own = line.format(tip, BRANCHES + NORTH)
        for name, out, error, words in (
                ("its line", own, "", ("habit_broken", "own_branch")),
                ("words of the remote", "", f"remote: {own}", ("error", None)),
                ("its line, said by another", "", own, ("error", None)),
                ("another branch", line.format(tip, BRANCHES + SOUTH), "", ("error", None)),
                ("a longer line", f"x{own}", "", ("error", None))):
            (self.top / "out").write_text(f"To {URL}\n{out}\nDone\n")
            (self.top / "error").write_text(error)
            self.script(self.top / "bin/git", f'case " $* " in *" push "*) cat {self.top / "out"}; '
                        f'cat {self.top / "error"} >&2; exit 1;; esac\nexec {git} "$@"')
            with self.subTest(said=name), \
                    patch.dict(os.environ, PATH=f"{self.top / 'bin'}:{os.environ['PATH']}"):
                self.says(*words, carrier.push, NORTH, tip, None, False)


if __name__ == "__main__":
    unittest.main()
