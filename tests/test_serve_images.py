"""The real `parlor-room serve` with an image, with a direct room, and `parlor-room check` on the same configuration.

One server runs for all tests here, with the group room `desk` and the direct room `nook`. The server, the check and
the member's command are real processes; the three agents are the invented ones of `test_room_serve.py`. Every file and
socket lies in a temporary folder. No provider and no session is started.
"""

import hashlib
import http.client
import json
import os
import secrets
import socket
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import zlib
from pathlib import Path

from parlor_room import terminal_owner
from parlor_room.access import Access

# The module and not its names: a `ServeTests` in this namespace would run a second time.
import test_room_serve as house

ROOMS = {"desk": ("group", ("rivet", "moss")), "nook": ("direct", ("scout",))}
WIDTH, HEIGHT = 4, 3
HIDDEN = b"quillmarsh"  # an invented word that must not leave the server


def png(text=None):
    """A gray PNG of a few pixels, with `text` in a text chunk when it is given."""
    def chunk(name, data=b""):
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))

    rows = b"".join(b"\0" + bytes(range(WIDTH)) for _ in range(HEIGHT))
    return b"".join((b"\x89PNG\r\n\x1a\n", chunk(b"IHDR", struct.pack(">IIBBBBB", WIDTH, HEIGHT, 8, 0, 0, 0, 0)),
                     b"" if text is None else chunk(b"tEXt", b"Comment\0" + text),
                     chunk(b"IDAT", zlib.compress(rows)), chunk(b"IEND")))


def program(*argv, **variables):
    """Run one `parlor-room` command to its end."""
    return subprocess.run([sys.executable, "-B", "-m", "parlor_room", *map(str, argv)], cwd=house.ROOT,
                          env={**os.environ, **variables}, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          timeout=house.WAIT)


class ServedImageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not hasattr(socket, "SO_PEERCRED"):
            raise unittest.SkipTest("the member socket needs SO_PEERCRED")
        if os.getuid() == 0 or terminal_owner.process_identity(os.getpid(), os.getuid()) is None:
            raise unittest.SkipTest("needs an unprivileged account and a readable process table")
        folder = tempfile.TemporaryDirectory(prefix="serve-images-")
        cls.addClassCleanup(folder.cleanup)
        cls.folder = Path(folder.name)
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            cls.port = free.getsockname()[1]
        cls.settings = {
            "binds": ["127.0.0.1"], "port": cls.port, "hosts": [f"{house.HOST}:{cls.port}"],
            "clients": ["127.0.0.1/32"], "access_file": str(cls.folder / "access.json"), "sessions": [],
            "wake_ledger": str(cls.folder / "wakes.jsonl"),
            "rooms": [{"id": room, "label": room.title(), "kind": "local", "form": form, "waker": "room",
                       "database": str(cls.folder / f"{room}.sqlite3"),
                       "member_socket": str(cls.folder / f"{room}.sock"),
                       "members": [cls.member(name, room) for name in names]}
                      for room, (form, names) in ROOMS.items()]}
        cls.config = cls.private("config.json", json.dumps(cls.settings))
        access = Access(str(cls.folder / "access.json"))
        cls.cookie = f"parlor_room_operator={access.redeem(access.issue())}"
        cls.agents = {}
        for name in (name for _, names in ROOMS.values() for name in names):
            agent = cls.agents[name] = house.Agent(cls.folder, name)
            cls.addClassCleanup(agent.server_close)
            cls.addClassCleanup(agent.shutdown)
        log = open(cls.folder / "server.log", "ab")
        cls.addClassCleanup(log.close)
        cls.server = subprocess.Popen([sys.executable, "-B", "-m", "parlor_room", "serve", str(cls.config)],
                                      cwd=house.ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        cls.addClassCleanup(cls.server.wait, timeout=house.WAIT)
        cls.addClassCleanup(cls.server.kill)
        cls.until(lambda: cls.http("GET", "/api/sessions")[0] == 200, "the server does not answer")

    @classmethod
    def private(cls, name, text):
        path = cls.folder / name
        path.write_text(text, encoding="utf-8")
        path.chmod(0o600)
        return path

    @classmethod
    def member(cls, name, room):
        """Write the files of one member; return its row in the configuration."""
        token = hashlib.sha256(name.encode()).hexdigest()
        pictures = cls.folder / f"{name}-images"
        pictures.mkdir(mode=0o700)
        cls.private(f"{name}.token", token + "\n")
        cls.private(f"{name}.json", json.dumps(
            {"id": name, "room": room, "kind": "local", "console_uid": os.getuid(),
             "socket": str(cls.folder / f"{room}.sock"), "token_file": str(cls.folder / f"{name}.token"),
             "image_dir": str(pictures)}))
        return {"runner": {"id": name, "label": name.title(), "provider": "codex", "uid": os.getuid()},
                "handle": name, "wake_socket": str(cls.folder / f"{name}.wake"),
                "token_sha256": hashlib.sha256(token.encode()).hexdigest()}

    @classmethod
    def until(cls, look, what):
        deadline = time.monotonic() + house.WAIT
        while True:
            try:
                if look():
                    return
            except (OSError, http.client.HTTPException):
                pass
            if cls.server.poll() is not None or time.monotonic() > deadline:
                log = (cls.folder / "server.log").read_text(encoding="utf-8")
                raise AssertionError(f"{what}\n{log[-2000:]}")
            time.sleep(0.05)

    @classmethod
    def http(cls, method, path, body=None, kind="application/json"):
        """Return the status, the headers and the bytes of an answer. Of an event stream it is the first event."""
        host = f"{house.HOST}:{cls.port}"
        connection = http.client.HTTPConnection("127.0.0.1", cls.port, timeout=house.WAIT)
        try:
            connection.request(method, path, body, {
                "Host": host, "Origin": f"http://{host}", "Cookie": cls.cookie, "Content-Type": kind})
            with connection.getresponse() as answer:
                if answer.getheader("Content-Type", "").startswith("text/event-stream"):
                    data = next(line for line in answer if line.startswith(b"data: "))[6:]
                else:
                    data = answer.read()
                return answer.status, answer.headers, data
        finally:
            connection.close()

    def json(self, method, path, body=None, **fields):
        status, _, data = self.http(method, path, body, **fields)
        self.assertEqual(status, 200, data)
        return json.loads(data)

    def snapshot(self, room):
        return self.json("GET", f"/api/room/events?room={room}")

    def bodies(self, room):
        # Not the stream: the server has eight for everybody, and sees the end of one only at its next event.
        page = self.json("GET", f"/api/room/history?room={room}&before=999999")
        return [message["text"] for message in page["messages"]]

    def upload(self, data):
        return self.http("POST", f"/api/room/image?room=desk&client_msg_id={secrets.token_hex(16)}", data, "image/png")

    def say(self, room, text, **fields):
        return self.json("POST", "/api/room/send", json.dumps(
            {"room": room, "text": text, "client_msg_id": secrets.token_hex(16), **fields}))

    def show(self, name, text):
        """Send an image to one member of `desk` and wait until it has the ask: the image ID and the message."""
        status, _, data = self.upload(png(HIDDEN))
        self.assertEqual(status, 200, data)
        image_id = json.loads(data)["image_id"]
        message = self.say("desk", text, image=image_id)
        self.until(lambda: text in self.agents[name].heard, f"{name} was not woken")
        return image_id, message

    def fetch(self, name, seq):
        """The member's own command, as its account runs it."""
        return program("member", "image", seq, PARLOR_ROOM_MEMBER=str(self.folder / f"{name}.json"))

    def pictures(self, name):
        return set((self.folder / f"{name}-images").glob("*.png"))

    def stored(self):
        """The image files that the room `desk` keeps."""
        return set((self.folder / "images" / "desk.sqlite3").glob("*"))

    def test_an_image_reaches_the_agent_without_its_hidden_text(self):
        self.assertIn(HIDDEN, png(HIDDEN))
        image_id, message = self.show("rivet", "@rivet what does this show?")
        image = self.snapshot("desk")["images"][message["id"]]
        self.assertEqual((image["image_id"], image["width"], image["height"], image["bytes"]),
                         (image_id, WIDTH, HEIGHT, len(png())))

        status, headers, served = self.http("GET", f"/api/room/image?room=desk&id={image_id}")
        self.assertEqual((status, headers["Content-Type"], served), (200, "image/png", png()))
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertIn("sandbox", headers["Content-Security-Policy"])

        before = self.pictures("rivet")
        done = self.fetch("rivet", message["seq"])
        self.assertEqual(done.returncode, 0, done.stderr)
        path = Path(done.stdout.splitlines()[0])
        self.assertEqual(self.pictures("rivet") - before, {path})
        self.assertEqual(path.read_bytes(), served)

    def test_an_image_that_is_gone_leaves_its_message(self):
        text = "@moss please look at this one"
        image_id, message = self.show("moss", text)
        (self.folder / "images" / "desk.sqlite3" / f"{image_id}.png").unlink()
        # The snapshot gets the word `removed` for a missing file only at the next start of the server
        # (`images.ensure_schema`), and this server starts once. So the word is not looked for here.
        self.assertIn(text, self.bodies("desk"))
        self.assertEqual(self.http("GET", f"/api/room/image?room=desk&id={image_id}")[0], 410)
        before = self.pictures("moss")
        done = self.fetch("moss", message["seq"])
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertTrue(done.stderr.strip())
        self.assertEqual(self.pictures("moss"), before)

    def test_a_refused_upload_leaves_nothing(self):
        before = self.bodies("desk"), self.stored()
        # Bytes of no known type have an answer of their own (docs/architecture.md, `images.save`).
        for what, data, expected in (("text", b"This is no picture.", 415), ("a PNG that is cut off", png()[:-1], 422)):
            with self.subTest(what):
                self.assertEqual(self.upload(data)[0], expected)
                self.assertEqual((self.bodies("desk"), self.stored()), before)

    def test_a_direct_room_needs_no_name(self):
        listed = {row["id"]: row["form"] for row in self.json("GET", "/api/sessions")["sessions"]}
        self.assertEqual(listed, {"desk": "group", "nook": "direct"})
        text, answer = "How far is the plan?", "Half of it is done."
        scout = self.agents["scout"]
        scout.act = house.reply(answer)
        others = [self.agents[name] for name in ROOMS["desk"][1]]
        wakes = [len(agent.wakes) for agent in others]

        # First the room where nobody may wake, so that a wrong wake has the time of the whole answer in the other one.
        self.say("desk", text)
        self.say("nook", text)
        self.until(lambda: answer in self.bodies("nook"), "the answer is not in the direct room")
        self.assertEqual(scout.heard, [text])
        self.assertNotIn(answer, self.bodies("desk"))
        self.assertEqual([len(agent.wakes) for agent in others], wakes)
        for agent in others:
            # An ask is stored together with its message, so without one no wake can follow later.
            feed = agent.call("read", after=None, limit=20)
            self.assertIn(text, [item["body"] for item in feed["items"]])
            self.assertNotIn(text, [item["body"] for item in feed["triggers"]])

    def test_check_reads_a_configuration_with_rooms(self):
        done = program("check", self.config)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("Valid", done.stdout)

        desk, nook = self.settings["rooms"]
        crowded = {**nook, "members": [*nook["members"], desk["members"][0]]}
        done = program("check", self.private("crowded.json", json.dumps({**self.settings, "rooms": [desk, crowded]})))
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertRegex(done.stderr, "(?i)direct room.*one member")


if __name__ == "__main__":
    unittest.main()
