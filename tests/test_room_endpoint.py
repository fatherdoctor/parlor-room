"""One request to an owner's endpoint, over real local sockets in a temporary folder.

The endpoint of each test is a small thread that notes every byte of every connection. All IDs are invented, and
no test reaches a socket outside its own folder.
"""

import json
import os
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room.room import endpoint
from parlor_room.room.endpoint import Answer

REQUEST = "a1" * 16
WAKE = "b2" * 16
OTHER = "c3" * 16
OWNER = os.geteuid()

NOT_REACHED = Answer("refused", "unavailable", None, False)
NO_ANSWER = Answer("no_answer", None, None, True)


class FakeEndpoint:
    """Listens on `path`. After one full line it sends the chunks that `reply` gives, then reads to the end."""

    def __init__(self, path, reply, hang_up=False):
        self.reply, self.hang_up = reply, hang_up
        self.received = []  # all bytes of each connection, in order
        self.stopping = threading.Event()
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.listener.bind(path)
        self.listener.listen(4)
        self.listener.settimeout(0.05)
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        while True:
            try:
                connection, _ = self.listener.accept()
            except TimeoutError:
                # Only an accept that found nobody ends the thread, so a late second connection is still noted.
                if self.stopping.is_set():
                    return
                continue
            with connection:
                self.serve(connection)

    def serve(self, connection):
        connection.settimeout(5)
        data = bytearray()
        try:
            while not data.endswith(b"\n"):
                chunk = connection.recv(4096)
                if not chunk:
                    return
                data += chunk
            for chunk in self.reply:
                connection.sendall(chunk)
            while not self.hang_up and (chunk := connection.recv(4096)):
                data += chunk
        except OSError:
            pass  # The room closed the connection first.
        finally:
            self.received.append(bytes(data))

    def stop(self):
        """End the thread and return what each connection sent."""
        self.stopping.set()
        self.thread.join(10)
        self.listener.close()
        return self.received


def line(**answer):
    return json.dumps(answer).encode() + b"\n"


class EndpointCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = str(Path(folder.name) / "wake.sock")

    def wait(self, seconds):
        short = patch.object(endpoint, "WAIT_SECONDS", seconds)
        short.start()
        self.addCleanup(short.stop)

    def ask(self, *reply, word="wake", owner_uid=OWNER, hang_up=False):
        """Ask a new endpoint once; return the answer and the bytes of each connection."""
        return self.ask_with(reply, word, owner_uid, hang_up)

    def ask_with(self, reply, word="wake", owner_uid=OWNER, hang_up=False):
        Path(self.path).unlink(missing_ok=True)
        fake = FakeEndpoint(self.path, reply, hang_up)
        try:
            fields = {"cause": "auto"} if word == "wake" else {"wake_id": WAKE}
            answer = endpoint.ask(self.path, owner_uid, word, REQUEST, **fields)
        finally:
            received = fake.stop()
        return answer, received


class RequestTests(EndpointCase):
    def test_a_wake_is_one_line_with_its_three_keys(self):
        for cause in ("operator", "auto"):
            with self.subTest(cause=cause):
                Path(self.path).unlink(missing_ok=True)
                fake = FakeEndpoint(self.path, [line(id=REQUEST, accepted=True)])
                try:
                    answer = endpoint.ask(Path(self.path), OWNER, "wake", REQUEST, cause)
                finally:
                    received = fake.stop()
                self.assertEqual(answer, Answer("accepted", None, None, True))
                self.assertEqual(len(received), 1)
                self.assertEqual(received[0].count(b"\n"), 1)
                self.assertTrue(received[0].endswith(b"\n"))
                self.assertEqual(json.loads(received[0]), {"type": "wake", "id": REQUEST, "cause": cause})

    def test_a_stop_is_one_line_that_names_its_wake(self):
        answer, received = self.ask(line(id=REQUEST, accepted=True), word="stop")
        self.assertEqual(answer, Answer("accepted", None, None, True))
        self.assertEqual([json.loads(data) for data in received], [{"type": "stop", "id": REQUEST, "wake": WAKE}])

    def test_a_request_of_another_form_raises_and_opens_no_socket(self):
        bad = {
            "a wake without a cause": ("wake", REQUEST),
            "a wake with an unknown cause": ("wake", REQUEST, "invented"),
            "a wake with a cause that is no text": ("wake", REQUEST, ["auto"]),
            "a wake that names a wake": ("wake", REQUEST, "auto", WAKE),
            "a stop without a wake": ("stop", REQUEST),
            "a stop with a bad wake": ("stop", REQUEST, None, "b2"),
            "a stop with a cause": ("stop", REQUEST, "auto", WAKE),
            "an unknown word": ("send", REQUEST, "auto"),
            "no word": (None, REQUEST, "auto"),
            "a short ID": ("wake", "a1", "auto"),
            "an upper-case ID": ("wake", REQUEST.upper(), "auto"),
            "an ID with a line break": ("wake", REQUEST + "\n", "auto"),
            "an ID that is no text": ("wake", 7, "auto"),
        }
        with patch.object(endpoint.socket, "socket") as opened:
            for name, args in bad.items():
                with self.subTest(name), self.assertRaises(ValueError):
                    endpoint.ask(self.path, OWNER, *args)
        opened.assert_not_called()

    def test_the_module_keeps_the_times_of_the_design(self):
        self.assertEqual((endpoint.CONNECT_SECONDS, endpoint.WAIT_SECONDS), (1, 4))
        self.assertIs(endpoint.MONOTONIC, time.monotonic)


class NotWrittenTests(EndpointCase):
    """A clean "no": not one byte of the request left."""

    def test_a_wrong_peer_gets_no_byte(self):
        for owner_uid in (OWNER + 1, None):
            with self.subTest(owner_uid=owner_uid):
                answer, received = self.ask(line(id=REQUEST, accepted=True), owner_uid=owner_uid)
                self.assertEqual(answer, NOT_REACHED)
                self.assertEqual(received, [b""])

    def test_a_peer_that_cannot_be_read_gets_no_byte(self):
        with patch.object(endpoint, "peer_uid", side_effect=OSError("invented")):
            answer, received = self.ask(line(id=REQUEST, accepted=True))
        self.assertEqual((answer, received), (NOT_REACHED, [b""]))

    def test_a_missing_socket(self):
        self.assertEqual(endpoint.ask(self.path, OWNER, "wake", REQUEST, "auto"), NOT_REACHED)

    def test_a_refused_connection(self):
        # The file of an endpoint that ended: it is there, and nobody listens.
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as ended:
            ended.bind(self.path)
        self.assertTrue(Path(self.path).exists())
        self.assertEqual(endpoint.ask(self.path, OWNER, "stop", REQUEST, wake_id=WAKE), NOT_REACHED)

    def test_an_endpoint_that_takes_no_more_connections(self):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as full:
            full.bind(self.path)
            full.listen(0)
            for _ in range(16):
                waiting = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self.addCleanup(waiting.close)
                waiting.setblocking(False)
                try:
                    waiting.connect(self.path)
                except BlockingIOError:
                    break
            else:
                self.fail("the queue of the listener never filled")
            started = time.monotonic()
            self.assertEqual(endpoint.ask(self.path, OWNER, "wake", REQUEST, "auto"), NOT_REACHED)
            self.assertLess(time.monotonic() - started, 3)

    def test_a_connection_that_breaks_before_the_first_byte(self):
        def broken(channel):
            channel.shutdown(socket.SHUT_WR)
            return OWNER

        with patch.object(endpoint, "peer_uid", broken):
            answer, received = self.ask(line(id=REQUEST, accepted=True))
        self.assertEqual((answer, received), (NOT_REACHED, [b""]))


class WrittenTests(EndpointCase):
    """The request left. Without a valid answer the outcome is not known, and nothing is sent again."""

    def assert_no_answer(self, answer, received):
        self.assertEqual(answer, NO_ANSWER)
        # One connection with one request: nothing was sent twice.
        self.assertEqual(len(received), 1)
        self.assertEqual(received[0].count(b"\n"), 1)

    def test_no_answer_in_time(self):
        self.wait(0.2)
        started = time.monotonic()
        self.assert_no_answer(*self.ask())
        self.assertGreaterEqual(time.monotonic() - started, 0.2)

    def test_the_wait_covers_the_whole_answer_and_not_each_part(self):
        self.wait(0.3)

        def slowly():
            for _ in range(100):
                time.sleep(0.05)
                yield b" "

        started = time.monotonic()
        self.assert_no_answer(*self.ask_with(slowly()))
        self.assertLess(time.monotonic() - started, 3)

    def test_an_endpoint_that_hangs_up(self):
        self.assert_no_answer(*self.ask(hang_up=True))

    def test_a_part_of_the_line_counts_as_written(self):
        class Halting(socket.socket):
            parts = 0

            def send(self, data, *flags):
                Halting.parts += 1
                if Halting.parts > 1:
                    raise TimeoutError("invented")
                return super().send(data[:5], *flags)

        with patch.object(endpoint.socket, "socket", Halting):
            answer, received = self.ask()
        self.assertEqual(answer, NO_ANSWER)
        self.assertEqual([len(data) for data in received], [5])

    def test_an_answer_that_is_not_for_this_request_or_not_clear(self):
        good = line(id=REQUEST, accepted=True)
        bad = {
            "another ID": line(id=OTHER, accepted=True),
            "a refusal with another ID": line(id=OTHER, accepted=False, reason="busy"),
            "no ID": line(accepted=True),
            "an unknown word": line(id=REQUEST, accepted=False, reason="invented"),
            "a word that is no text": line(id=REQUEST, accepted=False, reason=["busy"]),
            "a refusal without a word": line(id=REQUEST, accepted=False),
            "the word of a stop": line(id=REQUEST, accepted=False, reason="idle"),
            "accepted as a number": line(id=REQUEST, accepted=1),
            "refused as a number": line(id=REQUEST, accepted=0, reason="busy"),
            "no accepted key": line(id=REQUEST, reason="busy"),
            "a list": b"[]\n",
            "no JSON": b"accepted\n",
            "bytes that are no text": b"\xff\xfe\xff\n",
            "deep brackets": b"[" * 1000 + b"\n",
            "an empty line": b"\n" + good,
            "a cut line": good[:-1],
            "a line that is too long": b" " * endpoint.MAX_ANSWER + good,
        }
        for name, reply in bad.items():
            with self.subTest(name):
                self.assert_no_answer(*self.ask(reply, hang_up=True))


class AnswerTests(EndpointCase):
    def test_each_refusal_word_of_a_wake(self):
        for reason in ("off", "busy", "unknown", "unavailable", "unconfirmed"):
            with self.subTest(reason=reason):
                answer, received = self.ask(line(id=REQUEST, accepted=False, reason=reason))
                self.assertEqual(answer, Answer("refused", reason, None, True))
                self.assertEqual(len(received), 1)

    def test_a_stop_of_a_wake_that_does_not_run(self):
        answer, received = self.ask(line(id=REQUEST, accepted=False, reason="idle"), word="stop")
        self.assertEqual(answer, Answer("refused", "idle", None, True))
        self.assertEqual(len(received), 1)

    def test_a_floor_gives_its_wait(self):
        for wait in (0, 7.5, 300, 3600):
            with self.subTest(wait=wait):
                answer, _ = self.ask(line(id=REQUEST, accepted=False, reason="floor", retry_after=wait))
                self.assertEqual(answer, Answer("refused", "floor", wait, True))

    def test_a_wait_that_is_not_usable_is_left_out(self):
        for wait in (None, True, "300", -1, 3601, 10 ** 400, float("nan"), float("inf")):
            with self.subTest(wait=wait):
                answer, _ = self.ask(line(id=REQUEST, accepted=False, reason="floor", retry_after=wait))
                self.assertEqual(answer, Answer("refused", "floor", None, True))

    def test_only_a_floor_has_a_wait(self):
        answer, _ = self.ask(line(id=REQUEST, accepted=False, reason="busy", retry_after=30))
        self.assertEqual(answer, Answer("refused", "busy", None, True))

    def test_only_a_plain_busy_with_the_key_true_offers_the_turn(self):
        offer = line(id=REQUEST, accepted=False, reason="busy", turn=True)
        answer, received = self.ask(offer)
        self.assertEqual(answer, endpoint.Offered("refused", "busy", None, True))
        # The first request is the one of before: an endpoint from before never sees a fourth key.
        self.assertEqual([json.loads(data) for data in received], [{"type": "wake", "id": REQUEST, "cause": "auto"}])
        plain = Answer("refused", "busy", None, True)
        for name, reply in (("an endpoint from before", line(id=REQUEST, accepted=False, reason="busy")),
                            ("the key false", line(id=REQUEST, accepted=False, reason="busy", turn=False)),
                            ("the key as a number", line(id=REQUEST, accepted=False, reason="busy", turn=1)),
                            ("the key as a word", line(id=REQUEST, accepted=False, reason="busy", turn="true"))):
            with self.subTest(name):
                answer, _ = self.ask(reply)
                self.assertEqual(answer, plain)
                self.assertNotIsInstance(answer, endpoint.Offered)
        for name, reply, word in (("another word", line(id=REQUEST, accepted=False, reason="unknown", turn=True),
                                   Answer("refused", "unknown", None, True)),
                                  ("an accepted wake", line(id=REQUEST, accepted=True, turn=True),
                                   Answer("accepted", None, None, True)),
                                  ("a stop", line(id=REQUEST, accepted=False, reason="busy", turn=True),
                                   Answer("refused", "busy", None, True))):
            with self.subTest(name):
                answer, _ = self.ask(reply, word="stop" if name == "a stop" else "wake")
                self.assertEqual(answer, word)

    def test_the_request_for_a_turn_has_the_key_and_its_answer_offers_nothing(self):
        Path(self.path).unlink(missing_ok=True)
        fake = FakeEndpoint(self.path, [line(id=REQUEST, accepted=False, reason="busy", turn=True)])
        try:
            answer = endpoint.ask(self.path, OWNER, "wake", REQUEST, "operator", turn=True)
        finally:
            received = fake.stop()
        self.assertEqual(answer, Answer("refused", "busy", None, True))
        self.assertEqual([json.loads(data) for data in received],
                         [{"type": "wake", "id": REQUEST, "cause": "operator", "turn": True}])
        bad = {"an agent's message": ("wake", REQUEST, "auto", None, True),
               "a stop": ("stop", REQUEST, None, WAKE, True),
               "a key that is no yes": ("wake", REQUEST, "operator", None, 1)}
        with patch.object(endpoint.socket, "socket") as opened:
            for name, args in bad.items():
                with self.subTest(name), self.assertRaises(ValueError):
                    endpoint.ask(self.path, OWNER, *args)
        opened.assert_not_called()

    def test_an_answer_in_parts(self):
        whole = line(id=REQUEST, accepted=True)

        def parts():
            for part in (whole[:9], whole[9:-1], whole[-1:]):
                time.sleep(0.02)
                yield part

        answer, received = self.ask_with(parts())
        self.assertEqual(answer, Answer("accepted", None, None, True))
        self.assertEqual(len(received), 1)


class LookTests(EndpointCase):
    """The question `status`: one line over one connection, and what the page may believe of its answer."""

    def test_each_answer_to_the_question(self):
        self.wait(0.3)
        good = {"id": REQUEST, "up": True, "available": True, "reason": None}
        away = {**good, "available": False, "reason": "none"}
        old = {"id": None, "accepted": False}
        cases = (("available", [line(**good)], OWNER, endpoint.Status(True, True, None)),
                 ("away", [line(**away)], OWNER, endpoint.Status(True, False, "none")),
                 ("an endpoint from before", [line(**old)], OWNER, endpoint.OLD),
                 ("no answer", [], OWNER, endpoint.DOWN),
                 ("another account", [line(**good)], OWNER + 1, endpoint.DOWN),
                 ("another ID", [line(**{**good, "id": OTHER})], OWNER, endpoint.DOWN),
                 ("available with a reason", [line(**{**good, "reason": "off"})], OWNER, endpoint.DOWN),
                 ("away without a reason", [line(**{**away, "reason": None})], OWNER, endpoint.DOWN),
                 ("a reason that is no word", [line(**{**away, "reason": "<b>off</b>"})], OWNER, endpoint.DOWN),
                 ("no JSON", [b"up\n"], OWNER, endpoint.DOWN))
        for name, reply, owner_uid, expected in cases:
            with self.subTest(name):
                Path(self.path).unlink(missing_ok=True)
                fake = FakeEndpoint(self.path, reply)
                try:
                    found = endpoint.look(self.path, owner_uid, REQUEST)
                finally:
                    received = fake.stop()
                self.assertEqual(found, expected)
                # One connection and one question; another account gets no byte.
                self.assertEqual(len(received), 1)
                if owner_uid == OWNER:
                    self.assertEqual(received[0].count(b"\n"), 1)
                    self.assertEqual(json.loads(received[0]), {"type": "status", "id": REQUEST})
                else:
                    self.assertEqual(received, [b""])

    def test_nobody_there_is_down_and_a_bad_id_opens_no_socket(self):
        self.assertEqual(endpoint.look(self.path, OWNER, REQUEST), endpoint.DOWN)
        with patch.object(endpoint.socket, "socket") as opened, self.assertRaises(ValueError):
            endpoint.look(self.path, OWNER, "a1")
        opened.assert_not_called()


if __name__ == "__main__":
    unittest.main()
