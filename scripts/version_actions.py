"""Replay the samples of one program and version through the gates and adapters of this checkout.

Run from the checkout with python3 scripts/version_actions.py PROGRAM VERSION [--action ACTION].

The outcome is one table by provider and action: text, stop, approvals, pictures and composer. Every row has the
label "replay": it says what Parlor Room did with a sample in front of local doubles. The pane, the peer of a hook,
the clock and the transport of an agent are doubles (tests/version_samples/terminals.py); no agent starts, no key
goes to a real terminal, and nothing that a sample asks for is carried out. A row is no word about a release that
runs: for that see scripts/version_probe.py.
"""
import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from scripts.version_probe import Check, Report
from version_samples import approvals, catalog, pictures, terminals
del sys.path[:2]

LABEL = terminals.LABEL
COMPOSER = ROOT / "tests" / "version_composer.js"
COMPOSER_SECONDS = 120
# The rows of each action that run in this process. The composer runs in node.
PARTS = {"text": terminals.text_rows, "stop": terminals.stop_rows, "approvals": approvals.rows,
         "pictures": pictures.rows}
ACTIONS = (*PARTS, "composer")
OK, MISMATCH, UNAVAILABLE = f"{LABEL}_ok", f"{LABEL}_mismatch", f"{LABEL}_unavailable"
# A row of this case says that a replay could not run here. It never passes.
CANNOT_RUN = "the replay can run here"


@dataclass(frozen=True)
class Replay:
    report: Report
    rows: tuple

    def failed(self):
        """`(action, case)` of each row that is not what was wanted."""
        return tuple((row.action, row.case) for row in self.rows if not row.passed)


def composer_rows(found):
    """The rows that tests/version_composer.js prints for this program."""
    node = shutil.which("node")
    if node is None:
        found.add(CANNOT_RUN, "no node", "ran")
        return
    try:
        done = subprocess.run([node, str(COMPOSER), found.provider], cwd=ROOT, capture_output=True, text=True,
                              timeout=COMPOSER_SECONDS, check=False)
        printed = json.loads(done.stdout) if done.returncode == 0 else None
    except (OSError, ValueError, subprocess.SubprocessError):
        printed = None
    if not isinstance(printed, list) or not printed:
        found.add("the composer rows came", "failed", "came")
        return
    for row in printed:
        found.add(row["case"], row["seen"], row["wanted"])


def rows_of(program, version, action):
    """The rows of one provider and one action. A replay that cannot start is one row that did not pass."""
    found = terminals.Rows(program, action)
    if os.geteuid() == 0:
        # The doubles stand in for a second account, and root has every account.
        found.add(CANNOT_RUN, "privileged", "ran")
    elif action == "composer":
        composer_rows(found)
    else:
        try:
            PARTS[action](found, version)
        except Exception as error:  # What ran before stays; the rest of the action is this one row.
            found.add("the replay ended", f"failed: {type(error).__name__}: {str(error)[:200]}", "ended")
    return found


def check_of(action, found):
    if any(row.case == CANNOT_RUN for row in found):
        return Check(action, False, UNAVAILABLE)
    passed = bool(found) and all(row.passed and row.label == LABEL for row in found)
    return Check(action, passed, OK if passed else MISMATCH)


def replay(program, version, actions=ACTIONS):
    """All rows of this program and version, and one check for each action."""
    if program not in catalog.FORMATS or any(action not in ACTIONS for action in actions):
        raise ValueError("Unknown program or action")
    rows, checks = [], []
    for action in actions:
        found = rows_of(program, version, action)
        rows.extend(found)
        checks.append(check_of(action, found))
    return Replay(Report(program, version, tuple(checks)), tuple(rows))


def table(result):
    """The one table: a line for each row, by provider and action, and a line for each action."""
    lines = []
    for row in result.rows:
        line = f"{row.label}  {row.provider}  {row.action}  {'pass' if row.passed else 'FAIL'}  {row.case}"
        if not row.passed:
            line += f"\n{row.label}      seen   {row.seen!r}\n{row.label}      wanted {row.wanted!r}"
        lines.append(line)
    for check in result.report.checks:
        lines.append(f"{LABEL}  {result.report.provider}  {check.name}  {check.reason}")
    return lines


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("program", choices=catalog.FORMATS)
    parser.add_argument("version")
    parser.add_argument("--action", action="append", choices=ACTIONS, help="one action; all of them by default")
    args = parser.parse_args()
    outcome = replay(args.program, args.version, tuple(args.action or ACTIONS))
    print("\n".join(table(outcome)))
    sys.exit(0 if outcome.report.passed else 1)
