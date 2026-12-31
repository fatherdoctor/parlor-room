"""The menus of Antigravity CLI and the send gate: no message goes out while one is open."""

import json
import unittest
from pathlib import Path
from types import SimpleNamespace

from parlor_room.onboard import attend

# Named here and not taken from the package: the release check runs the tests against an installed package.
SCREENS = Path(__file__).resolve().parent.parent / "probes" / "screens"


class MenuSendTests(unittest.TestCase):
    def test_every_menu_of_antigravity_refuses_a_send(self):
        # `dialog` is the word at which the gate takes no message, also at a width that gives no card.
        looks = json.loads((SCREENS / "agy-1.5.30-menus" / "01-four-menus-widths.json").read_text(encoding="utf-8"))
        gate = attend.GeminiSend.__new__(attend.GeminiSend)
        gate.automatic, gate.helper = {}, SimpleNamespace(program="agy")
        for kind, widths in looks["menus"].items():
            for columns, look in widths.items():
                with self.subTest(kind=kind, columns=columns):
                    self.assertEqual(gate.classify_screen(look["rows"], *look["cursor"]), "dialog")
        idle = ["Command", "─" * 80, "> ", "─" * 80, "? for shortcuts"]
        self.assertNotEqual(gate.classify_screen(idle, 2, 2), "dialog")


if __name__ == "__main__":
    unittest.main()
