"""Offline compatibility checks for one explicitly chosen agent executable."""

import os
import sys

# Remove installed packages and caller search paths before importing checkout helpers.
if __name__ == "__main__" and not (sys.flags.isolated and sys.flags.no_site):
    try:
        os.execv(sys.executable, [sys.executable, "-I", "-S", "-B", __file__, *sys.argv[1:]])
    except OSError:
        sys.exit("FAIL interpreter unavailable")

import argparse
import json
from pathlib import Path
import shutil
import signal
import subprocess

ROOT = Path(__file__).resolve().parents[1]
BINARY = ("executable", "workspace", "isolation", "version", "identity", "flags")
RPC = ("startup", "initialize", "thread/read", "rollout", "account/read")
ACTIONS = ("text", "stop", "approvals", "pictures", "composer")
# Count distinct cases as well as checking outcomes. A partial replay cannot certify an action.
CASES = {
    "claude": (3, 6, 11, 7, 6),
    "codex": (4, 6, 11, 4, 7),
    "agy": (3, 7, 12, 9, 5),
}
REMINDER = ("Unscored manual checks still required for the real terminal, hook, menu, picture receipt, "
            "interrupt and live Codex session.")
HELP = """
Requires Python 3.11+, unprivileged Linux with /proc, user namespaces and
system bubblewrap, a trusted standalone executable and local Node.js (22
recommended) on PATH. Uses only this checkout and installs nothing.

Binary checks run version and help in a private home without network access.
Only an exact reviewed program and version in the checkout catalog can supply
history for paging, the Codex owner reader and read-only Codex RPC. RPC starts
the chosen app-server on a private socket. No simulated RPC can satisfy it.
This checkout currently has menu samples for Claude 2.1.356 and 2.1.358,
screens and menus for agy 1.5.30, and no reviewed history for any program.
An agy approval replay requires its exact menus. Invented reader exercises
and nearby versions never substitute for missing evidence.

Action replays use synthetic terminals, hooks and transports and a local
Node composer fixture. They cannot establish live delivery or compatibility.
Missing dependencies, missing samples and incomplete checks fail the trial.
Exit 0 for all offline passes, 1 for failure, 2 for invalid usage.
"""


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Invalid usage. See --help.\n")


def arguments():
    parser = Parser(prog="test-agent-version.py", allow_abbrev=False, description=__doc__,
                    formatter_class=argparse.RawDescriptionHelpFormatter, epilog=HELP + "\n" + REMINDER)
    parser.add_argument("program", choices=CASES)
    parser.add_argument("executable", metavar="/absolute/path")
    parser.add_argument("--scratch-parent", metavar="DIR",
                        help="existing absolute private directory outside temporary folders (default under home)")
    args = parser.parse_args()
    if not os.path.isabs(args.executable) or (args.scratch_parent is not None and not os.path.isabs(args.scratch_parent)):
        parser.error("absolute paths required")
    return args


# The VM fixture extracts composer declarations without their ES imports.
# Supply the page's status functions in that same VM before the fixture runs.
COMPOSER = """
const source = require("./tests/web_source.js");
const read = source.moduleScript;
source.moduleScript = name => read("core/status-words.js") + "\\n" + read(name);
require("./tests/version_composer.js");
"""


def composer(actions, program):
    node = shutil.which("node")
    if not node:
        raise FileNotFoundError
    result = subprocess.run([node, "-e", COMPOSER, "composer", program], cwd=ROOT,
                            env={"PATH": os.environ.get("PATH", "")}, stdin=subprocess.DEVNULL,
                            capture_output=True, check=True, timeout=actions.COMPOSER_SECONDS)
    rows = actions.terminals.Rows(program, "composer")
    for item in json.loads(result.stdout):
        if set(item) != {"case", "seen", "wanted"}:
            raise ValueError
        rows.add(item["case"], item["seen"], item["wanted"])
    return rows


class Results:
    def __init__(self, program):
        self.program = program
        self.readers = ("history", "owner_history") if program == "codex" else ("history",)
        self.groups = {"Binary": (*BINARY, "cleanup")}
        if program == "codex":
            self.groups["Codex RPC"] = RPC
        self.groups["Replay"] = ("history_sample", *self.readers, *ACTIONS)
        self.rows = {name: (False, "not_run") for group in self.groups.values() for name in group}

    def fail(self, names, reason):
        for name in names:
            self.rows[name] = False, reason

    def collect(self, names, checks):
        if tuple(check.name for check in checks) != names:
            self.fail(names, "incomplete")
            return
        prerequisite = None
        for check in checks:
            if check.passed is True and check.reason == "ok":
                self.rows[check.name] = True, "ok"
                continue
            reason = check.reason
            if reason == "not_run" and prerequisite:
                reason = "requires " + prerequisite
            elif reason not in self.reasons:
                reason = "failed"
            self.fail((check.name,), reason)
            prerequisite = prerequisite or check.name

    def history(self, trial, version):
        from version_samples import catalog

        if not version or not self.rows["version"][0]:
            self.fail(("history_sample",), "requires version")
        elif catalog.lookup(self.program, version) is None:
            self.fail(("history_sample",), "missing_evidence")
        else:
            self.rows["history_sample"] = True, "exact_match"
            try:
                from scripts import version_history
                report = version_history.check_history(self.program, version, trial._tree)
                self.collect(self.readers, report.checks)
            except Exception:
                self.fail(self.readers, "reader_unavailable")

    def rpc(self, trial, version):
        for name in (*BINARY, "history_sample"):
            if not self.rows[name][0]:
                self.fail(RPC, "requires " + name)
                return
        self.fail(RPC, "not_run")
        try:
            from scripts import version_rpc
            self.collect(RPC, version_rpc.check_rpc(trial, version).checks)
        except Exception:
            self.fail(RPC, "rpc_unavailable")

    def binary(self, args):
        version = None
        self.fail(BINARY, "requires isolation")
        self.fail(("history_sample",), "requires version")
        self.fail(self.readers, "requires history_sample")
        if self.program == "codex":
            self.fail(RPC, "requires isolation")
        try:
            from scripts import version_probe as probe
            self.reasons = probe.REASONS | {"history_mismatch", "invalid_evidence", "missing_evidence"}
            trial = probe.Trial(self.program, args.executable, args.scratch_parent)
        except Exception:
            self.fail((*BINARY, "cleanup"), "probe_unavailable")
            return None
        try:
            with trial:
                version, checks = trial.probe()
                self.collect(BINARY, checks)
                try:
                    self.history(trial, version)
                except Exception:
                    self.fail(("history_sample",), "catalog_unavailable")
                if self.program == "codex":
                    self.rpc(trial, version)
        except probe.TrialError as error:
            if error.reason != "cleanup_failed":
                stage = probe.STAGES.get(error.reason, "isolation")
                self.fail(BINARY, "requires " + stage)
                # Workspace and namespace setup follow executable validation.
                if error.reason in ("unsafe_parent", "isolation_unavailable"):
                    self.rows["executable"] = True, "ok"
                if error.reason == "isolation_unavailable":
                    self.rows["workspace"] = True, "ok"
                self.fail((stage,), error.reason)
        except Exception:
            self.fail(BINARY, "probe_failed")
        finally:
            self.collect(("cleanup",), (trial.cleanup,))
        return version if self.rows["version"][0] else None

    def replay(self, version):
        for action, count in zip(ACTIONS, CASES[self.program], strict=True):
            if action == "approvals" and self.program == "agy" and not version:
                self.fail((action,), "requires version")
                continue
            try:
                from scripts import version_actions as actions
                if action == "composer":
                    rows = composer(actions, self.program)
                else:
                    rows = actions.rows_of(self.program, version, action)
                check = actions.check_of(action, rows)
                if not check.passed:
                    self.fail((action,), "unavailable" if check.reason == actions.UNAVAILABLE else "mismatch")
                elif (len(rows) != count or len({row.case for row in rows if row.case}) != count
                      or any(row.provider != self.program or row.action != action for row in rows)):
                    self.fail((action,), "incomplete")
                else:
                    self.rows[action] = True, "ok"
            except Exception:
                self.fail((action,), "node_unavailable" if action == "composer" else "replay_unavailable")

    def print_report(self, output, failure):
        for group, names in self.groups.items():
            print(f"[{group}]", file=output)
            for name in names:
                passed, reason = self.rows[name]
                print(name, "PASS" if passed else "FAIL", failure if reason == "not_run" else reason, file=output)
        passed = not failure and bool(self.rows) and all(ok for ok, _ in self.rows.values())
        verdict = "PASS" if passed else "FAIL"
        print(f"Offline {verdict} {failure}".rstrip(), file=output)
        print(REMINDER, file=output)
        return int(not passed)


def interrupt(*_):
    raise KeyboardInterrupt


def main():
    args = arguments()
    results = Results(args.program)
    sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
    # Only the reporter retains a writable copy of stdout. Helpers may log on either stream.
    with os.fdopen(os.dup(1), "w") as output, open(os.devnull, "w") as quiet:
        os.dup2(quiet.fileno(), 1)
        os.dup2(quiet.fileno(), 2)
        failure = ""
        try:
            signal.signal(signal.SIGTERM, interrupt)
            signal.signal(signal.SIGINT, interrupt)
            version = results.binary(args)
            results.replay(version)
        except KeyboardInterrupt:
            failure = "interrupted"
        except Exception:
            failure = "unavailable"
        return results.print_report(output, failure)


if __name__ == "__main__":
    sys.exit(main())
