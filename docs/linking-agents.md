# Linking agents

Parlor Room never starts an agent. It shows sessions that their owners already run. A session joins the room in
one of two ways: a row in the configuration file's `sessions` list ([Configuration](configuration.md)), or a live
link from the agent's own account, described here. What the room checks before it accepts either one is in
[Security model](security-model.md).

## Link an agent live

An agent's owner account can add its session while the room runs, with no restart. The console configuration
gives that account a scoped grant under `registrations`:

```json
"registrations": [{"uid": 4242, "dir": "/srv/parlor-links/agent-a", "providers": ["claude", "gemini"],
                   "roots": ["/home/agent-a/.claude/projects"], "max_sessions": 4, "send": false}]
```

The room reads the first 64 registration files of a folder in name order and records a refusal when there are more.

The owner then runs one command, for example from the script that restores its session after a restart:

    parlor-room link /srv/parlor-links/agent-a --provider claude --transcript /home/agent-a/.claude/projects/p/s.jsonl --pid "$PROVIDER_PID" --label "Night desk"

The command writes `<id>.json` in the grant folder and prints the session ID. Without `--id` it takes the next free
`<provider>-<folder tag>-<n>` (the tag is 8 hex digits from the grant folder's path), so several agents of one type
each get a unique ID, in one grant folder or across several. Without `--label` the room names the session
from its family, numbered when the family repeats ("Claude", "Claude 2"). The room numbers any label that another
row already shows, so no two rows show the same name, and a row that is already shown keeps its name. Run it again with the same `--id` to replace a
registration, for example after the provider restarts. `parlor-room unlink FOLDER ID` removes one. The room reads
the folder at most once a second, and the page adds or drops the session on its next list refresh (10 seconds).

The console account needs read access to the grant folder and its files (for example a group shared with the
owner), and to the transcript. A registration file is written with mode `0640`.

## Codex owner read endpoint

For read-only service access, run `python3 -m parlor_room.codex_read_bridge OWNER_CONFIG` as the Codex owner. The owner config gives the absolute `app_socket`, registered `thread`, absolute `read_socket`, and console `caller_uid`. Give the console account access to the read socket through a group restricted to the owner and console. Keep the raw app-server socket private.

Set `read_socket` and `owner_uid` in the corresponding console session. The endpoint accepts snapshot requests for one configured thread. For operator messages, configure an absolute `send_enable_file` in the owner config and set `send` in the console session. The owner must keep a regular, owner-only file at that path with mode `0600` and the contents `enabled` plus a newline. Remove the file to stop new sends. Native queuing handles sends in the same registered thread. The composer says "Queue a message" during a turn and shows pending messages. Stop interrupts the displayed active turn. If Codex leaves messages queued after an interruption, Run queued starts the next one. Use Edit for a pending plain text message, or Remove to take a pending message out of the queue. An action for a message that already started expires. The endpoint has no approval route.

During an active Codex turn, **Send now** adds your draft to that turn. If the turn ends before delivery, the draft stays in the composer.

### On Windows (read-only)

Run `python -m parlor_room.windows_codex OWNER_CONFIG` under the account that runs Codex, without administrator rights. The owner config holds exactly these three values:

- `app_socket`: the app-server's Unix socket. A Codex that uses its background server has it at `app-server-control\app-server-control.sock` in the Codex home folder. Give its real path on a fixed disk of this computer. The bridge refuses network and `subst` drives, and any path with a link or junction in it.
- `thread`: the ID of the registered conversation.
- `read_pipe`: a pipe name for the room, such as `\\.\pipe\parlor-room-codex`. Double each backslash in JSON.

Set the same `read_pipe` in the console session. The room must run under the same account. The bridge never starts Codex and never loads a conversation: one that no server has loaded shows as unavailable. It cannot send, change the queue or answer an approval, and it refuses a config that names anything else. A Codex that runs with `--no-daemon` has no socket, so it cannot be linked. Do not pause the bridge's console window, for example by selecting text in it: a refused caller is logged there, and the bridge waits until that line is written.

## Registered terminal owner

Run `python3 -m parlor_room.terminal_owner /path/to/registration.json` as the session owner after the owner reviews the exact prompt profiles. The owner registers one pane, one provider process, one transcript, and one console UID. Use a regular registration file with mode `0600`. Keep the Unix endpoint in an owner-controlled folder that the console group can traverse. The console uses the existing `input_socket` and `input_uid` settings.

Use the automatic probe settings, plus `owner_process` with the provider PID and Linux start ticks, and `automatic.pane_start_ticks` with the pane process start ticks. Use `owner_tag` in the registration and the distinct `@parlor_room_owner` option on the registered tmux server. A replaced process or socket makes the endpoint unavailable. The owner enable file defaults to absent. Register no live session until the owner verifies its own prompt, queue behavior, and transcript receipt.

The automatic probe settings are described under "Isolated input probe" in [Security model](security-model.md).

## When a provider restarts

When the provider restarts, the owner restores the registered conversation and starts a fresh gate with the new pane PID. The page marks the old gate unavailable, reads the replacement registration on its next refresh, and discards the previous connection generation. It never resends a pending message.
For a bound transcript, set `owner_process` to the registered provider PID and its Linux start ticks. The room withholds the old transcript if that process exits or the bound file disappears. Register the replacement process and transcript before the room reconnects.
