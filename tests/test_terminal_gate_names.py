import subprocess
import sys
import unittest
from unittest.mock import patch

from parlor_room import terminal_gate, terminal_gate_more, terminal_gate_parts, terminal_readiness


# Names that terminal_gate.py no longer uses itself, by the module that defines or gives them.
KEPT = (
    (terminal_gate_parts, ("FORMAT_SIGNS", "MAX_CONDITION", "NEVER_PRESSED", "NUMBER_ROW", "PATTERN_SIGNS",
                           "SIZE_FORMAT", "VIM_BADGES", "owner_sweeps", "rows_condition")),
    (terminal_readiness, ("classify_terminal", "on_empty_prompt", "on_question")),
)
MOVED_METHODS = ("screen_hints", "classify_screen", "at_question", "stop_word", "guarded_key", "pane_size",
                 "menu_condition", "menu_stands", "press_number")


class TerminalGateNamesTests(unittest.TestCase):
    def test_gate_starts_in_a_fresh_process(self):
        for args in (("-m", "parlor_room.terminal_gate", "--help"),
                     ("-c", "from parlor_room.terminal_gate_more import GateScreen")):
            with self.subTest(args=args):
                result = subprocess.run([sys.executable, "-B", *args], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_the_gate_module_still_gives_each_name_it_gave_before_the_split(self):
        for source, names in KEPT:
            for name in names:
                with self.subTest(name):
                    self.assertIs(getattr(terminal_gate, name), getattr(source, name))

    def test_the_gate_still_has_each_method_that_moved(self):
        for name in MOVED_METHODS:
            with self.subTest(name):
                self.assertIs(getattr(terminal_gate.Gate, name), getattr(terminal_gate_more.GateScreen, name))

    def test_moved_methods_use_replacements_on_original_module(self):
        gate = terminal_gate.Gate.__new__(terminal_gate.Gate)
        gate.automatic = {}
        with patch.object(terminal_gate, "classify_terminal", return_value="value") as classify:
            self.assertEqual(gate.classify_screen([], 0, 0), "value")
            classify.assert_called_once()
        gate.look = ("dialog", [], 0, 0, True)
        with patch.object(terminal_gate, "on_question", return_value=True):
            self.assertTrue(gate.at_question())
        gate.look = ("busy", [], 0, 0, True)
        with patch.object(terminal_gate, "on_question", return_value=False), \
             patch.object(terminal_gate, "on_empty_prompt", return_value=False):
            self.assertEqual(gate.stop_word(), "dialog")
        gate.look = ("ready", ["row"], 0, 0, True)
        with patch.object(terminal_gate, "rows_condition", return_value=None):
            self.assertIsNone(gate.menu_condition((0, 0, 0), (1, 1), (0,)))


if __name__ == "__main__":
    unittest.main()
