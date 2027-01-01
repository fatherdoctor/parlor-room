"""Claude Code interactive menus block sends, picture sends, file sends, and room wakes.

The four menu shapes come from the trial of Claude Code 2.1.358, redrawn with invented text and names.
"""

import contextlib
import io
import json
import os
import secrets
import socket
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import files, pictures, sessions
from parlor_room.claude_terminal import ClaudeHandler
from parlor_room.messages import MessageError
from parlor_room.room import wake_owner, wake_paste
from parlor_room.room.wake_stamp import Taken
from parlor_room.terminal_gate import AgentEnded, DeliveryUnconfirmed
from parlor_room.transcript import TranscriptAdapter, process_start

try:
    from . import test_claude_terminal, test_room_wake_paste
    from .picture_delivery_rig import PNG, batch
except ImportError:  # `discover -s tests` loads each file as a top-level module.
    import test_claude_terminal
    import test_room_wake_paste
    from picture_delivery_rig import PNG, batch


WIDE = "─" * 100
TOOL_INTERRUPT = "[Request interrupted by user for tool use]"


def menu_screen(cursor_x, *rows):
    rows = list(rows)
    cursor_y = next(at for at, row in enumerate(rows) if row[cursor_x:cursor_x + 1] == "❯")
    return rows, (cursor_x, cursor_y)


# All four menus seen in Claude Code 2.1.358: name, kind ("question" | "plan"), screen as `(rows, cursor)`.
MENUS = (
    ("one question", "question", menu_screen(
        2,
        "  Rivet asked which note should come first.",
        "",
        "  Ask · Note",
        "  Which note should come first?",
        "  ❯ 1. Shed",
        "       About the shed",
        "    2. Gate",
        "       About the gate",
        "    3. Type something else",
        "  ↑/↓ to navigate · enter to select · esc to cancel",
    )),
    ("multi-select option", "question", menu_screen(
        2,
        WIDE,
        "  Ask · Topics",
        "  Which notes should stay?",
        "  ❯ 1. [ ] Shed",
        "       About the shed",
        "    2. [x] Gate",
        "       About the gate",
        "    3. Type something else",
        "",
        "    4. Submit",
        "  ↑/↓ to navigate · space to toggle · esc to cancel",
    )),
    ("multi-select submit row", "question", menu_screen(
        2,
        WIDE,
        "  Ask · Topics",
        "  Which notes should stay?",
        "    1. [x] Shed",
        "    2. [ ] Gate",
        "    3. Type something else",
        "",
        "  ❯ 4. Submit",
        "  ↑/↓ to navigate · enter to confirm · esc to cancel",
    )),
    ("multi-select unnumbered checkboxes", "question", menu_screen(
        2,
        "  Ask · Topics",
        "  Which notes should stay?",
        "  ❯ [ ] Shed",
        "    [x] Gate",
        "    Type something else",
        "",
        "    Submit",
        "  ↑/↓ to navigate · space to toggle · esc to cancel",
    )),
    ("two questions first page", "question", menu_screen(
        2,
        "  Ask  Note   Cover   Submit",
        "  Which note should come first?",
        "  ❯ 1. Shed",
        "       About the shed",
        "    2. Gate",
        "       About the gate",
        "    3. Type something else",
        "  ↑/↓ to navigate · enter to select · esc to cancel",
    )),
    ("two questions submit page", "question", menu_screen(
        2,
        "  Ask  Note   Cover   Submit",
        "",
        "  Review your answers",
        "  • Which note should come first? → Shed",
        "  • Which cover should come first? → Moss",
        "",
        "  Ready to submit your answers?",
        "  ❯ 1. Submit answers",
        "    2. Cancel",
        "  enter to select · esc to cancel",
    )),
    ("plan approval", "plan", menu_screen(
        0,
        "Would you like to proceed?",
        "❯ 1. Yes, and use auto mode",
        "  2. Yes, manually approve edits",
        "  3. Tell Claude what to change",
        "     shift+tab to approve with this feedback",
        "ctrl+g to edit in Vim · ~/.claude/plans/note.md · esc to cancel",
    )),
)


class WakePane(test_room_wake_paste.Pane):
    """`test_room_wake_paste.Pane` that can show a custom menu screen and cursor."""

    def __init__(self, pid, tag, transcript):
        super().__init__(pid, tag, transcript, "claude")
        self.rows = None
        self.cursor = None

    def screen(self):
        return list(self.rows) if self.rows is not None else super().screen()

    def values(self):
        values = super().values()
        if self.cursor is not None:
            values["cursor_x"], values["cursor_y"] = self.cursor
        return values


@unittest.skipIf(os.geteuid() == 0, "the owner gate must run without root")
class ClaudeMenuBlockTests(unittest.TestCase):
    def setUp(self):
        self.log = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.uid = os.geteuid()
        self.fresh()

    def fresh(self):
        self.case = test_claude_terminal.ClaudeGateTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.terminal, self.gate = self.case.terminal, self.case.gate
        self.gate.last_escape -= 5
        self.gate.clear_wait = 0
        self.turn = self.case.start_turn()
        self.owner = self.case.root / "owner"
        self.enterContext(patch.dict(os.environ, {pictures.FOLDER_VARIABLE: str(self.owner)}))
        store_folder = self.case.root / "files"
        store_folder.mkdir(mode=0o700)  # The list makes its database, never the folder of the access file.
        self.file_store = files.Files(store_folder)
        self.picture_store = pictures.Pictures(store_folder)
        pid = os.getpid()
        self.adapter = TranscriptAdapter(
            self.case.transcript, "synthetic", provider="claude", input_uid=self.uid,
            owner_process={"pid": pid, "start_ticks": process_start(pid)}, owner_uid=self.uid,
        )
        self.adapter.exchange = self.exchange
        with patch.dict(sessions.ADAPTERS, {"claude": lambda cfg: self.adapter}):
            self.session = sessions.Session(
                {"id": "rivet", "provider": "claude", "label": "Rivet", "send": True},
                file_store=self.file_store,
            )

    def exchange(self, request, *, timeout=5, body=None):
        console, owner = socket.socketpair()
        with console, owner:
            console.settimeout(timeout)
            owner.settimeout(timeout)
            console.sendall(json.dumps({"id": secrets.token_hex(16), **request}).encode() + b"\n")
            if body is not None:
                console.sendall(body)
                console.shutdown(socket.SHUT_WR)
            ClaudeHandler(owner, ("fixture", self.uid), SimpleNamespace(gate=self.gate))
            return json.loads(console.makefile("rb").readline())

    def show(self, screen):
        self.terminal.rows, self.terminal.cursor = screen

    def close_menu(self, above_line=None):
        self.terminal.rows = self.terminal.cursor = None
        self.terminal.above_line = above_line
        self.terminal.status_line = "Ready"

    def snapshot(self):
        self.session.refreshed = 0
        return json.loads(self.session.snapshot())

    def test_all_four_menus_block_text_pictures_and_files_and_recover_when_closed(self):
        for name, kind, screen in MENUS:
            with self.subTest(name):
                self.fresh()
                self.show(screen)

                status = self.gate.status()
                self.assertFalse(status["ready"])
                self.assertEqual(status.get("menu"), kind)
                self.assertTrue(status["question"])
                self.assertTrue(status["controls"]["stop"])

                shown = self.snapshot()
                self.assertTrue(shown["send"])
                self.assertIn(f"Claude has a {kind} open.", shown["status"])
                self.assertIn("Your message goes when it is answered.", shown["status"])
                self.assertIn("Stop says no and ends the turn.", shown["status"])
                self.assertIn("stop", shown["controls"])

                # Text send through the handler and adapter types nothing and names the menu.
                with self.assertRaisesRegex(MessageError, f"^Claude has a {kind} open\\."):
                    self.adapter.send("Carry on with Shed", shown["generation"])
                self.assertEqual((self.terminal.pasted, self.terminal.entered), ([], []))

                # Picture send types nothing and reports the menu reason.
                reply = self.gate.send_pictures(
                    {"type": "send_pictures", "text": "See the sketch", "transcript": self.case.identity(),
                     "owner_generation": self.gate.generation, "submission": secrets.token_hex(16)},
                    self.uid, batch(1),
                )
                self.assertEqual(reply, {"state": "unsent", "reason": kind})
                self.assertEqual((self.terminal.pasted, self.terminal.entered), ([], []))

                # A picture and a file through the server: the answer to the page names the menu.
                image = self.picture_store.save("rivet", "kite", secrets.token_hex(16), PNG, "image/png")
                picture_reply = self.session.send_pictures(
                    self.picture_store, "kite", "See the sketch", shown["generation"],
                    secrets.token_hex(16), [image["id"]],
                )
                self.assertEqual(picture_reply, {"state": "unsent", "reason": kind})
                record = self.file_store.save("rivet", "kite", secrets.token_hex(16), "notes.md", b"# Moss\n")
                file_reply = self.session.send_file(
                    self.file_store, "kite", "Read this note", shown["generation"],
                    secrets.token_hex(16), record["id"],
                )
                self.assertEqual(file_reply, {"state": "unsent", "reason": kind})
                self.assertEqual((self.terminal.pasted, self.terminal.entered), ([], []))

                # After the menu closes (including via hook), the waiting message sends normally.
                hook_line = "Allowed by PermissionRequest hook" if kind == "question" else "Denied by PermissionRequest hook"
                self.close_menu(above_line=hook_line)
                after = self.gate.status()
                self.assertTrue(after["ready"])
                self.assertNotIn("menu", after)
                self.assertEqual(self.adapter.send("Carry on with Shed", self.snapshot()["generation"]), "confirmed")
                self.assertEqual(self.terminal.pasted, ["Carry on with Shed"])
                # The refused file is free for a new submission.
                again = self.session.send_file(
                    self.file_store, "kite", "Read this note", self.snapshot()["generation"],
                    secrets.token_hex(16), record["id"],
                )
                self.assertEqual(again["state"], "sent")

    def test_the_looks_before_paste_and_enter_ask_for_the_provider_program(self):
        # The same name stands in front, but the process behind it now runs another program.
        provider = ("node", ["node", "/opt/bin/claude"])
        other = ("node", ["node", "/opt/server.js"])
        for name, moment, pasted in (("before the paste", "load-buffer", []),
                                     ("before Enter", "after_paste", ["Carry on"])):
            with self.subTest(name):
                self.fresh()
                self.terminal.program = "node"
                running = [provider]

                def change():
                    running[0] = other

                if moment == "after_paste":
                    self.terminal.after_paste = change
                else:
                    def call(command, *args, **kwargs):
                        if command == "load-buffer":
                            change()
                        return self.terminal.call(command, *args, **kwargs)

                    self.gate.call = call
                with patch("parlor_room.terminal_owner.process_command", side_effect=lambda pid, uid: running[0]):
                    with self.assertRaises(AgentEnded):
                        self.case.send("Carry on")
                self.assertEqual((self.terminal.pasted, self.terminal.entered), (pasted, []))

    def test_menu_opening_between_look_and_key_gets_no_text_or_enter(self):
        _, _, plan_screen = MENUS[-1]
        # Between look and paste: cursor-guarded paste returns stale and types nothing.
        self.terminal.before_paste = lambda: self.show(plan_screen)
        self.assertFalse(self.case.send("Race before paste"))
        self.assertEqual((self.terminal.pasted, self.terminal.entered), ([], []))
        self.assertEqual(self.gate.menu_refusal, "plan")

        # Between paste and Enter: unchanged() sees the menu and withholds Enter.
        self.fresh()
        self.terminal.after_paste = lambda: self.show(plan_screen)
        with self.assertRaises(DeliveryUnconfirmed):
            self.case.send("Race before enter")
        self.assertEqual((self.terminal.pasted, self.terminal.entered), (["Race before enter"], []))
        self.assertEqual(self.gate.menu_refusal, "plan")

        # Between that look and Enter: the key would take the marked choice, "Yes, and use auto mode".
        for name, _, screen in MENUS:
            with self.subTest(name):
                self.fresh()
                self.terminal.before_enter = lambda screen=screen: self.show(screen)
                with self.assertRaises(DeliveryUnconfirmed):
                    self.case.send("Race at enter")
                self.assertEqual((self.terminal.pasted, self.terminal.entered), (["Race at enter"], []))

    def test_a_composer_that_moves_in_a_busy_turn_still_takes_the_message_once(self):
        for moment in ("before_paste", "before_enter", "during the look"):
            with self.subTest(moment):
                self.fresh()
                moves = []

                def move():
                    # One more row of output above the composer, once.
                    if not moves:
                        moves.append(moment)
                        self.terminal.above_line = "✳ Churning…"

                if moment == "during the look":
                    screen = self.terminal.screen

                    def moving_screen():
                        rows = screen()
                        if self.terminal.buffer is not None:
                            move()
                        return rows

                    self.terminal.screen = moving_screen
                else:
                    setattr(self.terminal, moment, move)
                self.assertTrue(self.case.send("Carry on"))
                self.assertEqual((moves, self.terminal.pasted, self.terminal.entered),
                                 ([moment], ["Carry on"], ["Carry on"]))

    def test_stop_still_cancels_each_menu(self):
        for name, _, screen in MENUS:
            with self.subTest(name):
                self.fresh()
                self.show(screen)
                self.terminal.on_escape = lambda: (self.close_menu(), self.terminal.record(TOOL_INTERRUPT))
                shown = self.snapshot()
                self.session.control("stop", shown["controls"]["stop"], shown["generation"])
                self.assertEqual((self.terminal.keys, self.terminal.pasted), (["Escape"], []))
                self.assertNotIn("menu", self.gate.status())

    def test_quoted_menus_and_busy_turns_do_not_block(self):
        composer = [WIDE, "❯ ", WIDE, "? for shortcuts"]
        busy_composer = ["✶ Pondering… (esc to interrupt)", WIDE, "❯ ", WIDE, "  ? for shortcuts"]
        for name, _, (menu_rows, _) in MENUS:
            for label, tail, prompt_offset in (("idle", composer, 1), ("busy", busy_composer, 2)):
                with self.subTest(menu=name, state=label):
                    self.fresh()
                    rows = ["  Kite quoted the menu:", *menu_rows, "", *tail]
                    cursor_y = len(rows) - len(tail) + prompt_offset
                    self.terminal.rows, self.terminal.cursor = rows, (2, cursor_y)
                    status = self.gate.status()
                    self.assertTrue(status["ready"])
                    self.assertNotIn("menu", status)
                    self.assertFalse(status["question"])
                    self.assertTrue(self.case.send(f"after {name} ({label})"))
                    self.assertEqual(self.terminal.pasted, [f"after {name} ({label})"])

    def test_room_wake_blocks_at_every_menu_and_wakes_after_close(self):
        with tempfile.TemporaryDirectory(prefix="parlor-room-menu-wake-") as home:
            root = Path(home)
            native = socket.socket(socket.AF_UNIX)
            self.addCleanup(native.close)
            native.bind(str(root / "native.sock"))
            transcript = root / "view.jsonl"
            transcript.write_text('{"type": "system", "sessionId": "view", "timestamp": "2020-01-01T00:00:00Z"}\n')
            send_switch = root / "send.enabled"
            wake_switch = root / "wake.enabled"
            for path in (send_switch, wake_switch):
                path.write_text("enabled\n")
                path.chmod(0o600)
            pid = os.getpid()
            ticks = process_start(pid)
            tag = secrets.token_hex(16)
            reg = root / "claude.json"
            reg.write_text(json.dumps({
                "provider": "claude", "owner_tag": tag, "session_name": "desk-helper",
                "owner_process": {"pid": pid, "start_ticks": ticks},
                "tmux_socket": str(root / "native.sock"), "gate_socket": str(root / "send.sock"),
                "transcript": str(transcript), "input_lock": str(root / "input.lock"),
                "caller_uid": self.uid, "pane": "%1",
                "automatic": {"pane_pid": pid, "pane_start_ticks": ticks, "enable_file": str(send_switch)},
            }))
            reg.chmod(0o600)
            member = root / "desk.json"
            member.write_text(json.dumps({
                "id": "claude-a", "room": "desk", "kind": "local", "socket": str(root / "desk.sock"),
                "console_uid": self.uid, "token_file": str(root / "desk.value"),
            }))
            member.chmod(0o600)
            wake_cfg = root / "wake.json"
            wake_cfg.write_text(json.dumps({
                "registration": str(reg), "wake_socket": str(root / "wake.sock"),
                "caller_uid": self.uid, "enable_file": str(wake_switch),
                "stamp_file": str(root / "wake.stamp"), "member_file": str(member),
                "operator_wakes_per_hour": 120,
            }))
            wake_cfg.chmod(0o600)
            pane = WakePane(pid, tag, transcript)
            gate = wake_owner.WakeConfig.read(wake_cfg).gate()
            self.addCleanup(gate.end_watch)
            gate.call = pane.call
            stamps = []

            def take_stamp():
                stamps.append("taken")
                return Taken(True, line="1797724800.0 a")

            with patch.object(wake_owner, "audit"):
                for name, _, screen in MENUS:
                    with self.subTest(name):
                        pane.rows, pane.cursor = screen
                        self.assertFalse(gate.idle_now())
                        idle_reply = wake_paste.paste(gate, take_stamp, lambda line: None)
                        # `turn_open` would offer the room a second request, into the running turn.
                        self.assertEqual((idle_reply.result, idle_reply.reason, gate.turn_open),
                                         ("refused", "busy", False))
                        turn_reply = wake_paste.paste_turn(gate, take_stamp, lambda line: None)
                        self.assertEqual((turn_reply.result, turn_reply.reason), ("refused", "busy"))
                        self.assertEqual((pane.pasted, pane.entered, stamps), ([], [], []))

                # Once the menu closes and the composer is idle, the room wake succeeds.
                pane.rows = pane.cursor = None
                self.assertTrue(gate.idle_now())
                ok = wake_paste.paste(gate, take_stamp, lambda line: None)
                self.assertEqual(ok.result, "accepted")
                self.assertEqual(len(pane.entered), 1)
                self.assertEqual(len(stamps), 1)


if __name__ == "__main__":
    unittest.main()
