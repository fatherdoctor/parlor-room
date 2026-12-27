"""Run the screen check only for an agent program whose version changed. See docs/screen-check.md.

    python3 -m probes.after_update STATE FINDING

STATE keeps the last checked version of each program. FINDING keeps the last finding of each program. It starts no
model turn, sends no message and installs nothing.
"""

import argparse
import io
import json
import os
import shutil
import sys
from contextlib import redirect_stdout
from pathlib import Path

from parlor_room.config_store import read_config, write_atomic
from probes import screen_check


PASS, FAIL, NOT_RUN = "pass", "fail", "could not run"
# The exit codes of the screen check. 2: as expected, but this version has no recorded screens.
RESULTS = {0: PASS, 1: FAIL, 2: PASS}
STOPPED = 130
STEPS = {*screen_check.PROMISES, *screen_check.CODEX_STEPS}


def installed(name):
    """The installed version, or None when the program is not on the PATH."""
    path = shutil.which(name)
    return None if path is None else screen_check.installed_version(os.path.abspath(path))


def failing_steps(line):
    """The failed steps and their problems in the line of the screen check."""
    parts = (part.partition(": ") for part in line.split(". "))
    return {step: problem for step, _, problem in parts if step in STEPS and not problem.startswith("not tried, ")}


def finding(name, old, new, result, detail):
    return {"program": name, "old_version": old, "new_version": new, "result": result,
            "failing_steps": failing_steps(detail) if result == FAIL else {}, "detail": detail}


def load(path, kind):
    """The JSON object of one of our two files; empty when there is no file yet."""
    try:
        data = read_config(path)
    except FileNotFoundError:
        return {}
    if not all(isinstance(value, kind) for value in data.values()):
        raise ValueError("it is not a file of this command")
    return data


def save(path, data):
    write_atomic(path, json.dumps(data, ensure_ascii=False, indent=1) + "\n")


def inspect(name, old, again, version_of, check):
    """`(finding, exit code)` for one program, or None when there is nothing to check."""
    try:
        new = version_of(name)
    except screen_check.NotTried as reason:
        return finding(name, old, None, NOT_RUN, str(reason)), 3
    if new is None:
        # Never seen: not installed here. Seen before: it is gone, or the scheduler has another PATH.
        return None if old is None else (finding(name, old, None, NOT_RUN, "not on the PATH"), 3)
    if new == old and not again:
        return None
    output = io.StringIO()
    with redirect_stdout(output):
        code = check([name])
    detail = output.getvalue().strip() or ("stopped" if code == STOPPED else f"exit code {code}")
    return finding(name, old, new, RESULTS.get(code, NOT_RUN), detail), code


def main(argv=None, version_of=installed, check=screen_check.main):
    parser = argparse.ArgumentParser(prog="python3 -m probes.after_update",
                                     description="Run the screen check for each agent program that was updated.")
    parser.add_argument("state", type=Path, metavar="STATE", help="the file with the last checked versions")
    parser.add_argument("finding", type=Path, metavar="FINDING", help="the file for the last finding of each program")
    options = parser.parse_args(argv)
    if os.path.realpath(options.state) == os.path.realpath(options.finding):
        parser.error("STATE and FINDING must be two files")
    files = []
    for path, kind in ((options.state, str), (options.finding, dict)):
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            files.append(load(path, kind))
        except (OSError, ValueError) as error:
            parser.error(f"cannot use {path}: {error}")
    versions, findings = files

    results = set()
    for name in screen_check.NAMES:
        # A check that could not run is due again, also when the version is the old one again.
        again = findings.get(name, {}).get("result") == NOT_RUN
        answer = inspect(name, versions.get(name), again, version_of, check)
        if answer is None:
            continue
        found, code = answer
        findings[name] = found
        if found["result"] != NOT_RUN:
            versions[name] = found["new_version"]
        results.add(found["result"])
        print(f"{name}: {found['old_version'] or 'none'} -> {found['new_version'] or 'unknown'}, {found['result']}. "
              f"{found['detail']}", flush=True)
        if code == STOPPED:
            results.add(STOPPED)
            break

    if results:
        try:
            # The finding first: a version is kept only when its finding is written.
            save(options.finding, findings)
            save(options.state, versions)
        except OSError as error:
            print(f"Could not write the result: {error}", file=sys.stderr)
            return 2
    elif not versions:
        print(f"none of {', '.join(screen_check.NAMES)} is on the PATH")
        return 3
    if STOPPED in results:
        return STOPPED
    return 1 if FAIL in results else 3 if NOT_RUN in results else 0


if __name__ == "__main__":
    sys.exit(main())
