"""An agent that its owner links while the real server runs, with the real send gate for the busy sign.

The house is the one of test_room_live.py without its runner. The configuration has no session, only a grant, and the
owner joins the room as docs/room.md says: the gate first, then `parlor-room link`.
"""

import http.client
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path

from test_room_live import ROOT, TMUX, WAIT, House

from parlor_room.access import COOKIE, Access
from parlor_room.room.wake_paste import WAKE_LINE


class LinkedHouse(House):
    def open(self):
        live = self.member("reviewer")
        self.links = self.folder / "links"
        self.links.mkdir(mode=0o700)
        self.owner = self.start_agent()
        self.write("send.enabled", "enabled\n")
        self.write("config.json", {
            "binds": ["127.0.0.1"], "port": self.port, "hosts": [f"127.0.0.1:{self.port}"], "clients": ["127.0.0.1/32"],
            "access_file": str(self.folder / "access.json"), "wake_ledger": str(self.folder / "wakes.jsonl"),
            "sessions": [],
            "registrations": [{"uid": self.uid, "dir": str(self.links), "providers": ["claude"],
                               "roots": [str(self.folder)], "max_sessions": 1, "send": True}],
            "rooms": [{"id": "desk", "label": "Desk", "kind": "local", "form": "group", "waker": "room",
                       "database": str(self.folder / "desk.sqlite3"), "member_socket": str(self.folder / "desk.sock"),
                       "members": [{"session": "reviewer", **live}]}]})
        access = Access(str(self.folder / "access.json"))
        self.cookie = access.redeem(access.issue())
        self.program("wake", "parlor_room.room.wake_owner", str(self.folder / "wake.json"))
        self.program("gate", "parlor_room.terminal_owner", str(self.folder / "session.json"))
        self.program("serve", "parlor_room", "serve", str(self.folder / "config.json"))
        for name in ("reviewer.wake", "send.sock", "desk.sock"):
            self.until((self.folder / name).exists, f"{name} did not open")
        self.until(self.listed, "the server does not list the room")

    # The owner, with the real command.

    def command(self, *arguments):
        done = subprocess.run([sys.executable, "-B", "-m", "parlor_room", *arguments], cwd=ROOT, timeout=WAIT,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True)
        if done.returncode:
            raise AssertionError(done.stderr)

    def link(self):
        self.command("link", str(self.links), "--provider", "claude", "--id", "reviewer",
                     "--transcript", self.transcript, "--pid", str(self.owner["pid"]),
                     "--send", "--input-socket", str(self.folder / "send.sock"))
        self.until_member(state="active")

    def unlink(self):
        self.command("unlink", str(self.links), "reviewer")

    # The page.

    def events(self, path):
        """The data of each event of a stream. Close it: the server has a limit of open streams for each person. It
        sees at its next write that a stream was closed, so a new one can find no place for a moment and tries again."""
        deadline = time.monotonic() + WAIT
        while True:
            with closing(http.client.HTTPConnection("127.0.0.1", self.port, timeout=WAIT)) as connection:
                connection.request("GET", path, headers={"Cookie": f"{COOKIE}={self.cookie}"})
                with connection.getresponse() as stream:
                    if stream.status == 200:
                        while line := stream.readline():
                            if line.startswith(b"data: "):
                                yield json.loads(line.removeprefix(b"data: "))
                        return
                    refused = f"{path}: {stream.status} {stream.read()}"
            if "Too many streams" not in refused or time.monotonic() > deadline:
                raise AssertionError(refused)
            time.sleep(0.1)

    def sessions(self):
        """The chat list as an open page asks for it. The server reads the state of the sessions for it."""
        status, answer = self.http("GET", "/api/sessions?summary=1")
        if status != 200:
            raise AssertionError(f"the chat list: {status} {answer}")
        return [entry["id"] for entry in answer["sessions"] if entry["kind"] == "session"]

    def until_member(self, **wanted):
        """Wait for a snapshot of the room that shows the member like this, while the page asks for its list."""
        with closing(self.events("/api/room/events?room=desk")) as events:
            def shown():
                self.sessions()
                # A heartbeat has no members.
                members = {member["id"]: member for member in next(events, {}).get("members", [])}
                return "reviewer" in members and wanted.items() <= members["reviewer"].items()

            self.until(shown, f"the room does not show the member with {wanted}")

    def send(self, text):
        """One message in the agent's own chat; returns the HTTP status."""
        with closing(self.events("/api/events?session=reviewer")) as events:
            generation = next(events)["generation"]
        return self.http("POST", "/api/send", {"session": "reviewer", "text": text, "generation": generation})[0]


@unittest.skipUnless(os.path.exists(TMUX) and os.geteuid(), "requires non-root tmux")
class LinkedTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="room-linked-")
        self.addCleanup(folder.cleanup)
        self.house = LinkedHouse(Path(folder.name))
        # Before `open`, so that a house that opens only in part is closed too.
        self.addCleanup(self.house.close)
        self.house.open()

    def test_an_agent_joins_answers_and_leaves_while_the_room_runs(self):
        house = self.house
        house.until_member(state="offline")
        self.assertEqual(house.sessions(), [])

        house.link()
        self.assertEqual(house.sessions(), ["reviewer"])
        house.say("@reviewer hello")
        house.until(lambda: house.said("reviewer"), "the linked agent did not answer")
        house.until(lambda: "Ready" in house.tmux("capture-pane", "-p", "-t", "agent"), "the turn did not end")

        self.assertEqual(house.send("A message to an idle agent"), 200)
        # The whole record: one wake, and the message once.
        self.assertEqual(house.typed(), [WAKE_LINE, "A message to an idle agent"])
        self.assertEqual(house.said("reviewer"), 1)

        house.unlink()
        house.until(lambda: house.sessions() == [], "the session is still in the list")
        house.until_member(state="offline")

    def test_the_busy_sign_follows_the_agent_also_after_a_restart_of_the_gate(self):
        house = self.house
        house.link()
        house.until_member(running=False)
        house.work.touch()
        house.until_member(running=True)
        # A message goes at once, there is no queue: the agent has it while its turn still runs.
        self.assertEqual(house.send("A message during a turn"), 200)
        self.assertEqual(house.typed(), ["A message during a turn"])
        house.work.unlink()
        house.until_member(running=False)

        house.start_again("gate")
        house.work.touch()
        house.until_member(running=True)
        house.work.unlink()
        house.until_member(running=False)
        # Neither the end of the turn nor the new gate typed it again.
        self.assertEqual(house.typed(), ["A message during a turn"])


if __name__ == "__main__":
    unittest.main()
