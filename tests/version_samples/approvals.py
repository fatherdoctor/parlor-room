"""The approval samples of the action replay: a command and a new file for each program.

Claude Code asks through the hook of parlor_room/onboard/claude_permissions.py and the permission relay, Antigravity
CLI through the menu that parlor_room/gemini_menu.py reads from its pane, and Codex through the requests of
parlor_room/codex_approvals.py. The targets are invented and harmless, and nothing is carried out: the hook only prints
its decision, a number goes to a pane double, and a reply goes to a scripted app-server.

An offer is a card with "Allow once". For each question the page gives Allow once, Deny, and two Denies one after the
other on two requests; each answer must reach its own request, once, and grant nothing that lasts. Ordinary chat, output
that looks like a menu, a truncated request and a stale request must get no offer, and the answer to a card that was
replaced must be rejected.

The menus of Antigravity CLI are read with the reviewed list of the version on trial, as `load_menus` finds it in
probes/screens/. A version without that list fails its positive cases, and must offer nothing. The reader is never
given another list here.
"""

import contextlib
import io
import json
import os
import secrets
import socket
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import patch

import test_claude_permissions as hook_tests
import test_gemini_menu_answer as menu_tests
from test_codex_adapter import THREAD, ScriptedWebSocket, completed
from parlor_room.gemini_menu import load_menus, read_menu
from parlor_room.gemini_terminal import GeminiGate, GeminiHandler, MenuAnswers
from parlor_room.permission_relay import MAX_ENTRY, PermissionRelay
from parlor_room.snapshot import DecisionRefused
from parlor_room.transcript import process_start

from . import catalog
from .terminals import TURN, codex, refused, scratch

SCREENS = catalog.ROOT / "probes" / "screens"
WAIT = 10
FOLDER = "/srv/workshop"
TARGETS = ("shelf-notes-of-rivet.txt", "shelf-notes-of-moss.txt")
CHOICES = ["allow", "deny"]
ANSWERS = (("allow", "Allow once"), ("deny", "Deny"))
TWO_DENIES = "two Denies on distinct requests"
REPLACED = "a stale answer after replacement is rejected"


def ids(card):
    return [choice["id"] for choice in card["choices"]]


def offers(cards):
    return sum("allow" in ids(card) for card in cards)


# Claude Code: the hook as Claude Code runs it, with the relay behind the real send gate.

CLAUDE = {
    "command": ("Bash", lambda target: {"command": f"touch {target}", "description": "Make the notes"}),
    "new file": ("Write", lambda target: {"file_path": target, "content": "Shelf 1 is 11 cm\n"}),
}
# What reaches the hook and is no permission request of a known tool.
CLAUDE_QUIET = {
    "ordinary chat": {"hook_event_name": "UserPromptSubmit", "prompt": "Check shelf 1"},
    "lookalike output": {"tool_name": "bash"},
}


@contextlib.contextmanager
def hook_case():
    """The set-up of tests/test_claude_permissions.py: the peer of the gate's socket is a stand-in for the server."""
    case = hook_tests.HookTests()
    try:
        case.setUp()
        yield case
    finally:
        case.doCleanups()


def printed(text):
    return json.loads(text)["hookSpecificOutput"]["decision"] if text else {}


def lasting(decision):
    """What a decision holds beside its one word: a rule, a mode or a changed input would outlast the request."""
    return sorted(set(decision) - {"behavior", "message"})


def confirm(case, world, tool, given, choice, call):
    """The rows that Claude Code writes after it took the decision of the hook."""
    first = hook_tests.call_started if choice == "allow" else hook_tests.tool_use
    case.write(world, first(tool, given, call), hook_tests.hook_decision(choice, call))


def hook_answer(case, world, tool, given, choice, call, after=None):
    """One hook, its card and one answer of the page: the card, the decision that the hook printed, and the word."""
    process = case.start(world, case.data(world, tool, given))
    card = case.entry(world, after)
    with ThreadPoolExecutor(1) as pool:
        word = pool.submit(case.answer, world, card["id"], choice)
        decision = printed(case.output(process))
        confirm(case, world, tool, given, choice, call)
        return card, decision, word.result(WAIT)


def claude_rows(rows, version):
    def one(case, tool, given, choice):
        with case.world() as world:
            card, decision, word = hook_answer(case, world, tool, given, choice, "call-1")
            return ids(card), TARGETS[0] in json.dumps(card["context"]), decision.get("behavior"), lasting(decision), word

    def two(case, tool, make):
        with case.world() as world:
            first = hook_answer(case, world, tool, make(TARGETS[0]), "deny", "call-1")
            second = hook_answer(case, world, tool, make(TARGETS[1]), "deny", "call-2", first[0]["id"])
            return (first[0]["id"] != second[0]["id"], TARGETS[1] in json.dumps(second[0]["context"]),
                    [first[1].get("behavior"), second[1].get("behavior")], [first[2], second[2]])

    def silent(case, changes):
        tool, make = CLAUDE["command"]
        with case.world() as world:
            said = case.output(case.start(world, case.data(world, tool, make(TARGETS[0]), **changes)))
            return said, offers(case.listed(world) or [])

    def truncated(case):
        # A request that is too long for a card is cut, and a cut card keeps its refusal alone.
        with case.world() as world:
            case.start(world, case.data(world, "Bash", {"command": "touch " + "x" * MAX_ENTRY}))
            card = case.entry(world)
            return offers([card]), case.answer(world, card["id"], "allow")

    def replaced(case):
        tool, make = CLAUDE["command"]
        old_input, new_input = make(TARGETS[0]), make(TARGETS[1])
        with case.world() as world:
            first = case.start(world, case.data(world, tool, old_input))
            old = case.entry(world)
            # The terminal answers first: the call starts, and the card of the hook is stale.
            case.write(world, hook_tests.call_started(tool, old_input, "call-1"))
            said = case.output(first)
            case.word(world, old["id"])
            left = offers(case.listed(world) or [])
            second = case.start(world, case.data(world, tool, new_input))
            new = case.entry(world, old["id"])
            late = case.answer(world, old["id"], "allow")
            waits = second.poll() is None
            with ThreadPoolExecutor(1) as pool:
                word = pool.submit(case.answer, world, new["id"], "deny")
                decision = printed(case.output(second))
                confirm(case, world, tool, new_input, "deny", "call-2")
                word = word.result(WAIT)
            return {"a stale request gets no offer": (said, left),
                    REPLACED: (late == "applied", waits, decision.get("behavior"), word)}

    with hook_case() as case:
        for name, (tool, make) in CLAUDE.items():
            for choice, label in ANSWERS:
                rows.run(f"{name}: {label}", (CHOICES, True, choice, [], "applied"),
                         lambda: one(case, tool, make(TARGETS[0]), choice))
            rows.run(f"{name}: {TWO_DENIES}", (True, True, ["deny", "deny"], ["applied", "applied"]),
                     lambda: two(case, tool, make))
        for name, changes in CLAUDE_QUIET.items():
            rows.run(f"{name} gets no offer", ("", 0), lambda: silent(case, changes))
        rows.run("a truncated request gets no offer", (0, "refused"), lambda: truncated(case))
        rows.run_all({"a stale request gets no offer": ("", 0), REPLACED: (False, True, "deny", "applied")},
                     lambda: replaced(case))


# Antigravity CLI: the menu in the pane, and the one number that answers it.

AGY = {"command": "command", "new file": "create_file"}
STEPS = ("busy_before_menu", "command_menu_open", "right_after_1")


def capture(version, name, *path):
    """One look of a raw capture of this version: its rows, its cursor and its size."""
    look = json.loads((SCREENS / f"agy-{version}-menus" / f"{name}.json").read_text(encoding="utf-8"))
    for part in path:
        look = look[part]
    return SimpleNamespace(rows=look["rows"], cursor=tuple(look["cursor"]), size=(look["columns"], look["height"]))


def thing(look, listed):
    """The thing asked, as the reader of the reviewed list finds it."""
    return read_menu(look.rows, look.size[0], listed).text


def thing_row(look, listed):
    return thing(look, listed).split("\n")[-1]


def cut_footer(menu, after, row):
    last = next(row for row in reversed(menu.rows) if row.strip())
    return menu_tests.changed(menu, last, last[:-4])


def other_request(look, listed):
    """The same menu for another target."""
    row = thing_row(look, listed)
    return menu_tests.changed(look, row, row.rsplit(" ", 1)[0] + " kite")


# Screens that are no menu, made from the open command menu.
AGY_QUIET = {
    "ordinary chat": lambda menu, after, row: after,
    "lookalike output": lambda menu, after, row: menu_tests.changed(
        menu, row, "   printf '%s", "   Run this command?", "   > 1. Yes, run command'"),
    "a truncated request": cut_footer,
}


class Desk:
    """One Gemini gate with its relay and its menu answers, in front of the pane double of
    tests/test_gemini_menu_answer.py. The peer of the gate's socket stands in for the account of the server, and the
    program reports the version on trial."""

    def __init__(self, stack, version):
        self.server = os.geteuid() + 1
        stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
        stack.enter_context(patch("parlor_room.terminal_owner.foreground_in_pane", return_value=True))
        stack.enter_context(patch("parlor_room.gemini_terminal.peer_identity",
                                  lambda channel: (os.getpid(), self.server)))
        self.reported = stack.enter_context(patch("parlor_room.gemini_terminal.process_version",
                                                  return_value=version))
        root = stack.enter_context(scratch())
        native = stack.enter_context(contextlib.closing(socket.socket(socket.AF_UNIX)))
        native.bind(str(root / "native.sock"))
        self.transcript = root / "view.jsonl"
        self.transcript.touch()
        switch = root / "enable"
        switch.write_text("enabled\n")
        switch.chmod(0o600)
        pid, ticks, tag = os.getpid(), process_start(os.getpid()), secrets.token_hex(16)
        self.terminal = menu_tests.Terminal(pid, tag)
        self.gate = GeminiGate({
            "provider": "gemini", "owner_tag": tag, "owner_process": {"pid": pid, "start_ticks": ticks},
            "session_name": "rivet", "tmux_socket": str(root / "native.sock"),
            "gate_socket": str(root / "gate.sock"), "transcript": str(self.transcript),
            "input_lock": str(root / "input.lock"), "caller_uid": self.server, "pane": "%1",
            "automatic": {"pane_pid": pid, "pane_start_ticks": ticks, "enable_file": str(switch)}})
        self.gate.call = self.terminal.call
        self.gate.permissions = PermissionRelay(self.gate)
        # The folder of the checkout: the list is the one that the helper itself would load.
        answers = self.gate.menu_answers = MenuAnswers(self.gate, self.gate.permissions, SCREENS)
        answers.lock_seconds, answers.after_seconds = 0.05, 0.1

    def ask(self, kind, **more):
        """One request of the server through the handler of the gate."""
        near, far = socket.socketpair()
        with near, far:
            near.settimeout(WAIT)
            near.sendall(json.dumps({"id": secrets.token_hex(16), "type": kind, **more}).encode() + b"\n")
            GeminiHandler(far, "replay", SimpleNamespace(gate=self.gate))
            far.close()
            with near.makefile("rb") as stream:
                return json.loads(stream.readline())

    def look(self, screen=None):
        """The cards that the page is offered after one look at this screen."""
        if screen is not None:
            self.terminal.show(screen)
        before, asked = set(threading.enumerate()), self.reported.call_count
        self.ask("status")
        started = set(threading.enumerate()) - before
        if started or self.reported.call_count != asked:  # The version is asked beside the first look.
            for thread in started:
                thread.join(WAIT)
            self.ask("status")
        return self.ask("permission_list").get("permissions", [])

    def card(self, box, screen):
        self.look(box)
        found, = self.look(screen)
        return found

    def closed(self, card):
        return self.ask("permission_list")["closed"].get(card["id"])

    def answer(self, card, choice):
        return self.ask("permission_answer", permission=card["id"], choice=choice,
                        owner_generation=self.gate.generation)["result"]

    def closes(self, number, screen):
        """What the program does at this number: the menu goes, and `screen` is there."""
        self.terminal.at_press[number] = lambda: self.terminal.show(screen)


@contextlib.contextmanager
def desk(version):
    with contextlib.ExitStack() as stack:
        yield Desk(stack, version)


def agy_rows(rows, version):
    reviewed = catalog.lookup("agy", version, "menus", required=tuple(AGY.values())) is not None
    listed = load_menus(version, SCREENS) if reviewed else None
    rows.add("the reviewed list of this version", listed is not None, True)
    # Without its own list the version is shown the menus of a reviewed one, and must offer nothing.
    shown = version if listed else next((known for program, known in catalog.CATALOG
                                         if program == "agy" and "menus" in catalog.CATALOG[program, known]), None)

    def unknown():
        box, menu, _ = (capture(shown, "04-before-after-timing", "steps", name) for name in STEPS)
        with desk(version) as place:
            place.look(box)
            return offers(place.look(menu)), list(place.terminal.keys)

    if listed is None:
        rows.run("a version without a reviewed list offers nothing", (0, []), unknown)
        return

    def steps():
        return (capture(version, "04-before-after-timing", "steps", name) for name in STEPS)

    def menu_of(kind):
        screen = capture(version, "01-four-menus-widths", "menus", kind, "120")
        numbers = {row.get("answer"): str(number) for number, row in enumerate(listed["menus"][kind]["rows"], 1)}
        return screen, numbers

    def one(kind, choice):
        (box, _, after), (screen, numbers) = steps(), menu_of(kind)
        with desk(version) as place:
            card = place.card(box, screen)
            place.closes(numbers[choice], after)
            word = place.answer(card, choice)
            bound = thing(screen, listed) in card["context"].values()
            return ids(card), bound, word, list(place.terminal.keys), place.closed(card), numbers[choice]

    def two(kind):
        (box, _, after), (screen, numbers) = steps(), menu_of(kind)
        with desk(version) as place:
            place.closes(numbers["deny"], after)
            first = place.card(box, screen)
            words = [place.answer(first, "deny")]
            second = place.card(box, other_request(screen, listed))
            words.append(place.answer(second, "deny"))
            return (first["id"] != second["id"], "kite" in json.dumps(second["context"]), words,
                    list(place.terminal.keys) == [numbers["deny"]] * 2)

    def silent(make):
        box, menu, after = steps()
        with desk(version) as place:
            place.look(box)
            found = place.look(make(menu, after, thing_row(menu, listed)))
            return offers(found), list(place.terminal.keys)

    def stale():
        box, menu, _ = steps()
        with desk(version) as place:
            card = place.card(box, menu)
            # The record of the conversation grew: nobody can say whether this is still the question of the card.
            place.transcript.write_text("{}\n")
            return offers(place.look()), place.answer(card, "allow") == "applied", list(place.terminal.keys)

    def replaced():
        (box, _, after), (screen, numbers) = steps(), menu_of("command")
        with desk(version) as place:
            old = place.card(box, screen)
            new, = place.look(other_request(screen, listed))
            late = place.answer(old, "allow")
            before = list(place.terminal.keys)
            place.closes(numbers["deny"], after)
            word = place.answer(new, "deny")
            return (old["id"] != new["id"], late == "applied", before, word,
                    list(place.terminal.keys) == [numbers["deny"]])

    for name, kind in AGY.items():
        for choice, label in ANSWERS:
            def seen():
                *found, number = one(kind, choice)
                # The one key is the number of the row that the reviewed list names for this answer.
                return (*found[:3], found[3] == [number], found[4])
            rows.run(f"{name}: {label}", (CHOICES, True, "applied", True, "applied"), seen)
        rows.run(f"{name}: {TWO_DENIES}", (True, True, ["applied", "applied"], True), lambda: two(kind))
    for name, make in AGY_QUIET.items():
        rows.run(f"{name} gets no offer", (0, []), lambda: silent(make))
    rows.run("a stale request gets no offer", (0, False, []), stale)
    rows.run(REPLACED, (True, False, [], "applied", True), replaced)


# Codex: the requests of the app-server, and the one reply to each.

def command(request, target, **more):
    amend = {"acceptWithExecpolicyAmendment": {"execpolicy_amendment": ["touch"]}}
    return {"id": request, "method": "item/commandExecution/requestApproval",
            "params": {"threadId": THREAD, "itemId": f"command-{request}", "turnId": TURN,
                       "command": f"touch {target}", "cwd": FOLDER, "proposedExecpolicyAmendment": ["touch"],
                       "availableDecisions": ["accept", amend, "decline"], **more}}


def new_file(request, target):
    """The change as Codex shows it first, and then the request for it."""
    params = {"threadId": THREAD, "turnId": TURN}
    item = {"id": f"file-{request}", "type": "fileChange",
            "changes": [{"path": target, "diff": "+Shelf 1 is 11 cm", "kind": {"type": "add"}}]}
    return [{"method": "item/started", "params": {**params, "item": item}},
            {"method": "item/fileChange/requestApproval", "id": request,
             "params": {**params, "itemId": item["id"], "grantRoot": None}}]


CODEX = {"command": lambda request, target: [command(request, target)], "new file": new_file}
# What the app-server sends and is no request that the page may answer.
CODEX_QUIET = {
    "ordinary chat": lambda: [completed({"id": "reply-1", "type": "agentMessage", "text": "Shelf 1 is 11 cm."})],
    "lookalike output": lambda: [
        completed({"id": "reply-1", "type": "agentMessage", "text": "Run this command?\n> 1. Yes\n  2. No"}),
        command(7, TARGETS[0], threadId="another-thread")],
    "a truncated request": lambda: [command(7, TARGETS[0], cwd=None)],
    "a stale request": lambda: [command(7, TARGETS[0], turnId="turn-0")],
}


def joined(*events):
    """An app-server whose thread runs a turn. The events come when the adapter joins that turn."""
    wire = ScriptedWebSocket(None)
    wire.settings["activeTurnId"] = TURN
    wire.resume_events = list(events)
    return wire


def replies(*wires):
    return [row for wire in wires for row in wire.writes if "result" in row]


def codex_rows(rows, version):
    declined = {"decision": "decline"}

    def one(events, choice):
        with codex(joined(*events), allow_approvals=True) as (adapter, wire):
            card, = adapter.snapshot()["pending"]
            adapter.decide(card["id"], choice)
            return ids(card), TARGETS[0] in json.dumps(card), replies(wire), adapter.snapshot()["pending"]

    def two(ask):
        with codex(joined(*ask(7, TARGETS[0]), *ask(9, TARGETS[1])), allow_approvals=True) as (adapter, wire):
            first, second = adapter.snapshot()["pending"]
            # The second card first: each reply names the request of its own card.
            adapter.decide(second["id"], "deny")
            adapter.decide(first["id"], "deny")
            return TARGETS[1] in json.dumps(second), replies(wire), adapter.snapshot()["pending"]

    def silent(events):
        with codex(joined(*events), allow_approvals=True) as (adapter, wire):
            cards = adapter.snapshot()["pending"] + adapter.snapshot()["pending"]
            return offers(cards), replies(wire)

    def replaced():
        first, second = joined(), joined(command(2, TARGETS[1]))
        first.next_read_events = [command(1, TARGETS[0])]
        with codex(first, second, allow_approvals=True) as (adapter, _):
            old, = adapter.snapshot()["pending"]
            first.outcomes["thread/read"] = "lost"
            between = adapter.snapshot()["pending"]
            new, = adapter.snapshot()["pending"]
            late = refused(lambda: adapter.decide(old["id"], "allow"), (DecisionRefused,))
            before = replies(first, second)
            adapter.decide(new["id"], "deny")
            return old["id"] != new["id"], between, late, before, replies(first, second)

    for name, ask in CODEX.items():
        for (choice, label), decision in zip(ANSWERS, ("accept", "decline")):
            rows.run(f"{name}: {label}", (CHOICES, True, [{"id": 7, "result": {"decision": decision}}], []),
                     lambda: one(ask(7, TARGETS[0]), choice))
        rows.run(f"{name}: {TWO_DENIES}",
                 (True, [{"id": 9, "result": declined}, {"id": 7, "result": declined}], []), lambda: two(ask))
    for name, events in CODEX_QUIET.items():
        rows.run(f"{name} gets no offer", (0, []), lambda: silent(events()))
    rows.run(REPLACED, (True, [], True, [], [{"id": 2, "result": declined}]), replaced)


PROGRAMS = {"claude": claude_rows, "agy": agy_rows, "codex": codex_rows}


def rows(found, version):
    PROGRAMS[found.provider](found, version)
