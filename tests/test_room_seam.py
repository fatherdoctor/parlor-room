"""One ask, end to end: the first place where the real room modules meet (room design, task 60).

One operator message names one member. That member runs `read`, `working`, `post` and `post` again, and a second
member reads the three lines. The pipeline, store, rate counter, mention parser, deliveries, triggers, policy, images,
member socket and member command are the real ones. Only the wake controller is a fake, so nobody is woken. The member
command runs as a process of its own, so the kernel names a real caller and the walk up its process tree is real.

No module is changed for this file. A difference between two modules is a new issue that names the module and the
line here. The room, members, tokens and messages are invented, and every file and socket lies in a temporary folder.
"""

import contextlib
import hashlib
import io
import json
import os
import re
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zlib import crc32

from parlor_room import audit, terminal_owner
from parlor_room.room import cli, images, members, pipeline, store
from parlor_room.room.pipeline import PostContext
from parlor_room.site_config import RoomConfig, RoomLink, RoomMember

from room_fakes import NOW, OPERATOR, FakeRoom

ROOT = Path(__file__).resolve().parents[1]
READ = json.loads((ROOT / "tests" / "fixtures" / "room_read.json").read_text("utf-8"))

TOKENS = {"claude-a": "a1" * 32, "planner-b": "b2" * 32}
# The handle of the first member is not its ID, so a module that mixes the two shows here.
ASK = "@reviewer please review the plan"
REPLY = "Reviewed. Two points."
DEVICE = "phone"
STAMP = "2026-12-20 00:00 UTC"  # NOW, as the member command prints it


def png():
    """A small PNG of 4 by 3 pixels with invented picture data."""
    def chunk(name, body=b""):
        return struct.pack(">I", len(body)) + name + body + struct.pack(">I", crc32(name + body))

    return b"".join((b"\x89PNG\r\n\x1a\n", chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 3, 8, 0, 0, 0, 0)),
                     chunk(b"IDAT", b"invented"), chunk(b"IEND")))


def shape(value):
    """The keys and the types of a JSON value, without its contents."""
    if isinstance(value, dict):
        return {key: shape(item) for key, item in value.items()}
    if isinstance(value, list):
        return [shape(item) for item in value]
    return type(value).__name__


class SeamTests(unittest.TestCase):
    """A room with a live member and a runner member, with the operator's one message stored."""

    def setUp(self):
        if not hasattr(socket, "SO_PEERCRED"):
            self.skipTest("the member socket needs SO_PEERCRED")
        uid = os.geteuid()
        own = terminal_owner.process_identity(os.getpid(), uid)
        if uid <= 0 or own is None:
            self.skipTest("needs an unprivileged account and a readable process table")
        folder = tempfile.TemporaryDirectory(prefix="room-seam-")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.member_files = {member_id: self.member_file(member_id, uid) for member_id in TOKENS}
        # This test process stands for the session of the live member: the member command runs below it.
        session = SimpleNamespace(room_member_allowed=True, label="Claude desk", provider="claude",
                                  owner=lambda: (uid, {"pid": os.getpid(), "start_ticks": own[1]}))
        hashes = {member_id: hashlib.sha256(token.encode()).hexdigest() for member_id, token in TOKENS.items()}
        room = RoomConfig(
            "desk", "Desk", str(self.folder / "rooms" / "desk.sqlite3"), str(self.folder / "desk.sock"),
            (RoomMember("claude-a", "reviewer", hashes["claude-a"]),
             RoomMember(None, "planner-b", hashes["planner-b"], member_id="planner-b", kind="runner",
                        label="Planner", provider="codex", uid=uid)),
            links=(RoomLink("mail", "Mail thread", "https://mail.example.org/threads/{id}"),))

        self.gates = pipeline.real_gates()
        self.wake = self.gates.wake = FakeRoom().wake
        for owner, name, value in ((pipeline, "real_gates", lambda: self.gates), (store, "CLOCK", lambda: NOW),
                                   (audit, "_STRICT_FIELDS", True), (members, "POLL_SECONDS", 0.01),
                                   (members.Site, "settings", SimpleNamespace(sessions={"claude-a": session}))):
            self.enterContext(patch.object(owner, name, value))
        self.addCleanup(store.configure, ())
        store.configure((room,))
        # The audit records of the room go to standard error.
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.serve()
        self.ask()

    def member_file(self, member_id, uid):
        """The owner-only member file and token file of one member."""
        token, member = self.folder / f"{member_id}.token", self.folder / f"{member_id}.json"
        token.write_text(TOKENS[member_id] + "\n", encoding="ascii")
        member.write_text(json.dumps({"id": member_id, "room": "desk", "kind": "local", "console_uid": uid,
                                      "socket": str(self.folder / "desk.sock"), "token_file": str(token)}),
                          encoding="utf-8")
        for path in (token, member):
            path.chmod(0o600)
        return str(member)

    def serve(self):
        failure = []

        def run():
            try:
                members.serve("desk")
            except BaseException as error:
                failure.append(error)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        deadline = time.monotonic() + 5
        while not failure and "desk" not in members.Listener.serving:
            if time.monotonic() > deadline:
                self.fail("the member socket did not open in time")
            time.sleep(0.005)
        if failure:
            self.fail(f"the member socket did not open: {failure[0]!r}")
        self.addCleanup(thread.join, 5)
        self.addCleanup(members.Listener.serving["desk"].stop)

    def ask(self):
        """The operator's one message, with an image, as the send route gives it to the pipeline."""
        image, data = images.Upload.checked(png(), "image/png")
        with store.transaction("desk") as tx:
            record = images.save(tx, DEVICE, "c1" * 16, image, data)
        self.asked = pipeline.operator_post(self.gates, PostContext(
            "desk", OPERATOR, "c2" * 16, ASK, device_owner=DEVICE, image=record["image_id"]))

    # The member's side.

    def command(self, member_id, *argv, stdin=""):
        """Run the member command as its own process; return its exit status, its output and its errors."""
        done = subprocess.run(
            [sys.executable, "-B", "-m", "parlor_room", "member", "--member", self.member_files[member_id], *argv],
            input=stdin, capture_output=True, encoding="utf-8", timeout=60, cwd=ROOT,
            env={**os.environ, "PYTHONPATH": str(ROOT), "HOME": str(self.folder), "PARLOR_ROOM_HOME": ""})
        return done.returncode, done.stdout, done.stderr

    def answer(self, member_id):
        """The `read` answer as the command gets it, without the fields that belong to every answer."""
        answer = cli.call(cli.load_member(self.member_files[member_id]), "read", after=None, limit=20)
        return {key: value for key, value in answer.items() if key not in ("id", "ok", "pinned_kind")}

    # What the room stored.

    def messages(self):
        with store.transaction("desk") as tx:
            return store.latest(tx, 100)

    def trigger(self):
        """The one row of `reply_triggers`."""
        with store.transaction("desk") as tx:
            (row,) = [dict(row) for row in tx.execute("SELECT * FROM reply_triggers")]
        return row

    def test_one_ask_from_the_first_read_to_the_repeated_reply(self):
        self.assertEqual(self.asked.seq, 1)

        # `read` prints the ask with its trigger.
        status, out, err = self.command("claude-a", "read")
        self.assertEqual((status, err), (0, ""))
        found = re.search(r"asks you: trigger ([0-9a-f]{32})$", out, re.MULTILINE)
        self.assertIsNotNone(found, out)
        trigger, key = found[1], cli.action_key(found[1])
        header = cli.LOCAL_HEADER.format(label="Desk").replace("working TRIGGER", "working TRIGGER --room desk")
        image = '  | (image 4x3 image/png 1 KiB: run "parlor-room member image 1 --room desk")\n'
        self.assertEqual(out, f"{header}\nYou are @reviewer.\n[1] operator, local room | {STAMP} | asks you: trigger {trigger}\n"
                              f"      action key {key}\n"
                              f'      answer with "parlor-room member post {trigger} --room desk"\n  | {ASK}\n{image}'
                              'When you have read this: "parlor-room member ack 1 --room desk".\n')
        row = self.trigger()
        self.assertEqual({name: row[name] for name in ("trigger_id", "member_id", "trigger_seq", "source", "state")},
                         {"trigger_id": trigger, "member_id": "claude-a", "trigger_seq": 1, "source": "mention",
                          "state": "open"})

        # `working` is stored with `for_seq` and leaves the trigger open.
        self.assertEqual(self.command("claude-a", "working", trigger),
                         (0, "Acknowledged as 2; the trigger stays open for your final reply.\n", ""))
        line = self.messages()[-1]
        self.assertEqual({name: line[name] for name in ("seq", "sender_id", "sender_role", "kind", "body", "for_seq",
                                                        "trigger_id")},
                         {"seq": 2, "sender_id": "claude-a", "sender_role": "agent", "kind": "working",
                          "body": "On it.", "for_seq": 1, "trigger_id": None})
        row = self.trigger()
        self.assertEqual((row["state"], row["working_at"]), ("open", NOW))

        # `post` is stored once and uses the trigger; the same command again gives the stored reply.
        post = ("post", trigger, "--uncertain", key, "--ref", "mail:t-4821a")
        self.assertEqual(self.command("claude-a", *post, stdin=REPLY + "\n"), (0, "Posted as 3.\n", ""))
        stored, used = self.messages(), self.trigger()
        self.assertEqual((used["state"], used["client_msg_id"]), ("consumed", cli.reply_id(trigger)))
        self.assertEqual(self.command("claude-a", *post, stdin=REPLY + "\n"), (0, "Posted as 3.\n", ""))
        self.assertEqual((self.messages(), self.trigger()), (stored, used))
        self.assertEqual([message["seq"] for message in stored], [1, 2, 3])
        self.assertEqual({name: stored[-1][name] for name in ("sender_id", "sender_role", "kind", "body", "trigger_id",
                                                              "for_seq", "outcome", "outcome_key", "ref_kind",
                                                              "ref_id")},
                         {"sender_id": "claude-a", "sender_role": "agent", "kind": "message", "body": REPLY,
                          "trigger_id": trigger, "for_seq": 1, "outcome": "uncertain", "outcome_key": key,
                          "ref_kind": "mail", "ref_id": "t-4821a"})

        # The second member reads the three lines, each with its mark, and is asked nothing. The person's one is new to it.
        self.assertEqual(self.command("planner-b", "read"), (0, (
            f"{header}\nYou are @planner-b.\n{cli.PERSON_LINE.format(numbers='[1]')}\n[1] operator, local room | {STAMP}\n  | {ASK}\n{image}"
            f"[2] agent @reviewer, working on 1 | {STAMP}\n  | On it.\n"
            f"[3] agent @reviewer | {STAMP}\n  | {REPLY}\n"
            f"  | (reference mail:t-4821a)\n  | (outcome uncertain: action key {key})\n"
            'When you have read this: "parlor-room member ack 3 --room desk".\n'), ""))

        # The controller was told of the ask and of the reply: not of the acknowledgement, and not of the repeat.
        self.assertEqual(self.wake.considered, [("desk", 1), ("desk", 3)])

    def test_the_read_answers_have_the_keys_and_the_types_of_the_fixture(self):
        # The fixture is one answer with a trigger and two lines of another member. Here the member that is asked
        # gets the trigger, and the other member gets the two lines; the part that is missing is the fixture's.
        first = self.answer("claude-a")
        self.assertEqual(first["items"], [])
        self.assertEqual(first["notes"], [])
        self.assertEqual(shape({**first, "items": READ["items"], "notes": READ["notes"]}), shape(READ))
        self.assertEqual(first["you"], {"id": "claude-a", "handle": "reviewer"})
        self.assertEqual((first["room"], first["policy"]), (READ["room"], READ["policy"]))
        self.assertEqual((first["acked_through"], first["unread"], first["more"]), (0, 1, False))
        (ask,) = first["triggers"]
        self.assertEqual((ask["ask"], ask["standing"], ask["mentions_you"]), ("mention", "local", True))

        trigger = ask["trigger"]
        self.assertEqual(self.command("claude-a", "working", trigger)[0], 0)
        self.assertEqual(self.command("claude-a", "post", trigger, "--uncertain", cli.action_key(trigger),
                                      "--ref", "mail:t-4821a", stdin=REPLY)[0], 0)

        self.assertEqual(self.command("claude-a", "note", "--to", "planner-b", stdin=READ["notes"][0]["body"]), (0, "", ""))

        second = self.answer("planner-b")
        # The message asked the first member only. The fixture is from before this key, and the first answer has none.
        self.assertEqual(second.pop("person_new"), [1])
        self.assertEqual((second["triggers"], len(second["items"])), ([], 3))
        # Only the reply names the ask that it answers. The fixture is a reader's answer from before that key.
        self.assertEqual([item.pop("in_reply_to", None) for item in second["items"]], [None, None, ask["msg_id"]])
        self.assertEqual(shape({**second, "items": second["items"][1:], "triggers": READ["triggers"]}), shape(READ))
        self.assertEqual((second["notes"][0]["from"], second["notes"][0]["to"]), ("reviewer", "planner-b"))
        self.assertEqual(second["you"], READ["you"])
        self.assertEqual(second["room_generation"], first["room_generation"])
        # The operator's message is the same item for both, without the trigger of the first member.
        self.assertEqual(second["items"][0], {
            **{name: value for name, value in ask.items() if name not in ("trigger", "ask")}, "mentions_you": False})

    def test_a_trigger_takes_one_text_of_its_own_member(self):
        refused = (1, "", "parlor-room: refused: 409 trigger_consumed\n")
        trigger = self.trigger()["trigger_id"]
        self.assertEqual(self.command("planner-b", "post", trigger, stdin=REPLY), refused)
        self.assertEqual((self.trigger()["state"], len(self.messages())), ("open", 1))

        self.assertEqual(self.command("claude-a", "post", trigger, stdin=REPLY), (0, "Posted as 2.\n", ""))
        self.assertEqual(self.command("claude-a", "post", trigger, stdin="Another text."), refused)
        self.assertEqual(self.command("claude-a", "working", trigger), refused)
        self.assertEqual([message["body"] for message in self.messages()], [ASK, REPLY])


if __name__ == "__main__":
    unittest.main()
