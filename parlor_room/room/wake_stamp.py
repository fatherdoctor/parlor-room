"""The owner's stamp file: the wake limits of one agent by cause. Each call holds `flock` on `<path>.lock`.

A stub until step R2: no file is read or written, and no stamp is taken.
"""

from dataclasses import dataclass


BUILT = False


@dataclass(frozen=True)
class Limits:
    """Wakes in an hour, each 1 to 336 or None."""

    operator_per_hour: int | None = 120
    auto_per_hour: int | None = None
    total_per_hour: int | None = None


@dataclass(frozen=True)
class Taken:
    allowed: bool
    reason: str | None = None
    retry_after: float | None = None
    line: str | None = None  # the text of the line that `take` wrote


def take(path, cause, kind, limits, now):
    """Apply the rules and write one line when they allow the wake; a `Taken`. The stub takes nothing."""
    raise RuntimeError("not built")


def give_back(path, line):
    """Take out the line of one wake that was not made. The stub holds none."""
    raise RuntimeError("not built")
