"""Edit and remove one queued send of a Codex conversation. Every conversation is invented; no test reaches Codex."""

import unittest
from unittest.mock import patch

from parlor_room.codex_adapter import CodexAdapter
from parlor_room.codex_adapter_third import MAX_HANDLES
from parlor_room.messages import MessageError
from test_codex_adapter import MOCK_SOCKET, THREAD, ScriptedWebSocket

ADD, UPDATE, DELETE = "thread/queue/add", "thread/queue/update", "thread/queue/delete"


class QueueServer(ScriptedWebSocket):
    """An app-server with a native queue.

    The replies and the error for an absent row have the shape of the protocol source of Codex 0.179.0
    (https://github.com/openai/codex, tag rust-v0.179.0: app-server-protocol/src/protocol/v2/thread.rs and
    app-server/src/request_processors/thread_queue_processor.rs). They are not a recording of a running server.
    """

    def __init__(self, path):
        super().__init__(path)
        self.fault = None  # For a change: "lost" (it is made, no answer comes) or "error" (an error of another kind).
        self.gives_id = True
        self.added = 0

    def send(self, message):
        method = message.get("method")
        if method not in (ADD, UPDATE, DELETE):
            super().send(message)
            return
        self.writes.append(message)
        params = message["params"]
        if method == ADD:
            self.added += 1
            row = {"id": f"queued-{self.added}", "input": params["input"],
                   "clientUserMessageId": params["clientUserMessageId"], "responsesapiClientMetadata": None}
            self.queue.append(row)
            self.answer(message, result={"queuedSubmission": dict(row)} if self.gives_id else {})
            return
        target = params["queuedSubmissionId"]
        if self.fault == "error":
            self.answer(message, error={"code": -32603, "message": "queued submission operation failed: sample"})
            return
        row = next((row for row in self.queue if row["id"] == target), None)
        if method == DELETE:
            if row:
                self.queue.remove(row)
            reply = {"result": {"deleted": row is not None}}
        elif row:
            row["input"] = params["input"]
            reply = {"result": {"queuedSubmission": dict(row)}}
        else:
            reply = {"error": {"code": -32600, "message": f"queued submission not found: {target}"}}
        if self.fault != "lost":
            self.answer(message, **reply)

    def answer(self, message, **reply):
        self.responses.append({"id": message["id"], **reply})

    def waiting(self):
        """The texts that the next turns get, in their order."""
        return [row["input"][0]["text"] for row in self.queue]


class QueueMutationTests(unittest.TestCase):
    def start(self):
        """A server with a turn that takes no text, so that each send waits in the queue."""
        self.server = QueueServer("/unused")
        opened = patch("parlor_room.codex_adapter.UnixWebSocket", return_value=self.server)
        opened.start()
        self.addCleanup(opened.stop)
        self.adapter = CodexAdapter(MOCK_SOCKET, THREAD, allow_send=True)
        self.addCleanup(self.adapter.close)
        self.generation = self.adapter.snapshot()["generation"]

    def send(self, text, reference):
        return self.adapter.send(text, self.generation, edit_reference=reference)

    def change(self, action, reference):
        if action == "edit":
            return self.adapter.edit_queued(reference, self.generation, "New text")
        return self.adapter.remove_queued(reference, self.generation)

    def changes(self):
        return [row for row in self.server.writes if row.get("method") in (UPDATE, DELETE)]

    def test_a_queued_send_is_changed_by_its_own_id(self):
        one, same = ["Sample"], ["Same", "Same"]
        # The change is always for the last send. `calls` counts the changes that Codex was asked for, and `again` is
        # the word of a second press.
        for name, texts, state, action, word, waiting, calls, again in (
                ("a queued edit", one, None, "edit", "edited", ["New text"], 1, "edited"),
                ("a removal", one, None, "remove", "removed", [], 1, "gone"),
                ("a receipt without a handle, edit", one, "no id", "edit", "gone", one, 0, "gone"),
                ("a receipt without a handle, removal", one, "no id", "remove", "gone", one, 0, "gone"),
                ("identical texts, edit", same, None, "edit", "edited", ["Same", "New text"], 1, "edited"),
                ("identical texts, removal", same, None, "remove", "removed", ["Same"], 1, "gone"),
                ("a consumed submission, edit", one, "consumed", "edit", "gone", [], 1, "gone"),
                ("a consumed submission, removal", one, "consumed", "remove", "gone", [], 1, "gone"),
                # After a lost reply the connection is gone, and the handle with it.
                ("a lost reply, edit", one, "lost", "edit", "uncertain", ["New text"], 1, "gone"),
                ("a lost reply, removal", one, "lost", "remove", "uncertain", [], 1, "gone"),
                ("an unknown error, edit", one, "error", "edit", "uncertain", one, 1, "uncertain"),
                ("an unknown error, removal", one, "error", "remove", "uncertain", one, 1, "uncertain")):
            with self.subTest(name):
                self.start()
                self.server.gives_id = state != "no id"
                for number, text in enumerate(texts):
                    self.assertEqual(self.send(text, f"send-{number}"), "queue")
                reference = f"send-{len(texts) - 1}"
                self.assertEqual(self.adapter.queued_handle(reference, self.generation), state != "no id")
                if state == "consumed":
                    self.server.queue.clear()
                self.server.fault = state if state in ("lost", "error") else None
                self.assertEqual(self.change(action, reference), word)
                self.assertEqual(self.server.waiting(), waiting)
                self.assertEqual(len(self.changes()), calls)
                self.assertEqual(self.adapter.queued_handle(reference, self.generation), again != "gone")
                self.assertEqual(self.change(action, reference), again)
                self.assertEqual(self.server.waiting(), waiting)
                self.assertEqual(len(self.changes()), calls + (again != "gone"))

    def test_a_change_that_is_not_allowed_never_reaches_the_queue(self):
        def switch_off():
            self.adapter.allow_send = False

        def unload():
            self.server.status = "notLoaded"

        def lose_the_read():
            self.server.outcomes["thread/read"] = "lost"

        def reconnect():
            self.adapter.close()
            self.assertNotEqual(self.adapter.snapshot()["generation"], self.generation)

        def switch_off_during_the_read():
            read = self.adapter._status

            def status():
                self.adapter.allow_send = False
                return read()
            self.adapter._status = status

        for prepare, word in ((switch_off, "refused"), (switch_off_during_the_read, "refused"), (unload, "refused"),
                              (lose_the_read, "refused"), (reconnect, "gone")):
            for action in ("edit", "remove"):
                with self.subTest(prepare.__name__, action=action):
                    self.start()
                    self.send("Sample", "send-1")
                    prepare()
                    self.assertEqual(self.change(action, "send-1"), word)
                    self.assertEqual((self.changes(), self.server.waiting()), ([], ["Sample"]))

    def test_an_edit_takes_only_a_text_that_a_send_takes(self):
        self.start()
        self.send("Sample", "send-1")
        for text in ("", "/status", "a\x1bb", None):
            with self.subTest(text), self.assertRaises(MessageError):
                self.adapter.edit_queued("send-1", self.generation, text)
        self.assertEqual(self.changes(), [])
        self.assertTrue(self.adapter.queued_handle("send-1", self.generation))

    def test_old_and_superseded_handles_go(self):
        self.start()
        for number in range(MAX_HANDLES + 1):
            self.send("Sample", f"send-{number}")
        self.assertFalse(self.adapter.queued_handle("send-0", self.generation))
        self.assertTrue(self.adapter.queued_handle("send-1", self.generation))
        # The same reference again: it names the new send alone, also when a turn took that one.
        self.send("Second", "send-1")
        self.assertEqual(self.change("remove", "send-1"), "removed")
        self.assertEqual(self.server.waiting(), ["Sample"] * (MAX_HANDLES + 1))
        self.server.turns = [{"id": "turn-1", "status": "inProgress"}]
        self.assertEqual(self.send("Third", "send-2"), "turn")
        self.assertFalse(self.adapter.queued_handle("send-2", self.generation))

    def test_a_send_without_a_reference_or_in_an_idle_thread_has_no_handle(self):
        self.start()
        self.assertEqual(self.adapter.send("Sample", self.generation), "queue")
        self.assertFalse(self.adapter.queued_handle(None, self.generation))
        self.server.status = "idle"
        self.assertEqual(self.send("Sample", "send-1"), "turn")
        self.assertFalse(self.adapter.queued_handle("send-1", self.generation))


if __name__ == "__main__":
    unittest.main()
