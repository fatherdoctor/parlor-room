"""What the carrier of the exchange room remembers (docs/designs/v05-exchange-room.md, section 3.5), and the two
checks of a value that it shares with the loop in `carrier.py`."""

import json
import re
from pathlib import Path

from ..config_store import write_atomic


EPOCH_KEY = re.compile("[1-9][0-9]{0,9}")       # an epoch as a name in the journal


def whole(value, least=0):
    return type(value) is int and value >= least


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


class Journal:
    """The marks of one pairing, in one file outside the disposable clone, replaced in one rename.

    `expected`  the tip that this site's branch had after the last accepted push, or None before the first
    `pending`   a push that may or may not have arrived: `candidate`, `through`, `rewrite` (what `published`
                names) and `generation` (the rewrite number of `need` when it was built)
    `seen`      the evidence of each epoch of the partner that can still deliver: `[n, digest]` of the highest
                envelope that passed the check of the server
    `resume`    how often the owner had cleared a stop when this was written; None when `setup-check` made
                the file, and then the first stop writes it
    `excused`   for each epoch, the numbers of `newest_verified` and `newer` when the owner last cleared a stop:
                the branch may be behind them
    `rebuild`   the owner cleared a stop on a commit that may lack published envelopes, and no rewrite replaced it
    `refused`   the rewrite whose forced push the repository refused, or None
    `stopped`   `{"why", "at"}` of a break of the habit

    `known` is false until the first save, and for a file that cannot be understood: that one is lost.
    """

    FIELDS = ("expected", "pending", "seen", "resume", "excused", "rebuild", "refused", "stopped")
    PENDING = ("candidate", "through", "rewrite", "generation")

    def __init__(self, folder, pair):
        self.path = Path(folder) / f"{pair}.json"
        self.known = False
        for name in self.FIELDS:
            setattr(self, name, None)
        try:
            marks = json.loads(self.path.read_bytes())
        except FileNotFoundError:
            return
        except (ValueError, RecursionError):
            marks = None
        if self._sound(marks):
            self.known = True
            for name in self.FIELDS:
                setattr(self, name, marks[name])

    @classmethod
    def _sound(cls, marks):
        def place(value):
            return isinstance(value, list) and len(value) == 2 and all(whole(part) for part in value)

        def number(value):
            return value is None or whole(value)

        def by_epoch(value, check):
            return value is None or isinstance(value, dict) and all(
                matches(EPOCH_KEY, epoch) and check(item) for epoch, item in value.items())

        def evidence(value):
            return isinstance(value, list) and len(value) == 2 and whole(value[0]) and isinstance(value[1], str)

        if not isinstance(marks, dict) or set(marks) != set(cls.FIELDS):
            return False
        pending, stopped = marks["pending"], marks["stopped"]
        return (isinstance(marks["expected"], (str, type(None))) and number(marks["resume"])
                and number(marks["refused"]) and marks["rebuild"] in (None, True)
                and by_epoch(marks["seen"], evidence) and by_epoch(marks["excused"], place)
                and (pending is None or isinstance(pending, dict) and set(pending) == set(cls.PENDING)
                     and isinstance(pending["candidate"], str) and place(pending["through"])
                     and number(pending["rewrite"]) and number(pending["generation"]))
                and (stopped is None or isinstance(stopped, dict) and set(stopped) == {"why", "at"}
                     and isinstance(stopped["why"], str) and whole(stopped["at"])))

    def save(self, **changes):
        marks = {name: changes.get(name, getattr(self, name)) for name in self.FIELDS}
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_atomic(self.path, json.dumps(marks) + "\n")
        for name, value in marks.items():
            setattr(self, name, value)
        self.known = True
