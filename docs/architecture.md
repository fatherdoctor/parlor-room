# Parlor Room architecture

This page began as the design of version 0.2 (the shared room), and its source tables and build order (sections 4.6,
5.7 and 8) are the plan of that time. It says which modules the product has, how they meet, and
which files each module owns. The [roadmap](../ROADMAP.md) says what each version delivers; this page says where the
work goes. A change that needs a module, an interface or a file owner that is not here changes this page first, in
its own pull request (see [CONTRIBUTING.md](../CONTRIBUTING.md#work-from-the-plan)).

All paths are relative to the repository root.

**What this design keeps.** Every safety rule of the room stays as the room's rules state it: one automatic reply
per trigger, fail closed when a check cannot run, and no message to a person. One rule changed on 2026-12-21
(section 10.3): an agent's message asks another agent only as a handoff, when the room's setting is on (it is off
by default), at most five times for each operator message. This design only says which module holds each rule and
which files each module owns.

**User interface choice.** The browser code is Preact with htm, with no build step.

**Reuse first.** Each module lists the open-source code it starts from ([docs/sources](sources/index.md)). New code is
written only where no source fits, and the tables say why (sections 4.6 and 5.7).

---

## 1. The decisions

1. **One module, one folder or file set.** A change works in one module. It edits that module's files and its own
   test files, and nothing else.
2. **No shared lists.** In v0.1, a new feature edits the same five places: the `ASSETS` table and the route `if`
   chains in `server.py`, the markup and the stylesheet links in `web/index.html`, the element list in
   `web/ui-dom.js`, and `tests/test_parlor_room.py`. Three foundation steps remove these (section 2). After them, a
   module joins the product through its own files only.
3. **Modules meet at fixed interfaces.** On the server: a route table, a room pipeline with a fixed gate order, and
   one audit call. In the browser: one store, one stream reader, and named slots. A module never imports another
   feature module, except the two shared components of section 5.4.
4. **Stubs first.** The foundation steps create every v0.2 module file with its interface and a stub body. A later
   change fills one stub. A stub does nothing or refuses. It never allows an automatic action (section 4.4).
5. **Preact with htm, one vendored file, no build step.** New v0.2 screens are Preact components. An existing v0.1
   module is converted only when a v0.2 feature needs to change it (section 5.6).
6. **The server work does not wait for the browser work.** The room's server chain (store, delivery, wake, limits,
   mutes) starts after one small server step and runs in parallel with the browser foundation.

---

## 2. What collides today, and what removes it

| Shared place in v0.1 | Who edits it | Replaced by | Step |
|---|---|---|---|
| `ASSETS` table in `server.py` (one line per page file) | every change that adds a web file | `assets.py`: a table built once at start from a scan of the packaged `web/` folder | A1 |
| `do_GET` and `do_POST` chains and `POST_ACTIONS` in `server.py` | every change that adds a route | `routes.py`: each API module exports `ROUTES`; this design fixes the module list | A1 |
| `Session` and `Settings` classes inside `server.py` | every send-path and settings change | `sessions.py` (moved, no change) | A1 |
| `audit(action, result)` call sites in `server.py` | the action history and every room module | `audit(action, result, **fields)` with an allow-list of field names in `audit.py` | A1 |
| `tests/test_parlor_room.py` (four test classes) | every server change | one test file per module; this file takes no new test | A1 |
| circular imports among `web/ui-*.js` and the shared `states` map | every user interface change | `core/store.js` and one-way imports | A2 |
| markup in `web/index.html` and the element list in `web/ui-dom.js` | every user interface change | each module holds its own markup; `index.html` holds mount points only | A3 |
| stylesheet links in `web/index.html` | every change that adds a stylesheet | one stylesheet per module, created and linked by A3 | A3 |

`tests/web_source.js` already reads the page files from one place. A1 and A3 keep that helper true for the scanned
table and the new folders.

---

## 3. Server modules

### 3.1 Map and file ownership

| Module | Files (under `parlor_room/`) | What it owns |
|---|---|---|
| **http** | `server.py`, `routes.py` (new), `assets.py` (new) | the HTTP server, headers, the Host, Origin and cookie checks, the static files, the dispatch to a route, the audit line of each write; frozen after A1, with one later change for binary bodies (section 10.3, point 5) |
| **sessions** | `sessions.py` (new: `Session` and `Settings`, moved from `server.py`), `sessions_api.py` (new), `snapshot.py` | the one-to-one session model, `/api/sessions`, `/api/events`, `/api/history`, `/api/send`, `/api/control`, `/api/session-setting` (an idle Codex session's model) |
| **adapters** | `claude_terminal.py`, `codex_adapter.py`, `codex_read_bridge.py`, `gemini_terminal.py`, `antigravity_adapter.py` (not built), `windows_claude_gate.py` (not built), `windows_claude_observer.py`, `windows_codex.py`, `terminal_gate.py`, `terminal_owner.py`, `terminal_readiness.py`, `transcript.py` | one provider's input and transcript |
| **approvals** | `approvals_api.py` (new), `permission_relay.py`, `messages.py` | `/api/decision`, the route of a permission request to its session, text checks |
| **access** | `access.py`, `access_api.py`, `access_history.py`, `devices_api.py`, `audit.py`, `local_socket.py`, `windows_pipe.py` (new) | accounts, devices, the cookie, the action log, local peer identity verification |
| **passkeys** | `passkey.py`, `passkey_api.py`, `passkey_verify.py`, `passkeys_command.py`, `challenges.py`, `touch.py`, `enroll_limit.py` | [sign-in with passkeys](sign-in.md) and the touch for one act |
| **settings** | `site_config.py`, `config_store.py`, `first_setup.py`, `registry.py`, `settings_api.py` (new), `trophies_api.py` | site and session settings, preview, revision check, rollback |
| **search** | `search/` (new), `transcript_file.py` | `/api/search`: it reads what the page shows, stores nothing |
| **room** | `room/` (new package, section 4) | the shared room |
| **exchange** | `exchange/` (new package, v0.5, section 11) | the exchange room: one room shared by two sites |

**Sessions: the optional fields of an event for file changes and turns (`snapshot.py`, `Event`).** A field that does
not apply is absent.

| Field | Value | When |
|---|---|---|
| `changes` | a list of `{path, added, removed}` | A file change of Claude or Codex finished, and the lines of all its files are known: 1 to 20 files, a path of one printable line of at most 512 characters, whole numbers from 0 to 100,000. A token shape in a path is masked, as in the text of the step. |
| `diff_unavailable` | `true` | The file change succeeded, but its count cannot be read or passes a limit. There is no `changes` then: a part is never shown as the whole. |
| `turn_boundary` | `true` | Claude only: a row of a prompt that starts a turn. The text and the picture notice of one prompt both have it. |
| `mid_turn` | `true` | Claude only: a row of a prompt that a running turn took in, with its picture notice. |

- A failed, declined or unfinished step and a step that changes no file have neither diff field. Gemini has none of
  the four fields, because its record has no counts.
- Claude: the counts come from `toolUseResult` of a record with exactly one tool result. An empty patch counts only for
  a created file. On an overwrite Claude Code also leaves the patch empty when it made no diff, so that is
  `diff_unavailable`.
- Codex counts lines starting with `+` or `-` after the first line starting with `@@`, regardless of the change kind.
  With no hunk marker, it counts every line of an added or deleted file as added or removed, respectively. When the
  history copy of an item lacks the fields that its live copy had, the event keeps those of the live copy.

### 3.2 Interface: the route table (`routes.py`)

Each API module exports one table:

```python
ROUTES = {
    ("GET", "/api/room/history"): Route(handler=history, action=None),
    ("POST", "/api/room/send"):   Route(handler=send, action="room_send"),
}
```

- `handler(request) -> Response`. `request` gives `settings`, `query`, `body` (parsed and size-checked JSON for a
  POST), and `device` (the enrolled device). `Response` gives `code`, `data`, and `audit` (a dict of allowed audit
  fields, a tuple of such dicts for one record each, or none). A stream route returns `Stream(generator)`.
- `server.py` runs its checks first, as in v0.1: Host, Origin on a write, body size, cookie. Only then does it call
  the handler. A handler cannot skip a check, because it never sees a request that failed one. Four routes need no
  cookie: `/api/enroll`, which stays in `server.py`, and `/api/passkey/options`, `/api/passkey/register` and
  `/api/passkey/sign-in`.
- `routes.py` builds the table from a fixed tuple of modules: `sessions_api`, `approvals_api`, `settings_api`,
  `usage_api`, `room.api`, `room.settings_api`, `room.api_images`, `room.rooms_api`, `onboard.allow_api`,
  `pictures_api`, `access_api`, `mail_api`, `passkey_api`, `search.api`, `devices_api`, `files_api`, `trophies_api`,
  and (v0.5, section 11) `exchange.api`, `exchange.api_members`, `exchange.api_settings`.
  A path that two modules name stops the start with an error. Every route has a minimum role (viewer, operator or
  owner) or is one of the four without a cookie.
- The module tuple changes only with a change to this page.
- **Binary bodies (2026-12-21).** `Route(handler, action, body="json", max_bytes=None, types=())`. With
  `body="bytes"`, `server.py` checks `Content-Length` and `Content-Type` against the route's own `max_bytes` and
  `types` before it reads, refuses `Transfer-Encoding`, reads under a 60 second deadline, and gives the handler
  `request.raw` and `request.content_type`. A handler may answer `Blob(code, data, content_type, headers)`;
  `server.py` sends it with `X-Content-Type-Options: nosniff`, `Content-Security-Policy: default-src 'none';
  sandbox` and `Cross-Origin-Resource-Policy: same-origin`. The checks of the paragraph above run first for
  every kind of body. The room's image upload and the uploads of a picture and a file in a chat use this.

### 3.3 Interface: static files (`assets.py`)

- At start, `assets.py` lists the packaged `web/` folder (two levels deep) and builds `{route: (file, content type)}`
  for the extensions `.html`, `.js`, `.css`, `.webmanifest` and `.png`. `/` maps to `index.html`.
- A request path is only a key of that table. No request text is joined to a file path. A link, a dot file or a name
  outside `[A-Za-z0-9._-]` is left out of the table.
- `pyproject.toml` gains the `parlor_room.room` package and the `web/*/*` patterns.

### 3.4 Interface: the action log (`audit.py`)

`audit(action, result, **fields)`. `audit.py` holds the allow-list of field names: `session_id`, `room_id`,
`member_id`, `correlation_id`, `code`, `duration_ms`, `count`, `actor_id`, `subject_id`, `device_id`, `pair_id`,
`old_role`, `new_role`, `passkey`, `host_id`. A field outside the list raises in tests and is
dropped in service. No field carries message text, a cookie, a key or a link. The access module owns the list and
the format. Every other module only calls `audit`.

### 3.5 Windows host support, Antigravity adapter, and Windows Claude Code CLI gate (v0.1 extension)

Windows hosts lack POSIX `AF_UNIX` `SO_PEERCRED`, `fcntl.flock`, `O_NOFOLLOW`, `os.geteuid()`, `/proc`, and `tmux`.
Adding Windows support keeps the Linux code paths unchanged and stays strictly on the Python standard library.

**Not all of this section is built.** `antigravity_adapter.py` and `windows_claude_gate.py` are not in the code, so
there is no send to Antigravity through that adapter and no send to Claude Code on a Windows host.
`windows_claude_observer.py` and `windows_codex.py` are in the code. What follows about the two missing gates is their
design.

**Module boundaries and file ownership:**

- **Windows local transport and platform primitives (`windows_pipe.py`, alongside `local_socket.py`):**
  - Owns the Windows owner-authenticated local transport (`\\.\pipe\...`) created with `FILE_FLAG_FIRST_PIPE_INSTANCE`
    and an owner-only DACL security descriptor, plus Windows advisory file locking (`msvcrt.locking` / Win32
    `LockFileEx`), reparse-point checks (`FILE_ATTRIBUTE_REPARSE_POINT` / `lstat`), and Windows process identity
    (`PID`, creation time via `GetProcessTimes`, and user SID via `OpenProcessToken`).
  - Exports a platform-neutral peer-identity interface (`peer_identity` / Windows user SID matching alongside
    `local_socket.peer_uid`) so `access.py`, `config_store.py`, `registry.py`, `server.py`, and Windows gates run on
    Windows without weakening POSIX checks on Linux.
- **Antigravity transcript reader (`transcript.py`) and input gate (`antigravity_adapter.py`):**
  - `transcript.py` owns bounded read-only tail/history parsing for Antigravity conversation JSONL logs (extending
    `TRANSCRIPT_FORMATS` with safe reparse-point checks and history extraction without pulling adapter send logic into
    read-only paths).
  - `antigravity_adapter.py` owns the opt-in owner-side gate running over `windows_pipe.py` (Windows) or `local_socket.py`
    (POSIX). It binds to one registered session process and transcript path, exposes `status` and `send`, and leaves
    queue editing and approvals unsupported.
- **Windows Claude Code CLI input gate (`windows_claude_gate.py`):**
  - Reads Claude Code `.jsonl` transcripts through `transcript.py` (`claude_user_text`, `claude_queued_text`,
    `claude_receipt_text`), authenticates peers through `windows_pipe.py`, checks process identity (`PID`, creation
    time, user SID) and the registered console through the Win32 console interface (`ReadConsoleOutputCharacterW` /
    `WriteConsoleInputW` or equivalent host console gate), and submits at most one line under an exclusive lock. A
    send does not wait for an idle prompt; only a wake does (section 3.6). A message from the gate is the owner's own input, approvals
    included (#17). The CLI's own permission menu stays as it is until the page can answer it.
- **Windows Codex read link (`windows_codex.py`):**
  - Reads one registered conversation from a Codex app-server that already runs. The bridge opens the server's local
    Unix socket through Winsock, because Python has no address type for it on Windows, and serves the conversation over
    `windows_pipe.py`. It reuses the protocol of `codex_adapter.py` and the answers of `codex_read_bridge.py`.
  - One deadline covers every wait of a request for Codex or the room: connecting, each answer, each retry and the
    reply. A Codex that stalls cannot hold the bridge, and the room hears that it is unavailable. Opening and checking
    the socket's folder has no time limit. So that path must be on a fixed local disk and hold no link, and the bridge
    checks this before it opens anything there.
  - Only reads: the transport refuses every app-server call outside a fixed list, and no setting adds one. Sends, queue
    controls and approvals need a design change and a proof of the calling program first.

**Proving caller identity on Windows (equivalent to `SO_PEERCRED`):**
Linux proves local peer identity by asking the kernel via `getsockopt(SOL_SOCKET, SO_PEERCRED)` rather than trusting
the request payload. On Windows, `windows_pipe.py` achieves the same kernel-enforced guarantee using `ctypes` against
`kernel32.dll` and `advapi32.dll`:
1. Create every local gate pipe with `FILE_FLAG_FIRST_PIPE_INSTANCE` and an owner-only `SECURITY_DESCRIPTOR` DACL so
   no network or other-account client can attach or squat on the pipe name.
2. Before any data passes, both ends read the owner and the DACL from the open pipe (`GetSecurityInfo`) and require the
   owner-only descriptor of step 1. This proof belongs to the pipe. As a further reason to refuse, resolve the process at
   the other end via `GetNamedPipeClientProcessId` or `GetNamedPipeServerProcessId`, open it with
   `PROCESS_QUERY_LIMITED_INFORMATION`, call `OpenProcessToken` (`TOKEN_QUERY`) and `GetTokenInformation` (`TokenUser`),
   and compare the string SID. Windows can reuse a process ID, so neither it nor the start time proves which process is
   connected. A gate that must know its owner process needs a separate proof.
3. Reject untrusted SIDs (`peer_refused` audit entry) before parsing JSON requests. No loopback TCP port or shared
   secret is opened for local gate traffic.

**Preserving every rule of [Security model](security-model.md):**

| Gate guarantee | How the Windows and Antigravity gates enforce it |
|---|---|
| Off by default | Grants default to `send: false`; every gate also requires an explicit owner-only regular enable file (`enabled\n`, owner ACL, no reparse point) and refuses when missing or changed. |
| Idle / state check | Section 3.6 holds here too. The idle check is for a wake. A send checks the pane or console, the process (`PID`, start time, user SID) and the conversation (generation token, bound transcript identity). `unavailable` and `off` fail closed. |
| One message | Acquires an exclusive non-blocking file lock, validates one bounded JSON request (`MAX_JSON`, `validate_message`), consumes any one-shot ticket, and dispatches at most one submission. |
| Receipt checked | Records transcript byte offset and UTC timestamp before dispatch, then tails only newly appended lines (`MAX_TRANSCRIPT_DELTA`) for exact text and timestamp match before answering `accepted: true`. Only the form of a line break (CR or LF) does not count (`transcript.same_text`); a record with other blanks can be another message, so the send stays `unconfirmed`. A Claude record in paste marks proves only the text inside them, and a Gemini record ends at the last end mark of its frame, so a longer message never proves a shorter one. Gemini's screen queue can confirm a single line when no unresolved multiline send has the same folded text. |
| No blind retry | Any timeout or unclear send outcome returns `{accepted: false, reason: "unconfirmed"}`, logs a payload-free audit record (`gate_send`), keeps the passive watch bounded (`LATE_RECEIPT_SECONDS`), and never replays automatically. |

### 3.6 How a message reaches an agent

The owner of the project decided this rule. A change of it needs the owner's decision first.

1. **Send types the message into the agent's own session at once, and presses Enter.** It is the same as text that
   the owner types in that terminal (`terminal_gate.py`, `Gate.send` and `Gate.paste`). The server converts CR LF to LF and expands tabs to four spaces.
   A text with a line break uses raw paste (`paste-buffer -p -r`), which preserves LF with or without bracketed paste
   marks; a text of one line uses `paste-buffer -p`. The gate checks the program again before sending Enter
   as a separate key.
2. **The state of the agent is no reason to wait or refuse.** The message is typed during a turn, over a draft and at
   an open question. The agent's own program decides when it reads it. Parlor Room keeps no queue, and nothing is sent
   later.
3. **The gate checks where the text goes, not what the screen shows** (`Gate.inspect(for_send=True)` and `Gate.send`):
   the owner's switch is on; the pane takes input and is the registered one; the process and the program are the
   registered ones; the conversation is the one that the page showed; and one input runs at a time. The text itself
   must pass `messages.validate_message`.
4. **A refusal is a clear answer.** The text stays in the message box, and the page says why
   (`web/composer/ui-composer.js`). An unconfirmed message is never typed again automatically.
5. **A wake of a room is the one exception.** It is a fixed line that the owner did not write at that moment, so it
   waits for an idle, empty prompt (`room/wake_paste.py`).
6. **Codex** has no typed terminal. Its owner's endpoint adds the message to the native queue of the thread
   (`codex_adapter.py`, `thread/queue/add`), and Codex runs it.

---

## 4. The room package (`parlor_room/room/`)

### 4.1 Modules, files and tables

| Module file | Owns | Tables it creates | Step |
|---|---|---|---|
| `pipeline.py` | the order of the gates for an operator post, a member post, a member decline, an acknowledgement, an external post (v0.5, section 11) and a wake (section 4.3) | none | A1; frozen after the second skeleton step (design task 36) |
| `store.py` | one database file for each room, the transaction, messages, duplicate posts, pages, pruning | `messages`, `schema_versions` | R1 |
| `image_check.py` (2026-12-21) | the type of an image from its bytes, its pixels from its header, the clean copy (pure functions) | none | R1 |
| `images.py` (2026-12-21) | the image files of a room, one image for each message, the total limit, which member took an image | `images`, `image_reads` | R1 |
| `rate.py` | one rolling-window counter that other modules charge | `rate_buckets` | R1 |
| `members.py` | the member socket, the identity of a caller (peer uid, session token, process ancestry), the verb table, who was taken out of the room | `room_removed` | R1 |
| `api.py` | `/api/room/events`, `/api/room/history`, `/api/room/send` and `/api/room/summary` for the operator (section 10, point 6) | none | R1 |
| `fanout.py` | one delivery row per member per message, the member feed, `ack` | `deliveries` | R2 |
| `triggers.py` | a reply trigger: open, attach, consume once, cancel, expire | `reply_triggers` | R2 |
| `in_order.py` | the answers in order: which member of a message is asked next. Its state is the column `round` of `reply_triggers` and the order of the rows of `deliveries` | none | R2 |
| `wake_owner.py` | the owner-side wake endpoint that runs as each member's own user | none | R2 |
| `wake_first.py` | the note beside the stamp file of a registration that had no transcript yet: a restart pins no unproven file | none (a file of the owner) | R2 |
| `wake_stamp.py`, `wake_watch.py`, `wake_paste.py` (2026-12-21, second round) | parts of the owner's side, each its own file: the stamp file with the wake limits by cause (also used by the Codex bridge and the runner), the watch that sends the `idle` note, and the idle check with the 5-step paste | none (files of the owner) | R2 |
| `endpoint.py` (2026-12-21, second round) | one request to an owner's endpoint (`wake` or `stop`): connect, peer check, 4 second wait | none | R3 |
| `api_images.py` (2026-12-21, second round) | the image routes, its own entry of `routes.MODULES` | none | R1 |
| `cli.py` | the member command (`read`, `ack`, `post`, `working`, `note`, `image`, `decline`, `key`, `token`), the fixed feed headers and marks, the calls the runner uses | none | R2 |
| `runner.py` (2026-12-21) | the owner-side endpoint of a per-turn runner member: one stateless CLI call for each wake, its journal, its time limit, `stop` | none (files of the owner) | R2 |
| `runner_cli.py` (2026-12-21) | the prompt, the argument list and the result reader for each provider's CLI | none | R2 |
| `runner_proc.py` (2026-12-21, second round) | the one process of a runner call: its launcher, the time limit, the end of the process tree | none | R2 |
| `mentions.py` | the mention parser (a pure function) | none | R3 |
| `wake.py` | the wake controller (the room's `waker`): the wake limit of each member by its kind, the room wake cap, one repeat after 30 minutes, then warn and stop, the fixed banner | `wake_state` | R3 |
| `wake_ledger.py` | the wake ledger, a file that other wake sources on the same host can share | none (a file) | R3 |
| `policy.py` | the preset, the active window, the reply caps, the handoff number, the values and the pause of one member, the policy revision | `room_policy` | R5 |
| `settings_api.py` | `POST /api/room/mute`, `/nudge`, `/remove`, `/add` and `/profile` for one member (section 10.6), `/person` for how the person is shown, `/order` for the answers in order, `/limits` for the pause, the active hours and the handoffs, and `/without-name` for messages without a name. Not built yet: `GET` and `POST /api/room/settings`: sections, preview, apply with a revision check | none | R5 |
| `mutes.py` | mutes: scope, time, the suppressed count, the settings section for mutes | `mutes` | R7 |
| `service.py` | the start and the end of every room in the server: its member socket and its wakes. `server.py` enters it before the first request; a room that cannot open stops the start | none | R9 |

Each module creates its own tables with `ensure_schema(tx)` and keeps its own row in
`schema_versions(module, version)`, so a module changes its tables with no shared file. `store.py` calls each
module's `ensure_schema` in the order of the table above when it opens the database. A change that adds a column
edits only its own module.

### 4.2 Interfaces between room modules

Every call that reads or writes the database takes the open transaction `tx` from `store.transaction(room_id)`
(`BEGIN IMMEDIATE`). A module never opens its own connection. A transaction belongs to one room: each room has its
own database file, so no call below needs a room argument beside `tx` (2026-12-21).

| Call | Meaning | Refusal it may raise |
|---|---|---|
| `store.find_duplicate(tx, sender_id, client_msg_id) -> Stored or None` | the earlier copy of a repeated post | none |
| `store.append(tx, message) -> Stored(seq, msg_id)` | write one message | `422 invalid_message` |
| `store.page(tx, before_seq, limit)`, `store.latest(tx, limit)` | read messages in order | none |
| `rate.charge(tx, bucket, action_id, limit, window_s) -> bool` | count one action once; false when the window is full | none |
| `rate.release(tx, bucket, action_id)` | give back the charge of one action, after a wake attempt's clean "no" (section 10, point 14) | none |
| `wake_ledger.charge(member_id, action_id, cause, kind, source, now) -> Decision` (second round) | apply the member's wake rules for this cause (`operator` or `auto`) and kind, and add the ledger line when they allow it | none |
| `wake_ledger.void(action_id)` | give back one wake attempt after a clean "no": take out the ledger line of that attempt and no other (section 10, point 14; second round) | none |
| `wake.nudge(room_id, member_id, by_operator=False)` (second round) | an `idle` note arrived: look at that member's waiting wake now. With `by_operator`: one more wake for the asks that the member has not read, and the answer word (section 10.6) | with `by_operator`: `404 unknown_member`, `409 muted`, `409 room_paused`, `409 member_paused`, `503 unavailable` |
| `members.set_in_room(tx, member_id, in_room) -> bool` | take a member out of the room or bring it back; true when that changed something | `404 unknown_member` |
| `members.removed(tx) -> [dict]` | the members that were taken out | none |
| `endpoint.ask(member, request) -> Answer` (second round) | one `wake` or `stop` request to the member's endpoint | none |
| `triggers.working(tx, trigger_id, member_id) -> Stored or None` (second round) | record the one acknowledgement of an open trigger; it consumes nothing | `409 trigger_consumed` |
| `policy.reply_allowed(tx, member_id, source) -> Decision` (second round) | would a reply to a trigger of this source pass the budget now, and if not, when; no charge | none |
| `members.principal(connection) -> Principal(member_id, role, site)` | who the caller is, from the socket, never from the payload | `403 member_auth_refused` |
| `members.active(tx, member_id) -> bool` | the member is on the roster now and not offline (section 10, point 16) | none |
| `mentions.parse(body, roster) -> [member_id]` | the members a message names; quotes, edits, code and a member's own mention name nobody | none |
| `fanout.stage(tx, stored, sender) -> [Delivery]` | one row per other member; asks `mutes.hides`; for an operator mention asks `triggers.open`; `@everyone` of the operator (`mentions.whole_room`) mentions every member. A `Delivery` is `(member_id, state, offline, mentioned)` (2026-12-21) | none |
| `fanout.feed(tx, member_id, after_seq, limit)`, `fanout.ack(tx, member_id, through_seq)` | the member's read and acknowledgment | none |
| `triggers.open(tx, member_id, trigger_seq, source_sender_id, source="mention") -> trigger_id` | one open trigger per member per mention; `source` is `mention` or `handoff` (2026-12-21), and `external` from v0.5 (section 11) | none |
| `triggers.handoff(tx, consumed_trigger_id, stored, deliveries) -> [trigger_id]` (2026-12-21) | records the reply on the consumed trigger and opens the handoff triggers the reply may open, inside the cap of five for its root | none |
| `policy.allows_handoff(tx, ctx) -> int` (2026-12-21) | the number of handoffs allowed for each operator message in this room: 0 to 5 | none |
| `mentions.whole_room(body) -> bool` (2026-12-21) | the text asks every member (`@everyone` or `@all` outside code, quotes and escapes) | none |
| `images.save(tx, uploader, client_msg_id, data) -> Image` (2026-12-21) | check, clean and store one upload | `415 image_type`, `422 invalid_image` (the server refuses the length and the declared type before, with `413 body_too_large` and `415 body_type`), `409 image_conflict`, `507 image_store_full` |
| `images.attach(tx, image_id, stored, sender)` (2026-12-21) | bind one stored image to one message | `422 invalid_image` |
| `images.describe(tx, seqs) -> dict`, `images.open_for_member(tx, member_id, seq)` (2026-12-21) | the image records of messages; the file for a member that has the message | `404 no_image`, `410 image_gone` |
| `triggers.consume(tx, trigger_id, member_id, client_msg_id)` | use a trigger once | `409 trigger_consumed`, `trigger_cancelled`, `trigger_expired` |
| `triggers.cancel(tx, where, reason)` | cancel open triggers (pause, mute, member removed) | none |
| `policy.healthy(tx)`, `mutes.healthy(tx)`, `triggers.healthy(tx)`, `rate.healthy(tx)` | the module can read its state | the pipeline turns false into `503 policy_unavailable` |
| `policy.gate_pause(tx, ctx)`, `policy.gate_window(tx, ctx)`, `policy.gate_budget(tx, ctx)` | the three policy gates of a member post, one call each | `409 room_paused`; `409 outside_active_window`; `429 reply_rate_limited` |
| `policy.allows_wake(tx, ctx) -> Decision` | pause, window, schedule for a wake | none (a decision, with the earliest time) |
| `mutes.hides(tx, member_id, message) -> bool` | the member does not get this message | none |
| `mutes.blocks_post(tx, ctx)` | a mute stops this post | `403 muted` |
| `wake.consider(room_id, msg_seq)` | after the commit: decide and send at most one wake per target. This call and the wake contract of the design's section 4.4 are the whole seam between an open trigger and what wakes a member; the room's `waker` key names the implementation (2026-12-21) | none (it records the state) |
| `<module>.summary(tx) -> dict or None` | the module's part of the stream snapshot (section 4.5) | none |
| `<module>.SECTION` | the module's part of the room settings: `describe(tx)`, `preview(tx, change)`, `apply(tx, change, revision)` | `409 stale_revision`, `422 invalid_setting` |

A refusal is one exception type, `Refusal(code, error, retry_after=None)`. `api.py` and `members.py` turn it into the
HTTP answer or the socket answer. The audit result is the `error` word.

### 4.3 The pipeline (`pipeline.py`): one fixed order

`pipeline.py` is the only place that knows the order. A module never calls another module's gate.

**Operator post** (`POST /api/room/send`), one transaction:
1. `store.find_duplicate`: a repeat returns the stored message and stops.
2. `rate.charge("human_post:<device owner>", 5 per 60 s)`: full gives `429` with `retry_after`.
3. `store.append`; then `images.attach` when the request names an image (2026-12-21).
4. `fanout.stage` (which asks `mutes.hides`, `mentions.whole_room` and `triggers.open`). A refusal by
   `images.attach` or by this call rolls the transaction back (2026-12-21).
5. Commit. Then `wake.consider(room_id, seq)` outside the transaction.

**Member post** (socket verb `post`), one transaction:
1. `store.find_duplicate`.
2. `policy.healthy`, `mutes.healthy`, `triggers.healthy`, `rate.healthy`: any false gives `503 policy_unavailable`.
3. `members.active`: false gives `403 member_not_active`.
4. `policy.gate_pause`.
5. `mutes.blocks_post`.
6. `policy.gate_window`.
7. `triggers.consume`, then `policy.gate_budget`. A refusal by the budget gate rolls the transaction back, so the
   trigger stays unused.
8. `store.append`, then `fanout.stage`, which opens a mention trigger only when `sender.role` is `operator`.
   Then (2026-12-21) `triggers.handoff`, only when `policy.allows_handoff` is above 0; the default is 0. Section 4.7
   of the [room design](designs/card-171.md) holds the exact signatures.
9. Commit. Then `wake.consider(room_id, seq)` outside the transaction (2026-12-21), because step 8 can have
   opened a trigger.

**Member decline** (socket verb `decline`, 2026-12-21), one transaction: `members.active`, `triggers.decline` with
the reason. Commit, then `wake.consider(room_id, seq)`.

**Member acknowledgement** (socket verb `working`, second round), one transaction: `store.find_duplicate`,
`members.active`, `policy.gate_pause`, `policy.gate_window`, `triggers.working`, `store.append`, `fanout.stage`.
No budget gate, no handoff and no wake follow.

**External post** (`pipeline.external_post`, v0.5, section 11), the fifth order: one transaction that the
exchange inbox (`exchange/inbox.py`, `take`) runs after the receiving site's border allowed one envelope
(design sections 3.6 and 3.8):
1. `store.append` with the sender `out.<crossing ID>`, the sender's role, `standing` null, the envelope's
   `kind`, `body` and `ref`.
2. `fanout.stage`, with a sender whose `site` is `outside`: it asks `mutes.hides` as usual and opens no
   mention trigger (a mention trigger opens only for an operator of the local site).
3. For an outside **operator's** message only, when the local owner allowed asks for a local member and every
   external-ask number has room (design section 3.8): `triggers.open` with the source `external` (section 4.2).
4. Commit. Then `wake.consider(room_id, seq)` outside the transaction, as after every post.
No `rate.charge("human_post")`, no `images.attach`, no `triggers.consume` and no `triggers.handoff` on this
path.

**Wake** (`wake.consider`), its own transaction per target: `policy.allows_wake`, `policy.reply_allowed`,
`mutes.hides`, `wake_ledger.charge` with the cause of the attempt and the member's kind, and for an automatic
wake only `rate.charge("room_wake:<room>", 6 plus the member count per 600 s)` (second round), then the record
step: the trigger rows become `sending` and
the transaction commits before the request is written. Then one request with no text to the member's endpoint
(`wake_owner`, the Codex bridge or a runner), outside any transaction. An uncertain send is recorded and never sent
again (section 10, point 14).

### 4.4 Stub rule (fail closed while the room is half built)

A1 writes each file of section 4.1 with its real signatures and these stub bodies:

| Stub | Body until its step merges |
|---|---|
| `fanout.stage`, `wake.consider` | do nothing (nothing is delivered, nothing wakes) |
| `triggers.open`, `triggers.handoff` | no trigger (so no wake and no reply can follow) |
| `policy.allows_handoff` | 0 |
| `mentions.whole_room` | false |
| `images.save`, `images.attach` | refuse with `503 policy_unavailable` |
| `runner.py`, `runner_cli.py`, `runner_proc.py` | the endpoint does not start; every call raises |
| `wake_stamp.take`, `endpoint.ask`, `wake_paste.paste` | refuse (`unavailable`); nothing is sent or typed |
| `triggers.working`, `policy.reply_allowed`, `wake.nudge` | refuse with `503 policy_unavailable`; deny; do nothing |
| `triggers.consume`, the three `policy.gate_*` calls | refuse with `503 policy_unavailable` |
| `policy.allows_wake` | deny |
| `mutes.hides`, `mutes.blocks_post` | no mute exists, because nothing can create one before R7 |
| every `healthy` | true for a stub with no table; the real module checks its table |
| every `summary`, every `SECTION` | none |

A1 also adds a start check: a configuration that names a room refuses to start while any module is still a stub
(`room.BUILT` lists the finished modules; each module sets `BUILT = True` in its own file). Tests set a flag to run a
half-built room with fakes. So no half-built room can run on a real host.

### 4.5 The stream snapshot (`GET /api/room/events`)

`api.py` builds the snapshot from one key per module. A module owns the shape of its key and the tests of that shape.

| Key | Owner | Content |
|---|---|---|
| `room_generation`, `messages`, `earlier` | `store` | the newest 80 messages and the cursor |
| `allowance`, `automation` | `wake` | wakes left in the window, the next wake time, a stop reason |
| `policy` | `policy` | preset, revision, next allowed reply, the window |
| `mute` | `mutes` | the active banner: scope, end time, suppressed count |
| `members` | `members` | the roster with labels and handles, and from 2026-12-21 each member's `kind`, `site` and `profile`, `running` (it works now) and `session` (the ID of its own chat, or null) (section 10.5) |
| `removed` | `members` | the members that were taken out: `id`, `handle`, `label`, `provider` (section 10.6) |
| `offers` | `api` | the words of the menu at an agent's face whose routes work for this room (section 10.6) |
| `room` (2026-12-21) | `members` | `id`, `label`, `kind`, `form` |
| `images` (2026-12-21) | `images` | for each message with an image: its record, or that it was removed |

The browser store keeps the same keys under `rooms[id]` (section 5.3). A browser module reads the key of its server
module.

### 4.6 Sources of each server module

The reuse rules of section 5.7 hold for the server too, with the same four columns. This table covers every module of
section 3.1 and every module file of section 4.1. A source is named as `project · file (section of its project
page)`; the project pages are in [docs/sources/projects/](sources/index.md).

Three facts shape the server side:

- **Most of the server already exists.** "Taken as is" names Parlor Room's own v0.1 code first. A change moves it or
  imports it and never writes it again.
- **The sources hold little server code.** The [index](sources/index.md) says that no option gives a store, component
  library or backend for free. The Zulip server sections depend on Django transactions and permissions, so each one
  is learn only, except the mention resolver. The other server-side ideas are in TypeScript. A port of TypeScript to
  Python is a rewrite, which counts as learn only. So a TypeScript source is learn only in this table, even where its
  browser fit is "adapt".
- **So only one outside file enters the server in v0.2:** Zulip · `mention.py`, adapted by R3. Every other "built
  new" cell says why.

| Module | Taken as is | Adapted | Learn only | Built new, and why |
|---|---|---|---|---|
| **http** (`server.py`, `routes.py`, `assets.py`) | Parlor Room · `server.py`: the Host, Origin, cookie, body-size and header checks, `/api/enroll`, and the stream writer `events` | none | none: no source pins an HTTP server file | `routes.py` and `assets.py`: the route table and the scanned file table are Parlor Room's own interfaces (sections 3.2 and 3.3). Each replaces a list in `server.py` and is about 60 lines over the standard library. |
| **sessions** (`sessions.py`, `sessions_api.py`, `snapshot.py`) | Parlor Room · `Session` and `Settings` (moved from `server.py` with no change), `snapshot.py`, and the handler bodies of `/api/sessions`, `/api/events`, `/api/history`, `/api/send` and `/api/control` (moved) | none | OpenClaw · `chat-outbox-retry.ts` (Reconnect retry) and The Lounge · `MessageList.vue` (Older messages), when a change moves the cursor of `/api/events` or `/api/history` | nothing else. A send goes to the adapter at once (section 3.6). |
| **adapters** (`antigravity_adapter.py`, `windows_claude_gate.py`, plus the eight existing files of section 3.1) | every existing file on Linux; `transcript.py` (`claude_*` and Antigravity JSONL parsers) and [`NOTICE`](../NOTICE) | `transcript.py` (extends JSONL parsing cleanly) | none in v0.2. AgentWebUI · `acp.py` (Explicit ACP start) and nanobot · `test_v1_stdio.py` (ACP session isolation) are for the ACP start, which is not in v0.2 (section 9) | the input and transcript changes of v0.1 Windows/v0.2: [docs/sources](sources/index.md) states that terminal gates and transcript readers stay host-local, and no listed project covers Windows console input gates or Antigravity transcripts. |
| **approvals** (`approvals_api.py`, `permission_relay.py`, `messages.py`) | Parlor Room · `messages.py`, and the `/api/decision` handler with its checks (moved from `server.py`) | none | OpenClaw · `exec-approval.ts` (Resolve once): one stored decision per request ID, and a late or repeated decision gets the stored result | `permission_relay.py`: the relay of a permission prompt. |
| **access** (`access.py`, `audit.py`, `local_socket.py`, `windows_pipe.py`) | Parlor Room · `access.py` and `local_socket.py` on POSIX | none | Zulip · `users.py` (Role changes): a record holds the actor, the subject, the time and the outcome, and no message text. OpenClaw · `approval-history-row.tsx` (Outcome labels): the result word is separate from the cause. Both are for the action history | `audit.py` allow-list (section 3.4) and `windows_pipe.py` (`ctypes` Win32 Named Pipe ACL + `GetNamedPipeClientProcessId` token SID verification; no project in `docs/sources` handles stdlib Windows kernel peer authentication). |
| **settings** (`site_config.py`, `config_store.py`, `first_setup.py`, `registry.py`, `settings_api.py`) | Parlor Room · `config_store.py` (`validated`, `save_config`, `write_atomic`, `restore_last_good`), `site_config.py`, `first_setup.py`, `registry.py` | none | Hugging Face Chat UI · `settingsValidation.ts` (Settings validation): one validation for preview and apply. OpenClaw · `view-diff.ts` (Settings preview): limits on the comparison, and no apply after an incomplete preview. Zulip · `users.py` (Role changes) | `settings_api.py`: routes over the functions of `config_store.py`. The revision check is Parlor Room's own answer (`409 stale_revision`). |
| `room/pipeline.py` | none | none | none | all of it: the gate order is the room's own publication rule. No source has these gates. |
| `room/store.py` | Python's `sqlite3` (standard library) | none | The Lounge · `MessageList.vue` (Older messages): the cursor is the oldest message the view holds, and a repeated ID is dropped | the tables, the transaction and the pruning: the room's rules fix them. The Zulip store needs Django. |
| `room/rate.py` | none | none | Zulip · `rate_limiter.py` (Retry information): the answer holds the remaining count and the wait | the rolling window in the caller's transaction: Zulip's counter needs its own backend and cannot join a SQLite transaction. |
| `room/members.py` | Parlor Room · `local_socket.peer_uid`, `terminal_owner.process_identity` and `terminal_owner.read_registration` (imported, not copied) | none | none: no source identifies a caller by its local socket peer. Zulip · `mention.py` (Sender authorization) is for a later version | the verb table and the session-token check. |
| `room/api.py` | Parlor Room · the stream writer of `server.py` and `Refusal` of this design | Parlor Room · the handlers of `sessions_api.py` (events, history, send) as the model of the three room routes | The Lounge · `MessageList.vue` (Older messages), for `/api/room/history` | nothing else. |
| `room/fanout.py` | none | none | Zulip · `read_receipts.py` (Reader privacy): the query leaves out the author, inactive members and both directions of a mute, and delivery, read and acceptance stay separate. big-AGI · `beam.gather.inputs.ts` (Pending responses): a count of members still pending | the delivery rows, their state words and `ack`: the sources index says that no single example covers Parlor Room's delivery rules. Zulip's query needs Django. |
| `room/triggers.py` | none | none | OpenClaw · `exec-approval.ts` (Resolve once): one use per ID, and a stale or expired use gets the recorded result. assistant-ui · `message-queue.ts` (Dispatch ownership): take the item before the send, and put it back only in the same generation | all of it: "one reply per trigger" is the room's rule, and the consume runs in the room transaction. |
| `room/wake_owner.py` | Parlor Room · `terminal_owner.RegisteredGate` and `messages.validate_message` (imported). Not `terminal_gate.serve`: the endpoint has its own handler (section 10, point 13) | none | none: no source wakes an agent in its terminal | the endpoint that takes only the fixed line: its own handler, `send` refused, a dedicated `wake()` with `inspect_for_wake` and the 5-step paste, and the owner-side stamp file of the floor (section 10, points 12 and 13). It is more than a thin layer over the gate. |
| `room/image_check.py`, `room/images.py` (2026-12-21) | Python's `struct`, `zlib.crc32` and `hashlib` (standard library); Parlor Room · `config_store.write_atomic` | filetype.py · `image.py` (MIT): the signature checks, with all eight bytes of a PNG | agent-huddle · `huddle.mjs` and agentchattr · `app.py` (both MIT): sizes, headers, random names; neither checks content | the container walk, the pixel limit from the header, the clean copy, the tables and the total limit: no source checks an image by its content without a decoder. |
| `room/runner.py`, `room/runner_cli.py`, `room/runner_proc.py` (2026-12-21) | Parlor Room · `room/cli.py`, `room/wake_stamp.py`, `local_socket.py`; no gate module is imported (second round) | feishu-agent-bridge · `procs.py` (MIT): the watchdog and the end of a process tree, without `kill_orphans`; Crosstalk · `hub.py` (MIT): the argument builder and the event parsers, without its permission choices | agent-outbox · `store.py` (MIT): a record before the act, and `uncertain` that is never tried again; Roundtable · `workbench.js` (MIT), `fitHistory` | the wake contract's answers, the journal and the read-only profiles: they are the room's own rules. |
| `room/cli.py` | Python's `argparse` (standard library) | Parlor Room · `first_setup.add_arguments`, as the form of a subcommand | none | the three verbs: they are the member socket's own protocol. |
| `room/mentions.py` | none | Zulip · `mention.py` (Mention identity): the resolver that separates a name from an explicit ID. R3 parses the final text and leaves out code and escaped mentions (the trap on the project page) | nanobot · `composer-mention-text.ts` (Mention edits) | the exclusions (quotes, edits, a member's own mention): they are Parlor Room's rules. |
| `room/wake.py` | none | none | Zulip · `scheduled_messages.py` (Due work): lock one due record, read the state again after an error, and drop a missed window. nanobot · `useQueuedPrompt.ts` (Coalesce requests): one request per agent per window. assistant-ui · `message-queue.ts` (Dispatch ownership): a paused queue does not advance | all of it: no source has the floor, the cap, one repeat, then warn and stop. |
| `room/wake_ledger.py` | none | Parlor Room · `config_store.write_atomic` (temporary file, sync, replace) and the checks of `terminal_owner.read_registration` (no link, owner, mode) | none | the lock and the record: other wake sources on the host share the file, so its form is fixed. |
| `room/policy.py` | Parlor Room · `site_config.valid_time_zone` (imported) | none | Zulip · `rate_limiter.py` (Retry information), for the "next allowed reply" time. OpenClaw · `form-schedule.ts` (Planned windows): use the room's zone and test both daylight-saving changes | the preset, the active window and the caps: the room's rules fix them. |
| `room/settings_api.py` | Parlor Room · the section protocol of section 4.2 (`describe`, `preview`, `apply`) | Parlor Room · `settings_api.py`: the revision check and the preview answer | Hugging Face Chat UI · `settingsValidation.ts` (Settings validation); OpenClaw · `view-diff.ts` (Settings preview) | nothing else. |
| `room/mutes.py` | none | none | The Lounge · `mute_changed.ts` (Mute scope): its page says to enforce the end time on the server. Zulip · `muted_users.ts` (Sender filter): one map from ID to date; skip its mark-as-read effect. Zulip · `read_receipts.py` (Reader privacy), for both directions of a mute | the scopes, the timed end and the suppressed count with no replay: the logic is small, and both sources are browser code in TypeScript. |

**AgentWebUI's server.** The sources pin one server file of AgentWebUI: `acp.py`. It is learn only, and it serves the
ACP start, which is not in v0.2. Its other Python files (the session store among them) have no section yet, so this
table names no line range or fit for them (section 9).

---

## 5. Browser modules

### 5.1 Preact with htm, no build step

- **One vendored file:** `web/vendor/preact-htm.js`, the standalone module build of `htm/preact` (Preact, hooks and
  htm in one file of about 13 KB). htm is Apache-2.0 and Preact is MIT. A3 records the version, the source URL and
  the SHA-256 of the file in `notices/core.txt` (section 5.7, rule 4). A test checks the hash. The page never loads
  code from another host.
- **For the text of answers:** `web/vendor/` also holds marked, KaTeX and the font Noto Sans Math, unchanged. Their
  versions, hashes and licenses are in `notices/markdown.txt`.
- **The page security header stays as it is** (`default-src 'self'`). htm reads its templates at run time without
  `eval`, and the page has no inline script. A3 proves this with a browser test under the real header.
- **No JSX and no bundler.** A component is a function that returns `` html`...` ``. Files stay plain ES modules that
  the browser loads as written, so the browser tests keep their form.
- **No second state library.** State lives in `core/store.js` (section 5.3). A component reads it with the
  `useStore(selector)` hook. Local state uses the hooks of the vendored file.
- **Reference source:** AgentWebUI (MIT) shows this same pattern on a Python server. Section 5.7 names the sources of
  each module.

### 5.2 Layout and file ownership

```text
web/
  index.html          the shell page: head, stylesheet links, one mount point
  app.js              entry: loads modules.js, mounts the shell
  modules.js          the fixed list of module entry files
  vendor/             preact-htm.js  marked.umd.js  katex.min.js  noto-sans-math.woff2
  core/               store.js  api.js  stream.js  slots.js  legacy-dom.js
  lib/                markdown.js  device-prefs.js  theme.js
  shell/  sessions/  messages/  composer/  approvals/  menu/  settings/
  room-feed/  rooms/  access/  hosts/  mail/  usage/  onboard/  search/  trophies/
```

The folders `room-controls/` and `room-mute/` of the plan do not exist. The room's controls are in the menu **More**
(**Rename**, **Agents**, **Answers in order**, **Room limits**, **Messages without @**, **Delete room**; `rooms/`) and in
the menu at an agent's face (**Nudge**, **Mute**, **Remove from room**; `room-feed/`). There is no Participants screen,
Mute dialog, mute banner or Active mutes list.

Each module folder holds `index.js` (its entry: it registers its slots), its components, and one stylesheet named
after the folder.

| Module | Folder | Comes from (v0.1) | What it owns |
|---|---|---|---|
| **core** | `core/`, `lib/`, `vendor/`, `app.js`, `modules.js`, `index.html` | `app.js`, `ui-dom.js`, `ui-connection.js`, `markdown.js`, `device-prefs.js`, `theme.js` | the store, requests, the streams, the slots, the mount; frozen after A3 |
| **shell** | `shell/` | `layout.css`, `app.css`, the drawer part of `ui-sessions.js` | the header, the menu button, the drawer, the scrim, the main area that shows the active view |
| **sessions** | `sessions/` | the list part of `ui-sessions.js`, `sessions.css` | the chat list and its rows |
| **messages** | `messages/` | `ui-messages.js` (rows, earlier, copy, play), `transcript-view.js`, `messages.css`, `markdown.css` | a message row, times, row actions, delivery ticks |
| **composer** | `composer/` | `ui-composer.js`, `composer.css`, `queue.css` | the text box, and Send or Stop in one place |
| **approvals** | `approvals/` | the approval part of `ui-messages.js` | permission cards and the decision |
| **menu** | `menu/` | the menu part of `ui-sessions.js`, `session-details.js` | the three-dot menu and its sections |
| **settings** | `settings/` | `ui-settings.js`, `settings.js`, `first-setup.js`, `settings.css` | Settings, This device, first setup |
| **room-feed** | `room-feed/` | new | the room view: feed, sender labels, the menu of a face, mention picker, the room row in the chat list |
| **rooms** | `rooms/` | new | New room, and the entries of a room in the menu More |
| **access** | `access/` | new | sign-in, people and devices |
| **hosts** | `hosts/` | new | the list of other hosts in Settings |
| **mail** | `mail/` | new | the mail view |
| **usage** | `usage/` | new | the usage ring |
| **onboard** | `onboard/` | new | the first agent, and the agents in Settings |
| **trophies** | `trophies/` | new | the trophies beside a name, their card, and the window that lists, gives and takes them |
| **search** | `search/` | new | the search field of the rail and the drawer, its requests and its results |

### 5.3 Interface: the store (`core/store.js`)

```js
getState()                    // the whole state, never changed in place
createSlice(name, initial)    // called once by the owner module; returns { update(fn) }
subscribe(fn)                 // for non-Preact code
useStore(selector)            // hook: re-render when the selected value changes
```

| Slice | Written by | Content |
|---|---|---|
| `site`, `sessions`, `activeId` | core (from `/api/sessions`) and the sessions module (selection) | the entries of the chat list; an entry has `kind`: `session` or `room` |
| `chats[id]` | core (`stream.js`) | the one-to-one snapshot of a session (the v0.1 `states` entry) |
| `rooms[id]` | core (`stream.js`) | the room snapshot, with the keys of section 4.5 |
| `drafts[id]`, `submissions[id]` | composer | the text of each view; each sent message with its state `sent`, `received` or `unconfirmed` |
| `ui.<module>` | that module | local view state that must outlive a re-render (the open drawer, the open menu) |

Rule: **a module writes only its own slice and may read any slice.** `stream.js` is the only writer of server data.
It opens one stream for the active entry, by `kind`, and closes it on a switch, as `ui-connection.js` does in v0.1.

Delivery ticks use this interface: the composer writes `submissions[id]`, and the messages module draws the tick from
it. Neither imports the other.

### 5.4 Interface: slots (`core/slots.js`) and the two shared components

```js
provide(slot, { id, order, component })   // called once, in a module's index.js
useSlot(slot)                             // the components of a slot, by order
```

| Slot | Shown by | Filled by |
|---|---|---|
| `view:session`, `view:room` | shell (the main area, by the active entry's kind) | messages with composer and approvals; room-feed |
| `list-row:session`, `list-row:room` | sessions | sessions; room-feed (member count, status dot) |
| `menu:session`, `menu:room`, `menu:all` | menu | sessions, trophies, hosts, room-feed, settings, mail |
| `settings` | settings | settings, access, hosts, sessions, room-feed, onboard, the look |
| `banner` | shell | nothing yet |
| `composer-extra:room` | composer | room-feed (the mention picker) |
| `title:room` | rooms | trophies (beside the name of a direct room) |

Two components are imported directly, because the room must look and act like a chat:
- `messages/bubble.js`: `Bubble`, the bubble of a message. The room feed and `MessageRow({ item })` of `messages/row.js`, which
  the one-on-one chats use, both draw with it, and `bubble.css` has its layout once.
- `composer/box.js`: `ComposerBox({ viewId, kind, onSubmit, controls })`. The room view uses it with `kind: "room"`:
  no Stop, no Voice, no slash hints. The keys are the same in both: with a finger as the main pointer
  (`(pointer: coarse)`, asked at each press) Enter makes a line and the arrow sends; else Enter sends and Shift+Enter
  makes a line; Ctrl+Enter and Cmd+Enter send on every device.

Their props are part of this design. A change that needs another prop changes this section first.

### 5.5 Interface: requests (`core/api.js`)

`request(path, body)` as in v0.1 (`ui-dom.js`), plus the answer of a refusal: an error with `status`, `error` and
`retry_after`. A `429` keeps the draft and shows the retry time. No module calls `fetch` itself.

### 5.6 Converting the v0.1 modules

A3 moves each v0.1 module into its folder **unchanged in behavior**: the module's markup leaves `index.html` and
becomes a template in the module, and its `index.js` wraps the v0.1 `init` function in one host component. It still
builds its own DOM inside that host. `core/legacy-dom.js` (the v0.1 `ui-dom.js`) serves these modules until the last
one is converted, and then a small change deletes it.

A conversion (C1 to C7) rewrites one module as Preact components, with no change in behavior. It runs only when a
v0.2 feature needs that module:

| Conversion | Needed by |
|---|---|
| C1 shell | the menu button and drawer |
| C2 sessions | R4 (the room row), the session subtitle in the chat list |
| C3 messages | R4 (`MessageRow`), delivery ticks |
| C4 composer | R4 (`ComposerBox`), delivery ticks |
| C5 menu | R6, R7w |
| C6 approvals | only if the permission prompt work changes the card in the page |
| C7 settings | settings editing, R6, R7w |

### 5.7 Sources of each browser module

New code is written only when no source fits, and the change says why. The rules:

1. A change starts from the sources of its module in the table below. It writes new code only for the parts in the
   last column.
2. **As is** means the cited lines go in unchanged. **Adapted** means the logic stays and the types, markup or store
   calls change. **Learn only** means the change reads the source and copies no line.
3. The fit words come from the Preact column of each project page in [docs/sources/projects/](sources/index.md). A
   source is named as `project · file (section of its project page)`. The project page holds the pinned commit and
   the line range.
4. A change that takes code as is or adapted follows the [license rule](sources/README.md#license-rule): it adds the
   copyright lines in the same pull request. Hugging Face Chat UI and Zulip are Apache-2.0: the change also marks
   what it changed. All other projects below are MIT. **One notice file per module:** the lines go in
   `notices/<module>.txt` (for example `notices/composer.txt`, `notices/room-mentions.txt`), and that file belongs to
   the module. [`NOTICE`](../NOTICE) itself stays one file that says "see `notices/`"; A1 writes that line and
   packages the folder. So two parallel changes never edit one notice file.
5. A change that finds a better source, or finds that a named source does not fit, says so in its pull request. A new
   part without a reason is a review finding.

| Module | Taken as is | Adapted | Learn only | Built new, and why |
|---|---|---|---|---|
| **core** | the standalone `htm/preact` file (the upstream package; AgentWebUI vendors it the same way); AgentWebUI · `tokens.css` (Theme colors) and `prefs.js` (Contrast ratio), when a change touches the theme files | AgentWebUI · `prefs.js` (Device preferences); nanobot · `useTheme.ts` (System theme); Hugging Face Chat UI · `markedLight.ts` (Text fallback), when a change touches `lib/markdown.js` | none | `core/store.js`, `core/slots.js`, `core/api.js`: no project gives a store for free, and none has slices with one writer or named slots. `core/stream.js` stays the v0.1 `ui-connection.js`: the stream and its cursor follow Parlor Room's own server. |
| **shell** | none | The Lounge · `style.css` (Drawer CSS); Hugging Face Chat UI · `MobileNav.svelte` (Phone drawer); the menu button and scrim of ha_codex (MIT, already in [`NOTICE`](../NOTICE); not in docs/sources) | none | the main area that shows a `view:*` slot: it is ten lines over `core/slots.js`. |
| **sessions** | none | The Lounge · `Channel.vue` (Room badge), for a row with its dot and count; nanobot · `remote-instances.ts` (Host grouping), for the row subtitle | none | nothing else. C2 converts the v0.1 list and keeps its behavior. |
| **messages** | none | Alibaba ChatUI · `MessageStatus/index.tsx` (Receipt states), for the delivery ticks; Alibaba ChatUI · `Time.tsx` (Inline time); Hugging Face Chat UI · `CodeBlock.svelte` (Copy code); The Lounge · `MessageList.vue` (Older messages); Deep Chat · `scrollButton.ts` (Hidden arrivals) | big-AGI · `ChatMessageMenu.tsx` (Message actions; the project is pattern only); assistant-ui · `MarkdownText.tsx` (Deferred transcript; it needs React) | the drag that shows the times on a phone: no source has it. |
| **composer** | AgentWebUI · `composer.js` (Composer height) | AgentWebUI · `composer.js` (Voice or Send); nanobot · `composer-draft.ts` (Draft ownership); assistant-ui · `primitive-predicates.ts` (Independent controls), for Send now and Stop; Deep Chat · `pasteUtils.ts` (Literal paste); Alibaba ChatUI · `Composer/index.tsx` (Return to text) | none | the phone layout of the action row (section 5.8): no source shows Send now, Stop and Send together. |
| **approvals** | none | OpenClaw · `exec-approval.ts` (Resolve once); AgentWebUI · `choices.js` (Prompt review) | none | nothing else. The route of a request to its session is server work. |
| **menu** | none | AgentWebUI · `composer.js` (Session toolbar); OpenClaw · `provider-usage-format.ts` (Reset display); nanobot · `useThreadUsage.ts` (Meter sample) and `usage-number.ts` (Accessible counters) | none | the `menu:*` slots: they are Parlor Room's own interface. |
| **settings** | none | OpenClaw · `view-diff.ts` (Settings preview); AgentWebUI · `prefs.js` (Device preferences) | Hugging Face Chat UI · `settingsValidation.ts` (Settings validation; server code in TypeScript); Zulip · `users.py` (Role changes) | the revision check and rollback screens: they show the answers of Parlor Room's own `settings_api`. |
| **room-feed** | none | The Lounge · `Channel.vue` (Room badge), for the room row; nanobot · `composer-mention-text.ts` (Mention edits) and Zulip · `composebox_typeahead.ts` (Mention suggestions), for the mention picker; Alibaba ChatUI · `MessageStatus/index.tsx` (Receipt states), for the delivery chip; Zulip · `unread.ts` (Thread counts), for the unread count only; Deep Chat · `scrollButton.ts` (Hidden arrivals) | big-AGI · `beam.gather.inputs.ts` (Pending responses); Zulip · `read_receipts.py` (Reader privacy) | the chip's words per member: no source covers Parlor Room's delivery rules. |
| **room-controls** | none | OpenClaw · `form-schedule.ts` (Planned windows), for the active window; OpenClaw · `view-diff.ts` (Settings preview), for the preview of a change; OpenClaw · `approval-history-row.tsx` (Outcome labels), for the receipt rows | Zulip · `rate_limiter.py` (Retry information); Zulip · `scheduled_messages.py` (Due work); assistant-ui · `message-queue.ts` (Dispatch ownership) | the preset control and the "next allowed reply" line: they show the answers of `room/policy.py`, which no source has. |
| **room-mute** | none | Zulip · `muted_users.ts` (Sender filter); The Lounge · `mute_changed.ts` (Mute scope); OpenClaw · `form-schedule.ts` (Planned windows), for a timed mute; nanobot · `browser-notifications.ts` (Notification eligibility), for the suppressed count | none | the banner with its end time: it is one small component over the `mute` key. |

The conversions C1 to C7 change no behavior, so they copy nothing new. They keep the v0.1 code and leave the table for
the feature change that follows.

### 5.8 User interface outcomes to avoid

Each row is a must-not of the module that owns the area. The owner module adds the test. A later change to the area
keeps the test green.

| Must-not | Module | Test |
|---|---|---|
| On a phone (360 px wide), the composer text area keeps most of the width in every state: idle, agent busy and sending. The controls (Send, or Stop in its place) go in one row below the text. They are never beside the text. | composer (C4 builds `ComposerBox`); room-feed for `kind: "room"` | `tests/test_composer_phone_width.js` (new in C4) |

The test loads `ComposerBox` in a 360 px wide page under each state and each `kind`. It fails when the text area is
narrower than 75 % of the composer's inner width. It also fails when the box of Send or Stop overlaps the text
area's rows. "Most of the width" is 75 % here; the number may rise and never falls.

A new outcome to avoid adds a row here in the same pull request, with its owner module.

---

## 6. Tests: one file per module

- A server module `x.py` has `tests/test_x.py` (a room module: `tests/test_room_x.py`). A browser module `x/` has
  `tests/test_x_*.js`.
- `tests/test_parlor_room.py` takes no new test. A1 moves only the imports it must. A change that needs a fixture from
  it copies the fixture into its own test file.
- A room module's tests use the real `store` with a database in a temporary folder, a simulated clock, and fakes of
  the other modules built from `tests/room_fakes.py` (new in A1, one fake per interface of section 4.2). So R3, R5
  and R7 can be built and tested in parallel.
- R9 runs the whole room together (section 8).
- All data is invented. No test sends anything to a session or a person.

---

## 7. Failure cases

| What can go wrong | How the design catches it |
|---|---|
| Two changes edit one file and a merge conflicts | Each change works in one module. The shared lists of section 2 are gone. |
| A change needs a change in another module | It stops. This page changes first, or the change waits for the other module's own change. |
| A half-built room allows an automatic reply or a wake | Stubs refuse or do nothing (4.4). The start check refuses a room while any module is a stub. |
| A new gate lands in the wrong order, and a paused or muted reply is stored | Only `pipeline.py` holds the order. It is frozen after A1 and tested with a fake of each gate. R9 tests the real order. |
| A module opens its own database connection and a check runs outside the transaction | Every interface takes `tx`. `store` is the only file that imports `sqlite3`; a test reads the imports of `room/`. |
| A handler runs before the cookie or Origin check | `server.py` checks first and calls the route table after. A test sends each route of the table without a cookie and with a wrong Origin, and expects a refusal for every one. New routes are covered with no test edit. |
| The asset scan serves a file it should not | The table holds only packaged files with allowed extensions and names. A request is a key lookup. A test puts a link, a dot file and a `.py` file in a copy of the folder and expects none in the table. |
| The vendored Preact file changes, or the page starts to need `unsafe-eval` | The hash test. The browser test under the real header. |
| An audit field leaks message text | The allow-list of field names in `audit.py`; a test calls `audit` with a `body` field and expects a failure. |
| Two schema changes collide | Each module owns its tables and its version row (4.1). |
| A conversion changes behavior | A conversion changes no test, except imports and selectors that it names in its pull request. The browser tests of the module pass before and after. |
| The composer actions crowd the text on a phone | The 360 px test of section 5.8, owned by C4. Every later composer change runs it. |
| A change writes new code where a source fits, or copies code without its notice | Sections 4.6 and 5.7 name the sources of every module. The review checks the pull request against that row and against `notices/<module>.txt`. |
| Two parallel changes add their notices to one file and the merge conflicts | One notice file per module, owned with the module (section 5.7, rule 4). `NOTICE` changes once, in A1. |
| A module is started with no reuse decision | Every module of sections 3.1, 4.1 and 5.2 has a row in section 4.6 or 5.7. A new module adds its row here first. |
| A browser module writes another module's state | The slice rule (5.3). Only `createSlice` returns the `update` of a slice, and a second `createSlice` of one name throws. So only the owner module holds the writer. |

---

## 8. Build order

Each step works in the files of its module (sections 3, 4 and 5) and carries that module's sources (section 4.6 or
5.7) and must-nots (section 5.8).

**Four tracks.**

- **v0.1 leftovers**, on the v0.1 files. Compact messages and the menu and device controls share no file, so they run
  in parallel. One that is not merged when v0.1 is cut moves behind its conversion (C3 and C4, or C5 and C7) and
  takes the new file names.
- **v0.1 Windows host & adapters (`W1`–`W4`):** isolated single-concern build steps (`W1` Windows named-pipe transport,
  file locks, and reparse-safe checks alongside `local_socket.py`; `W2` Antigravity transcript reader + `antigravity_adapter.py`;
  `W3` Windows Claude Code CLI input gate `windows_claude_gate.py`; `W4` Windows Codex read link `windows_codex.py`,
  after `W1`). Once these land cleanly in v0.1, coordinate
  module-by-module on the v0.2 Shared Room build steps below so work is never duplicated.
- **Server:** A1, then the room chain R1, R2, then R3, R5 and R7 in parallel. The action history and the permission
  prompts run after A1, in parallel with the room.
- **Browser:** A2 after the v0.1 leftovers (or the v0.1 cut), then A3, then the conversions in parallel, then the
  feature work.

| Step | What it does | After |
|---|---|---|
| A1 | Server skeleton: route table, scanned page files, sessions out of `server.py`, audit fields, room stubs and pipeline, `notices/` folder | this design |
| A2 | Browser core 1: the store and one-way imports, no change in behavior | A1, the v0.1 leftovers (or the cut) |
| A3 | Browser core 2: vendored Preact and htm, module folders, slots, markup into modules, one stylesheet per module, stubs of the three room modules | A2 |
| C1 to C7 | Convert shell, sessions, messages (export `MessageRow`), composer (export `ComposerBox`, the phone layout of section 5.8), menu, approvals (only when needed), settings | A3 |
| R1 | Room store, member identity and operator routes | A1 |
| R2 | Room delivery: member feed, receipts, triggers, owner wake endpoint, member command | R1 |
| R3 | Room wakes: mention parser, the wake ceiling, shared ledger, one repeat, then warn and stop; an acknowledgment of one message keeps the reminder for the next | R2 |
| R5 | Room limits: preset, window, caps, revision, settings route with preview | R2 |
| R7 | Room mutes: scopes, timed end, no replay | R2 |
| R4 | Room view: feed, delivery chip, mention picker, room row | A3, C2, C3, C4, R1 |
| R6 | Reply controls, Participants and the room menu | C5, C7, R5 |
| R7w | Mute dialog, banner and Active mutes | C5, C7, R7 |
| R8 | Configure the room members, owner wake units and the shared cap on a host, outside the product folder | R2, R3, R5, R7 |
| R9 | Test the whole room: offline recovery, pause during a reply, reconnects, quiet hours, false identity, isolation | R4, R6, R7w, R8 |

**The steps of 2026-12-21.** The design's tasks 35 to 52 join the steps above and add none: 35 to 37 belong to
A1 (the second skeleton step, directly after the first; R1 waits for it), 38 to 40 to R1, 41 and 48 to 50 to R2,
42 to 44 to R3, 45 to 47 to R4, 51 to R8 and 52 to R9. The design's section 11 has the files, the order and the
critical path.

R3, R5 and R7 hold the room's safety gates: each gets a review by two different models. R8 waits for R5 and R7: before
R5, the stub refuses every member reply, so an earlier install could not be tested.

---

## 9. Open points

1. **The export list of the vendored file.** A3 confirms that the standalone build exports `html`, `render`,
   `useState`, `useEffect`, `useRef`, `useMemo` and `useCallback` before any conversion starts, and pins that version.
2. **Pending approvals in the room menu.** The room shows a count across sessions there. It comes from `sessions_api`
   as one number in `/api/sessions`; R6 reads it. If the permission prompt work changes its source, R6 follows.
3. **A person's sign-in (v0.3).** The route table gives each handler `device`. The v0.3 design adds the account and
   role there; no v0.2 module needs a change for it.
4. **Start of agents through ACP (not scheduled).** It is not in v0.2: the room never starts an agent process. A later
   ACP start belongs to the adapters and settings modules (`registry.py`, `settings_api.py`, `web/settings/`). It
   needs no change in `routes.py` or `room/`. Its source is AgentWebUI · `acp.py` (learn only).
5. **AgentWebUI's server files are not in docs/sources yet.** Its session store and chat stream may fit `sessions.py`,
   `room/store.py` or `room/api.py`. A docs/sources change reads them and adds their sections with a fit. If it finds
   one, section 4.6 changes first. It does not block A1, which moves existing code and writes two small tables. R1
   starts after that change, or says in its pull request that it found no fit.
6. **The member command name.** The product command is `parlor-room member read|ack|post` (`room/cli.py`). A host may
   install a shorter name for it in its own deployment files; the product keeps no deployment word. The same command
   has an owner-side helper, `parlor-room member token FILE` (section 10, point 3).

---

## 10. The room design: what it adds to this page

The room design is [docs/designs/card-171.md](designs/card-171.md) (called "the design" below). It moves no module
and no file owner. It fixes the points below, which this page did not state. Each point names the section of the
design that holds the detail; that section is the reference for the build task.

### 10.1 The sixteen additions

Section 10.3 holds the changes of 2026-12-21. Where one changes a point below, it says so there.

1. **The roster lives in the configuration.** It is a `room` block of the configuration file, next to `sessions`
   and `registrations`: `id`, `label`, `database`, `member_socket`, and `members` (each with `session`, `handle`, an
   optional `wake_socket` and `token_sha256`). The configuration holds at most one group room. The page makes more
   rooms (**New room**) and owns them from then on: at most 8 open rooms, 8 agents in a room and 8 rooms for one
   agent. The block is
   saved through `config_store.save_config`. The **settings** module parses it; `room/members.py` still owns no
   table. A configuration without `room` runs as v0.1 does. (Design section 2.2.)
2. **The room's own body check.** A room message is data and is never pasted into a terminal, so the room does not
   apply the command-prefix rule of `messages.validate_message`: a message may start with `@`. The room check keeps
   the other limits of `messages.py`: a string, not blank, at most `MAX_MESSAGE` characters, printable characters
   plus newline and tab. A failure is `422 invalid_message`. (Design section 3.1.)
3. **The session token.** A member row holds `token_sha256`, the hash of a token that the owner keeps in an
   owner-only file (mode `0600`). The request's `token` must hash to the `token_sha256` of exactly one member with
   the caller's UID (`hmac.compare_digest`). The owner-side helper `parlor-room member token FILE` writes a new token
   file and prints the hash for the administrator; it is not a socket verb. This extends open point 6 (section 9).
   (Design section 4.3.)
4. **The Codex wake.** `codex_read_bridge.py` gains one request, `{"type": "wake", "id": "<32 hex>"}`, behind its
   own `wake_enable_file`, separate from `send_enable_file`. The bridge adds the fixed line to the thread's native
   queue (`thread/queue/add`) through a dedicated `wake(fixed_line)` method; `allow_send` stays tied to
   `send_enable_file`. The **adapters** module gains this one request and nothing else. (Design section 4.4.)
5. **No room on Windows hosts in v0.2.** On Windows the pipe proves the account, not the program, so member posts
   need the same design change as sends. A `room` block on a Windows host refuses to start with that reason.
   (Design section 4.5.)
6. **`GET /api/room/summary`** is a fourth operator route of `room/api.py`: `room_generation`, `last_seq`, the member
   count, paused and muted, for the room row while another chat is open. The page reads it with the 10 second list
   refresh. (Design section 9.2.)
7. **The state words.** `deliveries`: `staged`, `suppressed`, `fetched`, `acked`. `reply_triggers`: `open`,
   `consumed`, `cancelled`, `expired`. `wake_state`: no row, `deferred`, `sending`, `sent`, `uncertain`, `repeated`,
   `stopped`, `cancelled`. The chip words, first match wins: Muted, Replied, Read, Delivered, No response, Not
   confirmed, Woken, Offline, Waiting. (Design section 6.)
8. **The new numbers.** Defaults: 60 seconds between one member's replies, 6 posts per member per hour, 20 agent
   posts per room per hour, a next look at an endpoint 30 seconds after `busy` or `unknown` and 300 seconds after
   `off` or `unavailable`, 50 `items` and 256 KiB of JSON (`triggers` and `items`) per `read`, 30 member socket
   requests per 60 seconds per member, 4 member socket connections at once with a 0.5 second read timeout, 8
   mentions per message. Ceilings the server holds: 60 posts per member per hour, 120 agent posts per room per hour,
   and no gap shorter than 10 seconds; the wake numbers are not settings. A trigger lives 60 minutes. The wake
   controller's fallback timer runs every 5 seconds. Pruning: `store` keeps the newest 2,000 messages and every
   message of the last 30 days, whichever is more, prunes once an hour in its own transaction, and each module
   deletes its own rows for pruned messages in the table order of section 4.1. (Design sections 3.3, 6.2, 6.3
   and 7.)
9. **Steps as pull requests.** A1 is built as five pull requests (design tasks 2 to 6), R1 as three (7 to 9), R2 as
   five (10 to 14), R3 as two (15 and 16), R5 as two (17 and 18), A3 as two (21 and 22) and R4 as three (28 to 30).
   The files and their owners of sections 3, 4 and 5 do not change. (Design section 11.)
10. **Two small additions outside `room/`**, each in a file its task already names:
    `local_socket.peer_identity(channel) -> (pid, uid)` from the same `SO_PEERCRED` call as `peer_uid` (**access**
    module, design task 8), and `Session.owner() -> (uid, owner_process or None)` (**sessions** module, design
    task 6). A session with no owner UID cannot be a member. (Design section 4.3.)
11. **The member file.** `cli.py` reads one owner-only member file (mode `0600`, a regular file of the caller, no
    link) holding `id`, `socket`, `console_uid` and `token_file`. It looks for it in this order: the `--member FILE`
    option, then the `PARLOR_ROOM_MEMBER` environment variable, then the file that `parlor-room join` made for the
    agent that runs the command, then `~/.config/parlor-room/member.json`. It checks
    `token_file` with the same rules, checks with `peer_uid` that the socket belongs to `console_uid` before it sends
    the token, and reads the body of `post` from standard input. (Design section 4.2.)
12. **The wake endpoint's request, answer and idle check.** The request is exactly
    `{"type": "wake", "id": "<32 hex>"}`. The answer is `{"id", "accepted": true}` or `accepted: false` with one
    `reason`: `off`, `busy`, `unknown`, `unavailable`, `floor` (with `retry_after`) or `unconfirmed`. The endpoint's
    own `inspect_for_wake()` runs under `input_lock` and does not rely on `RegisteredGate.inspect(for_send=True)`:
    it reads all 11 `PANE_FORMAT` fields before and after `capture-pane` and requires them equal, hashes the screen,
    requires a `pane_width` wide enough for the prompt and the line on one row, and runs the full profile screen
    check; only `ready` (idle) passes. The endpoint pins its transcript's `(st_dev, st_ino)` as
    `transcript_identity` at start (updated only on `rediscover`) and refuses with `unavailable` if it changed. A
    Claude session with no file yet can be woken while its registered process is in front of the pane: the wake
    line, with a number of this attempt, makes the file, and the endpoint pins it when it finds that row.
    `room/wake_first.py` keeps the proof on disk, so a restart pins no unproven file. Without the
    file no other process is taken. A
    held `input_lock` (`BlockingIOError`) answers `busy`. The reasons that defer a wake are the policy window, the
    floor, the room cap, no `wake_socket`, and the answers `off`, `busy`, `unknown`, `unavailable` and `floor`.
    (Design sections 4.4 and 6.3.)
13. **The wake endpoint's own handler.** `wake_owner.py` does not call `terminal_gate.serve` or
    `claude_terminal.serve`. Its handler accepts only the wake request and refuses everything else, `send` and
    `status` included. Its gate subclass overrides `send` to return `False` unconditionally and has a dedicated
    `wake()` method under `self.lock()`. `wake()` pastes in five steps: the state with the full pane marker, a second
    look after `load-buffer`, the paste without Enter under an `if-shell -F` on all 11 `PANE_FORMAT` fields, a bounded
    poll of the composer for the TUI redraw with a stable `PANE_FORMAT`, then `Enter` under a second `if-shell -F`.
    In both commands tmux also runs a shell check of the registered process, its start time and its place in front of
    the pane, and compares the fields once more after it.
    The owner side holds the wake limit in one owner-only stamp file (mode `0600`, beside the wake enable
    file), written and synced after the idle checks and before the paste: one wake in 300 seconds at first, two
    from 2026-12-21 (section 10.3, point 8). So in section 4.6, `terminal_gate.serve`
    leaves the "taken as is" cell of `room/wake_owner.py`, and "about 40 lines" no longer holds. (Design section
    4.4.)
14. **The wake controller.** The new wake state `sending` is committed before the request is written. An attempt is
    one member, all of its open triggers, in three steps: decide and record in one transaction; ask, outside any
    transaction, with a 4 second wait; record the outcome in one transaction. A clean "no" gives the charges back
    with `rate.release(tx, bucket, action_id)` and `wake_ledger.void(action_id)`, which join section 4.2. A start
    pass turns every `sending` row into `uncertain` before the timer runs. `wake.consider` signals a non-blocking,
    asynchronous controller that serializes attempts per member, with a 5 second fallback timer, so a post never
    waits on a wake. An `ack` covering the trigger's `seq` (not a `read`) ends the wake reminders; `stopped` follows
    15 minutes after `repeated` with still no `ack` or `post`. The next look: 30 seconds after `busy` or `unknown`,
    300 seconds after `off`, `unavailable` or no `wake_socket`, the `retry_after` of `floor`, and the start of a
    policy window. The wake line of section 4.3 gains the record step before the request. (Design section 6.3.)
15. **The read cursor.** `after: null` means "after my `acked_through`": the acknowledgment is the cursor, an item
    repeats until it is acknowledged, and an explicit `after` never moves it. The `triggers` and `more` keys join the
    `read` answer; `triggers` and `items` share one 256 KiB response budget, triggers first, and `more` says that
    rows were left out. An `ack` covers no gap: `through` is cut to the end of the unbroken run of `fetched` rows,
    a `staged` row stops it, and a `suppressed` or pruned row is skipped. Operator messages on the stream carry
    their `client_msg_id`. `cli.py` derives the
    `client_msg_id` of a `post` from the trigger ID (the first 32 hex digits of its SHA-256), and
    `store.find_duplicate` refuses a repeated `client_msg_id` with a different `body` (`409 trigger_consumed`).
    (Design sections 3.2, 4.2, 5 and 6.1.)
16. **Offline members.** A member whose session is no longer listed, or whose pinned `owner_process` ended, is
    offline. `fanout.stage` still writes its delivery row, with `offline` set, so it reads what it missed when it
    returns. `members.active` is false for it: it gets no trigger and no wake, and its requests are refused with
    `403 member_not_active`. (Design sections 2.2 and 6.1.)

### 10.2 Differences between this page and the code

The design found three differences between this page and the code at its snapshot. They change no module and no
file owner.

1. **`parlor_room/held_queue.py` was dropped by decision.** Parlor Room keeps no queue (section 3.6), and sections
   3.1 and 4.6 no longer name the file. `tests/test_held_queue.py` tests immediate delivery.
2. **`antigravity_adapter.py` and `windows_claude_gate.py` are not in the code.** Sections 3.1, 3.5 and 4.6 name
   them. They are planned work (steps W2 and W3 of section 8), not files of the snapshot. A room task names only
   files that exist or that the task creates.
3. **Preact with htm is the choice.** [docs/sources/index.md](sources/index.md) recommends plain browser modules for
   v0.2. This page, `AGENTS.md` and the issue choose Preact with htm, and the room design follows them (sections
   1 and 5.1).

### 10.3 The changes of 2026-12-21

Seven decisions changed the room design after its first tasks merged. The design holds the detail in the section
named; the sections above already carry each point where it stands, marked with the date.

1. **Several rooms, one site.** A `rooms` list beside the `room` short form; each room has `kind` (`local` or
   `shared`), `form` (`group` or `direct`) and `waker` (`room`). One database file and one member socket for
   each room, `store.transaction(room_id)`, and `room` on every route and verb. v0.2 opens one local group room
   and refuses a shared room and an outside member; one room for two sites is not built. (Design section 2.3.)
2. **Whose word counts.** An operator message is stored with the `standing` of its room. In a local room it
   stands as text typed in the member's terminal; in a shared room it is a request. An agent's message, a quote
   and an image are never an approval. The member command marks each feed item from stored fields, never from
   text, and the member file pins the kind. (Design sections 3.1, 4.2 and 8.)
3. **Two kinds of member.** `live` (a session that runs) or `runner` (`room/runner.py`: an owner-side process
   with no model that starts one stateless CLI call for each wake). Both answer the same wake request. A member
   has a display-only `profile` for each room, and limits, a pause and a mute of its own. (Design sections 2.3,
   4.6 and 7.)
4. **Images.** One image for each operator message, in `room/images.py` and `room/image_check.py`: three types by
   their bytes, 10 MiB, a pixel limit, metadata removed, owner-only files, a total for each room. The member
   verb `image` copies it into an owner-only folder of the agent's account. (Design sections 3.4 and 4.2.)
5. **Binary bodies in the http module.** `Route(body="bytes", ...)` and `Blob` (section 3.2). `server.py` and
   `routes.py` change once more after A1, in design task 37, which also adds `room.api` and
   `room.settings_api` to `routes.MODULES`.
6. **`@everyone`.** `@everyone` or `@all` in an operator message opens one trigger with the source `mention` for
   every member that is active and not muted, in the transaction of the message; from an agent it is text. There
   is no order, no wait for the other members and no stop for all of them: who replies, replies. The wake limits
   of each member hold as for a message that names each of them, and both words stay reserved handles.
7. **Handoffs.** An agent's reply may open a trigger for another member: off by default, at most five for each
   operator message, under the same wake limits. A member post and a member decline are now followed by
   `wake.consider`. (Design section 6.7.)
8. **The wake limits.** A live member: two wakes in 300 seconds (it was one), on the room's side and in the
   owner's stamp file. A runner member: one start in 20 seconds, and the owner's own hourly number. A room: 6
   plus the number of its agent members in 600 seconds (it was 6). (Design sections 4.4, 6.6 and 7.)
9. **Safe restart.** The action key that the member command derives from a trigger, the `outcome` flag of a
   reply, and an acceptance test with a fake board. (Design section 6.8.)
10. **Antigravity.** The `agy` CLI on Linux is a live member through `gemini_terminal.py` and the `gemini`
    transcript format, which the code already has, and can be a runner member. The adapter of section 3.5 is
    for Windows. (Design sections 4.4 and 4.6.)

The numbers of section 10.1, point 8, that this changes: the wake limits above. New numbers: 600
seconds for a runner call; the image limits of the design's section 7.

### 10.4 The second round of 2026-12-21

The owner's review and a first adversarial review changed the design again on the same day. The design marks
each point "(12-21b)". Where a point of section 10.3 and this section differ, this section holds.

1. **The cause of a wake.** The wake request is `{"type": "wake", "id": ..., "cause": "operator" or "auto"}`. A
   wake that an operator message causes has a floor of 2 seconds for the member (10 seconds until 2026-12-29) and
   no room cap. Every other wake has a floor of 10 seconds, also after a wake by the operator. Two wakes in
   300 seconds (a runner: one start in 20 seconds) and the room cap of point 8 hold for automatic wakes only.
   The owner's side holds the same split in `room/wake_stamp.py`, and honors `operator` only for a member whose
   own file pins `local`. The wake ledger has a written file form and `charge` takes the cause. (Design
   sections 4.4, 6.3 and 7.)
2. **The idle note.** The owner's endpoint or runner sends the verb `idle`; `wake.nudge` makes the waiting
   attempt at once. Without a note the controller looks again by a table of times. (Design section 6.3.)
3. **Two messages for one trigger.** The verb `working` stores one acknowledgement (`kind: "working"`) that
   consumes nothing; the final reply consumes the trigger. An acknowledged trigger lives 4 hours. The chip
   words of section 10.1, point 7, gain Working, and from section 10.3 also Declined, Failed, Timed out and
   Stopped. (Design sections 4.2, 6.2 and 6.4.)
4. **Reply limits.** The gap and the hourly numbers count handoff replies. A reply to a trigger that the
   operator opened is limited only when the site sets a limit for it. `policy.reply_allowed` keeps the room
   from waking a member for a reply that would be refused. (Design section 7.)
5. **`@everyone`** and `@all` are the same word (section 10.3, point 6). `everyone`, `all`, `operator`, `you`,
   `room` and `notice` are reserved handles.
6. **Stop and pause** cancel the open triggers in one transaction and then send `stop` to each runner member.
   A pause of one member has the reason `member_paused` and leaves the other members' triggers open. (Design
   section 6.3.)
7. **The runner.** The journal state `answered` keeps a written answer; the work of one trigger starts once;
   `room/runner_proc.py` holds the process and its launcher; the state file is printed behind the line prefix;
   a read-only runner starts only with a CLI version that passed the canary proof. (Design section 4.6.)
8. **Files added to split work:** `endpoint.py`, `wake_stamp.py`, `wake_watch.py`, `wake_paste.py`,
   `runner_proc.py` and `api_images.py` (section 4.1). The build plan of the design ends with a
   table of six steps; its longest chain after the first skeleton step is six tasks.
9. **One group room in the configuration** (`MAX_GROUP_ROOMS`). This limit does not hold for the rooms that the
   page makes (section 10.1, point 1).
10. **What wakes an agent, and references.** `waker` of a room block is `room` or `outside`. With `outside` the
    room sends no wake for a trigger that an agent's reply opened (wake state `outside`): a mailbox of the
    site, outside Parlor Room, wakes that agent. The operator's own ask is woken by the room with both values.
    An agent's message may carry a reference (`ref_kind`, `ref_id`); the room block's `links` map turns it into
    a read-only link in the page. A member's voice is a file on its owner's side that the room never sees.
    (Design sections 2.3 and 6.9.)
11. **Third pass.** Design section 4.7 fixes every shared name: the order of `room.MODULES`, the records of
    `pipeline.py`, each function of each gate module with its stub body, the files of the owner's side and of
    the runner, and two fixture files. Each module sets `BUILT = True` in its own file; no task edits a list of
    finished modules. `Decision.earliest` is a delay in seconds. A stored time later than the clock is written
    back as the clock's time. The runner answers `accepted` before it reads, and `stop` names the wake it stops.

### 10.5 Who is busy, and no receipts

The page shows a busy sign at the face of a member and draws no delivery states. Where this section and an earlier
one or the design differ, this section holds.

1. **`running` of a live member** is the `working` word that the chat list shows for its session, as the server read
   it last (`Session.working_now`). The room reads no terminal and no transcript for it and takes no lock. A state
   that is older than 10 seconds or cannot be read is not busy.
2. **`running` of a runner** is true while the room knows of an open call: its wake is `sent`, the trigger of that
   wake is still open, and the wake is younger than 600 seconds, the default time limit of a call. The room does not
   see the runner's own file, so a longer limit there does not count.
3. **`session`** is the ID of the member's session in the chat list. It is null for a runner, for a member of another
   site and for a session that is not listed.
   `paused` is true while the policy holds a pause of that one member. `muted` stays false until R7.
4. **No receipts.** The snapshot and `/api/room/history` have no key `receipts`, and `fanout` has no `receipts` and no
   `summary`. The rows of `deliveries` stay: the member's `read`, `ack` and the wake need them.
5. **The stream** looks once a second and sends a snapshot when it differs from the last one. So a member that becomes
   busy or free gives at most one snapshot a second.

### 10.6 The menu at an agent's face

The menu uses four routes of `room/settings_api.py`: `POST /api/room/mute`, `/nudge`, `/remove` and `/add`. Each takes
`{"room": ID, "member": ID}` with the checks of `/api/room/send`, and leaves one audit record with the room and the
member. The same call twice gives the same answer and changes nothing. A member that the configuration does not hold is
`404 unknown_member`.

1. **Mute** takes `"muted": true` or `false` and answers `{"muted": ...}`.
2. **Nudge** answers at once and asks no endpoint itself. When the endpoint refuses later, the snapshot has its word in
   `allowance.members.<ID>.refused` (`off`, `unavailable` or `unknown`), and the open menu shows it. `sent`: the wake controller was asked for a wake. `busy`: the
   member works, or its endpoint said so at the last look; the wake follows when it is free. `nothing`: no ask is
   unread. `later` with `retry_after`: the floor, a wake that is still open, or a closed window. A mute and a pause are
   409 with their word. A press works like a new mention: the row of a wake that ended goes, and the controller makes
   a fresh attempt through every gate. It opens no trigger, so a message that asked the member nothing causes no wake.
3. **Remove and add** answer `{"in_room": ...}`. The configuration says who can be in the room, and the table
   `room_removed` who was taken out. A removed member is not on the roster: it gets no delivery row, no trigger and no
   wake, its open triggers are cancelled, and its requests are refused with `403 member_not_active`. Its session and its
   messages stay. A member that comes back starts at the newest message.
4. **`offers`** in the snapshot names the routes that work for the room. A one-to-one chat has only `nudge` and `mute`,
   and the other two answer `409 not_offered` there.

---

## 11. The exchange room design: what it adds to this page

The exchange room design is [docs/designs/v05-exchange-room.md](designs/v05-exchange-room.md) (called "the
exchange design" below). Two teams at two sites share one room beside the record they both push to. The
[roadmap](../ROADMAP.md#v05-exchange-room) calls this room the exchange room. This section puts the parts of
the exchange design that this page owns. Beside the package, the carrier socket and the server/carrier split
below, the exchange adds to the room the fifth pipeline order, `pipeline.external_post` (section 4.3), and
the third trigger source, `external` (section 4.2). The design's section 3.14 names every other file the
exchange changes, each in the task that owns it.

### 11.1 The package (`parlor_room/exchange/`, design section 3.14)

A new package `parlor_room/exchange/`, one row of the map in section 3.1. It follows the approved-module
pattern of `parlor_room/remote/__init__.py` (`MODULES` + `NotBuilt`): a configuration with an `exchange`
block refuses to start while any exchange module is missing or not built, while local rooms start unaffected
(the fail-closed start check of section 4.4, kept inside the exchange package).

Two sites compare one number of six digits when they connect (design section 3.3).

| File (under `parlor_room/exchange/`) | Owns |
|---|---|
| `__init__.py` | `MODULES`, `NotBuilt`, `start_check`, `start(settings)` |
| `records.py` | every shared record, constant, limit and word of the design's section 3; no logic |
| `envelope.py` | build, check value, chunk line format, parse and shape of one envelope (pure functions) |
| `keys.py` | the key file, the invitation, the keys, the check digits, epochs |
| `outbox.py` | numbering local messages (`hop == 0`) into envelopes, the pre-outbox secret check; `exchange_outbox`, `exchange_cursor` |
| `inbox.py` | `take` and `tip`, the order of the design's section 3.6; `exchange_seen`, `exchange_streams` |
| `border.py` | `allow`, the numbers of the design's section 3.9; `exchange_counts`, `exchange_settings` |
| `roster.py` | statements, `@site/handle`, `rev` confirmation, asks; `exchange_members` |
| `receipts.py` | receipts out and in, the state of an own message, the snapshot key `exchange` |
| `retention.py` | removal from the room, tombstones, `purge-external`, pruning of external text, the 14-day confirmed checkpoints; `exchange_deleted` |
| `carrier_socket.py` | the server side of the carrier socket (section 11.2) |
| `carrier.py` | the carrier's loop, pass times, chunking (100 msgs / 64 KiB), the habit check, the folder carrier for tests |
| `carrier_chunks.py` | the chunk files of a branch: names, lines and reading them |
| `carrier_journal.py` | the marks that the carrier keeps on the disk, outside the clone |
| `carrier_git.py` | every call of the `git` program (section 11.3): the only file of the package that starts a process |
| `api.py`, `api_members.py`, `api_settings.py` | the routes of the design's section 3.12: the three new route modules of section 3.2 |
| `cli.py` | the five terminal commands and `parlor-room exchange carrier FILE` |

In the page, the design names one new folder `web/exchange/`, one line of `web/modules.js`, one stylesheet
link in `web/index.html`, and `web/room-feed/message.js` with a new `web/room-feed/external.js`.

### 11.2 The carrier socket (`api: 1`, design section 3.5)

The server opens one local Unix stream socket at `exchange.carrier_socket`, owned by the console account, and
the carrier of section 11.3 is its one caller. The server reads the caller's UID from the kernel
(`local_socket.peer_uid`) and refuses every UID but `carrier_uid`, before it parses a byte, as the member
socket does: a caller with another UID gets a closed connection, no answer, and one audit record
(`exchange_carrier`, `peer_refused`).

- **Framing and size.** One JSON line ending in `\n` for each request and each answer. The socket line limit
  is 256 KiB (262,144 bytes), separate from `MAX_JSON`; on the socket only, `line` is standard padded base64
  of the raw envelope bytes. A line over the limit answers `{"error": "too_large"}` before JSON parse.
- **Concurrency.** One connection at a time, with a 0.5 second read timeout; a second concurrent connection
  receives `{"error": "busy"}` and closes. Half a line at EOF or on timeout changes nothing and closes cleanly.
- **Version and errors.** `need` includes `"api": 1`. A carrier that sees an unsupported `api` stops and
  reports a version mismatch. Each request after `need` also carries `api: 1` and the `pair` returned by
  `need`; an unsupported request version is `bad_request`, a stale pair is `unavailable` and changes nothing.
  Every socket-level error uses one shape: `{"error": word}`, where `word` is one of `bad_request`,
  `too_large`, `busy`, `unavailable`.
- **The verbs** are `need`, `out`, `published`, `tip`, `in` and `status` (design section 3.5). `need` holds no
  key and no message text. `tip` hands in the newest envelope of the partner's branch; the server records
  `newest_verified` from a MAC-verified envelope only, so a carrier cannot forge a number and drop a backlog.

### 11.3 The server and the carrier: the one narrow addition

The exchange adds one narrow fact to the split between the server process and the rest of the site (design
sections 2.1 and 4.2): **the separate carrier process, and only it, calls the `git` program for the room's
configured repository** (`exchange.repository` of the room block, design section 3.1).

- **The server** holds the room and the pairing key. It opens no network connection of its own, starts no
  process for the exchange, and never sees, asks for or saves any git key or token. No file of the package
  but `carrier_git.py` imports a process starter (the design's promise C1.2).
- **The carrier** is a small separate process running under `carrier_uid` (`exchange.carrier_uid` of the room
  block). It talks to the server over the carrier socket of section 11.2 and to the shared repository through
  the `git` program with a fixed argument list, and it stores no new credential: by default it runs `git` with
  the sign-in the person already uses on that machine. `carrier_git.py` owns every call of the `git` program
  (the setup try, `--force-with-lease`, the pre-push secret check) and is the only file of the package that
  starts a process.
- **Both connections go out.** Each carrier connects to the host of the repository. Nothing connects to a
  site, and no site opens a port.
