"""The member socket over real local sockets, a real store and a real rate counter in a temporary folder.

The other room modules are the fakes of tests/room_fakes.py. The PID of a caller is the one the kernel gives. Its
UID is an invented one and the process table is an invented one too, so no test depends on the account or the
process tree that runs it; one class at the end reads the real ones. All rooms, members, tokens and messages are
invented, and every socket and file lies in a temporary folder.
"""

import contextlib
import hashlib
import inspect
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
INTERFACE = ["active", "ensure_schema", "owner_uid", "principal", "refusal_answer", "roster", "serve", "summary"]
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
    def test_the_module_is_built_and_has_the_functions_of_the_design_and_no_other(self):
        self.assertIs(members.BUILT, True)
        found = sorted(name for name, function in inspect.getmembers(members, inspect.isfunction)
                       if function.__module__ == members.__name__)
        self.assertEqual(found, INTERFACE)

    def test_the_request_limits(self):
        self.assertEqual((members.CONNECTIONS, members.READ_SECONDS, members.REQUEST_LIMIT, members.REQUEST_WINDOW,
                          members.IDLE_SECONDS, members.Identity.WALK_STEPS), (4, 0.5, 30, 60, 5, 32))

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


class DeclineTests(MemberCase):
    def test_decline_cancels_the_trigger_with_its_reason_and_no_other(self):
        trigger, other = self.trigger(), self.trigger(seq=413)
        answer = self.call("decline", trigger=trigger, reason="failed", outcome="uncertain", outcome_key=ACTION_KEY)
        self.assertEqual(answer, {"ok": True, "trigger": trigger, "state": "cancelled"})
        self.assertEqual(self.gates.triggers.reasons, {trigger: "failed"})
        self.assertEqual(self.gates.triggers.states, {trigger: "cancelled", other: "open"})
        self.assertEqual(dict(self.gates.log)["triggers.decline"],
                         (trigger, "claude-a", "failed", "uncertain", ACTION_KEY))
        # No message is stored, and the controller is told.
        self.assertEqual((self.messages(), self.gates.wake.considered), ([], [("desk", None)]))
        self.assertEqual(self.records(), [{"action": "member_decline", "result": "accepted", "room_id": "desk",
                                           "member_id": "claude-a", "correlation_id": trigger}])

    def test_each_reason_of_the_design_is_taken(self):
        for reason in ("declined", "failed", "timeout", "stopped"):
            with self.subTest(reason=reason):
                trigger = self.trigger()
                self.assertEqual(self.call("decline", trigger=trigger, reason=reason)["state"], "cancelled")
                self.assertEqual(self.gates.triggers.reasons[trigger], reason)

    def test_a_decline_of_the_trigger_of_another_member_is_refused(self):
        trigger = self.trigger("planner-b")
        self.assertEqual(self.call("decline", trigger=trigger, reason="declined"), refused(409, "trigger_consumed"))
        self.assertEqual((self.gates.triggers.states[trigger], self.gates.triggers.reasons), ("open", {}))
        # Its owner still declines it.
        self.as_runner()
        self.assertEqual(self.call("decline", token=TOKEN_B, trigger=trigger, reason="timeout")["state"], "cancelled")

    def test_a_decline_of_a_used_trigger_is_refused(self):
        trigger = self.trigger()
        self.gates.triggers.states[trigger] = "consumed"
        self.assertEqual(self.call("decline", trigger=trigger, reason="declined"), refused(409, "trigger_consumed"))
        self.assertEqual(self.gates.triggers.reasons, {})

    def test_a_repeated_decline_returns_the_first_answer_and_changes_nothing(self):
        trigger = self.trigger()
        first = self.call("decline", trigger=trigger, reason="declined")
        self.reset()
        for reason in ("declined", "timeout"):
            with self.subTest(reason=reason):
                self.assertEqual(self.call("decline", trigger=trigger, reason=reason), first)
        # No gate ran again: not the trigger, not the turn, not the wake controller.
        self.assertEqual(self.gates.calls, [])
        self.assertEqual((self.gates.triggers.reasons, self.gates.wake.considered),
                         ({trigger: "declined"}, [("desk", None)]))

    def test_the_first_answer_of_a_decline_is_kept_for_its_member_only(self):
        trigger = self.trigger()
        self.call("decline", trigger=trigger, reason="declined")
        self.as_runner()
        self.assertEqual(self.call("decline", token=TOKEN_B, trigger=trigger, reason="declined"),
                         refused(409, "trigger_consumed"))


class IdleTests(MemberCase):
    def setUp(self):
        super().setUp()
        self.mono = 1000.0
        self.enterContext(patch.object(members, "MONOTONIC", lambda: self.mono))

    def test_ten_notes_in_a_second_cause_one_nudge(self):
        for _ in range(10):
            self.assertEqual(self.call("idle"), {"ok": True})
        self.assertEqual(self.gates.wake.nudged, [("desk", "claude-a")])
        # The nine that were not honored did nothing else: no charge and no transaction.
        self.assertEqual(self.charges(), [("member_req:claude-a", 1)])
        self.assertEqual(self.gates.calls, ["members.active", "wake.nudge"])
        self.mono += 4
        self.call("idle")
        self.assertEqual(len(self.gates.wake.nudged), 1)
        self.mono += 1
        self.assertEqual(self.call("idle"), {"ok": True})
        self.assertEqual(self.gates.wake.nudged, [("desk", "claude-a"), ("desk", "claude-a")])

    def test_the_five_seconds_are_one_member_s(self):
        self.call("idle")
        self.as_runner()
        self.call("idle", token=TOKEN_B)
        self.assertEqual(self.gates.wake.nudged, [("desk", "claude-a"), ("desk", "planner-b")])

    def test_idle_skips_the_ancestry_walk_and_no_other_verb_does(self):
        # The owner's wake endpoint is no child of the session.
        self.table.rows[os.getpid()] = (STRANGER_PID, CALLER_TICKS)
        self.table.rows[STRANGER_PID] = (1, 600)
        self.assertEqual(self.call("idle"), {"ok": True})
        self.assertEqual((self.gates.wake.nudged, self.table.looks), ([("desk", "claude-a")], []))
        for verb, fields in (("read", {}), ("ack", {"through": 1}), ("working", {"trigger": self.trigger()}),
                             ("Idle", {}), (["idle"], {})):
            with self.subTest(verb=verb):
                self.reset()
                self.assertEqual(self.answer_of(self.line(verb, **fields)), AUTH_REFUSED)
                self.assertEqual(self.records(), [PEER_RECORD])

    def test_idle_from_a_wrong_uid_or_with_a_wrong_token_is_refused(self):
        self.reset()
        self.assertEqual(self.answer_of(self.line("idle", token=TOKEN_C)), AUTH_REFUSED)
        self.assertEqual(self.records(), [PEER_RECORD])
        self.peer_uid = OTHER_UID
        self.reset()
        self.assertEqual(self.answer_of(self.line("idle")), AUTH_REFUSED)
        self.assertEqual(self.records(), [PEER_RECORD])
        self.assertEqual((self.gates.wake.nudged, self.gates.calls, self.charges()), ([], [], []))

    def test_idle_of_a_member_that_is_not_active_nudges_nobody(self):
        self.gates.members.active_ids = set()
        self.assertEqual(self.call("idle"), refused(403, "member_not_active"))
        self.assertEqual(self.gates.wake.nudged, [])


class ServeTests(MemberCase):
    def test_the_socket_is_for_the_group_and_goes_when_the_room_stops(self):
        self.assertEqual(stat.S_IMODE(os.stat(self.socket_path).st_mode), 0o660)
        self.assertTrue(stat.S_ISSOCK(os.stat(self.socket_path).st_mode))
        self.listener.stop()
        self.thread.join(5)
        self.assertFalse(self.thread.is_alive())
        self.assertFalse(self.socket_path.exists())
        self.assertNotIn("desk", members.Listener.serving)

    def test_an_unknown_room_is_not_served(self):
        with self.assertRaises(Refusal) as caught:
            members.serve("attic")
        self.assertEqual((caught.exception.code, caught.exception.error), (404, "unknown_room"))

    def test_a_folder_that_another_account_can_write_is_refused(self):
        folder = self.folder / "open"
        folder.mkdir()
        folder.chmod(0o777)
        lab = RoomConfig("lab", "Lab", str(self.folder / "rooms" / "lab.sqlite3"), str(folder / "lab.sock"), ())
        store.configure((self.room, lab))
        with self.assertRaisesRegex(ValueError, "folder"):
            members.serve("lab")
        self.assertEqual(list(folder.iterdir()), [])
        self.assertNotIn("lab", members.Listener.serving)

    def test_a_path_that_is_in_use_stays_as_it_is(self):
        # A second room on the socket of the first: the bind fails, and the socket of the first is not removed.
        twin = RoomConfig("twin", "Twin", str(self.folder / "rooms" / "twin.sqlite3"), str(self.socket_path), ())
        store.configure((self.room, twin))
        with self.assertRaises(OSError):
            members.serve("twin")
        self.assertIs(self.call("read")["ok"], True)

    def test_the_member_command_talks_to_the_socket(self):
        token_file = self.folder / "desk.token"
        token_file.write_text(TOKEN_A + "\n", encoding="ascii")
        token_file.chmod(0o600)
        member = cli.Member("claude-a", "desk", "local", str(self.socket_path), os.geteuid(), str(token_file))
        answer = cli.call(member, "read", after=None, limit=20)
        self.assertEqual(answer["you"], {"id": "claude-a", "handle": "claude-a"})
        self.assertIn("asks you: trigger " + READ["triggers"][0]["trigger"], cli.render(answer))
        self.assertIs(cli.call(member, "idle")["ok"], True)
        with self.assertRaises(cli.Refused) as caught:
            cli.call(member, "decline", trigger="0" * 32, reason="declined")
        self.assertEqual((caught.exception.code, caught.exception.error), (409, "trigger_consumed"))
        # A token that the room does not know: the refusal of a caller, with no request ID.
        token_file.write_text(TOKEN_C + "\n", encoding="ascii")
        with self.assertRaises(cli.Refused) as caught:
            cli.call(member, "read", after=None, limit=20)
        self.assertEqual((caught.exception.code, caught.exception.error), (403, "member_auth_refused"))


class RosterTests(unittest.TestCase):
    """`roster`, `owner_uid`, `active` and `summary`, with no socket."""

    def setUp(self):
        self.process = {"pid": OWNER_PID, "start_ticks": OWNER_TICKS}
        self.sessions = {"claude-a": FakeSession(OWNER_UID, self.process), "codex-c": FakeSession(OTHER_UID)}
        self.table = ProcessTable()
        self.room = RoomConfig("desk", "Desk", "/nonexistent/desk.sqlite3", "/nonexistent/desk.sock", (
            live(wake_socket="/nonexistent/wake.sock", profile=Profile("Reviewer", "teal")), runner()))
        self.tx = self.open(self.room)
        for owner, name, value in ((members.Site, "settings", SimpleNamespace(sessions=self.sessions)),
                                   (terminal_owner, "process_identity", self.table.identity)):
            stand_in = patch.object(owner, name, value)
            stand_in.start()
            self.addCleanup(stand_in.stop)

    @staticmethod
    def open(room):
        """A transaction over a database that has no table yet."""
        return SimpleNamespace(room=room, now=NOW, execute=lambda sql, params=(): SimpleNamespace(fetchall=list))

    def test_the_roster_is_the_configuration(self):
        self.assertEqual(members.roster(self.tx), self.room.members)
        self.assertIsInstance(members.roster(self.tx), tuple)
        # A record with no members, as the tests of the store use it.
        self.assertEqual(members.roster(SimpleNamespace(room=SimpleNamespace(id="desk"))), ())

    def test_the_owner_of_a_member(self):
        self.assertEqual(members.owner_uid(self.tx, "claude-a"), OWNER_UID)
        self.assertEqual(members.owner_uid(self.tx, "planner-b"), RUNNER_UID)
        self.assertIsNone(members.owner_uid(self.tx, "gemini-b"))
        # A session of the site that is no member of this room.
        self.assertIsNone(members.owner_uid(self.tx, "codex-c"))
        del self.sessions["claude-a"]
        self.assertIsNone(members.owner_uid(self.tx, "claude-a"))

    def test_a_live_member_is_active_while_its_session_is_listed_and_its_owner_process_runs(self):
        self.assertIs(members.active(self.tx, "claude-a"), True)
        self.assertEqual(self.table.looks, [OWNER_PID])
        self.table.rows[OWNER_PID] = (1, OWNER_TICKS + 1)
        self.assertIs(members.active(self.tx, "claude-a"), False)
        self.table.silent = True
        self.assertIs(members.active(self.tx, "claude-a"), False)
        # A session with no pinned process is active while it is listed.
        self.sessions["claude-a"].process = None
        self.assertIs(members.active(self.tx, "claude-a"), True)
        del self.sessions["claude-a"]
        self.assertIs(members.active(self.tx, "claude-a"), False)

    def test_a_runner_is_active_while_it_is_on_the_roster(self):
        self.table.silent = True
        with patch.object(members.Site, "settings", None):
            self.assertIs(members.active(self.tx, "planner-b"), True)
            self.assertIs(members.active(self.tx, "claude-a"), False)
        self.assertIs(members.active(self.tx, "gemini-b"), False)
        self.assertIs(members.active(self.tx, "operator"), False)
        self.assertIs(members.active(SimpleNamespace(room=SimpleNamespace(id="desk")), "planner-b"), False)

    def test_the_summary_has_the_shape_of_the_members_key_of_the_fixture(self):
        # `muted` is a state of another module, and nobody works here: this module gives false for both.
        # `profile` always has its three keys here.
        expected = [{**row, "muted": False, "running": False,
                     "profile": {"name": None, "look": None, "face": None, **(row["profile"] or {})}}
                    for row in SNAPSHOT["members"]]
        self.assertEqual(members.summary(self.tx), expected)
        self.assertEqual(members.summary(SimpleNamespace(room=SimpleNamespace(id="desk"))), [])

    def test_the_summary_says_who_is_offline_and_who_shares_an_account(self):
        self.table.silent = True
        self.sessions["claude-twin"] = FakeSession(RUNNER_UID, label="Twin", provider="codex")
        tx = self.open(RoomConfig("desk", "Desk", "/nonexistent/desk.sqlite3", "/nonexistent/desk.sock", (
            *self.room.members, live("claude-twin", TOKEN_C), live("gemini-b", "d4" * 32))))
        rows = {row["id"]: row for row in members.summary(tx)}
        self.assertEqual({name: (row["state"], row["shared_account"], row["wake"]) for name, row in rows.items()}, {
            "claude-a": ("offline", False, True), "planner-b": ("active", True, True),
            # A Codex session is woken through its own read socket. A session that is not listed has only its ID.
            "claude-twin": ("active", True, True), "gemini-b": ("offline", False, False)})
        self.assertEqual((rows["claude-twin"]["label"], rows["gemini-b"]["label"], rows["gemini-b"]["provider"]),
                         ("Twin", "gemini-b", None))

    def test_a_live_member_runs_while_its_session_works(self):
        running = lambda: members.summary(self.tx)[0]["running"]
        session = self.sessions["claude-a"]
        self.assertIs(running(), False)
        session.working = True
        self.assertIs(running(), True)
        session.working = False
        self.assertIs(running(), False)
        # A state that cannot be read is not busy, and the rest of the record stays.
        session.working = RuntimeError("invented")
        self.assertIs(running(), False)
        self.assertEqual(members.summary(self.tx)[0]["state"], "active")

    def test_a_member_names_its_session_only_while_that_is_listed_here(self):
        room = RoomConfig("desk", "Desk", "/nonexistent/desk.sqlite3", "/nonexistent/desk.sock", (
            *self.room.members, live("gemini-b", "d4" * 32), live("codex-c", TOKEN_C, site="elsewhere")))
        for session in self.sessions.values():
            session.working = True
        rows = {row["id"]: (row["session"], row["running"]) for row in members.summary(self.open(room))}
        # The last one is of another site; that a session of this site has its ID changes nothing.
        self.assertEqual(rows, {"claude-a": ("claude-a", True), "planner-b": (None, False),
                                "gemini-b": (None, False), "codex-c": (None, False)})
        del self.sessions["claude-a"]
        row = members.summary(self.tx)[0]
        self.assertEqual((row["session"], row["running"], row["state"]), (None, False, "offline"))


class RunnerCallTests(unittest.TestCase):
    """`running` of a runner member and `paused`, from the real tables of the triggers, the wakes and the policy."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.now = NOW
        for owner, name, value in ((store, "CLOCK", lambda: self.now), (members.Site, "settings", None)):
            self.enterContext(patch.object(owner, name, value))
        self.addCleanup(store.configure, ())
        store.configure((RoomConfig("desk", "Desk", str(Path(folder.name) / "rooms" / "desk.sqlite3"),
                                    "/nonexistent/desk.sock", (live(), runner())),))

    def execute(self, sql, params=()):
        with store.transaction("desk") as tx:
            tx.execute(sql, params)

    def wake(self, member_id="planner-b", number=1, state="sent", borrowed=0):
        self.execute(
            "INSERT INTO reply_triggers (trigger_id, member_id, trigger_seq, source_sender_id, source, root_seq,"
            ' "round", state, opened_at, expires_at, life, wake_due)'
            " VALUES (?, ?, ?, 'operator', 'mention', ?, 0, 'open', ?, ?, 3600, 1)",
            (f"{number:032x}", member_id, number, number, self.now, self.now + 3600))
        self.execute("INSERT INTO wake_state (trigger_id, state, member_id, trigger_seq, borrowed, at)"
                     " VALUES (?, ?, ?, ?, ?, ?)", (f"{number:032x}", state, member_id, number, borrowed, self.now))

    def running(self):
        with store.transaction("desk") as tx:
            return {row["id"]: row["running"] for row in members.summary(tx)}

    def test_a_runner_runs_from_its_wake_until_its_time_limit(self):
        self.assertEqual(self.running(), {"claude-a": False, "planner-b": False})
        self.wake()
        self.assertEqual(self.running(), {"claude-a": False, "planner-b": True})
        self.now += members.RUNNER_CALL_SECONDS - 1
        self.assertIs(self.running()["planner-b"], True)
        self.now += 1
        self.assertIs(self.running()["planner-b"], False)

    def test_a_runner_is_free_when_its_trigger_ended(self):
        self.wake()
        for state in ("consumed", "cancelled", "expired"):
            with self.subTest(state=state):
                # The row of the wake stays `sent` after a reply.
                self.execute("UPDATE reply_triggers SET state = ?", (state,))
                self.assertIs(self.running()["planner-b"], False)

    def test_only_an_accepted_request_of_its_own_is_a_call(self):
        self.wake()
        for state in ("deferred", "sending", "uncertain", "stopped", "outside", "cancelled"):
            with self.subTest(state=state):
                self.execute("UPDATE wake_state SET state = ?", (state,))
                self.assertIs(self.running()["planner-b"], False)
        self.execute("UPDATE wake_state SET state = 'sent', borrowed = 1")
        self.assertIs(self.running()["planner-b"], False)

    def test_a_pause_of_one_member_shows_at_that_member_only(self):
        def paused():
            with store.transaction("desk") as tx:
                return {row["id"]: row["paused"] for row in members.summary(tx)}

        self.assertEqual(paused(), {"claude-a": False, "planner-b": False})
        self.execute("INSERT INTO room_policy (member_id, key, value) VALUES ('planner-b', 'paused', 'true')")
        self.assertEqual(paused(), {"claude-a": False, "planner-b": True})
        # A pause of the whole room is said by the key `policy`, not at each face.
        self.execute("INSERT INTO room_policy (member_id, key, value) VALUES ('', 'preset', '\"paused\"')")
        self.assertEqual(paused(), {"claude-a": False, "planner-b": True})

    def test_a_removed_member_is_on_no_list_until_it_comes_back(self):
        def look():
            with store.transaction("desk") as tx:
                return ([member.member_id for member in members.roster(tx)], members.active(tx, "planner-b"),
                        [row["id"] for row in members.summary(tx)], [row["id"] for row in members.removed(tx)])

        both = (["claude-a", "planner-b"], True, ["claude-a", "planner-b"], [])
        self.assertEqual(look(), both)
        for in_room, expected in ((False, (["claude-a"], False, ["claude-a"], ["planner-b"])), (True, both)):
            for changed in (True, False):
                with self.subTest(in_room=in_room, changed=changed):
                    with store.transaction("desk") as tx:
                        self.assertIs(members.set_in_room(tx, "planner-b", in_room), changed)
                    self.assertEqual(look(), expected)

    def test_a_table_of_the_removed_that_cannot_be_read_is_not_an_empty_one(self):
        self.execute("DROP TABLE room_removed")
        for call in (members.roster, members.summary, members.removed):
            with self.subTest(call=call.__name__), self.assertRaises(Refusal) as caught:
                with store.transaction("desk") as tx:
                    call(tx)
            self.assertEqual(caught.exception.error, "policy_unavailable")

    def test_a_profile_lies_over_the_configuration_and_null_gives_that_back(self):
        room = store.Database.configured["desk"].room

        def configure(name):
            store.configure((replace(room, members=(live(profile=Profile(name, "teal")), runner())),))

        def give(member_id, *values):
            with store.transaction("desk") as tx:
                return tuple(members.set_profile(tx, member_id, *values).values())

        def shown():
            with store.transaction("desk") as tx:
                return [tuple(row["profile"].values()) for row in members.summary(tx)]

        configure("Reviewer")
        nothing = (None, None, None)
        for values, expected in (((None, None, "owl"), ("Reviewer", "teal", "owl")),
                                 (("Critic", "rose", None), ("Critic", "rose", None)),
                                 (nothing, ("Reviewer", "teal", None)),
                                 # The configured values are not kept as a choice of their own.
                                 (("Reviewer", "teal", None), ("Reviewer", "teal", None))):
            with self.subTest(values=values):
                self.assertEqual(give("claude-a", *values), expected)
                self.assertEqual(shown(), [expected, nothing])
        configure("Checker")
        self.assertEqual(shown()[0], ("Checker", "teal", None))
        # Nobody takes a name that a null would give back to its member.
        give("claude-a", "Critic", None, None)
        for member_id, name, error in (("planner-b", "checker", "name_taken"), ("planner-b", "CRITIC", "name_taken"),
                                       ("nobody-z", "Editor", "unknown_member")):
            with self.subTest(member_id=member_id, name=name), self.assertRaises(Refusal) as caught:
                give(member_id, name, None, None)
            self.assertEqual(caught.exception.error, error)
        self.assertEqual(shown(), [("Critic", "teal", None), nothing])

    def test_a_wake_of_a_live_member_is_no_sign_that_it_works(self):
        self.wake("claude-a")
        self.assertEqual(self.running(), {"claude-a": False, "planner-b": False})


class RealProcessTests(MemberCase):
    """The same socket with the real `SO_PEERCRED` and the real process table of this host."""

    invented_kernel = False

    def session_list(self):
        return {"claude-a": FakeSession(os.geteuid(), None)}

    def setUp(self):
        # Before the cursor reaches /proc: the answer of the patched table of another test never comes here.
        self.own = terminal_owner.process_identity(os.getpid(), os.geteuid())
        if os.geteuid() <= 0 or self.own is None:
            self.skipTest("needs an unprivileged account and a readable process table")
        super().setUp()

    def test_the_test_process_is_inside_its_own_tree_and_not_inside_another(self):
        session = self.sessions["claude-a"]
        self.assertIs(self.call("read")["ok"], True)
        session.process = {"pid": os.getpid(), "start_ticks": self.own[1]}
        self.assertIs(self.call("read")["ok"], True)
        # The same PID with another start is another process.
        session.process = {"pid": os.getpid(), "start_ticks": self.own[1] + 1}
        self.reset()
        self.assertEqual(self.answer_of(self.line("read")), AUTH_REFUSED)
        self.assertEqual(self.records(), [PEER_RECORD])
        # A real walk of one step, where the parent is a process of this account and not the first of the host.
        parent = terminal_owner.process_identity(os.getppid(), os.geteuid()) if os.getppid() > 1 else None
        if parent is not None:
            session.process = {"pid": os.getppid(), "start_ticks": parent[1]}
            self.assertIs(self.call("read")["ok"], True)


if __name__ == "__main__":
    unittest.main()
