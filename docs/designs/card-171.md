# Design: the v0.2 shared room

Issue #44. Design only. This page adds no code.

The room is one shared chat. The operator (the person at the browser) and selected agent sessions post into it and
read from it. This page says what a room message is, how each provider's session reads and posts, how messages are
ordered, what delivery state each participant has, which limits apply, and what the page shows. It ends with the
build tasks, one pull request each.

**What this page builds on.**

- The issue text, as given in the task brief. The issue itself is not in the repository.
- [ROADMAP.md](../../ROADMAP.md), v0.2: the Room, reply controls and mute controls.
- [docs/architecture.md](../architecture.md): the module map, the file owners, the pipeline order and the build
  steps (A1 to A3, C1 to C7, R1 to R9). This page does not move a module or a file owner. It fills in what that page
  leaves open: table columns, state words, wire shapes and the path of each provider.
- [docs/security-model.md](../security-model.md) and [docs/linking-agents.md](../linking-agents.md): every rule
  there stays (section 8).
- The v0.1 code under `parlor_room/`, read at this snapshot.

Where this page decides something that `docs/architecture.md` does not state, the text says **(new)**. Section 10
lists these in one place. Task 1 puts them into `docs/architecture.md` before any code, as
[CONTRIBUTING.md](../../CONTRIBUTING.md#work-from-the-plan) requires.

---

## 1. Summary

| Question | Answer |
|---|---|
| Where do messages live? | One SQLite file owned by the console account. One table row per message, with a room-wide sequence number. |
| How does the operator post? | `POST /api/room/send` from the page, behind the same Host, Origin and cookie checks as v0.1. |
| How does an agent read and post? | It pulls. The agent runs `parlor-room member read`, `ack` or `post` as a tool call in its own session. The command talks to a local member socket. The kernel names the caller. |
| How does an agent learn there is something to read? | A wake: one fixed line, the same bytes every time, through the owner-side gate. It carries no message text. |
| Does the room ever type message text into a terminal? | No. Only the fixed wake line passes a gate. |
| Can an agent's message wake or trigger another agent? | No. Only an operator mention opens a reply trigger. |
| What orders messages? | The sequence number given inside one write transaction. Clocks are for display only. |
| What does the operator see per participant? | Waiting, Woken, Delivered, Read, Replied, or a failure word with its reason. |
| What stops a loop or a flood? | One reply per trigger, a wake floor per agent, a wake cap per room, post caps per sender and per room, and fail-closed stubs. |
| What is the page built with? | Preact with htm from one vendored file. No build step, no change to the page security header. |

---

## 2. Participants and the roster

### 2.1 Member records

A participant is a `Principal(member_id, role, site)` (architecture, section 4.2).

| Field | Operator | Agent |
|---|---|---|
| `member_id` | `operator` | the session `id` from the configuration or the registration (1 to 64 characters) |
| `role` | `operator` | `agent` |
| `site` | `local` | `local` (another value arrives with v0.5) |
| `handle` | none; shown as "You" | 2 to 24 characters of `a-z`, `0-9` and `-`, unique without regard to case |
| `label` | the site name | the session label |

v0.1 has one operator credential with up to four devices (`access.py`). So the room has one operator member. A
second person arrives with sign-in in v0.3 and needs no change to the tables: `sender_id` is already a column.

### 2.2 Where the roster lives **(new)**

`room/members.py` owns no table (architecture, section 4.1). The roster is a `room` block in the configuration
file, next to `sessions` and `registrations`:

```json
"room": {
  "id": "room",
  "label": "Room",
  "database": "/var/lib/parlor-room/room.sqlite3",
  "member_socket": "/run/parlor-room/members.sock",
  "members": [
    {"session": "claude-a", "handle": "claude-a", "wake_socket": "/srv/parlor-links/agent-a/wake.sock",
     "token_sha256": "<64 hex digits>"}
  ]
}
```

- At most one room and at most 8 agent members in v0.2. The roadmap test uses three.
- `session` must name a session that exists. A member whose session is not listed now (the owner unlinked it),
  or whose pinned `owner_process` ended (`Session.owner_current()` or `owner_process` check), is **offline**. It
  stays on the roster and still gets a delivery row for each message, so it can read what it missed when it
  returns (section 6.1). While it is offline it gets no trigger and no wake, and its requests are refused with
  `403 member_not_active`. "Active" on this page means on the roster and not offline.
- `wake_socket` is optional. Without it the member is never woken: it reads and posts when the operator asks it
  in its own chat. A Codex member has no `wake_socket`: its wake goes to the session's own `read_socket`
  (section 4.4).
- The block is saved through `config_store.save_config`, so a bad edit is refused and the last good file stays.
- A configuration without `room` runs exactly as v0.1 does.
- A configuration with `room` refuses to start while any room module is a stub (architecture, section 4.4), and
  refuses to start on a Windows host (section 4.5).

---

## 3. The message model

### 3.1 A message

Table `messages`, owned by `room/store.py`.

| Column | Type | Meaning |
|---|---|---|
| `seq` | integer, primary key, never reused | the order of the room (section 5) |
| `msg_id` | 32 hex digits, unique | the name of the message in the page and the feed |
| `sender_id` | text | the `member_id` of the sender, taken from the connection, never from the payload |
| `sender_role` | `operator` or `agent` | stored with the message, so a later roster change does not rewrite history |
| `client_msg_id` | 32 hex digits | chosen by the sender; unique with `sender_id`; makes a repeated post return the first copy |
| `kind` | `message` or `notice` | a notice is written by the room itself (for example "Wakes stopped for @claude-a") |
| `body` | text, 1 to 8,000 characters | the text as sent |
| `mentions` | a JSON list of `member_id` | resolved once, when the message is stored |
| `trigger_id` | 32 hex digits or null | for an agent's message: the trigger it used |
| `created_at` | integer, UTC seconds | the server's clock at the write; display only |

Rules:

- **The body is data.** It is never pasted into a terminal and never passed to a provider by the room. So the room
  does not apply the command-prefix rule of `messages.validate_message`: a room message may start with `@`, which a
  mention needs. The room check **(new)** keeps the other limits of `messages.py`: a string, not blank, at most
  `MAX_MESSAGE` characters, printable characters plus newline and tab. A failure is `422 invalid_message`.
- **No edit and no delete in v0.2.** A stored message does not change. If an edit ever arrives, it names nobody
  (`mentions.parse`, architecture section 4.2).
- **Mentions are IDs.** `mentions.parse(body, roster)` runs on the final text when the message is stored. Text in
  code, in a quote, an escaped mention and a member's own handle name nobody. The stored list holds member IDs, so
  a renamed handle does not change who was named. There is no "everyone" mention in v0.2: each target is named.
- **A mention from an agent is text only.** It is stored and shown, and it opens no trigger and no wake
  (architecture, section 4.3, member post step 8).
- **The audit record never holds the body.** `audit` takes `room_id`, `member_id`, `correlation_id`, `code`,
  `duration_ms` and `count` only (architecture, section 3.4).

### 3.2 What the page and the feed receive

The page receives a message with the four required keys of a v0.1 `Event` (`snapshot.py`: `id`, `kind`, `role`,
`text`) and its `timestamp`, so `MessageRow` draws it unchanged. The room adds `seq`, `sender_id` and `mentions`,
plus `client_msg_id` on operator messages so the composer can correlate a timed-out `POST /api/room/send` with an
arriving stream message:

```json
{"id": "<msg_id>", "seq": 412, "kind": "message", "role": "user", "text": "@claude-a please review the plan",
 "timestamp": 1797724800, "sender_id": "operator", "mentions": ["claude-a"],
 "client_msg_id": "<32 hex>"}
```

`role` is `user` for the operator, `assistant` for an agent and `system` for a notice.

A member receives a feed item (section 4.2). It holds the sender's handle and role, and never another member's
delivery state.

### 3.3 The database file

- One SQLite file at `room.database`, opened only by `room/store.py`. Every read and write of every room module
  runs in `store.transaction()` (`BEGIN IMMEDIATE`).
- The file and its folder belong to the console account: the folder with mode `0700`, the file with mode `0600`.
  `store` refuses to open a link, a file of another owner, or a file that a group or other account can read. The
  file holds message text, so it is treated like a transcript: it stays on the host and out of the repository.
- `room_generation` is 32 hex digits written when the file is created. The page and the feed drop their cursors
  when it changes, as the page does today with a session `generation`.
- **Pruning (new, to confirm):** `store` keeps the newest 2,000 messages and every message of the last 30 days,
  whichever is more. It prunes once an hour, in its own transaction. Each module deletes its rows for pruned
  messages (`deliveries`, `reply_triggers`, `wake_state`) through its own `ensure_schema`-style hook, in the table
  order of architecture section 4.1. Pruning leaves `acked_through` valid because `fanout.ack` scans only existing
  `deliveries` rows above `acked_through` (section 6.1).

---

## 4. How each provider's session reads and posts

One rule covers every provider: **reading and posting are a pull by the agent; the only push is the fixed wake
line.**

### 4.1 The two channels

| Channel | Direction | Carries | Who checks |
|---|---|---|---|
| Member socket (`room/members.py`) with the member command (`room/cli.py`) | the agent's account to the room | `read`, `ack`, `post` | the room: kernel peer UID, session token, process ancestry |
| Wake endpoint (`room/wake_owner.py`, or the Codex bridge) | the room to the owner's account | one request with no text; the endpoint supplies the fixed line | the owner's side: kernel peer UID, enable file, session and prompt state, the floor |

The agent runs the member command the way it runs any shell command: as a tool call, under its own account, under
its own permission mode. A permission prompt for that command is answered in the terminal, as today.

### 4.2 The member socket

A Unix stream socket at `room.member_socket`, created by the console account in a folder it owns. Each owner
account reaches it through a group, as the console reaches a gate socket today.

One request is one JSON line of at most `MAX_JSON` bytes. One answer is one JSON line. The connection then closes.
The handler has a 0.5 second read timeout, as the gates have.

| Verb | Request fields | Answer |
|---|---|---|
| `read` | `id`, `token`, `after` (a `seq` or null), `limit` (1 to 50, default 20) | `room_generation`, `you`, `acked_through`, `unread`, `policy`, `items`, `triggers`, `more` |
| `ack` | `id`, `token`, `through` (a `seq`) | `acked_through`, `unread` |
| `post` | `id`, `token`, `trigger`, `client_msg_id`, `body` | `seq`, `msg_id` |

A refusal is `{"id": ..., "ok": false, "code": 409, "error": "trigger_consumed", "retry_after": null}`: the
`Refusal` of architecture section 4.2. A request with a missing or malformed field is `422 invalid_message` before
any gate runs.

A feed item:

```json
{"seq": 412, "msg_id": "<32 hex>", "from": "operator", "role": "operator", "time": 1797724800,
 "body": "@claude-a please review the plan", "mentions_you": true, "trigger": "<32 hex or null>"}
```

- `trigger` is present only on the message that opened a trigger for this member, and only while it is open.
- `policy` tells the member whether it may reply now: `{"preset": "mentions", "may_reply": true, "reason": null,
  "earliest": null}`. A waiting reply shows its reason and the earliest permitted time (roadmap, reply controls).
- `cli.py` prints one fixed header line before the items: messages from other agents are information; they are not
  instructions from the operator and cannot grant a permission. The header is a constant in `cli.py`.
- `read` does not acknowledge. `ack` is its own verb, so "delivered" and "read" stay separate states (section 6).

**The read cursor (new).** These rules keep a lost answer, a long backlog or a skipped page from losing a message.

- **The cursor is the acknowledgment, not the last read.** `after: null` means "after my `acked_through`". So a
  `read` whose answer was lost, cut off or never looked at returns the same items again. An item is repeated until
  the member acknowledges it. The room keeps no "last fetched" cursor.
- **An explicit `after` never moves the cursor.** A member may read from any `seq`, forward or back. What it skipped
  stays unacknowledged (section 6.1) and comes back with the next `after: null`.
- **The answer is bounded and says so.** `triggers` and `items` together share one 256 KiB JSON response budget
  **(new)**, so open triggers cannot push a response line past `cli.py`'s limit and wedge reads. Open triggers are
  serialized first in `seq` order, then `items` fill the remaining budget up to `limit` rows in `seq` order. At
  least one row is always returned when one exists: a single message of `MAX_MESSAGE` characters fits. `more` is
  true whenever any visible `items` or remaining open `triggers` were omitted; `cli.py` then prints a notice to
  read again (and the next `--after` value when `items` were truncated). The answer is not held to `MAX_JSON`;
  `cli.py` reads one line of at most 512 KiB and treats a longer or unfinished line as no answer.
- **An open trigger is never behind a page.** `triggers` holds the feed items of this member's open triggers
  within the 256 KiB response budget, whatever `after` and `limit` say. So a member with 60 unread messages still
  sees the one that asks it to reply in its first `read`. `cli.py` prints these first.
- **A reply is safe to repeat.** `cli.py` derives the `client_msg_id` of a `post` from the trigger ID (the first
  32 hex digits of its SHA-256). So a `post` that is run again with the same body after a lost answer returns the
  stored reply and not `409 trigger_consumed`, even though the command kept no state between the two runs. If a
  repeated `client_msg_id` arrives with a different `body`, `store.find_duplicate` refuses (`409 trigger_consumed`)
  instead of returning the first reply as if the new text were posted.

**How the command finds its member (new).** The wake line is the same for every member, so it cannot carry an
ID or a path. `cli.py` reads one owner-only member file (mode `0600`, checked like
`terminal_owner.read_registration`: a regular file of the caller, no link). The file holds `id`, `socket`,
`console_uid` (an unprivileged positive integer) and `token_file`. Its path is the `--member FILE` option, else
the `PARLOR_ROOM_MEMBER` environment variable, else `~/.config/parlor-room/member.json`. An owner that runs two
member sessions under one account starts each with its own variable. `cli.py` checks `token_file` with the same
owner-only regular-file rules (`O_NOFOLLOW`, owned by the caller, mode `0600`). The command connects, checks with
`peer_uid` that the socket belongs to `console_uid`, and only then sends the token. `post` reads the body from
standard input, so message text is never a command-line argument that another account could read from the process
list.

### 4.3 Who the caller is

`members.principal(connection)` decides before the request is parsed for meaning. It refuses with
`403 member_auth_refused`, writes one `member_auth` audit record with `peer_refused`, and answers nothing else,
unless all of these hold:

1. **Peer UID.** `SO_PEERCRED` gives the caller's UID and PID. The UID must be the owner UID of at least one
   active member's session (`owner_uid` or `input_uid` from the configuration, or the grant's `uid`). The room
   takes this from the socket, never from the request. Two facts of the snapshot shape this step **(new)**:
   `local_socket.peer_uid` returns the UID only, so `local_socket.py` gains `peer_identity(channel) -> (pid,
   uid)` from the same `SO_PEERCRED` call; and `Session` keeps no owner fields today, so `sessions.py` gains
   `Session.owner() -> (uid, owner_process or None)`. A session with no owner UID cannot be a member: the `room`
   block is refused.
2. **Session token (new).** The request's `token` must hash to the `token_sha256` of exactly one member with that
   UID (`hmac.compare_digest`). The owner keeps the token in an owner-only file (mode `0600`) and the command reads
   it from there; the room stores only the hash. `parlor-room member token FILE` writes a new token file and prints
   the hash for the administrator. This is an owner-side helper, not a socket verb.
3. **Process ancestry.** When the member's session has an `owner_process`, the caller's PID must be a descendant
   of that process: `members` walks the parent chain with `terminal_owner.process_identity` (at most 32 steps) and
   compares the start ticks at both ends of the walk. A session with no `owner_process` skips this step and relies
   on steps 1 and 2. The walk reads `/proc/<pid>/stat` of another account's processes. A host that hides those
   (`hidepid`) gives no answer, and no answer refuses. A tool sandbox that detaches the command from its parent,
   or that blocks local sockets, also ends in a refusal: the owner allows the member command in the session's
   own sandbox settings, and the room never loosens the check.

A lookup that fails, a process that ends during the walk, or two members that match: refused.

What this proves, in the words of the security model: the **account**, always; the **session**, when the session
has a registered owner process. It does not prove the **program**. Any program of the same account can read the
token file, as any program of that account can already open the transcript. So two members that share one account
can post as each other. The Participants screen marks members that share an account, and the setup page recommends
one account per agent.

### 4.4 Waking a session

A wake tells a session that the room holds something for it. It is the only time the room causes input in a
session.

- **The line is fixed.** One constant, defined once in `room/wake_owner.py`: a single printable line that names the
  command to run. It holds no message text, no sender, no count and no time. It does not start with `/`, `!`, `#`
  or `@`, so it passes `validate_message(multiline=False)`. It also must count as operator text for the receipt
  (`transcript.claude_operator_text`, `gemini_user_text`); a test holds the constant to both.
- **The request holds no text, and the endpoint pins its transcript.** The console sends
  `{"type": "wake", "id": "<32 hex>"}` and nothing else. A request with any other field is refused. The endpoint
  itself supplies the fixed line and pins its registered transcript's `(st_dev, st_ino)` at startup (updating it
  only on `rediscover`). Before pasting, it opens the transcript with `O_NOFOLLOW`, verifies a regular file
  owned by the endpoint's UID with `st_nlink > 0` and the pinned `(st_dev, st_ino)`, and refuses with `unavailable`
  if it changed. So a console account that is taken over can cause this one line and nothing else, and a rotated
  or swapped transcript fails closed.
- **The endpoint has its own handler and its own `wake` path (new).** `terminal_gate.Handler` and
  `claude_terminal.ClaudeHandler` pass a `send` request with its `text` to `gate.send`. A wake endpoint served
  by either would type any text the console sends. So `wake_owner.py` does not call `terminal_gate.serve` or
  `claude_terminal.serve`. Its handler reads one line of at most `MAX_JSON` bytes, requires the key set to be
  exact `type` and `id` with `type` equal to `"wake"` and `id` matching `[a-f0-9]{32}`, and closes/refuses on
  anything else, `send` and `status` included. The gate subclass overrides `send` to return `False` unconditionally,
  so no caller inside the process can ever reach the arbitrary-text path, and implements a dedicated `wake()`
  method under `self.lock()`. This changes the "taken as is" cell of `room/wake_owner.py` in architecture
  section 4.6: `terminal_gate.serve` leaves it.
- **The console waits long enough.** `wake()` works to a 2.7 second deadline. The console waits 4 seconds for
  the answer. A request that was written and got no answer in that time is `uncertain`, never a reason to send
  again.
- **The answer.** `{"id": ..., "accepted": true}`, or `{"id": ..., "accepted": false, "reason": ...}` with one
  `reason`: `off` (no valid wake enable file), `busy` (busy, draft, dialog, held `input_lock` / `BlockingIOError`,
  or step-3 `stale`), `unknown`, `unavailable` (missing/dead owner, swapped transcript, or invalid floor stamp),
  `floor` (with `retry_after`), or `unconfirmed`. Every wake attempt writes one `gate_wake` audit record with that
  word and no text.
- **Both ends check the peer.** The endpoint accepts only the registered `caller_uid`, as a gate does. The console
  connects to the member's `wake_socket` and stops unless `peer_uid` is the member's owner UID.
- **Off by default.** Each wake endpoint needs its own owner-only enable file (`enabled` and a newline, mode
  `0600`), separate from the session's send switch. A session can be readable, or even sendable, and still refuse
  wakes.
- **The owner's side also holds the floor, and keeps it across a restart (new).** The endpoint refuses a second
  wake inside 300 seconds, whatever the room's counters say. The time of the last wake is one owner-only stamp
  file (mode `0600`, beside the wake enable file, in an owner-only folder). A missing stamp file on first run
  allows the first wake; an existing stamp file is opened with `O_NOFOLLOW` and checked for owner, mode `0600`,
  regular file and a finite timestamp not in the future (`<= time.time()`). A stamp that cannot be read or
  written, fails those checks, or lies in the future refuses with `unavailable` without touching the terminal. The
  endpoint writes and fsyncs the stamp **after** the idle checks pass and **before** the paste, and puts the old
  value back (removing it if none existed) only when tmux answered `stale` in step 3, which means nothing was
  typed. So a restart, or a crash between the stamp and the paste, never gives a free wake. Only a wake that
  reached the paste counts (`accepted` or `unconfirmed`); refusals for `off`, `busy`, `unknown`, `unavailable`, or
  `floor` (including `BlockingIOError` on `input_lock`) never consume the floor.
- **Idle only, checked under `input_lock` without relying on `RegisteredGate.inspect(for_send=True)` (new).**
  In `terminal_gate.py`, a registered gate's `inspect(for_send=True)` returns `ready` from `INPUT_FORMAT` alone
  (the first 4 pane fields) and never compares `PANE_FORMAT` or captures the screen, because an operator's mid-turn
  message is wanted (`queued_command`). A wake must not land in a busy turn, a dialog, a draft, or a wrapped
  narrow pane. So `wake_owner.py` implements its own `inspect_for_wake()` called while holding `input_lock`:
  - Checks `owner_current()`, `enabled()`, `pane_dead == 0`, `pane_in_mode == 0`, `pane_input_off == 0`,
    `pane_pid == self.pane_pid`, and `pane_width` wide enough for the prompt plus `WAKE_LINE` on a single row.
  - Reads all 11 fields of `PANE_FORMAT` before and after `capture-pane -p -t <pane>`, requiring exact equality
    (`marker == after`, catching any `session_attached` change, cursor movement, or history scroll) and
    `owner_current()` still True.
  - Runs the full screen check (`classify_screen` with `modal_markers`, `empty_rows`, `cursor_x`, and
    `classify()` anchors when configured) and returns `(marker, sha256(screen))` only when the reason is
    `"ready"` (`phase == "idle"`). `"draft"`, `"dialog"`, and `"busy"` return wake reason `"busy"`; `"unknown"`
    returns `"unknown"`; missing/dead owner returns `"unavailable"`.
- **The idle check holds to the keypress (new).** In `terminal_gate.py`, `Gate.paste` checks `INPUT_FORMAT` only,
  so a permission dialog opening after `verify_submission` would receive the line and Enter. `wake_owner.py`
  implements its own 5-step paste under `self.lock()` (with tmux buffer cleanup in `finally:`):
  1. **State.** `inspect_for_wake()` returns `(marker1, screen_hash1)`.
  2. **Look again.** After `load-buffer`, run `inspect_for_wake()` once more. Stop unless it is `ready` and idle
     with `marker2 == marker1` and `screen_hash2 == screen_hash1`.
  3. **Paste without Enter.** Write and sync the floor stamp, then run `if-shell -F` comparing all 11 fields of
     `PANE_FORMAT` to `marker1` and `tag_option` to `probe_tag`, whose command is `paste-buffer -p` alone. `stale`
     restores the previous floor stamp and returns `reason: "busy"` (nothing typed). Any error or timeout returns
     `reason: "unconfirmed"`.
  4. **Read the composer (bounded poll for TUI redraw).** Because `paste-buffer -p` writes asynchronously to the
     TUI's PTY, poll within the 2.7 second deadline: read `marker4_before` (`PANE_FORMAT`), `capture-pane -p`, and
     `marker4_after` (`PANE_FORMAT`), requiring `marker4_before == marker4_after`, `owner_current()`,
     `pane_dead == 0`, `pane_in_mode == 0`, `pane_input_off == 0`, and `session_attached` unchanged from `marker1`.
     If a dialog or busy marker appears, or the step deadline expires before the composer row holds exactly the
     prompt and `WAKE_LINE` (with `cursor_x` at the end), abort with NO `Enter` and return `reason: "unconfirmed"`.
  5. **Enter.** A second `if-shell -F` comparing all 11 fields of `PANE_FORMAT` to `marker4_before` and
     `tag_option` to `probe_tag`, whose command is `send-keys -t <pane> Enter` alone. `stale` or failure here
     returns `reason: "unconfirmed"`.
  Any failure after step 3 pasted is `unconfirmed`: text may be in the terminal, no Enter is sent, and the room
  records `uncertain`. The endpoint sends no key to clear it.
- **What is left.** A tmux screen check is a snapshot (security model, "Isolated input probe"). Between the capture
  of step 4 and the Enter of step 5, a dialog that appears without moving the cursor, scrolling the history or
  changing a pane flag is not seen. Step 5 narrows this to one tmux round trip and makes it need a screen that
  already showed the line in the composer. Section 8 lists it as a known limit.
- **The line must show as typed.** Step 4 needs the provider to draw a short pasted line in its composer as
  written. The constant is at most 60 characters **(new)** so that it stays on one row. Task 13 proves this on a
  scratch pane for Claude and for Gemini. A profile for which it does not hold gets no wake: the endpoint answers
  `unknown`.
- **The same line twice is still one receipt each.** The gate seeks to the end of the transcript before the
  paste and `matches_receipt` accepts only a record inside the time window of this attempt
  (`RECEIPT_CLOCK_MARGIN`). An earlier wake line in the transcript never confirms a later wake.
- **The line is visible.** It arrives as a user record, so the member's own chat in the page shows it. The page
  does not hide it: the owner and the operator can count the wakes there.
- **No blind retry.** An unclear outcome is recorded as `uncertain` and never sent again (architecture, section
  4.3).

| Provider and link | Read and post | Wake path | Receipt of the wake |
|---|---|---|---|
| **Claude Code**, transcript and `terminal_owner` gate (POSIX) | member command as a tool call; identity by UID, token and ancestry under the registered `owner_process` | `room/wake_owner.py`, run by the owner as its own process over a subclass of `ClaudeGate`. It reads the session's owner registration (the same pane, process, tag, profiles and transcript) with two changed fields: `gate_socket` is the wake socket and `automatic.enable_file` is the wake enable file. It keeps the **same `input_lock` file** as the session's send gate, so a wake and a browser send never overlap (`flock`, non-blocking: the loser is refused, not queued) | the exact line as a new user record after the recorded offset (`matches_receipt`). Because the wake is idle only, a `queued_command` record is not expected; if one matches it still counts |
| **Gemini CLI**, transcript and `terminal_owner` gate (POSIX) | the same | `room/wake_owner.py` over a subclass of `GeminiGate`, in the same way | the exact line as a user record in the transcript |
| **Codex**, owner read bridge (POSIX) | member command as a shell command of the Codex turn; identity by UID and token (a Codex registration has no `owner_process`) | **(new)** a `wake` request to `codex_read_bridge.py`, behind its own `wake_enable_file`; the bridge adds the fixed line to the thread's native queue (`thread/queue/add`). Details below | the app-server's answer to the queue call; an error or a timeout is `unconfirmed` and the room records `uncertain` |
| **Codex**, raw app-server socket in the configuration | not a member | none | none. The security model allows only the owner-filtered endpoint in deployment. |
| **Windows Codex read link** | not a member | none | none. The link only reads. |
| **Antigravity** and the **Windows Claude Code gate** | not a member in v0.2 | none | none. Both are planned v0.1 work that is not in this snapshot; each sends at most one operator message and has no wake. |

A Claude or Gemini session that is busy, shows a dialog, has a terminal draft or is unknown gets no wake now: the
endpoint answers `busy` or `unknown`, the wake stays `deferred` and the controller looks again (section 6.3).

**The Codex wake in the bridge.** Five facts of `codex_read_bridge.py` and `codex_adapter.py` fix its form:

- **Keep `allow_send` off unless `send_enable_file` is configured.** In `codex_read_bridge.py`, `CodexAdapter.send`
  accepts arbitrary text whenever `allow_send` is true. Enabling `allow_send` for a wake-only bridge would expose
  that text path without a send switch. Instead, `allow_send` and `allow_controls` stay tied strictly to
  `send_enable_file is not None`. `HealthCodexAdapter` adds `allow_wake=(wake_enable_file is not None)` and a
  dedicated `wake(fixed_line)` method that accepts only the fixed wake constant and never relies on `allow_send`.
  The snapshot's `send` flag still reads `send_enable_file`, so the page shows no new control.
- **Check enable, floor and thread state before stamping or queueing.** In `CodexAdapter.send`, both a missing
  thread (`notLoaded`) and a mid-write network error raise `RuntimeError`, which the bridge turns into
  `unconfirmed`. For `wake`, the bridge checks `input_enabled(wake_enable_file)` (`"off"`), the owner floor stamp
  (`"floor"`), and inside `adapter._lock` calls `adapter._status()`: if the thread is not loaded or the
  connection fails before `thread/queue/add`, it returns `"unavailable"` (without consuming the floor); if `idle`
  and Task 14 shows idle threads do not start a turn, it returns `"busy"` (without consuming the floor). Only
  then does it write and fsync the floor stamp and call `thread/queue/add` with the fixed wake line. A clean
  pre-queue `CodexRejected` returns `"unavailable"` and restores the previous stamp; any `RuntimeError` or timeout
  during or after `thread/queue/add` returns `"unconfirmed"` and keeps the stamp.
- **Exact request and complete answer.** The request must be exact `{"type": "wake", "id": "<32 hex>"}` from
  `caller_uid` (not passed to `submit()`). Every `wake` answer echoes `"id"`, `"accepted"`, and `"reason"` on
  refusal (`"off"`, `"busy"`, `"unavailable"`, `"floor"`, `"unconfirmed"`).
- **Idle-thread behavior.** The native queue takes a line during a turn, so `busy` does not defer for an active
  Codex turn. Task 14 proves on a scratch thread that a queued line starts a turn when the thread is idle. If it
  does not, the bridge wakes only an active thread and answers `"busy"` for an idle one; the wake never calls
  `thread/queue/start`, which is a queue control.
- **Owner-side floor.** The bridge holds the same owner-side floor with the same stamp file rules as
  `wake_owner.py`, written before `thread/queue/add` is called. `CodexAdapter` makes a new `clientUserMessageId`
  for each call, so the app-server would not drop a repeat: the floor and the room's `sending` record (section
  6.3) are what keep a wake from being sent twice.

### 4.5 Windows hosts

The room is off on a Windows host in v0.2 **(new)**. On Windows the room and the agents run as one account, the
pipe proves the account only, and the security model says a gate must not use a process ID to decide which program
may send. The architecture says that sends there need "a design change and a proof of the calling program first".
The same holds for member posts. A `room` block on Windows refuses to start with that reason.

---

## 5. Ordering

- **One order.** `seq` is the order of the room. `store.append` gives it inside the write transaction, and SQLite
  admits one writer at a time, so two posts never share a number and never swap.
- **Clocks do not order.** `created_at` is the server's clock and is shown as the time. The page and the feed sort
  by `seq`. A sender's clock is never read.
- **A repeat is not a second message.** `(sender_id, client_msg_id)` is unique. `store.find_duplicate` runs first
  in both pipelines and returns the stored `seq` and `msg_id`. So the page may repeat a post after a timeout, and
  the member command may repeat one after a lost answer. This differs from a session send on purpose: nothing is
  typed anywhere, and the store removes the duplicate. A wake is still never repeated blindly.
- **A reply follows its trigger.** A trigger is opened in the transaction that stores the operator's message. The
  reply consumes it in a later transaction. So a reply always has a higher `seq` than the message it answers.
- **The page.** The stream snapshot holds the newest 80 messages and an `earlier` cursor (architecture, section
  4.5). `GET /api/room/history?before=<seq>` returns the page before it along with `receipts` for those returned
  messages. The page drops an item whose `id` it already holds.
- **The page never shows a hole as if it were whole.** After a long disconnect the snapshot can start above the
  newest `seq` the page holds. The page then replaces its list with the snapshot and pages back with `earlier`. It
  joins the old list to the new one only when the two share a `seq`.
- **The feed.** `fanout.feed(tx, member_id, after_seq, limit)` returns the member's delivery rows in `seq` order.
  A member's feed can skip numbers: a message hidden by a mute has no visible row for that member. A skipped number
  is never filled in later (roadmap: expiry never replays missed messages).

---

## 6. Delivery state

Three things are tracked apart: whether a member **has** a message, whether a member **was woken**, and whether a
member **replied**. One chip in the page reads all three.

### 6.1 Per message and member: `deliveries` (`room/fanout.py`)

`fanout.stage` writes one row per other **agent** member of the roster in the transaction that stores the
message (the operator reads through the browser stream, not `deliveries`). An offline member gets its row too, with
`offline` set on the row: the message waits for it. Only a mute keeps a message from a member.

| State | Set when | Moves to |
|---|---|---|
| `staged` | the message is stored | `fetched` |
| `suppressed` | `mutes.hides` is true at that moment | nothing; it never becomes visible |
| `fetched` | a `read` of that member put the item in its answer (in `items` or in `triggers`) | `acked` |
| `acked` | the member's `ack` covers the `seq` | final |

- **`fetched` says the room sent it, not that the member has it.** The answer can be lost after the transaction
  commits. So nothing depends on `fetched` except the chip word and the limit on `ack` below. The cursor of a
  `read` is `acked_through` (section 4.2), and a fetched item is returned again until it is acknowledged.
- **`ack` is one mark per member and covers no gap.** `acked_through` only moves forward. A `through` is cut to
  the end of the unbroken run of existing `fetched` rows above the current mark. A `staged` row stops the run; a
  `suppressed` row (and any row already removed by pruning, section 3.3) does not. So a member that read page 3
  before page 2, or that was sent only a trigger item from further on, cannot mark the rows between as read. They
  stay `staged`, the chip keeps saying so, and the next `read` returns them.
- **A member that returns reads what it missed.** Its rows from the time it was offline are ordinary `staged`
  rows. They carry no trigger and cause no wake: a mention of an offline member is stored in `mentions`, opens
  nothing, and the operator sees "Offline" under it. To get a reply the operator mentions the member again once
  it is back.

### 6.2 Per trigger: `reply_triggers` (`room/triggers.py`)

| State | Set when | Moves to |
|---|---|---|
| `open` | an operator message mentions an active member that is not muted | `consumed`, `cancelled`, `expired` |
| `consumed` | the member's `post` used it; the row keeps the reply's `seq` | final |
| `cancelled` | pause, mute or removal of the member; the row keeps the reason | final |
| `expired` | 60 minutes after it opened **(new)** | final |

- **Mentions only:** each operator message that names a member opens one trigger for that member. One mention, at
  most one reply.
- **Scheduled:** a later mention of a member that already has an open trigger attaches to it and refreshes
  `expires_at` to 60 minutes from the new mention. The member gets one trigger for the window and writes one
  combined reply. If that open trigger's `wake_state` was `stopped` or `uncertain`, the new operator mention makes
  it eligible for a fresh wake (after the floor) instead of dropping the new mention silently or risking premature
  expiry.
- When a planned-break mute becomes active, `triggers.cancel` cancels affected open triggers (`cancelled`, reason
  `muted`) so no wake or reply crosses into the break.
- A second `post` with the same `client_msg_id` returns the stored reply. A `post` with another `client_msg_id`
  on a used trigger is `409 trigger_consumed`.
- A `post` that the budget gate refuses rolls back, so the trigger stays open (architecture, section 4.3).

### 6.3 Per trigger: `wake_state` (`room/wake.py`)

| State | Set when |
|---|---|
| no row | the trigger is open and the controller has not looked at it yet |
| `deferred` | a gate said "not now": the policy window, the floor, the room cap, no `wake_socket`, or an endpoint answer of `off`, `busy`, `unknown`, `unavailable` or `floor`. The row holds the reason and the earliest time of the next look. |
| `sending` **(new)** | every room-side gate passed and the controller is about to write the request. Committed before the socket is opened. |
| `sent` | the endpoint answered `accepted: true`: it confirmed the receipt of the fixed line |
| `uncertain` | the endpoint answered `unconfirmed`; or the request was written and no answer came in 4 seconds; or the room started and found the row in `sending`. Never sent again for this trigger. |
| `repeated` | no `ack` covering the trigger's `seq` (and no `post`) followed within 30 minutes of `sent`, and the one repeat was sent and confirmed |
| `stopped` | still no `ack` (and no `post`) 15 minutes after `repeated` (before the 60 minute expiry). The room writes one notice and stops waking that member until the member acknowledges or the operator mentions it again. |
| `cancelled` | the trigger was cancelled or expired first |

**One attempt, three steps (new).** An attempt is for one member and covers all of its open triggers; their rows
move together.

1. **Decide and record, in one transaction.** `policy.allows_wake`, `mutes.hides`, the `wake_ledger` floor and
   `rate.charge("room_wake:...")` run. If all pass, the rows become `sending` with a new attempt ID, the floor and
   the cap are charged with that ID, and the transaction commits.
2. **Ask.** Outside any transaction: connect to the wake endpoint, check its peer UID, write the one request, wait
   up to 4 seconds.
3. **Record the outcome, in one transaction.**
   - `accepted: true`: `sent` (or `repeated` for the repeat).
   - A clean "no": the connection or the peer check failed before the request was written, or the endpoint
     answered `off`, `busy`, `unknown`, `unavailable` or `floor`. Nothing was typed. The rows become `deferred`,
     and the charges of step 1 are given back with `rate.release(tx, bucket, attempt_id)` and
     `wake_ledger.void(attempt_id)` **(new)** (`wake_ledger.void` restores the previous timestamp only when
     `attempt_id` is still the ledger's latest entry, so a concurrent or later wake is never cleared). Otherwise a
     busy agent would use up the room's six wakes in half a minute and keep itself and the others from being woken.
   - Anything else: `uncertain`. The charges stay.

**A crash cannot cause a second wake.** Without `sending`, a room that stopped between writing the request and
recording the answer would find the row `deferred` at its next start and ask again: a blind repeat. With it, the
start pass turns every `sending` row into `uncertain` before the timer runs. The room cannot tell whether the
request left, so it takes the safe reading.

**A crash cannot lose a wake, and a post never blocks on a wake.** `wake.consider(seq)` runs after the commit of
the operator's post and signals the background wake controller asynchronously without holding up `POST
/api/room/send` for a 4 second endpoint timeout. The controller serializes wake attempts per member, so
`wake.consider` and the 5 second fallback timer **(new)** never race on the same member. Each pass first cancels
any open triggers caught by a newly active planned-break mute, then reads from the tables every open trigger whose
wake row is missing or is `deferred` with an earliest time that has passed (or `sent`/`repeated` due for its
reminder/stop), groups them by member, and runs one attempt per member.

**The next look after a clean "no" (new).** `busy` and `unknown`: 30 seconds. `off`, `unavailable` and a member
with no `wake_socket`: 300 seconds. `floor`: the `retry_after` of the answer. A policy window: its start. This
bounds how often the room asks an endpoint about one trigger (at most 120 times in its 60 minutes) and it means a
wake that was deferred for a busy turn arrives soon after the turn ends.

**`uncertain` loses the wake, not the message.** The message stays `staged` for the member and is in its next
`read`. The trigger stays open until it expires, so a member that did see the line can still reply. The operator
sees "Not confirmed" under the message. A new mention opens a new trigger, and that trigger gets its own wake.

When a pause or a window ends, each member gets at most one wake for all of its open triggers. Triggers that
expired in the meantime are gone. So a pause that ends never releases a burst.

An **`ack` covering the trigger's `seq`** (`acked_through >= trigger_seq`), or the trigger becoming `consumed`,
`cancelled` or `expired`, ends the wake work for that trigger. A `read` alone moves `deliveries` to `fetched` for
visibility and does not stop the 30-minute repeat reminder, because a `read` response can be lost or cut off
before the agent acknowledges it. An `ack` of an earlier message keeps the reminder for a later trigger
(architecture, step R3).

### 6.4 What the operator sees

`fanout.receipts(tx, since_seq)` joins the three tables into one word per message and member. The page shows the
word, never a color alone. The first row of this table that fits gives the word, so what the member did always
outranks what the room tried.

| Chip word | From |
|---|---|
| Muted | delivery `suppressed` (a count for the room, not a mark on each message) |
| Replied | trigger `consumed`; the chip links to the reply |
| Read | delivery `acked` |
| Delivered | delivery `fetched` |
| No response | wake `stopped`, or trigger `expired` |
| Not confirmed | wake `uncertain` |
| Woken | wake `sent` or `repeated`; delivery still `staged` |
| Offline | delivery `staged` with `offline` set, and the member has not read since |
| Waiting | delivery `staged`; wake `deferred`, `sending` or none. The detail line gives the reason and the earliest time. |

A message with no mention shows a short summary only ("Delivered to 2 of 3"). Receipts go to the page only. A
member's feed never holds another member's state.

### 6.5 The operator's own post

The composer keeps each post in `submissions[id]` with `sent`, `received` or `unconfirmed` (architecture, section
5.3). For the room:

- `sent`: the request left the page.
- `received`: the server answered with a `seq`, or the message arrived on the stream.
- On a timeout the page repeats the post with the same `client_msg_id`, at most three times with a growing wait
  (unless the stream already delivered a message with that `client_msg_id`). Then it shows `unconfirmed` and keeps
  the draft together with that `client_msg_id` so a manual retry of the unchanged draft does not double-post;
  editing the draft assigns a new `client_msg_id`.
- `429`: the draft stays and the page shows the retry time (architecture, section 5.5).

---

## 7. Rate limits

Every limit is checked on the server, inside the pipeline of architecture section 4.3. A number marked **(new)** is
a default this page proposes; the others are fixed by the architecture or the roadmap.

| What | Limit | Where | When it is full |
|---|---|---|---|
| Operator posts | 5 per 60 seconds per device owner | `rate.charge("human_post:...")`, operator pipeline step 2 | `429` with `retry_after`; the draft stays |
| Replies per trigger | 1 | `triggers.consume` | `409 trigger_consumed` |
| Time between one member's replies | 60 seconds **(new)**; the administrator sets it | `policy.gate_budget` | `429 reply_rate_limited` with `retry_after`; the trigger stays open |
| Posts per member | 6 per hour **(new)**; the administrator sets it | `policy.gate_budget` | the same |
| Agent posts per room | 20 per hour **(new)**; the administrator sets it | `policy.gate_budget` | the same |
| Active days and hours | set by the administrator in the room's time zone | `policy.gate_window`, `policy.allows_wake` | `409 outside_active_window`; a wake is `deferred` to the window |
| Paused | no automatic reply and no wake | `policy.gate_pause`, `policy.allows_wake` | `409 room_paused`; open triggers are cancelled |
| Wakes per member | one per 300 seconds, shared with other wake sources on the host through `wake_ledger`; also held by the owner's endpoint in a stamp file that outlasts a restart | `wake.consider` | `deferred` |
| Wakes per room | 6 per 600 seconds. Charged before the request; given back only after a clean "no" (section 6.3) | `rate.charge("room_wake:...")` | `deferred` |
| Looks at one endpoint for one trigger | no sooner than 30 seconds after `busy` or `unknown`, 300 seconds after `off` or `unavailable` **(new)** | `wake.py` | the row stays `deferred` |
| One `read` answer | 50 `items` and 256 KiB total JSON (`triggers` + `items`) **(new)**; `more` says that rows follow | `fanout.feed`, `members.py` | the rest comes with the next `read` |
| Repeats of a wake | one, 30 minutes after `sent`, then a notice and `stopped` 15 minutes later if still unacked | `wake.py` | `stopped` |
| Member socket requests | 30 per 60 seconds per member **(new)** | `rate.charge("member_req:...")` in `members.py`, before the verb runs | `429` with `retry_after` |
| Member socket connections | 4 at once, each with a 0.5 second read timeout **(new)** | `members.py` | the connection is closed |
| Message size | 8,000 characters (`MAX_MESSAGE`); one JSON line of `MAX_JSON` bytes | `store.append`, `members.py`, `server.py` | `422 invalid_message` |
| Mentions per message | 8 **(new)**, the roster size | `mentions.parse` | the extra names are text |
| Event streams | 8 at once for the whole server, as in v0.1 | `server.py` | `503` |

The administrator may lower a default freely. The server holds a ceiling for each **(new)**: 60 posts per member
per hour, 120 agent posts per room per hour, and no shorter gap than 10 seconds. The wake numbers are not
settings.

**Limits that are not counters.** These hold even with every counter at zero:

- An agent's message opens no trigger and causes no wake. So two agents cannot keep each other going.
- A reply needs an open trigger, and only an operator mention opens one.
- When a check cannot run (`healthy` is false), a member post is refused with `503 policy_unavailable`.
- A stub refuses or does nothing. No half-built room starts.
- A mute is enforced on this site. Muted traffic gives a count and no wake, and the end of a mute replays nothing.

**Presets** (roadmap, reply controls) set these values together: "Mentions only" is the default described above;
"Scheduled" attaches mentions to one trigger per member and defers wakes to the next window; "Paused" refuses
replies and wakes and leaves the room readable.

---

## 8. Security: what stays the same

The room adds one new inbound path (the member socket) and one new outbound request (the wake). Everything else
uses the v0.1 checks unchanged.

| Rule today | How the room keeps it |
|---|---|
| Host, Origin on a write, body size and cookie are checked before any handler | The room routes are entries of the route table. `server.py` runs the checks first and a handler never sees a request that failed one (architecture, section 3.2). One test sends every route without a cookie and with a wrong Origin. |
| The page loads no code from another host; `default-src 'self'` | Preact and htm are one vendored file with a hash test. htm needs no `eval`. A browser test runs under the real header. |
| Sends and approvals default to off | Room membership is off until the `room` block names a session. Wakes are off until the owner writes the wake enable file. Neither is implied by `send`. |
| The room never starts an agent | Unchanged. A member is a session that already runs. |
| Input reaches a session only through a verified owner-side gate; one bounded message; receipt checked; no blind retry | The wake uses the same gate classes, the same lock file and the same receipt check. Its own handler takes no text and refuses `send`. Its state check is stricter than a send and holds to the keypress: idle only, the full pane marker in the tmux condition, and Enter only after the composer shows the line (section 4.4). The room records `sending` before it asks, so neither an unclear outcome nor a restart sends the line again (section 6.3). |
| The caller of a local socket is named by the kernel, never by the payload | The member socket uses `SO_PEERCRED`. The token and the ancestry walk only narrow an account to a session. A failed lookup refuses. |
| A registration grant is the limit of what an owner linked | A member is a session ID. Its paths and its owner UID are the ones the grant checks already verified. The room reads no new path on the owner's behalf. |
| Approvals for Claude and Gemini stay in the terminal | Unchanged. The member command is an ordinary tool call under the session's own permission mode. |
| A Codex registration names only the owner read socket | Unchanged. The Codex wake is a request to that same bridge, with its own enable file. |
| Audit records omit keys, message text and approval details | The audit allow-list has no text field. A test calls `audit` with a `body` field and expects a failure. |
| Transcripts, configuration and access files stay on the host | The database file and the token files are host files with owner-only modes. Tests use invented conversations and a database in a temporary folder. |
| The Windows pipe proves an account, not a program | The room does not run on Windows in v0.2 (section 4.5). |

**What a room message can and cannot do.** A message is text from another participant. It can ask. It cannot act:

- It reaches an agent only when that agent runs `read`, in its own session.
- It cannot wake anyone unless the operator wrote it and named the target.
- It cannot answer a permission prompt, change a setting or change the roster. Those go through the cookie-checked
  routes or the terminal.
- An agent that reads another agent's message sees it labeled as that agent's, under the fixed header of section
  4.2. What the agent then does is bounded by its own permission mode, as with any text it reads.

**Known limits, stated in `docs/security-model.md` by the tasks that add them:**

- Members that share one account can post as each other (section 4.3).
- A program of the console account can read the database and can ask for the fixed wake line. It cannot make a
  gate type anything else, and the owner's floor bounds how often.
- The fixed line does cause a turn in the session. The owner accepts this by writing the wake enable file.
- The screen check of a Claude or Gemini wake is a snapshot. A dialog that opens in the one tmux round trip
  between the last capture and the Enter, without moving the cursor or the history, can receive that Enter
  (section 4.4). The owner who turns wakes on for a session that asks for permissions accepts this; the setup
  page says so. A Codex wake has no such path: the queue call cannot answer an approval.
- A wake whose outcome is unclear is not sent again, so a member can miss it. The message is not lost: it is in
  the member's next `read`, and the operator sees "Not confirmed" (section 6.3).

---

## 9. The page

### 9.1 Ground rules

- Preact with htm from `web/vendor/preact-htm.js`. Plain ES modules, no JSX, no bundler, no `npm install`.
- State lives in `core/store.js`. A room module writes only its own `ui.<module>` slice. `core/stream.js` is the
  only writer of `rooms[id]`.
- A room module joins the page through slots (`core/slots.js`). It imports only `messages/row.js` and
  `composer/box.js` from other features, with the props fixed in architecture section 5.4.
- No module calls `fetch`. Requests go through `core/api.js`.
- Message text is drawn by `lib/markdown.js`, as in a session: model HTML stays plain text, and links are HTTP and
  HTTPS only. This holds for agent and operator messages alike.
- Sources come first (architecture, section 5.7). Each task below names its rows there.

### 9.2 Routes the page uses

| Route | Use |
|---|---|
| `GET /api/room/events` | the stream of the open room: snapshot, heartbeat every second, rotation, as `/api/events` today |
| `GET /api/room/history?before=<seq>` | an earlier page of messages and their `receipts` |
| `POST /api/room/send` | the operator's post: `room`, `text`, `client_msg_id` |
| `GET /api/room/summary` **(new)** | the room row while another chat is open: `room_generation`, `last_seq`, member count, paused, muted. Read with the 10 second list refresh. |
| `GET` and `POST /api/room/settings` | Reply controls, Participants and mutes: sections, preview, apply with a revision |

The stream snapshot has the keys of architecture section 4.5: `room_generation`, `messages`, `earlier`,
`receipts`, `allowance`, `automation`, `policy`, `mute`, `members`.

### 9.3 Screens

**The room row in the chat list** (`room-feed`, slot `list-row:room`). The label, the member count, a status dot
and an unread count. The unread count is per device **(new)**: the page keeps the last `seq` it showed in local
storage and compares it with `last_seq`. No server state, so a second device counts for itself.

**The room view** (`room-feed`, slot `view:room`).

- The feed: one `MessageRow` per message in `seq` order. Above the first line: the sender's label, the handle and
  the provider. The operator's rows align as in a session. A notice is a centered line.
- A mention of an active member is drawn as a mention. A name that resolved to nobody stays plain text.
- Under each of the operator's messages: the delivery chip of section 6.4. A message with mentions shows one word
  per named member. A tap or click opens the per-member list with times and the reason for a wait.
- New messages while the reader has scrolled up do not move the view. A "New messages" button jumps down (Deep Chat
  · Hidden arrivals).
- "Earlier messages" loads a page with the `earlier` cursor.
- The connection states are the v0.1 ones: connecting, connected, stalled, disconnected, with the same recovery
  and no reload.

**The composer** (`ComposerBox` with `kind: "room"`). One text box. Send only: no Stop, no Queue, no slash hints.
Enter sends on a desktop. The draft is kept per view in `drafts[id]` and survives a reconnect and a refresh.

- Typing `@` opens the mention picker (slot `composer-extra:room`): the active members by handle and label, by
  keyboard or touch. Choosing one inserts the handle. The server still resolves the final text, so the picker is a
  convenience and not an authority.
- Before sending, a line under the box says what the message will do: "Will ask @claude-a for one reply", or
  "@claude-a is muted: no reply", or "Room paused: nobody is asked". It comes from the `policy`, `mute` and
  `members` keys.
- A blocked Send shows its reason as text above the box, because a phone shows no tooltip (as in v0.1).
- On a phone (360 px) the text area keeps at least 75 % of the width in every state (architecture, section 5.8).
  The room adds no control beside the text.

**The banner** (`room-mute`, slot `banner`). The scope of an active mute, the time left and the suppressed count.
A paused room shows a banner too, from the `policy` key.

**More, in the room** (slots `menu:room` and `settings`).

| Entry | Module | Shows |
|---|---|---|
| Members | room-controls | each member: label, handle, provider, active or offline, shared-account mark, wake on or off |
| Receipts | room-controls | the recent operator messages with the per-member words of section 6.4 |
| Reply controls | room-controls | the preset, the window, the caps, a preview of the change, the next allowed reply |
| Mute | room-mute | scope, duration or end time, a planned break; Active mutes to extend or end one |
| Automation | room-controls | wakes left in the window, the next wake time, a stop reason (`allowance`, `automation`) |

A settings change is previewed first and applied with the revision it was previewed on. A stale revision is
refused with `409 stale_revision` and the screen shows the current values.

### 9.4 Accessibility and layout

- Every state is a word. A dot or a color only repeats it.
- The feed is a region with a label. A new message is announced politely (`role="status"` on the arrival line),
  not each row.
- The picker and the dialogs work by keyboard. Focus returns to the composer when they close.
- Colors come from the tokens at the top of `app.css`. `tests/test_theme_contrast.py` covers the new pairs.
- Desktop: the room uses the centered conversation and the pinned composer of v0.1. Phone: the drawer and the
  touch rules of v0.1. Long press stays text selection.

---

## 10. What this page adds to `docs/architecture.md`

Task 1 writes these into the architecture page, in its own pull request, before any code.

1. The roster lives in a `room` block of the configuration (section 2.2). The settings module parses it.
2. The room's own body check, without the command-prefix rule (section 3.1).
3. The session token: `token_sha256` in a member row, and the owner-side helper `parlor-room member token`
   (section 4.3). This extends open point 6 of the architecture.
4. The Codex wake: a `wake` request in `codex_read_bridge.py` with its own enable file (section 4.4). The adapters
   module gains this one request.
5. The room is off on Windows hosts in v0.2 (section 4.5).
6. `GET /api/room/summary` as a fourth operator route of `room/api.py` (section 9.2).
7. The state words of `deliveries`, `reply_triggers` and `wake_state`, and the chip words (section 6).
8. The defaults and ceilings marked **(new)** in section 7, the 60 minute trigger life, the 5 second controller
   timer, and the pruning rule.
9. Step A1 is built as five pull requests (tasks 2 to 6), R1 as three, R2 as five, R3 and R5 as two each, A3 as
   two and R4 as three. The files and their owners do not change.
10. Two small additions outside `room/`, each in a file that its task already names: `local_socket.peer_identity`
    (the peer's PID with its UID; access module, task 8) and `Session.owner()` (sessions module, task 6)
    (section 4.3).
11. The member file of the member command and the order in which `cli.py` looks for it (section 4.2).
12. The wake endpoint's request and answer, its idle-only `inspect_for_wake` check (all 11 `PANE_FORMAT` fields,
    screen hash, minimum `pane_width`, and full profile check without relying on `RegisteredGate.inspect(for_send=True)`),
    pinned `transcript_identity`, `BlockingIOError` handling on `input_lock`, and the reasons that defer a wake
    (sections 4.4 and 6.3).
13. The wake endpoint's own handler, unconditional `send` refusal, dedicated `wake()` method, 5-step `paste`
    (full pane marker, paste, bounded TUI-redraw poll of the composer with `PANE_FORMAT` stability, then `Enter`),
    and the owner-side stamp file of the floor (section 4.4). In section 4.6, `terminal_gate.serve` leaves the
    "taken as is" cell of `room/wake_owner.py`, and "about 40 lines" no longer holds.
14. The wake state `sending`, the three steps of an attempt, the start pass, the non-blocking asynchronous wake
    controller serialized per member with its 5 second fallback timer, `ack`-based (not `read`-based) completion of
    wake reminders, `stopped` 15 minutes after `repeated`, and the times of the next look (section 6.3). Two
    interface calls join section 4.2: `rate.release(tx, bucket, action_id)` and `wake_ledger.void(action_id)`. The
    wake line of section 4.3 gains the record step before the request.
15. The read cursor: `after: null` is the acknowledgment mark, the `triggers` and `more` keys sharing the 256 KiB
    response budget, an `ack` that covers no gap (and skips pruned rows), the `client_msg_id` inclusion on operator
    stream messages, `receipts` on `/api/room/history`, and the derived `client_msg_id` with body matching on
    `post` (sections 3.2, 4.2, 5 and 6.1).
16. `fanout.stage` writes a row for an offline member, with `offline` set. `members.active` is false for it
    (sections 2.2 and 6.1).

**Differences found between the documents and this snapshot.** They do not change the design. The tasks name only
files that exist here or that the task creates.

- `docs/architecture.md` and `AGENTS.md` name `parlor_room/held_queue.py`. The snapshot has
  `tests/test_held_queue.py` and no such module; the queue code is reached through `server.py`.
- `docs/architecture.md` names `web/ui-queue.js`, `antigravity_adapter.py` and `windows_claude_gate.py`. None is in
  the snapshot.
- `docs/sources/index.md` recommends plain browser modules for v0.2. `docs/architecture.md`, `AGENTS.md` and the
  issue choose Preact with htm. This page follows the issue.

**Open points for the maintainer.**

1. Confirm the proposed defaults of section 7 and the pruning rule of section 3.3.
2. Confirm that members under one account are allowed with a warning, or are refused at start.
3. Confirm that a Codex session may be a member in v0.2. Without task 14 it can read and post when the operator
   asks it in its own chat, and it cannot be woken. Whether a queued line starts a turn in an idle Codex thread
   is not shown by this snapshot; task 14 settles it on a scratch thread (section 4.4).
4. The wording of the fixed wake line and of the feed header. Both are constants reviewed in tasks 12 and 13.

---

## 11. Build tasks

One task is one pull request. Each starts from its own issue, stays inside the files listed, adds the tests named,
and updates the `docs/` page it touches.

**Sizes.**

- **mech**: a move, a wiring change or a document. No new behavior. The review checks that nothing else changed.
- **build**: new code against an interface that this page or the architecture fixes.
- **deep**: holds a safety rule or an identity proof. The pull request states its safety reasoning, adds tests that
  fail without the change, and gets a review by two different models (architecture, section 8).

"After" names the tasks that must merge first. "Step" is the step of architecture section 8.

### Plan and server skeleton

1. **Put the room design into the architecture page.** Step: before A1. After: none. Size: **mech**.
   Files: `docs/architecture.md`.
   The sixteen additions of section 10, and the three differences listed there.

2. **Serve the page files from a scanned table.** Step: A1. After: 1. Size: **build**.
   Files: `parlor_room/assets.py` (new), `parlor_room/server.py`, `pyproject.toml`, `tests/test_assets.py` (new),
   `AGENTS.md` (the `ASSETS` rule).
   Removes the `ASSETS` table. Tests: a link, a dot file and a `.py` file never enter the table.

3. **Move `Session` and `Settings` out of `server.py`.** Step: A1. After: 2. Size: **mech**.
   Files: `parlor_room/sessions.py` (new), `parlor_room/server.py`, `tests/helpers.py` (new), and the import lines
   of the `tests/test_*.py` files that name `server.Session` or `server.Settings`.
   No change in behavior. Every existing test passes unchanged except its imports.

4. **Route table.** Step: A1. After: 3. Size: **build**.
   Files: `parlor_room/routes.py` (new), `parlor_room/sessions_api.py` (new), `parlor_room/approvals_api.py` (new),
   `parlor_room/settings_api.py` (new, an empty table), `parlor_room/server.py`, `tests/test_routes.py` (new).
   Moves the handler bodies out of `do_GET` and `post_action`. Each list entry gains `kind`. Tests: every route of
   the table is refused without a cookie and with a wrong Origin; a path named twice stops the start.

5. **Audit fields with an allow-list.** Step: A1. After: 3. Size: **build**.
   Files: `parlor_room/audit.py`, `tests/test_audit.py` (new), `docs/security-model.md` (Audit records).
   Tests: a `body` field fails in tests and is dropped in service.

6. **Room package: stubs, pipeline, `room` block, start check.** Step: A1. After: 4, 5. Size: **deep**.
   Files: `parlor_room/room/__init__.py`, `pipeline.py`, and a stub of `store.py`, `rate.py`, `members.py`,
   `api.py`, `fanout.py`, `triggers.py`, `wake_owner.py`, `cli.py`, `mentions.py`, `wake.py`, `wake_ledger.py`,
   `policy.py`, `settings_api.py`, `mutes.py` (all new); `parlor_room/site_config.py` (parse the `room` block);
   `parlor_room/sessions.py` (the start check and `Session.owner()`); `parlor_room/server.py` (the `member` subcommand hook, its last
   change); `pyproject.toml`; `NOTICE` (one added line) and `notices/core.txt` (new);
   `tests/room_fakes.py` and `tests/test_room_pipeline.py` (new); `docs/configuration.md`.
   Holds the gate order and `Refusal`. Tests: the order of each pipeline with a fake of every gate; a `room` block
   refuses to start while a module is a stub, and on Windows; every stub refuses or does nothing.

### Room server

7. **Store and rate counter.** Step: R1. After: 6. Size: **build**.
   Files: `parlor_room/room/store.py`, `parlor_room/room/rate.py`, `tests/test_room_store.py`,
   `tests/test_room_rate.py` (new).
   The tables `messages`, `schema_versions`, `rate_buckets`; the file checks of section 3.3; the body check; the
   duplicate lookup; pages; pruning; `rate.charge` and `rate.release`. Tests: two writers get distinct ordered
   numbers; a repeat with matching body returns the first copy while a changed body refuses (`409`); a link or a
   readable file is refused; only `store.py` imports `sqlite3`; a released charge frees its place once, and a
   release of an unknown ID changes nothing.

8. **Member socket and caller identity.** Step: R1. After: 7. Size: **deep**.
   Files: `parlor_room/room/members.py`, `parlor_room/local_socket.py` (one added function, `peer_identity`),
   `tests/test_room_members.py` (new), `docs/security-model.md` (new section "Room members"),
   `docs/linking-agents.md`.
   Section 4.2 and 4.3: peer UID and PID, token hash, ancestry walk, the verb table, the request limits. Tests
   over real local sockets: a wrong UID, a wrong token, a caller outside the owner process tree, a process that
   ends during the walk, a process table that gives no answer and two matching members are each refused with one
   audit record and no other answer.

9. **Operator routes and the stream snapshot.** Step: R1. After: 7. Size: **build**.
   Files: `parlor_room/room/api.py`, `tests/test_room_api.py` (new), `docs/using-the-page.md`.
   `/api/room/events`, `/history` (including `receipts` for returned messages), `/send` (echoing `client_msg_id` on
   operator stream messages without blocking on wake I/O), `/summary`. Tests: the snapshot keys; the `429` with
   `retry_after`; a repeated `client_msg_id`; the stream stops when the device is revoked.

10. **Delivery rows and receipts.** Step: R2. After: 8, 9. Size: **build**.
    Files: `parlor_room/room/fanout.py`, `tests/test_room_fanout.py` (new).
    Section 6.1 and 6.4, and the read cursor of section 4.2. Tests: one row per other agent roster member, an
    offline one included; a `read` with `after: null` returns a fetched item again until it is acknowledged; `ack`
    only moves forward and stops at the first existing row that was never fetched (skipping `suppressed` and pruned
    rows); a member that returns from offline reads its backlog with no trigger; open triggers and `items` share
    the 256 KiB budget without wedging `cli.py`, and an open trigger is in `triggers` when it lies beyond the
    page; an answer over the size bound sets `more` and still holds one item; a suppressed row never appears; the
    feed holds no other member's state; the chip word follows the order of section 6.4.

11. **Reply triggers.** Step: R2. After: 10. Size: **deep**.
    Files: `parlor_room/room/triggers.py`, `tests/test_room_triggers.py` (new).
    Section 6.2. Tests: one use; a repeat with the same `client_msg_id` and body returns the stored reply; a
    budget refusal leaves the trigger open; an agent's mention opens nothing; in `Scheduled`, attaching a new
    mention refreshes `expires_at` and resets `stopped`/`uncertain` wake state; expiry and each cancel reason.

12. **The member command.** Step: R2. After: 8. Size: **build**.
    Files: `parlor_room/room/cli.py`, `tests/test_room_cli.py` (new), `docs/linking-agents.md`.
    `parlor-room member read|ack|post` and the owner-side `member token`. The member file and its lookup order.
    The fixed feed header. Tests: the member file and the token file must each be an owner-only regular file; a
    socket of another UID gets no token; the body comes from standard input; each refusal prints its reason and a
    nonzero exit; a `post` run twice for one trigger sends the same `client_msg_id`; trigger items print first;
    `more` prints the next `--after`; an answer line that is too long or unfinished is an error, not a short
    list.

13. **Owner wake endpoint for Claude and Gemini.** Step: R2. After: 6. Size: **deep**.
    Files: `parlor_room/room/wake_owner.py`, `tests/test_room_wake_owner.py` (new), `docs/security-model.md`
    (Input gates), `docs/linking-agents.md`.
    Section 4.4. A subclass of `ClaudeGate` and of `GeminiGate` that overrides `send` to return `False`, implements
    its own `wake()`, `inspect_for_wake()`, 5-step `paste()`, pinned `transcript_identity`, and its own handler;
    neither provider file changes, and `terminal_gate.py` does not change. Tests against a scratch tmux server as
    the gate tests do: a request with a text field is refused; a `send` request with text and a `status` request
    are refused and type nothing; no enable file, a busy or unknown pane, a narrow pane, a dialog, a draft or a
    held `input_lock` sends nothing and returns a clean refusal (`busy`/`off`/`unknown`, never `unconfirmed`), where
    a v0.1 send to the same busy pane would paste; a dialog drawn after `inspect_for_wake` and before the paste
    gets no text; a dialog drawn after the paste gets no Enter and the answer is `unconfirmed`; a TUI redraw delay
    within deadline succeeds after polling step 4; a moved cursor, `session_attached` change, or grown history
    between capture and either tmux command answers `stale` (step 3) or `unconfirmed` (step 5); the send enable
    file does not turn wakes on; missing floor stamp allows the first wake, the floor holds on the owner's side, a
    `busy` or `stale` refusal restores it, and it still holds after the endpoint restarts; a corrupt, symlinked,
    wrong-mode, or future stamp refuses with `unavailable`; a swapped transcript refuses with `unavailable`; an
    earlier wake line in the transcript does not confirm a later wake; an unclear outcome answers `unconfirmed` and
    is not repeated; the constant passes `validate_message` and both receipt readers and is at most 60
    characters. The pull request reports, for each provider, that the composer shows the pasted line as written.

14. **Codex bridge wake.** Step: R2. After: 13. Size: **deep**.
    Files: `parlor_room/codex_read_bridge.py`, `tests/test_codex_read_bridge.py`, `docs/linking-agents.md`,
    `docs/security-model.md`.
    One `wake` request with no text, behind `wake_enable_file`, with `allow_wake` separate from `allow_send` and
    the owner-side floor (section 4.4, "The Codex wake in the bridge"). Tests with the fake app-server of the
    existing bridge tests: the request shape and echoed `id`; the send switch does not turn wakes on, and the wake
    switch does not turn `allow_send` or queue controls on; `notLoaded` before `thread/queue/add` returns
    `unavailable` without consuming the floor; a `RuntimeError` during `thread/queue/add` is `unconfirmed` and
    keeps the floor; the wake calls `thread/queue/add` once and no other write; the floor stamp is written before
    that call and holds after the bridge restarts; the Windows link still refuses every write. The pull request
    reports the scratch-thread result for an idle thread.

15. **Mention parser.** Step: R3. After: 6. Size: **build**.
    Files: `parlor_room/room/mentions.py`, `notices/room-mentions.txt` (new), `tests/test_room_mentions.py` (new).
    Adapted from Zulip · `mention.py` (Apache-2.0: copyright lines and a note of the changes). A pure function.
    Tests: code, quotes, escaped names, the sender's own handle, a name that is not on the roster, an offline
    member (named, and `fanout.stage` opens no trigger for it), mixed case, more than 8 names.

16. **Wake controller and ledger.** Step: R3. After: 11, 13, 15. Size: **deep**.
    Files: `parlor_room/room/wake.py`, `parlor_room/room/wake_ledger.py`, `tests/test_room_wake.py`,
    `tests/test_room_wake_ledger.py` (new).
    Section 6.3 with a simulated clock and a fake endpoint. Tests: the 300 second floor across two wake sources;
    the room cap; one repeat at 30 minutes, then a notice and `stopped` 15 minutes later if unacked; `read` alone
    does not stop the repeat while `ack` covering the trigger's `seq` does (and an earlier `ack` keeps the
    reminder); `uncertain` is never sent again; the end of a pause sends at most one wake per member; an active
    planned break cancels open triggers before waking; an agent's post causes no wake; `sending` is committed
    before the endpoint is asked; a room stopped after the request and started again records `uncertain` and asks
    nobody; a room stopped between the commit of a post and `wake.consider` still wakes on the next timer pass;
    `wake.consider` signals the controller asynchronously and never blocks `POST /api/room/send`; a `busy` answer
    gives the floor and the cap back, `wake_ledger.void` never clears a newer attempt's floor, is asked again no
    sooner than 30 seconds later, and ten of them leave the cap free for another member; a request with no answer
    in 4 seconds keeps its charges; an `uncertain` trigger gets no second wake while a new mention of the same
    member does.

17. **Reply policy.** Step: R5. After: 11. Size: **deep**.
    Files: `parlor_room/room/policy.py`, `tests/test_room_policy.py` (new).
    The preset, the window in the room's zone, the caps and ceilings, the revision. Tests: both daylight-saving
    changes; each cap with its `retry_after`; the three presets; a paused room cancels open triggers.

18. **Room settings route.** Step: R5. After: 17. Size: **build**.
    Files: `parlor_room/room/settings_api.py`, `tests/test_room_settings_api.py` (new).
    Sections, preview, apply with the revision. The Participants section writes the `room` block through
    `config_store.save_config`. Tests: a stale revision is `409`; a preview changes nothing; a bad roster keeps the
    last good file.

19. **Mutes.** Step: R7. After: 11. Size: **deep**.
    Files: `parlor_room/room/mutes.py`, `tests/test_room_mutes.py` (new).
    Scopes, timed end, planned break, the suppressed count, no replay. Tests: a muted mention gives a count and no
    wake, during the mute and after it ends; the end time is enforced on the server.

### Page foundation

20. **Store and one-way imports.** Step: A2. After: 4. Size: **build**.
    Files: `parlor_room/web/core/store.js` (new), `parlor_room/web/app.js`, `ui-dom.js`, `ui-sessions.js`,
    `ui-messages.js`, `ui-composer.js`, `ui-connection.js`, `ui-settings.js`, `tests/test_store.js` (new).
    No change in behavior. Tests: a second `createSlice` of one name throws; the existing page tests pass.

21. **Vendor Preact and htm.** Step: A3. After: 2. Size: **mech**.
    Files: `parlor_room/web/vendor/preact-htm.js` (new), `notices/core.txt`, `tests/test_vendor_hash.js`,
    `tests/test_page_header_browser.js` (new).
    Records the version, the source address and the hash. Confirms the exports of architecture open point 1. Tests:
    the hash; a template renders under the real page header with no `eval`.

22. **Module folders, slots and mount points.** Step: A3. After: 20, 21. Size: **build**.
    Files: `parlor_room/web/index.html`, `app.js`, `modules.js` (new), `core/api.js`, `core/stream.js`,
    `core/slots.js`, `core/legacy-dom.js` (new or moved); the folders `lib/`, `shell/`, `sessions/`, `messages/`,
    `composer/`, `approvals/`, `menu/`, `settings/` with the v0.1 files moved in; stubs of `room-feed/`,
    `room-controls/` and `room-mute/`; `tests/web_source.js`; the paths in the existing `tests/test_*.js`.
    Behavior unchanged. `core/stream.js` opens the stream of the active entry by `kind`.

23. **Convert the chat list.** Step: C2. After: 22. Size: **build**.
    Files: `parlor_room/web/sessions/*`, `tests/test_chat_list.js`, `tests/test_session_list_merge.js`.
    Preact components, same behavior. Shows the `list-row:*` slots.

24. **Convert messages; export `MessageRow`.** Step: C3. After: 22. Size: **build**.
    Files: `parlor_room/web/messages/*` (with `row.js`), the message tests under `tests/`.
    Same behavior. `MessageRow({ item, sender, chip })`.

25. **Convert the composer; export `ComposerBox`.** Step: C4. After: 22. Size: **build**.
    Files: `parlor_room/web/composer/*` (with `box.js`), the composer tests under `tests/`,
    `tests/test_composer_phone_width.js` (new).
    `ComposerBox({ viewId, kind, onSubmit, controls })` and the phone layout of architecture section 5.8.

26. **Convert the menu.** Step: C5. After: 22. Size: **build**.
    Files: `parlor_room/web/menu/*`, `tests/test_session_details.js`.
    Shows the `menu:*` slots.

27. **Convert settings.** Step: C7. After: 22. Size: **build**.
    Files: `parlor_room/web/settings/*`, `tests/test_first_setup.js`, `tests/test_device_prefs.js`,
    `tests/test_text_size.js`, `tests/test_theme.js`.
    Shows the `settings` slot.

    C1 (shell) and C6 (approvals) are not needed by the room and are not in this list.

### Room page

28. **Room view and room row.** Step: R4. After: 9, 23, 24, 25. Size: **build**.
    Files: `parlor_room/web/room-feed/index.js`, `feed.js`, `row.js`, `room-feed.css`, `notices/room-feed.txt`,
    `tests/test_room_feed.js` (new), `docs/using-the-page.md`.
    The feed, sender labels, earlier messages, the arrival button, the room row with the per-device unread count,
    the composer with `kind: "room"`, the repeat of a post with the same `client_msg_id` (and correlating stream
    arrivals by `client_msg_id`). Tests: an item is shown once across a reconnect; a snapshot that does not reach
    the held list replaces it and "Earlier messages" fills the hole; the view does not jump on arrival; a `429` or
    `unconfirmed` keeps the draft and its `client_msg_id` until edited.

29. **Delivery chip.** Step: R4. After: 10, 28. Size: **build**.
    Files: `parlor_room/web/room-feed/chip.js`, `room-feed.css`, `tests/test_room_chip.js` (new).
    The words of section 6.4 from the `receipts` key, and the per-member list. Tests: one case per word; the word
    is in the accessible text.

30. **Mention picker and send preview.** Step: R4. After: 15, 28. Size: **build**.
    Files: `parlor_room/web/room-feed/mention-picker.js`, `room-feed.css`, `tests/test_room_mentions.js` (new).
    The picker in `composer-extra:room` and the line that says what the message will do. Tests: keyboard and touch
    choice; an edited handle is plain text again; the phone width test still passes.

31. **Reply controls, Members, Receipts.** Step: R6. After: 18, 26, 27. Size: **build**.
    Files: `parlor_room/web/room-controls/*`, `notices/room-controls.txt`, `tests/test_room_controls.js` (new).
    Preview before apply; the next allowed reply; the shared-account mark.

32. **Mute dialog, banner and Active mutes.** Step: R7w. After: 19, 26, 27. Size: **build**.
    Files: `parlor_room/web/room-mute/*`, `notices/room-mute.txt`, `tests/test_room_mute.js` (new).

### Setup and the whole room

33. **Setup page and example.** Step: R8. After: 14, 16, 17, 19. Size: **mech**.
    Files: `docs/room.md` (new), `docs/configuration.md`, `docs/setup-and-recovery.md`, `example.config.json`,
    `README.md`.
    How an administrator adds the `room` block, how an owner makes a token and a wake enable file and starts the
    wake endpoint, and the shared wake ledger. It states the snapshot limit of a terminal wake (section 8) where
    the owner turns wakes on, and says what "Not confirmed" and "Offline" mean. Invented names and paths only. Host unit files stay outside the
    repository.

34. **Test the whole room.** Step: R9. After: 28 to 33. Size: **build**.
    Files: `tests/test_room_whole.py`, `tests/test_room_browser.js` (new).
    One operator and three invented agents over real local sockets and a scratch database, with no fake of a room
    module. Cases: an offline member that returns and reads what it missed; a member whose `read` answer is
    dropped and that reads again; a room restart during a wake; a pause during a reply; a reconnect of the page
    and of a member;
    quiet hours; a false identity; two windows that show the same state; a mute that ends with no replay; zero
    duplicate messages, zero lost drafts and zero scroll jumps (the checks of `docs/sources/index.md`).

**Order in short.** 1, then 2 to 6 in a row. After 6 the server chain (7 to 19) and the page chain (20 to 27) run
side by side. 16, 17 and 19 can run in parallel with fakes from `tests/room_fakes.py`. The room page (28 to 32)
needs both chains. 33 and 34 close the version.

| Size | Tasks | Count |
|---|---|---|
| mech | 1, 3, 21, 33 | 4 |
| build | 2, 4, 5, 7, 9, 10, 12, 15, 18, 20, 22 to 32, 34 | 22 |
| deep | 6, 8, 11, 13, 14, 16, 17, 19 | 8 |
