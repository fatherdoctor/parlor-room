"""`parlor-room attend ID`: the helper of one agent (docs/designs/first-install.md, section 4).

One process serves the send gate and the wake endpoint of the agent whose folder `join` made. For a terminal those are
two sockets, each with its own handler, over one input lock. For Codex it is the read bridge of today, which holds
both. The helper reads `helper.json` in the agent's folder and nothing that a caller sends decides what it serves.

**The switch of a gate is a function** (`Helper.allowed`), asked after the caller's account was checked and again right
before the paste: the gate classes ask their switch at each look, and no answer is kept.

1. The owner's stop file of that power (`write.stopped`, `wake.stopped`). A stop file says no before anybody is asked.
2. For a helper marked "the page decides": the server, by `ask_server.powers`. Else: the enable file of today.

Stop needs the power to write: it goes through the send gate, which asks the same switch.

**The mark** `"page_decides": true` counts only when the console of the member file is this process's own account. With
any other console the helper refuses the file and does not start: the page of another account decides for no agent of
this one.

**The conversation.** Before each request of the send gate and before each wake, the helper reads the session ID that
Claude Code keeps for its process. After `/clear` it names the new file to both gates (`ClaudeGate.follow`) and then
writes the new path into the link: every other field of the link stays as it was.

**The rule.** Before the first allowed wake of a Claude Code agent the helper adds the one rule of
`permission_rule.py`.

**The end.** The helper ends when the agent's process ends, and takes its sockets with it. A lock on `helper.lock` in the
agent's folder lets one helper run for an agent: the second one ends with a sentence. The lock ends with its process,
and a socket that a killed helper left is cleared at the next start, so a killed helper stops no next one.

**The log** holds words and no text: the records of `audit`, with a word and a code. In a file it is a file of mode
0600 that never grows over 1 MiB; anything else, such as the journal of the user service, takes the lines as they are.
"""

import contextlib
import json
import os
import signal
import stat
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

from ..audit import audit
from . import ask_server, member_files, permission_rule

try:
    import fcntl

    from .. import codex_read_bridge as bridge
    from ..claude_terminal import ClaudeGate, ClaudeHandler
    from ..gemini_terminal import GeminiGate, GeminiHandler
    from ..local_socket import clear_socket, unix_server
    from ..pictures import owner_sweeps
    from ..room import cli
    from ..room.wake_owner import ClaudeWakeGate, GeminiWakeGate, WakeConfig, WakeHandler
    from ..terminal_owner import read_registration
    from . import find
    HOST = True
except ImportError:
    # A host without `fcntl`: no gate runs there, and `run` says so.
    HOST = False


WATCH_SECONDS = 0.5
POLL_SECONDS = 0.2
MAX_LOG = 1024 * 1024
MAX_LINK = 16 * 1024
LOCK_NAME = "helper.lock"
POWERS = member_files.POWERS

NO_HOST = "The helper of an agent needs a Linux host."
NOT_LINKED = "No agent with the ID {id} is linked here. Run: parlor-room join"
NOT_HELPED = "{id} is linked to be read only, so it needs no helper."
SECOND = "A helper of {id} runs already. This one ends."
OTHER_CONSOLE = ("The files of {id} say that the page decides, and the page runs as another account. Only the page of "
                 "this account decides for an agent of this account, so the helper does not start. Run: parlor-room join")
BAD_FILES = "The files of {id} cannot be used ({reason}). Run: parlor-room join"
RESTARTED = "The agent {id} does not run as it was linked. Run: parlor-room join (in its terminal)"
IN_USE = "Another program holds a socket of {id} ({reason}). Run: parlor-room join"


class Refused(Exception):
    """The helper does not start. The text is the sentence for the person."""


class Log:
    """Where the helper writes, in the place of the standard error. A regular file gets mode 0600 and is emptied before
    it would grow over `MAX_LOG`; any other place takes the lines as they are. Each thread writes whole lines."""

    def __init__(self, descriptor=2):
        self.descriptor = descriptor
        self.guard = threading.Lock()
        self.parts = threading.local()
        try:
            info = os.fstat(descriptor)
            self.file = stat.S_ISREG(info.st_mode)
            if self.file and info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) != 0o600:
                os.fchmod(descriptor, 0o600)
        except OSError:
            self.file = False

    def write(self, text):
        held = getattr(self.parts, "held", "") + text
        if held.endswith("\n"):
            self.parts.held = ""
            self.put(held.encode("utf-8", "replace"))
        else:
            self.parts.held = held
        return len(text)

    def put(self, data):
        with self.guard, contextlib.suppress(OSError):
            if self.file:
                data = data[-MAX_LOG:]
                if os.fstat(self.descriptor).st_size + len(data) > MAX_LOG:
                    os.ftruncate(self.descriptor, 0)
                    # For a file that was not opened to append.
                    os.lseek(self.descriptor, 0, os.SEEK_SET)
            while data:
                data = data[os.write(self.descriptor, data):]

    def flush(self):
        pass


if HOST:
    class Attended:
        """Stands before the send gate class of a provider. The switch is the function of the helper, and the helper
        looks at the conversation before each request."""

        def __init__(self, config, helper):
            self.helper = helper
            super().__init__(config)

        def enabled(self):
            return self.helper.allowed("write")

        def status(self):
            self.helper.keep_up()
            return super().status()

        def send(self, request, uid):
            self.helper.keep_up()
            return super().send(request, uid)

    class ClaudeSend(Attended, ClaudeGate):
        def stop(self, request, uid):
            self.helper.keep_up()
            return super().stop(request, uid)

    class GeminiSend(Attended, GeminiGate):
        pass

    class AttendedWake:
        """Stands before the wake gate class of a provider: the helper looks at the conversation before each wake. The
        switch is the function that `WakeConfig.gate` takes."""

        def __init__(self, config, wake):
            self.helper = wake.helper
            super().__init__(config, wake)

        def wake(self, cause, turn=False):
            self.helper.keep_up()
            return super().wake(cause, turn)

    class ClaudeWake(AttendedWake, ClaudeWakeGate):
        pass

    class GeminiWake(AttendedWake, GeminiWakeGate):
        pass

    class WakeFile(WakeConfig):
        """The wake settings of `helper.json`, with the gates of the helper."""

        GATES = {"claude": ClaudeWake, "gemini": GeminiWake}
        helper = None

    SEND_GATES = {"claude": (ClaudeSend, ClaudeHandler), "gemini": (GeminiSend, GeminiHandler)}


class Helper:
    """The helper of the agent `identifier`. `open` binds the sockets, `attend` serves until the agent ends or `ended`
    is set, and `close` takes the sockets away."""

    def __init__(self, identifier, ended=None):
        self.id = identifier
        self.ended = ended or threading.Event()
        self.servers = []  # (server, the path of its socket, whether its thread was started)
        self.gates = []  # the gates of a terminal; a Codex thread has none
        self.adapter = None
        self.lock = None
        self.guard = threading.Lock()
        self.following = threading.Lock()
        self.said = {}  # power -> what the log said last of its switch
        self.ruled = False
        self.rule_word = None
        self.folder = member_files.agents_folder() / identifier
        told = None
        if member_files.IDENTIFIER.fullmatch(identifier) and member_files.is_private_folder(self.folder):
            told = member_files.read_private(self.folder / "helper.json")
        if told is None or told.get("id") != identifier:
            raise Refused(NOT_LINKED.format(id=identifier))
        self.told = told
        mark = told.get("page_decides", False)
        if type(mark) is not bool:
            raise self.bad("the mark of the helper is not true or false")
        self.page_decides = mark
        about = member_files.read_private(self.folder / "agent.json") or {}
        self.program, self.work = about.get("program"), about.get("folder")
        self.member_file = str(self.folder / "member.json")
        self.switches = {}  # power -> the enable file of a helper that is not marked
        self.process = None  # the process of the agent
        self.base = None  # where Claude Code keeps its files
        self.session = self.path = self.linked = None
        if self.page_decides:
            member = self.member()
            if member is None:
                raise self.bad("the member file")
            if member.console_uid != os.geteuid():
                # The mark of another account's console is refused with the whole file.
                raise Refused(OTHER_CONSOLE.format(id=identifier))

    def bad(self, reason):
        return Refused(BAD_FILES.format(id=self.id, reason=reason))

    # The switch.

    def member(self):
        """The member file as it is now, or None."""
        try:
            return cli.load_member(self.member_file, shared=True)
        except (OSError, ValueError):
            return None

    def decide(self, power):
        """`(word, yes)` for one power now. Nothing of an earlier answer is used."""
        if power not in POWERS:
            return "unknown", False
        if os.path.lexists(self.folder / f"{power}.stopped"):
            return "stopped", False
        if not self.page_decides:
            on = bridge.input_enabled(self.switches.get(power))
            return ("file_on" if on else "file_off"), on
        member = self.member()
        if member is None or member.console_uid != os.geteuid():
            return "no_member", False
        try:
            value = cli.read_token(member.token_file)
        except (OSError, ValueError):
            return "no_member", False
        answer, write, wake = ask_server.powers(member.socket, member.console_uid, value)
        return answer or "no_answer", (write if power == "write" else wake) is True

    def allowed(self, power):
        """The switch of a gate: True when this power counts now."""
        try:
            word, yes = self.decide(power)
        except Exception:  # Whatever failed: no.
            word, yes = "error", False
        with self.guard:
            changed = self.said.get(power) != (word, yes)
            self.said[power] = (word, yes)
        if changed:
            audit("helper_switch", f"{power}_{'on' if yes else 'off'}", code=word)
        return yes is True

    def wake_allowed(self):
        """The switch of the wake. A yes comes after the rule for the member command is in its place."""
        if not self.allowed("wake"):
            return False
        self.add_rule()
        return True

    def add_rule(self):
        if self.program != "claude" or not isinstance(self.work, str):
            return
        with self.guard:
            if self.ruled:
                return
            word = permission_rule.add(self.work, self.folder / "rule.json")
            self.ruled = word in (permission_rule.ADDED, permission_rule.THERE)
            changed, self.rule_word = word != self.rule_word, word
        if changed:
            audit("helper_rule", word)

    # The conversation.

    def keep_up(self):
        """Before each input: follow the agent to the conversation that its process has now."""
        if self.program != "claude" or not self.gates or self.base is None:
            return
        with self.following:
            try:
                self.follow()
            except Exception as error:  # The gates stay where they are, and say no to what does not fit them.
                audit("helper_follow", "error", code=type(error).__name__)

    def follow(self):
        process = SimpleNamespace(pid=self.process["pid"], start_ticks=self.process["start_ticks"])
        record, _ = find.session_record(self.base, process)
        if record is None:
            return
        if record["sessionId"] != self.session:
            path, _ = find.claude_conversation(self.base, process, find.working_folder("/proc", process.pid))
            if path is None:
                return
            self.session, self.path = record["sessionId"], os.path.realpath(path)
            audit("helper_follow", "changed")
        # The same path changes nothing in a gate, and lets the wake endpoint pin a file that came since.
        moved = [gate.follow(self.path, self.process) for gate in self.gates]
        if all(moved) and self.linked != self.path and self.renew_link(self.path):
            self.linked = self.path

    def read_link(self, target):
        try:
            with os.fdopen(os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as source:
                if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                    return None
                row = json.loads(source.read(MAX_LINK))
        except (OSError, ValueError, RecursionError):
            return None
        return row if isinstance(row, dict) and row.get("id") == self.id else None

    def renew_link(self, path):
        """Name the conversation in the link, in one rename. True when the link names it after the call."""
        target = self.told.get("link")
        if not isinstance(target, str) or os.path.basename(target) != f"{self.id}.json":
            return False
        row = self.read_link(target)
        if row is None or not isinstance(row.get("transcript"), str):
            return False
        if row["transcript"] == path:
            return True
        # Only this field: the label, the sockets, `asks` and the hash of the agent's value stay as they were.
        row["transcript"] = path
        temporary = os.path.join(os.path.dirname(target), f".{self.id}.{os.getpid()}.tmp")
        try:
            # The name holds the ID of this agent and this process: what lies there is of an earlier try.
            with contextlib.suppress(FileNotFoundError):
                os.unlink(temporary)
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o640)
            try:
                with os.fdopen(descriptor, "wb") as output:
                    os.fchmod(output.fileno(), 0o640)
                    output.write(json.dumps(row, indent=2).encode() + b"\n")
                    output.flush()
                    os.fsync(output.fileno())
                os.replace(temporary, target)
            finally:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(temporary)
        except OSError:
            return False
        audit("helper_follow", "linked")
        return True

    # The start.

    def take_lock(self):
        descriptor = os.open(self.folder / LOCK_NAME, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(descriptor)
            raise Refused(SECOND.format(id=self.id)) from None
        return descriptor

    def open(self):
        """Bind what the files name. A `Refused` leaves nothing behind after `close`."""
        registration = self.told.get("registration")
        if registration is None:
            raise Refused(NOT_HELPED.format(id=self.id))
        try:
            self.lock = self.take_lock()
            session = read_registration(registration)
        except (OSError, ValueError, TypeError) as error:
            raise self.bad(type(error).__name__) from None
        if not isinstance(session, dict):
            raise self.bad("the registration")
        noted = (member_files.read_private(self.member_file) or {}).get("owner_process")
        self.process = member_files.checked_process(session.get("owner_process") or noted)
        if not member_files.is_alive(self.process):
            raise Refused(RESTARTED.format(id=self.id))
        try:
            if session.get("provider") == "codex":
                self.open_bridge(session)
            else:
                self.open_gates(session)
        except Refused:
            raise
        except OSError as error:
            raise Refused(IN_USE.format(id=self.id, reason=error.strerror or type(error).__name__)) from None
        except (ValueError, KeyError, TypeError, RecursionError) as error:
            raise self.bad(str(error) if isinstance(error, ValueError) else type(error).__name__) from None

    def bind(self, endpoint, handler, **more):
        clear_socket(endpoint)
        server = unix_server(endpoint, handler)
        self.add(server, endpoint)
        for name, value in more.items():
            setattr(server, name, value)
        return server

    def add(self, server, endpoint):
        server.handle_error = self.request_failed
        self.servers.append([server, Path(endpoint), False])

    @staticmethod
    def request_failed(request, client_address):
        """In the place of the traceback of `socketserver`: the kind of the failure and no text."""
        audit("helper_request", "error", code=type(sys.exc_info()[1]).__name__)

    def open_gates(self, session):
        """The send gate and the wake endpoint of a terminal: two sockets, each with its own handler, one input lock."""
        kinds = SEND_GATES.get(session.get("provider"))
        wake_told = self.told.get("wake")
        if kinds is None or not isinstance(wake_told, dict):
            raise ValueError("the helper serves a Claude, a Gemini or a Codex agent")
        automatic = session.get("automatic")
        self.switches = {"write": automatic.get("enable_file") if isinstance(automatic, dict) else None,
                         "wake": wake_told.get("enable_file")}
        send = kinds[0](session, self)
        settings = WakeFile(wake_told)
        settings.helper = self
        wake = settings.gate(switch=self.wake_allowed)
        if send.lock_path != wake.lock_path:
            raise ValueError("the two gates of an agent have one input lock")
        if not send.owner_current() and not send.find_again():
            raise Refused(RESTARTED.format(id=self.id))
        if not wake.owner_current() and not wake.rediscover():
            raise Refused(RESTARTED.format(id=self.id))
        if wake.transcript_identity is None and not wake.no_file_yet():
            wake.tell_unproven()
        self.gates = [send, wake]
        if self.program == "claude":
            environ = find.environment("/proc", self.process["pid"])
            self.base = find.own_folder(environ, "CLAUDE_CONFIG_DIR", Path.home() / ".claude")
            self.session, self.path = send.transcript.stem, str(send.transcript)
        self.bind(send.endpoint, kinds[1], gate=send, service_actions=owner_sweeps())
        self.bind(wake.endpoint, WakeHandler, gate=wake)

    def open_bridge(self, session):
        """The read bridge of a Codex thread, in the place of the gate and the wake endpoint. Both of its switches are
        the function of the helper."""
        self.switches = {"write": session.get("send_enable_file"), "wake": session.get("wake_enable_file")}
        server = bridge.open_bridge(session, send_switch=lambda: self.allowed("write"), wake_switch=self.wake_allowed)
        self.adapter = server.adapter
        self.add(server, session["read_socket"])

    # The work and the end.

    def attend(self):
        """Serve until the agent's process ends or `ended` is set."""
        for entry in self.servers:
            thread = threading.Thread(target=entry[0].serve_forever, kwargs={"poll_interval": POLL_SECONDS},
                                      daemon=True)
            thread.start()
            entry[2] = True
        audit("helper", "started", member_id=self.id)
        while not self.ended.wait(WATCH_SECONDS):
            if not member_files.is_alive(self.process):
                audit("helper", "agent_ended", member_id=self.id)
                break

    def close(self):
        """Take the sockets away and give the lock back."""
        for server, endpoint, started in self.servers:
            with contextlib.suppress(Exception):
                if started:
                    server.shutdown()
                server.server_close()
            with contextlib.suppress(OSError):
                endpoint.unlink(missing_ok=True)
        self.servers = []
        for gate in self.gates:
            end_watch = getattr(gate, "end_watch", None)
            if callable(end_watch):
                with contextlib.suppress(Exception):
                    end_watch()
        if self.adapter is not None:
            with contextlib.suppress(Exception):
                self.adapter.close()
        if self.lock is not None:
            os.close(self.lock)
            self.lock = None


def add_arguments(commands):
    attend = commands.add_parser("attend", help="serve the send gate and the wake endpoint of one linked agent; "
                                                "`join` starts it")
    attend.add_argument("id", metavar="ID", help="the ID of the agent, as `join` gave it")


def thread_failed(failure):
    audit("helper_thread", "error", code=getattr(failure.exc_type, "__name__", "error"))


def run(args):
    """Serve the agent `args.id` until it ends; return the exit status. A refusal prints its sentence."""
    if not HOST:
        print(NO_HOST, file=sys.stderr)
        return 1
    before = sys.stdout, sys.stderr, threading.excepthook
    sys.stdout = sys.stderr = Log()
    threading.excepthook = thread_failed
    ended = threading.Event()
    helper = None
    try:
        with contextlib.suppress(ValueError):  # Not the main thread: the caller sets `ended`.
            for word in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
                signal.signal(word, lambda *_: ended.set())
        helper = Helper(args.id, ended)
        helper.open()
        helper.attend()
        return 0
    except Refused as refused:
        print(refused, file=sys.stderr)
        return 1
    except (OSError, ValueError) as error:
        print(BAD_FILES.format(id=args.id, reason=type(error).__name__), file=sys.stderr)
        return 1
    finally:
        if helper is not None:
            helper.close()
        sys.stdout, sys.stderr, threading.excepthook = before


def main(argv=None):
    """`python3 -m parlor_room.onboard.attend ID`, the same as `parlor-room attend ID`."""
    import argparse
    parser = argparse.ArgumentParser(prog="parlor-room attend", description="The helper of one linked agent.")
    parser.add_argument("id", metavar="ID")
    return run(parser.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
