"""Edit and remove a message that waits in the queue of Codex, through the real routes and sessions: once over the direct
socket, and once for a joined Codex over the helper of its owner. Every conversation is invented; no test reaches Codex."""

import contextlib
import http.client
import io
import json
import os
import re
import secrets
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room import audit
from parlor_room.access import COOKIE
from parlor_room.server import Server
from test_codex_adapter import MOCK_SOCKET, THREAD
from test_codex_read_bridge import QueueBridgeSocket
from test_registry import OWNER, Room

DIRECT, JOINED = "rivet", "kite"
TEXTS = {"edit": "New text", "bad edit": "/status"}


@unittest.skipUnless(os.geteuid(), "requires an unprivileged socket peer")
class WaitingMessageTests(QueueBridgeSocket, unittest.TestCase):
    # The name, what happens before the press, the press, its status, its word, the texts that wait after it, and the
    # changes that Codex was asked for. Then the status of a removal by the sending device, with nothing in its way.
    ROWS = (
        ("an edit, then a removal", None, "edit", 200, "edited", ["New text"], 1, 200),
        ("a removal, then another one", None, "remove", 200, "removed", [], 1, 409),
        ("an edit of a consumed message", "consumed", "edit", 409, "gone", [], 1, 409),
        ("a removal of a consumed message", "consumed", "remove", 409, "gone", [], 1, 409),
        ("an invalid text", None, "bad edit", 422, None, ["Sample"], 0, 200),
        ("another device", "other device", "edit", 409, "not_editable", ["Sample"], 0, 200),
        ("another session", "other session", "remove", 409, "not_editable", ["Sample"], 0, 200),
        ("a viewer", "viewer", "remove", 403, "not_allowed", ["Sample"], 0, 200),
        ("an edit with writing off", "off", "edit", 409, "write_off", ["Sample"], 0, 200),
        ("a removal with writing off", "off", "remove", 409, "write_off", ["Sample"], 0, 200),
        ("a lost answer to an edit", "lost", "edit", 503, "uncertain", ["New text"], 1, 409),
        ("a lost answer to a removal", "lost", "remove", 503, "uncertain", [], 1, 409),
        ("an unknown error", "error", "remove", 503, "uncertain", ["Sample"], 1, 409),
        # An older helper offers no change, and an app-server can give a queued message no ID.
        ("no handle", "no handle", "edit", 409, "not_editable", ["Sample"], 0, 409),
    )

    def setUp(self):
        super().setUp()
        room = Room(send=True)
        self.addCleanup(room.temp.cleanup)
        room.grant["roots"].append(str(Path(self.path).parent))
        room.write(f"{JOINED}.json", {"id": JOINED, "label": "Kite", "provider": "codex", "send": True,
                                      "read_socket": self.path})
        self.log = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.enterContext(patch.object(audit, "_STRICT_FIELDS", True))
        # No look at the helper beside the requests of the test.
        self.enterContext(patch("parlor_room.server.link_health.start"))
        self.settings = room.settings([{"id": DIRECT, "label": "Rivet", "provider": "codex", "send": True,
                                        "socket": str(MOCK_SOCKET), "thread": THREAD}])
        self.assertEqual(self.settings.sessions[JOINED].owner()[0], OWNER)
        self.addCleanup(self.settings.sessions[DIRECT].adapter.close)
        access = self.settings.access
        self.sender, self.other = (access.redeem(access.issue()) for _ in range(2))
        access.change(lambda data: data["accounts"].append({"id": "moss", "label": "Moss", "role": "viewer"}))
        self.viewer = access.redeem(access.issue(account="moss"))
        self.site = Server(self.settings)
        self.addCleanup(self.site.server_close)
        threading.Thread(target=self.site.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(self.site.shutdown)

    def post(self, path, body, device):
        connection = http.client.HTTPConnection("127.0.0.1", self.site.server_port, timeout=20)
        try:
            connection.request("POST", path, json.dumps(body), {
                "Host": "parlor-room.test", "Origin": "http://parlor-room.test", "Content-Type": "application/json",
                "Cookie": f"{COOKIE}={device}"})
            answer = connection.getresponse()
            return answer.status, json.loads(answer.read())
        finally:
            connection.close()

    def queue(self, name, state):
        """Send one message that waits: the body of a change of it, without the action."""
        session = self.settings.sessions[name]
        self.settings.sessions[DIRECT].adapter.close()
        self.start(legacy=name == JOINED and state == "no handle")
        self.provider.gives_id = name == JOINED or state != "no handle"
        session.refreshed = 0
        generation = json.loads(session.snapshot())["generation"]
        message_id = secrets.token_hex(16)
        status, receipt = self.post("/api/send", {"session": name, "text": "Sample", "generation": generation,
                                                  "id": message_id}, self.sender)
        reference = receipt.pop("edit", None)
        self.assertEqual((status, receipt), (200, {"ok": True, "delivery": "confirmed", "queued": True}))
        self.assertEqual((self.provider.waiting(), session.sent_id), (["Sample"], message_id))
        if state == "no handle":
            self.assertIsNone(reference)
            reference = secrets.token_hex(16)
        self.assertRegex(reference, re.compile(r"\A[a-f0-9]{32}\Z"))
        self.assertNotEqual(reference, message_id)
        return {"session": name, "edit": reference, "generation": generation}

    def writing(self, name, on):
        if name == DIRECT:
            self.settings.sessions[name].adapter.allow_send = on
        elif on:
            self.switch_on()
        else:
            self.server.enable_file.unlink()

    def recorded(self, device, code, word):
        """The last audit record names the device and the word."""
        record = json.loads(self.log.getvalue().splitlines()[-1])
        who = self.settings.access.principal(device)
        result = {200: "accepted", 422: "invalid_input", 503: "unconfirmed"}.get(code, "refused")
        self.assertEqual({key: value for key, value in record.items() if key != "time"},
                         {"action": "turn_control", "result": result, "actor_id": who.account_id,
                          "device_id": who.device_id, **({"code": word} if word else {})})

    def test_the_table_of_one_waiting_message(self):
        for name in (DIRECT, JOINED):
            for title, state, press, code, word, waiting, calls, later in self.ROWS:
                with self.subTest(title, session=name):
                    body = self.queue(name, state)
                    change = {**body, "action": press.split()[-1], **({"text": TEXTS[press]} if press in TEXTS else {})}
                    device = {"other device": self.other, "viewer": self.viewer}.get(state, self.sender)
                    if state == "other session":
                        change["session"] = JOINED if name == DIRECT else DIRECT
                    elif state == "consumed":
                        self.provider.queue.clear()
                    elif state == "off":
                        self.writing(name, False)
                    elif state in ("lost", "error"):
                        self.provider.fault = state

                    status, answer = self.post("/api/control", change, device)
                    self.assertEqual(status, code, answer)
                    if code == 200:
                        self.assertEqual(answer, {"ok": True, "result": word})
                    elif word:
                        self.assertEqual(answer, {"error": word})
                    self.assertEqual(self.provider.waiting(), waiting)
                    self.assertEqual([row["params"]["queuedSubmissionId"] for row in self.changes()], ["queued-1"] * calls)
                    self.recorded(device, code, word)

                    self.provider.fault = None
                    if state == "off":
                        self.writing(name, True)
                    status, answer = self.post("/api/control", {**body, "action": "remove"}, self.sender)
                    self.assertEqual(status, later, answer)
                    # A removal that is refused here asks Codex for nothing more.
                    self.assertEqual(len(self.changes()), calls + (later == 200))
                    self.assertEqual(self.provider.waiting(), [] if later == 200 else waiting)
                    self.recorded(self.sender, later, "removed" if later == 200 else "not_editable")
        for text in ("Sample", *TEXTS.values()):
            self.assertNotIn(text, self.log.getvalue())


if __name__ == "__main__":
    unittest.main()
