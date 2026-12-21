"""The member command: `parlor-room member read|ack|post`, and the owner-side `member token`.

A stub until step R2: it contacts nothing and refuses with a reason. `server.py` calls `add_arguments` and `run`
and knows nothing else of this file, so the real command arrives with no change there.
"""

import argparse
import sys


BUILT = False


def add_arguments(commands):
    member = commands.add_parser("member", help="as a room member, read the room, acknowledge or post a reply")
    member.add_argument("arguments", nargs=argparse.REMAINDER)


def run(args):
    """Run the member command; return its exit status. The stub refuses."""
    print("parlor-room: the member command is not built yet in this version", file=sys.stderr)
    return 1
