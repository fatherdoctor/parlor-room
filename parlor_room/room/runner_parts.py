"""The parts of the runner endpoint that `runner.py` holds beside its `Runner` class: the constants, the file
helpers, `Config`, `Journal`, the records of one turn and its feed, the socket handler and `main`. They were split
out of `runner.py` so that each file stays at most 600 working lines; every name of this file still imports from
`parlor_room.room.runner` as well. The security model of the runner (docs/security-model.md, "Per-turn runner")
holds for the code of this file as it held in `runner.py`."""

import argparse
import json
import math
import os
import re
import socketserver
import sys
import tempfile
import threading
from dataclasses import dataclass, fields, replace
from pathlib import Path

from .. import private
from ..messages import MAX_JSON, MAX_MESSAGE
from ..terminal_owner import read_registration
from . import wake_stamp


ID = re.compile(r"[a-f0-9]{32}")
CAUSES = ("operator", "auto")
PROVIDERS = ("claude", "codex", "gemini")

READ_LIMIT = 50
READ_PAGES = 10
ASK_AGAIN = (0, 5, 15)  # the waits in seconds before each try of a request that the turn needs now
MAX_TRIGGERS = 8  # `runner_cli.SCHEMA` allows so many replies
MAX_IMAGES = 4
MAX_PROMPT = 256 * 1024
MAX_NOTES = 64 * 1024
MAX_VOICE = 8 * 1024
MAX_SECRETS = 1024 * 1024
SECRET_LINE = 16  # a shorter line or value of a secret file is no secret to look for
POST_WAITS = (5, 300)  # the first and the longest wait before a reply is posted again
POST_LIFE = 12 * 3600
DAY = 24 * 3600
TIDY_BYTES = 8 * 1024 * 1024
FLOOR_SECONDS = wake_stamp.FLOOR

CUT_LINE = f"\n[This reply was cut at {MAX_MESSAGE:,} characters.]"
NOT_PROVEN = ("Read-only is not proven for this CLI version. A call could read this account's sign-in and repeat it "
              "in the room.")
OWNER_ACCESS = ("The access is \"owner\": the flags of extra_args are not checked. A call can read and change "
                "whatever they allow, the sign-in of this account included.")

# The states of a journal entry. Those of CLAIMED name triggers, and such a trigger never enters another call.
CLAIMED = ("started", "answered", "done", "abandoned")
STATES = ("received", "nothing", "not_started", *CLAIMED)


def _read_private(path, limit=None):
    """The bytes of an owner-only regular file, or OSError or ValueError."""
    # O_NONBLOCK: opening a pipe that somebody put there must not hang.
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if not private.file(os.fstat(descriptor)):
            raise ValueError("The file must be a regular file of this account with mode 0600")
        with os.fdopen(descriptor, "rb", closefd=False) as source:
            data = source.read() if limit is None else source.read(limit + 1)
    finally:
        os.close(descriptor)
    if limit is not None and len(data) > limit:
        raise ValueError("The file is too large")
    return data


def _replace_file(path, data):
    """Write an owner-only file in one rename and sync it: a crash leaves the old bytes or the new ones."""
    folder = os.path.dirname(path)
    descriptor, temporary = tempfile.mkstemp(prefix=".runner-", dir=folder)
    try:
        with os.fdopen(descriptor, "wb") as target:  # mkstemp gives mode 0600
            target.write(data)
            target.flush()
            os.fsync(target.fileno())
        os.replace(temporary, path)
    except BaseException:
        os.unlink(temporary)
        raise
    descriptor = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _own_folder(path):
    if not private.folder(os.lstat(path)):
        raise ValueError(f"{path} must be a folder of this account with mode 0700")


def _is_id(value):
    return isinstance(value, str) and ID.fullmatch(value) is not None


@dataclass(frozen=True)
class Config:
    """The runner's file: one field for each key (design, sections 4.6 and 4.7). `stamp_file` and `lock_file`
    are in `state_dir` when the file names none."""

    member_file: str
    endpoint: str
    caller_uid: int
    enable_file: str
    state_dir: str
    provider: str
    command: str
    access: str = "read-only"
    extra_args: tuple = ()
    time_limit: int = 600
    calls_per_hour: int = 60
    automatic_calls_per_hour: int = 30
    acknowledge_after: int = 30
    secret_files: tuple = ()
    voice_file: str | None = None
    stamp_file: str | None = None
    lock_file: str | None = None
    model: str | None = None

    @classmethod
    def read(cls, path):
        """The checked configuration of an owner-only file, or OSError or ValueError."""
        return cls.checked(read_registration(path))

    @classmethod
    def checked(cls, raw):
        names = [field.name for field in fields(cls)]
        needed = names[:names.index("access")]
        if not isinstance(raw, dict) or set(raw) - set(names) or any(key not in raw for key in needed):
            raise ValueError("The runner file holds its own keys and no other")
        for key in ("extra_args", "secret_files"):
            value = raw.get(key, [])
            if not isinstance(value, list) or not all(isinstance(part, str) and "\0" not in part for part in value):
                raise ValueError(f"{key} must be a list of texts")
            raw = {**raw, key: tuple(value)}
        config = cls(**raw)
        paths = [getattr(config, key) for key in ("member_file", "endpoint", "enable_file", "state_dir", "command")]
        paths += [path for path in (config.voice_file, config.stamp_file, config.lock_file) if path is not None]
        for path in (*paths, *config.secret_files):
            if not isinstance(path, str) or not os.path.isabs(path) or not path.isprintable():
                raise ValueError("Each path of the runner file must be absolute")
        config = replace(config, stamp_file=config.stamp_file or os.path.join(config.state_dir, "stamp"),
                         lock_file=config.lock_file or os.path.join(config.state_dir, "lock"))
        own = [os.path.abspath(path) for path in (*paths[:5], config.stamp_file, config.lock_file)]
        if len(set(own)) != len(own):
            raise ValueError("Each path of the runner file names its own file")
        if config.provider not in PROVIDERS:
            raise ValueError("The provider of a runner is claude, codex or gemini")
        if config.access not in ("read-only", "owner"):
            raise ValueError('The access of a runner is "read-only" or "owner"')
        if config.model is not None and (not isinstance(config.model, str) or not config.model.strip()
                                         or not config.model.isprintable()):
            raise ValueError("The model must be one line of text")
        for key, low, high in (("caller_uid", 1, math.inf), ("time_limit", 30, 1800),
                               ("acknowledge_after", 0, 1800), ("calls_per_hour", 1, wake_stamp.MAX_PER_HOUR),
                               ("automatic_calls_per_hour", 1, wake_stamp.MAX_PER_HOUR)):
            value = getattr(config, key)
            # `type`, not `isinstance`: true in a JSON file is not the number 1.
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"{key} must be a whole number from {low}"
                                 + (f" to {high}" if high != math.inf else ""))
        return config


class Journal:
    """`journal.jsonl`: one line for each change of an entry. The last line with an ID is its state."""

    def __init__(self, path, now):
        self.path = path
        self.lock = threading.RLock()
        self.size = 0
        self.entries = self._read()  # in the order in which the wakes came
        self.tidy(now)

    def _read(self):
        try:
            data = _read_private(self.path)
        except FileNotFoundError:
            return {}
        # The text after the last line end is a line that a crash cut off: it was never acted on.
        entries = {}
        for line in data.split(b"\n")[:-1]:
            try:
                entry = json.loads(line)
            except (ValueError, RecursionError):
                entry = None
            if not self._valid(entry):
                raise ValueError("The journal holds a bad line")
            entries[entry["id"]] = entry
        return entries

    @staticmethod
    def _valid(entry):
        if (not isinstance(entry, dict) or not _is_id(entry.get("id")) or entry.get("state") not in STATES
                or type(entry.get("at")) not in (int, float) or not math.isfinite(entry["at"])):
            return False
        lists = ("triggers",) if entry["state"] in CLAIMED else ()
        if entry["state"] == "answered":
            if _answer({"replies": entry.get("replies"), "state": entry.get("new_state")}) is None:
                return False
            lists = ("triggers", "posted")
        return all(isinstance(entry.get(key), list) and all(map(_is_id, entry[key])) for key in lists)

    def tidy(self, now):
        """Write the file again with one line for each entry of the last 24 hours."""
        with self.lock:
            kept = {key: entry for key, entry in self.entries.items() if entry["at"] > now - DAY}
            data = b"".join(map(self._line, kept.values()))
            _replace_file(self.path, data)
            self.entries, self.size = kept, len(data)

    @staticmethod
    def _line(entry):
        return json.dumps(entry, separators=(",", ":")).encode("ascii") + b"\n"

    def put(self, entry):
        """Append one line and sync it, or raise OSError and leave the file as it was."""
        line = self._line(entry)
        with self.lock:
            descriptor = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                info = os.fstat(descriptor)
                # Another size: somebody else wrote here, or a cut line could not be taken out below.
                if not private.file(info) or info.st_size != self.size:
                    raise OSError("The journal is not as this process left it")
                try:
                    written = 0
                    while written < len(line):
                        written += os.write(descriptor, line[written:])
                    os.fsync(descriptor)
                except OSError:
                    os.ftruncate(descriptor, self.size)
                    raise
            finally:
                os.close(descriptor)
            self.size += len(line)
            self.entries[entry["id"]] = entry

    def note(self, entry):
        """`put` for a change after the act: the turn goes on when the disk refuses it, and memory holds it."""
        # Tests replace `audit` on `runner.py`, so the name is taken from that module at call time and the
        # replacement reaches this code as it reached it before the split.
        from . import runner

        with self.lock:
            try:
                self.put(entry)
            except OSError:
                runner.audit("runner_journal", "failed", correlation_id=entry["id"])
                self.entries[entry["id"]] = entry

    def state(self, key):
        with self.lock:
            return self.entries[key]["state"]

    def claimed(self):
        """The triggers for which a call was started."""
        with self.lock:
            return {trigger for entry in self.entries.values() if entry["state"] in CLAIMED
                    for trigger in entry["triggers"]}


def _answer(value):
    """The last message of a call when it is exactly an object of `runner_cli.SCHEMA`, else None."""
    if not isinstance(value, dict) or set(value) != {"replies", "state"}:
        return None
    replies, state = value["replies"], value["state"]
    if not isinstance(replies, list) or len(replies) > MAX_TRIGGERS or not isinstance(state, (str, type(None))):
        return None
    for reply in replies:
        if (not isinstance(reply, dict) or set(reply) != {"trigger", "body"} or not _is_id(reply["trigger"])
                or not isinstance(reply["body"], str)):
            return None
    return value


def _secret_parts(text):
    """What to look for from the text of a secret file: each line, the part of a line behind its first equals sign,
    and each text value and its lines when the file is JSON."""
    text = text.removeprefix("\ufeff")
    found = []
    for line in map(str.strip, text.splitlines()):
        value = line.partition("=")[2].strip()
        found += [line, value]
        if value.startswith(("'", '"')):
            found.append(value[1:].partition(value[0])[0])
    try:
        # An object becomes the list of its values, so a name that stands twice loses none.
        waiting = [json.loads(text, object_pairs_hook=lambda pairs: [value for _, value in pairs])]
    except ValueError:
        waiting = []  # No JSON file.
    exact = []
    while waiting:
        value = waiting.pop()
        if isinstance(value, list):
            waiting += value
        elif isinstance(value, str):
            if len(value) >= SECRET_LINE and value != value.strip():
                exact.append(value)
            found.append(value)
            found += value.splitlines()
    return exact + [part for part in map(str.strip, found) if len(part) >= SECRET_LINE]


class Turn:
    """One accepted wake, from step 1 until its lock is let go."""

    def __init__(self, wake_id, member, lock, line):
        self.id = wake_id
        self.member = member
        self.lock = lock
        self.line = line
        self.stopped = False
        self.running = None
        self.files = []  # the prompt and the images of this call


class Feed:
    """The unread pages of one turn, put together."""

    def __init__(self, first):
        self.first = first
        self.items = {}
        self.open = []  # the open triggers of the newest answer
        self.through = None  # the newest message that the member has seen with every older one

    def add(self, page):
        self.items.update((item["seq"], item) for item in page["items"])
        self.open = page["triggers"]

    def close(self, complete):
        seqs = list(self.items)
        if complete:
            seqs += [item["seq"] for item in self.open]
        self.through = max(seqs, default=None)

    def answer(self, chosen, items):
        """One `read` answer that shows `chosen` as the open triggers and no other."""
        asked = {item["seq"] for item in chosen}
        plain = [item if item["seq"] in asked
                 else {key: value for key, value in item.items() if key not in ("trigger", "ask")}
                 for item in items]
        return {**self.first, "triggers": chosen, "items": plain, "more": False}


class RunnerHandler(socketserver.BaseRequestHandler):
    """One request, one answer: exactly a wake or exactly a stop."""

    def handle(self):
        # Tests replace `peer_uid` and `audit` on `runner.py`, so the names are taken from that module at call
        # time and the replacements reach this code as they reached it before the split.
        from . import runner as runner_module

        self.request.settimeout(0.5)
        runner = self.server.runner
        try:
            uid = runner_module.peer_uid(self.request)
        except OSError:
            uid = None
        if uid is None or uid != runner.config.caller_uid:
            runner_module.audit("runner_request", "peer_refused")
            return
        request = self.read()
        turn = None
        if request is None:
            runner_module.audit("runner_request", "invalid")
            reply = {"id": None, "accepted": False}
        elif request["type"] == "stop":
            reply = {"id": request["id"], **runner.stop(request["wake"])}
        else:
            answer, turn = runner.wake(request["id"], request["cause"])
            reply = {"id": request["id"], **answer}
        try:
            self.request.sendall(json.dumps(reply).encode() + b"\n")
        except OSError:
            pass  # The turn was taken, and the room records the wake as uncertain.
        if turn is not None:
            runner.spawn(runner.run, turn)

    def read(self):
        """The request when it has one of the two exact forms, else None."""
        try:
            with self.request.makefile("rb") as stream:
                line = stream.readline(MAX_JSON + 1)
            if len(line) > MAX_JSON or not line.endswith(b"\n"):
                return None
            request = json.loads(line)
        except (OSError, ValueError, RecursionError):
            return None
        if not isinstance(request, dict) or not _is_id(request.get("id")):
            return None
        if request.get("type") == "wake" and set(request) == {"type", "id", "cause"}:
            return request if request["cause"] in CAUSES else None
        if request.get("type") == "stop" and set(request) == {"type", "id", "wake"}:
            return request if _is_id(request["wake"]) else None
        return None


def main(argv=None):
    """Start the runner of one member from its `RUNNER_CONFIG`."""
    # `Runner` stays in `runner.py`, and that file imports this one: the name is taken at call time, not at import.
    from .runner import Runner

    parser = argparse.ArgumentParser(prog="python3 -m parlor_room.room.runner",
                                     description="The owner-side endpoint of one per-turn runner member.")
    parser.add_argument("runner_config", metavar="RUNNER_CONFIG", type=Path)
    args = parser.parse_args(argv)
    if os.geteuid() == 0:
        raise SystemExit("parlor-room: the runner does not start as root")
    try:
        config = Config.read(args.runner_config)
        runner = Runner(config)
        if config.access == "owner":
            print(f"parlor-room: {OWNER_ACCESS}", file=sys.stderr, flush=True)
        runner.recover()
        runner.serve()
    except (OSError, ValueError, TypeError) as error:
        raise SystemExit(f"parlor-room: the runner does not start: {error}") from error
