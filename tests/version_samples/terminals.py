"""The local doubles of the action replay, and its rows for a text and for Stop.

A replay puts samples through the real gates and adapters of Parlor Room. Four things are doubles, and only these:
the pane (the synthetic tmux panes of tests/test_claude_terminal.py and tests/test_gemini_terminal.py), the peer of
a hook, the clock of a wait, and the transport of an agent (the scripted app-server of tests/test_codex_adapter.py).
No key goes to a real terminal, and no agent starts.

Every outcome is a `Row` with the label "replay": it says what Parlor Room did with a sample, and nothing about a
release that runs. A case whose double or code fails is a row too, so the other cases still run.
"""

import contextlib
import io
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

import test_claude_terminal
import test_gemini_terminal
import test_gemini_terminal_more
from test_codex_adapter import THREAD, ScriptedWebSocket
from parlor_room.codex_adapter import CodexAdapter
from parlor_room.terminal_gate import AgentEnded, DeliveryUnconfirmed
from parlor_room.transcript import user_text

LABEL = "replay"
PRESSED = {"accepted": True, "result": "pressed", "text_left": False}
INPUTS = ("turn/start", "turn/steer", "thread/queue/add")
TURN = "turn-1"
# The fixtures of the two panes, and a turn of each that is not the one the page shows.
PANES = {"claude": test_claude_terminal.ClaudeGateTests, "agy": test_gemini_terminal.GeminiGateTests}
OLD_TURN = {"claude": "turn-0000-aaaa", "agy": "step-1"}

OFFERED = "Stop is offered for the displayed turn with empty input"
STALE = "a stale request is refused"
ONE = "one interrupt for the displayed turn"
AGAIN = "a second press sends nothing"
ENDS = "the turn is over only after its end event"
LEFT = "no text is left"


@dataclass(frozen=True)
class Row:
    provider: str
    action: str
    case: str
    seen: object
    wanted: object
    label: str = LABEL

    @property
    def passed(self):
        return self.seen == self.wanted


class Rows(list):
    """The rows of one provider and one action."""

    def __init__(self, provider, action):
        super().__init__()
        self.provider, self.action = provider, action

    def add(self, case, seen, wanted):
        self.append(Row(self.provider, self.action, case, seen, wanted))

    def run_all(self, wanted, look):
        """Cases that share one fixture. `look` gives what each of them saw."""
        failure = "no outcome"
        try:
            seen = look()
        except Exception as error:  # A double or the code on trial failed: that is the outcome of these cases.
            seen, failure = {}, f"failed: {type(error).__name__}: {str(error)[:200]}"
        for case, value in wanted.items():
            self.add(case, seen.get(case, failure), value)

    def run(self, case, wanted, look):
        self.run_all({case: wanted}, lambda: {case: look()})


@contextlib.contextmanager
def scratch():
    """A folder of this replay alone. A Unix socket stands in it, so its path is short."""
    with tempfile.TemporaryDirectory(prefix="replay-") as folder:
        yield Path(folder).resolve()


def refused(action, errors=(ValueError,)):
    try:
        action()
    except errors:
        return True
    return False


# The two panes.

@contextlib.contextmanager
def pane(provider):
    """The gate of tests/test_claude_terminal.py or tests/test_gemini_terminal.py in front of its synthetic pane.
    The pause after the start of a gate is over, and the look after Escape does not wait."""
    case = PANES[provider]()
    try:
        case.setUp()
        case.gate.clear_wait = 0
        case.gate.last_escape -= 5
        # The gates write their records to standard error.
        with contextlib.redirect_stderr(io.StringIO()):
            yield case
    finally:
        case.doCleanups()


def send(case, text):
    try:
        return case.send(text) is True
    except (AgentEnded, DeliveryUnconfirmed):
        return False


def recorded(provider, case):
    """The texts of the person in the record of the conversation."""
    if provider == "agy":
        return [user_text(row, "gemini") for row in case.rows()]
    return [row["message"]["content"] for row in case.rows() if row.get("type") == "user"]


def stop(case, turn):
    request = {"type": "stop", "turn": turn, "transcript": case.identity(), "owner_generation": case.gate.generation}
    return case.gate.stop(request, os.geteuid())


def end_event(provider, terminal):
    """What the program records when Escape ended its turn."""
    if provider == "claude":
        terminal.record(test_claude_terminal.INTERRUPT)
    else:
        terminal.record_raw({"step_index": 6, "source": "MODEL", "type": "GENERIC", "status": "CANCELED",
                             "content": test_gemini_terminal.INTERRUPT})


def pane_text(rows):
    provider = rows.provider

    def sent(phase, text):
        with pane(provider) as case:
            if phase == "busy":
                case.start_turn()
            busy = case.gate.status()["reason"] == "busy"
            return busy, send(case, text), list(case.terminal.pasted), text in recorded(provider, case)

    def changed():
        with pane(provider) as case:
            case.terminal.stale = True
            return send(case, "Check shelf 3"), list(case.terminal.pasted), recorded(provider, case)

    for number, phase in enumerate(("idle", "busy"), 1):
        text = f"Check shelf {number}"
        rows.run(f"{phase} text", (phase == "busy", True, [text], True), lambda: sent(phase, text))
    rows.run("a changed pane takes no text", (False, [], []), changed)


def pane_stop(rows):
    provider = rows.provider

    def queued():
        with pane(provider) as case:
            turn = case.start_turn()
            case.terminal.rows, case.terminal.cursor = test_gemini_terminal_more.MESSAGE_WAITS
            offered = case.gate.status()["controls"]["stop"]
            return offered, stop(case, turn)["accepted"], list(case.terminal.keys)

    def turn():
        with pane(provider) as case:
            terminal, gate = case.terminal, case.gate
            shown_turn = case.start_turn()
            shown = gate.status()
            seen = {OFFERED: (shown["turn"] == shown_turn, shown["controls"]["stop"], terminal.draft)}
            seen[STALE] = (stop(case, OLD_TURN[provider])["accepted"], list(terminal.keys))
            answer = stop(case, shown_turn)
            seen[ONE] = (answer, list(terminal.keys))
            seen[AGAIN] = (stop(case, shown_turn)["accepted"], list(terminal.keys))
            running = gate.status()["turn"] is not None
            end_event(provider, terminal)
            seen[ENDS] = (running, gate.status()["turn"])
            seen[LEFT] = (answer.get("text_left"), terminal.draft, list(terminal.pasted))
            return seen

    if provider == "agy":
        rows.run("queued input leaves Stop unavailable", (False, False, []), queued)
    rows.run_all({OFFERED: (True, True, ""), STALE: (False, []), ONE: (PRESSED, ["Escape"]),
                  AGAIN: (False, ["Escape"]), ENDS: (True, None), LEFT: (False, "", [])}, turn)


# The app-server of Codex.

@contextlib.contextmanager
def codex(*wires, **options):
    """The real adapter over scripted connections, one for each time it connects. It opens no socket."""
    wires = wires or (ScriptedWebSocket(None),)
    with scratch() as root:
        adapter = CodexAdapter(root / "codex.sock", THREAD, **options)
        # One connection also answers the short connections that read a list of settings.
        adapter._open = iter(wires).__next__ if len(wires) > 1 else lambda: wires[0]
        try:
            yield adapter, wires[0]
        finally:
            adapter.close()


def running(wire):
    wire.turns = [{"id": TURN, "status": "inProgress"}]
    return wire


def inputs(wire):
    return [row["method"] for row in wire.writes if row.get("method") in INPUTS]


def texts(wire):
    return [part["text"] for row in wire.writes if row.get("method") in INPUTS
            for part in row["params"]["input"] if part["type"] == "text"]


def interrupts(wire):
    return [row["params"]["turnId"] for row in wire.writes if row.get("method") == "turn/interrupt"]


def codex_text(rows):
    def sent(prepare, text):
        with codex(allow_send=True) as (adapter, wire):
            prepare(wire)
            generation = adapter.snapshot()["generation"]
            return adapter.send(text, generation), inputs(wire), texts(wire)

    def idle(wire):
        wire.status = "idle"

    def declined(wire):
        running(wire).outcomes["turn/steer"] = "refused"

    def old_view():
        with codex(allow_send=True) as (adapter, wire):
            running(wire)
            adapter.snapshot()
            return refused(lambda: adapter.send("Check shelf 4", "0" * 32)), inputs(wire)

    def idle_text():
        word, methods, said = sent(idle, "Check shelf 1")
        return word, len(methods), said

    rows.run("idle text", ("turn", 1, ["Check shelf 1"]), idle_text)
    rows.run("busy text steers the running turn", ("turn", ["turn/steer"], ["Check shelf 2"]),
             lambda: sent(running, "Check shelf 2"))
    rows.run("a declined steer falls back to the queue",
             ("queue", ["turn/steer", "thread/queue/add"], ["Check shelf 3"] * 2),
             lambda: sent(declined, "Check shelf 3"))
    rows.run("an old view sends no text", (True, []), old_view)


def codex_stop(rows):
    def turn():
        with codex(allow_send=True) as (adapter, wire):
            adapter.allow_controls = True
            running(wire)
            shown = adapter.snapshot()
            mark, generation = shown["controls"]["stop"], shown["generation"]
            seen = {OFFERED: (shown["controls"]["active"], isinstance(mark, str), inputs(wire))}
            seen[STALE] = (refused(lambda: adapter.control("stop", "0" * 32, generation)), interrupts(wire))
            adapter.control("stop", mark, generation)
            seen[ONE] = interrupts(wire)
            seen[AGAIN] = (refused(lambda: adapter.control("stop", mark, generation)), interrupts(wire))
            working = adapter.snapshot()["controls"]["active"]
            over = {"id": TURN, "status": "completed"}
            wire.status, wire.turns = "idle", [over]
            wire.next_read_events = [{"method": "turn/completed", "params": {"threadId": THREAD, "turn": over}}]
            after = adapter.snapshot()["controls"]
            seen[ENDS] = (working, after["active"], after["stop"])
            seen[LEFT] = inputs(wire)
            return seen

    rows.run_all({OFFERED: (True, True, []), STALE: (True, []), ONE: [TURN], AGAIN: (True, [TURN]),
                  ENDS: (True, False, None), LEFT: []}, turn)


def text_rows(rows, version):
    (codex_text if rows.provider == "codex" else pane_text)(rows)


def stop_rows(rows, version):
    (codex_stop if rows.provider == "codex" else pane_stop)(rows)
