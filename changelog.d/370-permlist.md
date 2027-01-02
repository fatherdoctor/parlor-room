`parlor-room doctor` now names a Claude Code agent whose session was switched on for page answers before an update:
the settings file of that session still holds the tools of that day, so its questions and plans stay in the terminal.
The line gives the two commands that repair it, `parlor-room permissions on NAME` and the `claude --continue
--settings PATH` that starts that one session again. "Get a newer version" in docs/setup-and-recovery.md names that
step, and its part about going back says that a user who returns from 0.6 to 0.5 runs the same command again under 0.5.