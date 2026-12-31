"""Two enrolled, synthetic registrations through the real loopback services."""

import contextlib
import http.client
import io
import json
import os
import stat
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import registry
from parlor_room.access import COOKIE, Access
from parlor_room.main import remote_listeners
from parlor_room.remote import connector, connector_cli, pins, protocol
from parlor_room.remote.connector_file import Store
from parlor_room.remote.hosts import Conflict
from parlor_room.remote.local_chats import LocalChats
from parlor_room.server import Server
from parlor_room.sessions import Settings
from test_history_paging import claude_row, encode
from test_remote_pins import HAS_OPENSSL, make_cert


LOOPBACK = "127.0.0.1"


@contextlib.contextmanager
def serve(settings):
    with Server(settings) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join(5)
            if thread.is_alive():
                raise RuntimeError("The browser fixture did not stop")


class Browser:
    def __init__(self, server):
        self.port = server.server_port
        self.authority = LOOPBACK

    @contextlib.contextmanager
    def open(self, method, path, cookie=None, body=None, overrides=None):
        connection = http.client.HTTPConnection(LOOPBACK, self.port, timeout=8)
        headers = {"Host": self.authority, "Origin": f"http://{self.authority}"}
        if cookie:
            headers["Cookie"] = f"{COOKIE}={cookie}"
        if overrides:
            headers.update(overrides)
        if body is not None:
            body = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        try:
            connection.request(method, path, body, headers)
            with connection.getresponse() as response:
                yield response
        finally:
            connection.close()

    def call(self, *args, **kwargs):
        with self.open(*args, **kwargs) as response:
            data = response.read() if response.getheader("Content-Type", "").startswith("application/json") else b""
            return response.status, json.loads(data) if data else None


def site(root, certificate=None):
    config = {"bind": LOOPBACK, "port": 0, "hosts": [LOOPBACK], "clients": [f"{LOOPBACK}/32"],
              "sessions": [], "access_file": str(root / "access.json"), "allow_private_http_trial": True}
    if certificate is not None:
        cert, key = certificate
        config["remote"] = {"binds": [LOOPBACK], "port": 0, "clients": [f"{LOOPBACK}/32"],
                            "certificate": str(cert), "private_key": str(key),
                            "state_file": str(cert.parent / "hosts.json")}
    return Settings(config)


def account(access, role):
    access.change(lambda record: record["accounts"].append({"id": role, "label": role.title(), "role": role}))
    return access.redeem(access.issue(account=role))


def new_registration(folder, label):
    folder.mkdir(mode=0o700)
    registrations = folder / "registrations"
    registrations.mkdir(mode=0o700)
    transcript = folder / "conversation.jsonl"
    transcript.write_bytes(encode(claude_row([label], 1)) + b"\n")
    transcript.chmod(0o600)
    registry.link(registrations, "claude", transcript=str(transcript), pid=os.getpid(), identifier="sample")
    return transcript


def second_registration(folder, identifier, label):
    """One more read-only registration in the same folder, for a second chat of one connector."""
    transcript = folder / f"{identifier}.jsonl"
    transcript.write_bytes(encode(claude_row([label], 1)) + b"\n")
    transcript.chmod(0o600)
    registry.link(folder / "registrations", "claude", transcript=str(transcript), pid=os.getpid(),
                  identifier=identifier)
    return transcript


def running_connector(folder, problems):
    stop = threading.Event()

    def work():
        try:
            connector.run(folder, [folder], stop)
        except connector.RemoteError as exc:
            problems.append(exc.word)
        except Exception as exc:
            problems.append(type(exc).__name__)

    thread = threading.Thread(target=work, daemon=True)
    thread.start()

    def end():
        stop.set()
        thread.join(8)
        if thread.is_alive():
            raise RuntimeError("The connector fixture did not stop")
    return end


@unittest.skipUnless(HAS_OPENSSL, "the system openssl makes the temporary certificate")
class RemoteFlowTests(unittest.TestCase):
    def wait_for_chats(self, browser, viewer, expected):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            status, data = browser.call("GET", "/api/sessions", viewer)
            self.assertEqual(status, 200)
            rows = {row["id"]: row for row in data["sessions"] if "host" in row}
            if set(rows) == set(expected) and all(row["host"]["state"] == "connected" for row in rows.values()):
                return rows
            time.sleep(0.04)
        self.fail("The expected remote sessions did not become connected")

    def snapshot(self, response, expected):
        self.assertEqual(response.status, 200)
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            line = response.readline(1024 * 1024)
            if not line:
                break
            if line.startswith(b"data: ") and line.strip() != b"data: {}":
                shown = json.loads(line.removeprefix(b"data: "))
                if any(event.get("text") == expected for event in shown["events"]):
                    return shown
        self.fail("No snapshot came through the browser stream")

    def check_private(self, path, mode):
        info = path.stat(follow_symlinks=False)
        self.assertEqual((info.st_uid, stat.S_IMODE(info.st_mode)), (os.geteuid(), mode))

    def test_two_connectors_and_scoped_revocation(self):
        with (tempfile.TemporaryDirectory(prefix="remote-flow-") as temp, contextlib.ExitStack() as stack,
              contextlib.redirect_stderr(io.StringIO()) as audit):
            root = Path(temp)
            trust = root / "remote"
            trust.mkdir(mode=0o700)
            cert, key = make_cert(trust)
            access = Access(str(root / "access.json"))
            owner = access.redeem(access.issue())
            settings = site(root, (cert, key))
            viewer = account(settings.access, "viewer")
            operator = account(settings.access, "operator")
            service = stack.enter_context(remote_listeners(settings))
            browser = Browser(stack.enter_context(serve(settings)))
            self.assertEqual(browser.call("GET", "/", owner)[0], 200)
            self.assertNotEqual(service.addresses[0][1], browser.port)
            url = f"https://{LOOPBACK}:{service.addresses[0][1]}"
            certificate = pins.pem_pin(cert)
            self.assertEqual(browser.call("GET", "/api/hosts", owner), (200, {"hosts": []}))
            self.assertEqual(browser.call("GET", "/api/hosts")[0], 401)
            for cookie in (viewer, operator):
                self.assertEqual(browser.call("GET", "/api/hosts", cookie)[0], 403)
                self.assertEqual(browser.call("POST", "/api/hosts", cookie, {"label": "Refused"})[0], 403)
            self.assertEqual(browser.call("POST", "/api/hosts", owner, {"label": "Refused"},
                                          {"Origin": "http://127.0.0.2"})[0], 403)
            self.assertEqual(browser.call("GET", "/api/hosts", owner, overrides={"Host": "127.0.0.2"})[0], 403)

            exposed = [owner, viewer, operator]
            hosts, chats, folders, texts, problems = [], [], [], [], []
            for index in (1, 2):
                label = f"Bench {index}"
                text = f"Synthetic answer from bench {index}"
                status, row = browser.call("POST", "/api/hosts", owner, {"label": label, "providers": ["claude"]})
                self.assertEqual(status, 201)
                host = row["id"]
                self.assertEqual(row["command"], f"parlor-room host code CONFIG --host {host} --provider claude")
                folder = root / f"connector-{index}"
                transcript = new_registration(folder, text)
                code = service.hosts.issue_code(host, "claude", chat=f"sample-{index}")
                with Store(folder) as store:
                    local = LocalChats(folder, [folder])
                    chat = connector.enroll(store, url, certificate, host, code, local, "sample")
                    exposed.extend((code, store.read()["key"]))
                for path, mode in ((folder, 0o700), (folder / "connector.json", 0o600),
                                   (folder / "lock", 0o600), (transcript, 0o600)):
                    self.check_private(path, mode)
                hosts.append(host)
                chats.append(chat)
                folders.append(folder)
                texts.append(text)

            end_first = running_connector(folders[0], problems)
            stack.callback(end_first)
            stack.callback(running_connector(folders[1], problems))
            self.wait_for_chats(browser, viewer, chats)
            with patch("parlor_room.server.STREAM_POLL_SECONDS", 0.05):
                for chat, own, other in zip(chats, texts, reversed(texts)):
                    with browser.open("GET", f"/api/events?session={chat}", viewer) as stream:
                        snapshot = self.snapshot(stream, own)
                        events = [event["text"] for event in snapshot["events"] if "text" in event]
                        self.assertIn(own, events)
                        self.assertNotIn(other, events)
                        self.assertFalse(snapshot.get("send", False))
                    self.assertEqual(browser.call("GET", f"/api/history?session={chat}", owner)[0], 404)
                    self.assertEqual(browser.call("GET", f"/api/picture?session={chat}", owner)[0], 404)
                end_first()
                restarted = "Synthetic answer after connector restart"
                with (folders[0] / "conversation.jsonl").open("ab") as transcript:
                    transcript.write(encode(claude_row([restarted], 2)) + b"\n")
                stack.callback(running_connector(folders[0], problems))
                self.wait_for_chats(browser, viewer, chats)
                with browser.open("GET", f"/api/events?session={chats[0]}", viewer) as stream:
                    self.snapshot(stream, restarted)
                    response = browser.call("POST", "/api/hosts/remove", owner,
                                            {"id": hosts[0], "revision": 1})
                    self.assertEqual(response, (200, {"ok": True}))
                    tail = stream.read()
                    self.assertNotIn(texts[0].encode(), tail)
                    self.assertNotIn(restarted.encode(), tail)
                self.wait_for_chats(browser, viewer, chats[1:])
                self.assertEqual(browser.call("GET", f"/api/events?session={chats[0]}", viewer)[0], 404)
                with browser.open("GET", f"/api/events?session={chats[1]}", viewer) as stream:
                    self.assertIn(texts[1], [event.get("text") for event in self.snapshot(stream, texts[1])["events"]])
            self.assertTrue(set(problems) <= {"remote_auth_refused"})
            for path in (cert, key, trust / "hosts.json", trust / "hosts.json.lock"):
                self.check_private(path, 0o600)
            owner_data = json.dumps(browser.call("GET", "/api/hosts", owner)[1])
            self.assertFalse(any(value in audit.getvalue() or value in owner_data for value in exposed),
                             "A fixture credential escaped through a public surface")

    def test_unconfirmed_leave_recovers_through_one_run_of_the_loop(self):
        """A leave whose reply is lost keeps the local record; a leave the console answers for itself
        is confirmed at once. One run of the loop then drops only the chat the console confirms is
        gone, and a second chat stays through the recovery and the retry."""

        real_post = connector.post

        def lost_after_removal(state, route, body, **kw):
            answer = real_post(state, route, body, **kw)
            if route == protocol.LEAVE:
                raise connector.RemoteError("invalid_reply")  # the console removed it; the reply never came
            return answer

        def lost_before_delivery(state, route, body, **kw):
            if route == protocol.LEAVE:
                raise connector.RemoteError("invalid_reply")  # the request never reached the console
            return real_post(state, route, body, **kw)

        cases = (
            # (name, the console already dropped the chat, the reply fault, the leave's exit status,
            #  the bindings after one run of the loop, the retry's exit status)
            ("after the removal", False, lost_after_removal, 1, {"chat-b"}, 1),
            ("before the delivery", False, lost_before_delivery, 1, {"chat-a", "chat-b"}, 0),
            ("a confirmed answer", True, None, 0, {"chat-b"}, 1),
        )
        for name, gone, lose, status, after_recovery, retry in cases:
            with (self.subTest(case=name), tempfile.TemporaryDirectory(prefix="remote-leave-") as temp,
                  contextlib.ExitStack() as stack, contextlib.redirect_stderr(io.StringIO())):
                root = Path(temp)
                trust = root / "remote"
                trust.mkdir(mode=0o700)
                cert, key = make_cert(trust)
                access = Access(str(root / "access.json"))
                owner = access.redeem(access.issue())
                settings = site(root, (cert, key))
                service = stack.enter_context(remote_listeners(settings))
                browser = Browser(stack.enter_context(serve(settings)))
                created, row = browser.call("POST", "/api/hosts", owner,
                                            {"label": "Bench", "providers": ["claude"]})
                self.assertEqual(created, 201)
                host = row["id"]
                url = f"https://{LOOPBACK}:{service.addresses[0][1]}"
                certificate = pins.pem_pin(cert)
                folder = root / "connector"
                new_registration(folder, "Synthetic answer from bench")
                second_registration(folder, "second", "Synthetic answer from bench two")
                for identifier, chat in (("sample", "chat-a"), ("second", "chat-b")):
                    code = service.hosts.issue_code(host, "claude", chat=chat)
                    with Store(folder) as store:
                        connector.enroll(store, url, certificate, host, code,
                                         LocalChats(folder, [folder]), identifier)

                # The leave command under test, on the first chat.
                command = SimpleNamespace(connector_action="leave", folder=folder, chat="chat-a")
                err, out = io.StringIO(), io.StringIO()
                if gone:
                    # The console drops the chat by another way before the leave, so its answer will
                    # be the definite one that the chat is no longer bound.
                    service.hosts.remove_chat("chat-a", host=host, revision=1)
                if lose is None:
                    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                        self.assertEqual(connector_cli.run(command), status)
                    # A definite answer confirms the removal: the record drops at once, never "unconfirmed".
                    self.assertNotIn("unconfirmed", err.getvalue())
                    self.assertIn("Binding removed.", out.getvalue())
                    kept = {"chat-b"}
                else:
                    with patch.object(connector_cli.connector, "post", side_effect=lose), \
                         contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                        self.assertEqual(connector_cli.run(command), status)
                    self.assertIn("unconfirmed", err.getvalue())
                    kept = {"chat-a", "chat-b"}
                with Store(folder) as store:
                    self.assertEqual(set(store.bindings()), kept)

                # One run of the loop reconciles: only the chat the console confirms gone leaves.
                with Store(folder) as store:
                    connector.Connector(store, LocalChats(folder, [folder])).step()
                    self.assertEqual(set(store.bindings()), after_recovery)

                # The retry then settles the record: the confirmed missing chat is gone either way,
                # and the second chat survives.
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(connector_cli.run(command), retry)
                with Store(folder) as store:
                    self.assertEqual(set(store.bindings()), {"chat-b"})

    def test_a_removed_computer_returns_through_a_fresh_folder(self):
        """The guide of a computer that comes back after removal: stop its connector, keep its folder,
        make a fresh private folder, register the chat there, and use that folder for enrollment and
        startup. The new host then shows the chat, the removed ID stays removed, and another host
        keeps its chats. The like cases stand together in one table: the folder of the removed
        computer refuses the enrollment again, and only a fresh folder carries the computer back.
        The guide's own text is checked first, so the walk proves the steps the guide names."""

        # The deliverable is the guide's text. The old guide named no fresh folder and no kept old
        # folder, so every phrase below is one it does not hold: this fails against it and passes
        # against the revised steps, which the walk below then runs for real.
        guide = (Path(__file__).resolve().parent.parent / "docs" / "remote-hosts.md").read_text(encoding="utf-8")
        for named in ("### Connect the computer again", "#connect-the-computer-again",
                      "Stop the old connector", "Keep the old folder", "Make a fresh private folder",
                      "Register each chat in the fresh folder",
                      "enroll and start the connector with the fresh folder"):
            self.assertTrue(named in guide, f"The guide does not name the step: {named}")

        cases = (
            # (name, the folder the return enrolls in, the chat set the console then shows)
            ("the folder of the removed computer", "old", {"chat-other"}),
            ("a fresh folder", "fresh", {"chat-new", "chat-other"}),
        )
        for name, place, shown in cases:
            with (self.subTest(case=name), tempfile.TemporaryDirectory(prefix="remote-return-") as temp,
                  contextlib.ExitStack() as stack, contextlib.redirect_stderr(io.StringIO()) as audit):
                root = Path(temp)
                trust = root / "remote"
                trust.mkdir(mode=0o700)
                cert, key = make_cert(trust)
                access = Access(str(root / "access.json"))
                owner = access.redeem(access.issue())
                settings = site(root, (cert, key))
                viewer = account(settings.access, "viewer")
                service = stack.enter_context(remote_listeners(settings))
                browser = Browser(stack.enter_context(serve(settings)))
                url = f"https://{LOOPBACK}:{service.addresses[0][1]}"
                certificate = pins.pem_pin(cert)
                exposed, problems = [], []

                # One computer that will be removed and one other computer that keeps its chat.
                status, made = browser.call("POST", "/api/hosts", owner,
                                            {"label": "Bench One", "providers": ["claude"]})
                self.assertEqual(status, 201)
                gone_id = made["id"]
                old_folder = root / "connector-one"
                new_registration(old_folder, "Synthetic answer from bench one")
                code = service.hosts.issue_code(gone_id, "claude", chat="chat-old")
                exposed.append(code)
                with Store(old_folder) as store:
                    connector.enroll(store, url, certificate, gone_id, code,
                                     LocalChats(old_folder, [old_folder]), "sample")
                    exposed.append(store.read()["key"])
                status, made = browser.call("POST", "/api/hosts", owner,
                                            {"label": "Bench Two", "providers": ["claude"]})
                self.assertEqual(status, 201)
                kept_folder = root / "connector-two"
                new_registration(kept_folder, "Synthetic answer from bench two")
                code = service.hosts.issue_code(made["id"], "claude", chat="chat-other")
                exposed.append(code)
                with Store(kept_folder) as store:
                    connector.enroll(store, url, certificate, made["id"], code,
                                     LocalChats(kept_folder, [kept_folder]), "sample")
                    exposed.append(store.read()["key"])

                end_old = running_connector(old_folder, problems)
                stack.callback(end_old)
                stack.callback(running_connector(kept_folder, problems))
                self.wait_for_chats(browser, viewer, {"chat-old", "chat-other"})

                # The owner removes the first computer. The second host keeps its chat.
                self.assertEqual(browser.call("POST", "/api/hosts/remove", owner,
                                              {"id": gone_id, "revision": 1}), (200, {"ok": True}))
                self.wait_for_chats(browser, viewer, {"chat-other"})
                self.assertEqual(browser.call("GET", "/api/events?session=chat-old", viewer)[0], 404)

                # Step one of the return: stop the old connector. Its folder stays as it is.
                end_old()

                # A new grant, which has a new ID, and a link for it.
                status, made = browser.call("POST", "/api/hosts", owner,
                                            {"label": "Bench One again", "providers": ["claude"]})
                self.assertEqual(status, 201)
                back_id = made["id"]
                self.assertNotEqual(back_id, gone_id)
                code = service.hosts.issue_code(back_id, "claude", chat="chat-new")
                exposed.append(code)

                if place == "old":
                    # The fault the guide prevents: the old folder still holds the identity of the
                    # removed computer, so the identity check of `enroll` refuses it and nothing in
                    # the folder changes. The message is asserted because the next check of `enroll`
                    # — the same local id already has a binding — raises the same ValueError and
                    # would hide which check did the refusing.
                    with self.assertRaisesRegex(ValueError, "does not match this connector"):
                        with Store(old_folder) as store:
                            connector.enroll(store, url, certificate, back_id, code,
                                             LocalChats(old_folder, [old_folder]), "sample")
                else:
                    # The guide's steps: a fresh private folder, the chat registered in it, and that
                    # same folder for the enrollment and for the startup.
                    fresh = root / "connector-one-again"
                    new_registration(fresh, "Synthetic answer from bench one again")
                    self.check_private(fresh, 0o700)
                    with Store(fresh) as store:
                        chat = connector.enroll(store, url, certificate, back_id, code,
                                                LocalChats(fresh, [fresh]), "sample")
                        exposed.append(store.read()["key"])
                    self.assertEqual(chat, "chat-new")
                    self.check_private(fresh / "connector.json", 0o600)
                    stack.callback(running_connector(fresh, problems))
                    with patch("parlor_room.server.STREAM_POLL_SECONDS", 0.05):
                        self.wait_for_chats(browser, viewer, shown)
                        with browser.open("GET", f"/api/events?session={chat}", viewer) as stream:
                            snapshot = self.snapshot(stream, "Synthetic answer from bench one again")
                    self.assertIn("Synthetic answer from bench one again",
                                  [event.get("text") for event in snapshot["events"]])

                # The removed ID stays removed, the other host keeps its chat, and the old folder is
                # preserved with the identity of the removed computer.
                self.wait_for_chats(browser, viewer, shown)
                self.assertEqual(browser.call("GET", "/api/events?session=chat-old", viewer)[0], 404)
                with self.assertRaises(Conflict) as caught:
                    service.hosts.issue_code(gone_id, "claude")
                self.assertIn("stays removed", str(caught.exception))
                # The guide's chat-ID claim: the removed chat is refused too, even under the new grant,
                # so `host code --id` with the old chat ID never issues a code.
                with self.assertRaises(Conflict) as caught:
                    service.hosts.issue_code(back_id, "claude", chat="chat-old")
                self.assertIn("already used", str(caught.exception))
                status, listed = browser.call("GET", "/api/hosts", owner)
                self.assertEqual(status, 200)
                self.assertIn(gone_id, {host["id"] for host in listed["hosts"]
                                        if host.get("trust") == "removed"})
                self.assertTrue(old_folder.is_dir())
                with Store(old_folder) as store:
                    self.assertEqual(store.read()["host"], gone_id)
                    self.assertEqual(set(store.bindings()), {"chat-old"})
                self.check_private(old_folder / "connector.json", 0o600)
                self.assertTrue(set(problems) <= {"remote_auth_refused"})
                owner_data = json.dumps(listed)
                self.assertFalse(any(value in audit.getvalue() or value in owner_data for value in exposed),
                                 "A fixture credential escaped through a public surface")
