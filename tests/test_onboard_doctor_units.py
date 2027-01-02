"""`parlor-room doctor` over the unit files of the server and the helpers: the folder and the Python that they name.

The invented site and the call of `doctor` come from `test_onboard_doctor.py`.
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room.onboard import doctor, units
from test_onboard_doctor import DoctorCase, faults


# The checkout that runs these tests, and that `doctor` runs from: the folder that holds the package.
CHECKOUT = str(Path(__file__).resolve().parents[1])


def unit(mark, place):
    """A unit file as `setup` or `join` writes one: its first line, the command, and the folder of the package."""
    return (f"{mark}\n[Unit]\nDescription=Parlor Room\n\n[Service]\n"
            f"ExecStart=\"{sys.executable}\" \"-s\" \"-P\" \"-m\" \"parlor_room\" \"serve\" \"/none\"\n"
            f"Environment=\"PYTHONPATH={place}\"\n")


class DoctorUnitTests(DoctorCase):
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


if __name__ == "__main__":
    unittest.main()
