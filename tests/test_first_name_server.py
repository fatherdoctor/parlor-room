"""The server of tests/test_first_name.js: the real one on a loopback port, with an empty state. Only the sessions behind it
are played: each message gets a pitch as its answer. It holds no test of its own.

It reads one line for each request and prints one line for each answer: `agent NAME` and `reader NAME` (one that the page
may not write to) ask to join, `device` gives a sign-in link, and `restart` starts the server again and gives its address.
Every name is invented.
"""

import sys
from unittest.mock import patch
from urllib.parse import urlencode

from parlor_room import sessions
from test_agent_tokens import TapCase

PITCH = "Hello.\n\n[pitch]\nname: Pebble\nlook: teal\nvoice: Calm and short."
PART = "key"


class Page(TapCase):
    def setUp(self):
        super().setUp()
        self.talks = {}
        talks = self.talks

        def read(session):
            return {"events": list(talks.get(session.id, [])), "pending": [], "status": "Connected",
                    "send": session.send_enabled, "generation": "a" * 32, "delivery": None}

        def send(session, message, generation, message_id=None):
            talk = talks.setdefault(session.id, [])
            for role, text in (("user", message), ("assistant", PITCH)):
                talk.append({"id": f"{session.id}-{len(talk)}", "kind": "message", "role": role, "text": text,
                             "timestamp": 1797724800 + len(talk)})
            session.refreshed = 0
            return "confirmed"

        for name, played in (("read", read), ("send", send)):
            self.enterContext(patch.object(sessions.Session, name, played))

    def start(self):
        super().start()
        self.host = f"127.0.0.1:{self.server.server_port}"
        self.settings.hosts = frozenset([self.host])

    def answer_to(self, word, *names):
        if word in ("agent", "reader"):
            self.link(*names, send=word == "agent")
            return "ok"
        if word == "restart":
            self.start()
            return f"http://{self.host}"
        return f"http://{self.host}/#{urlencode({PART: self.settings.access.issue()})}"

    def serve(self):
        for line in sys.stdin:
            print(self.answer_to(*line.split()), flush=True)


if __name__ == "__main__":
    result = Page("serve").run()
    for _, trace in result.errors + result.failures:
        sys.__stderr__.write(trace)
    sys.exit(not result.wasSuccessful())
