"""Serve an isolated transcript to the browser test."""
import json
import ssl
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from parlor_room.server import Server, Settings


class BusyServer(Server):
    """Hold all worker slots until just after the browser connects."""

    def __init__(self, settings):
        super().__init__(settings)
        self.held = 0
        while self.connections.acquire(blocking=False):
            self.held += 1

    def process_request(self, request, address):
        if self.held:
            threading.Timer(0.05, self.connections.release, args=(self.held,)).start()
            self.held = 0
        super().process_request(request, address)


def serve(root):
    cert, key = root / "cert.pem", root / "key.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                    "-subj", "/CN=localhost", "-days", "1", "-out", cert, "-keyout", key],
                   check=True, stderr=subprocess.DEVNULL)
    transcript = root / "demo.jsonl"
    transcript.write_text(json.dumps({"type": "assistant", "message": {
        "role": "assistant", "content": "Fixture message"}}) + "\n", encoding="utf-8")
    settings = Settings({"bind": "127.0.0.1", "port": 0, "hosts": ["localhost"],
                         "clients": ["127.0.0.1/32"], "access_file": str(root / "access.json"),
                         "certificate": str(cert), "private_key": str(key),
                         "sessions": [{"id": "demo", "provider": "claude", "label": "Demo",
                                       "transcript": str(transcript)}]})
    with BusyServer(settings) as server:
        host = f"127.0.0.1:{server.server_port}"
        settings.hosts = frozenset([host])
        server.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server.tls.load_cert_chain(cert, key)
        print(f"https://{host}/#key={settings.access.rotate()}", flush=True)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            sys.stdin.read()
        finally:
            server.shutdown()
            worker.join()


with tempfile.TemporaryDirectory() as folder:
    serve(Path(folder))
