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

**The conversation.** Before each input, the helper reads the session ID that Claude Code keeps for its process. After
`/clear` it names the new file to both gates (`ClaudeGate.follow`) and then writes the new path into the link: every
other field of the link stays as it was. `session.json` gets the path when the file is there and the wake gate pinned it.

**The look** (docs/designs/relink-after-a-restart.md, sections 4 and 7). The helper does not end with the agent: it
binds its sockets also while the session is away, answers `status` with the word of the last search, and looks. A look
comes each `LOOK_SECONDS`, each `AWAY_LOOK_SECONDS` in the first 60 seconds away, and before each input. It types
nothing. When the registered process is gone, both gates search under the input lock (`RegisteredGate.search`); a send
or a wake that holds the lock leaves the search to the next look. No gate takes another process unless the transcript is
there and is the file that the wake gate pinned. A question `status` never searches, and it never asks the switch of an
input.

**The three files.** Each look compares `session.json`, `member.json` and the link with the process of the gates, and
writes what differs, each in one rename and in that order. It writes only when both gates name the same process and the
transcript is the file that the wake gate pinned, and only without a wait for the lock of `join` and `leave`. After
the three writes of a relink the wake gate sends one `idle` note. The link never comes before the other two: a new
conversation goes into it only when they name the process.

The note of the first wake (`room/wake_first.py`) names `session.json` by its inode and its time. So the helper takes
that note along with each write of `session.json` (`put_session`), and the file that was pinned stays the only one. A
helper that starts with another file at that path pins none, also while the process of the session lives.

**The trial** of a relink that no record proved stands as `trial` in `session.json`: `open`, then `used` before the one
paste, which is refused when that word cannot be written. While the word is there, `member.json` keeps the old process.
A helper that starts with `used` types nothing.

**Codex.** The bridge connects again by itself. When the process of `member.json` ended, the helper writes the process
of the one agent that `find.agents` gives for this thread and this app-server socket, and else nothing.

**The end of an old app-server** (section 8 of that design). Whoever starts an app-server at a socket path calls
`wait_end` first, a start script as `python3 -m parlor_room.onboard.attend --wait-end PATH`. After the limit nothing may
be started, and the note `app_server.json` names the old process for the bridge of each agent at that path.

**The permission requests.** When the server runs as another account than the agent, the helper can relay answers
from the page. Claude Code's hook connects on a private socket. The Antigravity CLI gate reads its own screen and
opens requests directly with the relay. Each look puts `"approvals": true` in a writable link while the relay exists
and the `permissions.on` mark is present. The relay checks the mark again before an answer.

**The rule.** Before the first allowed wake of a Claude Code agent the helper adds the one rule of
`permission_rule.py`.

**The end.** A signal ends the helper with status 0, and it takes its sockets with it. So does another version of
Parlor Room on the disk, after the input lock is free. When one of its sockets stops to serve, the helper ends with an
error, and what keeps it starts it whole. A lock on `helper.lock` in the agent's folder lets one helper run for an
agent: the second one ends with a sentence. The lock ends with its process, and a socket that a killed helper left is
cleared at the next start, so a killed helper stops no next one. At its start the helper deletes the tmux buffers
`parlor-room-probe-PID` of processes that ended: after a kill such a buffer holds the text of a message.

**The log** holds words and no text: the records of `audit`, with a word and a code. In a file it is a file of mode
0600 that never grows over 1 MiB; anything else, such as the journal of the user service, takes the lines as they are.
"""

import contextlib
import json
import os
import re
import signal
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

from ..audit import audit
from ..version import version
from . import ask_server, member_files, permission_rule
from .claude_permissions import MARK as PERMISSIONS_MARK
from .paths import socket_folder

try:
    import fcntl

    from .. import codex_read_bridge as bridge
    from ..claude_terminal import ClaudeGate, ClaudeHandler
    from ..gemini_terminal import GeminiGate, GeminiHandler, MenuAnswers
    from ..local_socket import clear_socket, unix_server
    from ..permission_relay import PermissionRelay, ProducerHandler, separated
    from ..pictures import owner_sweeps
    from ..room import cli
    from ..room.wake_first import FirstNote
    from ..room.wake_owner import NO_FILE, ClaudeWakeGate, GeminiWakeGate, WakeConfig, WakeHandler
    from ..terminal_readiness import is_rule_line
    from ..terminal_owner import (AWAY_LOOK_SECONDS, END_WAIT_SECONDS, LOOK_SECONDS, NONE, OPEN, USED, Trial,
                                  read_registration)
    from . import find
    HOST = True
except ImportError:
    # A host without `fcntl`: no gate runs there, and `run` says so.
    HOST = False


POLL_SECONDS = 0.2
END_LOOK_SECONDS = 0.5  # between two looks at an old app-server that ends
# So long after the session went away, the looks come each `AWAY_LOOK_SECONDS`.
AWAY_SECONDS = 60
# The longest wait of an ending helper for the lock of its files. `join` waits longer than this for the end.
SETTLE_SECONDS = 1
MAX_LOG = 1024 * 1024
MAX_LINK = 16 * 1024
LOCK_NAME = "helper.lock"
POWERS = member_files.POWERS
# The buffer of a paste (`Gate.paste`), with the number of the process that made it.
BUFFER = re.compile(r"parlor-room-probe-(\d{1,10})")

NO_HOST = "The helper of an agent needs a Linux host."
NOT_LINKED = "No agent with the ID {id} is linked here. Run: parlor-room join"
NOT_HELPED = "{id} is linked to be read only, so it needs no helper."
SECOND = "A helper of {id} runs already. This one ends."
OTHER_CONSOLE = ("The files of {id} say that the page decides, and the page runs as another account. Only the page of "
                 "this account decides for an agent of this account, so the helper does not start. Run: parlor-room join")
BAD_FILES = "The files of {id} cannot be used ({reason}). Run: parlor-room join"
IN_USE = "Another program holds a socket of {id} ({reason}). Run: parlor-room join"
NOT_ENDED = "Codex did not end. Its old app-server still runs at {path}, so no new one may start there."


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
        looks at the session before each input. A question `status` only reads: the helper looks by the clock."""

        status_read_only = True

        def __init__(self, config, helper):
            self.helper = helper
            super().__init__(config)

        def enabled(self):
            return self.helper.allowed("write")

        def status_switch(self):
            return self.helper.shown("write")

        def search_guard(self):
            return super().search_guard() or self.helper.search_guard()

        def before_paste(self):
            super().before_paste()
            self.helper.trial_written(self)

        def send(self, request, uid):
            self.helper.keep_up()
            return super().send(request, uid)

    class ClaudeSend(Attended, ClaudeGate):
        def stop(self, request, uid):
            self.helper.keep_up()
            return super().stop(request, uid)

    class GeminiSend(Attended, GeminiGate):
        def classify_screen(self, lines, cursor_x, cursor_y):
            reason = super().classify_screen(lines, cursor_x, cursor_y)
            if self.helper.program == "agy":
                # The last rule separates a menu from the text above it. A menu that cannot be answered on the
                # page can still require an answer in the terminal.
                rule = next((index for index in range(len(lines) - 1, 0, -1) if is_rule_line(lines[index])), None)
                if rule is not None and lines[rule - 1] in ("Command", "Create file", "Pending edit", "File access"):
                    return "dialog"
            return reason

    class ScreenAnswers(MenuAnswers):
        """Its cards also say how wide the terminal is: a line break there can be a wrap of the terminal."""

        @staticmethod
        def content(menu):
            content = MenuAnswers.content(menu)
            # The second row of a menu is the rule over the whole width.
            content["context"]["Terminal"] = f"As the terminal shows it at {len(menu.rows[1])} columns."
            return content

    class AttendedWake:
        """Stands before the wake gate class of a provider: the helper looks at the conversation before each wake. The
        switch is the function that `WakeConfig.gate` takes."""

        def __init__(self, config, wake):
            self.helper = wake.helper
            super().__init__(config, wake)

        def search_guard(self):
            return super().search_guard() or self.helper.search_guard()

        def before_paste(self):
            super().before_paste()
            self.helper.trial_written(self)

        def wake(self, cause, turn=False):
            self.helper.keep_up()
            return super().wake(cause, turn)

    class ClaudeWake(AttendedWake, ClaudeWakeGate):
        pass

    class GeminiWake(AttendedWake, GeminiWakeGate):
        def __init__(self, config, wake):
            super().__init__(config, wake)
            # A Gemini transcript has no first-wake proof, but a relink still keeps its pin with the registration.
            self.first = FirstNote(wake.registration, self.stamp_file, self.transcript)
            note = self.first.read()
            if note is not None and note["state"] == "proven":
                identity = note.get("file")
                if (not isinstance(identity, list) or len(identity) != 2
                        or any(type(number) is not int or number < 0 for number in identity)):
                    raise ValueError("The saved transcript identity cannot be read")
                self.transcript_identity = tuple(identity)

    class WakeFile(WakeConfig):
        """The wake settings of `helper.json`, with the gates of the helper."""

        GATES = {"claude": ClaudeWake, "gemini": GeminiWake}
        helper = None

    SEND_GATES = {"claude": (ClaudeSend, ClaudeHandler), "gemini": (GeminiSend, GeminiHandler)}


class Helper:
    """The helper of the agent `identifier`. `open` binds the sockets, `attend` serves and looks until `ended` is set,
    and `close` takes the sockets away."""

    permissions = None  # the permission relay of a terminal whose server is another account

    def __init__(self, identifier, ended=None):
        self.id = identifier
        self.ended = ended or threading.Event()
        self.servers = []  # (server, the path of its socket, whether its thread was started)
        self.gates = []  # the send gate and the wake gate of a terminal; a Codex thread has none
        self.adapter = None
        self.lock = None
        self.guard = threading.Lock()
        self.following = threading.Lock()
        self.writing = threading.Lock()  # one writer of the three files in this process
        self.version = version()  # the code that this process runs
        self.closing = False
        self.broken = False  # a socket stopped to serve
        self.input = None  # the input lock, held from the look that found another version to the end
        self.trial = None  # the one trial of both gates
        self.trial_noted = None  # its word in `session.json`, as far as this process knows
        self.thread = None  # (the thread, the app-server socket) of a Codex agent
        self.idle_owed = False  # a relink was written, and its `idle` note is not out
        self.synced = False  # the last comparison left the three files as the gates are
        self.away_since = None
        self.words = {}  # gate -> the last word of its search that the log said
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

    def shown(self, power):
        """The switch for a question `status`: it only looks, and writes no record."""
        try:
            return self.decide(power)[1] is True
        except Exception:  # Whatever failed: no.
            return False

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

    # The look.

    def keep_up(self):
        """Before each input: one look at the session. The version and the `idle` note are the clock's alone."""
        if self.gates:
            self.look_session()

    def look(self):
        """One look by the clock. It types nothing."""
        if version() != self.version:
            self.end_for_version()
            return
        if self.gates:
            written = self.look_session()
            there = all(gate.owner_current() for gate in self.gates)
            if written and there and self.idle_owed:
                self.idle_owed = False
                # A wake that waited for this agent goes out at once.
                self.gates[1].signal_idle()
            if self.permissions is not None:
                self.permissions.look()
        else:
            there = self.thread is None or self.look_codex()
        if there:
            self.away_since = None
        elif self.away_since is None:
            self.away_since = time.monotonic()

    def pause(self):
        """The seconds to the next look."""
        away = self.away_since is not None and time.monotonic() - self.away_since < AWAY_SECONDS
        return AWAY_LOOK_SECONDS if away else LOOK_SECONDS

    def end_for_version(self):
        """Another version lies on the disk: wait until no input is on its way, then end. What keeps the helper
        starts the new code."""
        audit("helper", "other_version", member_id=self.id)
        while self.gates and not self.ended.is_set():
            try:
                self.input = self.gates[0].lock()
                break
            except BlockingIOError:
                self.ended.wait(POLL_SECONDS)
            except OSError:
                break
        self.ended.set()

    def look_session(self):
        """Search when the registered process is gone, follow `/clear` in the one that is there, and bring the three
        files up to the gates. True when the files name what the gates name."""
        with self.following:
            written = False
            try:
                self.search()
                if self.renew() or not self.synced:
                    # Before the gates go to another conversation: without its file nothing could be written.
                    written = self.sync()
                # A relink on trial follows nothing: no record has proven its process. Nor does a session that is away.
                if (self.program == "claude" and self.base is not None and self.trial.word is None
                        and all(gate.owner_current() for gate in self.gates)):
                    self.follow()
            except Exception as error:  # The gates stay where they are, and say no to what does not fit them.
                audit("helper_follow", "error", code=type(error).__name__)
            try:
                self.synced = self.sync()
                return self.synced or written
            except Exception as error:  # The next look writes.
                self.synced = False
                audit("helper_relink", "error", code=type(error).__name__)
                return False

    def search_guard(self):
        """The word that keeps both gates from a search, or None. Only the file that the wake gate pinned is proven.
        With no pin, with another file in its place, or while the gates are at two conversations, nothing says that
        another process goes on with this one: neither gate takes one then."""
        if len(self.gates) != 2:
            return NONE
        send, wake = self.gates
        return None if send.transcript == wake.transcript and self.pinned() else NONE

    def search(self):
        """The guarded search of both gates, under the input lock. A gate whose process is there asks the record of
        an open trial again."""
        if self.trial.word != OPEN and all(gate.owner_current() for gate in self.gates):
            return
        try:
            held = self.gates[0].lock()
        except OSError:
            return  # A send or a wake holds the lock. The next look searches.
        with held:
            for name, gate in zip(POWERS, self.gates, strict=True):
                if gate.owner_current():
                    gate.proven()
                    continue
                word = gate.search()
                if self.words.get(name) != word:
                    self.words[name] = word
                    audit("helper_look", word, code=name)

    def same_conversation(self, gate):
        """The proof of the conversation for one gate, as a function of a process: Claude Code's record of exactly
        that process, in the folder that the environment of that process names."""
        def same(pid, start_ticks):
            return find.same_conversation("/proc", pid, start_ticks, gate.transcript)
        return same

    def named(self):
        """What both gates name when they name the same session, else None: the process, its start ticks, the pane,
        its process, the start ticks of that, and the transcript. A relink that was taken back names the process
        from before again, so the files go back with it."""
        def names(gate):
            return (gate.owner_pid, gate.owner_ticks, gate.pane, gate.pane_pid, gate.pane_ticks, str(gate.transcript))

        send, wake = self.gates
        found = names(send)
        # An input in another thread relinks one gate after the other: two equal answers are whole ones. A gate
        # that took back the process of its own start names start ticks that no process has.
        if found != names(wake) or found[1] <= 0 or found[4] <= 0:
            return None
        return found

    def renew(self):
        """After a relink the helper asks the new process: its own `process`, `base`, `session` and `path`. True when
        they changed."""
        send, wake = self.gates
        process = {"pid": send.owner_pid, "start_ticks": send.owner_ticks}
        if process == self.process and (self.base is not None or self.program != "claude"):
            return False
        if process != {"pid": wake.owner_pid, "start_ticks": wake.owner_ticks} or not send.owner_there():
            return False
        self.process = process
        if self.program == "claude":
            # The environment of the process that is asked about. The one before it is gone.
            self.base = find.claude_folder("/proc", process["pid"])
            self.session, self.path = send.transcript.stem, str(send.transcript)
        return True

    def pinned(self):
        """True while the transcript of the wake gate is there and is the file that the gate pinned."""
        descriptor = self.gates[1].open_pinned()
        if descriptor is None:
            return False
        os.close(descriptor)
        return True

    # The three files.

    @contextlib.contextmanager
    def files(self):
        """The lock of `join` and `leave`, with no wait: they hold it while they end or start this helper. A lock
        that is held is an OSError, and the next look writes."""
        with self.writing, member_files.locked(wait=False):
            yield

    def sync(self):
        """Compare the three files with the process of the gates and write what differs, each in one rename:
        `session.json`, `member.json`, the link. True when all three are as the gates are."""
        try:
            with self.files():
                found = self.named()
                if not self.write_session(found) or found is None:
                    return False
                process = {"pid": found[0], "start_ticks": found[1]}
                # While a trial has its word, the new process has no member file, and reads no room as this agent.
                proven = self.trial.word is None
                if proven and not self.write_member(process):
                    return False
                return self.renew_link(found[5], process) and proven
        except (OSError, ValueError):
            return False

    def write_session(self, found=None):
        """Give `session.json` the word of the trial, and with `found` what the gates name, in the form that `join`
        writes. True when the file holds it after the call. The caller holds `files`.

        Nothing is written without a pinned transcript: the note of the first wake names this file by its time
        (`room/wake_first.py`), so a write would turn an unproven first file into a proven one at the next start."""
        if not self.pinned():
            return False
        path = self.folder / "session.json"
        held = member_files.read_private(path)
        if held is None or not isinstance(held.get("automatic"), dict):
            return False
        word = self.trial.word
        wanted = {key: value for key, value in held.items() if key != "trial"}
        if word is not None:
            wanted["trial"] = word
        if found is not None:
            pid, ticks, pane, pane_pid, pane_ticks, transcript = found
            process = {"pid": pid, "start_ticks": ticks}
            self.idle_owed = self.idle_owed or held.get("owner_process") != process
            wanted.update(owner_process=process, pane=pane, transcript=transcript,
                          automatic={**held["automatic"], "pane_pid": pane_pid, "pane_start_ticks": pane_ticks})
        if wanted != held:
            self.put_session(path, wanted)
            audit("helper_relink", "session")
        else:
            self.prove_first(held.get("transcript"))
        self.trial_noted = word
        return True

    def proof(self):
        """What the note of the first wake says of the file that the wake gate pinned."""
        wake = self.gates[1]
        return {"state": "proven", "session": wake.transcript.stem, "file": list(wake.transcript_identity)}

    def prove_first(self, transcript):
        """A first file that a message or the person made is pinned by `follow`, and no wake wrote that down. The note
        gets it, else the next start would not know the file. The caller looked at the pin and holds `files`."""
        wake = self.gates[1]
        note = None if wake.first is None else wake.first.read()
        if note is not None and note["state"] == "open" and note["transcript"] == transcript == str(wake.transcript):
            wake.first.write(**self.proof())

    def put_session(self, path, wanted):
        """Write `session.json`, and let the note of the first wake carry the pin to the new file. The note is written
        right before the rename and holds the note from before: a helper that ends between the two takes that one back
        at its next start (`mend_note`). The caller looked at the pin and holds `files`."""
        wake = self.gates[1]
        first = wake.first
        note = None if first is None else first.read()
        same = wanted.get("transcript") == str(wake.transcript)
        if first is None or (note is None and not same):
            member_files.put(path, wanted)
            return
        if note is not None:
            note.pop("before", None)
        about = first.about
        # A registration that keeps another conversation than the one of the gate keeps what its note says.
        moved = {**(note or {}), **self.proof(), "transcript": wanted["transcript"]} if same else dict(note)

        def ready(info):
            first.about = {"registration": self.identity(info), "transcript": moved["transcript"]}
            fields = {key: value for key, value in moved.items() if key not in first.about}
            if note is not None:
                fields["before"] = note
            first.write(**fields)

        try:
            member_files.put(path, wanted, ready)
        except BaseException:
            if self.identity(os.stat(path)) == about["registration"]:
                first.about = about
                self.mend_note(first.path)
            raise

    @staticmethod
    def identity(info):
        """A registration as the note of the first wake names it."""
        return [info.st_dev, info.st_ino, info.st_mtime_ns]

    def mend_note(self, path):
        """Take back a note that was written for a `session.json` that did not come."""
        before = (member_files.read_private(path) or {}).get("before")
        if (isinstance(before, dict)
                and before.get("registration") == self.identity(os.stat(self.folder / "session.json"))):
            member_files.put(Path(path), before)

    def files_name(self, process):
        """True when `session.json` and `member.json` both name the process: only then the link may change."""
        return all((member_files.read_private(self.folder / name) or {}).get("owner_process") == process
                   for name in ("session.json", "member.json"))

    def write_member(self, process):
        """Name the process in `member.json`. The caller holds `files`."""
        held = member_files.read_private(self.member_file)
        if held is None:
            return False
        if held.get("owner_process") != process:
            # Also the last write of a relink that a helper from before began, or that was on trial until now.
            self.idle_owed = True
            member_files.put(Path(self.member_file), {**held, "owner_process": process})
            audit("helper_relink", "member")
        return True

    def note_trial(self, word=None):
        """`Trial.changed`: the word of the trial goes to the disk at each change. A write that fails stays for the
        next look, and `trial_written` refuses the paste that needs it."""
        try:
            with self.files():
                self.write_session()
        except (OSError, ValueError):
            pass

    def settle(self):
        """At the end of the helper no next look comes. A word of the trial that met a held lock gets a short time to
        reach the disk: else a receipt that came would read as `used` at the next start."""
        end = time.monotonic() + SETTLE_SECONDS
        while self.trial is not None and self.trial_noted != self.trial.word:
            self.note_trial()
            if self.trial_noted == self.trial.word or time.monotonic() >= end:
                break
            time.sleep(POLL_SECONDS)

    def trial_written(self, gate):
        """Right before the one paste of a trial: `used` is on the disk, or nothing is pasted."""
        if gate.tried and self.trial_noted != USED:
            gate.nothing_pasted()
            audit("helper_relink", "trial_not_written")
            raise OSError("The word of the trial could not be written")

    # Codex.

    def look_codex(self):
        """True while the process of `member.json` lives. When it ended: the one agent that `find.agents` gives for
        this thread and this app-server socket is the same thread in a new process, and `member.json` gets that
        process. `find` names a thread only when one process and one thread have the folder. In every other case
        nothing is written."""
        held = member_files.read_private(self.member_file) or {}
        if member_files.is_alive(member_files.checked_process(held.get("owner_process"))):
            return True
        found = [agent for agent in find.agents() if agent.program == "codex"
                 and (agent.conversation, agent.app_socket) == self.thread]
        if len(found) != 1:
            return False
        try:
            with self.files():
                held = member_files.read_private(self.member_file)
                if held is None:
                    return False
                if member_files.is_alive(member_files.checked_process(held.get("owner_process"))):
                    return True  # `join` wrote it while this look searched.
                process = member_files.process_of(found[0])
                if not member_files.is_alive(process):
                    return False
                member_files.put(Path(self.member_file), {**held, "owner_process": process})
        except (OSError, ValueError):
            return False
        audit("helper_relink", "member")
        return True

    # The conversation.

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
        if all(moved) and self.linked != self.path:
            # `join` and `leave` write and delete the link under this lock. While they hold it, the next look writes.
            with contextlib.suppress(OSError, ValueError), self.files():
                if self.files_name(self.process) and self.renew_link(self.path):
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

    def renew_link(self, path=None, process=None):
        """Name the conversation, the process or both in the link, and whether the page answers permission requests,
        in one rename. True when the link says so after the call. The caller holds `files`."""
        target = self.told.get("link")
        if not isinstance(target, str) or os.path.basename(target) != f"{self.id}.json":
            return False
        row = self.read_link(target)
        if row is None or not isinstance(row.get("transcript"), str):
            return False
        # Only these fields: the label, the sockets, `asks` and the hash of the agent's value stay as they were.
        wanted = dict(row)
        if path is not None:
            wanted["transcript"] = path
        if process is not None:
            wanted["owner_process"] = dict(process)
            self.idle_owed = self.idle_owed or row.get("owner_process") != process
        # The page offers answers only where it may send, and only while the owner of the agent has them on.
        if self.permissions is not None and self.permissions.is_wanted() and row.get("send") is True:
            wanted["approvals"] = True
        else:
            wanted.pop("approvals", None)
        if wanted == row:
            return True
        row = wanted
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
        audit("helper_follow" if process is None else "helper_relink", "linked")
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
        """Bind what the files name, also while the session is away: only files that are wrong refuse. A `Refused`
        leaves nothing behind after `close`."""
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

    @staticmethod
    def make_socket_folder(*endpoints):
        """After a reboot the folder of the sockets can be gone: it can lie below `XDG_RUNTIME_DIR`, and only
        `join` made it. It is made again, for this account alone, when a socket lies in exactly that folder."""
        folder = socket_folder()
        if any(isinstance(endpoint, str) and Path(endpoint).parent == folder for endpoint in endpoints):
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)

    def open_gates(self, session):
        """The send gate and the wake endpoint of a terminal: two sockets, each with its own handler, one input lock.
        A session that is away gets its gates too; the looks find it."""
        kinds = SEND_GATES.get(session.get("provider"))
        wake_told = self.told.get("wake")
        if kinds is None or not isinstance(wake_told, dict):
            raise ValueError("the helper serves a Claude, a Gemini or a Codex agent")
        automatic = session.get("automatic")
        self.switches = {"write": automatic.get("enable_file") if isinstance(automatic, dict) else None,
                         "wake": wake_told.get("enable_file")}
        self.make_socket_folder(session.get("gate_socket"), wake_told.get("wake_socket"))
        send = kinds[0](session, self)
        settings = WakeFile(wake_told)
        settings.helper = self
        self.mend_note(f"{settings.stamp_file}.first")
        wake = settings.gate(switch=self.wake_allowed)
        if send.lock_path != wake.lock_path:
            raise ValueError("the two gates of an agent have one input lock")
        # What the gates cannot know (`RegisteredGate`). Both hold one trial, whose word was on the disk: a `used`
        # that is read here is one whose receipt did not come.
        word = session.get("trial")
        self.trial = Trial(word if word in (OPEN, USED) else None, self.note_trial)
        self.trial_noted = self.trial.word
        tag = member_files.read_private(self.folder / "tag.json") or {}
        own_tag = (tag.get("made") is True
                   and (tag.get("tmux_socket"), tag.get("tag")) == (session.get("tmux_socket"), session.get("owner_tag")))
        self.gates = [send, wake]
        for gate in self.gates:
            gate.trial = self.trial
            gate.work_folder = self.work if isinstance(self.work, str) else None
            gate.own_tag = own_tag
            if self.program == "claude":
                gate.same_conversation = self.same_conversation(gate)
        # `decide` gives a pair, and a pair is always true: the answer is its second value alone.
        wake.look_switch = lambda: self.decide("wake")[1]
        if wake.transcript_identity is None and not wake.no_file_yet():
            wake.tell_unproven()
            note = None if wake.first is None else wake.first.read()
            if note is not None and note["state"] == "proven":
                # The note names another file than the one at the path. Without this pin `follow` would take the file
                # that is there for a first one that came late, while the process of the session lives.
                wake.transcript_identity = NO_FILE
        self.clear_buffers(send)
        self.bind(send.endpoint, kinds[1], gate=send, service_actions=owner_sweeps())
        self.bind(wake.endpoint, WakeHandler, gate=wake)
        self.open_permissions(send)

    def open_permissions(self, gate):
        """Attach the screen producer for Antigravity or bind the private producer socket for Claude Code."""
        if self.program not in ("claude", "agy") or not separated(gate.caller_uid, gate.uid):
            return
        relay = PermissionRelay(gate, wanted=lambda: os.path.lexists(self.folder / PERMISSIONS_MARK))
        if self.program == "agy":
            gate.menu_answers = ScreenAnswers(gate, relay)
            self.permissions = gate.permissions = relay
            return
        endpoint = gate.endpoint.with_name(gate.endpoint.name + "-permission")
        try:
            self.bind(endpoint, ProducerHandler, relay=relay)
            # Only with its socket: the link must not offer answers that no hook can reach.
            self.permissions = gate.permissions = relay
            os.chmod(endpoint, 0o600)
        except OSError as error:
            audit("permission_producer", "not_bound", code=type(error).__name__)

    def clear_buffers(self, gate):
        """Delete the paste buffers of processes that ended. A gate deletes its buffer after each paste; one that
        was killed in between left the text of a message in the tmux server."""
        with contextlib.suppress(OSError, ValueError, subprocess.SubprocessError):
            if gate.socket_identity() is None:
                return
            if gate.call("show-options", "-s", "-q", "-v", gate.tag_option).decode().strip() != gate.probe_tag:
                return
            for name in gate.call("list-buffers", "-F", "#{buffer_name}").decode("utf-8", "replace").split():
                found = BUFFER.fullmatch(name)
                if (found is None or int(found[1]) == os.getpid()
                        or member_files.read_stat(int(found[1])) is not None):
                    continue
                with contextlib.suppress(OSError, subprocess.SubprocessError):
                    gate.call("delete-buffer", "-b", name)
                    audit("helper_buffer", "deleted")

    def open_bridge(self, session):
        """The read bridge of a Codex thread, in the place of the gate and the wake endpoint. Both of its switches are
        the function of the helper. It connects to the app-server by itself, so it starts with no living process."""
        self.switches = {"write": session.get("send_enable_file"), "wake": session.get("wake_enable_file")}
        self.make_socket_folder(session.get("read_socket"))
        server = bridge.open_bridge(session, send_switch=lambda: self.allowed("write"), wake_switch=self.wake_allowed)
        self.adapter = server.adapter
        self.thread = (session.get("thread"), session.get("app_socket"))
        self.add(server, session["read_socket"])

    # The work and the end.

    def serve(self, server):
        """One of the parts. When it ends before the helper does, the helper ends with an error: no part runs alone."""
        try:
            server.serve_forever(poll_interval=POLL_SECONDS)
        finally:
            if not self.closing:
                self.broken = True
                audit("helper", "part_ended", member_id=self.id)
                self.ended.set()

    def attend(self):
        """Serve and look until `ended` is set. The end of the agent's process ends nothing here."""
        for entry in self.servers:
            thread = threading.Thread(target=self.serve, args=(entry[0],), daemon=True)
            thread.start()
            entry[2] = True
        audit("helper", "started", member_id=self.id)
        wait = 0  # The first look comes at once: the session can have come back while the helper started.
        while not self.ended.wait(wait):
            try:
                self.look()
            except Exception as error:  # A look that failed changes nothing. The next one comes by the clock.
                audit("helper_look", "error", code=type(error).__name__)
            wait = self.pause()
        self.settle()

    def close(self):
        """Take the sockets away and give the lock back."""
        self.closing = True
        if self.permissions is not None:
            # First: a producer that stays connected would hold the end of its server.
            self.permissions.close()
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
        if self.input is not None:
            with contextlib.suppress(OSError):
                self.input.close()
            self.input = None
        if self.lock is not None:
            os.close(self.lock)
            self.lock = None


def note_server(path, process):
    """Name the old app-server in the folder of each linked agent at this socket path; None takes the note away. The
    note only puts a word on the row, so a folder that cannot be written changes nothing for the caller."""
    for folder in member_files.private_folders():
        held = (member_files.read_private(folder / "session.json") or {}).get("app_socket")
        if not isinstance(held, str) or os.path.realpath(held) != os.path.realpath(path):
            continue
        with contextlib.suppress(OSError):
            if process is None:
                (folder / bridge.SERVER_NOTE).unlink(missing_ok=True)
            else:
                member_files.put(folder / bridge.SERVER_NOTE, process)


def wait_end(path):
    """Wait until no app-server answers at this socket path and the one that did has ended. True: the path is free.
    False: `END_WAIT_SECONDS` are over, and the caller must start nothing."""
    path = str(path)
    end = time.monotonic() + END_WAIT_SECONDS
    process = None
    while True:
        # A server can close its socket first and end later: a process that is known is waited for by itself.
        if not member_files.is_alive(process):
            answers, process = bridge.server_at(path)
            if not answers:
                note_server(path, None)
                return True
        left = end - time.monotonic()
        if left <= 0:
            if process is not None:
                note_server(path, process)
            return False
        time.sleep(min(END_LOOK_SECONDS, left))


def add_arguments(commands):
    attend = commands.add_parser("attend", help="serve the send gate and the wake endpoint of one linked agent; "
                                                "`join` starts it")
    attend.add_argument("id", metavar="ID", help="the ID of the agent, as `join` gave it")


def thread_failed(failure):
    audit("helper_thread", "error", code=getattr(failure.exc_type, "__name__", "error"))


def run(args):
    """Serve the agent `args.id` until a signal or another version ends the helper; return the exit status. A refusal
    prints its sentence, and a part that ended alone is an error."""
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
        return 1 if helper.broken else 0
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
    """`python3 -m parlor_room.onboard.attend ID`, the same as `parlor-room attend ID`. With `--wait-end PATH` it only
    waits for the end of the app-server at that socket path: status 0 when the path is free, else 1."""
    import argparse
    parser = argparse.ArgumentParser(prog="parlor-room attend", description="The helper of one linked agent.")
    what = parser.add_mutually_exclusive_group(required=True)
    what.add_argument("id", metavar="ID", nargs="?")
    what.add_argument("--wait-end", metavar="PATH", help="wait for the end of the app-server at this socket path")
    args = parser.parse_args(argv)
    if args.wait_end is None:
        return run(args)
    if not HOST:
        print(NO_HOST, file=sys.stderr)
        return 1
    if wait_end(args.wait_end):
        return 0
    print(NOT_ENDED.format(path=args.wait_end), file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
