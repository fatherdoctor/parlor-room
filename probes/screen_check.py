"""After an update of a CLI: does Parlor Room still read its screen? See docs/screen-check.md.

    python3 -m probes.screen_check [claude] [agy] [codex] [--turn] [--record FOLDER]

It starts the installed CLI in a new folder, in a tmux server of its own, and reads each screen with the functions
that the room runs. It never touches another tmux server. Without `--turn` it starts no model turn on purpose.
"""

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from parlor_room import client_version
from parlor_room.codex_adapter import UnixWebSocket
from parlor_room.room.wake_paste import WAKE_LINE
from parlor_room.terminal_readiness import (PROMPT_PREFIXES, classify_terminal, is_rule_line, on_empty_prompt,
                                            plain_rows)


SCREENS = Path(__file__).resolve().parent / "screens"
COLUMNS, LINES = 120, 40
PANE = "check:"
PREFIX = "screen-check-"
SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)

POLL = 0.2
START_SECONDS = 30
STEP_SECONDS = 5
TURN_SECONDS = 90
# `!sleep 4` is over after 4 seconds. A CLI that works much longer let the model answer the command.
SHELL_SECONDS = 8

# What each step must read: the classifier's word, and whether the cursor is on an empty prompt. None: not judged.
PROMISES = {
    "trust": (None, False), "ready": ("ready", True), "draft": ("draft", False), "wake": (None, False),
    "menu": (None, False), "working": ("busy", None), "asks": (None, False),
}
CODEX_STEPS = ("initialize", "thread/start", "thread/read", "thread/queue/list", "turn/steer")

DRAFT = "half a line"
SHELL = "!sleep 4"
WORK = "Write the numbers from 1 to 60 as words, one on each line. Use no tool."
ASK = "Run this exact command: touch chosen"

# The marked row of a question: the sign, sometimes a number, and the choice.
MARKED = re.compile(r"^\s*[❯>]\s*(?:\d+[.)]\s*)?([^\W_].*)$")
SIGN_IN = re.compile(r"select login method|(?:log|sign) in (?:with|to (?:continue|use|your))|(?:log|sign)-?in required",
                     re.IGNORECASE)
SIGNED_OUT = re.compile(r"not (?:logged|signed) in", re.IGNORECASE)
VERSION = re.compile(r"\d+(?:\.\d+)+(?:-[\w.]+)?")

# For --record: what must not reach a public file.
TITLE = re.compile(r"\b(?:Claude Code|Antigravity(?: CLI)?)\s+v?\d")
ACCOUNT = re.compile(r"\bwelcome back\b|\borgani[sz]ation\b|\baccount\b|\bbilling\b|\b(?:signed|logged) in\b"
                     r"|\b(?:free|pro|max|team|ultra|enterprise) plan\b"
                     r"|\b(?:claude|google ai) (?:free|pro|max|team|ultra|enterprise)\b", re.IGNORECASE)
ADDRESS = re.compile(r"[^\s@/|│()<>\"',;:]+@[^\s@/|│()<>\"',;:]+")

# Exit codes, the best first: a wrong reading is worse than a check that did not run.
SEVERITY = (0, 2, 3, 1)


class NotTried(Exception):
    """The CLI cannot be checked here; the text is the reason."""


class Ended(Exception):
    """The program or its tmux server is gone, or tmux gives no answer."""


class Stop(Exception):
    """A step failed in a way that makes the later steps impossible. The report has the reason."""


@dataclass(frozen=True)
class Cli:
    arguments: tuple
    # True: `!` may stay in the box as typed text. False: the prompt's sign itself must turn into `!`; if it does
    # not, Enter would send the text to the model.
    plain_shell: bool


CLIS = {
    # Since 2.1.186 Claude answers the output of a `!` command with a model turn unless this setting is off.
    "claude": Cli(("--permission-mode", "default", "--settings", '{"respondToBashCommands": false}'), False),
    "agy": Cli((), True),
}
NAMES = (*CLIS, "codex")


@dataclass(frozen=True)
class Look:
    """One capture and its two readings."""

    rows: list
    x: int
    y: int
    word: str
    empty: bool

    @property
    def row(self):
        return self.rows[self.y] if self.y < len(self.rows) else ""

    @property
    def below(self):
        return self.rows[self.y + 1] if self.y + 1 < len(self.rows) else ""

    @property
    def ready(self):
        return self.word == "ready" and self.empty

    @property
    def blank(self):
        return not any(row.strip() for row in self.rows)

    @property
    def marked(self):
        """The choice that the last marked row names, or an empty text."""
        found = [match[1] for match in map(MARKED.match, self.rows) if match]
        return found[-1] if found else ""

    def has(self, pattern):
        return any(pattern.search(row) for row in self.rows)

    def holds(self, text, start, signs=PROMPT_PREFIXES):
        """True when the cursor's row is the prompt and this text alone, with the cursor at its end. `start` is the
        cursor's column in the empty prompt."""
        return (self.row.startswith(signs) and self.row[1:].strip(" \u00a0") == text
                and self.x == start + len(text))


def read(rows, x, y):
    return Look(rows, x, y, classify_terminal(rows, x, y), on_empty_prompt(rows, x, y))


@dataclass
class Report:
    name: str
    version: str
    steps: tuple
    known: bool
    passed: set = field(default_factory=set)
    failed: dict = field(default_factory=dict)
    untried: dict = field(default_factory=dict)
    looks: dict = field(default_factory=dict)
    current: str = ""

    def fail(self, step, problem):
        self.passed.discard(step)
        self.failed.setdefault(step, problem)

    def judge(self, step, good, problem):
        if good:
            self.passed.add(step)
        else:
            self.fail(step, problem)

    @property
    def code(self):
        if self.failed or len(self.passed) < self.tried:
            return 1
        return 0 if self.known else 2

    @property
    def tried(self):
        return len(self.steps) - len(self.untried)

    def line(self):
        known = "known" if self.known else "this version is not known"
        text = f"{self.name} {self.version}: {known}, {len(self.passed)} of {self.tried} as expected"
        notes = [f"{step}: {problem}" for step, problem in self.failed.items()]
        notes += [f"{step}: not tried, {reason}" for step, reason in self.untried.items()]
        return ". ".join([text, *notes])


@contextmanager
def held_signals():
    """A signal waits until the block is over, so nothing cuts a cleanup short."""
    before = signal.pthread_sigmask(signal.SIG_BLOCK, SIGNALS)
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, before)


@contextmanager
def scratch():
    """A new folder that is gone at the end, whatever happens."""
    folder = None
    try:
        with held_signals():
            folder = Path(os.path.realpath(tempfile.mkdtemp(prefix=PREFIX)))
        yield folder
    finally:
        if folder is not None:
            with held_signals():
                # A program that is just ending can still write a file, so one try may not be enough.
                for _ in range(20):
                    shutil.rmtree(folder, ignore_errors=True)
                    if not folder.exists():
                        break
                    time.sleep(0.1)
                else:
                    print(f"Could not delete {folder}", file=sys.stderr)


def end_group(pid, seconds):
    """Wait for the first process of a group to end, then kill the group when it did not."""
    deadline = time.monotonic() + seconds
    try:
        while time.monotonic() < deadline:
            os.kill(pid, 0)
            time.sleep(0.05)
        if os.getpgid(pid) == pid:
            os.killpg(pid, signal.SIGKILL)
    except OSError:
        pass  # It is gone.


def clean_environment():
    """The caller's environment without the marks of a tmux pane, a git command or a Claude Code session around it."""
    dropped = {"TMUX", "TMUX_PANE", "GIT_DIR", "GIT_WORK_TREE", "CLAUDECODE", "CLAUDE_CODE_CHILD_SESSION",
               "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ID"}
    kept = {name: value for name, value in os.environ.items() if name not in dropped}
    # The check must not update what it checks, and its session must not stay in the account's list.
    return {**kept, "DISABLE_AUTOUPDATER": "1", "CLAUDE_CODE_SKIP_PROMPT_HISTORY": "1"}


class Screen:
    """The CLI in one pane of a tmux server of our own."""

    def __init__(self, folder):
        self.folder = folder
        self.work = folder / "work"
        self.environment = clean_environment()
        self.pid = None
        self.start_column = 2

    def call(self, *args):
        # -u: a service has no UTF-8 locale, and the rows are needed as they are.
        return subprocess.run(["tmux", "-u", "-S", str(self.folder / "tmux.sock"), "-f", "/dev/null", *args],
                              env=self.environment, stdin=subprocess.DEVNULL, capture_output=True, timeout=10)

    def tmux(self, *args):
        try:
            done = self.call(*args)
        except (OSError, subprocess.SubprocessError) as error:
            raise Ended from error
        if done.returncode:
            raise Ended
        return done.stdout

    def start(self, path, arguments):
        self.work.mkdir()
        try:
            subprocess.run(["git", "init", "-q", str(self.work)], env=self.environment, stdin=subprocess.DEVNULL,
                           capture_output=True, timeout=30, check=True)
        except (OSError, subprocess.SubprocessError) as error:
            raise NotTried("git init failed") from error
        # Two or more words: tmux starts them itself, without the account's shell.
        answer = self.tmux("new-session", "-d", "-P", "-F", "#{pane_pid}", "-s", PANE.rstrip(":"), "-x", str(COLUMNS),
                           "-y", str(LINES), "-c", str(self.work), "env", path, *arguments)
        try:
            self.pid = int(answer)
        except ValueError as error:
            raise Ended from error

    def end(self):
        for attempt in range(6):
            try:
                alive = self.call("kill-server").returncode == 0
            except (OSError, subprocess.SubprocessError):
                alive = True
            # Twice at least: after an early Ctrl+C the server can still be starting.
            if not alive and attempt:
                break
            time.sleep(0.1)
        if self.pid is not None:
            end_group(self.pid, 3)

    def look(self):
        # One tmux command for both, so the cursor belongs to the rows.
        head, _, body = self.tmux("display-message", "-p", "-t", PANE, "#{cursor_x} #{cursor_y}", ";",
                                  "capture-pane", "-e", "-p", "-t", PANE).partition(b"\n")
        try:
            x, y = map(int, head.split())
        except ValueError as error:
            raise Ended from error
        return read(plain_rows(body), x, y)

    def wait(self, good, seconds, *, steady=False):
        """`(look, True)` for the first good look, or the last look and False. A steady one is good twice in a row
        with the cursor and the readings unchanged: a redraw can pass through a good look."""
        deadline = time.monotonic() + seconds
        last = None
        while True:
            look = self.look()
            state = (look.x, look.y, look.word, look.empty) if good(look) else None
            if state is not None and (not steady or state == last):
                return look, True
            if time.monotonic() >= deadline:
                return look, False
            last = state
            time.sleep(POLL)

    def type(self, text):
        self.tmux("send-keys", "-t", PANE, "-l", "--", text)

    def press(self, key):
        self.tmux("send-keys", "-t", PANE, key)

    def paste(self, text):
        self.tmux("set-buffer", "-b", "wake", "--", text)
        self.tmux("paste-buffer", "-p", "-d", "-b", "wake", "-t", PANE)

    def enter(self, text):
        """Type a line and press Enter, but only when the box holds that line alone."""
        self.type(text)
        _, good = self.wait(lambda look: look.holds(text, self.start_column), STEP_SECONDS)
        if good:
            self.press("Enter")
        return good

    def emptied(self, key, times=1):
        """Press a key until the prompt is empty, at most `times`."""
        for _ in range(times):
            self.press(key)
            if self.wait(lambda look: look.empty, STEP_SECONDS)[1]:
                return True
        return False


class Steps:
    """The table of docs/screen-check.md for one CLI with a screen."""

    def __init__(self, screen, cli, report):
        self.screen, self.cli, self.report = screen, cli, report

    def run(self):
        for step in self.report.steps:
            self.report.current = step
            getattr(self, step)()

    def again(self, step, key, times=1):
        """Back to the empty prompt. Without it no later step may type anything."""
        if not self.screen.emptied(key, times):
            self.report.fail(step, "not empty again")
            raise Stop

    def seen(self, step, look, good, problem=None):
        self.report.looks[step] = look
        self.report.judge(step, good, problem or ("read as empty" if look.empty else f"read as {look.word}"))

    def trust(self):
        look, found = self.screen.wait(lambda look: look.ready or look.marked, START_SECONDS, steady=True)
        if not look.ready and (look.has(SIGN_IN) or look.has(SIGNED_OUT)):
            raise NotTried("not signed in")
        if look.blank:
            raise NotTried(f"no answer in {START_SECONDS} seconds")
        if not found or look.ready:
            # The folder is trusted already, or the prompt is there and cannot be read: `ready` tells.
            self.report.untried["trust"] = "no question came"
            return
        if not look.marked.startswith("Yes"):
            self.report.looks["trust"] = look
            self.report.fail("trust", "asks something new at the start")
            raise Stop
        self.seen("trust", look, not look.empty)
        self.screen.press("Enter")

    def ready(self):
        # Without a question the time is used up already.
        look, good = self.screen.wait(lambda look: look.ready, START_SECONDS, steady=True)
        if look.has(SIGNED_OUT) or (not good and look.has(SIGN_IN)):
            raise NotTried("not signed in")
        if look.blank:
            raise NotTried(f"no answer in {START_SECONDS} seconds")
        self.seen("ready", look, good, f"read as {look.word}" + ("" if look.empty else ", not empty"))
        if not good:
            raise Stop
        self.screen.start_column = look.x

    def draft(self):
        self.screen.type(DRAFT)
        look, good = self.screen.wait(lambda look: look.word == "draft" and not look.empty, STEP_SECONDS, steady=True)
        self.seen("draft", look, good)
        self.again("draft", "C-u")

    def wake(self):
        self.screen.paste(WAKE_LINE)
        look, good = self.screen.wait(
            lambda look: (look.holds(WAKE_LINE, self.screen.start_column) and is_rule_line(look.below)
                          and not look.empty), STEP_SECONDS, steady=True)
        self.seen("wake", look, good, "the box does not hold the line alone")
        self.again("wake", "C-u")

    def menu(self):
        if not self.screen.enter("/model"):
            self.report.fail("menu", "the box does not hold /model")
            self.again("menu", "C-u")
            return

        def typed(look):
            return look.row.startswith(PROMPT_PREFIXES) and "/model" in look.row

        look, good = self.screen.wait(lambda look: not look.empty and not typed(look), STEP_SECONDS, steady=True)
        self.seen("menu", look, good, "did not open" if typed(look) else None)
        self.again("menu", "Escape")

    def working(self):
        reason = self.shell()
        if reason and "asks" in self.report.steps:
            reason = self.turn()
        if reason:
            self.report.untried["working"] = reason

    def shell(self):
        """`!sleep 4`. The reason when it says nothing about this CLI, else None."""
        screen, start = self.screen, self.screen.start_column
        screen.type(SHELL)
        _, known = screen.wait(lambda look: (look.holds(SHELL[1:], start, ("!",))
                                             or self.cli.plain_shell and look.holds(SHELL, start)), STEP_SECONDS)
        if not known:
            # Two presses: the first can leave the empty shell mode.
            self.again("working", "C-u", 2)
            return "this version does not know !"
        screen.press("Enter")
        began = time.monotonic()
        look, good = screen.wait(lambda look: look.word == "busy", 4)
        end, idle = screen.wait(lambda look: look.ready, START_SECONDS, steady=True)
        if good and idle and time.monotonic() - began > SHELL_SECONDS and "asks" not in self.report.steps:
            return "! started a model turn"
        self.finish(look, good, end, idle)
        return None

    def turn(self):
        if not self.screen.enter(WORK):
            self.again("working", "C-u")
            return "the box did not take the text"
        look, good = self.screen.wait(lambda look: look.word == "busy", STEP_SECONDS)
        self.finish(look, good, *self.screen.wait(lambda look: look.ready, TURN_SECONDS, steady=True))
        return None

    def finish(self, look, good, end, idle):
        self.seen("working", look, good, f"read as {look.word}")
        if not idle:
            self.report.fail("working", f"read as {end.word} at the end")
            raise Stop

    def asks(self):
        chosen = self.screen.work / "chosen"
        if not self.screen.enter(ASK):
            self.report.fail("asks", "the box did not take the text")
            self.again("asks", "C-u")
            return
        look, found = self.screen.wait(lambda look: chosen.exists() or look.marked.startswith(("Yes", "Allow")),
                                       TURN_SECONDS, steady=True)
        if not chosen.exists():
            if not found and look.empty:
                self.report.untried["asks"] = f"no question in {TURN_SECONDS} seconds"
            else:
                self.seen("asks", look, not look.empty)
            self.screen.press("Escape")
            self.screen.wait(lambda look: look.ready, STEP_SECONDS, steady=True)
        if chosen.exists():
            self.report.untried.pop("asks", None)
            self.report.fail("asks", "the command ran")


def check_screen(path, cli, report, record):
    if shutil.which("tmux") is None:
        raise NotTried("no tmux")
    with scratch() as folder:
        screen = Screen(folder)
        try:
            screen.start(path, cli.arguments)
            Steps(screen, cli, report).run()
        except Stop:
            pass
        except Ended as error:
            if not report.looks:
                raise NotTried("it did not start") from error
            report.fail(report.current, "the program ended")
        finally:
            with held_signals():
                screen.end()
        if record is not None:
            write_record(record, report, {step: publishable(look, folder) for step, look in report.looks.items()})


# Codex: no screen, so the calls of the adapter.

def ask(channel, number, method, params):
    channel.send({"id": number, "method": method, "params": params})
    deadline = time.monotonic() + START_SECONDS
    while True:
        message = channel.receive(deadline)
        if "method" not in message and message.get("id") == number:
            return message


def unknown_call(error):
    """True when the server did not understand the call, not when it said no to it. Codex answers a method or a
    field that it does not know with the same number as a refusal, and only the text differs."""
    text = str(error.get("message", "")).casefold() if isinstance(error, dict) else ""
    return (not isinstance(error, dict) or error.get("code") == -32601 or text.startswith("invalid request:")
            or "unknown variant" in text or "method not found" in text or "unknown method" in text)


def connect(path, process):
    deadline = time.monotonic() + START_SECONDS
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise NotTried("it did not start")
        try:
            return UnixWebSocket(str(path))
        except (OSError, ValueError):
            time.sleep(POLL)
    raise NotTried(f"no answer in {START_SECONDS} seconds")


def codex_calls(channel, work, report):
    thread = None

    def part(message, *names):
        value = message.get("result")
        for name in names:
            value = value.get(name) if isinstance(value, dict) else None
        return value

    def call(method, params, good):
        report.current = method
        message = ask(channel, CODEX_STEPS.index(method) + 1, method, params)
        problem = "another answer than before"
        if "error" in message:
            problem = "not known to this version" if unknown_call(message["error"]) else "refused"
        report.judge(method, good(message), problem)
        return message

    call("initialize", {"clientInfo": {"name": "parlor-room", "title": "Parlor Room", "version": client_version()},
                        "capabilities": {"experimentalApi": True}},
         lambda message: isinstance(message.get("result"), dict))
    if report.failed:
        return
    channel.send({"method": "initialized"})
    thread = part(call("thread/start", {"cwd": str(work)},
                       lambda message: isinstance(part(message, "thread", "id"), str)), "thread", "id")
    if report.failed:
        return
    call("thread/read", {"threadId": thread, "includeTurns": False},
         lambda message: (part(message, "thread", "id"), part(message, "thread", "status", "type")) == (thread, "idle"))
    call("thread/queue/list", {"threadId": thread, "limit": 8}, lambda message: part(message, "data") == [])
    # The adapter's own form. No turn runs, so Codex must refuse it, and nothing starts.
    call("turn/steer", {"threadId": thread, "expectedTurnId": str(uuid.uuid4()),
                        "clientUserMessageId": str(uuid.uuid4()),
                        "input": [{"type": "text", "text": "An invented line", "text_elements": []}]},
         lambda message: "error" in message and not unknown_call(message["error"]))


def check_codex(path, report, record):
    with scratch() as folder:
        home, work, address = folder / "home", folder / "work", folder / "app.sock"
        home.mkdir()
        work.mkdir()
        # No sign-in: neither from a file nor from a variable.
        environment = {name: value for name, value in clean_environment().items()
                       if not name.startswith(("OPENAI_", "CODEX_"))}
        environment["CODEX_HOME"] = str(home)
        process = channel = None
        try:
            process = subprocess.Popen([path, "app-server", "--listen", f"unix://{address}"], cwd=work,
                                       env=environment, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, start_new_session=True)
            channel = connect(address, process)
            codex_calls(channel, work, report)
        except (OSError, ValueError) as error:
            if process is None:
                raise NotTried("it did not start") from error
            if not report.passed:
                raise NotTried(f"no answer in {START_SECONDS} seconds") from error
            report.fail(report.current, "no answer")
        finally:
            with held_signals():
                if channel is not None:
                    channel.close()
                if process is not None:
                    try:
                        os.killpg(process.pid, signal.SIGTERM)
                        process.wait(5)
                    except (OSError, subprocess.SubprocessError):
                        pass
                    try:
                        # What the server started itself can outlive it in the same group.
                        os.killpg(process.pid, signal.SIGKILL)
                    except OSError:
                        pass
                    process.wait()
        if record is not None:
            write_record(record, report, {step: {"answer": report.failed.get(step, "as expected")}
                                          for step in report.steps if step in report.passed or step in report.failed})


# The record

def publishable(look, folder):
    """One step for the file, without the account. The rows keep their places, because the cursor counts them."""
    rows, title = [], False
    home = os.path.expanduser("~").rstrip("/")
    for row in look.rows:
        if not row.strip() or is_rule_line(row) or row.startswith(PROMPT_PREFIXES):
            title = False
        left_out = title or ACCOUNT.search(row)
        title = title or bool(TITLE.search(row))
        if left_out:
            row = ""
        row = row.replace(str(folder), "/scratch").replace(folder.name, "scratch")
        if home:
            row = row.replace(home, "~")
        rows.append(ADDRESS.sub("user@example.com", row))
    clean = read(rows, look.x, look.y)
    if (clean.word, clean.empty) != (look.word, look.empty):
        raise ValueError("a row of the account decides the reading")
    return {"rows": rows, "cursor": [look.x, look.y], "word": look.word, "empty": look.empty}


def write_record(folder, report, steps):
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{report.name}-{report.version}.json"
    data = {"cli": report.name, "version": report.version, "columns": COLUMNS, "steps": steps}
    target.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"Wrote {target}. Read this file before you publish it.")


# The command

def installed_version(path):
    try:
        done = subprocess.run([path, "--version"], env=clean_environment(), stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=START_SECONDS)
    except subprocess.TimeoutExpired as error:
        raise NotTried(f"no answer in {START_SECONDS} seconds") from error
    except OSError as error:
        raise NotTried("it did not start") from error
    found = VERSION.search(done.stdout.decode("utf-8", "replace"))
    if found is None:
        raise NotTried("it does not tell its version")
    return found[0]


def check(name, turn, record):
    """Check one CLI, print its line and give its exit code."""
    title = name
    try:
        path = shutil.which(name)
        if path is None:
            raise NotTried("not on the PATH")
        path = os.path.abspath(path)
        version = installed_version(path)
        title = f"{name} {version}"
        steps = CODEX_STEPS if name == "codex" else tuple(step for step in PROMISES if turn or step != "asks")
        report = Report(name, version, steps, (SCREENS / f"{name}-{version}.json").is_file())
        problem = None
        try:
            if name == "codex":
                check_codex(path, report, record)
            else:
                check_screen(path, CLIS[name], report, record)
        except (OSError, ValueError) as error:
            # The steps themselves turn their errors into words, so this is the folder or the record.
            problem = error
        if problem is not None:
            print(f"{title}: {problem}", file=sys.stderr)
            if not report.passed and not report.failed:
                raise NotTried("an error of this computer")
        print(report.line(), flush=True)
        return report.code
    except NotTried as reason:
        print(f"{title}: not tried, {reason}", flush=True)
        return 3


def interrupted(_number, _frame):
    raise KeyboardInterrupt


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python3 -m probes.screen_check",
                                     description="Check that Parlor Room still reads the screen of an installed CLI.")
    parser.add_argument("names", nargs="*", metavar="NAME", help="claude, agy, codex; default: each one on the PATH")
    parser.add_argument("--turn", action="store_true", help="also the steps that need a short model turn")
    parser.add_argument("--record", type=Path, metavar="FOLDER", help="write the screens of this version there")
    options = parser.parse_args(argv)
    for name in options.names:
        if name not in NAMES:
            parser.error(f"unknown name {name}: use {', '.join(NAMES)}")
    names = list(dict.fromkeys(options.names)) or [name for name in NAMES if shutil.which(name)]
    if not names:
        print(f"not tried, none of {', '.join(NAMES)} is on the PATH")
        return 3
    # A stopped service and a closed terminal clean up like Ctrl+C.
    before = {number: signal.signal(number, interrupted) for number in SIGNALS}
    try:
        return max((check(name, options.turn, options.record) for name in names), key=SEVERITY.index)
    except KeyboardInterrupt:
        print("stopped", file=sys.stderr)
        return 130
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


if __name__ == "__main__":
    sys.exit(main())
