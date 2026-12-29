"""The git carrier (docs/designs/v05-exchange-room.md, section 7, task 16), on the installed `git`.

Every repository is a bare one in a temporary folder, with its own home and its own settings of git. The carrier
gets an ssh address, and the settings of the test home name the ssh program, as a person's may: a script that
opens the local folder and no connection. The same settings always hold what must not act: rewrites of the address
to another repository, and another protocol that is open.
"""

import errno
import fcntl
import gc
import importlib
import io
import json
import os
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import DEFAULT, patch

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
    loop = None                 # another task builds it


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


class CommandTests(GitCase):
    """C1.3: every call is a row of the table, and it reaches one place."""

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


class FetchTests(GitCase):
    """C3.4, F6 and F38: what is on the partner's branch."""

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
    """The own branch: F3, F33, F37, F39 and F43."""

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

    def test_a_rewrite_takes_the_old_text_out_of_the_clone(self):
        """Also when the reply of the push was lost, and the look after it failed too."""
        real = GitCarrier._git
        for lost in ((), ("push",), ("push", "look")):
            def git(carrier, row, *more, lost=lost, **values):
                answer = real(carrier, row, *more, **values)
                if row in lost:
                    raise CarrierError("timeout")
                return answer
            with self.subTest(lost=lost):
                carrier = self.carrier()
                self.publish(carrier, {FIRST: b"0" * 64 + b" a line to remove\n"}, self.tip(), force=True)
                old = carrier.fetch(NORTH, ANY)[NORTH]
                self.assertTrue(carrier.has(old))
                new = carrier.build(None, {FIRST: LINE})
                with patch.object(GitCarrier, "_git", git):
                    if "look" in lost:
                        self.says("timeout", None, carrier.push, NORTH, new, old, True)
                    else:
                        carrier.push(NORTH, new, old, True)
                self.assertEqual(carrier.fetch(NORTH, {new}), {NORTH: new})
                self.assertFalse(carrier.has(old))
                kept = self.git("cat-file", "--batch", "--batch-all-objects", where=None,
                                env={"GIT_DIR": str(carrier.clone)})
                self.assertNotIn(b"a line to remove", kept)
                self.assertEqual(carrier.read(new, FIRST), LINE)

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
                        FetchTests.moved(self, NORTH, strange):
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


@unittest.skipIf(loop is None, "carrier.py is not built in this checkout")
class LoopTests(GitCase):
    """With the real loop: two stand-in servers talk through one repository."""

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

    def loop(self, n):
        return loop.Loop(self.servers[n].path, self.top / f"state{n}", GitCarrier,
                         clock=lambda: fakes.NOW + self.now, ticks=lambda: self.now)

    def turn(self, *expected):
        self.now += records.FETCH_QUIET_SECONDS
        self.assertEqual(tuple(each.once() for each in self.loops), expected or ("ok", "ok"))

    def test_messages_cross_after_a_setup_try_and_a_rewrite_removes(self):
        north, south = self.sites
        path = self.top / "state0"
        carrier = GitCarrier(URL, path / f"{PAIR}.clone", PAIR)
        self.assertEqual(carrier.setup_check(NORTH, SOUTH, loop.Journal(path, PAIR), 0), ("ok", "pending", "ok"))
        for site in self.sites:
            for name in ("hello", "roster", "message"):
                site.outbox.add(name)
        carrier.close()
        self.turn()
        self.turn()
        self.assertEqual([len(site.messages) for site in self.sites], [1, 1])
        self.assertEqual({row["state"] for site in self.sites for row in site.outbox.rows}, {"published"})
        north.outbox.add("message", body="a line to remove")
        self.turn()
        self.assertIn(b"a line to remove", b"".join(self.files().values()))
        north.retention.remove(4)
        self.turn()
        self.assertNotIn(b"a line to remove", b"".join(self.files().values()))
        self.assertEqual((len(self.history()), north.outbox.rewritten), (1, 1))

    def test_only_the_clones_of_ended_pairings_go(self):
        """Each under its own lock. What is held, linked, or not the carrier's own stays, and so does each journal."""
        state, own = self.top / "state0", self.top / "state0" / f"{PAIR}.clone"
        self.turn()
        for name in ("1", "2"):
            made = GitCarrier(URL, state / f"{name * 16}.clone", name * 16)
            made._ready()
            if name == "1":
                made.close()                    # and the other one is held
            (state / f"{name * 16}.json").write_text("{}")
        for folder in (state / f"{'3' * 16}.clone", state / "note.clone", self.top / "elsewhere"):
            folder.mkdir()
            (folder / "note.txt").write_text("not of a carrier")
        links = {state / f"{'4' * 16}.clone": self.top / "elsewhere", state / f"{'5' * 16}.clone": own}
        for link, target in links.items():
            link.symlink_to(target)
        before = {path.name for path in state.iterdir()}
        inode = (own / "clone").stat().st_ino
        self.sites[0].outbox.add("hello")
        with patch("sys.stderr", io.StringIO()):
            self.turn()
        self.assertEqual(before - {path.name for path in state.iterdir()}, {f"{'1' * 16}.clone"})
        self.assertEqual((own / "clone").stat().st_ino, inode)
        for folder in (f"{'3' * 16}.clone", "note.clone", "../elsewhere"):
            self.assertEqual([path.name for path in (state / folder).iterdir()], ["note.txt"])
        made.close()                            # let go, and the same process of the loop tries again
        with patch("sys.stderr", io.StringIO()):
            self.turn()
        self.assertFalse((state / f"{'2' * 16}.clone").exists())
        # An answer of the server that is old by now: the pairing of today keeps its copy, also when nobody holds it.
        need = self.loops[0]._need()
        self.loops[0].carrier = self.loops[0].opened = None
        with patch("sys.stderr", io.StringIO()):
            self.loops[0]._remove_ended({**need, "pair": "9" * 16})
            self.loops[0]._remove_ended({**need, "state": "cut"})
        self.assertEqual((own / "clone").stat().st_ino, inode)
        self.sites[0].state = "cut"
        with patch("sys.stderr", io.StringIO()):
            self.turn("cut", "ok")
        self.assertEqual({path.name for path in state.glob("*.clone") if not path.is_symlink()},
                         {f"{'3' * 16}.clone", "note.clone"})
        self.assertEqual({path.name for path in state.glob("*.json")},
                         {f"{pair}.json" for pair in ("1" * 16, "2" * 16, PAIR)})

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
        with patch.object(records, "FETCH_PACK_BYTES", limit), FetchTests.moved(self, NORTH, strange):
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
