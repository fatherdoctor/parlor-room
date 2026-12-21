"""The owner-side endpoint of a per-turn runner member: `python3 -m parlor_room.room.runner RUNNER_CONFIG`.

A stub until step R2: it opens no socket and starts no call.
"""

from dataclasses import dataclass


BUILT = False


@dataclass(frozen=True)
class Config:
    """The runner's file: one field for each key (design, sections 4.6 and 4.7). `stamp_file` and `lock_file`
    are in `state_dir` when the file names none."""

    member_file: str
    endpoint: str
    caller_uid: int
    enable_file: str
    state_dir: str
    provider: str
    command: str
    access: str = "read-only"
    extra_args: tuple = ()
    time_limit: int = 600
    calls_per_hour: int = 60
    automatic_calls_per_hour: int = 30
    acknowledge_after: int = 30
    secret_files: tuple = ()
    voice_file: str | None = None
    stamp_file: str | None = None
    lock_file: str | None = None
    model: str | None = None


def main(argv=None):
    """Start the runner. The stub stops with a reason before it opens a socket."""
    raise SystemExit("parlor-room: the runner is not built yet in this version")


if __name__ == "__main__":
    main()
