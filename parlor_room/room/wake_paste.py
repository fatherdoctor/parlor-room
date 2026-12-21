"""The idle check and the 5-step paste of the one wake line, over the public methods of the merged gate classes.

A stub until step R2: it reads no pane and types nothing.
"""

from dataclasses import dataclass


BUILT = False

# The only text a wake ever types. 57 characters.
WAKE_LINE = 'Run "parlor-room member read" now and answer in the room.'


@dataclass(frozen=True)
class Pasted:
    result: str  # "accepted", "refused" or "unconfirmed"
    reason: str | None = None


def inspect_for_wake(gate):
    """`(marker, screen_hash)` of an idle pane, or a reason word. The stub reads no pane."""
    raise RuntimeError("not built")


def paste(gate, take_stamp, give_back_stamp):
    """Paste the wake line in five steps; a `Pasted`. The stub types nothing."""
    raise RuntimeError("not built")
