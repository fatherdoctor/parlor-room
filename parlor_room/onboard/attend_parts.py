"""The gates of the two terminals, and the class each of them stands before.

A part of `attend.py`: the send gate, the wake gate, the class each of them stands before and the wake settings of
`helper.json` are here. `attend.py` imports back each of those six, so all of them can still be imported from
`attend.py`; `Attended` and `AttendedWake` stand only beneath them, in this file. The helper of one agent, the command
and the notice of the whole helper, with the design it follows (docs/designs/first-install.md, section 4), stay in
`attend.py`.
"""

try:
    import fcntl

    from ..claude_terminal import ClaudeGate, ClaudeHandler
    from ..gemini_terminal import GeminiGate, GeminiHandler
    from ..room.wake_first import FirstNote
    from ..room.wake_owner import ClaudeWakeGate, GeminiWakeGate, WakeConfig
    from ..terminal_readiness import is_rule_line

    HOST = True
except ImportError:
    # A host without `fcntl`: no gate runs there, and `run` in `attend.py` says so.
    HOST = False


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

