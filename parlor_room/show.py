"""`parlor-room show FILE ["caption"]`: an agent shows a picture in the chat with the person.

The command runs inside a tool call of the agent. It finds the gate of its own session by its parent processes: the gate
writes `gates/<pid of its agent>.json`, `{"socket": <path>}`, into the owner's picture folder. That only finds the way.
Whose picture it is says the gate, which takes the caller's process from the socket (design images-in-a-chat.md,
section 4).

One request is one JSON line and then the bytes of the picture:

    {"type": "show", "id": <32 hex>, "size": <bytes>, "caption": <one line>}

The answer is one JSON line with the same `id`: `{"accepted": true, "picture": <32 hex>, "caption": ...}`, or
`{"accepted": false, "reason": <a sentence>}`.

The module has the form of the commands in `onboard.commands()`: `add_arguments` and `run`.
"""

import argparse
import json
import os
import secrets
import socket
import stat
import sys

from .local_socket import peer_uid
from .pictures import SHOW_BYTES, Owner, is_id, one_line
from .room import image_check
from .terminal_owner import process_identity


WRONG_USE, NO_GATE = 2, 3
WALK_STEPS = 32
GATE_SECONDS = 15
MAX_ANSWER = 4096

REASONS = {"type": "It takes PNG, JPEG and WebP pictures",
           "invalid": "The picture is damaged, or it moves. It takes PNG, JPEG and WebP pictures that stand still",
           "too_large": f"The picture has too many pixels. It takes at most {image_check.MAX_SIDE:,} on a side and "
                        f"{image_check.MAX_PIXELS:,} in all"}


class Failed(Exception):
    """Nothing is shown. `status` is the exit status, and the text says why."""

    def __init__(self, status, reason):
        super().__init__(reason)
        self.status = status


def read_picture(path):
    """The bytes of the file, which is opened once."""
    try:
        # O_NONBLOCK: a pipe must not hang the command.
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except (OSError, ValueError) as error:
        raise Failed(WRONG_USE, f"The file cannot be opened: {getattr(error, 'strerror', None) or 'a wrong name'}") from None
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise Failed(WRONG_USE, "This is not a file")
        with open(descriptor, "rb", closefd=False) as source:
            data = source.read(SHOW_BYTES + 1)
    except OSError as error:
        raise Failed(WRONG_USE, f"The file cannot be read: {error.strerror}") from None
    finally:
        os.close(descriptor)
    if len(data) > SHOW_BYTES:
        raise Failed(WRONG_USE, f"The file is too big. It takes at most {SHOW_BYTES // 1024 ** 2} MiB")
    try:
        image_check.inspect(data)
    except ValueError as error:
        raise Failed(WRONG_USE, REASONS.get(str(error), REASONS["invalid"])) from None
    return data


def find_gate():
    """The socket of the gate of the nearest parent process that has one."""
    try:
        owner = Owner()
    except ValueError as error:
        raise Failed(NO_GATE, str(error)) from None
    pid, uid = os.getppid(), os.geteuid()
    for _ in range(WALK_STEPS):
        raw = owner.gate(pid)
        if raw is not None:
            try:
                path = json.loads(raw)["socket"]
            except (ValueError, KeyError, TypeError, RecursionError):
                path = None
            if not isinstance(path, str) or not os.path.isabs(path):
                raise Failed(NO_GATE, "The file of this session's gate is damaged")
            return path
        # None at a process of another account: a gate above it is not this session's.
        identity = process_identity(pid, uid)
        if identity is None or identity[0] <= 0:
            break
        pid = identity[0]
    raise Failed(NO_GATE, "No gate of this session takes pictures. Run the command inside the agent's session")


def ask(path, data, caption):
    """Give the picture to the gate; return its answer."""
    request_id = secrets.token_hex(16)
    head = {"type": "show", "id": request_id, "size": len(data), "caption": caption}
    answer = b""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
            channel.settimeout(GATE_SECONDS)
            channel.connect(path)
            if peer_uid(channel) != os.geteuid():
                raise Failed(NO_GATE, "The gate of this session belongs to another account")
            try:
                channel.sendall(json.dumps(head).encode() + b"\n" + data)
            except (BrokenPipeError, ConnectionResetError):
                pass  # A gate can refuse before it read everything. Its answer says why.
            while not answer.endswith(b"\n") and len(answer) <= MAX_ANSWER:
                piece = channel.recv(MAX_ANSWER)
                if not piece:
                    break
                answer += piece
    except (OSError, ValueError):
        raise Failed(NO_GATE, "The gate of this session does not answer") from None
    try:
        reply = json.loads(answer)
    except (ValueError, RecursionError):
        reply = None
    if not isinstance(reply, dict) or reply.get("id") != request_id:
        raise Failed(NO_GATE, "The gate of this session gave no clear answer")
    if reply.get("accepted") is not True:
        reason = reply.get("reason")
        raise Failed(NO_GATE, (one_line(reason) if isinstance(reason, str) else "") or "The gate refused the picture")
    if not is_id(reply.get("picture")) or not isinstance(reply.get("caption"), str):
        raise Failed(NO_GATE, "The gate of this session gave no clear answer")
    return reply


def add_arguments(commands):
    parser = commands.add_parser("show", help="as an agent, show a picture in the chat with the person")
    parser.add_argument("file", metavar="FILE", help="a PNG, JPEG or WebP picture of at most 5 MiB")
    parser.add_argument("caption", nargs="?", default="", help="one line under the picture, at most 200 characters")


def run(args):
    try:
        data = read_picture(args.file)
        reply = ask(find_gate(), data, one_line(args.caption))
    except Failed as failure:
        print(f"parlor-room show: {failure}", file=sys.stderr)
        return failure.status
    # The picture is shown now, so no letter of the caption may end the command with an error.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    # The server looks for this line in the answer of the tool call.
    print(f"Shown in the chat: {reply['picture']} {one_line(reply['caption'])}".rstrip())
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="parlor-room")
    add_arguments(parser.add_subparsers(dest="command", required=True))
    return run(parser.parse_args(["show", *(sys.argv[1:] if argv is None else argv)]))


if __name__ == "__main__":
    sys.exit(main())
