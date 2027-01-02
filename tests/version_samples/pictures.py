"""The picture samples of the action replay: one picture with a text, two with a text, and what each program refuses.

Two small PNGs of different grays go through parlor_room/pictures.py and the path of each program: the picture send of
the Claude gate and of the Gemini gate in front of the boxes of tests/test_picture_delivery.py and
tests/test_picture_delivery_more.py, and the Codex adapter over a scripted app-server. Nothing is delivered for a
paste alone: a row counts what the stand-in program recorded (the digests of the bytes, in order), the receipt that
Parlor Room gave, and the box afterwards.

Claude Code gets one ordinary text message: the words, and after a blank line each a reference for every picture, in
their order. Its stand-in reads the named files. No image is pasted.

Antigravity CLI takes a picture only with a text and only into an empty box. The row over its box can come as
"▸ 📎 1 media attached". The samples keep that prefix: while the reader of parlor_room/gemini_terminal_parts.py does
not read such a row, its cases are red.
"""

import contextlib
import hashlib
import json
import re
import time
from pathlib import Path

import test_picture_delivery as claude_box
import test_picture_delivery_more as media_box
from picture_delivery_rig import DeliveryRig, picture, value
from test_codex_adapter import ScriptedWebSocket
from parlor_room.gemini_terminal_parts import attached_pictures
from parlor_room.transcript_parts import claude_typed

from .terminals import INPUTS, codex

SHADES = (1, 2)
ATTACHED_PREFIX = "▸ 📎 "
TEXT = "Moss"
PLAIN_DRAFT = "Kite\nPebble"
IMAGE_DRAFT = "[Image #1]Kite"
# The line of a message to Claude Code that names one file, and what stands for it in a wanted message.
NAMED = re.compile(r'Attached file: @"([^"\n]+)" \(sent from the chat\)')
FILE = "(file)"
ONE = "one picture with a text"
TWO = "two pictures with a text, in order"
ALONE = "pictures alone"
PASTE = "a paste alone proves no delivery"
PREFIX_READ = f"the row {ATTACHED_PREFIX}1 media attached is read"
PREFIX_SENT = f"a picture under a {ATTACHED_PREFIX}row is delivered"
PREFIX_LEFT = f"a {ATTACHED_PREFIX}row that is left over refuses the next picture"


def digest(data):
    return hashlib.sha256(data).hexdigest()[:16]


DIGESTS = [digest(picture(shade)) for shade in SHADES]


def records(count):
    """The pictures of one message, as the server hands them to a gate. Each has its own gray."""
    return [({"id": value(), "type": "image/png", "size": len(data)}, data) for data in map(picture, SHADES[:count])]


@contextlib.contextmanager
def rig(kind=DeliveryRig):
    """The set-up of tests/picture_delivery_rig.py: a folder of the owner and a store, of this case alone."""
    case = kind()
    try:
        case.setUp()
        yield case
    finally:
        case.doCleanups()


def last_rows(path, start):
    return [json.loads(row) for row in path.read_text(encoding="utf-8").splitlines()[start:]]


# Claude Code: one ordinary text names the files, and the box of tests/test_picture_delivery.py records that text.

def claude_rows(rows, version):
    def sent(count, text, mode="", draft=""):
        with rig(claude_box.Delivery) as case:
            gate, box = case.gate(mode, draft)
            pasted, call = {}, gate.call

            def watched(command, *args, **kwargs):
                before = len(box.paths)
                answer = call(command, *args, **kwargs)
                if len(box.paths) > before:  # The bytes as they are at the moment of the paste.
                    pasted.update((path, digest(Path(path).read_bytes())) for path in NAMED.findall(box.text))
                return answer

            gate.call = watched
            answer = case.send(gate, records(count), text)
            # Two references are recorded between two marks for pasted text.
            said = [claude_typed(row["message"]["content"]).strip("\n") for row in last_rows(case.transcript, 0)]
            return (answer["state"], [NAMED.sub(FILE, body) for body in said],
                    [pasted.get(path) for body in said for path in NAMED.findall(body)], list(box.keys), box.draft)

    keys = ["text", "enter"]
    one = f"{TEXT}\n\n{FILE}"
    cases = {
        ONE: ((1, TEXT), ("delivered", [one], DIGESTS[:1], keys, "")),
        TWO: ((2, TEXT, "folded"), ("delivered", [f"{one}\n\n{FILE}"], DIGESTS, keys, "")),
        ALONE: ((1, ""), ("delivered", [FILE], DIGESTS[:1], keys, "")),
        "a text is sent over a plain draft, and the draft comes back": (
            (1, TEXT, "", PLAIN_DRAFT), ("delivered", [one], DIGESTS[:1], ["save", *keys], PLAIN_DRAFT)),
        "an unsafe swap is refused": ((1, TEXT, "stuck", PLAIN_DRAFT), ("unsent", [], [], ["save"], PLAIN_DRAFT)),
        "a draft with a picture in it is refused": ((1, TEXT, "", IMAGE_DRAFT), ("unsent", [], [], [], IMAGE_DRAFT)),
        PASTE: ((1, TEXT, "lost"), ("unsure", [], [], keys, "")),
    }
    for name, (given, wanted) in cases.items():
        rows.run(name, wanted, lambda: sent(*given))


# Antigravity CLI: the box of tests/test_picture_delivery_more.py copies each picture and names the copy in its record.

class PrefixedBox(media_box.MediaBox):
    """The same box with the row of the attached pictures as a release draws it, behind its two signs."""

    def above(self):
        return ["Scout ready", *([f"{ATTACHED_PREFIX}{self.count} media attached (Kite.png)"] if self.count else [])]


def agy_rows(rows, version):
    def sent(count, text, mode="", draft="", attached=0, box_kind=None):
        with rig(media_box.GeminiDelivery) as case:
            gate, box = case.gemini(mode, draft, attached)
            if box_kind is not None:
                box = box_kind(gate, mode, draft, attached)
                gate.call = box.call
            if mode == "silent":
                gate.picture_seconds = 1.5
            answer = case.send(gate, records(count), text)
            media = [part for row in last_rows(gate.transcript, 0) for part in row.get("media", [])]
            copies = [digest((box.uploads / part["uri"].rsplit("/", 1)[-1]).read_bytes()) for part in media]
            return (answer["state"], answer.get("reason"), copies, list(box.keys), box.draft, box.count)

    def read():
        with rig(media_box.GeminiDelivery) as case:
            gate, _ = case.gemini()
            box = PrefixedBox(gate, count=1)
            return attached_pictures(box.screen(), box.values()["cursor_y"])

    keys = ["path", "text", "enter"]
    cases = {
        ONE: ((1, TEXT), ("delivered", None, DIGESTS[:1], keys, "", 0)),
        TWO: ((2, TEXT), ("delivered", None, DIGESTS, ["path", *keys], "", 0)),
        "pictures without a text are refused": ((1, ""), ("unsent", "no_text", [], [], "", 0)),
        "a terminal draft stays and nothing is sent": (
            (1, TEXT, "", "Pebble"), ("unsent", "draft", [], [], "Pebble", 0)),
        "a terminal draft stays when there is no text either": (
            (1, "", "", "Pebble"), ("unsent", "no_text", [], [], "Pebble", 0)),
        PREFIX_LEFT: ((1, TEXT, "", "", 1, PrefixedBox), ("unsent", "attached", [], [], "", 1)),
        PREFIX_SENT: ((1, TEXT, "", "", 0, PrefixedBox), ("delivered", None, DIGESTS[:1], keys, "", 0)),
        PASTE: ((1, TEXT, "silent"), ("unsure", None, [], keys, "", 0)),
    }
    for name, (given, wanted) in cases.items():
        rows.run(name, wanted, lambda: sent(*given))
    rows.run(PREFIX_READ, 1, read)


# Codex: the app-server gets the paths, and the message of the person comes back as an item of the new turn.

class EchoWire(ScriptedWebSocket):
    """An app-server that records the input of a new turn as the message of the person. With `echo` off it only
    acknowledges the call."""

    echo = True

    def send(self, message):
        if self.echo and message.get("method") == "turn/start":
            item = {"type": "userMessage", "id": "Pebble", "startedAtMs": int(time.time() * 1000),
                    "content": message["params"]["input"]}
            self.outcomes["turn/start"] = {"turn": {"id": "Kite", "items": [item]}}
        super().send(message)


def codex_rows(rows, version):
    def sent(count, text, echo=True):
        wire = EchoWire(None)
        wire.status, wire.echo = "idle", echo
        with rig(), codex(wire, allow_send=True) as (adapter, _):
            generation = adapter.snapshot()["generation"]
            answer = adapter.send_pictures(text, generation, value(), records(count))
            parts = [part for row in wire.writes if row.get("method") in INPUTS for part in row["params"]["input"]]
            files = [digest(Path(part["path"]).read_bytes()) for part in parts if part["type"] == "localImage"]
            return answer["state"], files, [part["text"] for part in parts if part["type"] == "text"]

    cases = {
        ONE: ((1, TEXT), ("delivered", DIGESTS[:1], [TEXT])),
        TWO: ((2, TEXT), ("delivered", DIGESTS, [TEXT])),
        ALONE: ((1, ""), ("delivered", DIGESTS[:1], [])),
        "an acknowledgement alone proves no delivery": ((1, TEXT, False), ("unsure", DIGESTS[:1], [TEXT])),
    }
    for name, (given, wanted) in cases.items():
        rows.run(name, wanted, lambda: sent(*given))


PROGRAMS = {"claude": claude_rows, "agy": agy_rows, "codex": codex_rows}


def rows(found, version):
    PROGRAMS[found.provider](found, version)
