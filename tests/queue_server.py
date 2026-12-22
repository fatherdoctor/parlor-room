"""Serve one Claude session whose gate and queue are played, for tests/test_queue_browser.js.

The server, the transcript adapter and the page are the real ones. The gate confirms each message and writes the row that
Claude Code 2.1.355 writes for its queue. Each line on standard input is an act in the terminal: `empty` takes the queue
back into the box, and `take` starts a turn with each message. The answer is `ok`.
"""
import json
import os
import socketserver
import sys
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path

from parlor_room.server import Server
from parlor_room.sessions import Settings
from parlor_room.transcript import process_start


class Desk:
    def __init__(self, transcript):
        self.transcript = transcript
        self.queue = []
        self.lock = threading.Lock()

    def write(self, **row):
        with self.transcript.open("a", encoding="utf-8") as target:
            target.write(json.dumps({**row, "timestamp": datetime.now(timezone.utc).isoformat()}) + "\n")

    def add(self, text):
        with self.lock:
            self.queue.append(text)
            self.write(type="queue-operation", operation="enqueue", content=text)

    def act(self, word):
        with self.lock:
            for text in self.queue:
                if word == "empty":
                    self.write(type="queue-operation", operation="popAll", content=text)
                else:
                    self.write(type="queue-operation", operation="dequeue")
                    self.write(type="user", message={"role": "user", "content": text})
            self.queue = []


class GateHandler(socketserver.StreamRequestHandler):
    def handle(self):
        request = json.loads(self.rfile.readline())
        if request["type"] == "send":
            self.server.desk.add(request["text"])
            reply = {"accepted": True}
        else:
            reply = {"ready": True, "reason": "busy", "phase": "busy", "generation": "owner", "available": True,
                     "owner_process": {"pid": os.getpid(), "start_ticks": process_start(os.getpid())}}
        self.wfile.write(json.dumps({"id": request["id"], **reply}).encode() + b"\n")


def serve(root):
    transcript, gate = root / "demo.jsonl", root / "gate.sock"
    transcript.touch()
    desk = Desk(transcript)
    desk.write(type="assistant", message={"role": "assistant", "content": "Fixture message"})
    settings = Settings({"bind": "127.0.0.1", "port": 0, "hosts": ["localhost"], "clients": ["127.0.0.1/32"],
                         "access_file": str(root / "access.json"),
                         "sessions": [{"id": "demo", "provider": "claude", "label": "Demo", "send": True,
                                       "transcript": str(transcript), "input_socket": str(gate), "input_uid": os.getuid()}]})
    with socketserver.ThreadingUnixStreamServer(str(gate), GateHandler) as terminal, Server(settings) as server:
        terminal.daemon_threads = True
        terminal.desk = desk
        host = f"127.0.0.1:{server.server_port}"
        settings.hosts = frozenset([host])
        for target in (terminal, server):
            threading.Thread(target=target.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        print(f"http://{host}/#key={settings.access.rotate()}", flush=True)
        try:
            for line in sys.stdin:
                desk.act(line.strip())
                print("ok", flush=True)
        finally:
            terminal.shutdown()
            server.shutdown()


with tempfile.TemporaryDirectory() as folder:
    serve(Path(folder))
