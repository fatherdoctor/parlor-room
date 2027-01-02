import contextlib
import io
import json
import os
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room import pictures
from parlor_room.claude_terminal import ClaudeGate
from parlor_room.terminal_gate import DeliveryUnconfirmed
from parlor_room.terminal_owner import RegisteredGate, Trial, read_registration
from parlor_room.transcript import NEW, process_start

try:
    from . import test_claude_terminal
except ImportError:  # `discover -s tests` loads each file as a top-level module.
    import test_claude_terminal


@unittest.skipIf(os.geteuid() == 0, "owner gate must run without root")
class RegisteredGateTests(unittest.TestCase):
    def make_config(self, root, socket_path, pid, ticks, **extra):
        return {
            "provider": "claude",
            "owner_tag": "1" * 32,
            "owner_process": {"pid": pid, "start_ticks": ticks},
            "tmux_socket": str(socket_path),
            "gate_socket": str(root / "bridge.sock"),
            "transcript": str(root / "view.jsonl"),
            "input_lock": str(root / "input.lock"),
            "caller_uid": os.geteuid(),
            "pane": "%1",
            "automatic": {
                "pane_pid": pid,
                "pane_start_ticks": ticks,
                "enable_file": str(root / "enable"),
            },
            **extra,
        }

    def test_owner_registration_refuses_other_users_permissions_and_links(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "registration.json"
            path.write_text(json.dumps({"provider": "claude"}))
            path.chmod(0o600)
            self.assertEqual(read_registration(path), {"provider": "claude"})
            path.chmod(0o640)
            with self.assertRaises(ValueError):
                read_registration(path)
            link = Path(tmp) / "link"
            link.symlink_to(path)
            with self.assertRaises(OSError):
                read_registration(link)

    def test_owner_registration_accepts_every_mode_with_no_group_other_or_execute_bits(self):
        # A mode passes when group and others get nothing and nobody has execute; the owner's own bits are free.
        table = ((0o400, True), (0o600, True),
                 (0o640, False), (0o644, False),
                 (0o444, False), (0o500, False), (0o700, False), (0o666, False))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "registration.json"
            for mode, accepted in table:
                with self.subTest(mode=oct(mode)):
                    # A read-only mode of before would refuse the write, so each case starts with no file.
                    path.unlink(missing_ok=True)
                    path.write_text(json.dumps({"provider": "claude"}))
                    path.chmod(mode)
                    if accepted:
                        self.assertEqual(read_registration(path), {"provider": "claude"})
                    else:
                        with self.assertRaises(ValueError):
                            read_registration(path)

    @patch("parlor_room.terminal_owner.foreground_in_pane", new=lambda *args: True)
    def test_gate_refuses_replaced_process_and_socket(self):
        with tempfile.TemporaryDirectory() as tmp, socket.socket(socket.AF_UNIX) as original:
            root = Path(tmp)
            socket_path = root / "native.sock"
            original.bind(str(socket_path))
            pid = os.getpid()
            ticks = process_start(pid)
            gate = RegisteredGate(self.make_config(root, socket_path, pid, ticks))
            self.assertEqual(gate.tag_option, "@parlor_room_owner")
            self.assertTrue(gate.owner_current())
            gate.owner_ticks = ticks + 1
            self.assertFalse(gate.owner_current())
            gate.owner_ticks = ticks
            socket_path.unlink()
            with socket.socket(socket.AF_UNIX) as replacement:
                replacement.bind(str(socket_path))
                self.assertFalse(gate.owner_current())
                self.assertEqual(gate.status()["reason"], "unavailable")

    def test_rediscover_requires_session_identity_and_foreground(self):
        with tempfile.TemporaryDirectory() as tmp, socket.socket(socket.AF_UNIX) as native:
            root = Path(tmp)
            socket_path = root / "native.sock"
            native.bind(str(socket_path))
            (root / "view.jsonl").touch()
            pid = os.getpid()
            ticks = process_start(pid)
            gate = RegisteredGate(self.make_config(root, socket_path, pid, ticks))
            gate.owner_ticks = ticks + 99
            self.assertFalse(gate.owner_current())

            retagged = []
            panes = [f"%0\t{pid}\t0\tfixture-desk\t\tbash"]

            def fake_call(command, *args, **kwargs):
                if command == "show-options":
                    self.assertIn("-q", args)
                    return b"\n"
                if command == "list-panes":
                    return ("\n".join(panes) + "\n").encode()
                if command == "set-option":
                    retagged.append(args)
                    return b""
                raise AssertionError(command)

            gate.call = fake_call

            gate.session_name = "fixture-desk"
            # Background child on a real PTY (pgrp != tpgid) must be refused.
            bg_stat = lambda p, uid: (1, 200, 34823, 100, ticks) if p == pid else None
            with patch("parlor_room.terminal_owner.pane_descendants", return_value=[(pid, ticks, 0)]), \
                    patch("parlor_room.terminal_owner.process_command", return_value=("claude", ["claude"])), \
                    patch("parlor_room.terminal_owner.process_stat", side_effect=bg_stat):
                self.assertFalse(gate.rediscover())
                self.assertEqual(retagged, [])

            # Foreground provider (pgrp == tpgid on same PTY) on a restarted untagged owner socket.
            fg_stat = lambda p, uid: (1, 100, 34823, 100, ticks) if p == pid else None
            with patch("parlor_room.terminal_owner.pane_descendants", return_value=[(pid, ticks, 0)]), \
                    patch("parlor_room.terminal_owner.process_command", return_value=("claude", ["claude"])), \
                    patch("parlor_room.terminal_owner.process_stat", side_effect=fg_stat):
                gate.session_name = None
                self.assertFalse(gate.rediscover())
                self.assertEqual(retagged, [])
                gate.session_name = "fixture-desk"
                # A gate that nobody told sets no tag on a server that started again.
                self.assertEqual(gate.search(), "tmux_restarted")
                self.assertFalse(gate.rediscover())
                self.assertEqual((retagged, gate.owner_ticks), ([], ticks + 99))
                # With the tag of `join` and the program's record of this process, it relinks and sets the tag.
                gate.own_tag = True
                gate.same_conversation = lambda found, started: (found, started) == (pid, ticks)
                self.assertTrue(gate.rediscover())
            with patch("parlor_room.terminal_owner.process_stat", side_effect=bg_stat):
                self.assertFalse(gate.owner_current())
            with patch("parlor_room.terminal_owner.process_stat", return_value=(1, 100, 0, -1, ticks)):
                self.assertFalse(gate.owner_current())
            self.assertEqual(gate.pane, "%0")
            self.assertEqual(gate.session_name, "fixture-desk")
            self.assertEqual(retagged, [("-s", "@parlor_room_owner", "1" * 32)])

            # Status advertises live owner_process when available.
            with patch.object(gate, "inspect", return_value=("ready", ("fp",))):
                st = gate.status()
            self.assertTrue(st["available"])
            self.assertEqual(st["owner_process"], {"pid": pid, "start_ticks": ticks})


# What each case of `SearchTests` changes before the search. `t` is the test, and `stack` ends with the case.

def nothing(t, stack):
    pass


def no_name(t, stack):
    t.gate.session_name = t.gate.session_id = None


def another_account(t, stack):
    # A process of another account cannot be read.
    stack.enter_context(patch("parlor_room.terminal_owner.process_identity", return_value=None))


def no_socket(t, stack):
    t.socket_path.unlink()


def bind_socket(t, stack):
    stack.enter_context(socket.socket(socket.AF_UNIX)).bind(str(t.socket_path))


def new_socket(t, stack):
    t.socket_path.unlink()
    bind_socket(t, stack)


def other_name(t, stack):
    t.terminal.panes = [f"%2\t{t.pid}\t0\tother-desk\tother-01\tclaude"]


def other_tag(t, stack):
    t.terminal.tag = "0" * 32


def no_tag(t, stack):
    t.terminal.tag = ""


def other_program(t, stack):
    t.command = ("bash", ["bash"])


def background(t, stack):
    stack.enter_context(patch("parlor_room.terminal_owner.foreground_in_pane", return_value=False))


def folder(found):
    def change(t, stack):
        t.gate.work_folder, t.folder = "/srv/desk", found
    return change


def no_file(t, stack):
    t.case.transcript.unlink()


def two_panes(t, stack):
    t.terminal.panes = [f"{pane}\t{t.pid}\t0\tclaude-desk\tclaude-01\tclaude" for pane in ("%2", "%4")]


def told(answer, *, own_tag=None, tag=None, socket_is_new=False):
    """Whoever made the gate told it what it cannot know. `t.answer` is what the record says of the new process."""
    def change(t, stack):
        t.answer = answer
        t.gate.same_conversation = lambda pid, start: t.answer if (pid, start) == (t.pid, t.ticks) else None
        t.gate.own_tag = own_tag
        if tag is not None:
            t.terminal.tag = tag
        if socket_is_new:
            new_socket(t, stack)
    return change


def made_without_socket(t, stack):
    # After a reboot nothing lies at the path. Something else than a socket there is still an error.
    t.socket_path.unlink()
    t.socket_path.write_text("")
    with t.assertRaises(ValueError):
        t.make_gate()
    t.socket_path.unlink()
    t.gate = t.make_gate()
    t.assertIs(t.gate.owner_current(), False)
    t.assertEqual(t.gate.search(), "none")
    told(True, own_tag=True)(t, stack)
    bind_socket(t, stack)


def loads_used(t, stack):
    # The registered process lives. The helper of before typed the one line of a trial, and no receipt came.
    t.terminal.pane_id, t.terminal.panes = "%1", None
    t.gate.owner_ticks = t.ticks
    t.assertIs(t.gate.owner_current(), True)
    t.gate.trial = Trial("used")
    told(True)(t, stack)


# What happens after a search that said `found`.

def record_comes(t):
    t.answer = True
    t.gate.status()
    t.assertEqual(t.words, ["open", None])


def other_record_comes(t):
    t.answer = False
    t.gate.status()
    t.assertEqual((t.gate.pane, t.gate.owner_ticks), ("%1", t.ticks + 1))


def found_twice(t):
    # A tmux question that failed starts a search, and it finds the process that is linked already.
    t.assertEqual(t.gate.search(), "found")
    other_record_comes(t)


def search_sees_other_record(t):
    # The status of a gate with a helper only reads, so the search itself takes the relink back.
    t.answer = False
    t.gate.status_read_only = True
    t.assertEqual(t.gate.search(), "other_conversation")
    t.assertEqual((t.gate.pane, t.gate.owner_ticks), ("%1", t.ticks + 1))


def receipt(t):
    # A line in the queue of a turn has no record yet, so the trial waits for an idle screen.
    t.terminal.status_line = "Working"
    t.assertIs(t.send(), False)
    t.terminal.status_line = "Ready"
    # tmux saw another pane state: nothing was typed, and the trial is open again.
    t.terminal.stale = True
    t.assertIs(t.send(), False)
    t.terminal.stale = False
    t.assertIs(t.send(), True)
    t.assertEqual((t.terminal.pasted, t.words), (["Hello, Rivet"], ["open", "used", "open", "used", None]))


def no_receipt(t):
    t.terminal.record = lambda *row: None
    t.gate.send_seconds = 0.3
    t.assertEqual(t.send(), "unconfirmed")
    # A record that names this conversation now comes too late.
    t.answer = True
    t.assertIs(t.send("And a second line, Rivet"), False)
    t.assertEqual((t.terminal.pasted, t.words), (["Hello, Rivet"], ["open", "used"]))


def two_gates(t):
    other = t.make_gate()
    other.trial = t.gate.trial
    other.owner_ticks += 1
    t.assertEqual(other.search(), "found")
    t.terminal.record = lambda *row: None
    other.send_seconds = 0.3
    t.assertEqual(t.send(gate=other), "unconfirmed")
    t.assertEqual(other.status().get("away"), "no_receipt")


CASES = (
    ("found", "the session that started again", nothing, None),
    ("no_name", "a registration that names no session", no_name, None),
    ("none", "a process of another account", another_account, None),
    ("none", "nothing at the path of the socket", no_socket, None),
    ("none", "a session of another name", other_name, None),
    ("none", "another owner tag", other_tag, None),
    ("none", "another program", other_program, None),
    ("none", "a program that is not in front of the terminal", background, None),
    ("none", "another working folder", folder("/srv/other"), None),
    ("found", "the working folder of the record", folder("/srv/desk"), None),
    ("none", "a conversation with no file", no_file, None),
    ("two", "two panes that fit", two_panes, None),
    ("other_conversation", "a record of another conversation", told(False), None),
    ("tmux_restarted", "a new server, and nobody told the gate", no_tag, None),
    ("tmux_restarted", "a new server with a tag that the owner set by hand", told(True, tag=""), None),
    ("tmux_restarted", "a new server and no record", told(None, own_tag=True, tag=""), None),
    ("tmux_restarted", "a new socket under the old tag", new_socket, None),
    ("found", "a new server, the tag of join and a record", told(True, own_tag=True, tag=""), None),
    ("found", "a new socket, the tag of join and a record", told(True, own_tag=True, socket_is_new=True), None),
    ("found", "a gate that was made with no socket", made_without_socket, None),
    ("found", "no record, then a record of this conversation", told(None), record_comes),
    ("other_conversation", "no record, then a record of another conversation", told(None), other_record_comes),
    ("other_conversation", "found twice, then a record of another conversation", told(None), found_twice),
    ("other_conversation", "a second search sees another conversation", told(None), search_sees_other_record),
    ("found", "a trial whose line has its receipt", nothing, receipt),
    ("no_receipt", "a trial whose line has no receipt, then a record", told(None), no_receipt),
    ("no_receipt", "a new gate that loads a used trial", loads_used, None),
    ("no_receipt", "two gates with one trial", nothing, two_gates),
)


@unittest.skipIf(os.geteuid() == 0, "owner gate must run without root")
class SearchTests(unittest.TestCase):
    """One Claude gate over the synthetic pane of test_claude_terminal. Its registered process is gone, and the
    session has the dead pane of before, the pane of a new process, and a pane of another session."""

    def setUp(self):
        # The audit records go to standard error.
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.pid = os.getpid()
        self.ticks = process_start(self.pid)
        owner = "parlor_room.terminal_owner."
        self.enterContext(patch(owner + "pane_descendants", side_effect=lambda pane, uid: [(self.pid, self.ticks, 0)]))
        self.enterContext(patch(owner + "process_command", side_effect=lambda pid, uid: self.command))
        self.enterContext(patch(owner + "process_folder", side_effect=lambda pid, uid: self.folder))
        self.fresh()

    def fresh(self):
        self.case = test_claude_terminal.ClaudeGateTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.terminal = self.case.terminal
        self.socket_path = self.case.root / "native.sock"
        self.command, self.folder, self.answer = ("claude", ["claude"]), "/srv/desk", None
        self.retagged, self.words = [], []
        self.terminal.pane_id = "%2"
        self.terminal.panes = [f"%1\t{self.pid}\t1\tclaude-desk\tclaude-01\tclaude",
                               f"%2\t{self.pid}\t0\tclaude-desk\tclaude-01\tclaude",
                               f"%3\t{self.pid + 100}\t0\tother-desk\tother-01\tbash"]
        self.gate = self.make_gate()
        self.gate.owner_ticks += 1

    def make_gate(self):
        gate = ClaudeGate(self.case.config(session_name="claude-desk", session_id="claude-01"))
        gate.call = self.call
        gate.trial.changed = self.words.append
        return gate

    def call(self, command, *args, **options):
        if command == "set-option":
            self.retagged.append(args)
            self.terminal.tag = args[-1]
            return b""
        return self.terminal.call(command, *args, **options)

    def send(self, text="Hello, Rivet", gate=None):
        gate = gate or self.gate
        try:
            info = self.case.transcript.stat()
            named = f"{info.st_dev}:{info.st_ino}"
        except FileNotFoundError:
            named = NEW
        try:
            return gate.send({"type": "send", "text": text, "transcript": named,
                              "owner_generation": gate.generation}, os.geteuid())
        except DeliveryUnconfirmed:
            return "unconfirmed"

    def test_a_search_says_one_word_and_takes_only_what_is_proven(self):
        process = {"pid": self.pid, "start_ticks": self.ticks}
        for word, name, change, then in CASES:
            with self.subTest(name), contextlib.ExitStack() as stack:
                self.fresh()
                change(self, stack)
                before, untagged = self.gate.generation, self.terminal.tag == ""
                first = self.gate.search()
                if then is None:
                    self.assertEqual(first, word)
                else:
                    self.assertEqual(first, "found")
                    then(self)
                typed = list(self.terminal.pasted)
                status = self.gate.status()
                self.assertEqual((status["available"], status.get("away", "found")), (word == "found", word))
                if word == "found":
                    self.assertEqual((self.gate.pane, status["owner_process"]), ("%2", process))
                    self.assertNotEqual(self.gate.generation, before)
                    self.assertEqual(self.retagged, [("-s", "@parlor_room_owner", self.case.tag)] * untagged)
                    continue
                # A no takes nothing, sets no tag and types nothing.
                self.assertEqual(self.retagged, [])
                self.assertIs(self.send("A line for nobody"), False)
                self.assertEqual(self.terminal.pasted, typed)
                if then is None:
                    self.assertEqual((self.gate.pane, self.gate.generation), ("%1", before))

    def test_a_search_that_finds_the_linked_process_opens_no_trial(self):
        self.gate.owner_ticks = self.ticks
        self.assertEqual(self.gate.search(), "found")
        self.assertEqual((self.gate.trial.word, self.words), (None, []))

    def test_on_trial_stop_and_pictures_press_no_key(self):
        self.assertEqual(self.gate.search(), "found")
        turn = self.case.start_turn()
        self.gate.last_escape -= 60
        request = {"type": "stop", "turn": turn, "text": "Hello, Rivet", "transcript": self.case.identity(),
                   "owner_generation": self.gate.generation}
        module = "parlor_room.claude_terminal."
        attempt = pictures.Attempt([])
        for word, taken in (("open", False), (None, True)):
            self.gate.trial.set(word)
            with self.subTest(trial=word), patch(module + "PictureSend") as typed, \
                    patch(module + "pictures.attempt", side_effect=lambda submission, records, submit: submit(attempt)):
                self.terminal.status_line = "Ready"
                self.gate.send_pictures(request, os.geteuid(), [])
                self.assertIs(typed.called, taken)
                self.terminal.status_line = "Working"
                self.assertIs(self.gate.status()["controls"]["stop"], taken)
                self.assertIs(self.gate.stop(request, os.geteuid())["accepted"], taken)
                self.assertEqual(self.terminal.keys, ["Escape"] * taken)

    def test_the_status_of_a_gate_with_a_helper_only_reads(self):
        process = {"pid": self.pid, "start_ticks": self.ticks}
        told(True, own_tag=True, tag="")(self, None)
        self.gate.status_read_only = True
        status = self.gate.status()
        self.assertEqual((status["available"], self.gate.pane, self.gate.owner_ticks, self.retagged),
                         (False, "%1", self.ticks + 1, []))
        # A gate that runs alone has no helper that looks by the clock: its status searches.
        self.gate.status_read_only = False
        status = self.gate.status()
        self.assertEqual((status["available"], status.get("owner_process"), self.gate.pane, len(self.retagged)),
                         (True, process, "%2", 1))
        # `status` asks its own switch, and a send still reads the enable file.
        self.gate.status_switch = lambda: False
        self.assertEqual(self.gate.status()["reason"], "off")
        self.assertIs(self.send(), True)
