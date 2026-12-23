"""The member socket over real local sockets, a real store and a real rate counter in a temporary folder.

The other room modules are the fakes of tests/room_fakes.py. The PID of a caller is the one the kernel gives. Its
UID is an invented one and the process table is an invented one too, so no test depends on the account or the
process tree that runs it; one class at the end reads the real ones. All rooms, members, tokens and messages are
invented, and every socket and file lies in a temporary folder.
"""

import contextlib
import hashlib
import io
import json
import os
import secrets
import socket
import stat
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import audit, terminal_owner
from parlor_room.local_socket import peer_identity, peer_uid
from parlor_room.messages import MAX_JSON, MAX_MESSAGE
from parlor_room.room import cli, members, pipeline, rate, store
from parlor_room.room.pipeline import Decision, Principal, Refusal
from parlor_room.site_config import Profile, RoomConfig, RoomLink, RoomMember

from room_fakes import NOW, FakeRoom

FIXTURES = Path(__file__).resolve().parent / "fixtures"
READ = json.loads((FIXTURES / "room_read.json").read_text("utf-8"))
SNAPSHOT = json.loads((FIXTURES / "room_snapshot.json").read_text("utf-8"))

OWNER_UID, RUNNER_UID, OTHER_UID = 4242, 4243, 4999
TOKEN_A, TOKEN_B, TOKEN_C = "a1" * 32, "b2" * 32, "c3" * 32
# Invented processes, with numbers above any real PID: the session, and the shell that runs the member command.
OWNER_PID, SHELL_PID, STRANGER_PID = 5_000_001, 5_000_002, 5_000_003
OWNER_TICKS, SHELL_TICKS, CALLER_TICKS = 700, 800, 900
ACTION_KEY = "k-" + "ca" * 16
AUTH_REFUSED = {"id": None, "ok": False, "code": 403, "error": "member_auth_refused", "retry_after": None}
PEER_RECORD = {"action": "member_auth", "result": "peer_refused", "room_id": "desk"}
NEEDS_PEER = unittest.skipUnless(hasattr(socket, "SO_PEERCRED"), "the member socket needs SO_PEERCRED")


def sha(token):
    return hashlib.sha256(token.encode()).hexdigest()


def refused(code, error, retry_after=None):
    """A refusal as `call` returns it."""
    return {"ok": False, "code": code, "error": error, "retry_after": retry_after}


def live(session="claude-a", token=TOKEN_A, **fields):
    return RoomMember(session, session, sha(token), **fields)


def runner(token=TOKEN_B, uid=RUNNER_UID):
    return RoomMember(None, "planner-b", sha(token), "/nonexistent/runner.sock", member_id="planner-b",
                      kind="runner", label="Planner", provider="codex", uid=uid)


class FakeSession:
    """What `members` reads of a session."""

    room_member_allowed = True

    def __init__(self, uid, process=None, label="Claude desk", provider="claude"):
        self.uid, self.process, self.label, self.provider = uid, process, label, provider
        self.working = False

    def working_now(self):
        if isinstance(self.working, Exception):
            raise self.working
        return self.working

    def owner(self):
        return self.uid, None if self.process is None else dict(self.process)


class ProcessTable:
    """An invented process table in the form of `terminal_owner.process_identity`: the caller is a child of a
    shell, and the shell is a child of the session's owner process."""

    def __init__(self):
        self.rows = {os.getpid(): (SHELL_PID, CALLER_TICKS), SHELL_PID: (OWNER_PID, SHELL_TICKS),
                     OWNER_PID: (1, OWNER_TICKS)}
        self.accounts = {}  # PID -> the UID that owns it, when it is not the session's owner
        self.lives = {}  # PID -> the number of looks that it still answers
        self.silent = False  # the host hides its process table
        self.looks = []

    def identity(self, pid, uid):
        self.looks.append(pid)
        if self.silent or uid != self.accounts.get(pid, OWNER_UID):
            return None
        if pid in self.lives:
            if self.lives[pid] <= 0:
                return None
            self.lives[pid] -= 1
        return self.rows.get(pid)


class RealStore:
    """The real store, with what the fakes need: the open transaction of this thread, and its list of changes to
    take back on a rollback."""

    def __init__(self):
        self.local = threading.local()

    def __getattr__(self, name):
        return getattr(store, name)

    @property
    def open(self):
        return getattr(self.local, "tx", None)

    @contextlib.contextmanager
    def transaction(self, room_id):
        with store.transaction(room_id) as tx:
            self.local.tx, tx.undo = tx, []
            try:
                yield tx
            except BaseException:
                for undo in reversed(tx.undo):
                    undo()
                raise
            finally:
                self.local.tx = None


@NEEDS_PEER
class MemberCase(unittest.TestCase):
    """One room with a live member and a runner member, served on a socket in a temporary folder."""

    invented_kernel = True

    def roster(self):
        return (live(wake_socket="/nonexistent/wake.sock", profile=Profile("Reviewer", "teal")), runner())

    def session_list(self):
        return {"claude-a": FakeSession(OWNER_UID, {"pid": OWNER_PID, "start_ticks": OWNER_TICKS})}

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.socket_path = self.folder / "desk.sock"
        self.sessions = self.session_list()
        self.room = RoomConfig("desk", "Desk", str(self.folder / "rooms" / "desk.sqlite3"), str(self.socket_path),
                               self.roster(),
                               links=(RoomLink("mail", "Mail thread", "https://mail.example.org/threads/{id}"),))
        self.table = ProcessTable()
        self.peer_uid = OWNER_UID
        self.fed = {key: READ[key] for key in members.FEED_KEYS}
        self.gates = FakeRoom()
        self.gates.store, self.gates.rate = RealStore(), rate
        self.gates.members.active_ids = {"claude-a", "planner-b", "gemini-b"}
        self.gates.fanout.feed, self.gates.fanout.ack = self.feed, self.ack
        stand_ins = [(store, "CLOCK", lambda: NOW), (audit, "_STRICT_FIELDS", True),
                     (pipeline, "real_gates", lambda: self.gates), (members, "POLL_SECONDS", 0.01),
                     (members.Site, "settings", SimpleNamespace(sessions=self.sessions))]
        if self.invented_kernel:
            kernel = members.peer_identity
            stand_ins += [(members, "peer_identity", lambda channel: (kernel(channel)[0], self.peer_uid)),
                          (terminal_owner, "process_identity", self.table.identity)]
        for owner, name, value in stand_ins:
            self.enterContext(patch.object(owner, name, value))
        self.addCleanup(store.configure, ())
        store.configure((self.room,))
        # The audit records go to standard error.
        self.log = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.serve()

    def serve(self):
        failure = []

        def run():
            try:
                members.serve("desk")
            except BaseException as error:
                failure.append(error)

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        self.wait_for(lambda: failure or "desk" in members.Listener.serving)
        if failure:
            self.fail(f"the member socket did not open: {failure[0]!r}")
        self.listener = members.Listener.serving["desk"]
        self.addCleanup(self.thread.join, 5)
        self.addCleanup(self.listener.stop)

    def wait_for(self, done, seconds=5):
        deadline = time.monotonic() + seconds
        while not done():
            if time.monotonic() > deadline:
                self.fail("the wait ended with nothing")
            time.sleep(0.005)

    # The fakes of `fanout.feed` and `fanout.ack`: the real ones are built to the fixture by their own task.

    def feed(self, tx, member_id, after_seq, limit):
        self.gates.fanout.called("feed", member_id, after_seq, limit, tx=tx)
        return dict(self.fed)

    def ack(self, tx, member_id, through_seq):
        self.gates.fanout.called("ack", member_id, through_seq, tx=tx)
        return {"acked_through": through_seq, "unread": 0}

    # The caller's side.

    def send(self, data):
        """Write bytes on a new connection; return every byte that came back before the room closed it."""
        received = bytearray()
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
            channel.settimeout(5)
            channel.connect(str(self.socket_path))
            try:
                channel.sendall(data)
            except (BrokenPipeError, ConnectionResetError):
                # The room refused before it read. Its answer can still be waiting.
                pass
            while True:
                try:
                    chunk = channel.recv(65536)
                except ConnectionResetError:
                    break
                if not chunk:
                    break
                received += chunk
        return bytes(received)

    def line(self, verb, token=TOKEN_A, request_id=None, **fields):
        request = {"id": request_id or secrets.token_hex(16), "verb": verb, "room": "desk", "token": token, **fields}
        return json.dumps(request).encode() + b"\n"

    def answer_of(self, data):
        """The one answer line of a connection, as an object. Nothing else came."""
        received = self.send(data)
        self.assertEqual((received.count(b"\n"), received[-1:]), (1, b"\n"), received)
        return json.loads(received)

    def call(self, verb, **fields):
        """One request; return its answer without the request ID, which must be the one that was sent."""
        request_id = fields.setdefault("request_id", secrets.token_hex(16))
        answer = self.answer_of(self.line(verb, **fields))
        self.assertEqual(answer.pop("id"), request_id)
        return answer

    def reset(self):
        self.gates.clear()
        self.log.seek(0)
        self.log.truncate()

    def records(self):
        rows = [json.loads(line) for line in self.log.getvalue().splitlines()]
        return [{key: value for key, value in row.items() if key != "time"} for row in rows]

    def charges(self):
        with store.transaction("desk") as tx:
            return [tuple(row) for row in tx.execute(
                "SELECT bucket, COUNT(*) FROM rate_buckets GROUP BY bucket ORDER BY bucket")]

    def messages(self):
        with store.transaction("desk") as tx:
            return store.latest(tx, 100)

    def assert_caller_refused(self, data=None, **fields):
        """The caller gets the one refusal and nothing else: one audit record, no gate, no charge, no message."""
        self.reset()
        self.assertEqual(self.answer_of(self.line("read", **fields) if data is None else data), AUTH_REFUSED)
        self.assertEqual(self.records(), [PEER_RECORD])
        self.assertEqual(self.gates.calls, [])
        self.assertEqual((self.charges(), self.messages()), ([], []))

    def assert_invalid(self, data, request_id=None):
        """`422 invalid_message` before any gate: no fake was called, nothing was charged, nothing was stored."""
        self.reset()
        self.assertEqual(self.answer_of(data), {"id": request_id, **refused(422, "invalid_message")})
        self.assertEqual(self.gates.calls, [])
        self.assertEqual((self.charges(), self.messages()), ([], []))
        self.assertEqual([(row["action"], row["result"]) for row in self.records()],
                         [("member_request", "invalid_message")])

    def trigger(self, member_id="claude-a", seq=412):
        return self.gates.triggers.add(member_id, seq)

    def as_runner(self):
        self.peer_uid = RUNNER_UID


class KernelTests(unittest.TestCase):
    @NEEDS_PEER
    def test_the_kernel_names_the_process_and_the_account(self):
        near, far = socket.socketpair()
        self.addCleanup(near.close)
        self.addCleanup(far.close)
        self.assertEqual(peer_identity(near), (os.getpid(), os.geteuid()))
        self.assertEqual(peer_identity(far)[1], peer_uid(far))


class ModuleTests(unittest.TestCase):
    def test_the_request_limits(self):
        self.assertEqual((members.CONNECTIONS, members.READ_SECONDS, members.REQUEST_LIMIT, members.REQUEST_WINDOW,
                          members.Identity.WALK_STEPS), (4, 0.5, 30, 60, 32))

    def test_the_socket_answer_of_a_refusal(self):
        self.assertEqual(members.refusal_answer("r1", Refusal(429, "rate_limited", 12)),
                         {"id": "r1", "ok": False, "code": 429, "error": "rate_limited", "retry_after": 12})

    def test_something_that_is_no_connection_is_no_member(self):
        with self.assertRaises(Refusal) as caught:
            members.principal(object())
        self.assertEqual((caught.exception.code, caught.exception.error), (403, "member_auth_refused"))


class IdentityTests(MemberCase):
    def test_a_caller_inside_the_session_tree_with_the_token_is_the_member(self):
        self.assertIs(self.call("read")["ok"], True)
        # Both ends of the walk were looked at twice.
        self.assertEqual(self.table.looks, [OWNER_PID, os.getpid(), SHELL_PID, OWNER_PID, os.getpid(), OWNER_PID])
        self.assertEqual(self.records(), [])

    def test_a_wrong_uid_is_refused(self):
        self.peer_uid = OTHER_UID
        self.assert_caller_refused()
        # Neither the token nor the process table was looked at.
        self.assertEqual(self.table.looks, [])

    def test_a_wrong_uid_is_refused_before_its_request_is_read(self):
        self.enterContext(patch.object(members, "READ_SECONDS", 30))
        self.peer_uid = OTHER_UID
        # The caller sends nothing. A room that waited for a line would answer nothing in the 5 seconds of `send`.
        self.assert_caller_refused(data=b"")

    def test_an_account_without_a_number_is_refused(self):
        for uid in (0, -1, None):
            with self.subTest(uid=uid):
                self.peer_uid = uid
                self.sessions["claude-a"].uid = uid
                self.assert_caller_refused()

    def test_a_wrong_token_is_refused(self):
        # The runner's token belongs to another account.
        for token in (TOKEN_C, TOKEN_B, TOKEN_A + "0", TOKEN_A[:-1], "", "x" * 513, "\u00e1" * 32, 7, None,
                      [TOKEN_A], sha(TOKEN_A)):
            with self.subTest(token=token):
                self.assert_caller_refused(token=token)
        self.assertEqual(self.table.looks, [])

    def test_a_request_without_a_token_is_refused(self):
        request = json.loads(self.line("read"))
        del request["token"]
        self.assert_caller_refused(data=json.dumps(request).encode() + b"\n")

    def test_a_line_that_cannot_be_read_names_nobody(self):
        whole = self.line("read")
        for name, data in (("no JSON", b"read\n"), ("no object", b'["read"]\n'), ("no line end", whole[:-1]),
                           ("not UTF-8", b'{"token": "\xff"}\n'), ("two lines", whole + whole)):
            with self.subTest(name):
                self.assert_caller_refused(data=data)

    def test_a_line_over_the_limit_reaches_no_gate(self):
        trigger = self.trigger()
        data = self.line("post", trigger=trigger, client_msg_id=cli.reply_id(trigger), body="x" * MAX_JSON)
        self.assert_caller_refused(data=data)
        self.assertEqual(self.gates.triggers.states[trigger], "open")

    def test_a_caller_that_sends_no_line_is_dropped_after_the_read_timeout(self):
        self.enterContext(patch.object(members, "READ_SECONDS", 0.05))
        started = time.monotonic()
        self.assert_caller_refused(data=b"")
        self.assertLess(time.monotonic() - started, 4)

    def test_a_caller_outside_the_owner_process_tree_is_refused(self):
        self.table.rows[os.getpid()] = (STRANGER_PID, CALLER_TICKS)
        self.table.rows[STRANGER_PID] = (1, 600)
        self.assert_caller_refused()
        self.assertIn(STRANGER_PID, self.table.looks)

    def test_a_process_of_another_account_on_the_way_is_refused(self):
        self.table.accounts[SHELL_PID] = OTHER_UID
        self.assert_caller_refused()

    def test_a_process_that_ends_during_the_walk_is_refused(self):
        # The number is how many looks the process still answers.
        for name, lives in (("the shell, before its look", {SHELL_PID: 0}),
                            ("the caller, after its first look", {os.getpid(): 1}),
                            ("the owner process, after its first look", {OWNER_PID: 1}),
                            ("the owner process, before the last look", {OWNER_PID: 2})):
            with self.subTest(name):
                self.table.lives = dict(lives)
                self.assert_caller_refused()
        self.table.lives = {}
        self.assertIs(self.call("read")["ok"], True)

    def test_a_pid_that_was_given_out_again_is_refused(self):
        rows = dict(self.table.rows)
        for name, pid, row in (("the owner process started at another time", OWNER_PID, (1, OWNER_TICKS + 1)),
                               ("a parent that started after its child", SHELL_PID, (OWNER_PID, CALLER_TICKS + 1))):
            with self.subTest(name):
                self.table.rows = {**rows, pid: row}
                self.assert_caller_refused()

    def test_a_process_table_that_gives_no_answer_is_refused(self):
        self.table.silent = True
        self.assert_caller_refused()
        self.assertNotEqual(self.table.looks, [])

    def test_the_walk_ends_after_32_steps(self):
        def chain(between):
            """The caller, `between` processes, then the owner process."""
            pids = [os.getpid(), *range(6_000_000, 6_000_000 + between), OWNER_PID]
            rows = {pid: (parent, CALLER_TICKS - place) for place, (pid, parent) in enumerate(zip(pids, pids[1:]))}
            return {**rows, OWNER_PID: (1, OWNER_TICKS)}

        self.table.rows = chain(31)
        self.assert_caller_refused()
        self.table.rows = chain(30)
        self.assertIs(self.call("read")["ok"], True)

    def test_a_session_that_is_not_listed_has_no_member(self):
        del self.sessions["claude-a"]
        self.assert_caller_refused()

    def test_a_session_without_an_owner_that_can_be_relied_on_has_no_member(self):
        session = self.sessions["claude-a"]
        for name, change in (("no owner", {"owner": lambda: (None, None)}),
                             ("an owner that cannot be read", {"owner": lambda: 1 / 0}),
                             ("a raw provider socket", {"room_member_allowed": False})):
            with self.subTest(name), patch.multiple(session, **change):
                self.assert_caller_refused()

    def test_without_the_sessions_of_the_server_no_live_member_is_known(self):
        with patch.object(members.Site, "settings", None):
            self.assert_caller_refused()
            # A runner member is named by its row.
            self.as_runner()
            self.assertIs(self.call("read", token=TOKEN_B)["ok"], True)

    def test_a_session_without_an_owner_process_relies_on_the_account_and_the_token(self):
        self.sessions["claude-a"].process = None
        self.table.silent = True
        self.assert_caller_refused(token=TOKEN_C)
        self.assertIs(self.call("read")["ok"], True)
        self.assertEqual(self.table.looks, [])

    def test_a_runner_is_named_by_the_uid_of_its_row_and_skips_the_walk(self):
        self.as_runner()
        self.table.silent = True
        self.assertEqual(self.call("read", token=TOKEN_B)["you"], {"id": "planner-b", "handle": "planner-b"})
        self.assertEqual(self.table.looks, [])

    def test_a_runner_uid_with_a_wrong_token_is_refused(self):
        self.as_runner()
        # The live member's token belongs to another account.
        for token in (TOKEN_C, TOKEN_A):
            with self.subTest(token=token):
                self.assert_caller_refused(token=token)

    def test_the_principal_comes_from_the_socket(self):
        near, far = socket.socketpair()
        self.addCleanup(near.close)
        self.addCleanup(far.close)
        connection = members.Connection(near, self.room)
        connection.token = TOKEN_A
        self.assertEqual(members.principal(connection), Principal("claude-a", "agent", "local", "live"))
        self.as_runner()
        connection = members.Connection(near, self.room)
        connection.token = TOKEN_B
        self.assertEqual(members.principal(connection), Principal("planner-b", "agent", "local", "runner"))
        # Asked twice, a refused caller still has one audit record.
        connection.token = TOKEN_C
        for _ in range(2):
            with self.assertRaises(Refusal) as caught:
                members.principal(connection)
            self.assertEqual((caught.exception.code, caught.exception.error), (403, "member_auth_refused"))
        self.assertEqual(self.records(), [PEER_RECORD])


class TwoMembersOfOneAccountTests(MemberCase):
    def roster(self):
        # `site_config` refuses two members with one token. The socket must hold without that check.
        return (live(), live("claude-twin"), live("claude-c", TOKEN_C))

    def session_list(self):
        return {name: FakeSession(OWNER_UID) for name in ("claude-a", "claude-twin", "claude-c")}

    def test_two_matching_members_are_refused(self):
        self.assert_caller_refused()

    def test_a_token_that_names_one_member_of_the_account_is_that_member(self):
        self.gates.members.active_ids.add("claude-c")
        self.assertEqual(self.call("read", token=TOKEN_C)["you"], {"id": "claude-c", "handle": "claude-c"})


class RequestTests(MemberCase):
    def test_a_request_for_another_room_is_refused(self):
        for name in ("attic", "Desk", "", None, 7, ["desk"]):
            with self.subTest(room=name):
                request_id = secrets.token_hex(16)
                self.assert_invalid(self.line("read", request_id=request_id, room=name), request_id)

    def test_a_missing_or_malformed_field_is_refused_before_any_gate(self):
        trigger = self.trigger()
        post = {"trigger": trigger, "client_msg_id": cli.reply_id(trigger), "body": "Reviewed."}
        bad = {
            "an unknown verb": ("shout", {}),
            "a verb that is no text": (["read"], {}),
            "a limit of 0": ("read", {"limit": 0}), "a limit of 51": ("read", {"limit": 51}),
            "a limit that is no number": ("read", {"limit": "20"}), "a limit that is true": ("read", {"limit": True}),
            "a null limit": ("read", {"limit": None}), "a cursor below 0": ("read", {"after": -1}),
            "a cursor that is no whole number": ("read", {"after": 4.5}),
            "a read with a field of a post": ("read", {"body": "Reviewed."}),
            "an ack without a number": ("ack", {}), "an ack with text": ("ack", {"through": "413"}),
            "an ack with a number too large": ("ack", {"through": 10 ** 19}),
            "a post without a body": ("post", {**post, "body": None}),
            "a post with a body that is no text": ("post", {**post, "body": ["Reviewed."]}),
            "a post with a body over the limit": ("post", {**post, "body": "x" * (MAX_MESSAGE + 1)}),
            "a post without a trigger": ("post", {key: post[key] for key in ("client_msg_id", "body")}),
            "a post with a trigger in upper case": ("post", {**post, "trigger": trigger.upper() + "AB"}),
            "a post with a short message ID": ("post", {**post, "client_msg_id": "c2" * 15}),
            "a post that names its sender": ("post", {**post, "sender_id": "operator"}),
            "a post that names its standing": ("post", {**post, "standing": "local"}),
            "a post that names its role": ("post", {**post, "role": "operator"}),
            "a working line with a line break": ("working", {"trigger": trigger, "body": "On it.\nAnd more."}),
            "a working line of 201 characters": ("working", {"trigger": trigger, "body": "x" * 201}),
            "an empty working line": ("working", {"trigger": trigger, "body": ""}),
            "a blank working line": ("working", {"trigger": trigger, "body": "   "}),
            "a working line with a message ID of its own": ("working", {"trigger": trigger,
                                                                         "client_msg_id": "c2" * 16}),
            "a working line with an outcome": ("working", {"trigger": trigger, "outcome": "uncertain",
                                                            "outcome_key": ACTION_KEY}),
            "a decline without a reason": ("decline", {"trigger": trigger}),
            "a decline with a reason of its own": ("decline", {"trigger": trigger, "reason": "paused"}),
            "a decline with a reason that is no text": ("decline", {"trigger": trigger, "reason": ["failed"]}),
            "a decline with a body": ("decline", {"trigger": trigger, "reason": "declined", "body": "No."}),
            "an idle note with text": ("idle", {"body": "Idle."}),
        }
        for name, (verb, fields) in bad.items():
            with self.subTest(name):
                request_id = secrets.token_hex(16)
                self.assert_invalid(self.line(verb, request_id=request_id, **fields), request_id)
        self.assertEqual(self.gates.triggers.states[trigger], "open")

    def test_a_request_without_a_well_formed_id_gets_no_id_back(self):
        for request_id in ("r1", "C2" * 16, 7, ["c2" * 16]):
            with self.subTest(request_id=request_id):
                request = {**json.loads(self.line("read")), "id": request_id}
                self.assert_invalid(json.dumps(request).encode() + b"\n")
        request = json.loads(self.line("read"))
        del request["id"]
        self.assert_invalid(json.dumps(request).encode() + b"\n")

    def test_a_reference_outside_the_links_of_the_room_or_with_a_bad_id_is_refused(self):
        trigger = self.trigger()
        bad = {"a kind outside the links": {"kind": "wiki", "id": "t-4821a"},
               "an ID with a slash": {"kind": "mail", "id": "t/4821a"},
               "an ID of dots": {"kind": "mail", "id": ".."},
               "an empty ID": {"kind": "mail", "id": ""}, "an ID that is no text": {"kind": "mail", "id": 4821},
               "a kind that is no text": {"kind": ["mail"], "id": "t-4821a"},
               "a third key": {"kind": "mail", "id": "t-4821a", "url": "https://other.example.org/"},
               "no ID": {"kind": "mail"}, "no object": "mail:t-4821a", "null": None}
        for verb, fields in (("post", {"client_msg_id": cli.reply_id(trigger), "body": "Reviewed."}),
                             ("working", {})):
            for name, ref in bad.items():
                with self.subTest(verb=verb, ref=name):
                    request_id = secrets.token_hex(16)
                    self.assert_invalid(self.line(verb, request_id=request_id, trigger=trigger, ref=ref, **fields),
                                        request_id)
        self.assertEqual(self.gates.triggers.states[trigger], "open")

    def test_an_action_key_of_another_form_is_refused(self):
        trigger = self.trigger()
        bad = {"upper case": {"outcome": "uncertain", "outcome_key": "k-" + "CA" * 16},
               "no prefix": {"outcome": "uncertain", "outcome_key": "ca" * 16},
               "too short": {"outcome": "uncertain", "outcome_key": "k-" + "ca" * 15},
               "with a line break": {"outcome": "uncertain", "outcome_key": ACTION_KEY + "\n"},
               "no text": {"outcome": "uncertain", "outcome_key": 7},
               "an outcome without a key": {"outcome": "uncertain"},
               "a key without an outcome": {"outcome_key": ACTION_KEY},
               "another outcome": {"outcome": "done", "outcome_key": ACTION_KEY}}
        for verb, fields in (("post", {"client_msg_id": cli.reply_id(trigger), "body": "Reviewed."}),
                             ("decline", {"reason": "failed"})):
            for name, outcome in bad.items():
                with self.subTest(verb=verb, key=name):
                    request_id = secrets.token_hex(16)
                    self.assert_invalid(self.line(verb, request_id=request_id, trigger=trigger, **outcome, **fields),
                                        request_id)
        self.assertEqual((self.gates.triggers.states[trigger], self.gates.triggers.reasons), ("open", {}))

    def test_the_requests_of_one_member_are_counted_before_the_verb_runs(self):
        self.enterContext(patch.object(members, "REQUEST_LIMIT", 3))
        for _ in range(3):
            self.assertIs(self.call("read")["ok"], True)
        self.reset()
        self.assertEqual(self.call("read"), refused(429, "rate_limited", 60))
        self.assertEqual(self.gates.calls, [])
        self.assertEqual(self.charges(), [("member_req:claude-a", 3)])
        self.assertEqual([(row["action"], row["result"], row["member_id"]) for row in self.records()],
                         [("member_read", "rate_limited", "claude-a")])
        # The count is one member's.
        self.as_runner()
        self.assertIs(self.call("read", token=TOKEN_B)["ok"], True)

    def test_a_repeated_request_id_does_not_count_once(self):
        self.enterContext(patch.object(members, "REQUEST_LIMIT", 3))
        same = "c2" * 16
        answers = [self.call("read", request_id=same)["ok"] for _ in range(4)]
        self.assertEqual(answers, [True, True, True, False])

    def test_a_refused_verb_is_still_counted(self):
        self.gates.members.active_ids = set()
        self.assertEqual(self.call("read"), refused(403, "member_not_active"))
        self.assertEqual(self.charges(), [("member_req:claude-a", 1)])

    def test_a_fifth_connection_at_once_is_closed(self):
        self.enterContext(patch.object(members, "READ_SECONDS", 3))

        def free():
            if not self.listener.slots.acquire(blocking=False):
                return False
            self.listener.slots.release()
            return True

        held = [socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) for _ in range(4)]
        for channel in held:
            self.addCleanup(channel.close)
            channel.connect(str(self.socket_path))
        self.wait_for(lambda: not free())
        self.assertEqual(self.send(self.line("read")), b"")
        self.assertEqual(self.gates.calls, [])
        for channel in held:
            channel.close()
        self.wait_for(free)
        self.assertIs(self.call("read")["ok"], True)


class ReadTests(MemberCase):
    def generation(self):
        with store.transaction("desk") as tx:
            return store.summary(tx)["room_generation"]

    def test_the_read_answer_has_the_shape_of_the_fixture(self):
        self.as_runner()
        self.gates.policy.summary = lambda tx: {"preset": "mentions", "paused": False}
        answer = self.call("read", token=TOKEN_B, after=None, limit=20)
        self.assertEqual(answer, {**READ, "ok": True, "room_generation": self.generation()})
        self.assertEqual(answer["room"], {"id": "desk", "label": "Desk", "kind": "local", "form": "group"})
        self.assertRegex(answer["room_generation"], r"\A[0-9a-f]{32}\Z")
        self.assertEqual(self.gates.log, [("members.active", ("planner-b",)), ("fanout.feed", ("planner-b", None, 20)),
                                          ("policy.reply_allowed", ("planner-b", "mention"))])
        # The member command prints it.
        self.assertIn('Room "Desk" (local room).', cli.render(answer))

    def test_the_cursor_and_the_limit_reach_the_feed(self):
        for fields, expected in (({}, (None, 20)), ({"after": None}, (None, 20)), ({"after": 0, "limit": 1}, (0, 1)),
                                 ({"after": 400, "limit": 50}, (400, 50))):
            with self.subTest(fields=fields):
                self.reset()
                self.assertIs(self.call("read", **fields)["ok"], True)
                self.assertEqual(dict(self.gates.log)["fanout.feed"], ("claude-a", *expected))

    def test_a_waiting_reply_shows_its_reason_and_its_earliest_time(self):
        self.gates.policy.reply = Decision(False, "reply_limit", 40.0)
        self.assertEqual(self.call("read")["policy"],
                         {"preset": None, "may_reply": False, "reason": "reply_limit", "earliest": NOW + 40.0})
        for answer in (None, True, Decision(False), Decision("yes")):
            with self.subTest(answer=answer):
                self.gates.policy.reply = answer
                self.assertEqual(self.call("read")["policy"], {"preset": None, "may_reply": False,
                                                               "reason": "policy_unavailable", "earliest": None})

    def test_a_member_that_only_an_agent_asked_is_told_the_limit_of_a_handoff_reply(self):
        self.fed["triggers"] = [{**READ["triggers"][0], "ask": "handoff"}]
        self.call("read")
        self.assertEqual(dict(self.gates.log)["policy.reply_allowed"], ("claude-a", "handoff"))
        self.fed["triggers"] = [{**READ["triggers"][0], "ask": "handoff"}, {**READ["triggers"][0], "ask": "turn"}]
        self.reset()
        self.call("read")
        self.assertEqual(dict(self.gates.log)["policy.reply_allowed"], ("claude-a", "mention"))

    def test_a_member_that_is_not_active_reads_nothing(self):
        self.gates.members.active_ids = {"planner-b"}
        for verb, fields in (("read", {}), ("ack", {"through": 413})):
            with self.subTest(verb=verb):
                self.reset()
                self.assertEqual(self.call(verb, **fields), refused(403, "member_not_active"))
                self.assertEqual(self.gates.calls, ["members.active"])

    def test_a_feed_that_is_no_feed_is_refused(self):
        for feed in ([], None, {"items": []}):
            with self.subTest(feed=feed):
                self.gates.fanout.feed = lambda tx, member_id, after_seq, limit, feed=feed: feed
                self.assertEqual(self.call("read"), refused(503, "policy_unavailable"))

    def test_a_verb_that_fails_says_no_and_nothing_of_the_failure(self):
        def fail(tx, member_id, after_seq, limit):
            raise RuntimeError("an invented failure")

        self.gates.fanout.feed = fail
        self.assertEqual(self.call("read"), refused(503, "policy_unavailable"))
        self.assertEqual([(row["action"], row["result"]) for row in self.records()], [("member_read", "error")])
        self.assertNotIn("invented", self.log.getvalue())

    def test_an_ack_goes_to_the_fanout(self):
        self.assertEqual(self.call("ack", through=413), {"ok": True, "acked_through": 413, "unread": 0})
        self.assertEqual(self.gates.log, [("members.active", ("claude-a",)), ("fanout.ack", ("claude-a", 413))])
        self.gates.fanout.ack = lambda tx, member_id, through_seq: None
        self.assertEqual(self.call("ack", through=413), refused(503, "policy_unavailable"))


class PostTests(MemberCase):
    def post(self, trigger, body="Reviewed. Two points.", **fields):
        fields.setdefault("client_msg_id", cli.reply_id(trigger))
        return self.call("post", trigger=trigger, body=body, **fields)

    def test_a_post_is_one_reply_of_the_member_that_the_socket_named(self):
        trigger = self.trigger()
        answer = self.post(trigger, outcome="uncertain", outcome_key=ACTION_KEY,
                           ref={"kind": "mail", "id": "t-4821a"})
        (message,) = self.messages()
        self.assertEqual(answer, {"ok": True, "seq": message["seq"], "msg_id": message["msg_id"]})
        self.assertEqual({key: message[key] for key in (
            "sender_id", "sender_role", "kind", "body", "trigger_id", "standing", "outcome", "outcome_key",
            "ref_kind", "ref_id")}, {
            "sender_id": "claude-a", "sender_role": "agent", "kind": "message", "body": "Reviewed. Two points.",
            "trigger_id": trigger, "standing": None, "outcome": "uncertain", "outcome_key": ACTION_KEY,
            "ref_kind": "mail", "ref_id": "t-4821a"})
        self.assertEqual(self.gates.triggers.states[trigger], "consumed")
        self.assertEqual(self.gates.wake.considered, [("desk", message["seq"])])
        self.assertEqual(self.records(), [{"action": "member_post", "result": "accepted", "room_id": "desk",
                                           "member_id": "claude-a", "correlation_id": message["msg_id"]}])

    def test_a_repeated_post_returns_the_stored_reply_and_another_text_is_refused(self):
        trigger = self.trigger()
        first = self.post(trigger)
        self.assertEqual(self.post(trigger), first)
        self.assertEqual(self.post(trigger, body="Another text."), refused(409, "trigger_consumed"))
        self.assertEqual(self.post(trigger, client_msg_id="c9" * 16), refused(409, "trigger_consumed"))
        self.assertEqual(len(self.messages()), 1)

    def test_a_post_to_the_trigger_of_another_member_is_refused(self):
        trigger = self.trigger("planner-b")
        self.assertEqual(self.post(trigger), refused(409, "trigger_consumed"))
        self.assertEqual((self.gates.triggers.states[trigger], self.messages()), ("open", []))
        self.assertEqual([(row["action"], row["result"], row["member_id"]) for row in self.records()],
                         [("member_post", "trigger_consumed", "claude-a")])

    def test_a_body_that_the_store_refuses_leaves_the_trigger_open(self):
        trigger = self.trigger()
        for body in ("\x00", "   ", "A bell: \x07"):
            with self.subTest(body=body):
                self.assertEqual(self.post(trigger, body=body), refused(422, "invalid_message"))
        self.assertEqual((self.gates.triggers.states[trigger], self.messages()), ("open", []))

    def test_the_refusal_of_a_gate_is_the_answer(self):
        trigger = self.trigger()
        self.gates.policy.budget_wait = 41
        self.assertEqual(self.post(trigger), refused(429, "reply_rate_limited", 41))
        self.gates.policy.budget_wait = None
        self.gates.policy.paused = True
        self.assertEqual(self.post(trigger), refused(409, "room_paused"))
        self.assertEqual((self.gates.triggers.states[trigger], self.messages()), ("open", []))

    def test_working_twice_stores_one_line_and_leaves_the_trigger_open(self):
        trigger = self.trigger()
        first = self.call("working", trigger=trigger)
        # The member command sends the ID that the room makes itself.
        second = self.call("working", trigger=trigger, client_msg_id=cli.reply_id(trigger, "working"))
        (message,) = self.messages()
        self.assertEqual(first, {"ok": True, "seq": message["seq"], "msg_id": message["msg_id"]})
        self.assertEqual(second, first)
        self.assertEqual({key: message[key] for key in ("sender_id", "kind", "body", "for_seq", "trigger_id",
                                                        "client_msg_id")},
                         {"sender_id": "claude-a", "kind": "working", "body": "On it.", "for_seq": 412,
                          "trigger_id": None, "client_msg_id": cli.reply_id(trigger, "working")})
        self.assertEqual(self.gates.triggers.states[trigger], "open")
        self.assertEqual(self.gates.wake.considered, [])
        # The final reply still uses the trigger.
        self.assertIs(self.post(trigger)["ok"], True)
        self.assertEqual(self.gates.triggers.states[trigger], "consumed")

    def test_working_after_the_final_reply_is_409(self):
        trigger = self.trigger()
        self.assertIs(self.post(trigger)["ok"], True)
        self.assertEqual(self.call("working", trigger=trigger), refused(409, "trigger_consumed"))
        self.assertEqual([message["kind"] for message in self.messages()], ["message"])

    def test_a_working_line_of_its_own_and_its_reference_are_stored(self):
        trigger = self.trigger()
        answer = self.call("working", trigger=trigger, body="Reading the plan first.",
                           ref={"kind": "mail", "id": "t-4821a"})
        (message,) = self.messages()
        self.assertEqual((answer["seq"], message["body"], message["ref_kind"], message["ref_id"]),
                         (message["seq"], "Reading the plan first.", "mail", "t-4821a"))

    def test_working_for_the_trigger_of_another_member_is_refused(self):
        trigger = self.trigger("planner-b")
        self.assertEqual(self.call("working", trigger=trigger), refused(409, "trigger_consumed"))
        self.assertEqual((self.gates.triggers.acknowledged, self.messages()), ([], []))


if __name__ == "__main__":
    unittest.main()
