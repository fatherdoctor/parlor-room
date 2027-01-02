"""A click on a permission card right after a restart of the server, before its first snapshot.

The gate, its relay and the fake provider are those of `test_permission_relay`. All names and texts are invented.
"""

import contextlib
import os
import secrets
import socket
import threading
import unittest
from unittest.mock import patch

import test_permission_relay as relay_tests  # Its class is not imported, so its tests run once.

from parlor_room import permission_relay as relay_module
from parlor_room.local_socket import unix_server
from parlor_room.permission_cards import GEMINI_PERMISSION_CHOICES, PERMISSION_CHOICES
from parlor_room.snapshot import DecisionRefused
from parlor_room.transcript import TranscriptAdapter


# What becomes a permission card on the page, by provider: the context of the request and its choices.
CARD = {"claude": ({"Tool": "Bash", "Command": "touch notes-of-kite"}, PERMISSION_CHOICES),
        "gemini": ({"Tool": "agy Command", "Command": "echo hello_kite"}, GEMINI_PERMISSION_CHOICES)}


@unittest.skipUnless(hasattr(socket, "SO_PEERCRED") and os.geteuid(), "requires Linux and an unprivileged account")
class RestartTests(unittest.TestCase):
    setUp = relay_tests.RelayTests.setUp
    config = relay_tests.RelayTests.config
    gate_of = relay_tests.RelayTests.gate_of
    world = relay_tests.RelayTests.world
    attach = relay_tests.RelayTests.attach
    ask_gate = relay_tests.RelayTests.ask_gate
    reply = relay_tests.RelayTests.reply
    listed = relay_tests.RelayTests.listed
    terminal_first = relay_tests.RelayTests.terminal_first

    @contextlib.contextmanager
    def restarted(self, kind):
        """A world with one open request, the ID of that request, and the adapter of a server that has just started:
        it has shown no card and knows no generation. The gate does not listen yet."""
        with self.world(kind) as world, patch.object(relay_module, "ANSWER_SECONDS", relay_tests.WAIT):
            world.provider.reply = "applied"
            context, choices = CARD[kind]
            self.assertIsNone(world.provider.ask(context=context, choices=choices))
            entry, = self.listed(world)
            adapter = TranscriptAdapter(world.gate.transcript, str(world.gate.endpoint), provider=kind,
                                        input_uid=self.agent)
            yield world, entry["id"], adapter

    @contextlib.contextmanager
    def listening(self, world):
        with unix_server(world.gate.endpoint, world.handler) as server:
            server.gate = world.gate
            threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
            try:
                yield
            finally:
                server.shutdown()

    def click(self, adapter, identifier, choice="allow"):
        """One click of the page on a card: None when the answer was applied, else the word of the refusal or the
        name of the fault."""
        try:
            adapter.decide(identifier, choice)
        except DecisionRefused as refusal:
            return refusal.word
        except (RuntimeError, ValueError) as fault:
            return type(fault).__name__
        return None

    def test_the_gate_says_whether_the_request_is_still_open(self):
        # What happens before the click, the ID that it names (None: the one of the card), its choice, its word, how
        # many times the provider was asked, and the words of the lines that it left.
        cases = (
            ("the request is open", None, None, "allow", None, 1, ["allowed"]),
            ("the terminal answered first", self.terminal_first, None, "allow", "closed", 0, []),
            ("an ID that nobody gave", None, secrets.token_hex(16), "allow", "closed", 0, []),
            ("a choice that the card does not offer", None, None, "maybe", "ValueError", 0, []),
        )
        for kind in relay_tests.KINDS:
            for name, happens, other, choice, word, times, lines in cases:
                with self.subTest(name, provider=kind), self.restarted(kind) as (world, identifier, adapter), \
                        self.listening(world):
                    if happens is not None:
                        happens(world)
                    clicked = other or identifier
                    self.assertEqual(self.click(adapter, clicked, choice), word)
                    self.click(adapter, clicked, choice)  # The same click once more.
                    self.assertEqual(len(world.provider.resolves), times)
                    self.assertEqual([line["word"] for line, _ in adapter.answered.values()], lines)

    def test_a_gate_that_gives_no_list_does_not_close_the_request(self):
        for kind in relay_tests.KINDS:
            with self.subTest(provider=kind), self.restarted(kind) as (world, identifier, adapter):
                self.assertEqual(self.click(adapter, identifier), "RuntimeError")
                self.assertEqual(world.provider.resolves, [])
                with self.listening(world):
                    self.assertIsNone(self.click(adapter, identifier), "the next click still counts")
                self.assertEqual(len(world.provider.resolves), 1)


if __name__ == "__main__":
    unittest.main()
