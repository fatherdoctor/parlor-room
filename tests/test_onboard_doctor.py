"""`parlor-room doctor` over an invented site, invented agents and the real server in a thread."""

import argparse
import contextlib
import io
import ipaddress
import json
import os
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import link_health, passkey_verify, passkeys_command, sessions
from parlor_room.access import Access, digest
from parlor_room.challenges import Pending
from parlor_room.config_store import last_good_path, restore_last_good
from parlor_room.first_setup import new_config
from parlor_room.onboard import claude_permissions, doctor, member_files, permission_rule, units
from parlor_room.onboard.find import Agent
from parlor_room.onboard.words import say
from parlor_room.server import Server
from parlor_room.sessions import Settings
from parlor_room.site_config import DEFAULT_OPENSSL, NO_OPENSSL, openssl_is_fit
from passkey_keys import openssl_of_another, openssl_of_root
from test_access_passkeys import judged

try:
    import test_link_health as looks

    from parlor_room.onboard import join
except (ImportError, AttributeError):  # Windows has no gates. The tests that need these two are skipped there.
    looks = join = None


def agent(name="Rivet", **changes):
    values = {"program": "claude", "pid": 20, "start_ticks": 200, "folder": "/work/rivet", "name": name,
              "conversation": None, "reason": "not known", "app_socket": None, "pane": "%1", "tmux_socket": "/none",
              "has_command": True}
    return Agent(**{**values, **changes})


# The checkout that runs these tests, and that `doctor` runs from: the folder that holds the package.
CHECKOUT = str(Path(__file__).resolve().parents[1])


def unit(mark, place):
    """A unit file as `setup` or `join` writes one: its first line, the command, and the folder of the package."""
    return (f"{mark}\n[Unit]\nDescription=Parlor Room\n\n[Service]\n"
            f"ExecStart=\"{sys.executable}\" \"-s\" \"-P\" \"-m\" \"parlor_room\" \"serve\" \"/none\"\n"
            f"Environment=\"PYTHONPATH={place}\"\n")


def faults(lines):
    """The lines that are not ok, without the note that a site in link mode always has."""
    return [line for line in lines if not line.startswith(("ok: ", "Passkeys are off"))]


class FakeLinks:
    def __init__(self, helper=doctor.RUNS, powers=("write",), member="", wake="", bridge=None, kept=(), answers=None):
        self.told = helper, powers, member, wake, bridge, kept, answers

    def helper(self, _agent):
        return self.told[0]

    def powers(self, _agent):
        return self.told[1]

    def member(self, _agent):
        return self.told[2]

    def wake(self, _agent):
        return self.told[3]

    def bridge(self, _agent):
        return self.told[4]

    def kept(self, _agent):
        return self.told[5]

    def answers_old(self, _agent):
        return self.told[6]


def away(word, name="Rivet"):
    return say("away", name=name, sentence=link_health.SENTENCES[word])


class OtherProgram(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_error(404)

    def log_message(self, *_):
        pass


class ParlorProgram(BaseHTTPRequestHandler):
    """A listener that answers in the words of our page, as the site itself does."""

    def do_GET(self):
        body = b"<html>Parlor Room</html>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


class DoctorTests(unittest.TestCase):
    def setUp(self):
        # Neither the site nor the linked agents of the account that runs the tests count here.
        home = self.enterContext(tempfile.TemporaryDirectory(prefix="doctor-home-"))
        self.enterContext(patch.dict(os.environ, {"HOME": home, "XDG_CONFIG_HOME": "", "PARLOR_ROOM_HOME": ""}))
        # `doctor` tries the real `openssl`, also where the files of root show another owner.
        self.enterContext(openssl_of_another())
        self.enterContext(openssl_of_root())

    @unittest.skipUnless(openssl_is_fit(DEFAULT_OPENSSL) and os.path.isdir("/dev/fd"),
                         "system OpenSSL and inherited descriptors required")
    def test_openssl_of_another_owner_passes_only_with_the_helper(self):
        """The invented sandbox is one: with the product's own look at the owner, the same program is refused."""
        with contextlib.redirect_stderr(io.StringIO()):  # A refusal leaves its audit record.
            self.assertTrue(passkeys_command.openssl_proves(DEFAULT_OPENSSL))
            with patch.object(passkey_verify, "Path", Path):
                self.assertFalse(passkeys_command.openssl_proves(DEFAULT_OPENSSL))

    def site(self, server="ours"):
        """A site with one signed-in browser, and what holds its port: "ours", "other" or None."""
        folder = tempfile.TemporaryDirectory(prefix="doctor-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            self.port = free.getsockname()[1]
        self.config = self.root / "config.json"
        config = new_config(self.config, self.port, None)
        self.config.write_text(json.dumps(config))
        self.config.chmod(0o600)
        self.access = self.root / "access"
        self.access.mkdir(mode=0o700)
        access = Access(config["access_file"])
        access.redeem(access.issue())
        if server:
            running = (Server(Settings(config)) if server == "ours"
                       else HTTPServer(("127.0.0.1", self.port), OtherProgram))
            threading.Thread(target=running.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
            self.addCleanup(running.server_close)
            self.addCleanup(running.shutdown)

    def doctor(self, *arguments, agents=(), links=None):
        parser = argparse.ArgumentParser()
        doctor.add_arguments(parser.add_subparsers())
        with contextlib.redirect_stdout(io.StringIO()) as output:
            status = doctor.run(parser.parse_args(["doctor", *map(str, arguments)]), links=links,
                                agents=lambda: list(agents))
        return status, output.getvalue().splitlines()

    def files(self):
        return {str(path): (path.stat().st_mode, path.stat().st_mtime_ns, path.read_bytes() if path.is_file() else b"")
                for path in self.root.rglob("*")}

    def test_all_good_is_0_and_changes_nothing(self):
        self.site()
        before = self.files()
        status, lines = self.doctor(self.config, agents=[agent()], links=FakeLinks())
        self.assertEqual((status, faults(lines)), (0, []))
        self.assertEqual(self.files(), before)

    def test_each_fault_of_the_site(self):
        cases = {
            "no_site": (None, lambda: self.config.unlink(), {}),
            "bad_site": (None, lambda: self.config.write_text("{"), {}),
            "server_down": (None, lambda: None, {}),
            "port_taken": ("other", lambda: None, None),
            "no_browser": ("ours", lambda: (self.access / "access.json").unlink(), None),
            "open_folder": ("ours", lambda: self.access.chmod(0o755), None),
        }
        for key, (server, break_it, values) in cases.items():
            with self.subTest(key):
                self.site(server)
                break_it()
                status, lines = self.doctor(self.config)
                site = f" {self.config}"
                if key == "port_taken":
                    line, = faults(lines)
                    self.assertEqual(status, 1)
                    for detail in (str(self.port), str(self.config), "port", "hosts"):
                        self.assertIn(detail, line)
                    self.assertNotIn("--port", line)
                    continue
                if values is None:
                    values = {"no_browser": {"site": f"{site} http://127.0.0.1:{self.port}"},
                              "open_folder": {"folder": self.access}}[key]
                self.assertEqual((status, faults(lines)),
                                 (1, [say(key, **{"site": site, **values})]))

    def test_a_missing_site_with_and_without_a_saved_copy(self):
        for explicit in (True, False):
            for saved, verb in ((True, "check"), (False, "setup")):
                with self.subTest(explicit=explicit, saved=saved):
                    self.site(None)
                    own = self.root.resolve()
                    own.chmod(0o700)
                    path = own / "site.json"
                    self.config.rename(path)
                    config = json.loads(path.read_text())
                    config["site"]["name"] = "Juniper"
                    copy = last_good_path(path)
                    if saved:
                        copy.write_text(json.dumps(config))
                    path.unlink()
                    before = self.files()
                    with patch.dict(os.environ, {"PARLOR_ROOM_HOME": str(own)}):
                        status, lines = self.doctor(*([path] if explicit else []))
                    line, = faults(lines)
                    self.assertEqual(status, 1)
                    self.assertEqual(shlex.split(line.split("Run: ", 1)[1]), ["parlor-room", verb, str(path)])
                    self.assertEqual(self.files(), before)
                    if saved:
                        restore_last_good(path, Settings)
                        self.assertEqual(json.loads(path.read_text())["site"]["name"], "Juniper")

    def test_the_answers_at_the_sites_port(self):
        """What `ask_port` says of the port: free, ours only with a verified Parlor answer, another program's, or a
        listener that cannot be verified."""
        def settings(clients):
            return SimpleNamespace(port=self.port, clients=(ipaddress.ip_network(clients),),
                                   certificate=None, hosts={"parlor.localhost"})

        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            self.port = free.getsockname()[1]
        cases = (  # the name, the clients, what listens at the port, the answer
            ("free", "127.0.0.1/32", None, doctor.FREE),
            ("a Parlor answer", "127.0.0.1/32", ParlorProgram, doctor.OURS),
            ("another program", "127.0.0.1/32", OtherProgram, doctor.OTHER),
            ("a listener that never answers", "127.0.0.1/32", "silent", doctor.OTHER),
            ("unverified", "10.0.0.0/8", OtherProgram, doctor.UNVERIFIED),
        )
        for name, clients, listener, expected in cases:
            with self.subTest(name), contextlib.ExitStack() as held:
                if listener is not None and listener != "silent":
                    running = HTTPServer(("127.0.0.1", self.port), listener)
                    threading.Thread(target=running.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
                    held.callback(running.server_close)
                    held.callback(running.shutdown)
                elif listener == "silent":
                    place = held.enter_context(socket.socket())
                    place.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    place.bind(("127.0.0.1", self.port))
                    place.listen(1)
                self.assertEqual(doctor.ask_port(settings(clients), "127.0.0.1"), expected)

    def test_an_unverified_listener_is_a_taken_port_and_no_running_room(self):
        """A listener the site cannot verify counts as another program's port: `doctor` says so, and reports no
        running room."""
        self.site("other")
        config = json.loads(self.config.read_text())
        del config["sign_in"]  # A site with a localhost name keeps only loopback clients.
        config["clients"] = ["10.0.0.0/8"]
        self.config.write_text(json.dumps(config))
        status, lines = self.doctor(self.config)
        self.assertEqual((status, faults(lines)), (1, [doctor.UNCHECKED_PORT.format(port=self.port)]))
        self.assertNotIn("ok: server", lines)
        self.assertNotIn("Parlor Room does not run", "\n".join(lines))

    def test_an_unverified_bind_outranks_the_other_binds(self):
        """Over two binds, a listener that cannot be verified counts as another program's port, whatever the other
        bind answers: one port fault with a check instruction, and no server line."""
        settings = SimpleNamespace(binds=(ipaddress.ip_address("127.0.0.1"), ipaddress.ip_address("127.0.0.2")),
                                   port=4321, clients=(), certificate=None, hosts={"parlor.localhost"})
        unchecked = doctor.UNCHECKED_PORT.format(port=4321)
        cases = (  # the name, the answers at the two binds, the line
            ("verified beside it", (doctor.OURS, doctor.UNVERIFIED), unchecked),
            ("free beside it", (doctor.FREE, doctor.UNVERIFIED), unchecked),
            ("another program beside it", (doctor.OTHER, doctor.UNVERIFIED), unchecked),
        )
        for name, answers, sentence in cases:
            with self.subTest(name):
                # On this computer every loopback connection answers from 127.0.0.1, so the two binds cannot each
                # reach their own answer of `ask_port` over real sockets: the answers stand in for them.
                told = {"127.0.0.1": answers[0], "127.0.0.2": answers[1]}
                with patch.object(doctor, "ask_port", side_effect=lambda _settings, address, **_: told[str(address)]):
                    lines = doctor.port_lines(settings, Path("/none"), "", implicit=True)
                self.assertEqual([(line.check, line.sentence, line.fault) for line in lines],
                                 [("port", sentence, True)])

    def test_commands_name_the_legacy_configuration(self):
        self.site(None)
        path = self.root / "site with spaces" / "config.json"
        path.parent.mkdir(mode=0o700)
        self.config.rename(path)
        (self.access / "access.json").unlink()
        with patch.object(doctor, "DEFAULT_CONFIG", str(path)):
            status, lines = self.doctor()
        self.assertEqual(status, 1)
        commands = [shlex.split(line.split("Run: ", 1)[1]) for line in faults(lines)]
        self.assertEqual({tuple(command[:3]) for command in commands},
                         {("parlor-room", verb, str(path)) for verb in ("serve", "key")})

    def test_a_stopped_user_service_names_systemctl(self):
        self.site(None)
        service = self.root / "parlor-room.service"
        service.write_text("")
        with patch.dict(os.environ, {"PARLOR_ROOM_HOME": ""}), patch.object(doctor, "DEFAULT_CONFIG", str(self.config)), \
                patch.object(doctor, "SERVICE_FILE", str(service)):
            cases = (
                ((), ["systemctl", "--user", "start", "parlor-room"]),
                ((self.config,), ["parlor-room", "serve", str(self.config)]),
            )
            for arguments, command in cases:
                with self.subTest(arguments=arguments):
                    status, lines = self.doctor(*arguments)
                    line, = faults(lines)
                    self.assertEqual(status, 1)
                    self.assertEqual(shlex.split(line.split("Run: ", 1)[1]), command)

    def test_a_second_copy_is_named_and_never_the_everyday_service(self):
        self.site(None)
        service = self.root / "parlor-room.service"
        service.write_text("")
        own = self.config.parent.resolve()
        own.chmod(0o700)
        with patch.dict(os.environ, {"PARLOR_ROOM_HOME": str(own)}), patch.object(doctor, "SERVICE_FILE", str(service)):
            status, lines = self.doctor()
        self.assertEqual((status, faults(lines)),
                         (1, [say("server_down", site=f" {own}/config.json")]))
        with patch.dict(os.environ, {"PARLOR_ROOM_HOME": "second"}):
            self.assertEqual(self.doctor(), (1, ["PARLOR_ROOM_HOME must be a whole path, and not second"]))

    def test_a_unit_that_runs_another_folder(self):
        """The unit of the server and the unit of each helper name the checkout that made them. Doctor names the old
        folder and the cure when that folder is another one than this checkout, or one that is gone, and leaves a unit
        that Parlor did not make alone."""
        self.site()
        places = (Path(doctor.SERVICE_FILE).expanduser(), units.user_file())
        places[0].parent.mkdir(parents=True, exist_ok=True)
        another = self.root / "another"
        another.mkdir(mode=0o700)
        cases = (  # the name, the folder that the units name, whether Parlor made them, whether each gets a line
            ("the same folder", CHECKOUT, True, False),
            ("another folder that exists", str(another), True, True),
            ("another folder that is gone", str(self.root / "gone"), True, True),
            ("a unit that Parlor did not make", str(another), False, False),
        )
        for name, place, ours, told in cases:
            with self.subTest(name):
                wrote = {path: unit(mark if ours else "# Another program.", place)
                         for path, mark in zip(places, doctor.UNIT_MARKS)}
                for path, text in wrote.items():
                    path.write_text(text)
                status, lines = self.doctor(self.config)
                self.assertEqual((status, len(faults(lines))), (1, 2) if told else (0, 0))
                for path, line in zip(places, faults(lines)):
                    for part in (str(path), place, "./parlor-room setup", "./parlor-room join"):
                        self.assertIn(part, line)
                self.assertEqual({path: path.read_text() for path in places}, wrote)  # Nothing is changed.

    def test_a_unit_with_another_python_and_a_folder_with_a_percent_sign(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="doctor-")))
        path, here, beside = root / "a.service", root / "here" / "bin" / "python", root / "beside" / "bin" / "python"
        for python in (here, beside):  # Two virtual environments, whose Python is a link to one and the same file.
            python.parent.mkdir(parents=True)
            python.symlink_to(os.path.realpath(sys.executable))
            (python.parents[1] / "pyvenv.cfg").touch()
        for python, told in ((here, False), (beside, True), (root / "gone", True)):
            with self.subTest(python=python), patch.object(sys, "executable", str(here)):
                path.write_text(unit(doctor.UNIT_MARKS[0], CHECKOUT).replace(str(here), str(python)))
                self.assertEqual([str(python) in line.sentence for line in doctor.unit_lines([path])], [True] * told)
        path.write_text(unit(doctor.UNIT_MARKS[0], "/srv/a%%b"))  # As `service_word` writes it.
        with patch.object(doctor, "checkout", return_value="/srv/a%b"):
            with patch.object(os.path, "exists", return_value=True):
                self.assertEqual(doctor.unit_lines([path]), [])

    def test_a_missing_current_folder_or_python(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="doctor-")))
        path = root / "unit.service"
        missing = str(root / "gone")
        path.write_text(unit(doctor.UNIT_MARKS[0], missing))
        with patch.object(doctor, "checkout", return_value=missing):
            self.assertIn(missing, doctor.unit_lines([path])[0].sentence)
        path.write_text(unit(doctor.UNIT_MARKS[0], CHECKOUT).replace(sys.executable, missing))
        with patch.object(sys, "executable", missing):
            self.assertIn(missing, doctor.unit_lines([path])[0].sentence)

    def test_a_second_copy_compares_only_its_own_units(self):
        """The one name of the service belongs to the everyday copy, which alone writes it, and the name of a helper
        unit to the copy whose agents folder gives it (docs/two-copies.md: the second copy has no user service). So the
        cure of one copy cannot rewrite the units of the other, and each copy compares its own units only."""
        self.site()
        folder = Path(doctor.SERVICE_FILE).expanduser().parent
        folder.mkdir(parents=True, exist_ok=True)
        everyday = (Path(doctor.SERVICE_FILE).expanduser(), units.user_file())
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir(mode=0o700)
        for path, mark in zip(everyday, doctor.UNIT_MARKS):
            path.write_text(unit(mark, str(elsewhere)))
        status, lines = self.doctor(self.config)  # The everyday copy names both and cures them.
        self.assertEqual((status, faults(lines)),
                         (1, [doctor.UNIT_OTHER.format(path=path, folder=elsewhere) for path in everyday]))
        own = self.root / "next"
        own.mkdir(mode=0o700)
        with patch.dict(os.environ, {"PARLOR_ROOM_HOME": str(own)}):
            mine = units.user_file()  # The name of this copy: the tag of the agents folder of the second copy.
            self.assertNotEqual(mine, everyday[1])
            mine.write_text(unit(doctor.UNIT_MARKS[1], str(elsewhere)))
            status, lines = self.doctor(self.config)
        self.assertEqual((status, faults(lines)), (1, [doctor.UNIT_OTHER.format(path=mine, folder=elsewhere)]))

    def test_a_site_open_with_no_https_is_a_fault(self):
        self.site(None)
        config = json.loads(self.config.read_text())
        config.update(binds=["192.0.2.1"], allow_private_http_trial=True)
        del config["sign_in"]  # A site with a name on localhost does not start with such an address.
        self.config.write_text(json.dumps(config))
        # A documentation address stands in for a private one, and nothing is asked over the network.
        with patch.object(sessions, "PRIVATE_NETS", (ipaddress.ip_network("192.0.2.0/24"),)), \
                patch.object(doctor, "ask_port", return_value=doctor.OURS):
            status, lines = self.doctor(self.config)
        self.assertEqual((status, faults(lines)),
                         (1, [say("open_site", address="192.0.2.1")]))

    def test_each_line_of_sign_in(self):
        missing = "/nonexistent/openssl"
        cases = [  # the mode, what the block sign_in gets (None: no block), a second owner, the lines, the exit status
            ("link", {}, False, ["passkeys_off"], 0),
            ("link", {"openssl": missing}, False, ["no_openssl"], 0),
            ("passkey", {}, False, ["name_change"], 0),
            ("passkey", {}, True, ["name_change", "no_passkey"], 1),
            ("passkey", {"openssl": missing}, False, ["openssl_fails", "name_change"], 1),
            ("passkey", None, False, ["no_name", "name_change"], 1),
        ]
        for mode, block, second, expected, expected_status in cases:
            with self.subTest(mode=mode, block=block, second=second):
                self.site()
                config = json.loads(self.config.read_text())
                access = Access(config["access_file"])
                if mode == "passkey":
                    link = access.mode_change_link()
                    row = next(row for row in access.read()["invitations"] if row["digest"] == digest(link))
                    self.assertTrue(access.store_passkey(Pending(
                        credential="cred-0", key=None, link=row["digest"], account=row["account"],
                        revision=row["revision"], purpose=row["purpose"], link_row=row), judged("cred-0")))
                if second:
                    access.change(lambda data: data["accounts"].append(
                        {"id": "moss", "label": "Moss", "role": "owner", "enabled": True, "mail": [], "revision": 1}))
                if block is None:
                    del config["sign_in"]
                else:
                    config["sign_in"].update(block)
                self.config.write_text(json.dumps(config))
                status, lines = self.doctor(self.config)
                site = f" {self.config}"
                words = {key: say(key, site=site, path=missing)
                         for key in ("passkeys_off", "name_change", "openssl_fails", "no_name")}
                words["no_openssl"] = NO_OPENSSL.format(path=missing)
                # `key` needs the address, and with two owners the one that is meant.
                words["no_passkey"] = say("no_passkey", site=f"{site} http://parlor.localhost:{self.port}") + " --account moss"
                self.assertEqual((status, [line for line in lines if not line.startswith("ok: ")]),
                                 (expected_status, [words[key] for key in expected]))

    def test_each_fault_of_an_agent(self):
        self.site()
        rivet = {"name": "Rivet", "short": "rivet"}
        cases = [
            ("restarted", agent(), FakeLinks(helper=doctor.RESTARTED), rivet, 1),
            ("strange_screen", agent(), FakeLinks(helper=doctor.STRANGE_SCREEN), rivet, 1),
            ("plain_terminal", agent(pane=None), FakeLinks(powers=()), {**rivet, "program": "claude"}, 1),
            ("no_messages", agent("Moss 2"), FakeLinks(powers=()), {"name": "Moss 2", "short": "moss-2"}, 1),
            ("stopped", agent(), FakeLinks(powers=("write", doctor.STOPPED)), rivet, 1),
            ("waits", agent(), FakeLinks(powers=("asks",)), rivet, 1),
            ("join_not_now", agent(program="codex", pane=None), FakeLinks(powers=("not_now",)), rivet, 1),
            ("join_taken_back", agent(), FakeLinks(powers=("taken_back",)), rivet, 1),
            ("no_member", agent(), FakeLinks(member="no answer"), {**rivet, "reason": "no answer"}, 1),
            *[("away", agent(), links, {**rivet, "sentence": link_health.SENTENCES[word]}, 1) for word, links in (
                ("no_helper", FakeLinks(helper=doctor.FAILED)), ("two", FakeLinks(helper="two", wake="two")),
                ("no_receipt", FakeLinks(wake="no_receipt")),
                ("not_open", FakeLinks(helper=doctor.UNSEEN, wake=None, bridge="not_open")))],
            # A note, and no fault.
            ("nothing_keeps", agent(), FakeLinks(kept=[say("nothing_keeps")]), {}, 0),
            ("no_linger", agent(), FakeLinks(kept=[say("no_linger", name="Rivet")]), rivet, 0),
            ("full_path", agent(has_command=False), FakeLinks(), {"path": doctor.full_path()}, 0),
            # Codex needs no pane, and nothing is said of an agent that no command has linked.
            (None, agent(program="codex", pane=None), FakeLinks(), {}, 0),
            (None, agent(pane=None), None, {}, 0),
        ]
        for key, found, links, values, expected in cases:
            with self.subTest(key):
                status, lines = self.doctor(self.config, agents=[found], links=links)
                self.assertEqual((status, faults(lines)),
                                 (expected, say(key, **values).splitlines() if key else []))

    def stand_in(self, kind, answer):
        """The path of a helper socket that gives this answer."""
        self.count = getattr(self, "count", 0) + 1
        path = self.root / f"{self.count}.sock"
        if answer != looks.ABSENT:
            self.addCleanup(looks.StandIn(path, kind, answer, []).end)
        return str(path)

    def linked(self, program="claude", noted=(20, 200), console=None, kept_by=None, work="/work/rivet",
               permissions=None, **answers):
        """The files of `join` for the agent Rivet, with stand-ins for the sockets of its helper. `permissions` says what
        the files of the page answers hold: the mark `on`, and the tools that the settings file names."""
        folder = member_files.agents_folder() / f"{program}-rivet"
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        link = self.root / f"{folder.name}.json"
        link.write_text("{}")
        answers = {**({"bridge": looks.WELL["bridge"]} if program == "codex"
                      else {kind: looks.WELL[kind] for kind in ("gate", "wake")}), **answers}
        paths = {kind: self.stand_in(kind, answer) for kind, answer in answers.items()}
        session = {"read_socket": paths["bridge"]} if program == "codex" else {"gate_socket": paths["gate"]}
        files = {
            "agent.json": {"id": folder.name, "program": program, "name": "Rivet", "folder": work},
            "member.json": {"owner_process": dict(zip(("pid", "start_ticks"), noted, strict=True)),
                            "console_uid": os.geteuid() if console is None else console, "token": "f" * 64},
            "session.json": {**session, "owner_tag": "e" * 32},
            "helper.json": {"link": str(link), "registration": str(folder / "session.json"),
                            "wake": {"wake_socket": paths["wake"]} if "wake" in paths else None,
                            **({"kept_by": kept_by} if kept_by else {})}}
        for name, value in files.items():
            member_files.put(folder / name, value)
        if permissions is not None:
            if permissions.get("on", True):
                member_files.make_once(folder / claude_permissions.MARK, "on\n")
            if "tools" in permissions:
                member_files.put(folder / claude_permissions.SETTINGS,
                                 {"hooks": {"PermissionRequest": [{"matcher": "|".join(permissions["tools"])}]}})

    @unittest.skipUnless(hasattr(socket, "SO_PEERCRED") and os.path.exists("/proc/self/stat"),
                         "requires /proc and SO_PEERCRED")
    def test_what_the_files_and_the_sockets_of_a_linked_agent_say(self):
        self.site()
        rivet = {"name": "Rivet", "short": "rivet"}
        gone = {"noted": (2 ** 30, 1)}  # The process of the files ended, and the agent runs in another one.
        two = {"available": False, "reason": "unavailable", "away": "two"}
        unknown = {"available": True, "ready": False, "reason": "unknown"}
        failed = {"runs": False, "unit": True, "failed": True}
        # What the files and the sockets are, what the computer says, the sentences and the exit status.
        cases = [
            ("all well", {}, {}, [], 0),
            ("codex well", {"program": "codex"}, {}, [], 0),
            ("wake socket absent", {"wake": looks.ABSENT}, {}, [away("no_helper")], 1),
            ("wake socket with a word", {"wake": {"up": True, "available": False, "reason": "two"}}, {}, [away("two")], 1),
            ("both with one word", {"gate": two, "wake": {"up": True, "available": False, "reason": "two"}}, {},
             [away("two")], 1),
            ("unknown two times", {"gate": unknown}, {}, [say("strange_screen", **rivet)], 1),
            ("bridge with a reason", {"program": "codex", "bridge": {"up": True, "codex_available": True,
                                                                     "reason": "old_server"}}, {}, [away("old_server")], 1),
            ("bridge absent", {"program": "codex", "bridge": looks.ABSENT}, {}, [away("no_helper")], 1),
            ("started again and linked by itself", gone, {}, [], 0),
            ("started again with no helper", gone, {"runs": False}, [say("restarted", **rivet)], 1),
            ("failed unit", {}, failed, [away("no_helper")], 1),
            ("failed unit of codex", {"program": "codex"}, failed, [away("no_helper")], 1),
            ("ended unit that did not fail", {}, {"runs": False, "unit": True}, [say("restarted", **rivet)], 1),
            ("nothing keeps it", {"kept_by": "nothing"}, {}, [say("nothing_keeps")], 0),
            ("nothing kept it, and it ended", {"kept_by": "nothing"}, {"runs": False},
             [say("restarted", **rivet), say("nothing_keeps")], 1),
            ("unit with no linger", {}, {"unit": True, "linger": "no"}, [say("no_linger", **rivet)], 0),
            ("unit with linger", {}, {"unit": True}, [], 0),
        ]
        for name, files, computer, expected, code in cases:
            with self.subTest(name):
                status, lines = self.look_at(files, **computer)
                self.assertEqual((status, faults(lines)), (code, "\n".join(expected).splitlines()))
                for value in ("f" * 64, "e" * 32, "/work/rivet"):
                    self.assertNotIn(value, "\n".join(lines))

        # The page of another account: its helper gives us no answer, and nothing is said of its gates.
        status, lines = self.look_at({"console": os.geteuid() + 1, "gate": looks.CLOSES, "wake": looks.CLOSES})
        self.assertEqual((status, [line for line in lines if "Rivet, screen" in line or "Rivet, wake" in line]), (0, []))
        self.assertIn("ok: Rivet, helper", lines)

    @unittest.skipUnless(hasattr(socket, "SO_PEERCRED") and os.path.exists("/proc/self/stat"),
                         "requires /proc and SO_PEERCRED")
    def test_a_rule_that_cannot_be_added_is_a_note(self):
        self.site()
        damaged, linked, good = (self.root / name for name in ("damaged", "linked", "good"))
        for work in (damaged, good):
            (work / ".claude").mkdir(parents=True)
        (damaged / ".claude" / "settings.local.json").write_text("{")
        linked.mkdir()
        (linked / ".claude").symlink_to(good / ".claude")
        allowed = {"answer": "allowed", "write": True, "wake": True}
        cases = [  # the working folder, the program, the answer of the page, whether there is a note
            ("damaged settings", damaged, "claude", allowed, True),
            ("a linked folder", linked, "claude", allowed, True),
            ("nothing in the way", good, "claude", allowed, False),
            ("no power to wake", damaged, "claude", {**allowed, "wake": False}, False),
            ("not allowed yet", damaged, "claude", {"answer": "asks", "write": False, "wake": False}, False),
            ("another program", damaged, "codex", allowed, False),
        ]
        for name, work, program, answer, noted in cases:
            with self.subTest(name):
                status, lines = self.look_at({"work": str(work), "program": program}, answer=answer)
                self.assertEqual([str(work) in line for line in faults(lines) if permission_rule.RULE in line],
                                 [True] if noted else [])
                self.assertEqual(status, int(answer["answer"] == "asks"))  # The note is no fault.

    @unittest.skipUnless(hasattr(socket, "SO_PEERCRED") and os.path.exists("/proc/self/stat"),
                         "requires /proc and SO_PEERCRED")
    def test_a_session_that_keeps_the_tools_of_an_older_version(self):
        """A Claude Code agent that was switched on for page answers before an update keeps the settings file of that
        day, and that file has no entry for a question and none for a plan, so both stay in the terminal. `doctor` names
        it and gives the two commands that repair it. The switch off, another program, or the whole list of this version
        say nothing."""
        self.site()
        today = tuple(claude_permissions.TOOLS)
        before = tuple(set(today) - {"AskUserQuestion", "ExitPlanMode"})  # The list that an older version wrote.
        settings = str(member_files.agents_folder() / "claude-rivet" / claude_permissions.SETTINGS)
        cure = doctor.PERMISSIONS_OLD.format(name="Rivet", short="rivet", path=shlex.quote(settings))
        cases = (  # the name, what the files of the page answers hold (the mark is on unless it says no), the sentence
            ("the list of this version", {"tools": today}, None, 0),
            ("the list of an older version", {"tools": before}, cure, 1),
            ("no settings file at all", {}, cure, 1),
            ("the switch is off", {"on": False, "tools": before}, None, 0),
            ("another program", {"tools": before, "program": "codex"}, None, 0),
        )
        for name, held, told, code in cases:
            with self.subTest(name):
                status, lines = self.look_at({"program": held.get("program", "claude")}, permissions=held)
                self.assertEqual((status, faults(lines)), (code, told.splitlines() if told else []))

    def look_at(self, files, runs=True, unit=False, failed=False, linger="yes", answer=None, permissions=None):
        """`doctor` over the files of `linked`, on a computer that says this of the helper and what keeps it."""
        def call(program, *_):
            return SimpleNamespace(returncode=0 if program == "loginctl" or failed else 1, stdout=f"Linger={linger}\n")

        self.linked(permissions=permissions, **files)
        with (patch.object(join, "helpers", return_value=[1] if runs else []), patch.object(units, "call", call),
              patch.object(units, "is_enabled", return_value=unit),
              patch.object(join, "ask", return_value=answer or {"answer": "allowed", "write": True, "wake": True})):
            result = self.doctor(self.config, agents=[agent(program=files.get("program", "claude"))])
        shutil.rmtree(member_files.agents_folder())
        return result

    @unittest.skipUnless(hasattr(socket, "SO_PEERCRED") and os.path.exists("/proc/self/stat") and os.geteuid(),
                         "requires /proc, SO_PEERCRED and an account that is not root")
    def test_an_agent_that_was_linked_by_hand(self):
        self.site()
        root = self.root.resolve()
        links = root / "links"
        links.mkdir(mode=0o700)
        transcript = root / "one.jsonl"
        transcript.write_text("")
        config = json.loads(self.config.read_text())
        config["registrations"] = [{"uid": os.geteuid(), "dir": str(links), "providers": ["claude", "codex"],
                                    "roots": [str(root)], "send": True}]
        self.config.write_text(json.dumps(config))
        claude = {"id": "kite", "label": "Kite", "provider": "claude", "transcript": str(transcript)}
        codex = {"id": "kite", "label": "Kite", "provider": "codex"}
        ended = {"owner_process": {"pid": 2 ** 30, "start_ticks": 1}}
        value = "d" * 64
        unknown = {"available": True, "ready": False, "reason": "unknown"}

        def gate(answer):
            return {**claude, "send": True, "input_socket": self.stand_in("gate", answer)}

        def wake(answer):
            return {**claude, "token_sha256": value, "wake_socket": self.stand_in("wake", answer)}

        def bridge(answer):
            return {**codex, "read_socket": self.stand_in("bridge", answer)}

        # The link, the sentences (None: nothing is said of it), and whether the link itself is ok.
        cases = [
            ("gate well", gate(looks.WELL["gate"]), [], True),
            ("gate absent", gate(looks.ABSENT), [away("no_helper", "Kite")], True),
            ("gate unknown two times", gate(unknown), [say("strange_by_hand", name="Kite")], True),
            ("gate well, and the process ended", {**gate(looks.WELL["gate"]), **ended}, [away("none", "Kite")], False),
            ("wake well", wake(looks.WELL["wake"]), [], True),
            ("wake absent", wake(looks.ABSENT), [away("no_helper", "Kite")], True),
            ("bridge well", bridge(looks.WELL["bridge"]), [], True),
            ("bridge with a reason", bridge({"up": True, "codex_available": False, "reason": "not_open"}),
             [away("not_open", "Kite")], True),
            ("only read", claude, [], True),
            ("only read, and ended", {**claude, **ended}, [away("none", "Kite")], False),
            ("not valid", {**claude, "other": value}, [say("bad_link", name="kite")], False),
            # `join` made it: its own checks speak for it.
            ("asks", {**claude, "asks": {}}, [], False),
        ]
        path = links / "kite.json"
        for name, row, expected, link_ok in cases:
            with self.subTest(name):
                path.write_text(json.dumps(row))
                path.chmod(0o600)
                status, lines = self.doctor(self.config)
                self.assertEqual((status, faults(lines)), (int(bool(expected)), expected))
                self.assertEqual("ok: Kite, link" in lines, link_ok)
                self.assertNotIn(value, "\n".join(lines))

    def test_the_frame_keeps_signs_and_no_word(self):
        self.assertEqual(doctor.frame("● Été 42?\n────\n❯ plover\n"), "● xxx 00?\n────\n❯ xxxxxx\n")

    @unittest.skipUnless(shutil.which("tmux"), "requires tmux")
    def test_the_screen_goes_to_a_file_without_its_words(self):
        folder = tempfile.TemporaryDirectory(prefix="screen-")
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        path = str(root / "tmux")

        def tmux(*args):
            return subprocess.run(["tmux", "-S", path, "-f", "/dev/null", *args], capture_output=True, text=True,
                                  timeout=5, check=True).stdout

        # tmux parses the words of its command line, so a `;` or a quote there does not stay one word for the shell:
        # the script stays in a file of its own.
        script = root / "pane.sh"
        script.write_text("printf 'The word is plover 42.\\n-----\\n> plover\\n-----\\n'\nsleep 60\n")
        tmux("new-session", "-d", "-s", "rivet", "/bin/sh", str(script))
        self.addCleanup(tmux, "kill-server")
        pane = tmux("list-panes", "-a", "-F", "#{pane_id}").strip()
        deadline = time.monotonic() + 5
        while tmux("capture-pane", "-p", "-t", pane).count("-----") < 2 and time.monotonic() < deadline:
            time.sleep(0.02)
        with contextlib.chdir(root):
            status, _ = self.doctor("--screen", "rivet", agents=[agent(pane=pane, tmux_socket=path)])
            missing, _ = self.doctor("--screen", "scout", agents=[agent(pane=pane, tmux_socket=path)])
        self.assertEqual((status, missing), (0, 1))
        written, = root.glob("*.txt")
        text = written.read_text(encoding="utf-8")
        self.assertNotIn("plover", text)
        self.assertEqual(text.splitlines()[:4], ["xxx xxxx xx xxxxxx 00.", "-----", "> xxxxxx", "-----"])


if __name__ == "__main__":
    unittest.main()
