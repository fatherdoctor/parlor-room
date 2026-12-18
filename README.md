# Parlor Room

Parlor Room is a private browser interface for existing coding agent sessions. It provides one-use operator enrollment and three local adapters in a single process. It starts no agent process. Use the loopback configuration for development. The application has no outside assets, runtime packages, or service calls.

## Run and test

Use Python 3.11 or newer. From this directory, run `python3 -m unittest discover -s tests -v`. Use `for f in parlor_room/web/*.js; do node --input-type=module --check < "$f"; done` for the frontend syntax check if Node is installed. The page has no build step. `app.js` is a small entry module; each feature has its own module (`ui-sessions.js`, `ui-messages.js`, `ui-queue.js`, `ui-composer.js`, `ui-connection.js`, `ui-settings.js`, with the shared elements and helpers in `ui-dom.js`) and its own stylesheet, linked in order after `app.css`. A new script or stylesheet needs a row in `ASSETS` in `server.py`. Tests find the page files through `tests/web_source.js`. The tests use synthetic conversations or local sockets. No test sends messages to an agent.

Keep your configuration and credential state outside this checkout. Use the example configuration as a starting point. Create the parent directory of `access_file` with mode `0700`. Start the preview with `./parlor-room serve /path/to/local-config.json`. The Python package also installs the `parlor-room` command.

From an operator terminal, run `./parlor-room key /path/to/local-config.json http://127.0.0.1:8447` to reset access. This revokes old links and cookies. Use `enroll-device` to add a phone or desktop without revoking other devices. The command prints the new link once. Keep the link out of logs. For a remote operator, set `enrollment_uid` to the dedicated account UID. The command then requires that account, including when stdout is not a terminal. System permissions control who can run as that account.

## First setup and recovery

Run `./parlor-room setup /path/to/local-config.json` from the operator terminal to create a site with no sessions. It writes a loopback configuration on port 8447 and creates the `access_file` folder with mode `0700`. Use `--name`, `--time-zone`, `--text-size`, `--density` and `--theme` for the site fields, and `--port` or `--access-file` for a new file. A browser with no sessions shows the site name and **Add an agent**.

Run `setup` again on an existing file to change site fields only. Sessions, labels, grants and listeners stay as they are. A file that `serve` would refuse is never replaced: setup stops and names the check.

Every save passes the same validation as `serve`. A refused change writes nothing. A save writes a private temporary file and renames it over the configuration. Before that rename, the file it replaces is kept as `<name>.last-good`, but only if that file is still valid.

Run `./parlor-room check /path/to/local-config.json` to validate a file. The check reports the site, the access folder and the status of each session. If the file is refused, `check --restore` puts the last good copy back and keeps the refused file as `<name>.failed`.

## Add an agent

Parlor Room never starts an agent. Start the session on the host as usual. Add its row to `sessions` as the registration table below describes, then run `check` and restart `serve`. The page lists the new session read-only until its owner turns on input.

## Site settings and upgrades

The configuration carries a `schema` number. A file without one is version 0. Parlor Room upgrades it in memory when it loads, and the file on disk does not change. The upgrade adds the default `site` block and keeps every session, label and grant. A file from a newer Parlor Room is refused, so a rollback never serves settings it cannot read.

The `site` block holds `name`, `time_zone` (an IANA name such as `America/Chicago`, default `UTC`) and `display` defaults: `text_size`, `density` and `theme`. Each display value is a default only. A choice saved on a device takes precedence for that device.

Each session `id` is its stable identifier for links, drafts, history, receipts and queues. Use 1 to 64 printable characters with no leading or trailing spaces. IDs must be unique. An upgrade never renames an ID. Fix a refused ID in the configuration file.

## Session registration

| Provider | Local config | Verification |
| --- | --- | --- |
| Codex | Register `socket` and `thread` for the existing app-server. Deployment uses only an owner-filtered endpoint. | The adapter read the active thread's local history. The native queue and approval routes pass protocol fixtures. Live approval delivery requires a supported route on the same connection. |
| Claude | Register the JSONL `transcript` for the current conversation. | The owner observed a live append about 120 ms after an event. Fixture tests cover complete records, partial records, and rotation. |
| Gemini | Register the ordinary generated JSONL `transcript` for the current conversation. | The owner observed updates about 35 ms after events. The parser read the selected live file and ignores internal records. |

## Link an agent live

An agent's owner account can add its session while the room runs, with no restart. The console configuration
gives that account a scoped grant under `registrations`:

```json
"registrations": [{"uid": 4242, "dir": "/srv/parlor-links/agent-a", "providers": ["claude", "gemini"],
                   "roots": ["/home/agent-a/.claude/projects"], "max_sessions": 4, "send": false}]
```

The owner then runs one command, for example from the script that restores its session after a restart:

    parlor-room link /srv/parlor-links/agent-a --provider claude --transcript /home/agent-a/.claude/projects/p/s.jsonl --pid "$PROVIDER_PID" --label "Night desk"

The command writes `<id>.json` in the grant folder and prints the session ID. Without `--id` it takes the next free
`<provider>-<folder tag>-<n>` (the tag is 8 hex digits from the grant folder's path), so several agents of one type
each get a unique ID, in one grant folder or across several. Without `--label` the room names the session
from its family, numbered when the family repeats ("Claude", "Claude 2"). The room numbers any label that another
row already shows, so no two rows show the same name, and a row that is already shown keeps its name. Run it again with the same `--id` to replace a
registration, for example after the provider restarts. `parlor-room unlink FOLDER ID` removes one. The room reads
the folder at most once a second, and the page adds or drops the session on its next list refresh (10 seconds).

The grant is the limit. The room refuses a registration, and writes one `register_agent` audit record, unless:

- the folder is a real directory of the owner or root that no group or other account can change;
- the file is a regular file of the owner (not a link), not group- or world-writable, and at most 16 KiB;
- the file holds only `id`, `label`, `provider`, `transcript`, `owner_process`, `input_socket`, `read_socket`
  and `send`; the provider is one the grant names; the session count stays within `max_sessions`;
- the transcript, and any socket, resolves inside a grant root and belongs to the owner; the room stores the
  resolved path and checks it again on every read;
- the `owner_process`, when given, is a live process of the owner with those start ticks;
- `send` is on only when the grant allows it, with a live `input_socket` of the owner. The room sets the gate's
  owner UID from the grant, never from the file;
- a Codex registration names only an owner `read_socket`; a raw app-server socket and approvals are never linked;
- the ID is new: a configured session, or an earlier file in sorted order, keeps an ID that repeats.

The console account needs read access to the grant folder and its files (for example a group shared with the
owner), and to the transcript. A registration file is written with mode `0640`.

Sends and approvals default to off. Claude and Gemini accept browser input only through a verified owner-side gate on a dedicated Unix socket. Configure its owner UID as `input_uid`. The gate must serialize all relevant native input, verify the session and prompt or draft state, and refuse stale sends. It accepts one bounded JSON line with `type`, `id`, `transcript`, and `text`. It replies with the same `id` and `accepted: true` only when that one submission reached the intended live session. No automatic retry follows a missing receipt. For Claude, a line typed during a turn counts as received when Claude Code records it as mid-turn input (a `queued_command` attachment). The page shows "Sent. Receipt pending." until a receipt or a timeout. After a timeout, the room keeps looking for the text for two minutes: a late match shows "Delivered.", and the warning ends after the two minutes in any case. Browser approvals stay in the terminal for these two adapters.

Parlor Room connects to a Codex owner endpoint through the existing app-server protocol. It never resumes a thread to obtain a subscription. Enable Codex writes only after a controlled proof, with an owner-filtered endpoint that restricts methods and the thread ID. Enable browser approvals only after that connection proves that provider requests and resolutions reach the second client.

## Codex owner read endpoint

For read-only service access, run `python3 -m parlor_room.codex_read_bridge OWNER_CONFIG` as the Codex owner. The owner config gives the absolute `app_socket`, registered `thread`, absolute `read_socket`, and console `caller_uid`. Give the console account access to the read socket through a group restricted to the owner and console. Keep the raw app-server socket private.

Set `read_socket` and `owner_uid` in the corresponding console session. The endpoint accepts snapshot requests for one configured thread. For operator messages, configure an absolute `send_enable_file` in the owner config and set `send` in the console session. The owner must keep a regular, owner-only file at that path with mode `0600` and the contents `enabled` plus a newline. Remove the file to stop new sends. Native queuing handles sends in the same registered thread. The composer says "Queue a message" during a turn and shows pending messages. Stop interrupts the displayed active turn. If Codex leaves messages queued after an interruption, Run queued starts the next one. Use Edit for a pending plain text message, or Remove to take a pending message out of the queue. An action for a message that already started expires. The endpoint has no approval route.

During an active Codex turn, **Send now** adds your draft to that turn. If the turn ends before delivery, the draft stays in the composer.

## Queue while a terminal session is busy

Claude and Gemini sessions take browser input only at an idle prompt. While such a session works, Send puts the message in Parlor's queue for that session. The queue shows each message as queued, with Edit and Remove. A page reload shows the queue again. The queue lives in the room's memory, so a restart of Parlor Room empties it.

When the send gate reports the idle prompt again, the room delivers the oldest message once through the same gate and receipt as a normal send. It never delivers during a turn, and never twice. A new message waits behind the queued ones. If the gate refuses a message, or the conversation changed, the message stays at the head as "Not delivered" and later messages wait. Edit it to try again, or remove it. The room keeps delivering while no page is open. Codex keeps its native queue.

## When Send is blocked

A blocked Send shows its reason as text above the composer whenever the field holds a draft, because a phone never shows a button's tooltip. The browser console also logs each change of the reason (`Parlor Room: Send blocked for <session>: <reason>`).

A reconnect, a terminal that drops out for a moment, or a new conversation gives the live view a new generation. A draft typed before that waits: the page says the session changed, and one press of Send keeps the draft for the conversation now shown. The next press sends it. The server still refuses a draft for a generation it no longer shows.

The server sends an update or a heartbeat every second. After 8 seconds of silence the page shows "No recent updates". After 8 more seconds, or when a new stream never answers, the page opens a new event stream. A page reload is never needed to recover.

## Text size

Open the **⋮** menu in the header and select **Text size**. Parlor Room saves the choice in this browser. Select a size separately in each browser you use. A browser with no saved choice uses the site's `text_size` default. A choice saved before the upgrade is kept.

## Theme

Open the **⋮** menu in the header and select **Theme**. Choose **System**, **Light** or **Dark**. Parlor Room saves the choice in this browser only. System follows the device setting and changes with it. Light and Dark stay as chosen when the device setting changes. A browser with no saved choice uses the site's `theme` default.

The page draws every color from the tokens at the top of `app.css`. `tests/test_theme_contrast.py` checks each text and control pair in both schemes: 4.5:1 for text, 3:1 for status dots, focus outlines and the send button. `tests/test_theme_browser.js` needs Playwright and Chromium. It checks reloads, two devices and a device change. Set `PARLOR_THEME_SHOTS` to a folder to save phone and desktop screenshots of both schemes.

## Messages and tool steps

Messages from all providers show Markdown headings, lists, emphasis, code, links, and tables.
Model HTML stays plain text. Links accept HTTP and HTTPS only.
Copy preserves the original message text.

Tool groups default to hidden. To enable complete steps, change `showToolSteps` to `true` in
`parlor_room/web/settings.js`. The page still hides a step without a specific title, content, or an exact time.
Codex live steps use the bridge receive time. History-only steps use an approximate turn-start time and stay hidden.

## Session details

On a desktop, read-only chips under the composer show the project, connection, branch, model, effort, and
permission mode. The page shows the connection itself. The other chips come from a `context` object in the
session snapshot, or in the session description. Each value must be a string of 120 characters or fewer. The
page leaves out a missing or other value. No adapter sends `context` yet. Phones hide the chips. The Connection
details dialog lists the same values.

## Operator input

Codex connections verify the local socket peer UID. Set `owner_uid` in the session configuration when the app-server runs under a different user. Without `owner_uid`, the peer must run as the console user.

The room writes action, UTC time, and result to standard error for sends, decisions, enrollments, and access resets. Those records omit keys, message text, and approval details.

## Isolated input probe

The `owner_gate` module is a test-only gate that ships with the source tree. It accepts only a tagged scratch tmux server with one session, window, and pane. Set the scratch server's `@parlor_room_probe` option to a new 32-character lowercase hex tag. Put the same value in the `probe_tag` test setting.

Use a scratch conversation and a private scratch directory. Configure absolute paths for `tmux_socket`, `gate_socket`, `transcript`, `input_lock`, and `ticket`. Set `provider` to `claude` or `gemini`. Set `pane` to the native pane ID and `caller_uid` to the probe client's Linux UID. Set `prompt_row` and `prompt_line` to the exact idle prompt row observed by the owner. Rows start at zero. Keep all paths and transcript contents out of source control.

From the owner account, run `python3 -m probes.owner_gate /path/to/probe.json` to wait on the test socket. After you confirm that the scratch pane is idle, run the same command with `--arm`. It arms one printable, single-line test message for 30 seconds. The gate requires printable text and refuses messages that start with `/`, `!`, `#`, or `@` after whitespace. Use `--disarm` to clear a ticket. The gate consumes its ticket, rejects a changed pane, and waits for the exact user record in the scratch transcript before it reports receipt. A peer relay fixture takes the same file lock to verify that the gate refuses overlapping input.

The one-shot probe refuses sends with an attached terminal client. An alternative test mode accepts an attached client. Replace the ticket and prompt settings with an `automatic` object containing an absolute `enable_file`, the current `pane_pid`, a `phase_offset` in rows from the cursor, and `profiles`. Each profile maps the exact status line at that offset to its `phase` and `composer` rules. Set `queues_while_busy` to false until a scratch conversation confirms the provider can queue typed input.

Write `enabled` and a newline in a regular owner-owned file with mode `0600` to enable the automatic probe. Use a bare composer line, with no placeholder that could also be a draft. Tmux screen checks are snapshots. The probe does not establish that terminal or relay input is coordinated with a browser send. Use both modes only with scratch conversations.

## Registered terminal owner

Run `python3 -m parlor_room.terminal_owner /path/to/registration.json` as the session owner after the owner reviews the exact prompt profiles. The owner registers one pane, one provider process, one transcript, and one console UID. Use a regular registration file with mode `0600`. Keep the Unix endpoint in an owner-controlled folder that the console group can traverse. The console uses the existing `input_socket` and `input_uid` settings.

Use the automatic probe settings, plus `owner_process` with the provider PID and Linux start ticks, and `automatic.pane_start_ticks` with the pane process start ticks. Use `owner_tag` in the registration and the distinct `@parlor_room_owner` option on the registered tmux server. A replaced process or socket makes the endpoint unavailable. The owner enable file defaults to absent. Register no live session until the owner verifies its own prompt, queue behavior, and transcript receipt.

## Install gate

Deploy to enabled private LAN and WireGuard addresses only after the approved service account, filtered provider grants, and exact client ranges exist. Configure separate explicit addresses with `binds` in one process. Use a dedicated internal hostname for Parlor Room, distinct from other services on the box. Browser cookies span ports on one hostname. Use an internal HTTPS certificate for real conversations. The `allow_private_http_trial` flag permits an approved private trial with synthetic data. Provider processes, health checks, and sign-ins stay under their existing owners.

The repository contains no live unit, provider addresses, credentials, or transcript data. Before deployment, prove the owner-side boundaries, all required live actions, and the idle memory target on the installed runtime.

Keep local service wrappers and relay integration outside this directory. The key-reset command uses the local configuration. See `NOTICE` for the upstream reference license. Parlor Room does not yet have a project license.

When the provider restarts, the owner restores the registered conversation and starts a fresh gate with the new pane PID. The page marks the old gate unavailable, reads the replacement registration on its next refresh, and discards the previous connection generation. It never resends a pending message.
For a bound transcript, set `owner_process` to the registered provider PID and its Linux start ticks. The room withholds the old transcript if that process exits or the bound file disappears. Register the replacement process and transcript before the room reconnects.
