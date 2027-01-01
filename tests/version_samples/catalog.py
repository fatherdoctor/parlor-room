"""Reviewed samples in this checkout.

To add a release, use a reviewed capture of an invented conversation in an
empty project. Record its exact program and reported version, the source of
the review and the format in Evidence. A version banner alone proves nothing
about a conversation. Never copy a neighboring entry or promote a self-test.

In the program's module transcribe just the reviewed record shapes. Use the
Story clock, fresh IDs and project for all variable data. Write expected
events separately from the reviewed display, oldest first, with a boundary
before the newest 80 events. Include hidden context, tools, results and turn
timing where recorded. Register the two functions as a History in CATALOG
with reported=(program, version) from the capture itself.
For a screen or protocol sample use a reviewed checkout JSON file with cli
and version fields and a steps or exchanges mapping of cases to observations.
Each exchange has a request with its method and a reply with a result or error.
List the reviewed cases and pin SHA-256 as groups of four bytes. For a menu
table in a checkout test, pin the source and name its table without executing
the test file. Keep absent parts absent. Ask lookup for the required cases
of each part separately and run test_version_history before review.

The test_transcript_codex header is invented. The queue mock in
test_codex_queue_mutation models source definitions. Neither establishes
a captured Codex release. Leave history and protocol unavailable until
an invented conversation has been captured and reviewed for that build.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
from typing import Callable
from uuid import uuid4

from . import agy, claude, codex

ROOT = Path(__file__).resolve().parents[2]
FORMATS = {"claude": "claude-jsonl", "agy": "gemini-steps", "codex": "codex-rollout"}


@dataclass(frozen=True)
class Story:
    project: Path
    start: int
    thread: str

    def stamp(self, seconds):
        return datetime.fromtimestamp(self.start + seconds, timezone.utc).isoformat()

    def turns(self, count):
        for n in range(count):
            yield Turn(n, n * 10, str(uuid4()))


@dataclass(frozen=True)
class Turn:
    number: int
    at: int
    call: str

    @property
    def prompt(self):
        return f"Check shelf {self.number}"

    @property
    def command(self):
        return f"measure {self.number}"

    @property
    def result(self):
        return "No board" if self.failed else f"{self.number + 10} cm"

    @property
    def failed(self):
        return self.number % 7 == 0

    @property
    def answer(self):
        return f"Shelf {self.number} checked"


@dataclass(frozen=True)
class History:
    records: Callable
    expected: Callable
    reported: tuple[str, str] | None = None


@dataclass(frozen=True)
class Evidence:
    program: str
    version: str
    provenance: str
    format: str
    sample: History | str
    digest: str = ""
    table: str = ""
    cases: tuple[str, ...] = ()


# The menu descriptions have their own review and coverage, separate from
# the screen steps. Neither file attests to a transcript.
CATALOG = {
    ("claude", "2.1.356"): {
        "menus": Evidence("claude", "2.1.356", "docs/designs/stop-a-turn.md, section 6", "menus",
                          "tests/test_claude_terminal.py",
                          digest="53e760cd 7ced2560 df305974 d7e7f1fd ee0ed4c7 66da161e f6e947b4 1b05d539",
                          table="QUESTIONS"),
    },
    ("claude", "2.1.358"): {
        "menus": Evidence("claude", "2.1.358", "Invented menu captures in test_claude_menu_block", "menus",
                          "tests/test_claude_menu_block.py",
                          digest="0f41c403 4424ad8c eafa5384 f82fc68e fc9b73ea 7adcc9ed 9b6983fe 17ad5fc0",
                          table="MENUS"),
    },
    ("agy", "1.5.30"): {
        "screen": Evidence("agy", "1.5.30", "docs/screen-check.md", "screen",
                           "probes/screens/agy-1.5.30.json",
                           digest="c2c8c0ab 58d33ff0 632d5660 384a7e57 7453b02f e8fe9e16 73400a01 6303a6cd",
                           cases=("trust", "ready", "draft", "menu", "working")),
        "menus": Evidence("agy", "1.5.30", "docs/designs/gemini-permission-menu.md", "menus",
                          "probes/screens/agy-1.5.30-menus.json",
                          digest="c1ae3577 f21f7a6d b4b22339 b1a407ae c8c06b5d db07a725 e4fb3acf 774f713f",
                          cases=("command", "create_file", "edit_file", "file_access")),
    },
}


SAMPLES = {"claude": claude, "agy": agy, "codex": codex}


def boundaries(program, records, story, version):
    """Check the raw capture even for details that have no visible row."""
    return SAMPLES[program].boundaries(records, story, version)


def exercise(program):
    """Keep the invented reader cases outside the release index."""
    module = SAMPLES[program]
    return History(module.records, module.expected)


def _complete(part, case):
    if not isinstance(case, dict):
        return False
    if part == "protocol":
        request, reply = case.get("request"), case.get("reply")
        return (isinstance(request, dict) and bool(request.get("method")) and isinstance(reply, dict)
                and ("result" in reply) != ("error" in reply))
    if not isinstance(case.get("rows"), list) or not case["rows"]:
        return False
    if part == "menus":
        return bool(case.get("question")) and all(row.get("words") for row in case["rows"])
    return ("word" in case and isinstance(case.get("empty"), bool)
            and isinstance(case.get("cursor"), list) and len(case["cursor"]) == 2)


def lookup(program, version, part="history", *, required=()):
    """Return only evidence for this exact report and this one check."""
    if not isinstance(program, str) or not isinstance(version, str) or not version:
        return None
    if program not in FORMATS or part not in ("history", "screen", "menus", "protocol"):
        return None
    parts = CATALOG.get((program, version))
    if not isinstance(parts, dict):
        return None
    entry = parts.get(part)
    if not isinstance(entry, Evidence) or (entry.program, entry.version) != (program, version):
        return None
    if not isinstance(entry.provenance, str) or not entry.provenance.strip():
        return None
    if any(name not in entry.cases for name in required):
        return None
    if part == "history":
        sample = entry.sample
        if not isinstance(sample, History):
            return None
        for name in FORMATS:
            generic = exercise(name)
            if sample.records is generic.records or sample.expected is generic.expected:
                return None
        if (entry.format == FORMATS[program] and sample.reported == (program, version)
                and callable(sample.records) and callable(sample.expected)):
            return entry
        return None
    if entry.format != part or not isinstance(entry.sample, str):
        return None
    try:
        path = ROOT / entry.sample
        if (Path(entry.sample).is_absolute() or ".." in path.parts or path.resolve(strict=True) != path
                or not path.is_file()):
            return None
        data = path.read_bytes()
        if sha256(data).digest().hex(' ', 4) != entry.digest:
            return None
        if entry.table:
            banner = rb"Claude Code " + re.escape(version.encode()) + rb"(?![\w.+-])"
            if (part == "menus" and program == "claude" and re.search(banner, data)
                    and f"\n{entry.table} = ".encode() in data):
                return entry
            return None
        document = json.loads(data)
        if (document.get("cli"), document.get("version")) == (program, version):
            cases = document[{"screen": "steps", "menus": "menus", "protocol": "exchanges"}[part]]
            if entry.cases and isinstance(cases, dict) and all(_complete(part, cases.get(name)) for name in entry.cases):
                return entry
    except (OSError, ValueError, AttributeError, RuntimeError, KeyError):
        pass
    return None


def message(role, text, timestamp, duration=None):
    event = dict(kind="message", role=role, text=text, timestamp=timestamp)
    if duration is not None:
        event["duration_seconds"] = duration
    return event


def tool(text, timestamp, summary, call, result=False, failed=False):
    event = dict(kind="tool", role="system", text=text, timestamp=timestamp, summary=summary, call_id=call)
    if result:
        event["tool_result"] = True
    if failed:
        event["failed"] = True
    return event
