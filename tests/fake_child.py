"""Synthetic program for the runner tests."""
import json
import os
from pathlib import Path
import signal
import sys
import time

mode = sys.argv[1]
record = json.loads(Path("call.pid").read_text())
assert record["pid"] == os.getppid()
assert record["ticks"] == int(Path(f"/proc/{os.getppid()}/stat").read_text().rsplit(")", 1)[1].split()[19])
if mode == "report":
    print(json.dumps([sorted(os.environ), sys.stdin.read()]))
    print("diagnostic", file=sys.stderr)
    sys.exit(7)
if mode == "tree":
    if os.fork() == 0:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        Path("child").write_text(str(os.getpid()))
        if os.fork() == 0:
            os.setsid()
            Path("leaf").write_text(str(os.getpid()))
    else:
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
Path(f"ready-{os.getpid()}").touch()
time.sleep(20)
