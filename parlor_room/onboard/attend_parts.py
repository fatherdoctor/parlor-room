"""The gates of the two terminals, the class each of them stands before, and the files that the helper keeps.

A part of `attend.py`: the send gate, the wake gate, the class each of them stands before and the wake settings of
`helper.json` are here. `attend.py` imports back each of them, so all of them can still be imported from `attend.py`.
`HelperFiles` holds the methods of `Helper` that read and write the three files of an agent. The helper of one agent,
the command and the notice of the whole helper, with the design it follows (docs/designs/first-install.md, section 4),
stay in `attend.py`.

The code here reads each name that it calls from `attend.py` at the time of the call (`attend.audit`), so a name that a
caller sets there counts here too.
"""

import contextlib

try:
    import fcntl

    from ..claude_terminal import ClaudeGate, ClaudeHandler
    from ..gemini_terminal import GeminiGate, GeminiHandler
    from ..room.wake_owner import ClaudeWakeGate, GeminiWakeGate, WakeConfig

    HOST = True
except ImportError:
    # A host without `fcntl`: no gate runs there, and `run` in `attend.py` says so.
    HOST = False


class HelperFiles:
    """The part of `Helper` that keeps `session.json`, `member.json`, the link and the note of the first wake. `Helper`
    sets every attribute that is read here."""

    @contextlib.contextmanager
    def files(self):
        """The lock of `join` and `leave`, with no wait: they hold it while they end or start this helper. A lock
        that is held is an OSError, and the next look writes."""
        with self.writing, attend.member_files.locked(wait=False):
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
        held = attend.member_files.read_private(path)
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
            attend.audit("helper_relink", "session")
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
            attend.member_files.put(path, wanted)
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
            attend.member_files.put(path, wanted, ready)
        except BaseException:
            if self.identity(attend.os.stat(path)) == about["registration"]:
                first.about = about
                self.mend_note(first.path)
            raise

    @staticmethod
    def identity(info):
        """A registration as the note of the first wake names it."""
        return [info.st_dev, info.st_ino, info.st_mtime_ns]

    def mend_note(self, path):
        """Take back a note that was written for a `session.json` that did not come."""
        before = (attend.member_files.read_private(path) or {}).get("before")
        if (isinstance(before, dict)
                and before.get("registration") == self.identity(attend.os.stat(self.folder / "session.json"))):
            attend.member_files.put(attend.Path(path), before)

    def files_name(self, process):
        """True when `session.json` and `member.json` both name the process: only then the link may change."""
        return all((attend.member_files.read_private(self.folder / name) or {}).get("owner_process") == process
                   for name in ("session.json", "member.json"))

    def write_member(self, process):
        """Name the process in `member.json`. The caller holds `files`."""
        held = attend.member_files.read_private(self.member_file)
        if held is None:
            return False
        if held.get("owner_process") != process:
            # Also the last write of a relink that a helper from before began, or that was on trial until now.
            self.idle_owed = True
            attend.member_files.put(attend.Path(self.member_file), {**held, "owner_process": process})
            attend.audit("helper_relink", "member")
        return True

    def note_trial(self, word=None):
        """`Trial.changed`: the word of the trial goes to the disk at each change. A write that fails stays for the
        next look, and `trial_written` refuses the paste that needs it."""
        try:
            with self.files():
                self.write_session()
        except (OSError, ValueError):
            pass

    def trial_written(self, gate):
        """Right before the one paste of a trial: `used` is on the disk, or nothing is pasted."""
        if gate.tried and self.trial_noted != attend.USED:
            gate.nothing_pasted()
            attend.audit("helper_relink", "trial_not_written")
            raise OSError("The word of the trial could not be written")

    def read_link(self, target):
        os = attend.os
        try:
            with os.fdopen(os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as source:
                if not attend.stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                    return None
                row = attend.json.loads(source.read(attend.MAX_LINK))
        except (OSError, ValueError, RecursionError):
            return None
        return row if isinstance(row, dict) and row.get("id") == self.id else None

    def renew_link(self, path=None, process=None):
        """Name the conversation, the process or both in the link, and whether the page answers permission requests,
        in one rename. True when the link says so after the call. The caller holds `files`."""
        os = attend.os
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
            with attend.contextlib.suppress(FileNotFoundError):
                os.unlink(temporary)
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o640)
            try:
                with os.fdopen(descriptor, "wb") as output:
                    os.fchmod(output.fileno(), 0o640)
                    output.write(attend.json.dumps(row, indent=2).encode() + b"\n")
                    output.flush()
                    os.fsync(output.fileno())
                os.replace(temporary, target)
            finally:
                with attend.contextlib.suppress(FileNotFoundError):
                    os.unlink(temporary)
        except OSError:
            return False
        attend.audit("helper_follow" if process is None else "helper_relink", "linked")
        return True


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
                rule = next((index for index in range(len(lines) - 1, 0, -1) if attend.is_rule_line(lines[index])),
                            None)
                if rule is not None and lines[rule - 1] in ("Command", "Create file", "Pending edit", "File access"):
                    return "dialog"
            return reason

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
            self.first = attend.FirstNote(wake.registration, self.stamp_file, self.transcript)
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


# At the end: `attend.py` imports the names above from this file, so they must be there first. It is imported with this
# file and not at the first call, because another version can lie on the disk by then.
from . import attend  # noqa: E402

