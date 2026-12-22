"""A small program that stands in for a provider's CLI in the runner tests. It calls no model and no network.

    python3 fake_cli.py [--message TEXT] [--last FILE] [--sleep SECONDS] [--exit CODE]

It reads its standard input to the end, sleeps, prints one fixed last message (and writes it to FILE) and ends with
CODE. With a CODE other than 0 it prints no message. `--version` prints a fixed version and nothing else.
"""

import argparse
import sys
import time


VERSION = "fake-cli 1.0.0"
MESSAGE = '{"replies": [], "state": null}'


def main(argv=None):
    parser = argparse.ArgumentParser(description="A fake CLI for tests.")
    parser.add_argument("--version", action="version", version=VERSION)
    parser.add_argument("--message", default=MESSAGE, help="the fixed last message")
    parser.add_argument("--last", metavar="FILE", help="also write the last message to this file")
    parser.add_argument("--sleep", type=float, default=0, metavar="SECONDS")
    parser.add_argument("--exit", type=int, default=0, metavar="CODE")
    args = parser.parse_args(argv)
    if not sys.stdin.isatty():
        sys.stdin.buffer.read()
    time.sleep(args.sleep)
    if args.exit:
        print("fake-cli: told to fail", file=sys.stderr)
        return args.exit
    print(args.message, flush=True)
    if args.last:
        with open(args.last, "w", encoding="utf-8") as target:
            target.write(args.message)
    return 0


if __name__ == "__main__":
    sys.exit(main())
