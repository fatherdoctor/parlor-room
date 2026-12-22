"""The default places, the default address of a sign-in link, and the hook for new commands."""

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import onboard
from parlor_room.first_setup import new_config
from parlor_room.main import main
from parlor_room.onboard import paths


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


class PathTests(unittest.TestCase):
    def test_the_places_of_an_account(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            usual = home / ".config" / "parlor-room"
            cases = [
                ("no variable", {}, usual, usual / "run"),
                ("absolute", {"XDG_CONFIG_HOME": f"{home}/c", "XDG_RUNTIME_DIR": f"{home}/r"},
                 home / "c" / "parlor-room", home / "r" / "parlor-room"),
                ("relative or empty", {"XDG_CONFIG_HOME": "c", "XDG_RUNTIME_DIR": ""}, usual, usual / "run"),
            ]
            for name, variables, base, sockets in cases:
                with self.subTest(name), patch.dict(os.environ, {"HOME": folder, **variables}):
                    for variable in {"XDG_CONFIG_HOME", "XDG_RUNTIME_DIR", "PARLOR_ROOM_HOME"} - set(variables):
                        os.environ.pop(variable, None)
                    self.assertEqual(paths.site_file(), base / "site.json")
                    self.assertEqual(paths.socket_folder(), sockets)
                    for place in (paths.access_folder(), paths.room_data(), paths.link_folder()):
                        self.assertTrue(place.is_relative_to(base), place)
                    # The files of an agent's owner do not follow the XDG variables: running copies have them here.
                    self.assertEqual(paths.owner_folder(), usual)
                    self.assertEqual(paths.image_folder(), home / ".cache" / "parlor-room" / "images")
            second = {"HOME": folder, "XDG_CONFIG_HOME": f"{home}/c", "XDG_RUNTIME_DIR": f"{home}/r", "PARLOR_ROOM_HOME": "~/second"}
            with patch.dict(os.environ, second):
                for place in (paths.site_file(), paths.access_folder(), paths.room_data(), paths.link_folder(), paths.socket_folder(),
                              paths.owner_folder() / "member.json", paths.image_folder()):
                    self.assertTrue(place.is_relative_to(home / "second"), place)
                os.environ["PARLOR_ROOM_HOME"] = "second"
                self.assertRaisesRegex(ValueError, "must be a whole path", paths.owner_folder)
            self.assertEqual(list(home.iterdir()), [], "nothing is created")


class OriginTests(unittest.TestCase):
    def test_the_first_loopback_host_is_the_default(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "site.json"
            for hosts, expected in ((["room.test:8447", "localhost:8447", "127.0.0.1:8447"], "http://localhost:8447"),
                                    (["room.test", "[::1]:8447"], "http://[::1]:8447"),
                                    (["room.test"], None)):
                with (self.subTest(hosts), patch("parlor_room.main.need_person"),
                      patch("parlor_room.access.Access.issue", return_value="value") as issue):
                    path.write_text(json.dumps({**new_config(path, 8447, None), "hosts": hosts}))
                    code, out, _ = run("enroll-device", path)
                    if expected is None:
                        self.assertEqual((code, out), (1, ""))
                        issue.assert_not_called()
                    else:
                        self.assertEqual((code, out), (0, f"{expected}/#key=value\n"))
                        self.assertEqual(run("enroll-device", path, expected)[1], out)


class HookTests(unittest.TestCase):
    def test_each_module_brings_its_commands(self):
        def module(status, *names):
            return SimpleNamespace(add_arguments=lambda commands: [commands.add_parser(name, help="new") for name in names],
                                   run=lambda args: print(args.command) or status)

        with patch.object(onboard, "commands", return_value=(module(0, "plant"), module(3, "water", "prune"))):
            shown = run("--help")[1]
            for name, status in (("plant", 0), ("water", 3), ("prune", 3)):
                with self.subTest(name):
                    self.assertIn(name, shown)
                    self.assertEqual(run(name)[:2], (status, f"{name}\n"))


if __name__ == "__main__":
    unittest.main()
