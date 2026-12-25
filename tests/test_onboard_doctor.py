"""`parlor-room doctor` over an invented site, invented agents and the real server in a thread."""

import argparse
import contextlib
import io
import ipaddress
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

from parlor_room import sessions
from parlor_room.access import Access, digest
from parlor_room.challenges import Pending
from parlor_room.first_setup import new_config
from parlor_room.onboard import doctor
from parlor_room.onboard.find import Agent
from parlor_room.onboard.words import say
from parlor_room.server import Server
from parlor_room.sessions import Settings
from parlor_room.site_config import NO_OPENSSL
from test_access_passkeys import judged


def agent(name="Rivet", **changes):
    values = {"program": "claude", "pid": 20, "start_ticks": 200, "folder": "/work/rivet", "name": name,
              "conversation": None, "reason": "not known", "app_socket": None, "pane": "%1", "tmux_socket": "/none",
              "has_command": True}
    return Agent(**{**values, **changes})


def faults(lines):
    """The lines that are not ok, without the note that a site in link mode always has."""
    return [line for line in lines if not line.startswith(("ok: ", "Passkeys are off"))]


class FakeLinks:
    def __init__(self, helper=doctor.RUNS, powers=("write",), member=""):
        self.answers = helper, powers, member

    def helper(self, _agent):
        return self.answers[0]

    def powers(self, _agent):
        return self.answers[1]

    def member(self, _agent):
        return self.answers[2]


class OtherProgram(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_error(404)

    def log_message(self, *_):
        pass


class DoctorTests(unittest.TestCase):
    def setUp(self):
        # Neither the site nor the linked agents of the account that runs the tests count here.
        home = self.enterContext(tempfile.TemporaryDirectory(prefix="doctor-home-"))
        self.enterContext(patch.dict(os.environ, {"HOME": home, "XDG_CONFIG_HOME": "", "PARLOR_ROOM_HOME": ""}))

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
                if values is None:
                    values = {"port_taken": {"port": self.port, "free": doctor.free_port(self.port)},
                              "no_browser": {"site": f"{site} http://127.0.0.1:{self.port}"},
                              "open_folder": {"folder": self.access}}[key]
                self.assertEqual((status, faults(lines)),
                                 (1, [say(key, **{"site": site, **values})]))

    def test_a_stopped_user_service_names_systemctl(self):
        self.site(None)
        service = self.root / "parlor-room.service"
        service.write_text("")
        with patch.dict(os.environ, {"PARLOR_ROOM_HOME": ""}), patch.object(doctor, "DEFAULT_CONFIG", str(self.config)), \
                patch.object(doctor, "SERVICE_FILE", str(service)):
            status, lines = self.doctor()
        self.assertEqual((status, faults(lines)), (1, [say("service_down")]))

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
            # A note, and no fault.
            ("full_path", agent(has_command=False), FakeLinks(), {"path": doctor.full_path()}, 0),
            # Codex needs no pane, and nothing is said of an agent that no command has linked.
            (None, agent(program="codex", pane=None), FakeLinks(), {}, 0),
            (None, agent(pane=None), None, {}, 0),
        ]
        for key, found, links, values, expected in cases:
            with self.subTest(key):
                status, lines = self.doctor(self.config, agents=[found], links=links)
                self.assertEqual((status, faults(lines)),
                                 (expected, [say(key, **values)] if key else []))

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

        tmux("new-session", "-d", "-s", "rivet", "printf 'The word is plover 42.\\n-----\\n> plover\\n-----\\n'; sleep 60")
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
