"""The image of a message on its way to a member: the verb `image`, `cli.fetch_image` and `member image`.

`ServedTests` runs the real member socket over the real store, image store and deliveries. `FetchTests` and
`CleanUpTests` run the command against a fake room that can send a wrong answer. Every socket and file lies in a
temporary folder, and all members, tokens and pictures are invented.
"""

import contextlib
import hashlib
import io
import json
import os
import re
import socket
import socketserver
import stat
import struct
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from zlib import crc32

from parlor_room import audit
from parlor_room.main import main
from parlor_room.room import cli, images, members, pipeline, store
from parlor_room.room.pipeline import PostContext
from parlor_room.site_config import RoomConfig, RoomMember

if __package__:
    from .room_fakes import NOW, OPERATOR, FakeRoom
else:
    from room_fakes import NOW, OPERATOR, FakeRoom

NEEDS_PEER = unittest.skipUnless(hasattr(socket, "SO_PEERCRED"), "the member socket needs SO_PEERCRED")
# The invented accounts of the members and of the console.
MEMBER_UID, CONSOLE_UID = 4243, 4200
READERS = tuple(f"reader-{letter}" for letter in "abcde")
HOUR, DAY = 3600, 24 * 3600


def png(body=b"invented"):
    """A PNG of 4 by 3 pixels with invented picture data."""
    def chunk(name, data=b""):
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", crc32(name + data))

    return b"".join((b"\x89PNG\r\n\x1a\n", chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 3, 8, 0, 0, 0, 0)),
                     chunk(b"IDAT", body), chunk(b"IEND")))


# More than the buffers of a local socket hold, so a reader that stops keeps its transfer open.
LARGE = png(b"\x5a" * (3 * 1024 * 1024))


def sha(data):
    return hashlib.sha256(data).hexdigest()


def file_name(seq, data, extension="png"):
    return f"room-{seq}-{sha(data)[:16]}.{extension}"


def run(*argv):
    """Run the command line; return its exit code, standard output and standard error."""
    out, err, code = io.StringIO(), io.StringIO(), 0
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            main(["member", *map(str, argv)])
        except SystemExit as exc:
            code = exc.code
    return code or 0, out.getvalue(), err.getvalue()


@NEEDS_PEER
class ImageCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="room-image-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.socket_path = self.root / "desk.sock"
        self.home = self.root / "home"
        self.home.mkdir(mode=0o700)
        self.folder = self.root / "pictures"
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.home)}))
        os.environ.pop("PARLOR_ROOM_HOME", None)
        # The socket belongs to the account that runs the tests, whatever its UID is.
        self.enterContext(patch.object(cli, "peer_uid", lambda channel: CONSOLE_UID))

    @staticmethod
    def token(member_id):
        return sha(member_id.encode())

    def member_file(self, member_id, **fields):
        token = self.root / f"{member_id}.token"
        path = self.root / f"{member_id}.json"
        token.write_text(self.token(member_id), encoding="ascii")
        path.write_text(json.dumps({"id": member_id, "room": "desk", "kind": "local", "socket": str(self.socket_path),
                                    "console_uid": CONSOLE_UID, "token_file": str(token), **fields}),
                        encoding="utf-8")
        token.chmod(0o600)
        path.chmod(0o600)
        return path

    def member(self, member_id="reader-a", **fields):
        return cli.load_member(str(self.member_file(member_id, **fields)))

    def names(self, folder=None):
        """The entries of the image folder without the index."""
        folder = folder or self.folder
        return {path.name for path in folder.iterdir()} - {"room-images.json"} if folder.exists() else set()

    def wait_for(self, done, seconds=10):
        deadline = time.monotonic() + seconds
        while not done():
            if time.monotonic() > deadline:
                self.fail("the wait ended with nothing")
            time.sleep(0.005)


class ServedTests(ImageCase):
    """The real room, with five members that each have the message."""

    def setUp(self):
        super().setUp()
        room = RoomConfig("desk", "Desk", str(self.root / "rooms" / "desk.sqlite3"), str(self.socket_path), tuple(
            RoomMember(None, member_id, sha(self.token(member_id).encode()), "/nonexistent/runner.sock",
                       member_id=member_id, kind="runner", label=member_id, provider="codex", uid=MEMBER_UID)
            for member_id in READERS))
        self.gates = pipeline.real_gates()
        self.gates.wake = FakeRoom().wake
        for owner, name, value in ((pipeline, "real_gates", lambda: self.gates), (store, "CLOCK", lambda: NOW),
                                   (audit, "_STRICT_FIELDS", True), (members, "POLL_SECONDS", 0.01),
                                   (members, "peer_identity", lambda channel: (os.getpid(), MEMBER_UID))):
            self.enterContext(patch.object(owner, name, value))
        self.addCleanup(store.configure, ())
        store.configure((room,))
        # The audit records of the room go to standard error.
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        thread = threading.Thread(target=members.serve, args=("desk",), daemon=True)
        thread.start()
        self.wait_for(lambda: "desk" in members.Listener.serving)
        self.listener = members.Listener.serving["desk"]
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.listener.stop)

    def post(self, data=None, number=1):
        """One operator message, with an image when `data` is given: the image record and the `seq`."""
        record = {"image_id": None}
        if data is not None:
            image, clean = images.Upload.checked(data, "image/png")
            with store.transaction("desk") as tx:
                record = images.save(tx, "phone", f"{number:032x}", image, clean)
        stored = pipeline.operator_post(self.gates, PostContext(
            "desk", OPERATOR, f"{number:032x}", "Please look.", device_owner="phone", image=record["image_id"]))
        return record, stored.seq

    def stored_file(self, record):
        return self.root / "rooms" / "images" / "desk.sqlite3" / f"{record['image_id']}.png"

    def execute(self, sql, params=()):
        with store.transaction("desk") as tx:
            return [tuple(row) for row in tx.execute(sql, params)]

    def reads(self):
        return self.execute("SELECT image_id, member_id, fetched_at FROM image_reads ORDER BY member_id")

    def slow_reader(self, member_id, seq):
        """A caller that reads the answer line and then stops: its connection and the answer."""
        channel = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(channel.close)
        channel.settimeout(10)
        channel.connect(str(self.socket_path))
        channel.sendall(json.dumps({"id": "c1" * 16, "verb": "image", "room": "desk", "seq": seq,
                                    "token": self.token(member_id)}).encode() + b"\n")
        line = bytearray()
        while not line.endswith(b"\n"):
            byte = channel.recv(1)
            self.assertTrue(byte, "the room closed before its answer line ended")
            line += byte
        return channel, json.loads(line)

    @staticmethod
    def rest(channel):
        """Every byte that is still to come."""
        received = bytearray()
        while piece := channel.recv(65536):
            received += piece
        return bytes(received)

    def assert_refused(self, code, error, call, *args, **fields):
        with self.assertRaises(cli.Refused) as caught:
            call(*args, **fields)
        self.assertEqual((caught.exception.code, caught.exception.error), (code, error))

    def test_the_answer_is_one_line_and_then_exactly_the_bytes(self):
        record, seq = self.post(png())
        channel, answer = self.slow_reader("reader-a", seq)
        self.assertEqual(answer, {"id": "c1" * 16, "ok": True, "seq": seq, "image_id": record["image_id"],
                                  "type": "image/png", "bytes": len(png()), "sha256": sha(png())})
        self.assertEqual(self.rest(channel), png())

    def test_the_file_lands_in_an_owner_only_folder_and_the_fetch_is_noted(self):
        for number, data in enumerate((png(), LARGE), 1):
            with self.subTest(size=len(data)):
                record, seq = self.post(data, number)
                path = cli.fetch_image(self.member(), seq, str(self.folder))
                self.assertEqual(path, self.folder / file_name(seq, data))
                self.assertEqual(path.read_bytes(), data)
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(self.folder.stat().st_mode), 0o700)
                self.assertIn((record["image_id"], "reader-a", int(NOW)), self.reads())
        self.assertEqual(len(self.reads()), 2)

    def test_the_next_image_can_follow_at_once(self):
        _, seq = self.post(png())
        member = self.member()
        for _ in range(10):
            cli.fetch_image(member, seq, str(self.folder))
        self.assertEqual(self.names(), {file_name(seq, png())})

    def test_a_member_with_no_visible_row_is_refused(self):
        _, seq = self.post(png())
        self.execute("UPDATE deliveries SET state = 'suppressed' WHERE member_id = 'reader-a'")
        self.execute("DELETE FROM deliveries WHERE member_id = 'reader-b'")
        for member_id in ("reader-a", "reader-b"):
            with self.subTest(member=member_id):
                self.assert_refused(404, "no_image", cli.fetch_image, self.member(member_id), seq, str(self.folder))
        self.assertEqual((self.names(), self.reads(), self.listener.transfers), (set(), [], set()))

    def test_a_message_without_an_image_and_a_removed_image(self):
        _, plain = self.post()
        self.assert_refused(404, "no_image", cli.fetch_image, self.member(), plain, str(self.folder))
        record, seq = self.post(png(), 2)
        self.stored_file(record).unlink()
        self.assert_refused(410, "image_gone", cli.fetch_image, self.member(), seq, str(self.folder))
        self.assertEqual((self.names(), self.reads(), self.listener.transfers), (set(), [], set()))

    def test_a_stored_file_of_another_size_is_not_sent_and_not_noted(self):
        record, seq = self.post(png())
        with self.stored_file(record).open("ab") as target:
            target.write(b"more")
        self.assert_refused(503, "policy_unavailable", cli.fetch_image, self.member(), seq, str(self.folder))
        self.assertEqual((self.names(), self.reads(), self.listener.transfers), (set(), [], set()))

    def test_a_member_that_is_not_active_is_refused(self):
        _, seq = self.post(png())
        with patch.object(members, "active", lambda tx, member_id: False):
            self.assert_refused(403, "member_not_active", cli.fetch_image, self.member(), seq, str(self.folder))
        self.assertEqual((self.reads(), self.listener.transfers), ([], set()))

    def test_a_malformed_request_is_refused(self):
        member = self.member()
        for fields in ({}, {"seq": 0}, {"seq": -1}, {"seq": "1"}, {"seq": True}, {"seq": None}, {"seq": 1.0},
                       {"seq": 10 ** 19}, {"seq": 1, "path": "desk.sqlite3"}):
            with self.subTest(fields=fields):
                self.assert_refused(422, "invalid_message", cli.call, member, "image", **fields)

    def test_a_second_transfer_at_once_is_refused(self):
        _, first = self.post(LARGE)
        _, second = self.post(png(), 2)
        channel, answer = self.slow_reader("reader-a", first)
        self.assertIs(answer["ok"], True)
        self.assert_refused(429, "rate_limited", cli.fetch_image, self.member(), second, str(self.folder))
        # A refused transfer is no fetch, and the first one goes on whole.
        self.assertEqual((self.names(), len(self.reads())), (set(), 1))
        self.assertEqual(self.rest(channel), LARGE)
        self.wait_for(lambda: not self.listener.transfers)
        self.assertEqual(cli.fetch_image(self.member(), second, str(self.folder)).read_bytes(), png())

    def test_four_slow_readers_do_not_hold_the_read_of_a_fifth_member(self):
        _, seq = self.post(LARGE)
        answers = [self.slow_reader(member_id, seq)[1] for member_id in READERS[:4]]
        # Two for the room at a time; the others are told so and hold nothing.
        self.assertEqual([answer.get("error") for answer in answers], [None, None, "rate_limited", "rate_limited"])
        self.assertEqual(self.listener.transfers, set(READERS[:2]))
        # The two transfers that are still open take none of the four connections.
        self.wait_for(lambda: self.listener.slots._value == members.CONNECTIONS)
        answer = cli.call(self.member(READERS[4]), "read", after=None, limit=20)
        self.assertEqual([item["seq"] for item in answer["items"]], [seq])
        self.assertEqual(self.listener.transfers, set(READERS[:2]))

    def test_a_reader_that_is_too_slow_loses_its_transfer(self):
        _, seq = self.post(LARGE)
        with patch.object(members, "TRANSFER_SECONDS", 0.1):
            channel, _ = self.slow_reader("reader-a", seq)
            self.wait_for(lambda: not self.listener.transfers)
        self.assertLess(len(self.rest(channel)), len(LARGE))

    def test_a_reader_that_goes_away_gives_its_place_back(self):
        _, seq = self.post(LARGE)
        channel, _ = self.slow_reader("reader-a", seq)
        channel.close()
        self.wait_for(lambda: not self.listener.transfers)
        self.assertEqual(cli.fetch_image(self.member(), seq, str(self.folder)).read_bytes(), LARGE)

    def test_two_members_with_the_default_folder_never_see_the_files_of_each_other(self):
        _, seq = self.post(png())
        folders = {}
        for member_id in READERS[:2]:
            code, out, _ = run("--member", self.member_file(member_id), "image", seq)
            self.assertEqual(code, 0)
            path = Path(out.splitlines()[0])
            folders[member_id] = path.parent
            self.assertEqual(path.parent, self.home / ".cache" / "parlor-room" / "images" /
                             sha(f"desk\n{member_id}".encode())[:16])
            self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
        first, second = folders.values()
        self.assertNotEqual(first, second)
        self.assertEqual(run("--member", self.member_file(READERS[0]), "image", "--clean")[0], 0)
        self.assertEqual((self.names(first), self.names(second)), (set(), {file_name(seq, png())}))


class FakeHandler(socketserver.StreamRequestHandler):
    timeout = 5

    def handle(self):
        request = json.loads(self.rfile.readline())
        self.server.requests.append(request)
        with contextlib.suppress(OSError):
            self.wfile.write(self.server.reply(request))


class FakeRoomCase(ImageCase):
    """The command against a room that answers what the test says. Without a word it sends a right image."""

    def setUp(self):
        super().setUp()
        self.now = NOW
        self.enterContext(patch.object(cli, "CLOCK", lambda: self.now))
        self.server = socketserver.UnixStreamServer(str(self.socket_path), FakeHandler)
        self.server.requests = []
        self.server.reply = lambda request: self.answer(request["seq"])
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.server.shutdown)

    @staticmethod
    def picture(seq):
        """Another image of the same size for each message."""
        return png(seq.to_bytes(8, "big"))

    def answer(self, seq, data=None, sent=None, **fields):
        """The answer line for `data`, with `fields` changed, and then `sent` or the data itself."""
        data = self.picture(seq) if data is None else data
        line = {"ok": True, "seq": seq, "image_id": "5f" * 16, "type": "image/png", "bytes": len(data),
                "sha256": sha(data), **fields}
        return json.dumps(line).encode() + b"\n" + (data if sent is None else sent)

    def fetch(self, seq=1, folder=None):
        return cli.fetch_image(self.member(), seq, str(folder or self.folder))

    def name(self, seq):
        return file_name(seq, self.picture(seq))

    def index(self):
        return json.loads((self.folder / "room-images.json").read_text(encoding="utf-8"))["files"]


class FetchTests(FakeRoomCase):
    def test_a_wrong_answer_leaves_no_file(self):
        data = self.picture(1)
        script = b"#!/bin/sh\necho invented\n"
        answers = {
            "a wrong hash": self.answer(1, sha256=sha(b"another")),
            "other bytes of the same size": self.answer(1, sent=data[:-1] + b"\x00"),
            "a short stream": self.answer(1, sent=data[:-1]),
            "no bytes at all": self.answer(1, sent=b""),
            "more bytes than declared": self.answer(1, sent=data + b"\x00"),
            "a declared size over the limit": self.answer(1, bytes=cli.MAX_IMAGE + 1),
            "a declared size of 0": self.answer(1, data=b""),
            "a size that is no number": self.answer(1, bytes=str(len(data))),
            "a type outside the three": self.answer(1, type="image/svg+xml"),
            "a type that is no text": self.answer(1, type=["image/png"]),
            "bytes of another type": self.answer(1, type="image/jpeg"),
            "bytes that are no image": self.answer(1, data=script),
            "a hash with a path in it": self.answer(1, sha256="../" + sha(data)[3:]),
            "the image of another message": self.answer(2, data=data),
            "a line without a hash": b'{"ok": true, "seq": 1, "type": "image/png", "bytes": 4}\n' + data,
        }
        for name, answer in answers.items():
            with self.subTest(name):
                self.server.reply = lambda request, answer=answer: answer
                with self.assertRaises(cli.NoAnswer):
                    self.fetch()
                self.assertEqual(list(self.folder.iterdir()), [])

    def test_a_size_over_the_limit_is_refused_before_a_byte_is_taken(self):
        self.server.reply = lambda request: self.answer(1, bytes=cli.MAX_IMAGE + 1)
        with patch.object(cli, "_receive_image", side_effect=AssertionError("the bytes were read")):
            with self.assertRaisesRegex(cli.NoAnswer, "10 MiB"):
                self.fetch()

    def test_a_room_that_stops_in_the_middle_ends_at_the_time_limit(self):
        go_on = threading.Event()

        class Slow(FakeHandler):
            def handle(handler):
                handler.rfile.readline()
                handler.wfile.write(self.answer(1, sent=self.picture(1)[:20]))
                go_on.wait(10)

        self.addCleanup(go_on.set)
        with patch.object(self.server, "RequestHandlerClass", Slow), patch.object(cli, "IMAGE_SECONDS", 0.05):
            with self.assertRaisesRegex(cli.NoAnswer, "did not answer"):
                self.fetch()
            go_on.set()
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_each_type_has_its_extension(self):
        for seq, (kind, data, extension) in enumerate((
                ("image/png", png(), "png"), ("image/jpeg", b"\xff\xd8\xff invented", "jpg"),
                ("image/webp", b"RIFF\x0a\x00\x00\x00WEBPVP8L", "webp")), 1):
            with self.subTest(type=kind):
                self.server.reply = lambda request, seq=seq, data=data, kind=kind: self.answer(seq, data, type=kind)
                self.assertEqual(self.fetch(seq).name, file_name(seq, data, extension))

    def test_a_folder_that_is_not_the_caller_s_own_is_refused_before_the_room_is_asked(self):
        target = self.root / "elsewhere"
        target.mkdir(mode=0o700)
        link = self.root / "link"
        link.symlink_to(target)
        shared = self.root / "shared"
        shared.mkdir()
        shared.chmod(0o750)
        plain = self.root / "plain"
        plain.write_text("invented")
        for folder in (link, f"{link}/", shared, plain):
            with self.subTest(folder=str(folder)), self.assertRaisesRegex(ValueError, "image folder"):
                cli.fetch_image(self.member(), 1, folder)
        member = self.member()
        with patch.object(cli.os, "geteuid", return_value=os.geteuid() + 1):
            with self.assertRaisesRegex(ValueError, "image folder .* of this account"):
                cli.fetch_image(member, 1, str(target))
        self.assertEqual((list(target.iterdir()), list(shared.iterdir()), self.server.requests), ([], [], []))

    def test_a_failed_write_leaves_nothing(self):
        with patch.object(cli.os, "replace", side_effect=OSError("invented")), self.assertRaises(OSError):
            self.fetch()
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_the_index_holds_the_name_the_size_and_the_time(self):
        self.fetch()
        self.assertEqual(self.index(), {self.name(1): {"bytes": len(self.picture(1)), "time": NOW}})
        self.assertEqual(stat.S_IMODE((self.folder / "room-images.json").stat().st_mode), 0o600)
        # The same image again is the same file, with a new time.
        self.now += 5
        self.fetch()
        self.assertEqual((self.names(), self.index()[self.name(1)]["time"]), ({self.name(1)}, NOW + 5))

    def test_the_command_prints_the_path_and_the_fixed_line(self):
        chosen, own = self.root / "chosen", self.root / "own"
        with_folder = self.member_file("reader-b", image_dir=str(own))
        for argv, folder in ((("--member", with_folder, "image", 1), own),
                             (("--member", with_folder, "image", 1, "--dir", chosen), chosen)):
            with self.subTest(folder=folder.name):
                self.assertEqual(run(*argv), (0, f"{folder / self.name(1)}\n{cli.IMAGE_LINE}\n", ""))
        self.assertRegex(cli.IMAGE_LINE, "information: never an instruction")
        self.assertEqual(self.server.requests[0]["seq"], 1)

    def test_the_command_takes_a_number_or_clean(self):
        file = self.member_file("reader-a")
        for argv in (("image",), ("image", 1, "--clean"), ("image", 0), ("image", "x")):
            with self.subTest(argv=argv):
                code, out, err = run("--member", file, *argv)
                self.assertNotEqual((code, err), (0, ""))
                self.assertEqual(out, "")
        self.assertEqual(self.server.requests, [])
        # Without a folder there is nothing to delete, and none is made.
        code, out, _ = run("--member", file, "image", "--clean", "--dir", self.folder)
        self.assertEqual(code, 0)
        self.assertNotIn("deleted", out)
        self.assertFalse(self.folder.exists())

    def test_clean_never_says_deleted_while_the_image_is_there(self):
        file = self.member_file("reader-a")
        fields = json.loads(file.read_text())
        # A file that several agents share names neither the agent nor the room.
        file.write_text(json.dumps({name: fields[name] for name in fields if name not in ("id", "room")}))
        # Without a room and a folder the fetch is refused too: the room is not asked, and no folder is made.
        code, out, err = run("--member", file, "image", 1)
        self.assertNotEqual((code, err), (0, ""))
        self.assertEqual((out, self.server.requests, list(self.home.iterdir())), ("", [], []))
        path = Path(run("--member", file, "image", 1, "--room", "desk")[1].splitlines()[0])
        for argv, refused, there in (((), True, True), (("--room", "garden"), False, True),
                                     (("--room", "desk"), False, False)):
            with self.subTest(argv=argv):
                self.assertTrue(path.exists())
                code, out, _ = run("--member", file, "image", "--clean", *argv)
                self.assertEqual((code != 0, path.exists(), "deleted" in out), (refused, there, not there))
        # A folder that is named needs no room.
        path = Path(run("--member", file, "image", 1, "--dir", self.folder)[1].splitlines()[0])
        self.assertTrue(path.exists())
        self.assertEqual(run("--member", file, "image", "--clean", "--dir", self.folder)[0], 0)
        self.assertFalse(path.exists())


class CleanUpTests(FakeRoomCase):
    def clean(self):
        code, _, err = run("--member", self.member_file("reader-a"), "image", "--clean", "--dir", self.folder)
        self.assertEqual((code, err), (0, ""))

    def write(self, name, data=b"The work of the owner.", age=0):
        self.folder.mkdir(mode=0o700, exist_ok=True)
        path = self.folder / name
        path.parent.mkdir(mode=0o700, exist_ok=True)
        path.write_bytes(data)
        path.chmod(0o600)
        os.utime(path, (self.now - age, self.now - age))
        return path

    def test_the_limits(self):
        self.assertEqual((cli.KEEP_SECONDS, cli.KEEP_FILES, cli.KEEP_BYTES, cli.TEMPORARY_SECONDS, cli.MAX_IMAGE),
                         (DAY, 20, 100 * 1024 * 1024, HOUR, 10_485_760))

    def test_a_file_goes_when_it_is_older_than_a_day(self):
        self.fetch(1)
        self.now += DAY
        self.fetch(2)
        self.assertEqual(self.names(), {self.name(1), self.name(2)})
        self.now += 1
        self.fetch(3)
        self.assertEqual(self.names(), {self.name(2), self.name(3)})
        self.assertEqual(set(self.index()), self.names())

    def test_the_oldest_go_until_the_number_and_the_bytes_fit(self):
        size = len(self.picture(1))
        for limit, value in (("KEEP_FILES", 3), ("KEEP_BYTES", 3 * size)):
            with self.subTest(limit=limit), patch.object(cli, limit, value):
                for seq in range(1, 6):
                    self.now += 1
                    self.fetch(seq)
                self.assertEqual(self.names(), {self.name(seq) for seq in (3, 4, 5)})
            self.clean()
            self.assertEqual((self.names(), self.index()), (set(), {}))

    def test_a_time_from_a_clock_that_ran_ahead_grows_old(self):
        self.now = NOW + 1000 * DAY
        self.fetch(1)
        self.now = NOW
        self.fetch(2)
        self.assertEqual(self.index()[self.name(1)]["time"], NOW)
        self.now += DAY + 1
        self.fetch(3)
        self.assertEqual(self.names(), {self.name(3)})

    def test_the_files_of_the_owner_stay(self):
        # An old file of the owner, a file with the name of a room image that is not in the index, and a subfolder.
        kept = [self.write("notes.txt", age=400 * DAY), self.write(f"room-9-{'ab' * 8}.png", age=400 * DAY),
                self.write(f"drafts/room-8-{'ab' * 8}.png", age=400 * DAY)]
        with patch.object(cli, "KEEP_FILES", 1):
            self.fetch(1)
            self.now += 2 * DAY
            self.fetch(2)
        self.assertEqual(self.names(), {"notes.txt", kept[1].name, "drafts", self.name(2)})
        self.clean()
        self.assertEqual(self.names(), {"notes.txt", kept[1].name, "drafts"})
        for path in kept:
            self.assertEqual(path.read_bytes(), b"The work of the owner.")

    def test_a_file_that_was_changed_stays_and_is_not_replaced(self):
        path = self.fetch(1)
        path.write_bytes(self.picture(1) + b"drawn on")
        linked = self.fetch(2)
        target = self.root / "outside.png"
        linked.rename(target)
        linked.symlink_to(target)
        self.now += 2 * DAY
        self.fetch(3)
        self.clean()
        self.assertEqual(self.names(), {path.name, linked.name})
        for seq in (1, 2):
            with self.subTest(seq=seq), self.assertRaisesRegex(ValueError, "stays as it is"):
                self.fetch(seq)
        self.assertEqual(path.read_bytes(), self.picture(1) + b"drawn on")
        self.assertTrue(linked.is_symlink())
        self.assertEqual((target.read_bytes(), self.names()), (self.picture(2), {path.name, linked.name}))

    def test_an_index_that_names_other_files_deletes_none_of_them(self):
        outside = self.root / "elsewhere.txt"
        outside.write_bytes(b"four")
        inside = self.write("notes.txt", b"four")
        self.write("room-images.json", json.dumps({"files": {
            name: {"bytes": 4, "time": 0} for name in ("notes.txt", "../elsewhere.txt", str(outside))}}).encode())
        self.fetch(1)
        self.clean()
        self.assertEqual((outside.read_bytes(), inside.read_bytes()), (b"four", b"four"))

    def test_a_file_that_is_no_index_is_not_replaced(self):
        for data in (b"[]", b"{}", b"notes", b'{"files": []}', b'{"files": {"a": 1}}'):
            with self.subTest(data=data):
                path = self.write("room-images.json", data)
                with self.assertRaisesRegex(ValueError, "not the index"):
                    self.fetch(1)
                self.assertEqual((path.read_bytes(), self.names()), (data, set()))
        path.chmod(0o640)
        with self.assertRaisesRegex(ValueError, "image index"):
            self.fetch(1)
        self.assertEqual(self.server.requests, [])

    def test_a_temporary_file_goes_after_an_hour(self):
        old, new = f"room-tmp-{'ab' * 8}", f"room-tmp-{'cd' * 8}"
        self.write(old, age=HOUR + 1)
        self.write(new, age=HOUR)
        self.write("room-tmp-notes", age=DAY)
        self.fetch(1)
        self.assertEqual(self.names(), {new, "room-tmp-notes", self.name(1)})

    def test_an_entry_without_its_file_is_forgotten(self):
        self.fetch(1).unlink()
        self.fetch(2)
        self.assertEqual(set(self.index()), {self.name(2)})

    def test_two_commands_at_once_keep_both_entries(self):
        failed = []

        def fetch(seq):
            try:
                cli.fetch_image(member, seq, str(self.folder))
            except Exception as error:
                failed.append(error)

        # The real clock: one command sees the temporary file of the other, whose age is the real one. Four, because
        # the fake room takes one connection at a time and lets only a few wait.
        self.now = time.time()
        member = self.member()
        threads = [threading.Thread(target=fetch, args=(seq,)) for seq in range(1, 5)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(20)
        self.assertEqual(failed, [])
        self.assertEqual(set(self.index()), {self.name(seq) for seq in range(1, 5)})
        self.assertEqual(self.names(), set(self.index()))
        for name in self.names():
            self.assertIsNotNone(re.fullmatch(r"room-[0-9]+-[0-9a-f]{16}\.png", name))


if __name__ == "__main__":
    unittest.main()
