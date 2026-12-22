import argparse
import contextlib
import io
import json
import tempfile
import threading
import unittest
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from parlor_room.access import Access
from parlor_room.first_setup import new_config
from parlor_room.onboard import doctor, find, words
from parlor_room.server import Server
from parlor_room.sessions import Settings


AGENT = find.Agent("claude", 70, 700, "/work/rivet", "Rivet", None, "not known", "%1", "/invented/tmux.sock", True)
RULE = "─" * 20
PROMPT = f"{RULE}\n❯ \n{RULE}\n  a footer\n"


class OtherProgram(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass


class Checks(doctor.AgentChecks):
    """The answers that the later commands will give."""

    def __init__(self, **answers):
        self.answers = {"helper": True, "powers": True, "member": True, **answers}

    def helper(self, agent):
        return self.answers["helper"]

    def powers(self, agent):
        return self.answers["powers"]

    def member(self, agent):
        return self.answers["member"]


class DoctorTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="pr-doctor-")
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.config = self.home / doctor.DEFAULT_CONFIG
        self.config.parent.mkdir(parents=True)
        self.access = self.config.parent / "access"
        self.access.mkdir(mode=0o700)
        self.site = self.serve(self.start_site())
        self.write_config(self.site)
        access = Access(self.access / "access.json")
        access.redeem(access.issue())
        self.record = access.path.read_text()

    def start_site(self):
        # Port 0 takes a free one; the Host header has to name it, so the settings follow.
        server = Server(Settings(new_config(self.config, 1, None) | {"port": 0}))
        server.settings.hosts = frozenset({f"127.0.0.1:{server.server_port}"})
        return server

    def serve(self, server):
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(self.stop, server)
        return server

    @staticmethod
    def stop(server):
        server.shutdown()
        server.server_close()

    def write_config(self, server):
        self.config.write_text(json.dumps(new_config(self.config, server.server_port, None)))
        self.config.chmod(0o600)

    def run_doctor(self, *arguments, agents=(AGENT,), checks=None, screen=PROMPT):
        parser = argparse.ArgumentParser()
        doctor.add_arguments(parser.add_subparsers())
        output = io.StringIO()

        def ask_tmux(_socket, command, *_):
            return {"display-message": b"2 1\n", "capture-pane": screen.encode()}[command]

        with (patch.object(find, "agents", return_value=list(agents)), patch.object(find, "ask_tmux", ask_tmux),
              contextlib.redirect_stdout(output)):
            status = doctor.run(parser.parse_args(["doctor", *arguments]), checks=checks, home=self.home,
                                folder=self.home)
        return status, output.getvalue().splitlines()

    def test_each_fault_gives_its_sentence_and_status(self):
        other = self.serve(ThreadingHTTPServer(("127.0.0.1", 0), OtherProgram))
        closed = ThreadingHTTPServer(("127.0.0.1", 0), OtherProgram)
        closed.server_close()
        record = self.access / "access.json"

        def service():
            path = self.home / doctor.SERVICE_FILE
            path.parent.mkdir(parents=True)
            path.touch()
            self.write_config(closed)

        def nothing():
            pass

        name = {"name": "Rivet"}
        cases = (
            ("no configuration", self.config.unlink, {}, "site", {}),
            ("a damaged configuration", lambda: self.config.write_text("{"), {}, "site", {}),
            ("no server", lambda: self.write_config(closed), {}, "server", {"start": words.START_SERVER}),
            ("no server, with a service", service, {}, "server", {"start": words.START_SERVICE}),
            ("another program", lambda: self.write_config(other), {}, "port",
             {"port": other.server_port, "free": other.server_port + 1}),
            ("no browser", lambda: record.write_text("{}"), {}, "device", {}),
            ("an open folder", lambda: self.access.chmod(0o755), {}, "folder", {"folder": self.access}),
            ("no helper", nothing, {"checks": Checks(helper=False)}, "helper", name),
            ("a plain terminal", nothing, {"agents": [replace(AGENT, pane=None, tmux_socket=None)]}, "write",
             {**name, "program": "claude"}),
            ("no power", nothing, {"checks": Checks(powers=False)}, "powers", name),
            ("an unknown screen", nothing, {"screen": "$ \n\n"}, "screen", name),
            ("no rooms", nothing, {"checks": Checks(member="no token")}, "member", {**name, "reason": "no token"}),
        )
        for what, break_it, options, key, values in cases:
            with self.subTest(what):
                self.write_config(self.site)
                self.access.chmod(0o700)
                record.write_text(self.record)
                break_it()
                status, lines = self.run_doctor(**options)
                self.assertEqual(status, 1)
                self.assertEqual([line for line in lines if not line.startswith("ok: ")],
                                 [words.say(key, **values).text])

    def test_all_good_and_a_note_give_0_and_change_nothing(self):
        def files():
            return {path: path.read_bytes() for path in self.home.rglob("*") if path.is_file()}

        before = files()
        for what, options in (("later commands say nothing yet", {}), ("all answers", {"checks": Checks()}),
                              ("no agent", {"agents": []})):
            with self.subTest(what):
                status, lines = self.run_doctor(**options)
                self.assertEqual(status, 0)
                self.assertTrue(all(line.startswith("ok: ") for line in lines), lines)
                for row in json.loads(self.record)["sessions"]:
                    self.assertNotIn(row["session"], "\n".join(lines))
        # The agents that cannot find the command get its full path: a note, not a fault.
        status, lines = self.run_doctor(agents=[replace(AGENT, on_path=False)])
        self.assertEqual(status, 0)
        self.assertEqual(len([line for line in lines if not line.startswith("ok: ")]), 1)
        self.assertEqual(files(), before)

    def test_the_frame_of_a_screen_has_no_words(self):
        screen = f"● Quillfeather 4821 is the word: 秘密\n{RULE}\n❯ quillfeather\n{RULE}\n"
        frames = []
        for _ in range(2):  # The second one does not replace the first.
            before = set(self.home.glob("*.txt"))
            status, _lines = self.run_doctor("--screen", "rivet", screen=screen)
            self.assertEqual(status, 0)
            path, = set(self.home.glob("*.txt")) - before
            frames.append(path.read_text(encoding="utf-8"))
        self.assertEqual(frames[0], frames[1])
        for secret in ("uillfeather", "4821", "秘", "word"):
            self.assertNotIn(secret, frames[0])
        rows = frames[0].splitlines()
        self.assertEqual([len(rows), rows[1], rows[3]], [4, RULE, RULE])
        self.assertTrue(rows[0].startswith("● x") and rows[2].startswith("❯ x"), rows)
        self.assertEqual(self.run_doctor("--screen", "moss")[0], 1)


if __name__ == "__main__":
    unittest.main()
