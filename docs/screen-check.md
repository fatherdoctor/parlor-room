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

**Codex** has no screen. The check starts an app-server with an empty home folder and no sign-in, and makes the calls
that Parlor Room uses: `initialize`, `thread/start`, `thread/read`, `thread/queue/list`, and `turn/steer` for a turn that
does not exist, which must be refused. No turn starts.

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

## Run it by itself

This is an example; nothing installs it. A daily timer compares the version with the last one and runs the check
only on a change. Save the script as `~/.local/bin/screen-check-on-change` and make it executable:

```sh
#!/bin/sh
# screen-check-on-change NAME...
cd "$HOME/parlor-room" || exit 1
state="${XDG_STATE_HOME:-$HOME/.local/state}/parlor-screen-check"
mkdir -p "$state" || exit 1
result=0
for name in "$@"; do
  now=$("$name" --version </dev/null) || now="no version"
  [ "$now" = "$(cat "$state/$name" 2>/dev/null)" ] && continue
  python3 -m probes.screen_check "$name"
  case $? in
    0|2) printf '%s\n' "$now" > "$state/$name" ;;
    *) result=1 ;;  # Not saved, so tomorrow it runs again.
  esac
done
exit $result
```

`~/.config/systemd/user/screen-check.service`:

```ini
[Service]
Type=oneshot
Environment=PATH=%h/.local/bin:/usr/local/bin:/usr/bin:/bin
ExecStart=%h/.local/bin/screen-check-on-change claude agy
```

`~/.config/systemd/user/screen-check.timer`:

```ini
[Timer]
OnCalendar=daily
Persistent=true

[Install]
WantedBy=timers.target
```

Then `systemctl --user enable --now screen-check.timer`. A wrong reading makes the service fail: see it with
`systemctl --user --failed`, and read the line with `journalctl --user -u screen-check`.
