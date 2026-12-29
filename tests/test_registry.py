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
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import registry
from parlor_room.main import main
from parlor_room.onboard import attend, powers
from parlor_room.registry import Grant, link, parse_grants, unlink, verify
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


class HostileRegistrationTests(unittest.TestCase):
    """Each file here must be refused: the room lists nothing, and keeps serving."""

    def setUp(self):
        self.room = Room()
        self.addCleanup(self.room.temp.cleanup)

    def refused(self, row, name="helper.json", **write):
        settings = self.room.settings()
        self.room.write(name, row, **write)
        self.assertEqual(current(settings), {})

    def test_fields_a_file_may_not_set(self):
        for extra in ({"input_uid": OWNER}, {"owner_uid": OWNER}, {"approvals": True}, {"socket": "/x"},
                      {"thread": "t"}, {"read_socket": str(self.room.root / "r.sock")}):
            with self.subTest(extra=extra):
                self.refused(self.room.row(**extra))

    def test_values_outside_the_grant(self):
        outside = self.room.make_transcript("x.jsonl", self.room.outside)
        link_out = self.room.root / "link.jsonl"
        link_out.symlink_to(outside)
        rows = [self.room.row(provider="codex"), self.room.row(provider="shell"),
                self.room.row(send=True), self.room.row(transcript=str(outside)),
                self.room.row(transcript=str(link_out)), self.room.row(transcript="agents/one.jsonl"),
                self.room.row(transcript=str(self.room.root / "missing.jsonl")),
                self.room.row(transcript=str(self.room.root)),
                self.room.row(input_socket=str(self.room.root / "gate.sock")),
                self.room.row(owner_process={"pid": 1}), self.room.row(owner_process={"pid": -1, "start_ticks": 1})]
        for row in rows:
            with self.subTest(row=row):
                self.refused(row)

    def test_values_of_the_wrong_json_type(self):
        for changes in ({"provider": []}, {"provider": {}}, {"provider": 7}, {"provider": None},
                        {"send": []}, {"transcript": []}, {"transcript": {}}, {"owner_process": []},
                        {"owner_process": {"pid": [], "start_ticks": 1}}, {"owner_process": {"pid": True,
                                                                                            "start_ticks": 1}}):
            with self.subTest(changes=changes):
                self.refused(self.room.row(**changes))

    def test_one_malformed_file_does_not_stop_other_grants(self):
        folder, grant = self.room.second_folder()
        self.room.write("bad.json", self.room.row(id="bad", provider=[]))
        good = folder / "good.json"
        good.write_text(json.dumps(self.room.row(id="good")))
        os.chmod(good, 0o640)
        own(good)
        self.assertEqual(list(current(self.room.settings(grants=[self.room.grant, grant]))), ["good"])

    def test_send_needs_the_grant_even_with_a_live_gate(self):
        gate = socket.socket(socket.AF_UNIX)
        self.addCleanup(gate.close)
        gate.bind(str(self.room.root / "gate.sock"))
        own(self.room.root / "gate.sock")
        self.refused(self.room.row(send=True, input_socket=str(self.room.root / "gate.sock")))

    def test_approvals_need_sends_and_a_claude_or_gemini_session(self):
        gate = socket.socket(socket.AF_UNIX)
        self.addCleanup(gate.close)
        gate.bind(str(self.room.root / "gate.sock"))
        own(self.room.root / "gate.sock")
        grant = Grant({**self.room.grant, "send": True})
        sends = {"send": True, "input_socket": str(self.room.root / "gate.sock")}
        # What the link says, and what the session row says: True, no key, or None for a refusal.
        cases = [("on", {**sends, "approvals": True}, True),
                 ("off", {**sends, "approvals": False}, "absent"),
                 ("absent", sends, "absent"),
                 ("off with no sends", {"approvals": False}, "absent"),
                 ("no sends", {"approvals": True}, None),
                 ("sends off", {"send": False, "approvals": True}, None),
                 ("Gemini with sends", {**sends, "provider": "gemini", "approvals": True}, True),
                 ("Gemini without sends", {"provider": "gemini", "send": False, "approvals": True}, None),
                 ("another provider", {"provider": "codex", "send": True,
                                       "read_socket": sends["input_socket"], "approvals": True}, None),
                 *((f"the word {value!r}", {**sends, "approvals": value}, None) for value in (1, 0, "yes", None, []))]
        for name, changes, expected in cases:
            with self.subTest(name):
                row = ({"id": "helper", **changes} if changes.get("provider") == "codex"
                       else self.room.row(**changes))
                if expected is None:
                    with self.assertRaises(ValueError):
                        verify(grant, row)
                else:
                    self.assertEqual(verify(grant, row).get("approvals", "absent"), expected)
        # A change of it is a new session.
        self.room.grant["send"] = True
        settings = self.room.settings()
        self.room.write("helper.json", self.room.row(**sends))
        first = current(settings)["helper"]
        self.room.write("helper.json", self.room.row(**sends, approvals=True))
        second = current(settings)["helper"]
        self.assertIsNot(second, first)
        self.assertIs(current(settings)["helper"], second)

    def test_renewed_gemini_link_registers_with_approvals(self):
        gate = socket.socket(socket.AF_UNIX)
        self.addCleanup(gate.close)
        endpoint = self.room.root / "gate.sock"
        gate.bind(str(endpoint))
        own(endpoint)
        self.room.grant["send"] = True
        target = self.room.write("helper.json", self.room.row(provider="gemini", send=True,
                                                            input_socket=str(endpoint)))
        helper = attend.Helper.__new__(attend.Helper)
        helper.id, helper.program = "helper", "agy"
        helper.folder, helper.told, helper.permissions = self.room.root, {"link": str(target)}, None
        attend.Helper.open_permissions(helper, SimpleNamespace(uid=OWNER, caller_uid=OWNER + 1))
        (helper.folder / attend.PERMISSIONS_MARK).touch()
        self.assertTrue(helper.renew_link())
        own(target)
        row = verify(Grant(self.room.grant), json.loads(target.read_text()))
        self.assertTrue(row["approvals"])
        self.assertTrue(current(self.room.settings())["helper"].approvals_enabled)

    def test_codex_takes_only_an_owner_read_socket(self):
        self.room.grant["providers"] = ["codex"]
        for row in ({"id": "c", "provider": "codex", "socket": "/x", "thread": "t"},
                    {"id": "c", "provider": "codex", "read_socket": str(self.room.root / "absent.sock")},
                    {"id": "c", "provider": "codex", "read_socket": str(self.room.root / "r.sock"),
                     "transcript": str(self.room.transcript)}):
            with self.subTest(row=row):
                self.refused(row)

    def test_bad_ids_and_labels(self):
        for changes in ({"id": " helper"}, {"id": ""}, {"id": "x" * 65}, {"id": 7}, {"label": ""},
                        {"label": "line\nbreak"}, {"label": "y" * 61}):
            with self.subTest(changes=changes):
                self.refused(self.room.row(**changes))

    def test_files_that_are_not_the_owners(self):
        for row, write in (("{not json", {}), ("[]", {}), (self.room.row(), {"mode": 0o662}),
                           (json.dumps(self.room.row()) + " " * registry.MAX_FILE, {})):
            with self.subTest(write=write, size=len(row)):
                self.refused(row, **write)
        if ROOT:
            self.refused(self.room.row(), uid=OTHER)
            other = self.room.make_transcript("theirs.jsonl", uid=OTHER)
            self.refused(self.room.row(transcript=str(other)))

    def test_a_linked_registration_file_is_refused(self):
        target = self.room.outside / "planted.json"
        target.write_text(json.dumps(self.room.row()))
        own(target)
        settings = self.room.settings()
        (self.room.folder / "helper.json").symlink_to(target)
        self.assertEqual(current(settings), {})

    def test_a_folder_named_like_a_registration_is_refused(self):
        settings = self.room.settings()
        self.room.write("helper.json", self.room.row())
        (self.room.folder / "a.json").mkdir()
        own(self.room.folder / "a.json")
        self.assertEqual(list(current(settings)), ["helper"])
        before = len(os.listdir("/proc/self/fd"))
        for _ in range(5):
            self.assertEqual(list(current(settings)), ["helper"])
        self.assertEqual(len(os.listdir("/proc/self/fd")), before, "each scan closes what it opened")

    def test_a_file_that_cannot_be_read_is_refused(self):
        settings = self.room.settings()
        self.room.write("helper.json", self.room.row())
        before = len(os.listdir("/proc/self/fd"))
        with patch.object(registry.os, "fdopen", side_effect=OSError("The disk does not answer")):
            self.assertEqual(current(settings), {})
        self.assertEqual(len(os.listdir("/proc/self/fd")), before)
        self.assertEqual(list(current(settings)), ["helper"])

    def test_file_names_outside_the_pattern_are_ignored(self):
        for name in (".helper.json", "helper.json.tmp", "helper", "he lper.json"):
            with self.subTest(name=name):
                self.refused(self.room.row(), name=name)
                (self.room.folder / name).unlink()

    def test_duplicate_ids_and_the_session_count(self):
        settings = self.room.settings()
        self.room.write("a.json", self.room.row())
        self.room.write("b.json", self.room.row())
        self.assertEqual(list(current(settings)), ["helper"])
        self.room.grant["max_sessions"] = 1
        settings = self.room.settings()
        self.room.write("b.json", self.room.row(id="second"))
        self.assertEqual(list(current(settings)), ["helper"])

    def test_a_folder_others_can_change_is_not_read(self):
        settings = self.room.settings()
        self.room.write("helper.json", self.room.row())
        os.chmod(self.room.folder, 0o770)
        self.assertEqual(current(settings), {})
        os.chmod(self.room.folder, 0o700)
        self.assertEqual(list(current(settings)), ["helper"])


class AsksTests(unittest.TestCase):
    """The field `asks` of a link that waits for the tap of the person at the page (design first-install.md, 4.1)."""

    def setUp(self):
        self.room = Room()
        self.addCleanup(self.room.temp.cleanup)

    def row(self, name="rivet", **changes):
        """A link as `join` writes it. A change of None takes a field away."""
        row = self.room.row(**{"id": name, "handle": "rivet", "token_sha256": f"{len(name):064x}",
                               "wake_socket": str(self.room.folder / f"{name}.wake.sock"),
                               "asks": {"program": "claude", "folder": "~/work/shop", "wake": True}, **changes})
        return {key: value for key, value in row.items() if value is not None}

    def test_each_field_has_its_rule_and_a_wrong_one_refuses_the_link(self):
        grant = Grant(self.room.grant)
        good = self.row()["asks"]
        for program in ("claude", "codex", "agy", "gemini"):
            with self.subTest(program=program):
                self.assertEqual(verify(grant, self.row(asks={**good, "program": program}))["asks"]["program"], program)
        longest = {"program": "claude", "folder": "x" * 200, "wake": False}
        self.assertEqual(verify(grant, self.row(asks=longest))["asks"], longest)
        bad = [{**good, "program": value} for value in ("shell", "Claude", "", 7, None, ["claude"])]
        bad += [{**good, "folder": value} for value in ("", "x" * 201, " ~", "a\nb", 7, None)]
        bad += [{**good, "wake": value} for value in ("yes", 1, 0, None)]
        bad += [{**good, "write": True}, {"program": "claude", "folder": "~"}, {}, "claude", [], True]
        for asks in bad:
            with self.subTest(asks=asks), self.assertRaises(ValueError):
                verify(grant, self.row(asks=asks))
        # The answer is kept by the hash of the link, so a link that asks holds the fields of the rooms.
        with self.assertRaises(ValueError):
            verify(grant, self.row(handle=None, token_sha256=None, wake_socket=None))

    def test_a_link_that_asks_only_suggests_its_handle(self):
        settings = self.room.settings()
        self.room.write("rivet.json", self.row())
        # Its file is read first, and the handle that it suggests still belongs to nobody.
        self.room.write("scout.json", self.row("scout", asks=None))
        current(settings)
        self.assertEqual(({name: member.handle for name, member in settings.registry.links.items()}, settings.registry.taken),
                         ({"rivet": None, "scout": "rivet"}, {}))
        # Until the person at the page allows it, it is in no list. The link that never asked is as before.
        self.assertEqual(list(current(settings)), ["scout"])


class GrantTests(unittest.TestCase):
    def test_refused_grants(self):
        good = {"uid": 4242, "dir": "/srv/links", "providers": ["claude"], "roots": ["/srv/agents"]}
        for changes in ({"uid": 0}, {"uid": "4242"}, {"uid": True}, {"dir": "links"}, {"providers": []},
                        {"providers": ["claude", "claude"]}, {"providers": ["shell"]}, {"roots": []},
                        {"roots": ["agents"]}, {"max_sessions": 0}, {"max_sessions": 17}, {"send": "yes"},
                        {"input_uid": 1}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                parse_grants([dict(good, **changes)])
        with self.assertRaises(ValueError):
            parse_grants([good, dict(good, uid=4243)])
        self.assertEqual(parse_grants(None), ())

    def test_link_refuses_unsafe_ids(self):
        with tempfile.TemporaryDirectory() as folder:
            for identifier in ("../escape", "a/b", "", ".hidden", "x" * 65):
                with self.subTest(identifier=identifier), self.assertRaises(ValueError):
                    link(folder, "claude", transcript="/x.jsonl", identifier=identifier)
            self.assertEqual(os.listdir(folder), [])


if __name__ == "__main__":
    unittest.main()
