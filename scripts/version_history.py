"""Check the exact history sample for a version_probe report, without starting an agent.

Run from the checkout with python3 scripts/version_history.py PROGRAM VERSION SCRATCH.
The scratch parent must already exist. seed_codex also supplies the private home,
thread and rollout for a separate app-server probe.
"""
import argparse
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import tempfile
from threading import Thread
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from parlor_room.codex_adapter import CodexAdapter
from parlor_room.codex_read_bridge import CodexBridgeAdapter, HealthCodexAdapter, SnapshotRequest
from parlor_room.local_socket import unix_server
from parlor_room.transcript import TranscriptAdapter
from scripts.version_probe import Check, Report
from version_samples import catalog
del sys.path[:2]

PAGE = 80


@dataclass(frozen=True)
class Seed:
    home: Path
    path: Path
    thread: str
    expected: tuple


def _coverage(program, expected):
    if len(expected) <= PAGE or not all(row.get("timestamp") for row in expected):
        return False
    if any(a["timestamp"] > b["timestamp"] for a, b in zip(expected, expected[1:])):
        return False
    roles = {row["role"] for row in expected if row["kind"] == "message"}
    if not {"user", "assistant"} <= roles:
        return False
    steps = [row for row in expected if row["kind"] == "tool"]
    if not steps:
        return False
    if program != "codex":
        pending = set()
        for step in steps:
            call = step["call_id"]
            if not call or bool(step.get("tool_result")) != (call in pending):
                return False
            if step.get("tool_result"):
                pending.remove(call)
            else:
                pending.add(call)
        if pending:
            return False
    if program != "agy" and not any(row["role"] == "assistant" and row.get("duration_seconds", 0) > 0
                                    for row in expected):
        return False
    markers = [i for i, row in enumerate(expected) if row["kind"] == "notice" and row["text"] == "Context compacted"]
    if program == "codex":
        return markers == [len(expected) - PAGE - 1]
    return not markers


def _write(program, version, sample, folder):
    project = folder / "project"
    project.mkdir(mode=0o700)
    # All records must be outside the two-hour tail and inside the seven-day window.
    story = catalog.Story(project, int(time.time()) - 86400, str(uuid4()))
    turns = tuple(story.turns(60 if program == "codex" else 43))
    expected = tuple(sample.expected(story, turns))
    if not _coverage(program, expected):
        raise ValueError("Incomplete display evidence")
    if program == "codex":
        date = datetime.fromtimestamp(story.start - 1, timezone.utc)
        path = folder / "sessions" / date.strftime("%Y/%m/%d") / f"rollout-{date:%Y-%m-%dT%H-%M-%S}-{story.thread}.jsonl"
        path.parent.mkdir(parents=True)
    else:
        path = folder / f"{story.thread}.jsonl"
    records = tuple(sample.records(story, turns))
    if version and any(row.get("version", version) != version for row in records):
        raise ValueError("Wrong transcript")
    boundaries = catalog.boundaries(program, records, story, version)
    if not any(expected[-PAGE - 1]["timestamp"] <= datetime.fromisoformat(stamp).timestamp()
               <= expected[-PAGE]["timestamp"] for stamp in boundaries):
        raise ValueError("Missing boundary evidence")
    with path.open("x", encoding="utf-8") as stream:
        for row in records:
            stream.write(json.dumps(row, allow_nan=False) + "\n")
    return Seed(folder, path, story.thread, expected)


@contextmanager
def _seed(program, version, sample, scratch):
    with tempfile.TemporaryDirectory(dir=Path(scratch).resolve(strict=True)) as folder:
        yield _write(program, version, sample, Path(folder))


def seed_codex(version, scratch):
    """Use as a context manager. The private home lasts until the caller exits."""
    entry = catalog.lookup("codex", version)
    if entry is None:
        raise ValueError("Missing rollout evidence")
    return _seed("codex", version, entry.sample, scratch)


class Metadata:
    """Answer only the connection handshake and the idle thread's metadata."""

    def __init__(self, seed):
        self.seed = seed

    def send(self, request):
        method = request["method"]
        if method == "initialized":
            return
        if method == "initialize":
            result = {}
        elif method == "thread/read" and request["params"] == dict(threadId=self.seed.thread, includeTurns=False):
            result = dict(thread=dict(id=self.seed.thread, path=str(self.seed.path), status=dict(type="idle")))
        else:
            raise ValueError("Unexpected request")
        self.reply = dict(id=request["id"], result=result)

    def receive(self, deadline):
        reply, self.reply = self.reply, None
        return reply

    def close(self):
        pass


@contextmanager
def _reader(program, seed, owner):
    if program != "codex":
        yield TranscriptAdapter(seed.path, provider="gemini" if program == "agy" else "claude")
        return
    adapter = HealthCodexAdapter if owner else CodexAdapter
    with closing(adapter(seed.home / "app", seed.thread, rollout_root=seed.home / "sessions")) as direct:
        direct._open = lambda: Metadata(seed)
        if not owner:
            yield direct
            return
        endpoint = seed.home / "read"
        with unix_server(endpoint, SnapshotRequest) as server:
            server.caller_uid = os.geteuid()
            server.adapter = direct
            server.send_switch = lambda: False
            worker = Thread(target=server.serve_forever, args=(0.01,))
            worker.start()
            try:
                yield CodexBridgeAdapter(endpoint, server.caller_uid)
            finally:
                server.shutdown()
                worker.join()


def matches(reader, expected):
    """Compare whole pages in display order, including every visible field."""
    page = reader.snapshot()
    generation = page["generation"]
    seen, cursors = set(), set()
    end = len(expected)
    if not generation or end <= PAGE:
        return False
    while True:
        start = max(0, end - PAGE)
        rows = page["events"]
        if page.get("unsupported") or page.get("week") or len(rows) != end - start:
            return False
        for row, wanted in zip(rows, expected[start:end]):
            actual = row.copy()
            identity = row["id"]
            if not identity or identity in seen:
                return False
            seen.add(identity)
            if "id" not in wanted:
                actual.pop("id")
            if actual != wanted:
                return False
        cursor = page["earlier"]
        if cursor is None:
            return start == 0
        if not start or not cursor or cursor in cursors:
            return False
        cursors.add(cursor)
        page = reader.earlier_page(generation, cursor)
        end = start


def _check(program, version, sample, scratch):
    names = ("history", "owner_history") if program == "codex" else ("history",)
    checks = []
    errors = (OSError, ValueError, TypeError, LookupError, AttributeError, RuntimeError, OverflowError)
    try:
        if sample is not None:
            with _seed(program, version, sample, scratch) as seed:
                for name in names:
                    try:
                        with _reader(program, seed, name == "owner_history") as reader:
                            passed = matches(reader, seed.expected)
                    except errors:
                        passed = False
                    checks.append(Check(name, passed, "ok" if passed else "history_mismatch"))
    except errors:
        checks = []
    if not checks:
        reason = "missing_evidence" if sample is None else "invalid_evidence"
        checks = [Check(name, False, reason) for name in names]
    return Report(program, version, tuple(checks))


def check_history(program, version, scratch):
    entry = catalog.lookup(program, version)
    return _check(program, version, entry.sample if entry else None, scratch)


def self_test(program, scratch):
    return _check(program, None, catalog.exercise(program), scratch)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("program", choices=catalog.FORMATS)
    parser.add_argument("version")
    parser.add_argument("scratch")
    args = parser.parse_args()
    report = check_history(args.program, args.version, args.scratch)
    for check in report.checks:
        print(check.name, check.reason)
    sys.exit(0 if report.passed else 1)
