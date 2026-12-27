"""What the two picture delivery test files share: the picture builders, the stand-in terminals and the case that
sets up a store, a transcript, a server and a Claude gate. This module is not a test file, so discovery skips it."""

import contextlib
import io
import json
import os
import secrets
import struct
import subprocess
import tempfile
import threading
import time
import unittest
import zlib
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import test_claude_terminal as terminal
from test_room_images import chunk
from parlor_room import pictures
from parlor_room.local_socket import unix_server
from parlor_room.sessions import Session
from parlor_room.terminal_readiness import cells


def value():
    return secrets.token_hex(16)


def end_child(child):
    """End a child started by a test: close its input, so it sees the end and ends; wait for it; and kill it
    if the machine was so slow that it still runs, so no child is left holding the run."""
    if child.stdin is not None:
        with contextlib.suppress(ValueError, OSError):
            child.stdin.close()
    try:
        child.wait(3)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            child.kill()
        child.wait(3)


def picture(shade):
    """A picture of 2 by 2 pixels in one gray."""
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes((0, shade, shade)) * 2)) + chunk(b"IEND"))


PNG = picture(0)


def batch(count=1):
    return [({"id": value(), "type": "image/png", "size": len(PNG)}, PNG) for _ in range(count)]


def shades(*numbers):
    return [({"id": value(), "type": "image/png", "size": len(data)}, data) for data in map(picture, numbers)]


def prompt(paths, text, queued=False):
    value_id = value()
    stamp = datetime.now(timezone.utc).isoformat()
    body = " ".join(f"[Image #{i + 1}]" for i in range(len(paths))) + " " + text
    if queued:
        return [{"type": "attachment", "timestamp": stamp, "uuid": value_id,
                 "attachment": {"type": "queued_command", "prompt": body, "inlinedImagePaths": paths}}]
    blocks = [{"type": "image"} for _ in paths] + [{"type": "text", "text": body}]
    return [{"type": "user", "uuid": value_id, "timestamp": stamp, "promptId": value_id,
             "message": {"role": "user", "content": blocks}},
            {"type": "user", "isMeta": True, "promptId": value_id,
             "message": {"role": "user", "content": "\n".join(f"[Image: source: {path}]" for path in paths)}}]


class Box(terminal.FakeTerminal):
    def __init__(self, gate, mode="", draft=""):
        super().__init__(gate.pane_pid, gate.probe_tag, gate.transcript)
        self.mode, self.draft = mode, draft
        self.gate = gate
        self.title = ""  # The session name appears in the top divider.
        self.aside = "Kite" if mode == "aside" else ""
        self.off = False
        self.paths = []
        self.text = ""
        self.wait = None
        self.clear_at = None

    def values(self):
        if self.wait and time.monotonic() >= self.wait:
            self.wait = None
            self.draft += f"[Image #{len(self.paths)}]"
        if self.clear_at and time.monotonic() >= self.clear_at:
            self.clear_at = None
            head, _, tail = self.draft.rpartition("\n")
            self.draft = head + ("\n" if head and tail else "")
        rows = self.draft.split("\n")
        return dict(super().values(), pane_input_off=int(self.off), cursor_x=2 + len(rows[-1]), cursor_y=len(rows))

    def screen(self):
        rows = ("> " + self.draft.replace("\n", "\n  ")).split("\n")
        top = f"───── {self.title} ─" if self.title else "----"
        bottom = "─" * cells(top) if self.title else "----"
        return [top, *(row.rstrip() if self.draft else row for row in rows), bottom,
                "Prompt stashed" if self.aside else "Ready"]

    def call(self, command, *args, **kwargs):
        if command == "select-pane":
            self.off = False
            return b""
        if command != "if-shell":
            return super().call(command, *args, **kwargs)
        action = args[4]
        if not self.condition_holds(args[3]):
            return b"stale"
        if "select-pane -d" in action:
            if self.mode == "cancel":
                self.mode = ""
                return b"stale"
            self.off = True
            if self.mode == "edit":
                self.draft += "Kite"
            return b"frozen"
        if "select-pane -e" in action:
            self.off = False
        if "paste-buffer" in action:
            data = self.buffer.decode()
            if data.endswith(".png"):
                self.keys.append("path")
                self.paths.append(data)
                if self.mode == "delay":
                    self.wait = time.monotonic() + 0.3
                elif self.mode == "gap":
                    self.draft += (" " if len(self.paths) > 1 else "") + f"[Image #{len(self.paths)}]"
                elif self.mode != "never":
                    self.draft += {"double": "[Image #1][Image #2]", "wrong": "[Image #3]"}.get(
                        self.mode, f"[Image #{len(self.paths)}]")
            else:
                self.keys.append("text")
                self.text = data
                if self.mode == "folded":
                    breaks = data.count("\n")
                    lines = f" +{breaks} line{'s' if breaks > 1 else ''}" if breaks else ""
                    self.draft += f" [Pasted text #{len(self.paths) + 1}{lines}]"
                    self.text = f'\n\n<pasted_content id="fa08">\n{data}\n</pasted_content id="fa08">\n'
                elif self.mode in ("white space", "rows", "cannot clear"):
                    self.draft += data.replace(" ", "  ")
                else:
                    self.draft += (" " if self.mode == "gap" else "") + data
                    if self.mode == "foreign":
                        self.draft += " Kite"
            if self.mode == "ended":
                self.program = "sh"
            if self.mode == "off":
                self.gate.enable_path.unlink()
            return b"pasted"
        if " C-s " in action:
            self.keys.append("save")
            if self.mode != "stuck":
                self.aside, self.draft = self.draft, self.aside
            return b"swapped"
        if " C-u " in action:
            self.keys.append("clear")
            if self.mode == "rows":
                self.clear_at = time.monotonic() + 0.05
            elif self.mode != "cannot clear":
                self.draft = ""
            return b"cleared"
        if " Enter " in action:
            self.keys.append("enter")
            self.entered.append(self.draft)
            self.draft, self.aside = self.aside, ""
            if self.mode == "lost":
                raise TimeoutError
            if self.mode in ("ended after", "off after"):
                if self.mode == "off after":
                    self.gate.enable_path.unlink()
                else:
                    self.gate.owner_ticks += 1
            else:
                with self.transcript.open("a") as out:
                    body = self.text.strip() if self.mode == "gap" else self.text
                    for row in prompt(self.paths, body):
                        print(json.dumps(row), file=out)
            return b"sent"
        raise AssertionError(command)


class RedrawingBox(Box):
    def __init__(self, gate, draft, looks, timeout, dialog):
        super().__init__(gate, draft=draft)
        self.old_cursor_reads = looks * 2
        self.dialog_on_paste = dialog
        self.redraw_duration = 0.25 if timeout else 0
        self.redraw_until = 0

    def call(self, command, *args, **kwargs):
        result = super().call(command, *args, **kwargs)
        if command == "if-shell" and "paste-buffer" in args[4]:
            self.redraw_until = time.monotonic() + self.redraw_duration
        return result

    def values(self):
        values = super().values()
        if self.paths and (self.old_cursor_reads or time.monotonic() < self.redraw_until):
            values["cursor_x"] = 2
        return values

    def marker(self):
        marker = super().marker()
        if self.paths and self.old_cursor_reads:
            self.old_cursor_reads -= 1
        return marker

    def screen(self):
        rows = super().screen()
        if self.paths and self.old_cursor_reads and self.dialog_on_paste:
            rows[-1] = "Do you want to proceed?"
        return rows


class LateCursor(Box):
    """After each new text the first `reads` of the cursor give the old place. An odd number ends inside a look.
    With `other` the cursor stands on another prompt for that time."""

    def __init__(self, gate, draft, reads, other):
        super().__init__(gate, draft=draft)
        self.reads, self.other = reads, other
        self.left, self.seen, self.place = 0, draft, None

    def values(self):
        values = super().values()
        if self.draft != self.seen:
            self.seen, self.left = self.draft, self.reads
        if self.left:
            self.left -= 1
            x, y = (0, len(super().screen()) - 1) if self.other else self.place
            return dict(values, cursor_x=x, cursor_y=y)
        self.place = values["cursor_x"], values["cursor_y"]
        return values

    def screen(self):
        rows = super().screen()
        if self.left and self.other:
            rows[-1] = "❯ 1. Kite"
        return rows


class MediaBox(terminal.FakeTerminal):
    """Antigravity CLI: the number of attached pictures stands over the box, and each picture is copied under a new name."""

    def __init__(self, gate, mode="", draft="", count=0):
        super().__init__(gate.pane_pid, gate.probe_tag, gate.transcript)
        self.program = "agy"
        self.mode, self.draft, self.count = mode, draft, count
        self.off = False
        self.cancel = mode in ("cleared", "stays")  # the first try of Enter finds a changed pane
        self.paths = []
        self.uploads = gate.transcript.parents[2] / ".user_uploaded"
        self.change = lambda folder, names: names

    def above(self):
        return ["Scout ready", *(["  1 image(s) (Kite.png)"] if self.mode == "old" else []),
                *([f"  {self.count} media attached (Kite.png)"] if self.count else [])]

    def values(self):
        rows = self.draft.split("\n")
        return dict(super().values(), pane_input_off=int(self.off), cursor_x=2 + len(rows[-1]),
                    cursor_y=len(self.above()) + len(rows))

    def screen(self):
        shown = self.draft.replace("\n", "\n  ") or "\x1b[90mAsk anything\x1b[0m"
        return [*self.above(), "────", *("> " + shown).split("\n"), "────",
                "esc to cancel" if self.mode == "turn" else "? for shortcuts"]

    def write_record(self, paths, text):
        names = [value() + ".png" for _ in paths]
        for path, name in zip(paths, names):
            (self.uploads / name).write_bytes(Path(path).read_bytes())
        media = [{"mime_type": "image/png", **({"uri": f"file:///elsewhere/{name}"} if name else {})}
                 for name in self.change(self.uploads, names)]
        row = {"step_index": len(self.transcript.read_text().splitlines()) + 1, "source": "USER_EXPLICIT",
               "type": "USER_INPUT", "created_at": datetime.now(timezone.utc).isoformat(), "media": media,
               "content": f"<USER_REQUEST>\n{text}\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nKite\n</ADDITIONAL_METADATA>"}
        with self.transcript.open("a") as out:
            print(json.dumps(row), file=out)

    def call(self, command, *args, **kwargs):
        if command == "select-pane":
            self.off = False
            return b""
        if command != "if-shell":
            return super().call(command, *args, **kwargs)
        action = args[4]
        if not self.condition_holds(args[3]):
            return b"stale"
        if "select-pane -d" in action:
            if self.cancel:
                self.cancel = False
                return b"stale"
            self.off = True
            return b"frozen"
        if "select-pane -e" in action:
            self.off = False
        if "paste-buffer" in action:
            data = self.buffer.decode()
            if data.endswith(".png"):
                self.keys.append("path")
                self.paths.append(data)
                self.count += {"never": 0, "double": 2}.get(self.mode, 1)
            else:
                self.keys.append("text")
                self.draft += data
            return b"pasted"
        if " C-u " in action:
            self.keys.append("clear")
            self.draft = ""
            if self.mode != "stays":
                self.count = 0
            return b"cleared"
        if " Enter " in action:
            self.keys.append("enter")
            self.entered.append((self.count, self.draft))
            sent = self.paths, self.draft
            self.paths, self.draft, self.count = [], "", 0
            if self.mode == "lost":
                raise TimeoutError
            if self.mode != "silent":
                self.write_record(*sent)
            return b"sent"
        raise AssertionError(action)


# A stand-in for Antigravity CLI in a real tmux: a path alone in its paste becomes an attached picture. It writes down
# each key that is no paste.
MEDIA_AGENT = r'''import os, sys, tty
START, END = b"\x1b[200~", b"\x1b[201~"
count, box, held = 0, "", b""
def draw():
    rows = ["Agent ready"] + ([str(count) + " media attached"] if count else [])
    rows += ["────", "> " + box, "────", "? for shortcuts"]
    place = "\x1b[%d;%dH" % (len(rows) - 2, 3 + len(box))
    os.write(1, ("\x1b[2J\x1b[H" + "\r\n".join(rows) + place).encode("utf-8"))
tty.setraw(0)
os.write(1, b"\x1b[?2004h")
draw()
while True:
    data = os.read(0, 1)
    if not data:
        break
    held += data
    if START.startswith(held) and held != START or held.startswith(START) and not held.endswith(END):
        continue
    if held.startswith(START):
        text = held[len(START):-len(END)].decode()
        if text.endswith(".png"):
            count += 1
        else:
            box += text
    else:
        with open(sys.argv[1] + ".keys", "ab") as out:
            out.write(held)
        if held in (b"\r", b"\x15"):
            count, box = 0, ""
        else:
            box += held.decode("latin-1")
    held = b""
    draw()
'''


class DeliveryRig(unittest.TestCase):
    """The setup both picture delivery test files need: a store, a transcript, a server and a Claude gate."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.owner = self.root / "owner"
        self.enterContext(patch.dict(os.environ, {pictures.FOLDER_VARIABLE: str(self.owner)}))
        self.store = pictures.Pictures(self.root)
        self.transcript = self.root / "view"
        self.transcript.touch()
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))

    def serve(self, path, handler, **fields):
        server = self.enterContext(unix_server(path, handler))
        vars(server).update(fields)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        return server

    def claude(self, endpoint=None, name="rivet"):
        return Session({"id": name, "label": "Rivet", "provider": "claude", "transcript": str(self.transcript),
                        "send": bool(endpoint), "input_uid": os.geteuid(), "input_socket": str(endpoint)}, self.store)

    def gate(self, mode="", draft=""):
        fixture = terminal.ClaudeGateTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        gate = fixture.gate
        gate.transcript = self.transcript
        box = Box(gate, mode, draft)
        gate.call = box.call
        return gate, box

    def send(self, gate, records, text="Moss", submission=None):
        info = gate.transcript.stat()
        request = {"text": text, "submission": submission or value(), "owner_generation": gate.generation,
                   "transcript": f"{info.st_dev}:{info.st_ino}"}
        return gate.send_pictures(request, gate.caller_uid, records)
