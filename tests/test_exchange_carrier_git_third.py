"""Setup and stop tests of `tests/test_exchange_carrier_git.py`, split to stay within the line limit."""

import errno
import gc
import os
import shutil
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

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
    Marks,
    Stopped,
)

if os.name != "nt":
    from parlor_room.exchange import carrier_git
    from parlor_room.exchange.carrier_git import CarrierError, GitCarrier


class SetupTests(GitCase):
    """The one setup try."""

    def test_a_second_try_keeps_the_files(self):
        carrier, marks = self.carrier(), Marks()
        self.assertEqual(carrier.setup_check(NORTH, None, marks, 0), ("ok", "pending", "ok"))
        self.assertEqual((marks.expected, marks.pending, self.files()), (self.tip(), None, {}))
        # The partner with no files either: two first commits, and still no history in common.
        self.assertEqual(self.carrier("south").setup_check(SOUTH, NORTH, Marks(), 0), ("ok", "ok", "ok"))
        self.assertFalse(set(self.history()) & set(self.history(SOUTH)))
        carrier.fetch(NORTH, {marks.expected})
        marks.expected = self.publish(carrier, {FIRST: LINE}, marks.expected)
        for _ in range(2):
            before = marks.expected
            marks.saved.clear()
            self.assertEqual(carrier.setup_check(NORTH, SOUTH, marks, 0), ("ok", "ok", "ok"))
            self.assertEqual((marks.expected, self.files(), len(self.history())), (self.tip(), {FIRST: LINE}, 1))
            # Each tip was in the journal before its push, and the replacement was a real one.
            first, second = (change["pending"]["candidate"] for change in marks.saved if change["pending"])
            self.assertEqual(marks.expected, second)
            self.assertNotIn(first, (before, second))
        self.assertEqual(carrier.setup_check(NORTH, "1" * 16, marks, 0), ("ok", "pending", "ok"))

    def test_it_says_what_was_refused(self):
        for name, hook, words in (("a forced push", ONLY_FORWARD, ("ok", "ok", "force_refused")),
                                  ("every push", "exit 1", ("refused", "ok", None))):
            with self.subTest(refused=name):
                if self.tip():
                    self.git("update-ref", "-d", BRANCHES + NORTH, where="remote")
                self.branch([("100644", FIRST, LINE)])
                self.script(self.remote / "hooks/pre-receive", hook)
                marks = Marks()
                self.assertEqual(self.carrier().setup_check(NORTH, SOUTH, marks, 0), words)
                (self.remote / "hooks/pre-receive").unlink()
                self.assertEqual((marks.expected, marks.pending), (self.tip(), None))

    def test_it_stops_at_a_tip_that_the_journal_does_not_hold(self):
        strange = self.branch([("100644", FIRST, LINE)], site=NORTH)
        stopped, pending = Marks(strange), Marks(strange)
        stopped.stopped, pending.pending = {"why": "numbers_back", "at": 1}, {"candidate": "x"}
        for marks, why in ((Marks(), "journal_lost"), (Marks("1" * 40), "own_branch")):
            expected = marks.expected
            self.says("habit_broken", why, self.carrier().setup_check, NORTH, SOUTH, marks, 3)
            self.assertEqual((marks.stopped["why"], type(marks.stopped["at"]), marks.resume), (why, int, 3))
            self.assertEqual((marks.expected, self.tip()), (expected, strange))
        for marks, *words in ((stopped, "habit_broken", "numbers_back"), (pending, "error", "pending_push")):
            self.says(*words, self.carrier().setup_check, NORTH, SOUTH, marks, 3)
            self.assertEqual((marks.saved, self.tip()), ([], strange))

    def test_a_strange_commit_at_any_step_is_a_stop_that_stays(self):
        push, fetch = GitCarrier.push, GitCarrier.fetch
        for step, words in (("write", ("habit_broken", None, None)), ("read", ("ok", "habit_broken", None)),
                            ("replace", ("ok", "ok", "habit_broken"))):
            with self.subTest(step=step):
                tip = self.branch([("100644", FIRST, LINE)], site=NORTH)
                self.branch([("100644", FIRST, LINE)])
                marks, pushes, fetches = Marks(tip), [], []

                def strange():
                    self.branch([("100644", FIRST, b"strange")], site=NORTH)

                def pushed(carrier, *args):
                    pushes.append(args)
                    if len(pushes) == {"write": 1, "replace": 2}.get(step):
                        strange()
                    push(carrier, *args)

                def fetched(carrier, *args):
                    fetches.append(1)
                    if step == "read" and len(fetches) == 2:
                        strange()
                    return fetch(carrier, *args)
                with patch.object(GitCarrier, "push", pushed), patch.object(GitCarrier, "fetch", fetched):
                    self.assertEqual(self.carrier().setup_check(NORTH, SOUTH, marks, 0), words)
                self.assertEqual((self.files(), marks.pending, marks.stopped["why"]),
                                 ({FIRST: b"strange"}, None, "own_branch"))
                # Putting the branch back does not end it.
                self.git("update-ref", BRANCHES + NORTH, marks.expected, where="remote")
                self.says("habit_broken", "own_branch", self.carrier().setup_check, NORTH, SOUTH, marks, 0)

    def test_a_strange_commit_that_goes_again_is_a_stop_in_every_direction(self):
        for step in ("a failed transfer", "after the look"):
            with self.subTest(step=step):
                old = self.branch([("100644", FIRST, LINE)], site=NORTH)
                self.carrier(step).fetch(NORTH, {old})
                self.branch([("100644", FIRST, os.urandom(400_000))])       # the partner forces a transfer
                strange, marks = self.branch([("100644", FIRST, b"strange")], site=NORTH), Marks(old)
                limit = 100_000 if step == "a failed transfer" else records.FETCH_PACK_BYTES
                if step == "after the look":
                    self.git("update-ref", BRANCHES + NORTH, old, where="remote")
                with patch.object(records, "FETCH_PACK_BYTES", limit), \
                        self.moved(NORTH, strange):
                    self.says("habit_broken", "own_branch", self.carrier(step).setup_check, NORTH, SOUTH, marks, 0)
                # Restored, and a new process: no fetch, no push.
                self.git("update-ref", BRANCHES + NORTH, old, where="remote")
                carrier = self.carrier(step)
                with patch.object(carrier, "_git", wraps=carrier._git) as ran:
                    self.says("habit_broken", "own_branch", carrier.setup_check, NORTH, SOUTH, marks, 0)
                self.assertEqual((ran.call_args_list, self.tip()), ([], old))

    def test_a_stop_that_cannot_be_saved_ends_the_try(self):
        tip = self.branch([("100644", FIRST, LINE)], site=NORTH)
        strange, marks, fetches = self.branch([("100644", FIRST, b"strange")]), Marks(tip), []
        save, fetch = marks.save, GitCarrier.fetch

        def full(**changes):
            if changes.get("stopped"):
                raise CarrierError("error", "disk_full")
            save(**changes)

        def fetched(carrier, *args):
            fetches.append(1)
            if len(fetches) == 1:
                return fetch(carrier, *args)
            self.git("update-ref", BRANCHES + NORTH, strange, where="remote")
            try:
                return fetch(carrier, *args)
            finally:
                self.git("update-ref", BRANCHES + NORTH, marks.expected, where="remote")    # back at once
        marks.save = full
        with patch.object(GitCarrier, "fetch", fetched):
            self.says("error", "disk_full", self.carrier().setup_check, NORTH, SOUTH, marks, 0)
        self.assertEqual((self.tip(), len(self.history())), (marks.expected, 2))    # no replacement went out

    def test_it_checks_the_files_that_it_publishes_again(self):
        leak = ("gh" + "p_" + "a1" * 18).encode()
        marks = Marks(self.branch([("100644", FIRST, leak)], site=NORTH))
        self.assertEqual(self.carrier().setup_check(NORTH, SOUTH, marks, 0), ("ok", "pending", "secret_blocked"))
        self.assertEqual((marks.expected, marks.pending), (self.tip(), None))

    def test_an_unclear_push_stays_in_the_journal(self):
        real, marks = GitCarrier.push, Marks()

        def lost(self, *args):
            real(self, *args)
            raise CarrierError("timeout")
        with patch.object(GitCarrier, "push", lost):
            self.assertEqual(self.carrier().setup_check(NORTH, SOUTH, marks, 0), ("timeout", "pending", None))
        self.assertEqual((marks.expected, marks.pending["candidate"]), (None, self.tip()))


class StopTests(GitCase):
    """A stop at each write, and a full disk: the next carrier on the same folder goes on."""

    ROWS = ("init", "settings", "look", "fetch", "refs", "base", "store", "place", "tree", "commit", "head",
            "list", "outgoing", "push")

    def finish(self, folder, tip, files):
        """What a new process does. In the end there is one commit more, whole."""
        carrier = self.carrier(folder)
        now = carrier.fetch(NORTH, ANY)[NORTH]
        if now == tip:
            now = self.publish(carrier, files, tip)
        self.assertEqual((self.history(), self.files()), ([now, tip], files))
        self.assertEqual(carrier.read(now, FIRST), files[FIRST])
        carrier._git("check")

    def test_a_stop_before_and_after_each_call(self):
        real, start = GitCarrier._git, self.publish(self.carrier("first"), {FIRST: LINE})
        for row in self.ROWS:
            for after in (False, True):
                with self.subTest(row=row, after=after):
                    self.git("update-ref", BRANCHES + NORTH, start, where="remote")

                    def stop(carrier, name, *more, **values):
                        if name == row and after:
                            real(carrier, name, *more, **values)
                        if name == row:
                            raise Stopped
                        return real(carrier, name, *more, **values)
                    carrier = self.carrier(f"{row}{after}")
                    with patch.object(GitCarrier, "_git", stop), self.assertRaises(Stopped):
                        carrier.fetch(NORTH, ANY)
                        self.publish(carrier, {FIRST: LINE * 2}, start)
                    self.finish(f"{row}{after}", start, {FIRST: LINE * 2})

    def test_a_full_disk_at_each_call(self):
        start, git = self.publish(self.carrier("first"), {FIRST: LINE}), shutil.which("git")
        for row in self.ROWS:
            verb = next(word for word in carrier_git.COMMANDS[row] if not word.startswith("-"))
            with self.subTest(row=row):
                self.git("update-ref", BRANCHES + NORTH, start, where="remote")
                self.script(self.top / "bin/git", f'case " $* " in *" {verb} "*|*" fsck "*)\n'
                            'echo "fatal: write error: No space left on device" >&2; exit 128;; esac\n'
                            f'exec {git} "$@"')
                carrier = self.carrier(row)

                def both():
                    carrier.fetch(NORTH, ANY)
                    self.publish(carrier, {FIRST: LINE * 2}, start)
                with patch.dict(os.environ, PATH=f"{self.top / 'bin'}:{os.environ['PATH']}"):
                    self.says("error", "disk_full", both)
                # A check that could not run says nothing about the clone.
                self.assertEqual(carrier._ours(), row != "init")
                self.finish(row, start, {FIRST: LINE * 2})

    def test_one_carrier_at_a_time_uses_the_folder(self):
        first = GitCarrier(URL, self.top / "north" / "clone", PAIR)
        second = GitCarrier(URL, self.top / "north" / "clone", PAIR)
        tip = self.publish(first, {FIRST: LINE})
        marks, busy = Marks(tip), first.clone / "index-in-use"
        marks.pending = {"candidate": tip}      # what a journal says is not looked at before the folder is held
        busy.mkdir()
        for method, *args in ((second.fetch, NORTH, ANY), (second.has, tip), (second.files, tip),
                              (second.read, tip, FIRST),
                              (second.build, None, {}), (second.push, NORTH, tip, None, True), (second.hold,),
                              (second.setup_check, NORTH, SOUTH, marks, 0)):
            self.says("error", "busy", method, *args)
        self.assertTrue(busy.exists())
        gc.disable()
        self.addCleanup(gc.enable)
        try:
            first.files("no commit")
        except CarrierError:
            pass
        del first                   # dropped without `close`, also after an error
        self.assertEqual(second.fetch(NORTH, ANY), {NORTH: tip})
        second.close()
        GitCarrier(URL, self.top / "north" / "clone", PAIR).hold()

    def test_a_git_that_outlives_its_carrier_keeps_the_folder(self):
        self.branch([("100644", FIRST, LINE)])
        started, go = self.top / "started", self.top / "go"
        wait = self.script(self.home / "wait", f"touch {started}\nwhile [ ! -e {go} ]; do sleep 0.05; done\n"
                           'exec "$@"')
        self.addCleanup(go.touch)
        self.server.write_text(f"-c uploadpack.packObjectsHook={wait}")
        code = ("import sys; from parlor_room.exchange.carrier_git import GitCarrier\n"
                "GitCarrier(*sys.argv[1:]).fetch('', [None])")
        folder = self.top / "north" / "clone"
        process = subprocess.Popen([sys.executable, "-B", "-c", code, URL, str(folder), PAIR],
                                   cwd=Path(carrier_git.__file__).parents[2])
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        until = time.monotonic() + 20
        while not started.exists() and time.monotonic() < until:
            time.sleep(0.02)
        self.assertTrue(started.exists())
        process.send_signal(signal.SIGKILL)
        process.wait()
        self.says("error", "busy", self.carrier().fetch, NORTH, ANY)
        go.touch()
        while time.monotonic() < until:
            try:
                self.assertEqual(len(self.carrier().fetch(NORTH, ANY)), 1)
                break
            except CarrierError as error:
                self.assertEqual(error.detail, "busy")
                time.sleep(0.02)
        else:
            self.fail("the folder stays busy")

    def test_a_password_helper_that_stays_does_not_keep_the_folder(self):
        real, shared = subprocess.Popen, {}

        def popen(words, **options):
            shared.update({verb: options["pass_fds"] for verb in ("ls-remote", "push", "fetch") if verb in words})
            return real(words, **options)
        self.branch([("100644", FIRST, LINE)])
        carrier = self.carrier()
        with patch.object(carrier_git.subprocess, "Popen", side_effect=popen):
            carrier.fetch(NORTH, ANY)
            self.publish(carrier, {FIRST: LINE})
        self.assertEqual(shared, {"ls-remote": (), "push": (), "fetch": (carrier.lock,)})

    def test_a_clone_with_settings_of_its_own_is_replaced(self):
        real = self.branch([("100644", FIRST, LINE)])
        self.git("push", "-q", str(self.elsewhere), f"{self.branch([('100644', FIRST, b'x')], name='refs/heads/x')}"
                 f":{BRANCHES}{SOUTH}")
        carrier = self.carrier()
        carrier.hold()
        for damage in (f'[url "{self.elsewhere}"]\n insteadOf = {URL}\n[protocol "file"]\n allow = always\n', None):
            carrier._discard()
            carrier._ready()
            settings = carrier.clone / "config"
            settings.write_text(settings.read_text() + damage) if damage else settings.unlink()
            self.assertEqual(carrier.fetch(NORTH, ANY), {SOUTH: real})
            self.assertEqual(settings.read_bytes(), carrier_git.CLONE_SETTINGS)

    def test_a_disk_error_of_the_carrier_itself_has_the_same_word(self):
        with patch.object(carrier_git.tempfile, "TemporaryFile", side_effect=OSError(errno.ENOSPC, "full")):
            self.says("error", "disk_full", self.carrier().fetch, NORTH, ANY)

    def test_what_a_killed_git_leaves_behind_does_not_stay(self):
        carrier = self.carrier()
        tip = self.publish(carrier, {FIRST: LINE})
        left = [carrier.clone / name for name in
                ("shallow.lock", "packed-refs.lock", f"refs/parlor/{NORTH}.lock", "objects/pack/tmp_pack_x",
                 "objects/00/tmp_obj_x", "index-x/index")]
        for path in left:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"")
        self.finish("north", tip, {FIRST: LINE * 2})
        self.assertFalse([path for path in left if path.exists()])

    def methods(self, carrier, tip):
        """Each public method that works in the folder, as `says` takes it."""
        return ((carrier.fetch, NORTH, ANY), (carrier.has, tip), (carrier.files, tip), (carrier.read, tip, FIRST),
                (carrier.build, None, {FIRST: LINE}), (carrier.push, NORTH, tip, None, False),
                (carrier.setup_check, NORTH, SOUTH, Marks(), 0))

    def test_a_folder_that_is_not_the_carriers_own_keeps_all_its_content(self):
        names = ("clone/file", "clone/config", "clone/x.lock", "new/file", "old/file", "index-x/index", "file")
        for name in ("filled", "of another pair", "a link", "a file", "the mark is a link", "the mark is lost"):
            carrier = self.carrier(name)
            folder = place = self.top / name / "clone"
            mark = folder / f"parlor-exchange-{PAIR}"
            if name == "the mark is lost":
                carrier.fetch(NORTH, ANY)
                mark.unlink(missing_ok=True)
            if name == "a link":
                folder, place = self.top / "outside", folder
                place.parent.mkdir()
                place.symlink_to(folder)
            for path in (folder / each for each in names):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"theirs")
            if name == "of another pair":
                (folder / f"parlor-exchange-{'0' * 16}").touch()
            if name == "a link":
                mark.touch()        # the folder of another carrier, perhaps
            if name == "the mark is a link":
                mark.symlink_to(self.home / ".gitconfig")
            if name == "a file":
                shutil.rmtree(folder)
                folder.write_bytes(b"theirs")
            before = {path: path.is_file() and path.read_bytes() for path in (folder, *folder.rglob("*"))}
            for new in (False, True):
                for n in range(len(self.methods(carrier, "1" * 40))):
                    if new:
                        carrier = self.carrier(name)
                    method, *args = self.methods(carrier, "1" * 40)[n]
                    with self.subTest(folder=name, new=new, method=method.__name__), \
                            patch.object(carrier_git.subprocess, "Popen", side_effect=AssertionError("git ran")):
                        self.says("error", "strange_folder", method, *args)
            with self.subTest(folder=name):
                self.assertEqual({path: path.is_file() and path.read_bytes()
                                  for path in (folder, *folder.rglob("*"))}, before)
                self.assertEqual(place.is_symlink(), name == "a link")

    def test_a_mark_that_goes_while_a_commit_is_made_ends_the_removals(self):
        carrier, real = self.carrier(), GitCarrier._git
        carrier.fetch(NORTH, ANY)

        def git(carrier, row, *more, **values):
            if row == "tree":
                (carrier.folder / f"parlor-exchange-{PAIR}").unlink()
            return real(carrier, row, *more, **values)
        with patch.object(GitCarrier, "_git", git):
            self.says("error", "strange_folder", carrier.build, None, {FIRST: LINE})
        self.assertEqual(len(list(carrier.clone.glob("index-*/index"))), 1)

    def test_a_clone_that_is_replaced_while_a_commit_is_made_keeps_its_content(self):
        carrier, real, outside = self.carrier(), GitCarrier._git, self.top / "outside"
        carrier.fetch(NORTH, ANY)

        def git(carrier, row, *more, **values):
            if row == "tree":
                carrier.clone.rename(outside)
                carrier.clone.symlink_to(outside)
            return real(carrier, row, *more, **values)
        with patch.object(GitCarrier, "_git", git):
            self.says("error", "local", carrier.build, None, {FIRST: LINE})
        self.assertEqual(len(list(outside.glob("index-*/index"))), 1)
        self.assertEqual(carrier.fetch(NORTH, ANY), {})
        self.assertEqual(len(list(outside.glob("index-*/index"))), 1)

    def test_a_lock_that_fails_is_closed(self):
        carrier, before = self.carrier(), len(os.listdir("/dev/fd"))
        for error, detail in ((BlockingIOError(errno.EAGAIN, "busy"), "busy"),
                              (OSError(errno.ENOLCK, "no"), "local")):
            with self.subTest(detail=detail), patch.object(carrier_git.fcntl, "flock", side_effect=error):
                self.says("error", detail, carrier.hold)
            self.assertEqual(len(os.listdir("/dev/fd")), before)

    def test_a_folder_whose_mark_cannot_be_written_is_not_the_carriers_yet(self):
        real, folder = os.open, self.top / "north" / "clone"

        def fails(path, *args, **options):
            if Path(path).parent == folder:
                raise OSError(errno.ENOSPC, "full")
            return real(path, *args, **options)
        with patch.object(carrier_git.os, "open", fails):
            self.says("error", "disk_full", self.carrier().fetch, NORTH, ANY)
        self.assertEqual(list(folder.iterdir()), [])
        other = folder / "clone"
        other.write_bytes(b"theirs")
        self.says("error", "strange_folder", self.carrier().fetch, NORTH, ANY)
        self.assertEqual(other.read_bytes(), b"theirs")
        other.unlink()
        self.assertEqual(self.carrier().fetch(NORTH, ANY), {})

    def test_the_lock_is_not_opened_through_a_link(self):
        carrier, outside = self.carrier(), self.top / "outside"
        carrier.beside.mkdir()
        lock = carrier.beside / "clone.lock"
        lock.symlink_to(outside)
        for method, *args in ((carrier.hold,), *self.methods(carrier, "1" * 40)):
            self.says("error", "local", method, *args)
        self.assertFalse(outside.exists())
        lock.unlink()
        self.assertEqual(carrier.fetch(NORTH, ANY), {})

    def test_the_cleanup_follows_no_link(self):
        outside = self.top / "outside"
        names = ("x.lock", "tmp_x", "tmp_obj_x", "index-x/index", "objects/pack/tmp_x", "HEAD", "config")
        for place in ("", "objects", "objects/pack", "objects/00", "refs", "index-y"):
            for new in (False, True):
                with self.subTest(link=place or "the clone", new=new):
                    for name in names:
                        (outside / name).parent.mkdir(parents=True, exist_ok=True)
                        (outside / name).write_bytes(carrier_git.CLONE_SETTINGS if name == "config" else b"")
                    folder = f"{place or 'whole'}{new}"
                    carrier = self.carrier(folder)
                    carrier.fetch(NORTH, ANY)
                    link = carrier.clone / place
                    if link.is_dir():
                        shutil.rmtree(link)
                    link.symlink_to(outside)
                    tip = self.publish(self.carrier(folder) if new else carrier, {FIRST: LINE})
                    self.assertEqual([name for name in names if not (outside / name).exists()], [])
                    self.assertEqual({path.name for path in outside.iterdir()},
                                     {name.split("/")[0] for name in names})
                    self.assertFalse(any(path.is_symlink() for path in carrier.beside.rglob("*")))
                    self.assertEqual(self.tip(), tip)
                    self.git("update-ref", "-d", BRANCHES + NORTH, where="remote")

    def test_a_plain_file_in_the_place_of_a_folder_stops_nothing(self):
        for name in ("clone", "new", "old"):
            carrier = self.carrier(name)
            carrier.fetch(NORTH, ANY)
            for new in (False, True):
                if new:
                    carrier = self.carrier(name)
                with self.subTest(file=name, new=new):
                    path = carrier.folder / name
                    if path.is_dir():
                        shutil.rmtree(path)
                    path.write_bytes(b"")
                    self.assertEqual(carrier.fetch(NORTH, ANY), {})
                    carrier._discard()
                    self.assertEqual(carrier.fetch(NORTH, ANY), {})

    def discarded(self, folder):
        """A carrier that must not use its clone again, on a disk that takes neither a removal nor any note of it."""
        carrier = self.carrier(folder)
        carrier.fetch(NORTH, ANY)
        tip = carrier.build(None, {FIRST: LINE})
        no = PermissionError(errno.EACCES, "no")
        with patch.object(Path, "mkdir", side_effect=no), patch.object(Path, "rename", side_effect=no), \
                patch.object(shutil, "rmtree", side_effect=no), self.assertRaises((OSError, CarrierError)):
            carrier._discard()
        (carrier.clone / "trap").write_bytes(b"")
        return carrier, tip

    def test_no_git_runs_in_a_clone_that_this_process_did_not_make(self):
        real = subprocess.Popen
        for n, name in enumerate(("fetch", "has", "files", "read", "build", "push", "setup_check")):
            for new in (False, True):
                folder = f"{name}{new}"
                carrier, tip = self.discarded(folder)
                if new:
                    carrier = self.carrier(folder)
                method, *args = self.methods(carrier, tip)[n]
                with self.subTest(method=name, new=new):
                    # The disk still refuses: nothing runs, and nothing goes out.
                    with patch.object(shutil, "rmtree", side_effect=PermissionError(errno.EACCES, "no")), \
                            patch.object(carrier_git.subprocess, "Popen", side_effect=AssertionError("git ran")):
                        if name == "has":
                            self.assertFalse(method(*args))
                        else:
                            self.says("error", "local", method, *args)
                        self.says("error", "local", carrier._git, "refs")   # nor from any other place
                    # Now it goes, before the first git, and that one makes a new clone.
                    ran = []

                    def popen(words, **options):
                        ran.append((words, (carrier.clone / "trap").exists()))
                        return real(words, **options)
                    with patch.object(carrier_git.subprocess, "Popen", side_effect=popen):
                        if name in ("fetch", "build", "setup_check"):
                            method(*args)
                        elif name == "has":
                            self.assertFalse(method(*args))
                        else:
                            self.says("error", None, method, *args)
                    self.assertIn("init", ran[0][0])
                    self.assertFalse(any(trap for _, trap in ran))
                    if name != "setup_check":
                        self.assertIsNone(self.tip())
                    self.git("update-ref", "-d", BRANCHES + NORTH, where="remote")

    def test_a_clone_put_in_the_place_of_the_own_one_is_not_used(self):
        carrier = self.carrier()
        tip = self.publish(carrier, {FIRST: LINE})
        self.assertEqual(carrier.read(tip, FIRST), LINE)
        carrier.clone.rename(self.top / "mine")
        shutil.copytree(self.top / "mine", carrier.clone)
        self.says("error", None, carrier.read, tip, FIRST)      # a new clone, with nothing in it yet
        for _ in range(20):         # the number of a removed folder is free for the next one
            shutil.rmtree(carrier.clone)
            carrier.clone.mkdir()
            self.assertFalse(carrier._ours())
        self.assertEqual(carrier.fetch(NORTH, ANY), {NORTH: tip})
        self.assertEqual(carrier.read(tip, FIRST), LINE)

    def test_only_an_error_that_nothing_explains_checks_the_clone(self):
        carrier = self.carrier()
        tip = self.publish(carrier, {FIRST: LINE})
        for detail, checks, method, *args in (("no_chunk", 0, carrier.read, tip, SECOND),
                                              ("no_commit", 0, carrier.files, "x"),
                                              (None, 1, carrier.files, "1" * 40)):
            with self.subTest(detail=detail), patch.object(carrier, "_git", wraps=carrier._git) as ran:
                self.says("error", detail, method, *args)
            self.assertEqual([call.args[0] for call in ran.call_args_list].count("check"), checks)

    def test_a_damaged_clone_is_replaced_after_the_failure(self):
        blob = self.git("hash-object", "--stdin", data=LINE * 2).decode().strip()
        for name, damage in (("an empty object", f"objects/{blob[:2]}/{blob[2:]}"), ("no settings", "HEAD")):
            with self.subTest(damage=name):
                if self.tip():
                    self.git("update-ref", "-d", BRANCHES + NORTH, where="remote")
                carrier = self.carrier(name)
                tip = self.publish(carrier, {FIRST: LINE})
                path = carrier.clone / damage
                path.parent.mkdir(exist_ok=True)
                path.unlink(missing_ok=True)
                path.write_bytes(b"")
                self.says("error", None, self.publish, carrier, {FIRST: LINE * 2}, tip)
                self.assertFalse(carrier.clone.exists())
                self.finish(name, tip, {FIRST: LINE * 2})


if __name__ == "__main__":
    unittest.main()
