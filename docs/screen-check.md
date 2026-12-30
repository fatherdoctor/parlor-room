# The screen check

Parlor Room reads the screens of Claude Code and Antigravity to know if an agent is ready, works or asks. An update of
such a CLI can move one row, and then an agent is never woken again. Run this check **after each update of a CLI**, as
the account that runs the agent, from the root of the checkout:

    python3 -m probes.screen_check [claude] [agy] [codex] [--turn] [--record FOLDER]

With no name it checks each of the three that is on the `PATH`. It needs `git`, and `tmux` for the two with a screen.

## What it does

It starts the CLI in a new temporary folder, in a tmux server of its own, with the account's own sign-in. It reads no
sign-in file and touches no other tmux server and no running session. At the end, also after Ctrl+C, its server and
its folder are gone. The CLI itself may remember in its own settings that the folder was trusted.

| Step | What it does | What Parlor Room must read |
|---|---|---|
| trust | waits for the question about the new folder, then says yes | no empty prompt |
| ready | waits at most 30 seconds | `ready`, an empty prompt |
| draft | types half a line, then clears it | `draft`, then an empty prompt |
| wake | pastes the wake line without Enter, then clears it | the line alone in the box, then an empty prompt |
| menu | opens `/model`, then Escape | no empty prompt, then an empty one |
| working | runs `!sleep 4` | `busy`, then `ready` |
| asks | with `--turn` only: asks for a command, then says no with Escape | no empty prompt, and the command did not run |

**The model.** Without `--turn` no step is meant to start a model turn. Claude Code answers the output of a `!` command
since 2.1.186; the check turns that off for its own session (`respondToBashCommands`). A managed setting can turn it on
again. When the work takes longer than 8 seconds, the line says that `!` started a model turn. `--turn` costs one or two
short turns. It starts Claude Code in the mode that asks; Antigravity uses the account's own mode, so with a mode that
always proceeds the line says "asks: the command ran".

**Codex** has no screen. The check starts an app-server with an empty home folder and no sign-in, and makes these calls
of an app-server: `initialize`, `thread/start`, `thread/read`, `thread/queue/list`, and `turn/steer` for a turn that
does not exist, which must be refused. Three of them, `initialize`, `thread/read` and `turn/steer`, are calls that
Parlor Room uses; the other two only give the check a thread of its own and read that thread's queue. No turn starts.

## What each line means

| Exit code | Example | What to do |
|---|---|---|
| 0 | `agy 1.5.30: known, 6 of 6 as expected` | Nothing |
| 2 | `claude 2.1.360: this version is not known, 6 of 6 as expected` | Nothing is broken. Record the version when you like |
| 1 | `claude 2.1.360: this version is not known, 5 of 6 as expected. menu: read as empty` | Parlor Room reads this step wrongly. Open an issue with the line; do not count on wakes for this CLI |
| 3 | `claude: not tried, no tmux` | Remove the reason (no tmux, not signed in, no answer in 30 seconds) and run it again |

With several CLIs the exit code is the worst one, in the order 1, 3, 2, 0. A step that says nothing about the version,
such as "trust: not tried, no question came", is not counted. A stopped check ends with 130.

## Record a version

A version is known when `probes/screens/NAME-VERSION.json` is there. `--record probes/screens` writes that file: the rows
of each step without colors, the cursor and the two readings. Addresses, the scratch folder and the rows below the title,
which can name a plan or an account, are taken out. **Read the file before you publish it:** the check cannot know every
name. The tests then read each recorded screen again after every change of Parlor Room.

## The permission menus of Antigravity

`probes/screens/agy-VERSION-menus.json` lists the permission menus of one version: for each menu its header, its
question, its numbered rows in order with the Allow row and the Deny row named, its footer and the least columns, and
for all of them the three signs that something was cut. `parlor_room/gemini_menu.py` reads a screen against this list
and gives nothing for a screen that does not fit row by row. When `parlor-room permissions on` is set for the agent, the
page shows the menu that was read, and the gate presses the number of the chosen row once.

- **Where the helper finds it.** In `probes/screens/` of the checkout that the helper runs from. A package installed
  without a checkout has no such folder. A list that is not found means no buttons: the question stays in the terminal.
- **A new version has no list**, also when the screen check passes: the check and `--record` do not make one. Capture
  the menus of that version by hand, with invented names, before you write its list.
- **The raw captures** of version 1.5.30 are in `probes/screens/agy-1.5.30-menus/`. `tests/test_gemini_menu.py` reads
  them. Keep them as they were captured.

## Run it after an update

This command checks only the programs whose version changed since its last run, without `--turn`. The first run checks
each one that is installed. Run it as the account that runs the agents, from the root of the checkout:

    python3 -m probes.after_update STATE FINDING

`STATE` and `FINDING` are two files of your choice; the command makes them. `STATE` keeps the last checked version of
each program. `FINDING` keeps the last finding of each program: the old and the new version, `pass`, `fail` or
`could not run`, the failing steps, and the line of the check. It sends no message, so read the file or the exit code:

| Exit code | Meaning |
|---|---|
| 0 | Nothing changed, or each check passed. An older `fail` stays in `FINDING` until that program changes |
| 1 | A check failed: Parlor Room reads a step wrongly |
| 3 | A check could not run, or no program is on the `PATH`. It runs again next time |
| 2 | One of the two files cannot be used |
| 130 | It was stopped |

A failed version is kept too, so it is not checked again. To check a program again, or to forget one that you removed,
take its entry out of `STATE`.

**From a scheduler.** This is an example of a daily timer; nothing installs it.
`~/.config/systemd/user/screen-check.service`:

```ini
[Service]
Type=oneshot
WorkingDirectory=%h/parlor-room
Environment=PATH=%h/.local/bin:/usr/local/bin:/usr/bin:/bin
ExecStart=/usr/bin/env python3 -m probes.after_update %h/.local/state/parlor-screen-check/state.json %h/.local/state/parlor-screen-check/finding.json
```

`~/.config/systemd/user/screen-check.timer`:

```ini
[Timer]
OnCalendar=daily
Persistent=true

[Install]
WantedBy=timers.target
```

Then `systemctl --user enable --now screen-check.timer`. A wrong reading makes that run of the
service fail, but the next run is good again when nothing changed; `finding.json` keeps the failure. The lines are also
in `journalctl --user -u screen-check`.
