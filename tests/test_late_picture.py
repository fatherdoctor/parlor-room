"""A picture that Claude Code draws in the input box after the send gave up. The terminal and the clock are stand-ins."""

import contextlib
import os
import unittest
from unittest.mock import patch

import test_claude_terminal as terminal
from picture_delivery_rig import DeliveryRig, batch
from test_picture_delivery import Box
from test_picture_delivery_third import SleepClock
from parlor_room.terminal_gate import DeliveryUnconfirmed


class LatePicture(Box):
    """A box that draws the sign of a picture `delay` seconds after its paste, and never with None."""

    def __init__(self, gate, clock, delay):
        super().__init__(gate, mode="never")
        self.clock, self.delay = clock, delay
        self.sign_at = None

    def call(self, command, *args, **kwargs):
        paths = len(self.paths)
        result = super().call(command, *args, **kwargs)
        if len(self.paths) > paths:
            self.sent.pop()
            if self.delay is not None:
                self.sign_at = self.clock.monotonic() + self.delay
        if command == "if-shell" and result == b"cleared":
            self.sent = []
        if command == "if-shell" and result == b"sent" and self.entered[-1] == "Moss":
            self.record("Moss")
        return result

    def values(self):
        if self.sign_at is not None and self.clock.monotonic() >= self.sign_at:
            self.sign_at = None
            self.draft += f"[Image #{self.counted}]"
            self.sent.append(self.paths[-1])
        return super().values()


@unittest.skipUnless(os.getuid(), "unprivileged gate")
class LatePictureTests(DeliveryRig):
    @contextlib.contextmanager
    def late(self, delay, counted=0, draft=""):
        """A gate, its box and its clock. The session has already counted `counted` pictures."""
        fixture = terminal.ClaudeGateTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        gate, clock = fixture.gate, SleepClock()
        gate.transcript = self.transcript
        box = LatePicture(gate, clock, delay)
        box.counted, box.draft = counted, draft
        gate.call = box.call
        with (patch("parlor_room.claude_terminal_parts.time", clock), patch("parlor_room.claude_terminal.time", clock),
              patch("parlor_room.terminal_gate.time", clock)):
            yield gate, box, clock

    def send_text(self, gate):
        info = gate.transcript.stat()
        return gate.send({"type": "send", "text": "Moss", "owner_generation": gate.generation,
                          "transcript": f"{info.st_dev}:{info.st_ino}"}, gate.caller_uid)

    def test_a_late_picture_is_not_in_the_next_message(self):
        folded = "[Pasted text #47]"
        # The seconds until the sign, the draft before the send, the next send, what the box holds then when it is not
        # the sign alone, the answer of the first send, every message that went out, and the box at the end.
        for delay, initial, next_send, other, state, reason, entered, end in (
                (1, "", None, "", "delivered", "", ["[Image #48]"], ""),
                (6, "", None, "", "unsent", "", [], ""),
                (6, folded, None, "", "unsent", "", [], folded),
                (9, "", "text", "", "unsent", "attached", ["Moss"], ""),
                (9, folded, "picture", "", "unsent", "attached", ["[Image #49]"], folded),
                (9, "", "text", "[Image #48]x", "unsent", "attached", [], "[Image #48]x"),
                (9, "", "picture", "[Image #48][Image #49]", "unsent", "attached", [], "[Image #48][Image #49]"),
                (9, folded, "picture", "[Image #46]", "unsent", "attached", [], "[Image #46]")):
            with self.subTest(delay=delay, initial=initial, next_send=next_send, other=other), \
                    self.late(delay, 47, initial) as (gate, box, clock):
                answer = self.send(gate, batch(), "")
                self.assertEqual((answer["state"], answer.get("reason", "")), (state, reason))
                if next_send:
                    self.assertEqual((box.draft, box.aside, box.entered), ("", initial, []))
                    clock.sleep(1.1)
                    box.values()
                    self.assertEqual(box.draft, "[Image #48]")
                    box.draft, box.delay = other or box.draft, 0
                    before = list(box.keys)
                    if next_send == "picture":
                        arrived = self.send(gate, batch(), "")["state"] == "delivered"
                    else:
                        arrived = self.send_text(gate)
                    self.assertEqual(arrived, not other)
                    if other:
                        self.assertEqual(box.keys, before)
                self.assertEqual((box.entered, box.draft, box.off), (entered, end, False))

    def test_the_next_send_starts_before_the_sign_appears(self):
        for next_send in ("text", "picture"):
            with self.subTest(next_send=next_send), self.late(9) as (gate, box, clock):
                self.assertEqual(self.send(gate, batch(), "").get("reason"), "attached")
                self.assertLess(clock.monotonic(), box.sign_at)
                box.delay = 0
                if next_send == "text":
                    self.assertTrue(self.send_text(gate))
                    self.assertEqual((box.keys, box.entered), (["path", "clear", "text", "enter"], ["Moss"]))
                else:
                    self.assertEqual(self.send(gate, batch(), "")["state"], "delivered")
                    self.assertEqual((box.keys, box.entered), (["path", "clear", "path", "enter"], ["[Image #2]"]))
                self.assertEqual(box.draft, "")

    def test_a_late_picture_after_another_one(self):
        for name, delay, keys, reason in (
                ("between two looks of the clear", 1.55, "path path clear", ""),
                ("after the clear", 6, "path path clear clear", ""),
                ("never", None, "path path clear", "attached")):
            with self.subTest(name), self.late(0) as (gate, box, clock):
                def call(command, *args, **kwargs):
                    if box.paths:
                        box.delay = delay
                    return box.call(command, *args, **kwargs)

                gate.call = call
                answer = self.send(gate, batch(2), "")
                self.assertEqual((answer["state"], answer.get("reason", ""), box.keys, box.draft),
                                 ("unsent", reason, keys.split(), ""))
                delay = 0
                self.assertEqual(self.send(gate, batch(), "")["state"], "delivered")
                self.assertEqual(box.entered, ["[Image #3]"])

    def test_a_picture_that_never_comes(self):
        """The draft of the person stays aside, where no late sign can land in it, and comes back after the next message.
        A picture that somebody puts into the box much later is not the one of that send, and it stays."""
        with self.late(None, draft="Kite") as (gate, box, clock):
            answer = self.send(gate, batch(), "")
            self.assertEqual((answer, box.keys, box.draft, box.aside),
                             ({"state": "unsent", "reason": "attached", "aside": True}, ["save", "path"], "", "Kite"))
            clock.sleep(11)
            box.delay = 0
            self.assertEqual(self.send(gate, batch(), "")["state"], "delivered")
            self.assertEqual((box.entered, box.draft, box.aside), (["[Image #2]"], "Kite", ""))
            box.draft, before = "[Image #3]", list(box.keys)
            self.assertEqual(self.send(gate, batch(), "")["state"], "unsent")
            self.assertEqual((box.draft, box.keys), ("[Image #3]", before))

    def test_a_text_without_a_reply_of_the_terminal_is_unconfirmed(self):
        with self.late(9) as (gate, box, clock):
            def call(command, *args, **kwargs):
                result = box.call(command, *args, **kwargs)
                if result == b"pasted" and box.text == "Moss":
                    raise TimeoutError
                return result

            gate.call = call
            self.assertEqual(self.send(gate, batch(), "").get("reason"), "attached")
            clock.sleep(1.1)
            with self.assertRaises(DeliveryUnconfirmed):
                self.send_text(gate)
            self.assertEqual((box.draft, box.keys), ("Moss", ["path", "clear", "text"]))


if __name__ == "__main__":
    unittest.main()
