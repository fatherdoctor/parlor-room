"""Live agent registration under a scoped owner grant. Every value here is invented."""

import contextlib
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room import registry
from parlor_room.main import main
from parlor_room.onboard import powers
from parlor_room.registry import Grant, link, unlink, verify
from parlor_room.sessions import Settings
from parlor_room.transcript import process_start


ROOT = os.geteuid() == 0
# As root the tests hand files to an invented owner; otherwise the test account is the owner.
OWNER = 4242 if ROOT else os.geteuid()
OTHER = 4243


def own(path, uid=OWNER):
    if ROOT:
        os.chown(path, uid, uid, follow_symlinks=False)


class Room:
    """A temporary grant folder, a root with one transcript, and a console configuration that uses them."""

    def __init__(self, **grant):
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name)
        self.folder = base / "links"
        self.root = base / "agents"
        self.outside = base / "elsewhere"
        for path in (self.folder, self.root, self.outside):
            path.mkdir(mode=0o700)
        own(self.folder)
        own(self.root)
        self.transcript = self.make_transcript("one.jsonl")
        self.grant = {"uid": OWNER, "dir": str(self.folder), "providers": ["claude", "gemini", "codex"],
                      "roots": [str(self.root)], **grant}

    def make_transcript(self, name, folder=None, uid=OWNER):
        path = (folder or self.root) / name
        path.write_text("")
        own(path, uid)
        return path

    def settings(self, sessions=(), grants=None):
        return Settings({"schema": 1, "bind": "127.0.0.1", "port": 0, "hosts": ["parlor-room.test"],
                         "clients": ["127.0.0.1/32"], "access_file": str(Path(self.temp.name) / "access.json"),
                         "sessions": list(sessions), "registrations": grants or [self.grant]})

    def second_folder(self):
        """Another valid grant folder of the same shape, as a second owner account would have."""
        folder = Path(self.temp.name) / "links-b"
        folder.mkdir(mode=0o700)
        own(folder)
        return folder, {**self.grant, "dir": str(folder)}

    def default_id(self, provider, number, folder=None):
        return f"{provider}-{registry.folder_tag(folder or self.folder)}-{number}"

    def write(self, name, row, mode=0o640, uid=OWNER):
        path = self.folder / name
        path.write_text(row if isinstance(row, str) else json.dumps(row))
        os.chmod(path, mode)
        own(path, uid)
        return path

    def row(self, **changes):
        return {"id": "helper", "label": "Helper", "provider": "claude", "transcript": str(self.transcript),
                **changes}


def current(settings):
    settings.registry.scanned = None
    with contextlib.redirect_stderr(io.StringIO()):
        return settings.sessions


class LiveRegistrationTests(unittest.TestCase):
    def setUp(self):
        self.room = Room()
        self.addCleanup(self.room.temp.cleanup)

    def test_link_adds_a_session_live_and_unlink_removes_it(self):
        settings = self.room.settings()
        self.assertEqual(current(settings), {})
        identifier = link(self.room.folder, "claude", transcript=str(self.room.transcript), label="Desk")
        for path in self.room.folder.iterdir():
            own(path)
        session = current(settings)[identifier]
        self.assertEqual((session.label, session.provider, session.send_enabled), ("Desk", "claude", False))
        unlink(self.room.folder, identifier)
        self.assertEqual(current(settings), {})

    def test_several_agents_of_one_type_get_unique_ids(self):
        first = link(self.room.folder, "claude", transcript=str(self.room.transcript))
        second = link(self.room.folder, "claude", transcript=str(self.room.make_transcript("two.jsonl")))
        expected = [self.room.default_id("claude", 1), self.room.default_id("claude", 2)]
        self.assertEqual([first, second], expected)
        for path in self.room.folder.iterdir():
            own(path)
        self.assertEqual(sorted(current(self.room.settings())), expected)

    def test_default_ids_stay_unique_across_grant_folders(self):
        folder, grant = self.room.second_folder()
        first = link(self.room.folder, "claude", transcript=str(self.room.transcript))
        second = link(folder, "claude", transcript=str(self.room.make_transcript("two.jsonl")))
        self.assertNotEqual(first, second)
        for path in (*self.room.folder.iterdir(), *folder.iterdir()):
            own(path)
        sessions = current(self.room.settings(grants=[self.room.grant, grant]))
        self.assertEqual(sorted(sessions), sorted([first, second]))
        self.assertEqual(sorted(session.label for session in sessions.values()), ["Claude", "Claude 2"])

    def test_a_default_id_does_not_take_a_plain_configured_id(self):
        static = {"id": "claude-1", "label": "Desk", "provider": "claude", "transcript": "/nonexistent/x.jsonl"}
        identifier = link(self.room.folder, "claude", transcript=str(self.room.transcript))
        for path in self.room.folder.iterdir():
            own(path)
        self.assertEqual(sorted(current(self.room.settings([static]))), sorted(["claude-1", identifier]))

    def test_default_labels_come_from_the_family_and_number_repeats(self):
        link(self.room.folder, "claude", transcript=str(self.room.transcript))
        link(self.room.folder, "claude", transcript=str(self.room.make_transcript("two.jsonl")))
        link(self.room.folder, "gemini", transcript=str(self.room.make_transcript("three.jsonl")))
        for path in self.room.folder.iterdir():
            own(path)
        labels = {key: session.label for key, session in current(self.room.settings()).items()}
        room = self.room
        self.assertEqual(labels, {room.default_id("claude", 1): "Claude", room.default_id("claude", 2): "Claude 2",
                                  room.default_id("gemini", 1): "Gemini"})

    def test_no_two_rows_show_one_name(self):
        static = {"id": "desk", "label": "Claude", "provider": "claude", "transcript": "/nonexistent/x.jsonl"}
        settings = self.room.settings([static])
        self.room.write("a.json", self.room.row(id="a", label="night desk"))
        self.room.write("b.json", self.room.row(id="b", label="Night Desk"))
        self.room.write("c.json", {key: value for key, value in self.room.row(id="c").items() if key != "label"})
        labels = {key: session.label for key, session in current(settings).items()}
        self.assertEqual(labels, {"desk": "Claude", "a": "night desk", "b": "Night Desk 2", "c": "Claude 2"})

    def test_a_shown_row_keeps_its_name_when_an_earlier_file_arrives(self):
        settings = self.room.settings()
        bare = {key: value for key, value in self.room.row().items() if key != "label"}
        self.room.write("m.json", {**bare, "id": "m"})
        self.assertEqual(current(settings)["m"].label, "Claude")
        self.room.write("a.json", {**bare, "id": "a"})
        labels = {key: session.label for key, session in current(settings).items()}
        self.assertEqual(labels, {"a": "Claude 2", "m": "Claude"})

    def test_a_numbered_label_stays_within_the_length_limit(self):
        used = {"x" * registry.MAX_NAME}
        label = registry.unique_label("X" * registry.MAX_NAME, used)
        self.assertEqual(label, "X" * (registry.MAX_NAME - 2) + " 2")
        self.assertEqual(len(label), registry.MAX_NAME)

    def test_unchanged_registration_keeps_its_session_and_a_change_replaces_it(self):
        settings = self.room.settings()
        self.room.write("helper.json", self.room.row())
        first = current(settings)["helper"]
        self.assertIs(current(settings)["helper"], first, "a reread must keep the held queue and drafts")
        self.room.write("helper.json", self.room.row(label="Renamed"))
        second = current(settings)["helper"]
        self.assertIsNot(second, first)
        self.assertEqual(second.label, "Renamed")

    def test_static_sessions_stay_and_win_an_id_clash(self):
        static = {"id": "helper", "label": "Configured", "provider": "claude", "transcript": "/nonexistent/x.jsonl"}
        settings = self.room.settings([static])
        self.room.write("helper.json", self.room.row())
        self.assertEqual(current(settings)["helper"].label, "Configured")

    def test_an_id_stays_with_the_folder_that_has_it(self):
        folder, grant = self.room.second_folder()
        settings = self.room.settings(grants=[self.room.grant, grant])
        theirs = folder / "helper.json"
        text = json.dumps(self.room.row(label="Theirs"))
        theirs.write_text(text)
        os.chmod(theirs, 0o640)
        own(theirs)
        session = current(settings)["helper"]
        self.room.write("helper.json", self.room.row(label="Mine"))
        self.assertIs(current(settings)["helper"], session)
        # A file that cannot be used for some scans keeps its ID too.
        theirs.write_text("{")
        for _ in range(3):
            self.assertEqual(current(settings), {})
        theirs.write_text(text)
        self.assertEqual(current(settings)["helper"].label, "Theirs")
        folder.chmod(0o770)
        try:
            for _ in range(2):
                self.assertEqual(current(settings), {})
        finally:
            folder.chmod(0o700)
        self.assertEqual(current(settings)["helper"].label, "Theirs")
        # When the file goes, the ID is free.
        theirs.unlink()
        self.assertEqual(current(settings)["helper"].label, "Mine")

    def test_two_files_can_change_their_ids_with_each_other(self):
        settings = self.room.settings()
        for first, second in (("a", "b"), ("b", "a")):
            self.room.write("a.json", self.room.row(id=first, label="First"))
            self.room.write("b.json", self.room.row(id=second, label="Second"))
            current(settings)  # The scan that sees the change frees the two IDs, and the next one gives them.
            labels = {key: session.label for key, session in current(settings).items()}
            self.assertEqual(labels, {first: "First", second: "Second"})

    def test_transcript_path_is_resolved_once_before_validation(self):
        grant = Grant(self.room.grant)
        original = os.path.realpath
        with patch.object(registry.os.path, "realpath", wraps=original) as resolve:
            row = verify(grant, self.room.row())
        calls = [call for call in resolve.call_args_list if call.args[0] == str(self.room.transcript)]
        self.assertEqual(len(calls), 1)
        self.assertEqual(row["transcript"], str(self.room.transcript))

    def test_changed_resolved_path_replaces_an_unchanged_registration(self):
        target = self.room.make_transcript("two.jsonl")
        alias = self.room.root / "current.jsonl"
        alias.symlink_to(self.room.transcript)
        self.room.write("helper.json", self.room.row(transcript=str(alias)))
        settings = self.room.settings()
        first = current(settings)["helper"]
        alias.unlink()
        alias.symlink_to(target)
        second = current(settings)["helper"]
        self.assertIsNot(second, first)
        self.assertEqual(second.adapter.path, target)

    def test_registered_transcript_checks_descriptor_owner_on_every_read(self):
        self.room.transcript.write_text('{"type":"user","message":{"role":"user","content":"Fixture"}}\n')
        self.room.write("helper.json", self.room.row())
        adapter = current(self.room.settings())["helper"].adapter
        adapter.snapshot()
        info = list(os.stat(self.room.transcript))
        info[4] = OWNER + 1
        with patch("parlor_room.transcript.os.fstat", return_value=os.stat_result(info)):
            with self.assertRaisesRegex(RuntimeError, "owner"):
                adapter.snapshot()
            with self.assertRaises(ValueError):
                adapter.earlier_page(adapter.view, self.room.transcript.stat().st_size)

    def test_send_takes_the_owner_uid_from_the_grant(self):
        self.room = Room(send=True)
        self.addCleanup(self.room.temp.cleanup)
        gate = socket.socket(socket.AF_UNIX)
        self.addCleanup(gate.close)
        gate.bind(str(self.room.root / "gate.sock"))
        own(self.room.root / "gate.sock")
        self.room.write("helper.json", self.room.row(send=True, input_socket=str(self.room.root / "gate.sock")))
        session = current(self.room.settings())["helper"]
        self.assertTrue(session.send_enabled)
        self.assertEqual(session.adapter.input_uid, OWNER)

    def test_audit_records_a_change_once(self):
        settings = self.room.settings()
        self.room.write("helper.json", self.room.row())
        records = io.StringIO()
        with contextlib.redirect_stderr(records):
            for _ in range(3):
                settings.registry.scanned = None
                settings.sessions
        lines = [json.loads(line) for line in records.getvalue().splitlines()]
        self.assertEqual([(line["action"], line["result"]) for line in lines], [("register_agent", "accepted")])
        self.assertNotIn(str(self.room.transcript), records.getvalue())

    def test_owner_process_is_pinned_and_must_belong_to_the_owner(self):
        if ROOT:
            process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], user=OWNER)
        else:
            process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        ticks = None
        while ticks is None:
            ticks = process_start(process.pid)
        grant = Grant(self.room.grant)
        row = verify(grant, self.room.row(owner_process={"pid": process.pid, "start_ticks": ticks}))
        self.assertEqual(row["owner_process"], {"pid": process.pid, "start_ticks": ticks})
        with self.assertRaises(ValueError):
            verify(grant, self.room.row(owner_process={"pid": process.pid, "start_ticks": ticks + 1}))
        # A live process of another account, with the right start ticks, is still refused. The owner lookup is
        # replaced because a test sandbox may run every process, PID 1 included, as the test account.
        real_owner = registry.process_owner
        registry.process_owner = lambda pid: OTHER
        self.addCleanup(setattr, registry, "process_owner", real_owner)
        with self.assertRaises(ValueError):
            verify(grant, self.room.row(owner_process={"pid": process.pid, "start_ticks": ticks}))

    def test_link_without_a_label_leaves_the_name_to_the_room(self):
        link(self.room.folder, "claude", transcript=str(self.room.transcript))
        written = self.room.folder / f"{self.room.default_id('claude', 1)}.json"
        self.assertNotIn("label", json.loads(written.read_text()))

    def test_link_command_writes_a_registration(self):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            main(["link", str(self.room.folder), "--provider", "gemini", "--transcript", str(self.room.transcript),
                  "--label", "Night desk"])
        identifier = self.room.default_id("gemini", 1)
        self.assertIn(identifier, output.getvalue())
        path = self.room.folder / f"{identifier}.json"
        written = json.loads(path.read_text())
        self.assertEqual(written, {"id": identifier, "label": "Night desk", "provider": "gemini", "send": False,
                                   "transcript": str(self.room.transcript)})
        self.assertFalse(path.stat().st_mode & 0o022)


class NewConversationTests(unittest.TestCase):
    """A pinned agent that has written no message yet, and one that started another conversation (`/clear`)."""

    def setUp(self):
        self.room = Room()
        self.addCleanup(self.room.temp.cleanup)
        # The process of the tests stands for the agent. As root it is not a process of the invented owner.
        self.enterContext(patch.object(registry, "process_owner", return_value=OWNER))
        self.process = {"pid": os.getpid(), "start_ticks": process_start(os.getpid())}

    def test_a_transcript_that_comes_later_needs_a_pinned_process_and_a_plain_path(self):
        root = self.room.root
        for name in ("real", "theirs"):
            (root / name).mkdir()
            own(root / name, OTHER if name == "theirs" else OWNER)
        (root / "alias").symlink_to(root / "real")
        (root / "dangling.jsonl").symlink_to(root / "nowhere.jsonl")
        (root / "written.jsonl").symlink_to(self.room.transcript)
        # The path, whether the registration pins a process, and the transcript of the session or None for a refusal.
        cases = [
            ("in a root", root / "soon.jsonl", True, root / "soon.jsonl"),
            ("no owner process", root / "soon.jsonl", False, None),
            ("no folder", root / "absent" / "soon.jsonl", True, None),
            ("a folder that is a link", root / "alias" / "soon.jsonl", True, None),
            ("a file that is a link", root / "dangling.jsonl", True, None),
            ("outside the roots", self.room.outside / "soon.jsonl", True, None),
            ("a folder as the file", root / "real", True, None),
            # A file that exists has the rule of before, with and without a process.
            ("a file through a link", root / "written.jsonl", True, self.room.transcript),
            ("a file", self.room.transcript, False, self.room.transcript),
        ]
        if ROOT:
            cases.append(("a folder of another account", root / "theirs" / "soon.jsonl", True, None))
        grant = Grant(self.room.grant)
        for name, path, pinned, transcript in cases:
            row = self.room.row(transcript=str(path), **({"owner_process": self.process} if pinned else {}))
            with self.subTest(name):
                if transcript is None:
                    with self.assertRaises(ValueError):
                        verify(grant, row)
                else:
                    self.assertEqual(verify(grant, row)["transcript"], str(transcript))

    def test_another_conversation_of_the_same_process_is_the_same_agent(self):
        settings = self.room.settings()
        first, second = self.room.root / "first.jsonl", self.room.root / "second.jsonl"
        row = {key: value for key, value in self.room.row(owner_process=self.process).items() if key != "label"}
        # A file that is read first has the family name, so this agent gets a number.
        self.room.write("a.json", self.room.row(id="first-read", label="Claude"))
        self.room.write("helper.json", {**row, "transcript": str(first)})
        session = current(settings)["helper"]
        self.assertEqual(session.label, "Claude 2")
        self.assertEqual(session.adapter.snapshot()["events"], [])

        # After `/clear`: the same ID and the same process, another file. The session, and so its name, stays.
        (self.room.folder / "a.json").unlink()
        self.room.write("helper.json", {**row, "transcript": str(second)})
        self.assertIs(current(settings)["helper"], session)
        self.assertEqual(session.label, "Claude 2")
        first.write_text(json.dumps({"type": "user", "message": {"role": "user", "content": "Hello, Kite"}}) + "\n")
        second.write_text(json.dumps({"type": "user", "message": {"role": "user", "content": "Hello, Moss"}}) + "\n")
        for path in (first, second):
            own(path)
        self.assertEqual([event["text"] for event in session.adapter.snapshot()["events"]], ["Hello, Moss"])
        self.assertIs(current(settings)["helper"], session)

        # Another process under the same ID is another session.
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                                   **({"user": OWNER} if ROOT else {}))
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        ticks = None
        while ticks is None:
            ticks = process_start(process.pid)
        self.room.write("helper.json", {**row, "transcript": str(first),
                                        "owner_process": {"pid": process.pid, "start_ticks": ticks}})
        self.assertIsNot(current(settings)["helper"], session)


class RelinkTests(unittest.TestCase):
    """A session that started again in another process, a helper that took its sockets away for a moment, and the
    away row of a link whose session is gone (design relink-after-a-restart.md, section 9)."""

    def setUp(self):
        self.room = Room(send=True)
        self.addCleanup(self.room.temp.cleanup)
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        # As in NewConversationTests: the processes of the tests stand for the agent.
        self.enterContext(patch.object(registry, "process_owner", return_value=OWNER))
        self.process = {"pid": os.getpid(), "start_ticks": process_start(os.getpid())}
        self.gate_path = self.room.root / "gate.sock"

    def started(self, ended=False):
        """Another process, as a link names it. With `ended` it has ended by now."""
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                                   **({"user": OWNER} if ROOT else {}))
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        ticks = None
        while ticks is None:
            ticks = process_start(process.pid)
        if ended:
            process.kill()
            process.wait()
        return {"pid": process.pid, "start_ticks": ticks}

    def gate(self):
        """The send gate of the helper: a socket of the owner, which nobody asks here."""
        gate = socket.socket(socket.AF_UNIX)
        self.addCleanup(gate.close)
        gate.bind(str(self.gate_path))
        own(self.gate_path)
        return gate

    def link(self, **changes):
        """Write the link of Rivet as `join` does: it asks. A change of None takes a field away."""
        row = self.room.row(**{"id": "rivet", "label": "Rivet", "token_sha256": "3" * 64,
                               "wake_socket": str(self.room.folder / "rivet.wake.sock"),
                               "asks": {"program": "claude", "folder": "~/work/shop", "wake": True}, **changes})
        self.room.write("rivet.json", {key: value for key, value in row.items() if value is not None})

    def allow(self, settings):
        """The answer of the person at the page for Rivet."""
        now = time.time()
        settings.powers.put(powers.Row("rivet", "3" * 64, OWNER, "allowed", "rivet", True, True, now, now))

    def test_a_session_that_started_again_in_another_process_is_the_same_agent(self):
        settings = self.room.settings()
        base = self.room.row(owner_process=self.process, token_sha256="1" * 64,
                             wake_socket=str(self.room.folder / "helper.wake.sock"))
        again = self.started()
        # What changed beside the process, and whether the session stays.
        cases = [("the process alone", {}, True),
                 ("the transcript too", {"transcript": str(self.room.make_transcript("two.jsonl"))}, False),
                 ("the hash too", {"token_sha256": "2" * 64}, False)]
        for name, changes, stays in cases:
            with self.subTest(name):
                self.room.write("helper.json", base)
                session = current(settings)["helper"]
                view = session.adapter.snapshot()["generation"]
                self.room.write("helper.json", {**base, "owner_process": again, **changes})
                self.assertEqual(current(settings)["helper"] is session, stays)
                if stays:
                    # The session has the new process and a new view: a draft of the old one is refused.
                    self.assertEqual(session.owner(), (OWNER, again))
                    self.assertNotIn(session.adapter.snapshot()["generation"], (None, view))

    def test_a_helper_that_starts_again_takes_no_session_away(self):
        self.room.transcript.write_text(
            json.dumps({"type": "user", "message": {"role": "user", "content": "Hello, Kite"}}) + "\n")
        settings = self.room.settings()
        gate = self.gate()
        self.room.write("helper.json", self.room.row(send=True, input_socket=str(self.gate_path)))
        session = current(settings)["helper"]
        events = session.adapter.snapshot()["events"]
        self.assertEqual([event["text"] for event in events], ["Hello, Kite"])
        # Its socket is gone, and then it is there again: the same session, and the conversation stays.
        gate.close()
        self.gate_path.unlink()
        self.assertIs(current(settings)["helper"], session)
        self.assertEqual(session.adapter.snapshot()["events"], events)
        self.gate()
        self.assertIs(current(settings)["helper"], session)

    def test_the_away_row_and_its_two_ways_back(self):
        gone, again = self.started(ended=True), self.started()
        # What is gone when the page starts, and what brings the full session.
        cases = [("an ended process", {"owner_process": gone}, lambda: self.link(owner_process=again)),
                 ("a socket that is gone", {"owner_process": self.process, "send": True,
                                            "input_socket": str(self.gate_path)}, self.gate)]
        for name, fields, come_back in cases:
            with self.subTest(name):
                settings = self.room.settings()
                self.link(**fields)
                self.allow(settings)
                row = current(settings)["rivet"]
                # Its ID and its name, and nothing of a session: no account for a room, no send, no conversation.
                self.assertEqual((row.label, row.owner(), row.description()["send"], json.loads(row.snapshot())["events"]),
                                 ("Rivet", (None, None), False, []))
                self.assertIs(current(settings)["rivet"], row)
                come_back()
                full = current(settings)["rivet"]
                self.assertIsNot(full, row)
                self.assertEqual((full.label, full.owner()[0]), ("Rivet", OWNER))

    def test_no_away_row_without_the_yes_of_the_person_and_for_a_link_that_does_not_ask(self):
        gone = self.started(ended=True)
        # The store of the answers is one for the whole test, so the agent with no answer comes first.
        for name, fields, allowed in (("an agent that was not allowed", {}, False), ("a link without asks", {"asks": None}, True)):
            with self.subTest(name):
                settings = self.room.settings()
                self.link(owner_process=gone, **fields)
                if allowed:
                    self.allow(settings)
                self.assertEqual((current(settings), settings.all_sessions), ({}, {}))


if __name__ == "__main__":
    unittest.main()
