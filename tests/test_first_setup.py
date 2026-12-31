import contextlib
import io
import json
import os
import shlex
import socket
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import config_store
from parlor_room.first_setup import new_config
from parlor_room.main import main
from parlor_room.server import Server
from parlor_room.sessions import Settings


def run(*argv):
    """Run the command line; return its exit code, standard output and standard error."""
    out, err = io.StringIO(), io.StringIO()
    code = 0
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            main(list(map(str, argv)))
        except SystemExit as exc:
            code = exc.code
    return code, out.getvalue(), err.getvalue()


def without_audit_time(result):
    """A run result with the value of "time" out of every audit line, so two runs of one command that differ
    only by the clock compare equal. Other lines stay exactly as they were."""
    code, out, err = result

    def clean(text):
        cleaned = []
        for line in text.splitlines(keepends=True):
            end = line.endswith("\n")
            try:
                record = json.loads(line)
            except ValueError:
                record = None
            if isinstance(record, dict) and "time" in record:
                record = {key: value for key, value in record.items() if key != "time"}
                line = json.dumps(record, separators=(",", ":")) + ("\n" if end else "")
            cleaned.append(line)
        return "".join(cleaned)

    return code, clean(out), clean(err)


def name_of(uid):
    """The name the check prints for an account, as it finds one on this host."""
    try:
        import pwd  # Not on Windows, where the warning line is never printed.
        return pwd.getpwuid(uid).pw_name
    except (ImportError, KeyError):  # An account of a container can have no name.
        return str(uid)


class FirstSetupTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.path = self.root / "config.json"
        self.backup = config_store.last_good_path(self.path)

    def existing(self):
        """A working configuration with invented sessions, labels and grants, as an owner would have it."""
        access = self.root / "keep"
        access.mkdir(mode=0o700)
        config = {"schema": 1, "site": {"name": "Workshop", "time_zone": "UTC"}, "binds": ["127.0.0.1"],
                  "port": 8450, "clients": ["127.0.0.1/32"], "hosts": ["127.0.0.1:8450"],
                  "access_file": str(access / "access.json"), "enrollment_uid": 4242,
                  "sessions": [{"id": "helper-one", "label": "First helper", "provider": "claude",
                                "transcript": "/nonexistent/one.jsonl", "send": True,
                                "input_socket": "/nonexistent/in", "input_uid": 4243},
                               {"id": "helper-two", "label": "Second helper", "provider": "gemini",
                                "transcript": "/nonexistent/two.jsonl"}]}
        self.path.write_text(json.dumps(config))
        return config

    def test_without_audit_time_takes_only_the_clock_out_of_the_lines(self):
        def record(when):
            return json.dumps({"time": when, "action": "check", "result": "accepted"}, separators=(",", ":")) + "\n"
        # (the two outputs, whether they compare equal once the time is out)
        table = ((record("2026-12-22T15:17:18+00:00"), record("2026-12-22T15:17:18+00:00"), True),
                 (record("2026-12-22T15:17:18+00:00"), record("2026-12-22T15:17:19+00:00"), True),
                 ("plain line\n", "plain line\n", True),
                 ("", "", True),
                 ('{"count":2}\n', '{"count":2}\n', True),
                 ('{"time":"1","count":2}\n', '{"count":2}\n', True),
                 ('{"time":"x"}\n', '{"count":2}\n', False))
        for first, second, equal in table:
            with self.subTest(first=first, second=second):
                self.assertEqual(without_audit_time((0, "", first)) == without_audit_time((0, "", second)), equal)
        # A dict line without a time stays exactly as it was, so a spaced form is never re-dumped into a compact one.
        kept = '{"count": 2}\n'
        self.assertEqual(without_audit_time((0, "", kept))[2], kept)

    def test_first_setup_writes_a_working_site_with_no_sessions(self):
        code, out, _ = run("setup", self.path, "--name", "Back office", "--time-zone", "America/Chicago",
                           "--theme", "dark", "--port", 8451)
        self.assertEqual(code, 0)
        config = json.loads(self.path.read_text())
        self.assertEqual(config["sessions"], [])
        self.assertEqual(config["site"]["name"], "Back office")
        self.assertEqual(config["site"]["display"]["theme"], "dark")
        self.assertEqual(config["hosts"], ["127.0.0.1:8451", "parlor.localhost:8451"])
        self.assertIn("http://parlor.localhost:8451", out)
        settings = Settings(config)
        self.assertEqual((settings.sessions, settings.site.time_zone), ({}, "America/Chicago"))
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        access_folder = Path(config["access_file"]).parent
        self.assertEqual(stat.S_IMODE(access_folder.stat().st_mode), 0o700)
        self.assertIn("Owner access: ready", out)
        self.assertIn("No agents yet", out)
        self.assertFalse(self.backup.exists(), "a new site has no earlier copy to keep")

    def test_refused_first_setup_leaves_the_empty_state(self):
        code, _, err = run("setup", self.path, "--time-zone", "Mars/Olympus")
        self.assertEqual(code, 1)
        self.assertIn("IANA", err)
        self.assertFalse(self.path.exists())
        self.assertEqual([path.name for path in self.root.iterdir()], [], "no temporary or partial file stays")

    def test_reopened_setup_changes_only_site_fields(self):
        original = self.existing()
        code, _, _ = run("setup", self.path, "--name", "Workshop two", "--text-size", "large")
        self.assertEqual(code, 0)
        config = json.loads(self.path.read_text())
        self.assertEqual(config["site"], {"name": "Workshop two", "time_zone": "UTC",
                                          "display": {"text_size": "large"}})
        for field in ("sessions", "binds", "port", "hosts", "clients", "access_file", "enrollment_uid"):
            self.assertEqual(config[field], original[field], field)
        self.assertEqual(json.loads(self.backup.read_text()), original)

    def test_reopened_setup_upgrades_a_legacy_file_and_keeps_sessions(self):
        original = self.existing()
        legacy = {key: value for key, value in original.items() if key not in ("schema", "site")}
        self.path.write_text(json.dumps(legacy))
        self.assertEqual(run("setup", self.path, "--name", "Upgraded")[0], 0)
        config = json.loads(self.path.read_text())
        self.assertEqual((config["schema"], config["site"]["name"]), (1, "Upgraded"))
        self.assertEqual(config["sessions"], original["sessions"])

    def test_refused_change_writes_nothing(self):
        self.existing()
        before = self.path.read_bytes()
        code, _, err = run("setup", self.path, "--name", " padded ")
        self.assertEqual(code, 1)
        self.assertIn("site name", err)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertFalse(self.backup.exists())

    def test_setup_will_not_replace_a_refused_file(self):
        self.path.write_text("{ not json")
        code, _, err = run("setup", self.path, "--name", "Fresh")
        self.assertEqual(code, 1)
        self.assertIn("parlor-room check", err)
        self.assertEqual(self.path.read_text(), "{ not json")

    def test_missing_field_is_a_refusal_not_a_crash(self):
        config = self.existing()
        del config["port"]
        self.path.write_text(json.dumps(config))
        for argv in (("check", self.path), ("setup", self.path, "--name", "x"), ("serve", self.path)):
            with self.subTest(command=argv[0]):
                code, _, err = run(*argv)
                self.assertEqual(code, 1)
                self.assertIn("'port'", err)

    def test_serve_names_a_busy_port_and_closes_what_it_opened(self):
        binds = ["127.0.0.1", "127.0.0.2"]
        for name, busy, other in (("the first bind", *binds), ("the second bind", *reversed(binds))):
            with self.subTest(name), socket.socket() as holder:
                holder.bind((busy, 0))
                holder.listen()
                port = holder.getsockname()[1]
                # The space proves that the command can be pasted into a shell.
                path = self.root / name / "config.json"
                path.parent.mkdir(mode=0o700)
                code, _, err = run("setup", path, "--port", port)
                self.assertEqual(code, 0, err)
                path.write_text(json.dumps({**json.loads(path.read_text()), "binds": binds}))
                served = []
                with patch.object(Server, "serve_forever", lambda server, *_: served.append(server)):
                    code, _, err = run("serve", path)
                self.assertNotIn(code, (0, None))
                self.assertEqual(served, [])
                command = f"parlor-room doctor {shlex.quote(str(path))}"
                lines = [line for line in err.splitlines() if command in line]
                self.assertEqual(len(lines), 1, err)
                self.assertIn(str(port), lines[0].replace(command, ""))
                with socket.socket() as again:
                    again.bind((other, port))  # Fails while a listener of the refused start is still open.

    def test_check_reports_a_valid_file_and_each_session(self):
        self.existing()
        code, out, _ = run("check", self.path)
        self.assertEqual(code, 0)
        self.assertIn('Valid: site "Workshop", 2 session(s)', out)
        self.assertIn("Session helper-one (claude):", out)
        self.assertIn("Session helper-two (gemini):", out)

    @unittest.skipIf(os.name == "nt", "a Windows host runs no room")
    def test_check_says_what_the_rooms_of_a_site_need(self):
        site = {**self.existing(), "sessions": []}
        example = str(Path(site["access_file"]).parent / "agents.sock")
        grant = {"registrations": [{"uid": 4243, "dir": str(self.root / "links"), "providers": ["claude"],
                                    "roots": [str(self.root)]}]}
        room = {"rooms": [{"id": "desk", "label": "Desk", "database": str(self.root / "desk.sqlite3"),
                           "member_socket": str(self.root / "desk.sock"), "members": []}]}
        self.path.write_text(json.dumps(site))
        before = run("check", self.path)[1].splitlines()
        # What is added to the site, and the words of the one line more; None is no line.
        for name, added, words in (("nothing", {}, None),
                                   ("registrations only", grant, ('"agent_socket"', example)),
                                   ("the key as the line shows it", {**grant, "agent_socket": example}, None),
                                   ("a group room", {**grant, **room}, ('"Desk"', "page"))):
            with self.subTest(name):
                self.path.write_text(json.dumps({**site, **added}))
                code, out, err = run("check", self.path)
                self.assertEqual(code, 0, err)
                more = [line for line in out.splitlines() if line not in before]
                self.assertEqual(len(more), 0 if words is None else 1, out)
                for word in words or ():
                    self.assertIn(word, more[0])

    def test_check_names_an_unready_access_folder(self):
        config = self.existing()
        os.chmod(Path(config["access_file"]).parent, 0o755)
        self.assertIn("Owner access: not ready", run("check", self.path)[1])

    @unittest.skipIf(os.name == "nt", "a Windows host has no file modes to open")
    def test_check_warns_when_another_account_can_write_the_configuration(self):
        """One table of cases: the check still says Valid and exits 0, and the one line gives the exact command."""
        self.existing()
        text = self.path.read_text()
        shared = self.root / "shared"
        shared.mkdir()
        (shared / "config.json").write_text(text)
        spaced = self.root / "my configs"
        spaced.mkdir()
        (spaced / "config.json").write_text(text)
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "config.json").write_text(text)
        os.chmod(elsewhere, 0o777)
        links = self.root / "links"
        links.mkdir()
        os.symlink(elsewhere / "config.json", links / "config.json")

        def warning(folder):
            return (f"Warning: {folder} can be written by another account. "
                    f"Close it: chmod go-w {shlex.quote(str(folder))}")

        before = os.getcwd()
        os.chdir(shared)
        try:
            here = Path(os.getcwd())
            # (what, the path, the mode of the file, the mode of its folder, the exit status, the one line)
            table = (("a file of 0600", self.path, 0o600, 0o700, 0, None),
                     ("a file of 0644", self.path, 0o644, 0o700, 0, None),
                     ("a file of 0664", self.path, 0o664, 0o700, 0, warning(self.path)),
                     ("a file of 0666", self.path, 0o666, 0o700, 1, None),
                     ("a folder of 0775", shared / "config.json", 0o600, 0o775, 0, warning(shared)),
                     ("an open folder", shared / "config.json", 0o600, 0o777, 0, warning(shared)),
                     ("an open folder with the sticky bit", shared / "config.json", 0o600, 0o1777, 0, None),
                     ("a path with a space", spaced / "config.json", 0o600, 0o777, 0, warning(spaced)),
                     ("a link into an open folder", links / "config.json", 0o600, 0o700, 0,
                      warning(Path(os.path.realpath(elsewhere)))),
                     ("a relative path in an open folder", "config.json", 0o600, 0o777, 0, warning(here)))
            for name, path, file_mode, folder_mode, status, line in table:
                with self.subTest(name):
                    os.chmod(path, file_mode)
                    os.chmod(Path(path).parent, folder_mode)
                    code, out, err = run("check", path)
                    self.assertEqual(code, status, err)
                    if status:
                        # A file that every account can write is refused before any warning: `serve` refuses it too.
                        self.assertIn("chmod o-w", err)
                        self.assertEqual(out, "")
                        continue
                    self.assertIn("Valid", out.splitlines()[0])
                    # The whole line, so a wrong command, a glued period or an unquoted path fails here.
                    self.assertEqual([found for found in out.splitlines() if found.startswith("Warning")],
                                     [] if line is None else [line], out)
        finally:
            os.chdir(before)
            os.chmod(shared, 0o700)

    @unittest.skipIf(os.name == "nt" or not os.geteuid(), "an unprivileged account must own the file")
    def test_check_names_the_owner_of_a_file_of_another_account(self):
        """As root the line names the owner and gives no chown; as another account it gives the chown and the chmod."""
        self.existing()
        os.chmod(self.path, 0o664)
        owner, other = name_of(self.path.stat().st_uid), os.geteuid() + 1
        file_command, folder_command = shlex.quote(str(self.path)), shlex.quote(str(self.root))
        belongs = (f"{self.path} belongs to {owner}; {self.path} can be written by another account; "
                   f"{self.root} belongs to {owner}")
        table = ((0, f"chmod go-w {file_command}"),
                 (other, f"chown {name_of(other)} {file_command}; chmod go-w {file_command}; "
                         f"chown {name_of(other)} {folder_command}"))
        for uid, closes in table:
            with self.subTest(uid=uid):
                with patch("os.geteuid", return_value=uid):
                    code, out, err = run("check", self.path)
                self.assertEqual(code, 0, err)
                self.assertEqual([line for line in out.splitlines() if line.startswith("Warning")],
                                 [f"Warning: {belongs}. Close it: {closes}"], out)

    def test_failed_edit_is_recovered_from_the_last_good_copy(self):
        self.existing()
        self.assertEqual(run("setup", self.path, "--name", "Good edit")[0], 0)
        good = self.path.read_text()
        self.path.write_text(good.replace('"port": 8450', '"port": "eighty"'))
        code, _, err = run("serve", self.path)
        self.assertEqual(code, 1)
        self.assertIn("parlor-room check", err)
        code, _, err = run("check", self.path)
        self.assertEqual(code, 1)
        self.assertIn("--restore", err)
        code, out, _ = run("check", self.path, "--restore")
        self.assertEqual(code, 0)
        self.assertIn('site "Workshop"', out, "the copy kept is the one before the last save")
        self.assertIn('"eighty"', config_store.failed_path(self.path).read_text())
        self.assertEqual(run("check", self.path)[0], 0)

    def test_a_recovery_hint_for_a_path_with_a_space_or_an_apostrophe_runs_as_shown(self):
        """One table of like cases: each hint names the site path for a shell. Split the command the hint shows
        as a shell splits a line, run it, and the original site comes back."""
        table = (("a space", "my configs"), ("an apostrophe", "agent's configs"))
        for name, folder in table:
            with self.subTest(name):
                path = self.root / folder / "config.json"
                path.parent.mkdir(mode=0o700)
                access = path.parent / "keep"
                access.mkdir(mode=0o700)
                original = {"schema": 1, "site": {"name": "Workshop", "time_zone": "UTC"}, "binds": ["127.0.0.1"],
                            "port": 8450, "clients": ["127.0.0.1/32"], "hosts": ["127.0.0.1:8450"],
                            "access_file": str(access / "access.json"), "sessions": []}
                path.write_text(json.dumps(original))
                # A save keeps the valid file above as the recovery copy; then a bad edit breaks the file.
                self.assertEqual(run("setup", path, "--name", "Good edit")[0], 0)
                path.write_text("{ broken")

                def suggested(text, marker):
                    """The command a hint shows, split as a shell splits the line that holds it."""
                    line = next(line for line in text.splitlines() if marker in line)
                    words = shlex.split(line.split(marker, 1)[1])
                    self.assertEqual(words[0], "parlor-room", text)
                    return words

                # `serve` refuses the broken file and names the check that can look at it.
                code, _, err = run("serve", path)
                self.assertEqual(code, 1)
                check = suggested(err, "Run: ")
                self.assertEqual(check, ["parlor-room", "check", str(path)], err)
                code, _, err = run(*check[1:])
                self.assertEqual(code, 1)
                restore = suggested(err, "A last good copy exists: ")
                self.assertEqual(restore, ["parlor-room", "check", str(path), "--restore"], err)
                code, out, err = run(*restore[1:])
                self.assertEqual(code, 0, err)
                self.assertIn('site "Workshop"', out)
                self.assertEqual(json.loads(path.read_text()), original)
                # A refused setup names the same check, and the same way back to the original site.
                path.write_text("{ broken")
                code, _, err = run("setup", path, "--name", "Fresh")
                self.assertEqual(code, 1)
                check = suggested(err, "Run: ")
                self.assertEqual(check, ["parlor-room", "check", str(path)], err)
                code, _, err = run(*check[1:])
                self.assertEqual(code, 1)
                restore = suggested(err, "A last good copy exists: ")
                self.assertEqual(restore, ["parlor-room", "check", str(path), "--restore"], err)
                code, _, err = run(*restore[1:])
                self.assertEqual(code, 0, err)
                self.assertEqual(json.loads(path.read_text()), original)

    def test_restore_without_a_valid_copy_changes_nothing(self):
        self.path.write_text("[]")
        self.backup.write_text("{ broken")
        code, _, err = run("check", self.path, "--restore")
        self.assertEqual(code, 1)
        self.assertIn("No valid recovery copy", err)
        self.assertEqual(self.path.read_text(), "[]")

    def test_a_refused_current_file_never_becomes_the_recovery_copy(self):
        config = self.existing()
        self.backup.write_text(json.dumps(config))
        self.path.write_text("{ broken")
        config["site"]["name"] = "Repaired"
        config_store.save_config(self.path, config, Settings)
        self.assertEqual(json.loads(self.backup.read_text())["site"]["name"], "Workshop")
        self.assertEqual(json.loads(self.path.read_text())["site"]["name"], "Repaired")


class NoArgumentTests(unittest.TestCase):
    """The commands with no path, in an invented home folder."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.home)}))
        for name in ("XDG_CONFIG_HOME", "XDG_RUNTIME_DIR", "PARLOR_ROOM_HOME"):
            os.environ.pop(name, None)
        self.site = self.home / ".config" / "parlor-room" / "site.json"

    def test_no_site_yet(self):
        for command in ("serve", "key", "enroll-device", "check"):
            with self.subTest(command):
                self.assertEqual(run(command), (1, "", "No site yet. Run: parlor-room setup\n"))
        self.assertEqual(run("setup", "--time-zone", "Mars/Olympus")[0], 1)
        self.assertEqual(list(self.home.iterdir()), [], "a refusal makes no folder")

    def test_setup_check_and_serve_use_the_default_place(self):
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        code, _, err = run("setup", "--name", "Juniper", "--port", port)
        self.assertEqual(code, 0, err)
        self.assertEqual(stat.S_IMODE(self.site.parent.stat().st_mode), 0o700)
        self.assertEqual(run("setup", "--name", "Pebble")[0], 0)
        self.assertEqual(json.loads(self.site.read_text())["site"]["name"], "Pebble")
        # The audit lines hold the time to the second; they differ when a second passes between the two runs.
        self.assertEqual(without_audit_time(run("check")), without_audit_time(run("check", self.site)))
        served = []
        with patch.object(Server, "serve_forever", lambda server, *_: served.append(server.server_address[1])):
            self.assertEqual([run("serve")[0], run("serve", self.site)[0]], [0, 0])
        self.assertEqual(served, [port, port])

    def test_setup_renames_the_existing_configuration(self):
        self.site.parent.mkdir(mode=0o700, parents=True)
        legacy = self.site.with_name("config.json")
        for path, unused in ((legacy, self.site), (self.site, legacy)):
            with self.subTest(path=path.name), contextlib.ExitStack() as cleanup:
                cleanup.callback(path.unlink, missing_ok=True)
                cleanup.callback(unused.unlink, missing_ok=True)
                original = new_config(path, 8447, None)
                path.write_text(json.dumps(original))
                self.assertEqual(run("setup", "--name", "Workshop")[0], 0)
                original["site"]["name"] = "Workshop"
                self.assertEqual(json.loads(path.read_text()), original)
                self.assertFalse(unused.exists())

    @unittest.skipUnless(os.name == "posix" and os.geteuid() != 0, "requires a non-root POSIX account")
    def test_setup_with_options_can_link_an_agent_at_the_default_site(self):
        from parlor_room.onboard import join

        self.enterContext(patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.home / ".claude")}))
        self.site.parent.mkdir(mode=0o700, parents=True)
        for arguments in ((self.site,), ()):
            with self.subTest(explicit=bool(arguments)):
                code, _, err = run("setup", *arguments, "--name", "Juniper")
                self.assertEqual(code, 0, err)
                site = join.Site()
                agent = SimpleNamespace(program="claude", name="Rivet",
                                        conversation=str(self.home / ".claude" / "projects" / "work.jsonl"))
                if arguments:
                    with self.assertRaises(join.Stop):
                        site.place(agent)
                else:
                    site.place(agent)
                self.site.unlink()

    def test_check_brings_a_lost_site_back(self):
        for name in ("Juniper", "Pebble"):
            self.assertEqual(run("setup", "--name", name)[0], 0)
        self.site.unlink()
        backup = config_store.last_good_path(self.site)
        saved = backup.read_bytes()
        for command in ("serve", "key", "enroll-device"):
            with self.subTest(command):
                code, out, err = run(command)
                self.assertEqual((code, out), (1, ""))
                self.assertIn("parlor-room check", err)
                self.assertNotIn("parlor-room setup", err)
                self.assertFalse(self.site.exists())
                self.assertEqual(backup.read_bytes(), saved)
        self.assertIn("--restore", run("check")[2])
        self.assertEqual(run("check", "--restore")[0], 0)
        self.assertEqual(json.loads(self.site.read_text())["site"]["name"], "Juniper")


if __name__ == "__main__":
    unittest.main()
