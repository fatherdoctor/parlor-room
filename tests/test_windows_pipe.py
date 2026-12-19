"""The Windows named pipe transport. Every pipe is local and synthetic."""

import contextlib
import ctypes
import dataclasses
import io
import json
import os
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room import windows_pipe
from parlor_room.windows_pipe import Channel, PipeServer, connect

ROOT = Path(__file__).resolve().parent.parent
NAMES = iter(range(10 ** 6))
# Only for answers that a test invents. What Windows itself allows is tested with accounts that exist.
OTHER_ACCOUNT = "S-1-5-21-1-2-3-1001"


@contextlib.contextmanager
def account_number(text):
    """The binary SID that Windows makes from its text."""
    sid = ctypes.c_void_p()
    windows_pipe.check(windows_pipe.ADVAPI.ConvertStringSidToSidW(ctypes.c_wchar_p(text), ctypes.byref(sid)))
    try:
        yield sid
    finally:
        windows_pipe.KERNEL.LocalFree(sid)


def account_exists(text):
    """Whether Windows finds an account for this SID. Its name is dropped: no test may print it."""
    name, domain = ctypes.create_unicode_buffer(256), ctypes.create_unicode_buffer(256)
    name_size, domain_size, kind = ctypes.c_uint32(256), ctypes.c_uint32(256), ctypes.c_int()
    with account_number(text) as sid:
        return bool(windows_pipe.ADVAPI.LookupAccountSidW(
            None, sid, name, ctypes.byref(name_size), domain, ctypes.byref(domain_size), ctypes.byref(kind)))


def built_in_accounts():
    """Accounts that Windows creates on every computer, by label. Their names are translated, but not their numbers."""
    # The number of a local account starts with the number of its computer, which Windows finds by the computer's name.
    sid, size, text = (ctypes.c_void_p * 32)(), ctypes.c_uint32(256), ctypes.c_void_p()
    domain, domain_size, kind = ctypes.create_unicode_buffer(256), ctypes.c_uint32(256), ctypes.c_int()
    windows_pipe.check(windows_pipe.ADVAPI.LookupAccountNameW(
        None, ctypes.c_wchar_p(os.environ["COMPUTERNAME"]), sid, ctypes.byref(size), domain, ctypes.byref(domain_size),
        ctypes.byref(kind)))
    windows_pipe.check(windows_pipe.ADVAPI.ConvertSidToStringSidW(sid, ctypes.byref(text)))
    try:
        computer = ctypes.wstring_at(text.value)
    finally:
        windows_pipe.KERNEL.LocalFree(text)
    return {"Guest": f"{computer}-501", "DefaultAccount": f"{computer}-503", "LOCAL SERVICE": "S-1-5-19"}


def unanswered(library, name):
    """Let one Windows call do its work and then report a failure.

    The output holds the right answer, so only the check of the result can refuse the peer.
    """
    real = getattr(library, name)

    def call(*arguments):
        real(*arguments)
        ctypes.set_last_error(5)
        return 0
    return patch.object(library, name, call)


def process_replaced(own_lookups=0):
    """The peer's process ended, and Windows gave its ID to a process of another account before the lookup.

    `own_lookups` first calls still answer truly: a client looks itself up before it looks up the server.
    """
    real, calls = windows_pipe.process_identity, []

    def lookup(pid):
        calls.append(pid)
        identity = real(pid)
        return identity if len(calls) <= own_lookups else dataclasses.replace(identity, sid=OTHER_ACCOUNT)
    return patch.object(windows_pipe, "process_identity", lookup)


def pipe_of_another_account():
    """The pipe belongs to another account, while the process ID leads to a process of this one."""
    def security(pipe):
        with windows_pipe.private_descriptor(OTHER_ACCOUNT) as descriptor:
            return windows_pipe.security_text(descriptor)
    return patch.object(windows_pipe, "pipe_security", security)


def unanswered_security():
    """GetSecurityInfo fills in the right answer and then reports a failure, which it returns as a code."""
    real = windows_pipe.ADVAPI.GetSecurityInfo

    def call(*arguments):
        real(*arguments)
        return 5
    return patch.object(windows_pipe.ADVAPI, "GetSecurityInfo", call)


class AnyHostTests(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "for hosts without named pipes")
    def test_other_hosts_can_import_the_module_but_not_open_a_pipe(self):
        for action in (lambda: PipeServer(r"\\.\pipe\sample"), lambda: connect(r"\\.\pipe\sample", 1)):
            with self.assertRaisesRegex(OSError, "need Windows"):
                action()


@unittest.skipUnless(os.name == "nt", "named pipes need Windows")
class PipeTests(unittest.TestCase):
    def setUp(self):
        # Runs last, when every connection is closed.
        self.addCleanup(lambda: self.assertEqual(windows_pipe.UNFINISHED, {}))
        self.name = rf"\\.\pipe\parlor-room-test-{os.getpid()}-{next(NAMES)}"
        self.server = PipeServer(self.name)
        self.addCleanup(self.server.close)

    def unproved_client(self):
        """A client that opens the pipe without the checks of `connect`, as any other program could."""
        pipe = windows_pipe.check_handle(windows_pipe.KERNEL.CreateFileW(
            self.name, windows_pipe.GENERIC_READ | windows_pipe.GENERIC_WRITE, 0, None, windows_pipe.OPEN_EXISTING,
            windows_pipe.FILE_FLAG_OVERLAPPED, None))
        channel = Channel(pipe, None, lambda channel: channel.pipe.close())
        self.addCleanup(channel.close)
        return channel

    def serve_one(self, reply=b"reply\n"):
        """Answer one request on another thread. Returns the list that receives the request and the peer."""
        seen = []

        def run():
            with self.server.accept(5) as channel:
                seen.extend((channel.readline(1024, 5), channel.peer))
                channel.sendall(reply, 5)
        thread = threading.Thread(target=run)
        thread.start()
        self.addCleanup(thread.join)
        return seen

    def assert_served(self):
        self.serve_one()
        with connect(self.name, 5) as client:
            client.sendall(b"request\n", 5)
            self.assertEqual(client.readline(1024, 5), b"reply\n")

    def assert_refused(self, *conditions):
        """The peer is cut off without an answer, the refusal is audited, and the next peer is served."""
        client = self.unproved_client()
        client.sendall(b"request\n", 5)
        log = io.StringIO()
        with contextlib.ExitStack() as stack:
            for condition in (*conditions, contextlib.redirect_stderr(log)):
                stack.enter_context(condition)
            with self.assertRaises(TimeoutError):
                self.server.accept(0.3).close()
        record = json.loads(log.getvalue())
        self.assertEqual((record["action"], record["result"]), ("pipe_request", "peer_refused"))
        self.assertEqual(client.readline(1024, 5), b"")
        client.close()
        self.assert_served()

    def test_a_peer_whose_process_id_is_not_answered_is_refused(self):
        self.assert_refused(unanswered(windows_pipe.KERNEL, "GetNamedPipeClientProcessId"))

    def test_a_peer_whose_token_cannot_be_opened_is_refused(self):
        self.assert_refused(unanswered(windows_pipe.ADVAPI, "OpenProcessToken"))

    def test_a_peer_whose_token_does_not_name_its_account_is_refused(self):
        self.assert_refused(unanswered(windows_pipe.ADVAPI, "GetTokenInformation"))

    def test_a_peer_whose_account_cannot_be_read_is_refused(self):
        self.assert_refused(unanswered(windows_pipe.ADVAPI, "ConvertSidToStringSidW"))

    def test_a_peer_whose_process_cannot_be_read_is_refused(self):
        self.assert_refused(unanswered(windows_pipe.KERNEL, "OpenProcess"))

    def test_a_peer_whose_start_time_is_not_answered_is_refused(self):
        self.assert_refused(unanswered(windows_pipe.KERNEL, "GetProcessTimes"))

    def test_a_peer_whose_pipe_security_is_not_answered_is_refused(self):
        self.assert_refused(unanswered_security())

    def test_a_peer_whose_process_id_leads_to_another_account_is_refused(self):
        self.assert_refused(process_replaced())

    def test_a_process_of_this_account_does_not_prove_a_pipe_of_another(self):
        self.assert_refused(pipe_of_another_account())

    def assert_client_gives_up(self, condition):
        with condition, self.assertRaises(PermissionError):
            connect(self.name, 1).close()
        self.assert_served()

    def test_a_client_gives_up_on_a_server_whose_process_id_is_not_answered(self):
        self.assert_client_gives_up(unanswered(windows_pipe.KERNEL, "GetNamedPipeServerProcessId"))

    def test_a_client_gives_up_when_the_process_id_leads_to_another_account(self):
        self.assert_client_gives_up(process_replaced(own_lookups=1))

    def test_a_client_gives_up_on_a_pipe_of_another_account_behind_a_reused_process_id(self):
        self.assert_client_gives_up(pipe_of_another_account())

    def test_a_client_gives_up_on_a_pipe_that_others_may_open(self):
        # The server process is this one, so every process lookup succeeds. Only the pipe itself can be refused.
        name = self.name + "-open"
        self.assertTrue(self.other_program_serves(name))
        with self.assertRaisesRegex(PermissionError, "another account may open it"):
            connect(name, 1).close()

    def own_a_new_pipe(self, account):
        """Make a pipe in the name of an account. Returns 0, or the Windows error code."""
        with windows_pipe.private_descriptor(account) as descriptor:
            attributes = windows_pipe.SecurityAttributes(
                ctypes.sizeof(windows_pipe.SecurityAttributes), descriptor, False)
            pipe = windows_pipe.KERNEL.CreateNamedPipeW(
                self.name + "-owned", windows_pipe.PIPE_ACCESS_DUPLEX | windows_pipe.FILE_FLAG_OVERLAPPED, 0, 1, 4096,
                4096, 0, ctypes.byref(attributes))
            code = ctypes.get_last_error()
        if pipe.value == windows_pipe.INVALID_HANDLE:
            return code
        pipe.close()
        return 0

    def give_a_pipe_away(self, account):
        """Make a pipe of this account and then name another owner. Returns 0, or the Windows error code."""
        owner, write_owner = 0x1, 0x80000
        pipe = windows_pipe.check_handle(windows_pipe.KERNEL.CreateNamedPipeW(
            self.name + "-given", windows_pipe.PIPE_ACCESS_DUPLEX | windows_pipe.FILE_FLAG_OVERLAPPED | write_owner, 0,
            1, 4096, 4096, 0, None))
        with contextlib.closing(pipe), account_number(account) as sid:
            return windows_pipe.ADVAPI.SetSecurityInfo(
                pipe, windows_pipe.SE_KERNEL_OBJECT, owner, sid, None, None, None)

    def test_windows_refuses_a_pipe_in_the_name_of_another_account(self):
        # The proof rests on this rule. Microsoft's pages describe it for other objects, so test it for a pipe.
        # The other accounts exist, so Windows cannot refuse them for being unknown. No message may show a SID.
        invalid_owner = 1307
        accounts = {"this account": self.server.sid, **built_in_accounts()}
        for label, account in accounts.items():
            with self.subTest(account=label):
                expected = 0
                if label != "this account":
                    expected = invalid_owner
                    self.assertTrue(account_exists(account), "Windows does not know this account")
                    self.assertFalse(account == self.server.sid, "The test runs as this account")
                self.assertEqual(self.own_a_new_pipe(account), expected)
                self.assertEqual(self.give_a_pipe_away(account), expected)

    def assert_interrupt_cuts_the_client_off(self, target, name, replacement):
        """Ctrl+C before `accept` returns leaves no client behind for the next call."""
        client = self.unproved_client()
        client.sendall(b"request\n", 5)
        with patch.object(target, name, replacement), self.assertRaises(KeyboardInterrupt):
            self.server.accept(5)
        self.assertEqual(client.readline(1024, 1), b"")
        client.close()
        self.assert_served()

    @staticmethod
    def interrupt(*_):
        raise KeyboardInterrupt

    @contextlib.contextmanager
    def interruption(self, action):
        """Ctrl+C ends the action. Its frames live on in the traceback, so only an explicit close lets go of a pipe."""
        try:
            action()
        except KeyboardInterrupt:
            yield
        else:
            self.fail("The action was not interrupted")

    @staticmethod
    def interrupted_after(name):
        """Windows does its work, and Ctrl+C arrives before Python has stored the result."""
        real = getattr(windows_pipe.KERNEL, name)

        def call(*arguments):
            real(*arguments)
            raise KeyboardInterrupt
        return patch.object(windows_pipe.KERNEL, name, call)

    def test_an_interrupt_as_the_client_connects_cuts_it_off(self):
        real = windows_pipe.overlapped

        def connected(*arguments):
            with contextlib.suppress(OSError):
                real(*arguments)
            raise KeyboardInterrupt
        client = self.unproved_client()
        with patch.object(windows_pipe, "overlapped", connected), self.assertRaises(KeyboardInterrupt):
            self.server.accept(5)
        self.assertEqual(client.readline(1024, 1), b"")
        client.close()
        self.assert_served()

    def test_an_interrupt_during_the_proof_cuts_the_client_off(self):
        self.assert_interrupt_cuts_the_client_off(windows_pipe, "prove_peer", self.interrupt)

    def test_an_interrupt_after_the_proof_cuts_the_client_off(self):
        self.assert_interrupt_cuts_the_client_off(windows_pipe, "Channel", self.interrupt)

    def test_an_interrupted_server_close_gives_up_the_name(self):
        client = self.unproved_client()
        self.server.accept(5)
        with patch.object(windows_pipe, "overlapped", self.interrupt), self.assertRaises(KeyboardInterrupt):
            self.server.close()
        self.assertEqual(client.readline(1024, 1), b"")
        client.close()
        # This fails while any earlier server still has the name.
        PipeServer(self.name).close()

    def assert_interrupted_close_cuts_the_client_off(self, step):
        client = self.unproved_client()
        channel = self.server.accept(5)
        with patch.object(windows_pipe, step, self.interrupt), self.assertRaises(KeyboardInterrupt):
            channel.close()
        self.assertEqual(client.readline(1024, 1), b"")
        client.close()
        self.assert_served()

    def test_an_interrupt_before_the_last_wait_cuts_the_client_off(self):
        self.assert_interrupted_close_cuts_the_client_off("deadline_after")

    def test_an_interrupt_during_the_last_wait_cuts_the_client_off(self):
        self.assert_interrupted_close_cuts_the_client_off("overlapped")

    def test_an_interrupt_while_the_server_is_made_gives_up_the_name(self):
        name, real = self.name + "-made", windows_pipe.private_descriptor

        @contextlib.contextmanager
        def interrupted(sid):
            with real(sid) as descriptor:
                yield descriptor
            raise KeyboardInterrupt
        def make():
            with patch.object(windows_pipe, "private_descriptor", interrupted):
                PipeServer(name)
        with self.interruption(make):
            PipeServer(name).close()

    def test_an_interrupt_as_the_pipe_is_made_gives_up_the_name(self):
        name = self.name + "-made"
        with self.interrupted_after("CreateNamedPipeW"), self.assertRaises(KeyboardInterrupt):
            PipeServer(name)
        PipeServer(name).close()

    def assert_interrupted_client_lets_go(self, step, replacement=None):
        def open_pipe():
            with patch.object(windows_pipe, step, replacement or self.interrupt):
                connect(self.name, 1)
        with self.interruption(open_pipe):
            self.assert_served()

    def test_a_client_interrupted_as_the_pipe_opens_lets_go(self):
        with self.interrupted_after("CreateFileW"), self.assertRaises(KeyboardInterrupt):
            connect(self.name, 1)
        self.assert_served()

    def test_a_client_interrupted_before_the_proof_lets_go(self):
        real, opened = windows_pipe.check_handle, []

        def interrupted(handle):
            if isinstance(handle, windows_pipe.OwnedHandle):
                opened.append(real(handle))
                raise KeyboardInterrupt
            return real(handle)
        self.assert_interrupted_client_lets_go("check_handle", interrupted)
        self.assertEqual([handle.value for handle in opened], [None])

    def test_a_client_interrupted_during_the_proof_lets_go(self):
        self.assert_interrupted_client_lets_go("prove_peer")

    def test_a_client_interrupted_after_the_proof_lets_go(self):
        self.assert_interrupted_client_lets_go("Channel")

    def test_each_end_learns_the_process_at_the_other(self):
        seen = self.serve_one()
        code = ("import sys; from parlor_room.windows_pipe import connect\n"
                "with connect(sys.argv[1], 5) as pipe:\n"
                "    pipe.sendall(b'request\\n', 5); print(pipe.peer.pid, pipe.readline(99, 5) == b'reply\\n')")
        child = subprocess.Popen([getattr(sys, "_base_executable", sys.executable), "-c", code, self.name], cwd=ROOT,
                                 stdout=subprocess.PIPE, text=True)
        output, _ = child.communicate(timeout=20)
        self.assertEqual(output.split(), [str(os.getpid()), "True"])
        self.assertEqual(seen[0], b"request\n")
        self.assertEqual(seen[1].pid, child.pid)
        self.assertTrue(seen[1].sid == self.server.sid, "The peer has another account")
        self.assertGreater(seen[1].started, windows_pipe.process_identity(os.getpid()).started)

    def test_only_this_account_may_open_the_pipe(self):
        text, descriptor = ctypes.c_void_p(), ctypes.c_void_p()
        advapi = windows_pipe.ADVAPI
        kernel_object, owner_and_dacl = 6, 1 | 4
        self.assertEqual(advapi.GetSecurityInfo(self.server.pipe, kernel_object, owner_and_dacl, None, None, None,
                                                None, ctypes.byref(descriptor)), 0)
        self.assertTrue(advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW(
            descriptor, 1, owner_and_dacl, ctypes.byref(text), None))
        self.addCleanup(windows_pipe.KERNEL.LocalFree, descriptor)
        self.addCleanup(windows_pipe.KERNEL.LocalFree, text)
        sid = self.server.sid
        self.assertTrue(ctypes.wstring_at(text.value) == f"O:{sid}D:P(A;;FA;;;{sid})", "Others may open the pipe")

    def other_program_serves(self, name):
        """Serve a name as a program that wants to share it would. Returns whether Windows allowed it."""
        pipe = windows_pipe.KERNEL.CreateNamedPipeW(
            name, windows_pipe.PIPE_ACCESS_DUPLEX | windows_pipe.FILE_FLAG_OVERLAPPED, 0, 255, 4096, 4096, 0, None)
        if pipe.value in (None, windows_pipe.INVALID_HANDLE):
            return False
        self.addCleanup(pipe.close)
        return True

    def test_no_other_program_can_join_the_name(self):
        self.assertFalse(self.other_program_serves(self.name))
        self.assert_served()

    def test_the_server_does_not_join_a_taken_name(self):
        name = self.name + "-taken"
        self.assertTrue(self.other_program_serves(name))
        with self.assertRaises(OSError):
            PipeServer(name).close()

    def test_the_pipe_is_made_to_refuse_network_clients(self):
        real, modes = windows_pipe.KERNEL.CreateNamedPipeW, []

        def spy(*arguments):
            modes.append(arguments[2])
            return real(*arguments)
        with patch.object(windows_pipe.KERNEL, "CreateNamedPipeW", spy):
            PipeServer(self.name + "-mode").close()
        reject_remote_clients = 0x8
        self.assertEqual([mode & reject_remote_clients for mode in modes], [reject_remote_clients])

    def open_over_the_network(self, name):
        """Open a pipe of this computer through its network address. Returns 0, or the Windows error code."""
        pipe = windows_pipe.KERNEL.CreateFileW(
            name.replace("\\\\.", r"\\127.0.0.1"), windows_pipe.GENERIC_READ | windows_pipe.GENERIC_WRITE, 0, None,
            windows_pipe.OPEN_EXISTING, windows_pipe.FILE_FLAG_OVERLAPPED, None)
        code = ctypes.get_last_error()
        if pipe.value == windows_pipe.INVALID_HANDLE:
            return code
        pipe.close()
        return 0

    def test_a_network_client_cannot_open_the_pipe(self):
        # The same pipe without the refusal shows that the network route works. Without a route nothing is proved.
        with patch.object(windows_pipe, "PIPE_REJECT_REMOTE_CLIENTS", 0):
            control = PipeServer(self.name + "-control")
        self.addCleanup(control.close)
        route = self.open_over_the_network(self.name + "-control")
        if route:
            self.skipTest(f"no network route to a pipe on this computer (Windows error {route})")
        access_denied = 5
        self.assertEqual(self.open_over_the_network(self.name), access_denied)
        self.assert_served()

    def test_the_server_cannot_act_as_the_client(self):
        kernel, advapi = windows_pipe.KERNEL, windows_pipe.ADVAPI
        kernel.GetCurrentThread.restype = ctypes.c_void_p
        with connect(self.name, 5) as client, self.server.accept(5) as channel:
            client.sendall(b"request\n", 5)
            # Windows lets a server act as a client only after it read something.
            channel.readline(1024, 5)
            token = ctypes.c_void_p()
            self.assertTrue(advapi.ImpersonateNamedPipeClient(self.server.pipe))
            try:
                opened = advapi.OpenThreadToken(ctypes.c_void_p(kernel.GetCurrentThread()), windows_pipe.TOKEN_QUERY,
                                                True, ctypes.byref(token))
                code = ctypes.get_last_error()
            finally:
                advapi.RevertToSelf()
            if opened:
                kernel.CloseHandle(token)
            cannot_open_anonymous = 1347
            self.assertEqual((opened, code), (0, cannot_open_anonymous))
            client.close()

    def test_a_silent_peer_does_not_hold_the_pipe(self):
        client = self.unproved_client()
        started = time.monotonic()
        with self.server.accept(5) as channel, self.assertRaises(TimeoutError):
            channel.readline(1024, 0.2)
        self.assertLess(time.monotonic() - started, 3)
        client.close()
        self.assert_served()

    def test_a_peer_that_never_stops_writing_does_not_hold_the_pipe(self):
        client = self.unproved_client()
        stop = threading.Event()

        def flood():
            with contextlib.suppress(OSError):
                while not stop.is_set():
                    client.sendall(b"x" * windows_pipe.BUFFER, 5)
        channel = self.server.accept(5)
        threads = [threading.Thread(target=flood) for _ in range(4)]
        for thread in threads:
            thread.start()
        started = time.monotonic()
        # This ends the flood if the server does not.
        timer = threading.Timer(windows_pipe.LINGER_SECONDS + 3, stop.set)
        timer.start()
        channel.close()
        taken = time.monotonic() - started
        timer.cancel()
        stop.set()
        for thread in threads:
            thread.join()
        self.assertLess(taken, windows_pipe.LINGER_SECONDS + 1.5)

    def test_no_call_starts_after_its_deadline(self):
        client = self.unproved_client()
        with self.server.accept(5) as channel:
            client.sendall(b"ready\n", 5)
            with self.assertRaises(TimeoutError):
                channel.readline(1024, 0)
            self.assertEqual(channel.readline(1024, 5), b"ready\n")
            client.close()

    def test_an_interrupt_leaves_no_call_behind(self):
        client = self.unproved_client()
        real, calls = windows_pipe.KERNEL.ReadFile, []

        def interrupted(*arguments):
            real(*arguments)
            calls.append(arguments)
            raise KeyboardInterrupt
        with self.server.accept(5) as channel:
            with patch.object(windows_pipe.KERNEL, "ReadFile", interrupted), self.assertRaises(KeyboardInterrupt):
                channel.readline(1024, 5)
            client.sendall(b"later\n", 5)
            self.assertEqual(channel.readline(1024, 5), b"later\n")
            self.assertEqual(calls[0][1].raw.strip(b"\0"), b"", "Windows no longer writes to the old buffer")
            client.close()

    def assert_memory_is_kept(self, expected, cancel, result):
        """A read passes its deadline, and its cleanup ends in `expected` while Windows still has the read."""
        kernel = windows_pipe.KERNEL
        client = self.unproved_client()
        real, buffers = kernel.ReadFile, []

        def spy(*arguments):
            buffers.append(arguments[1])
            return real(*arguments)
        with self.server.accept(5) as channel:
            with (patch.object(kernel, "ReadFile", spy), patch.object(kernel, "CancelIoEx", cancel),
                  patch.object(kernel, "GetOverlappedResult", result), self.assertRaises(expected)):
                channel.readline(1024, 0.1)
            [(call, event, start)] = windows_pipe.UNFINISHED.values()
            self.assertEqual(call.internal, windows_pipe.STATUS_PENDING)
            self.assertTrue(any(cell.cell_contents is buffers[0] for cell in start.__closure__))
            # Windows still finishes the read, with the buffer, the record and the event that were kept.
            client.sendall(b"late\n", 5)
            self.assertEqual(kernel.WaitForSingleObject(event, 5000), windows_pipe.WAIT_OBJECT_0)
            self.assertEqual((call.internal, call.internal_high), (0, 5))
            self.assertTrue(buffers[0].raw.startswith(b"late\n"))
            windows_pipe.UNFINISHED.clear()
            client.close()

    def test_an_interrupt_before_the_cancel_keeps_the_memory(self):
        self.assert_memory_is_kept(KeyboardInterrupt, self.interrupt, self.interrupt)

    def test_an_interrupt_while_waiting_for_the_end_keeps_the_memory(self):
        self.assert_memory_is_kept(KeyboardInterrupt, lambda *_: 1, self.interrupt)

    def test_an_end_that_windows_does_not_confirm_keeps_the_memory(self):
        self.assert_memory_is_kept(TimeoutError, lambda *_: 0, lambda *_: 0)

    def test_a_finished_call_closes_its_event(self):
        real, events = windows_pipe.KERNEL.CreateEventW, []

        def spy(*arguments):
            events.append(real(*arguments))
            return events[-1]
        client = self.unproved_client()
        with self.server.accept(5) as channel:
            with patch.object(windows_pipe.KERNEL, "CreateEventW", spy):
                with self.assertRaises(TimeoutError):
                    channel.readline(1024, 0.1)
                client.sendall(b"request\n", 5)
                self.assertEqual(channel.readline(1024, 5), b"request\n")
            client.close()
        self.assertEqual([event.value for event in events], [None] * 3)

    def test_a_closed_connection_cannot_reach_the_next_peer(self):
        first = self.unproved_client()
        old = self.server.accept(5)
        with self.assertRaisesRegex(ValueError, "still open"):
            self.server.accept(1)
        first.close()
        old.close()
        self.serve_one()
        with connect(self.name, 5) as client:
            for action in (lambda: old.readline(1024, 1), lambda: old.sendall(b"old\n", 1)):
                with self.assertRaisesRegex(ValueError, "closed"):
                    action()
            old.close()
            client.sendall(b"request\n", 5)
            self.assertEqual(client.readline(1024, 5), b"reply\n")

    def test_closing_the_server_ends_its_connection(self):
        client = self.unproved_client()
        channel = self.server.accept(5)
        client.close()
        self.server.close()
        with self.assertRaisesRegex(ValueError, "closed"):
            channel.readline(1024, 1)

    def test_a_slow_client_still_gets_the_reply(self):
        self.serve_one()
        with connect(self.name, 5) as client:
            client.sendall(b"request\n", 5)
            time.sleep(0.4)
            self.assertEqual(client.readline(1024, 5), b"reply\n")

    def test_a_peer_that_leaves_does_not_stop_the_server(self):
        self.unproved_client().close()
        self.assert_served()

    def test_a_line_is_bounded_and_the_rest_stays_for_the_next_read(self):
        client = self.unproved_client()
        client.sendall(b"123456789\nnext\ncut off", 5)
        with self.server.accept(5) as channel:
            self.assertEqual([channel.readline(limit, 5) for limit in (4, 99, 99)], [b"1234", b"56789\n", b"next\n"])
            client.close()
            self.assertEqual(channel.readline(99, 5), b"cut off")
            self.assertEqual(channel.readline(99, 5), b"")

    def test_a_reply_larger_than_the_pipe_arrives_whole(self):
        reply = b"x" * (5 * windows_pipe.BUFFER) + b"\n"
        self.serve_one(reply)
        with connect(self.name, 5) as client:
            client.sendall(b"request\n", 5)
            time.sleep(0.3)
            self.assertEqual(client.readline(len(reply), 5), reply)

    def test_a_second_client_waits_for_its_turn(self):
        with connect(self.name, 5), self.server.accept(5), self.assertRaises(TimeoutError):
            connect(self.name, 0.2)
        self.assert_served()

    def test_only_a_plain_local_name_is_accepted(self):
        for name in (r"\\server\pipe\sample", r"\\.\pipe\a\b", r"\\.\pipe" + "\\", r"C:\sample", "sample", None):
            with self.subTest(name), self.assertRaises(ValueError):
                connect(name, 1)


if __name__ == "__main__":
    unittest.main()
