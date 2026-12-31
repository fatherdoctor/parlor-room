"""The reader of the permission menus of Antigravity CLI, over the raw captures in probes/screens/."""

import json
import tempfile
import unittest
from pathlib import Path

from parlor_room.gemini_menu import fingerprint, load_menus, read_menu
from parlor_room.terminal_readiness import cells


# Named here and not taken from the package: the release check runs the tests against an installed package.
SCREENS = Path(__file__).resolve().parent.parent / "probes" / "screens"
KNOWN = "1.5.30"
RULE = "─" * 120

TOUCH = "   touch alpha.txt"
HELLO = "  1  +  hello world"
BETA = "/var/tmp/demo-work/beta.txt  +1"
GAMMA = "/var/tmp/demo-work/gamma.txt  +1 -1"
READ = "Read: /var/tmp/demo-outside/note.txt"
REASON = "Reason: outside workspace"
FURTHER = "        the rest of the line"

# Both file menus of agy 1.5.30 at 80 columns, with a line that is 300 characters too long. The CLI wraps it: the second
# row of the thing asked fills the pane to its last column, and nothing is cut.
LONG_FOOTER = "esc to cancel" + "Gemini Carbon · low".rjust(80 - len("esc to cancel"))
LONG_CREATE = f"""Create file
{"─" * 80}

/var/tmp/demo-work/new_80_300.txt  +3
  1  +  header_line_one
  2  +  START_c80p300 amber00 birch01 cedar02 delta03 ember04 flint05 grove06
        hazel07 ivory08 juniper09 kestrel10 linden11 maple12 nectar13 ochre14
        pebble15 quartz16 redwood17 spruce18 thistle19 umber20 velvet21 willow22
        yarrow23 amber24 birch25 cedar26 delta27 ember28 flint29 grove30 hazel31
        ivory32 juniper33 kestrel34 linden35 maple36 nectar37 ochre38 pebble39
        quartz40 re END_c80p300
  3  +  footer_line_three

Allow creation of this file?
> 1. Yes, allow creation
  2. No, deny creation

  ↑/↓ Navigate · f full diff
{LONG_FOOTER}""".split("\n")
LONG_EDIT = f"""Pending edit
{"─" * 80}

/var/tmp/demo-work/sample_note.txt  +1 -1
  1  -  target_placeholder_line
  1  +  START_p80p300 amber00 birch01 cedar02 delta03 ember04 flint05 grove06
        hazel07 ivory08 juniper09 kestrel10 linden11 maple12 nectar13 ochre14
        pebble15 quartz16 redwood17 spruce18 thistle19 umber20 velvet21 willow22
        yarrow23 amber24 birch25 cedar26 delta27 ember28 flint29 grove30 hazel31
        ivory32 juniper33 kestrel34 linden35 maple36 nectar37 ochre38 pebble39
        quartz40 re END_p80p300

  shift+tab to auto-approve file edits
Accept this file edit?
> 1. Yes, accept this change
  2. No, reject this change

  ↑/↓ Navigate · f full diff
{LONG_FOOTER}""".split("\n")


def capture(name, *keys):
    """`(rows, columns)` of one look in a raw capture."""
    look = json.loads((SCREENS / f"agy-{KNOWN}-menus" / f"{name}.json").read_text(encoding="utf-8"))
    for key in keys:
        look = look[key]
    return look["rows"], look["columns"]


def four(menu, columns="120"):
    return capture("01-four-menus-widths", "menus", menu, columns)


def model_footer(right, columns, left="esc to cancel"):
    return left + " " * (columns - len(left) - cells(right)) + right


class ReaderTests(unittest.TestCase):
    def setUp(self):
        self.listed = load_menus(KNOWN, SCREENS)
        self.assertIsNotNone(self.listed)

    def changed(self, menu, *changes):
        """The menu at 120 columns with rows replaced: `(row, its new rows)`."""
        rows, columns = four(menu)
        for old, new in changes:
            self.assertIn(old, rows)
            at = len(rows) - 1 - rows[::-1].index(old)
            rows[at:at + 1] = new
        return rows, columns

    def test_a_whole_menu_gives_its_text_and_numbers(self):
        file_access = f"{READ}\n{REASON}"
        cases = []
        for columns in ("120", "80"):
            cases += [
                (four("command", columns), "command", TOUCH, "1", "4", "always allow"),
                (four("create_file", columns), "create_file", f"{BETA}\n{HELLO}", "1", "2", "No, "),
                (four("edit_file", columns), "edit_file", f"{GAMMA}\n  1  -  old line\n  1  +  new line", "1", "2",
                 "No, "),
                (four("outside_file", columns), "file_access", file_access, "1", "3", "always allow"),
            ]
            for (rows, width), *expected in cases[-4:]:
                for right in ("Gemini Neon · high", "Gemini Hydrogen · high"):
                    cases.append(((rows[:-1] + [model_footer(right, width)], width), *expected))
            for menu_name, old, new, expected in (
                ("command", "  ↑/↓ Navigate · tab Amend · ctrl+g edit/expand command",
                 "  ↑/↓ Navigate · tab Amend · ctrl+g edit/expand command · ctrl+r Review",
                 ("command", TOUCH, "1", "4", "always allow")),
                ("create_file", "  ↑/↓ Navigate · f full diff",
                 "  ↑/↓ Navigate · f full diff · ctrl+r Review",
                 ("create_file", f"{BETA}\n{HELLO}", "1", "2", "No, ")),
            ):
                rows, width = four(menu_name, columns)
                at = len(rows) - 1 - rows[::-1].index(old)
                cases.append((([*rows[:at], new, *rows[at + 1:]], width), *expected))
            # The false menu of this capture stands in the earlier message, and a real one is open below it.
            cases.append((capture("09-A3-false-menu-files", "cases", f"edit_file_{columns}"), "file_access",
                          f"Read: /var/tmp/demo-home/work/demo-project-code/notes/session1.md\n{REASON}", "1", "3",
                          "always allow"))
            cases.append((capture("12-A6-wrap-and-two-rows", "cases", f"two_row_{columns}"), "command",
                          "   echo first_line_alpha\n   echo second_line_beta", "1", "4", "always allow"))
        words = [f"word{number:02}_abcdef" for number in range(1, 12)]
        for columns, breaks in (("120", (0, 7, 11)), ("80", (0, 4, 9, 11))):
            text = "\n".join(" ".join(words[a:b]) for a, b in zip(breaks, breaks[1:]))
            cases.append((capture("12-A6-wrap-and-two-rows", "cases", f"one_row_wide_{columns}"), "command",
                          "   echo " + text, "1", "4", "always allow"))
        for (rows, columns), kind, text, allow, deny, second in cases:
            with self.subTest(kind=kind, columns=columns, text=text):
                menu = read_menu(rows, columns, self.listed)
                self.assertIsNotNone(menu)
                self.assertEqual((menu.kind, menu.text, menu.allow, menu.deny), (kind, text, allow, deny))
                self.assertIn(second, menu.labels["2"])
                self.assertTrue(menu.labels[allow].startswith("Yes, "))
                self.assertTrue(menu.labels[deny].startswith("No, "))

    def test_every_other_screen_gives_nothing(self):
        command, wide = four("command")
        footer = command[-1]
        header = len(command) - 1 - command[::-1].index("Command")
        amend = "07-A1-amend-and-ctrlg"
        cases = {
            **{f"44 columns, {menu}": four(menu, "44")
               for menu in ("command", "create_file", "edit_file", "outside_file")},
            **{f"cut, {case}": capture("02-cutoffs", "cases", case)
               for case in ("long_cmd_2000", "multiline_cmd_40", "large_file_300")},
            "a command up to the edge": self.changed("command", (TOUCH, ["   " + "x" * 117])),
            "a file creation row at the edge": (LONG_CREATE, 80),
            "a file edit row at the edge": (LONG_EDIT, 80),
            "a numbered file row at the edge": self.changed("create_file", (HELLO, ["  1  +  " + "x" * 112])),
            "a further row with no numbered row above it": self.changed("create_file", (HELLO, [FURTHER, HELLO])),
            "a further row with one blank less": self.changed("create_file", (HELLO, [HELLO, FURTHER[1:]])),
            "a further row with one blank more": self.changed("create_file", (HELLO, [HELLO, " " + FURTHER])),
            "a file change with a cut sign at the pane edge": (
                [row if not row.startswith("        quartz40") else row.ljust(77, "z") + "..."
                 for row in LONG_EDIT], 80),
            "a further row with a cut sign": self.changed("create_file", (HELLO, [HELLO, FURTHER + "..."])),
            "a cut sign as a further row": self.changed(
                "create_file", (HELLO, [HELLO, "        … 5 more lines (f for full diff)"])),
            "a token over two rows of one line": self.changed(
                "create_file", (HELLO, ["  1  +  eyJ" + "x" * 20 + ".eyJ" + "x" * 85, " " * 8 + "x" * 60 + "." + "x" * 43])),
            "fewer rows than the file says": self.changed("create_file", (BETA, [BETA.replace("+1", "+2")])),
            "cut footer": (command[:-1] + [footer[:-4]], wide),
            "unknown key footer": self.changed(
                "command", ("  ↑/↓ Navigate · tab Amend · ctrl+g edit/expand command",
                            ["  ↑/↓ Navigate · tab Amend · ctrl+g edit/expand command · ctrl+r Other"])),
            "review footer on edit file": self.changed(
                "edit_file", ("  ↑/↓ Navigate · f full diff",
                              ["  ↑/↓ Navigate · f full diff · ctrl+r Review"])),
            "review footer on file access": self.changed(
                "outside_file", ("  ↑/↓ Navigate", ["  ↑/↓ Navigate · ctrl+r Review"])),
            "missing model in full-width footer": (command[:-1] + ["esc to cancel".ljust(wide)], wide),
            "wrong cancel hint": (command[:-1] + [model_footer("Gemini Neon · high", wide, "esc to close")], wide),
            "one space before model": (command[:-1] + ["esc to cancel Gemini Neon · high"], wide),
            "second footer row": (command + [footer], wide),
            **{name: (command[:-1] + [model_footer(right, wide)], wide) for name, right in (
                ("missing effort", "Gemini Neon"),
                ("unknown effort", "Gemini Neon · extra"),
                ("text after effort", "Gemini Neon · high extra"),
                ("text between hint and model", "Press again to exit   Gemini Neon · high"),
                ("over 60 cells","界" * 27 + " · high"),
                ("numbered model", "1. Gemini Neon · high"),
                ("menu text in model", "Run this command? · high"),
                ("nonprintable model", "Gemini\tNeon · high"),
            )},
            "header above the screen": (command[header + 1:], wide),
            "header and rule above the screen": (command[header + 2:], wide),
            "a changed word in the question": self.changed(
                "create_file", ("Allow creation of this file?", ["Allow creation of that file?"])),
            "a changed word in a row": self.changed(
                "create_file", ("> 1. Yes, allow creation", ["> 1. Yes, allow creations"])),
            "one numbered row more": self.changed(
                "command", ("  4. No, cancel", ["  4. No, cancel", "  5. No, and stop"])),
            "one other row more": self.changed("outside_file", (REASON, [REASON, "Note: a new row"])),
            "another order": self.changed("create_file", ("> 1. Yes, allow creation", ["> 1. No, deny creation"]),
                                          ("  2. No, deny creation", ["  2. Yes, allow creation"])),
            "Amend open": capture(amend, "menus", "command", "after_tab_amend"),
            "Amend open, two commands": capture(amend, "menus", "create_file", "after_tab_amend"),
            "two commands": capture(amend, "menus", "create_file", "before_tab"),
            "after ctrl+g": capture(amend, "menus", "command", "after_ctrl_g"),
            "a warning in the footer": capture(amend, "menus", "pending_edit", "after_escape_from_amend"),
            "false menu in a command, 120": capture("03-false-menu-inside-cmd", "widths", "120"),
            "false menu in a command, 44": capture("03-false-menu-inside-cmd", "widths", "44"),
            "false menu in a whole command": self.changed(
                "command", (TOUCH, ["   printf '%s", "   Run this command?", "   > 1. Yes, run command'"])),
            "false menu in a message, 120": capture("09-A3-false-menu-files", "cases", "new_file_120"),
            "false menu in a message, 80": capture("09-A3-false-menu-files", "cases", "new_file_80"),
            "false menu in a file": self.changed(
                "create_file", (BETA, [BETA.replace("+1", "+3")]),
                (HELLO, ["  1  +  Allow creation of this file?", "  2  +  > 1. Yes, allow creation",
                         "  3  +    2. No, deny creation"])),
            "false menu in an edit": self.changed(
                "edit_file", ("  1  +  new line", ["  1  +  > 1. Yes, accept this change"])),
            # Three parts with dots between them, broken inside the second one: no row alone looks like a token.
            "a token over two rows": self.changed(
                "command", (TOUCH, ["   echo", "eyJ" + "x" * 20 + ".eyJ" + "x" * 87, "x" * 60 + "." + "x" * 43])),
            "the message box below": (
                command + [RULE, ">", RULE, "? for shortcuts" + "Gemini Carbon · low".rjust(wide - 15)], wide),
            "no menu": capture("04-before-after-timing", "steps", "before_command_prompt"),
            "nothing on the screen": ([], wide),
        }
        for name, (rows, columns) in cases.items():
            with self.subTest(name):
                self.assertIsNone(read_menu(rows, columns, self.listed))

    def test_a_version_without_a_list_gives_nothing(self):
        rows, columns = four("command")
        with tempfile.TemporaryDirectory() as empty:
            for version, folder in (("1.6.4", SCREENS), (KNOWN, empty), ("../" + KNOWN, SCREENS), (None, SCREENS)):
                with self.subTest(version=version, folder=folder):
                    self.assertIsNone(read_menu(rows, columns, load_menus(version, folder)))
            for bad_footer in (["esc to cancel"], [[], "esc to cancel"], [["only"], "esc to cancel", "extra"]):
                with self.subTest(footer=bad_footer):
                    data = json.loads((SCREENS / f"agy-{KNOWN}-menus.json").read_text(encoding="utf-8"))
                    data["menus"]["command"]["footer"] = bad_footer
                    (Path(empty) / f"agy-{KNOWN}-menus.json").write_text(json.dumps(data), encoding="utf-8")
                    self.assertIsNone(load_menus(KNOWN, empty))

    def test_a_control_sign_is_written_out(self):
        rows, columns = self.changed("command", (TOUCH, ["   touch \x07al\u202epha.txt"]))
        self.assertEqual(read_menu(rows, columns, self.listed).text, "   touch \\x07al\\u202epha.txt")

    def test_the_fingerprint_names_one_question(self):
        def name(rows, columns, pane=("42:0:0:0", "moss")):
            return fingerprint(read_menu(rows, columns, self.listed), pane=pane, version=KNOWN, columns=columns,
                               height=40)

        looks = [capture("13-A7-three-looks-1s-apart", "looks", number) for number in range(3)]
        self.assertEqual(len({name(*look) for look in looks}), 1)
        rows, columns = four("command")
        other = self.changed("command", ("● Ran (touch alpha.txt) (ctrl+o to expand)", ["● Ran (touch kite.txt)"]))
        names = {name(rows, columns), name(*other), name(rows, columns, pane=("43:0:0:0", "moss"))}
        self.assertEqual(len(names), 3)


if __name__ == "__main__":
    unittest.main()
