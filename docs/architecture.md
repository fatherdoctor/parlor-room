# Parlor Room architecture: v0.2

This page is the design of version 0.2 (the shared room). It says which modules the product has, how they meet, and
which files each module owns. The [roadmap](../ROADMAP.md) says what each version delivers; this page says where the
work goes. A change that needs a module, an interface or a file owner that is not here changes this page first, in
its own pull request (see [CONTRIBUTING.md](../CONTRIBUTING.md#work-from-the-plan)).

All paths are relative to the repository root.

**What this design keeps.** Every safety rule of the room stays as the room's rules state it: an agent's message never
wakes another agent, one automatic reply per trigger, fail closed when a check cannot run, and no message to a
person. This design only says which module holds each rule and which files each module owns.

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
| **http** | `server.py`, `routes.py` (new), `assets.py` (new) | the HTTP server, headers, the Host, Origin and cookie checks, the static files, the dispatch to a route, the audit line of each write; frozen after A1 |
| **sessions** | `sessions.py` (new: `Session` and `Settings`, moved from `server.py`), `sessions_api.py` (new), `held_queue.py`, `snapshot.py` | the one-to-one session model, `/api/sessions`, `/api/events`, `/api/history`, `/api/send`, `/api/control` |
| **adapters** | `claude_terminal.py`, `codex_adapter.py`, `codex_read_bridge.py`, `gemini_terminal.py`, `antigravity_adapter.py` (new), `windows_claude_gate.py` (new), `terminal_gate.py`, `terminal_owner.py`, `terminal_readiness.py`, `transcript.py` | one provider's input and transcript |
| **approvals** | `approvals_api.py` (new), `claude_permission.py` (new), `gemini_prompts.py` (new), `messages.py` | `/api/decision`, the route of a permission request to its session, text checks |
| **access** | `access.py`, `audit.py`, `local_socket.py`, `windows_pipe.py` (new) | devices, the cookie, the action log, local peer identity verification |
| **settings** | `site_config.py`, `config_store.py`, `first_setup.py`, `registry.py`, `settings_api.py` (new) | site and session settings, preview, revision check, rollback |
| **room** | `room/` (new package, section 4) | the shared room |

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
  fields, or none). A stream route returns `Stream(generator)`.
- `server.py` runs its checks first, as in v0.1: Host, Origin on a write, body size, cookie. Only then does it call
  the handler. A handler cannot skip a check, because it never sees a request that failed one. `/api/enroll` stays
  the one route without a cookie, and it stays in `server.py`.
- `routes.py` builds the table from a fixed tuple of modules: `sessions_api`, `approvals_api`, `settings_api`,
  `room.api`, `room.settings_api`. A path that two modules name stops the start with an error.
- The module tuple changes only with a change to this page.

### 3.3 Interface: static files (`assets.py`)

- At start, `assets.py` lists the packaged `web/` folder (two levels deep) and builds `{route: (file, content type)}`
  for the extensions `.html`, `.js`, `.css`, `.webmanifest` and `.png`. `/` maps to `index.html`.
- A request path is only a key of that table. No request text is joined to a file path. A link, a dot file or a name
  outside `[A-Za-z0-9._-]` is left out of the table.
- `pyproject.toml` gains the `parlor_room.room` package and the `web/*/*` patterns.

### 3.4 Interface: the action log (`audit.py`)

`audit(action, result, **fields)`. `audit.py` holds the allow-list of field names: `session_id`, `room_id`,
`member_id`, `correlation_id`, `code`, `duration_ms`, `count`. A field outside the list raises in tests and is
dropped in service. No field carries message text, a cookie, a key or a link. The access module owns the list and
the format. Every other module only calls `audit`.

### 3.5 Windows host support, Antigravity adapter, and Windows Claude Code CLI gate (v0.1 extension)

Windows hosts lack POSIX `AF_UNIX` `SO_PEERCRED`, `fcntl.flock`, `O_NOFOLLOW`, `os.geteuid()`, `/proc`, and `tmux`.
Adding Windows support keeps the Linux code paths unchanged and stays strictly on the Python standard library.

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
    time, user SID) and prompt readiness through the Win32 console interface (`ReadConsoleOutputCharacterW` /
    `WriteConsoleInputW` or equivalent host console gate, failing closed on attached modal prompts), and submits at
    most one line under an exclusive lock. Interactive terminal approvals stay in the terminal.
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
| Idle / state check | Before every delivery, the gate checks owner process identity (`PID`, start time, user SID), generation token, bound transcript identity, and live idle/prompt readiness (`unavailable`, `unknown`, `busy` without verified queue, or `off` fail closed). |
| One message | Acquires an exclusive non-blocking file lock, validates one bounded JSON request (`MAX_JSON`, `validate_message`), consumes any one-shot ticket, and dispatches at most one submission. |
| Receipt checked | Records transcript byte offset and UTC timestamp before dispatch, then tails only newly appended lines (`MAX_TRANSCRIPT_DELTA`) for exact text and timestamp match before answering `accepted: true`. |
| No blind retry | Any timeout or unclear send outcome returns `{accepted: false, reason: "unconfirmed"}`, logs a payload-free audit record (`gate_send`), keeps the passive watch bounded (`LATE_RECEIPT_SECONDS`), and never replays automatically. |

---

## 4. The room package (`parlor_room/room/`)

### 4.1 Modules, files and tables

| Module file | Owns | Tables it creates | Step |
|---|---|---|---|
| `pipeline.py` | the order of the gates for an operator post, a member post and a wake (section 4.3) | none | A1; frozen after |
| `store.py` | the database file, the transaction, messages, duplicate posts, pages, pruning | `messages`, `schema_versions` | R1 |
| `rate.py` | one rolling-window counter that other modules charge | `rate_buckets` | R1 |
| `members.py` | the member socket, the identity of a caller (peer uid, session token, process ancestry), the verb table | none | R1 |
| `api.py` | `/api/room/events`, `/api/room/history`, `/api/room/send` for the operator | none | R1 |
| `fanout.py` | one delivery row per member per message, the member feed, `ack`, the receipt summary | `deliveries` | R2 |
| `triggers.py` | a reply trigger: open, attach, consume once, cancel, expire | `reply_triggers` | R2 |
| `wake_owner.py` | the owner-side wake endpoint that runs as each member's own user | none | R2 |
| `cli.py` | the member command (`read`, `ack`, `post`) | none | R2 |
| `mentions.py` | the mention parser (a pure function) | none | R3 |
| `wake.py` | the wake controller: the 300-second floor, the room wake cap, one repeat after 30 minutes, then warn and stop, the fixed banner | `wake_state` | R3 |
| `wake_ledger.py` | the wake ledger, a file that other wake sources on the same host can share | none (a file) | R3 |
| `policy.py` | the preset, the active window, the reply caps, the policy revision | `room_policy` | R5 |
| `settings_api.py` | `GET` and `POST /api/room/settings`: sections, preview, apply with a revision check | none | R5 |
| `mutes.py` | mutes: scope, time, the suppressed count, the settings section for mutes | `mutes` | R7 |

Each module creates its own tables with `ensure_schema(tx)` and keeps its own row in
`schema_versions(module, version)`, so a module changes its tables with no shared file. `store.py` calls each
module's `ensure_schema` in the order of the table above when it opens the database. A change that adds a column
edits only its own module.

### 4.2 Interfaces between room modules

Every call that reads or writes the database takes the open transaction `tx` from `store.transaction()`
(`BEGIN IMMEDIATE`). A module never opens its own connection.

| Call | Meaning | Refusal it may raise |
|---|---|---|
| `store.find_duplicate(tx, sender_id, client_msg_id) -> Stored or None` | the earlier copy of a repeated post | none |
| `store.append(tx, message) -> Stored(seq, msg_id)` | write one message | `422 invalid_message` |
| `store.page(tx, before_seq, limit)`, `store.latest(tx, limit)` | read messages in order | none |
| `rate.charge(tx, bucket, action_id, limit, window_s) -> bool` | count one action once; false when the window is full | none |
| `members.principal(connection) -> Principal(member_id, role, site)` | who the caller is, from the socket, never from the payload | `403 member_auth_refused` |
| `members.active(tx, member_id) -> bool` | the member is on the roster now | none |
| `mentions.parse(body, roster) -> [member_id]` | the members a message names; quotes, edits, code and a member's own mention name nobody | none |
| `fanout.stage(tx, stored, sender) -> [Delivery]` | one row per other member; asks `mutes.hides`; for an operator mention asks `triggers.open` | none |
| `fanout.feed(tx, member_id, after_seq, limit)`, `fanout.ack(tx, member_id, through_seq)` | the member's read and acknowledgment | none |
| `fanout.receipts(tx, since_seq) -> dict` | the receipt summary for the browser | none |
| `triggers.open(tx, member_id, trigger_seq, source_sender_id) -> trigger_id` | one open trigger per member per mention | none |
| `triggers.consume(tx, trigger_id, member_id, client_msg_id)` | use a trigger once | `409 trigger_consumed`, `trigger_cancelled`, `trigger_expired` |
| `triggers.cancel(tx, where, reason)` | cancel open triggers (pause, mute, member removed) | none |
| `policy.healthy(tx)`, `mutes.healthy(tx)`, `triggers.healthy(tx)`, `rate.healthy(tx)` | the module can read its state | the pipeline turns false into `503 policy_unavailable` |
| `policy.gate_pause(tx, ctx)`, `policy.gate_window(tx, ctx)`, `policy.gate_budget(tx, ctx)` | the three policy gates of a member post, one call each | `409 room_paused`; `409 outside_active_window`; `429 reply_rate_limited` |
| `policy.allows_wake(tx, ctx) -> Decision` | pause, window, schedule for a wake | none (a decision, with the earliest time) |
| `mutes.hides(tx, member_id, message) -> bool` | the member does not get this message | none |
| `mutes.blocks_post(tx, ctx)` | a mute stops this post | `403 muted` |
| `wake.consider(msg_seq)` | after the commit: decide and send at most one wake per target | none (it records the state) |
| `<module>.summary(tx) -> dict or None` | the module's part of the stream snapshot (section 4.5) | none |
| `<module>.SECTION` | the module's part of the room settings: `describe(tx)`, `preview(tx, change)`, `apply(tx, change, revision)` | `409 stale_revision`, `422 invalid_setting` |

A refusal is one exception type, `Refusal(code, error, retry_after=None)`. `api.py` and `members.py` turn it into the
HTTP answer or the socket answer. The audit result is the `error` word.

### 4.3 The pipeline (`pipeline.py`): one fixed order

`pipeline.py` is the only place that knows the order. A module never calls another module's gate.

**Operator post** (`POST /api/room/send`), one transaction:
1. `store.find_duplicate`: a repeat returns the stored message and stops.
2. `rate.charge("human_post:<device owner>", 5 per 60 s)`: full gives `429` with `retry_after`.
3. `store.append`.
4. `fanout.stage` (which asks `mutes.hides`, `mentions.parse` and `triggers.open`).
5. Commit. Then `wake.consider(seq)` outside the transaction.

**Member post** (socket verb `post`), one transaction:
1. `store.find_duplicate`.
2. `policy.healthy`, `mutes.healthy`, `triggers.healthy`, `rate.healthy`: any false gives `503 policy_unavailable`.
3. `members.active`: false gives `403 member_not_active`.
4. `policy.gate_pause`.
5. `mutes.blocks_post`.
6. `policy.gate_window`.
7. `triggers.consume`, then `policy.gate_budget`. A refusal by the budget gate rolls the transaction back, so the
   trigger stays unused.
8. `store.append`, then `fanout.stage` with zero wakes. A member's message never opens a trigger: `fanout.stage`
   opens one only when `sender.role` is `operator`.
9. Commit. No call to `wake.consider`.

**Wake** (`wake.consider`), its own transaction per target: `policy.allows_wake`, `mutes.hides`, the `wake_ledger`
floor, `rate.charge("room_wake:<room>", 6 per 600 s)`, then one fixed banner to `wake_owner`. An uncertain send is
recorded and never sent again.

### 4.4 Stub rule (fail closed while the room is half built)

A1 writes each file of section 4.1 with its real signatures and these stub bodies:

| Stub | Body until its step merges |
|---|---|
| `fanout.stage`, `wake.consider` | do nothing (nothing is delivered, nothing wakes) |
| `triggers.open` | no trigger (so no wake and no reply can follow) |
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
| `receipts` | `fanout` | per message and member: the state word |
| `allowance`, `automation` | `wake` | wakes left in the window, the next wake time, a stop reason |
| `policy` | `policy` | preset, revision, next allowed reply, the window |
| `mute` | `mutes` | the active banner: scope, end time, suppressed count |
| `members` | `members` | the roster with labels and handles |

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
| **sessions** (`sessions.py`, `sessions_api.py`, `held_queue.py`, `snapshot.py`) | Parlor Room · `Session` and `Settings` (moved from `server.py` with no change), `held_queue.py`, `snapshot.py`, and the handler bodies of `/api/sessions`, `/api/events`, `/api/history`, `/api/send` and `/api/control` (moved) | none | assistant-ui · `message-queue.ts` (Dispatch ownership), for the claim of a held item when a message is sent while the agent is busy; OpenClaw · `chat-outbox-retry.ts` (Reconnect retry) and The Lounge · `MessageList.vue` (Older messages), when a change moves the cursor of `/api/events` or `/api/history` | the "send while busy" path only: it follows each provider's own input (the adapters), which no source has. |
| **adapters** (`antigravity_adapter.py`, `windows_claude_gate.py`, plus the eight existing files of section 3.1) | every existing file on Linux; `transcript.py` (`claude_*` and Antigravity JSONL parsers) and [`NOTICE`](../NOTICE) | `transcript.py` (extends JSONL parsing cleanly) | none in v0.2. AgentWebUI · `acp.py` (Explicit ACP start) and nanobot · `test_v1_stdio.py` (ACP session isolation) are for the ACP start, which is not in v0.2 (section 9) | the input and transcript changes of v0.1 Windows/v0.2: [docs/sources](sources/index.md) states that terminal gates and transcript readers stay host-local, and no listed project covers Windows console input gates or Antigravity transcripts. |
| **approvals** (`approvals_api.py`, `claude_permission.py`, `gemini_prompts.py`, `messages.py`) | Parlor Room · `messages.py`, and the `/api/decision` handler with its checks (moved from `server.py`) | none | OpenClaw · `exec-approval.ts` (Resolve once): one stored decision per request ID, and a late or repeated decision gets the stored result | `claude_permission.py` and `gemini_prompts.py`: each reads its provider's own permission prompt. No source reads a prompt from a terminal session. |
| **access** (`access.py`, `audit.py`, `local_socket.py`, `windows_pipe.py`) | Parlor Room · `access.py` and `local_socket.py` on POSIX | none | Zulip · `users.py` (Role changes): a record holds the actor, the subject, the time and the outcome, and no message text. OpenClaw · `approval-history-row.tsx` (Outcome labels): the result word is separate from the cause. Both are for the action history | `audit.py` allow-list (section 3.4) and `windows_pipe.py` (`ctypes` Win32 Named Pipe ACL + `GetNamedPipeClientProcessId` token SID verification; no project in `docs/sources` handles stdlib Windows kernel peer authentication). |
| **settings** (`site_config.py`, `config_store.py`, `first_setup.py`, `registry.py`, `settings_api.py`) | Parlor Room · `config_store.py` (`validated`, `save_config`, `write_atomic`, `restore_last_good`), `site_config.py`, `first_setup.py`, `registry.py` | none | Hugging Face Chat UI · `settingsValidation.ts` (Settings validation): one validation for preview and apply. OpenClaw · `view-diff.ts` (Settings preview): limits on the comparison, and no apply after an incomplete preview. Zulip · `users.py` (Role changes) | `settings_api.py`: routes over the functions of `config_store.py`. The revision check is Parlor Room's own answer (`409 stale_revision`). |
| `room/pipeline.py` | none | none | none | all of it: the gate order is the room's own publication rule. No source has these gates. |
| `room/store.py` | Python's `sqlite3` (standard library) | none | The Lounge · `MessageList.vue` (Older messages): the cursor is the oldest message the view holds, and a repeated ID is dropped | the tables, the transaction and the pruning: the room's rules fix them. The Zulip store needs Django. |
| `room/rate.py` | none | none | Zulip · `rate_limiter.py` (Retry information): the answer holds the remaining count and the wait | the rolling window in the caller's transaction: Zulip's counter needs its own backend and cannot join a SQLite transaction. |
| `room/members.py` | Parlor Room · `local_socket.peer_uid`, `terminal_owner.process_identity` and `terminal_owner.read_registration` (imported, not copied) | none | none: no source identifies a caller by its local socket peer. Zulip · `mention.py` (Sender authorization) is for a later version | the verb table and the session-token check. |
| `room/api.py` | Parlor Room · the stream writer of `server.py` and `Refusal` of this design | Parlor Room · the handlers of `sessions_api.py` (events, history, send) as the model of the three room routes | The Lounge · `MessageList.vue` (Older messages), for `/api/room/history` | nothing else. |
| `room/fanout.py` | none | none | Zulip · `read_receipts.py` (Reader privacy): the query leaves out the author, inactive members and both directions of a mute, and delivery, read and acceptance stay separate. big-AGI · `beam.gather.inputs.ts` (Pending responses): a count of members still pending | the delivery rows, their state words and `ack`: the sources index says that no single example covers Parlor Room's delivery rules. Zulip's query needs Django. |
| `room/triggers.py` | none | none | OpenClaw · `exec-approval.ts` (Resolve once): one use per ID, and a stale or expired use gets the recorded result. assistant-ui · `message-queue.ts` (Dispatch ownership): take the item before the send, and put it back only in the same generation | all of it: "one reply per trigger" is the room's rule, and the consume runs in the room transaction. |
| `room/wake_owner.py` | Parlor Room · `terminal_owner.RegisteredGate`, `terminal_gate.serve` and `messages.validate_message` (imported) | none | none: no source wakes an agent in its terminal | the endpoint that takes only the fixed banner: about 40 lines over the gate. |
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
  vendor/             preact-htm.js
  core/               store.js  api.js  stream.js  slots.js  legacy-dom.js
  lib/                markdown.js  device-prefs.js  theme.js
  shell/  sessions/  messages/  composer/  approvals/  menu/  settings/
  room-feed/  room-controls/  room-mute/
```

Each module folder holds `index.js` (its entry: it registers its slots), its components, and one stylesheet named
after the folder.

| Module | Folder | Comes from (v0.1) | What it owns |
|---|---|---|---|
| **core** | `core/`, `lib/`, `vendor/`, `app.js`, `modules.js`, `index.html` | `app.js`, `ui-dom.js`, `ui-connection.js`, `markdown.js`, `device-prefs.js`, `theme.js` | the store, requests, the streams, the slots, the mount; frozen after A3 |
| **shell** | `shell/` | `layout.css`, `app.css`, the drawer part of `ui-sessions.js` | the header, the menu button, the drawer, the scrim, the main area that shows the active view |
| **sessions** | `sessions/` | the list part of `ui-sessions.js`, `sessions.css` | the chat list and its rows |
| **messages** | `messages/` | `ui-messages.js` (rows, earlier, copy, play), `transcript-view.js`, `messages.css`, `markdown.css` | a message row, times, row actions, delivery ticks |
| **composer** | `composer/` | `ui-composer.js`, `ui-queue.js`, `composer.css`, `queue.css` | the text box, Voice, Send, Send now, Queue, Stop, the held queue |
| **approvals** | `approvals/` | the approval part of `ui-messages.js` | permission cards and the decision |
| **menu** | `menu/` | the menu part of `ui-sessions.js`, `session-details.js` | the three-dot menu and its sections |
| **settings** | `settings/` | `ui-settings.js`, `settings.js`, `first-setup.js`, `settings.css` | Settings, This device, first setup |
| **room-feed** | `room-feed/` | new | the room view: feed, sender labels, delivery chip, mention picker, the room row in the chat list |
| **room-controls** | `room-controls/` | new | Reply controls, Participants, the room sections of the menu |
| **room-mute** | `room-mute/` | new | the Mute dialog, the banner, Active mutes |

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
| `menu:session`, `menu:room`, `menu:all` | menu | menu (status rows); room-controls (members, receipts, limits); room-mute (Mute) |
| `settings` | settings | settings; room-controls (Reply controls, Participants); room-mute (Active mutes) |
| `banner` | shell | room-mute |
| `composer-extra:room` | composer | room-feed (the mention picker) |

Two components are imported directly, because the room must look and act like a chat:
- `messages/row.js`: `MessageRow({ item, sender, chip })`. The room feed uses it for each message.
- `composer/box.js`: `ComposerBox({ viewId, kind, onSubmit, controls })`. The room view uses it with `kind: "room"`:
  no Stop, no Queue, no slash hints.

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
| C4 composer | R4 (`ComposerBox`), send while busy, delivery ticks |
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
| **composer** | AgentWebUI · `composer.js` (Composer height) | AgentWebUI · `composer.js` (Voice or Send); nanobot · `composer-draft.ts` (Draft ownership); assistant-ui · `primitive-predicates.ts` (Independent controls), for Send now and Stop; assistant-ui · `message-queue.ts` (Queued edits), for the held queue; Deep Chat · `pasteUtils.ts` (Literal paste); Alibaba ChatUI · `Composer/index.tsx` (Return to text) | assistant-ui · `message-queue.ts` (Dispatch ownership) | the phone layout of the action row (section 5.8): no source shows Send now, Stop and Send together. The native mid-turn send: it follows Parlor Room's adapters. |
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
| On a phone (360 px wide), the composer text area keeps most of the width in every state: idle, agent busy and sending. Extra actions (Send now, Stop) go in one row below the text or in a menu. They are never beside the text. | composer (C4 builds `ComposerBox`); room-feed for `kind: "room"` | `tests/test_composer_phone_width.js` (new in C4) |

The test loads `ComposerBox` in a 360 px wide page under each state and each `kind`. It fails when the text area is
narrower than 75 % of the composer's inner width. It also fails when the box of Send now or Stop overlaps the text
area's rows. "Most of the width" is 75 % here; C4 may raise the number and never lowers it. The v0.1 `composer.css`
puts the actions in a grid column beside the text, so C4 changes that layout. This is the one change of look that a
conversion makes.

A new outcome to avoid adds a row here in the same pull request, with its owner module.

---

## 6. Tests: one file per module

- A server module `x.py` has `tests/test_x.py` (a room module: `tests/test_room_x.py`). A browser module `x/` has
  `tests/test_x_*.js`.
- `tests/test_parlor_room.py` takes no new test. A1 moves only the imports it must. A change that needs a fixture from
  it copies the fixture into `tests/helpers.py` (new in A1) and imports it from there.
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
- **Server:** A1, then the room chain R1, R2, then R3, R5 and R7 in parallel. The action history, the permission
  prompts and the server part of "send while busy" run after A1, in parallel with the room.
- **Browser:** A2 after the v0.1 leftovers (or the v0.1 cut), then A3, then the conversions in parallel, then the
  feature work.

| Step | What it does | After |
|---|---|---|
| A1 | Server skeleton: route table, scanned page files, sessions out of `server.py`, audit fields, room stubs and pipeline, `notices/` folder | this design |
| A2 | Browser core 1: the store and one-way imports, no change in behavior | A1, the v0.1 leftovers (or the cut) |
| A3 | Browser core 2: vendored Preact and htm, module folders, slots, markup into modules, one stylesheet per module, stubs of the three room modules | A2 |
| C1 to C7 | Convert shell, sessions, messages (export `MessageRow`), composer and queue (export `ComposerBox`, the phone layout of section 5.8), menu, approvals (only when needed), settings | A3 |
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
   install a shorter name for it in its own deployment files; the product keeps no deployment word.
