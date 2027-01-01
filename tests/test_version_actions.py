"""One table for the action replay: each provider and action, and three changes that a replay must catch."""
from functools import lru_cache
import os
import shutil
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from parlor_room import pictures as picture_store
from parlor_room.gemini_terminal_parts import attached_pictures
from scripts import version_actions as actions
from version_samples import approvals, pictures

VERSIONS = {"claude": "2.1.358", "agy": "1.5.30", "codex": "0.130.0"}
UNKNOWN = "1.6.4"  # Antigravity CLI without a reviewed list of menus.
LISTED = "the reviewed list of this version"
ALLOWS = {f"{question}: Allow once" for question in approvals.AGY}


def failed(found):
    return {row.case for row in found if not row.passed}


@lru_cache(maxsize=None)
def rows_of(program, action, version=None):
    return tuple(actions.rows_of(program, version or VERSIONS[program], action))


def prefix_cases():
    """The cases that are red while the reader does not read the row of a picture behind its two signs. The row is
    never shortened here: the reader decides."""
    rows = ["Scout ready", f"{pictures.ATTACHED_PREFIX}1 media attached", "────", "> ", "────"]
    return set() if attached_pictures(rows, 3) == 1 else {pictures.PREFIX_READ, pictures.PREFIX_SENT}


def with_a_changed_row():
    """The menus of Antigravity CLI with one word of their first row changed."""
    capture = approvals.capture

    def changed(version, name, *path):
        look = capture(version, name, *path)
        return SimpleNamespace(rows=[row.replace("1. Yes", "1. Yep") for row in look.rows], cursor=look.cursor,
                               size=look.size)

    with patch.object(approvals, "capture", changed):
        return ALLOWS <= failed(actions.rows_of("agy", VERSIONS["agy"], "approvals"))


def with_reversed_pictures(program):
    """The paths of one message in the wrong order on their way to the program."""
    checked = picture_store.checked_paths
    with patch.object(picture_store, "checked_paths", lambda attempt: checked(attempt)[::-1]):
        return failed(actions.rows_of(program, VERSIONS[program], "pictures")) - prefix_cases()


def with_a_false_offer():
    """Ordinary chat of Codex that comes with a request for a command."""
    chat = "ordinary chat"
    with patch.dict(approvals.CODEX_QUIET, {chat: lambda: [approvals.command(7, approvals.TARGETS[0])]}):
        return failed(actions.rows_of("codex", VERSIONS["codex"], "approvals"))


def labels():
    result = actions.replay("codex", VERSIONS["codex"], ("text", "stop"))
    lines = [line for row in actions.table(result) for line in row.split("\n")]
    return (result.report.passed, {row.label for row in result.rows},
            all(line.startswith(actions.LABEL) for line in lines),
            all(check.reason.startswith(actions.LABEL) for check in result.report.checks))


@unittest.skipUnless(os.path.isdir("/proc/self") and os.geteuid(), "requires Linux and an unprivileged account")
class ActionReplayTests(unittest.TestCase):
    def test_table(self):
        red = {("agy", "pictures"): prefix_cases()}
        table = []
        for program in VERSIONS:
            for action in actions.ACTIONS:
                if action == "composer" and shutil.which("node") is None:
                    continue
                table.append((f"{program} {action}", lambda program=program, action=action: (
                    bool(rows_of(program, action)), failed(rows_of(program, action))),
                    (True, red.get((program, action), set()))))
        table += [
            ("a version without a reviewed list fails its positive cases and offers nothing",
             lambda: (failed(rows_of("agy", "approvals", UNKNOWN)), len(rows_of("agy", "approvals", UNKNOWN))),
             ({LISTED}, 2)),
            ("a changed row of a menu is caught", with_a_changed_row, True),
            *((f"reversed pictures are caught for {program}", lambda program=program: with_reversed_pictures(program),
               {pictures.TWO}) for program in VERSIONS),
            ("a false approval offer is caught", with_a_false_offer, {"ordinary chat gets no offer"}),
            ("every outcome is a replay", labels, (True, {actions.LABEL}, True, True)),
        ]
        for name, look, wanted in table:
            with self.subTest(name):
                self.assertEqual(look(), wanted)


if __name__ == "__main__":
    unittest.main()
