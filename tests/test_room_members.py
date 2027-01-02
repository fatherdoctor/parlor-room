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
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import audit, terminal_owner
from parlor_room.local_socket import peer_identity, peer_uid
from parlor_room.messages import MAX_JSON
from parlor_room.room import cli, members, pipeline, rate, store
from parlor_room.room.pipeline import Principal, Refusal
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


if __name__ == "__main__":
    unittest.main()
