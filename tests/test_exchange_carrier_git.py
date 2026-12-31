"""The git carrier (docs/designs/v05-exchange-room.md, section 3.10), on the installed `git`.

Every repository is a bare one in a temporary folder, with its own home and its own settings of git. The carrier
gets an ssh address, and the settings of the test home name the ssh program, as a person's may: a script that
opens the local folder and no connection. The same settings always hold what must not act: rewrites of the address
to another repository, and another protocol that is open.
"""

import importlib
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import exchange_fakes as fakes
from parlor_room.exchange import records

if os.name != "nt":
    from parlor_room.exchange import carrier_git
    from parlor_room.exchange.carrier_git import CarrierError, GitCarrier
try:
    loop = importlib.import_module("parlor_room.exchange.carrier")
except ModuleNotFoundError as error:
    if error.name != "parlor_room.exchange.carrier":
        raise                   # it is there, and broken
    loop = None                 # a checkout without it skips the tests of the loop


URL = "ssh://git@git.example.org/both/record.git"
PAIR = fakes.FIXTURE["pair"]
NORTH, SOUTH = (fakes.FIXTURE["sites"][name]["site"] for name in ("north", "south"))
BRANCHES = f"refs/heads/parlor-exchange/{PAIR}/"
FIRST, SECOND = "v1/1/0000000001.jsonl", "v1/1/0000000101.jsonl"
LINE = b"0" * 64 + b' {"n":1}\n'
# A rule of a repository: a branch may only grow.
ONLY_FORWARD = """while read old new ref; do
  case $old in *[!0]*)
    git merge-base --is-ancestor $old $new || { echo "Permission denied by a rule"; exit 1; };;
  esac
done"""


class Every:
    def __contains__(self, tip):
        return True


ANY = Every()                   # every tip of the own branch is as expected


class Stopped(BaseException):
    """The carrier's process ends here."""


class Marks:
    """The journal of `carrier.py`, as far as the setup try uses it, in memory."""

    def __init__(self, expected=None):
        self.expected, self.pending, self.stopped, self.known = expected, None, None, expected is not None
        self.saved = []

    def save(self, **changes):
        self.saved.append(changes)
        vars(self).update(changes)


@unittest.skipIf(os.name == "nt", "the carrier runs on POSIX systems")
class GitCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.top = Path(folder.name)
        self.home, self.remote, self.maker = (self.top / name for name in ("home", "remote.git", "maker.git"))
        self.home.mkdir()
        clean = {name: value for name, value in os.environ.items()
                 if not name.startswith(("GIT_", "XDG_")) and not name.lower().endswith("_proxy")}
        # Whatever a test does wrong, https ends at a closed port of this machine.
        environment = patch.dict(os.environ, {**clean, "HOME": str(self.home), "GIT_CONFIG_NOSYSTEM": "1",
                                              "https_proxy": "http://127.0.0.1:1"}, clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        self.elsewhere, self.server = self.top / "elsewhere.git", self.top / "server"
        self.server.write_text("")          # more words for the git at the other end
        ssh = self.script(self.home / "ssh", f"""for last; do :; done
unset GIT_CONFIG_GLOBAL
case "$last" in
  "git-upload-pack '/both/record.git'") exec git $(cat {self.server}) upload-pack {self.remote};;
  "git-receive-pack '/both/record.git'") exec git receive-pack {self.remote};;
esac
exit 1""")
        self.settings(f'[core]\n sshCommand = {ssh}\n[ssh]\n variant = ssh\n'
                      f'[url "{self.elsewhere}"]\n insteadOf = {URL}\n pushInsteadOf = {URL}\n'
                      '[protocol "file"]\n allow = always\n'
                      "[user]\n name = Test\n email = test@example.invalid\n[init]\n defaultBranch = main\n")
        self.open = {}
        for path in (self.remote, self.maker, self.elsewhere):
            self.git("init", "-q", "--bare", str(path), where=None)

    def settings(self, text):
        with open(self.home / ".gitconfig", "a", encoding="utf-8") as file:
            file.write(text)

    def git(self, *words, where="maker", data=None, env=None):
        """Plain git, for what a test puts into a repository or reads from it."""
        at = () if where is None else ("--git-dir", str(getattr(self, where)))
        return subprocess.run(["git", *at, *words], input=data, env={**os.environ, **(env or {})}, check=True,
                              capture_output=True, cwd=self.top).stdout

    def script(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\n" + text + "\n", encoding="utf-8")
        path.chmod(0o755)
        return path

    def carrier(self, folder="north"):
        """A carrier in a new process: the one before on this folder has ended."""
        if folder in self.open and self.open[folder].close:
            self.open[folder].close()
        self.open[folder] = GitCarrier(URL, self.top / folder / "clone", PAIR)
        return self.open[folder]

    def publish(self, carrier, files, expected=None, force=False, site=NORTH):
        """Build and push, as the loop does: the new tip."""
        tip = carrier.build(None if force else expected, files)
        carrier.push(site, tip, expected, force)
        return tip

    def tip(self, site=NORTH):
        """The tip of a branch of the shared repository, or None."""
        listing = self.git("for-each-ref", "--format=%(objectname)", BRANCHES + site, where="remote")
        return listing.decode().strip() or None

    def history(self, site=NORTH):
        return self.git("rev-list", BRANCHES + site, where="remote").decode().split()

    def files(self, site=NORTH):
        names = self.git("ls-tree", "-r", "--name-only", BRANCHES + site, where="remote").decode().split()
        return {name: self.git("cat-file", "blob", f"{BRANCHES}{site}:{name}", where="remote") for name in names}

    def branch(self, entries, site=SOUTH, name=None):
        """Put a commit of `(mode, path, bytes or an object ID)` on a branch, as anybody with access could."""
        rows = []
        for mode, path, data in entries:
            blob = data
            if isinstance(data, bytes):
                blob = self.git("hash-object", "-w", "--stdin", data=data).decode()
            rows.append(f"{mode} {blob.strip()}\t{path}\0")
        index = {"GIT_INDEX_FILE": str(self.top / "index")}
        (self.top / "index").unlink(missing_ok=True)
        self.git("update-index", "-z", "--index-info", data="".join(rows).encode(), env=index)
        tree = self.git("write-tree", "--missing-ok", env=index).decode().strip()
        commit = self.git("commit-tree", tree, "-m", "made by a test").decode().strip()
        self.git("-c", "core.compression=0", "push", "-q", "-f", str(self.remote),
                 f"{commit}:{name or BRANCHES + site}")
        return commit

    def says(self, result, detail, method, *args):
        """The call fails with these words, and the carrier socket takes them in a report."""
        with self.assertRaises(CarrierError) as caught:
            method(*args)
        error = caught.exception
        self.assertEqual((error.result, error.detail), (result, detail))
        self.assertIn(error.result, records.CARRIER_RESULTS)
        self.assertTrue(error.detail is None or records.STATUS_DETAIL.fullmatch(error.detail))

    def used(self, folder="north"):
        return sum(item.lstat().st_size for item in (self.top / folder).rglob("*"))

    def moved(self, site, tip, late=False):
        """The branch of `site` moves to `tip` between the look of a fetch and its transfer, once."""
        real, moves = GitCarrier._git, [tip]

        def git(carrier, row, *more, **values):
            if row == "fetch" and moves:
                self.git("update-ref", BRANCHES + site, moves.pop(), where="remote")
                answer = real(carrier, row, *more, **values)
                carrier.until = 1 if late else carrier.until        # the time is over
                return answer
            return real(carrier, row, *more, **values)
        return patch.object(GitCarrier, "_git", git)


class CommandTests(GitCase):
    """Every call is a row of the table, and it reaches one place."""

    def test_every_argument_list_is_its_row(self):
        calls, real = [], subprocess.Popen

        def popen(words, **options):
            calls.append((words, options))
            return real(words, **options)

        south = self.branch([("100644", FIRST, LINE)])
        carrier = self.carrier()
        with patch.object(carrier_git.subprocess, "Popen", side_effect=popen):
            carrier.fetch(NORTH, ANY)
            carrier.files(south)
            carrier.read(south, FIRST)
            one = self.publish(carrier, {FIRST: LINE})
            two = self.publish(carrier, {SECOND: LINE}, one)
            with patch.object(carrier, "_discard"):         # the trees are read from this clone below
                new = self.publish(carrier, {SECOND: LINE}, two, force=True)
                self.says("habit_broken", "own_branch", carrier.push, NORTH, one, "1" * 40, True)
            self.assertTrue(carrier.has(new))
            carrier._mend()
        safe = ["git", "-c", "protocol.allow=never", "-c", "protocol.ssh.allow=always",
                "-c", "core.hooksPath=/dev/null", "-c", "core.symlinks=false", "-c", "transfer.fsckObjects=true",
                "-c", "fetch.fsckObjects=true", "-c", "submodule.recurse=false",
                "-c", "http.followRedirects=false", "-c", "gc.auto=0"]
        at, own = f"--git-dir={carrier.clone}", BRANCHES + NORTH
        trees = [self.git("--git-dir", str(carrier.clone), "rev-parse", tip + "^{tree}", where=None).decode().strip()
                 for tip in (one, two, new)]
        push = [at, "push", "--porcelain", "--no-follow-tags", "--no-signed", "--no-recurse-submodules"]
        table = {
            "init": [["init", "--quiet", "--bare", "--template=", "--object-format=sha1", str(carrier.clone)]],
            "ls-remote": [[at, "ls-remote", "--refs", "--", URL, BRANCHES + "*"]],
            "fetch": [[at, "fetch", "--quiet", "--no-progress", "--no-tags", "--no-recurse-submodules",
                       "--no-write-fetch-head", "--no-auto-maintenance", "--atomic", "--depth=1", "--stdin",
                       "--", URL]],
            "config": [[at, "config", "--list", "-z"]],
            "for-each-ref": [[at, "for-each-ref", "--format=%(objectname) %(refname)", "refs/parlor/"]],
            "ls-tree": [[at, "ls-tree", "-r", "-z", "-l", "--full-tree", tip, "v1/"]
                        for tip in (south, one, two, new)]
            + [[at, "ls-tree", "-r", "-t", "-z", "--full-tree", tree]
               for pair in zip(trees, (one, two, new)) for tree in pair],
            "cat-file": [[at, "cat-file", "--batch"], *([at, "cat-file", "commit", tip] for tip in (one, two, new)),
                         [at, "cat-file", "-e", new + "^{commit}"]],
            "hash-object": [[at, "hash-object", "-w", "--stdin"]],
            "read-tree": [[at, "read-tree", one]],
            "update-index": [[at, "update-index", "-z", "--index-info"]],
            "write-tree": [[at, "write-tree"]],
            "commit-tree": [[at, "commit-tree", tree, "-m", "Exchange messages", *parent]
                            for tree, parent in zip(trees, ([], ["-p", one], []))],
            "push": [[*push, f"--force-with-lease={own}:{old}", "--", URL, f"{commit}:{own}"]
                     for old, commit in (("", one), (one, two), (two, new), ("1" * 40, one))],
            "fsck": [[at, "fsck", "--no-dangling", "--no-progress"]],
        }
        ran = {}
        for words, options in calls:
            self.assertEqual(words[:len(safe)], safe)
            self.assertNotIn("shell", options)
            rest = words[len(safe):]
            rows = ran.setdefault(next(word for word in rest if not word.startswith("-")), [])
            if rest not in rows:
                rows.append(rest)
        for rows in (*ran.values(), *table.values()):
            rows.sort()
        self.assertEqual(ran, table)
        self.assertEqual(len(carrier_git.COMMANDS), len(table) + 3)      # `cat-file` has three rows, `ls-tree` two

    def test_only_an_https_or_ssh_address_is_a_repository(self):
        for address, name in (("https://git.example.org/both/record.git", "https"), (URL, "ssh"),
                              ("git@git.example.org:both/record.git", "ssh")):
            self.assertEqual(carrier_git.protocol(address), name)
        for address in ("http://git.example.org/r.git", "file:///srv/r.git", "/srv/r.git", "ext::sh -c id",
                        "https://user:word@git.example.org/r.git",  # guard: allow invented address that is refused
                        "git@host::sh", "ssh://-oProxyCommand=id/r.git",
                        "-oProxyCommand=id@host:r.git", "git@-host:r.git", "https://git.example.org/a b", None):
            with self.subTest(address=address), self.assertRaises(ValueError):
                GitCarrier(address, self.top / "clone", PAIR)
        with self.assertRaises(ValueError):
            GitCarrier(URL, self.top / "clone", "../../elsewhere")
        with self.assertRaises(ValueError):
            self.carrier().push("*", "1" * 40, None, True)

    def test_inherited_settings_lead_to_no_other_place(self):
        # The home rewrites this address to another repository, for a fetch and for a push.
        self.git("push", "-q", str(self.elsewhere), f"{self.branch([('100644', FIRST, b'other')])}:{BRANCHES}{SOUTH}")
        real = self.branch([("100644", FIRST, LINE)])
        carrier = self.carrier()
        self.assertEqual(carrier.fetch(NORTH, ANY), {SOUTH: real})
        self.publish(carrier, {FIRST: LINE})
        self.assertEqual(self.files(), {FIRST: LINE})
        self.assertEqual(self.git("for-each-ref", BRANCHES + NORTH, where="elsewhere"), b"")
        # An https address is no exception. Nothing listens at this one, on this machine.
        address = "https://127.0.0.1:1/both/record.git"
        self.settings(f'[url "{self.elsewhere}"]\n insteadOf = {address}\n pushInsteadOf = {address}\n'
                      '[http]\n followRedirects = true\n[http "https://127.0.0.1:1/"]\n followRedirects = true\n')
        carrier = GitCarrier(address, self.top / "https" / "clone", PAIR)
        self.says("no_remote", None, carrier.fetch, NORTH, ANY)
        tip = carrier.build(None, {FIRST: LINE})
        self.says("no_remote", None, carrier.push, NORTH, tip, None, False)
        self.assertEqual(self.git("for-each-ref", BRANCHES + NORTH, where="elsewhere"), b"")
        self.assertNotIn("followredirects", str(carrier._sign_in()).lower())

    def test_the_credential_helper_of_the_person_still_answers(self):
        # Two helpers, one of them for this host alone, in an included file: git itself reads them all.
        helper = self.script(self.home / "helper", 'echo username=invented; echo "password=$1"')
        (self.home / "more").write_text(f'[credential "https://git.example.org"]\n helper = {helper} right\n'
                                        "[http]\n proxy = \n sslCAInfo = /invented/ca.pem\n")
        self.settings('[credential]\n helper = ""\n[credential "https://other.example.org"]\n'
                      f" helper = {helper} wrong\n[include]\n path = more\n")
        carrier = self.carrier()
        carrier.fetch(NORTH, ANY)
        answer = subprocess.run(["git", "credential", "fill"], capture_output=True, check=True,
                                input=b"protocol=https\nhost=git.example.org\n\n", env=carrier._environment("push"),
                                cwd=self.top).stdout
        self.assertIn(b"username=invented\npassword=right\n", answer)
        self.assertIn(("http.sslcainfo", "/invented/ca.pem"), carrier._sign_in())

    def test_every_word_fits_into_a_report(self):
        words = [detail for _, _, detail in carrier_git.FAILURES if detail] + list(carrier_git.LARGE.values())
        self.assertFalse([word for word in words if not records.STATUS_DETAIL.fullmatch(word)])
        self.assertLessEqual({result for _, result, _ in carrier_git.FAILURES}, set(records.CARRIER_RESULTS))

    def test_the_environment_keeps_the_sign_in_and_nothing_else_of_git(self):
        trace, seen, real = self.top / "trace", {}, subprocess.Popen
        extra = {"GIT_DIR": str(self.maker), "GIT_INDEX_FILE": str(self.top / "other"), "GIT_TRACE": str(trace),
                 "GIT_OBJECT_DIRECTORY": str(self.maker / "objects"), "GIT_ALLOW_PROTOCOL": "none",
                 "GIT_CONFIG_PARAMETERS": "'protocol.allow'='always'"}

        def popen(words, **options):
            seen[next(verb for verb in ("init", "config", "push", "commit-tree", "x") if verb in (*words, "x"))] \
                = options["env"]
            return real(words, **options)
        with patch.dict(os.environ, {**extra, "GIT_SSH_COMMAND": str(self.home / "ssh"), "SSH_AUTH_SOCK": "agent",
                                     "GIT_TERMINAL_PROMPT": "1"}), \
                patch.object(carrier_git.subprocess, "Popen", side_effect=popen):
            self.publish(self.carrier(), {FIRST: LINE})
        for row, environment in seen.items():
            self.assertFalse(set(extra) & set(environment) - ({"GIT_INDEX_FILE"} if row == "x" else set()), row)
        self.assertFalse(trace.exists())
        push = seen["push"]
        self.assertEqual((push["GIT_SSH_COMMAND"], push["SSH_AUTH_SOCK"], push["GIT_TERMINAL_PROMPT"]),
                         (str(self.home / "ssh"), "agent", "0"))
        self.assertNotIn("GIT_SSH_COMMAND", seen["commit-tree"])
        self.assertEqual(self.files(), {FIRST: LINE})


class OptionTests(GitCase):
    """What the design marks "from memory", proved on the installed git."""

    def test_no_hook_runs(self):
        marker, carrier = self.top / "ran", self.carrier()
        tip = self.publish(carrier, {FIRST: LINE})
        for name in ("pre-push", "reference-transaction", "post-index-change"):
            # The bare repository at the other end is on this machine too: only what runs in the clone counts.
            self.script(self.home / "hooks" / name,
                        f'case $GIT_DIR$(pwd) in *{self.top / "north"}*) echo {name} >> {marker};; esac')
        self.settings(f"[core]\n hooksPath = {self.home / 'hooks'}\n")
        self.git("--git-dir", str(carrier.clone), "update-ref", "refs/parlor/x", tip, where=None)
        self.assertEqual(set(marker.read_text().split()), {"reference-transaction"})    # they do run without it
        marker.unlink()
        self.branch([("100644", FIRST, LINE)])
        carrier.fetch(NORTH, ANY)
        self.publish(carrier, {SECOND: LINE}, tip)
        self.assertFalse(marker.exists())

    def test_no_tag_comes_along(self):
        commit = self.branch([("100644", FIRST, LINE)])
        self.git("tag", "-a", "v9", "-m", "x", commit)
        self.git("push", "-q", str(self.remote), "v9")
        carrier = self.carrier()
        self.assertEqual(carrier.fetch(NORTH, ANY), {SOUTH: commit})
        self.assertFalse(any((carrier.clone / "refs/tags").rglob("*")))

    def test_no_tag_goes_out(self):
        self.settings("[push]\n followTags = true\n")
        carrier = self.carrier()
        tip = self.publish(carrier, {FIRST: LINE})
        self.git("--git-dir", str(carrier.clone), "tag", "-a", "v9", "-m", "x", tip, where=None)
        self.publish(carrier, {SECOND: LINE}, tip)
        self.assertEqual(self.git("tag", where="remote"), b"")

    def test_a_link_becomes_a_plain_file(self):
        self.branch([("120000", "link", b"/etc/hostname")], name="refs/heads/main")
        work = self.top / "work"
        self.git("-c", "core.symlinks=false", "clone", "-q", str(self.remote), str(work), where=None)
        self.assertFalse((work / "link").is_symlink())
        self.assertEqual((work / "link").read_bytes(), b"/etc/hostname")

    def test_no_submodule_is_fetched(self):
        inner, outer, work = (self.top / name for name in ("inner", "outer", "work"))
        self.git("init", "-q", str(inner), where=None)
        self.git("-C", str(inner), "commit", "-q", "--allow-empty", "-m", "one", where=None)
        self.git("init", "-q", str(outer), where=None)
        self.git("-C", str(outer), "submodule", "--quiet", "add", str(inner), "sub", where=None)
        self.git("-C", str(outer), "commit", "-q", "-m", "one", where=None)
        self.git("clone", "-q", "--recurse-submodules", str(outer), str(work), where=None)
        self.git("-C", str(inner), "commit", "-q", "--allow-empty", "-m", "two", where=None)
        self.git("-C", str(outer / "sub"), "pull", "-q", where=None)
        self.git("-C", str(outer), "commit", "-q", "-a", "-m", "two", where=None)
        self.settings("[fetch]\n recurseSubmodules = true\n")
        new = self.git("-C", str(inner), "rev-parse", "HEAD", where=None).decode().strip()

        def has():
            return subprocess.run(["git", "-C", str(work / "sub"), "cat-file", "-e", new],
                                  capture_output=True).returncode == 0
        self.git("-C", str(work), "-c", "submodule.recurse=false", "fetch", "-q", "--no-recurse-submodules",
                 where=None)
        self.assertFalse(has())
        self.git("-C", str(work), "fetch", "-q", "--recurse-submodules=yes", where=None)
        self.assertTrue(has())      # so the option above made the difference


@unittest.skipIf(loop is None, "carrier.py is not built in this checkout")
class LoopCase(GitCase):
    def setUp(self):
        super().setUp()
        self.now, self.sites = 0, fakes.two_sites()
        for site in self.sites:
            site.repository = URL
        self.servers = [fakes.StandInServer(site, self.top / f"{site.site_slug}.sock") for site in self.sites]
        for server in self.servers:
            server.start()
            self.addCleanup(server.stop)
        self.loops = [self.loop(n) for n in (0, 1)]

    def turn(self, *expected):
        self.now += records.FETCH_QUIET_SECONDS
        self.assertEqual(tuple(each.once() for each in self.loops), expected or ("ok", "ok"))

    def loop(self, n):
        return loop.Loop(self.servers[n].path, self.top / f"state{n}", GitCarrier,
                         clock=lambda: fakes.NOW + self.now, ticks=lambda: self.now)


class LoopTests(LoopCase):
    """With the real loop: two stand-in servers talk through one repository."""

    def test_a_stop_of_the_setup_try_holds_the_loop_until_the_owner_clears_it(self):
        north, path = self.sites[0], self.top / "state0"
        north.outbox.add("hello")
        self.turn()
        tip = self.tip()
        self.loops[0] = self.loop(0)
        self.branch([("100644", FIRST, b"strange")], site=NORTH)
        carrier = GitCarrier(URL, path / f"{PAIR}.clone", PAIR)
        self.says("habit_broken", "own_branch", carrier.setup_check, NORTH, SOUTH, loop.Journal(path, PAIR), 0)
        carrier.close()
        self.assertEqual(self.loops[0].once(), "habit_broken")
        self.git("update-ref", BRANCHES + NORTH, tip, where="remote")
        self.loops[0] = self.loop(0)
        self.turn("habit_broken", "ok")
        north.outbox.resume += 1
        north.outbox.rewrite += 1
        self.turn()

    def goes_again(self, seen_late, limit):
        """A strange commit on the own branch that somebody takes back at once, while the partner's new commit
        forces a transfer. A new process makes no fetch and no push either."""
        north = self.sites[0]
        north.outbox.add("hello")
        self.turn()
        self.turn()
        tip = self.tip()
        self.branch([("100644", FIRST, os.urandom(400_000))])
        strange = self.branch([("100644", FIRST, b"strange")], site=NORTH)
        if seen_late:
            self.git("update-ref", BRANCHES + NORTH, tip, where="remote")
        self.now += records.FETCH_QUIET_SECONDS
        with patch.object(records, "FETCH_PACK_BYTES", limit), self.moved(NORTH, strange):
            self.assertEqual(self.loops[0].once(), "habit_broken")
        self.git("update-ref", BRANCHES + NORTH, tip, where="remote")
        north.outbox.add("message")
        self.loops[0] = self.loop(0)
        self.now += records.FETCH_QUIET_SECONDS
        with patch.object(GitCarrier, "_git", side_effect=AssertionError("git ran")):
            self.assertEqual(self.loops[0].once(), "habit_broken")
        self.assertEqual(self.tip(), tip)

    def test_a_strange_commit_before_a_failed_transfer_stops_the_loop(self):
        self.goes_again(False, 100_000)

    def test_a_strange_commit_after_the_look_stops_the_loop(self):
        self.goes_again(True, records.FETCH_PACK_BYTES)

    def test_a_running_loop_and_a_setup_try_exclude_each_other(self):
        path = self.top / "state0"
        self.turn()
        carrier = GitCarrier(URL, path / f"{PAIR}.clone", PAIR)
        self.says("error", "busy", carrier.hold)
        self.loops[0] = self.loop(0)
        carrier.hold()
        self.turn("error", "ok")
        carrier.close()
        self.turn()

    def test_a_refused_rewrite_and_a_strange_commit_are_reported(self):
        north = self.sites[0]
        self.script(self.remote / "hooks/pre-receive", ONLY_FORWARD)
        north.outbox.add("hello")
        north.outbox.add("message")
        self.turn()
        north.retention.remove(2)
        self.turn("force_refused", "ok")
        self.assertEqual((north.reports[-1]["push"]["result"], north.reports[-1]["rewrite_supported"]),
                         ("force_refused", False))
        north.outbox.add("message")
        self.turn()
        self.assertEqual(north.outbox.rows[-1]["state"], "published")
        (self.remote / "hooks/pre-receive").unlink()
        # Somebody else's commit, with the same files: only the tip tells.
        second = self.carrier("elsewhere")
        strange = self.publish(second, self.files(), second.fetch(NORTH, ANY)[NORTH])
        self.turn("habit_broken", "ok")
        self.loops[0] = self.loop(0)
        self.turn("habit_broken", "ok")
        self.assertEqual((north.reports[-1]["fetch"]["result"], self.tip()), ("habit_broken", strange))
        north.outbox.resume += 1
        north.outbox.rewrite += 1
        self.turn()
        self.assertEqual(len(b"".join(self.files().values()).splitlines()), 3)


if __name__ == "__main__":
    unittest.main()
