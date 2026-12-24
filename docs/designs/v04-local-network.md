# v0.4 design: the console on one host, the agents on others

Issue #69 asks for the design of the [roadmap](../../ROADMAP.md#v04-local-network) version 0.4: the console
runs apart from the agent hosts on the same private network, each chat is enrolled on its own, and one host can be
removed without a change to the others. This page is the design. It contains no code. It ends with the build tasks,
one pull request each.

It builds on the v0.2 design in [architecture.md](../architecture.md), on the room design in
[card-171.md](card-171.md) and on the sign-in design in [card-172.md](card-172.md), and it keeps every rule of the
[security model](../security-model.md). Where this page says that something exists or is missing, it names the file
and the line of this checkout.

**Web access.** This design was written with web access. Section 6 marks each outside source "checked" (the page
was opened on 2026-12-21) or "from memory, not checked". No outside code ran, and no outside line is copied here.

**Three facts of the snapshot that shape the plan.**

1. **The v0.3 sign-in is designed and not built.** [`access.py`](../../parlor_room/access.py) still writes the
   version-1 record: one `enroll` digest and a list of `sessions` (`access.py:100`, `access.py:116`). It has no
   accounts. `routes.Device` holds an ID and `allowed()` and no role (`routes.py:41-51`), and `routes.py` has no
   `PERMISSIONS`. There is no `enroll_limit.py`, `access_api.py` or `mail.py` in `parlor_room/`. So each task below
   that needs a role says which task of card-172 it waits for.
2. **Every proof of today is a local proof.** A grant is checked by file owner and folder mode
   (`registry.py:131-133`, `registry.py:173-180`, `registry.py:183-194`), a gate and a wake endpoint by the kernel's
   peer UID (`transcript.py:712-716`, `room/endpoint.py:67`), a room member by peer UID, token and process ancestry
   (`room/members.py:219`, `room/members.py:238-296`). None of these crosses a network (section 4.2).
3. **The console can already serve TLS and filter client addresses.** `Settings` takes `certificate` and
   `private_key` (`sessions.py:191-197`), `server.py` wraps each connection (`server.py:576-579`), and
   `verify_request` admits only the configured client ranges (`server.py:168-170`). The standard library cannot
   make a certificate (section 4.4).

There is no `docs/interfaces/` folder in this checkout, so no listed shape is read or changed.

## 1. What a user can do after it, and what stays out

### 1.1 Words

| Word | Meaning |
|---|---|
| console | the Parlor Room process that serves the page (`parlor-room serve`) |
| agent host | another computer of the same site, on the same private network, where agent sessions run |
| connector | a small Parlor Room process on an agent host (`parlor-room connector run`). It runs as the account that owns the sessions, and it opens every connection itself |
| host record | what the console holds for one connector: a grant in the configuration and a key digest in a private state file |
| chat binding | the console's admission of one chat of one host record |
| chat code | a code that the console's terminal prints. It admits exactly one chat, works once and lives ten minutes |
| pin | the SHA-256 of the console's remote certificate in DER form, as 64 hex digits |

"Link" stays the word for `parlor-room link`, the owner's registration file (`registry.py:310`). The new connection
is "the remote connection", and its code lives in a new package `parlor_room/remote/`.

### 1.2 After v0.4

- An operator opens the page on the console and reads a chat that runs on another host. The chat list shows the
  host under the chat's name, and the three-dot menu shows the host, its trust word, the last contact and the chats
  it carries (roadmap, "What the three-dot menu shows").
- An owner of a session on an agent host enrolls one chat with one code. A second chat needs a second code.
- Where the console's grant for that host and the owner's own gate both allow it, an operator sends a message and
  stops a turn from the page. A message is never typed twice. A send whose outcome is not known shows as "Not
  confirmed" and stays so until a receipt arrives.
- A member of the v0.2 room can run on an agent host: a live session or a per-turn runner. It reads, posts and is
  woken under the same room rules.
- An owner of the site (the role of card-172) sees every host record in **Settings → Hosts**, previews what a
  removal affects, and removes one host with one action. The other hosts stay connected and keep their keys.
- A host that sleeps, moves to another address of the allowed ranges, or restarts comes back by itself.

### 1.3 What stays out

- **No port on an agent host.** Nothing in this design listens on an agent host for another computer.
- **No reach from outside the private network.** No relay, no hole punching, no discovery by broadcast. The
  [install gate](../setup-and-recovery.md#install-gate) holds as it is.
- **No second kind of account.** A host record is not a person, has no role and passes no browser route. A cookie
  passes no remote route.
- **The console starts nothing on a host.** It cannot run a command, read a file or pick a transcript there. A
  connector executes a fixed list of six verbs on the chats its owner registered (section 3.5).
- **No update of a connector by the console,** no file transfer beside the room's one image, no mail from an agent
  host, no chat that moves between hosts.
- **Two sites** stay in v0.5. Every agent host of this design belongs to the site of its console.
- **Approvals over the remote connection** are designed here and stay off by default (open point 7).

## 2. The smallest first version that is useful alone

**View a chat of another host, and remove the host.** It is tasks 1 to 18 of section 7.

- One chat code enrolls one chat. The connector sends the chat's snapshot to the console when it changes. The
  console shows it in the chat list and in the chat view like a local view-only session, with the host's label,
  its trust word and the last contact.
- **Settings → Hosts** lists the host records and removes one.
- Sends, Stop, earlier pages, room members and Windows hosts are not in it. The console answers a send to a remote
  chat with the words of a view-only session, and the snapshot carries no `earlier` cursor.

It is useful alone: an operator reads on a phone what the agents on a second computer do. It is also the part that
carries no input into a session, so it can be in use while the command path is reviewed.

**Why a snapshot and not a stream of lines.** Every adapter already answers one bounded state, the `Snapshot` of
`snapshot.py:57-69`: at most 80 events (`transcript.py:22`), the status, the send flag and the delivery word. The
page already draws exactly that (`sessions_api.py:22-24`, `server.py:361-386`). So the connector runs the existing
adapter where the transcript is, and the remote connection carries the newest state. A state that is sent twice,
late or not at all needs no repair: the next one replaces it (section 3.4). The transcript readers and the terminal
gates stay local, as the [sources index](../sources/index.md) says they must.

## 3. Interfaces

### 3.1 Who connects to whom

**The connector reaches out; the console never reaches in.** The connector opens HTTPS requests to one listener of
the console. What the console wants from a host (a send, a stop, a wake) waits in the console and travels as the
answer to a request that the connector holds open (a long poll of at most 25 seconds).

| Question | Answer |
|---|---|
| New port on an agent host | None. The local gate socket, wake socket and member socket stay Unix sockets (or a named pipe), reachable only on that host |
| New port on the console | One: the remote listener, default 8448, on explicit private addresses, apart from the page's port. A firewall can admit agent hosts to it and browsers to the other |
| A host sleeps | Its poll ends. After 40 seconds without a request the console shows "Not connected" and the time of the last contact. A command for it is refused at once and never queued. When the host wakes, its sockets time out (35 seconds), it says hello again and sends the full state of each chat |
| A host moves or changes its address | Nothing to change. The console knows a host by its key, never by its address. The address must only lie inside `remote.clients` |
| The console changes its address | The connector file holds a URL. The owner runs `parlor-room connector run FOLDER --url NEW` once. The pin, not the name, proves the console |
| Both directions stall | Each side has its own deadline for every read and write (section 3.7). A stalled peer costs one worker for at most that time |

The other form, a console that connects to a listener on each host, was not chosen: it opens a port on every agent
host, needs the console to know each address, fails for a host that sleeps or moves, and puts a certificate and its
renewal on every host.

### 3.2 Configuration: the `remote` block

One new block in the console's configuration file, saved through `config_store.save_config` like `registrations`.
All values are invented.

```json
"remote": {
  "binds": ["<one explicit private address>"],
  "port": 8448,
  "clients": ["<the range of the agent hosts, with its prefix>"],
  "certificate": "/srv/parlor/remote/remote-cert.pem",
  "private_key": "/srv/parlor/remote/remote-key.pem",
  "next_certificate": null,
  "state_file": "/srv/parlor/remote/hosts.json",
  "journal": "/srv/parlor/remote/commands.db",
  "hosts": [
    {"id": "h4c1d9e07a2b", "label": "Workbench", "providers": ["claude", "codex"],
     "max_chats": 4, "send": false, "member": false, "approvals": false}
  ]
}
```

- `binds`, `port`, `clients`: the rules of `sessions.py:174-187`, checked by the same code. Plain HTTP is never
  allowed here: there is no trial flag for this listener, because the key travels on it.
- `certificate`, `private_key`: the remote certificate (section 4.4). It is not the page's certificate.
- `state_file`, `journal`: absolute paths in one private folder of the console's account (mode `0700`), outside
  the checkout. `.last-good` never covers them, as it never covers the access file (card-172, section 4.2).
- `hosts`: at most 8 **remote grants**. A remote grant is the `Grant` of `registry.py:36` without its local
  parts. `id` is 12 random hex digits after `h`, made by the console and never reused. `providers` are from
  `registry.PROVIDERS` (`registry.py:25`). `max_chats` is 1 to 16 (`registry.MAX_SESSIONS`, `registry.py:31`).
  `send`, `member` and `approvals` default to false.
- What a grant has no key for: `uid`, `dir` and `roots` (`registry.py:26`). They are proofs of a local file
  system. On an agent host they live in the connector's own folder (section 3.3), where the same `registry.verify`
  checks them.

A configuration without `remote` runs as today and opens no listener. A `remote` block refuses to start while a
module it needs is not built (section 3.9), and while the access file is not version 2 (open point 9).

### 3.3 Files

**The console's state file** (`remote.state_file`). Written like the access file: private folder, no-follow opens,
an exclusive lock file, a private temporary file, sync, atomic replace (`access.py:64-92`), digests only,
`hmac.compare_digest` for every comparison. A file with an unknown `schema`, a binding or a code that names a
missing host, or a revision ahead of its host is refused as a whole and admits nobody.

```json
{
  "schema": 1,
  "hosts": [
    {"id": "h4c1d9e07a2b", "revision": 3, "state": "enrolled", "key": "<sha256>", "next_key": null,
     "key_set": 1797700000, "last_contact_day": "2026-12-20"}
  ],
  "codes": [
    {"host": "h4c1d9e07a2b", "revision": 3, "digest": "<sha256>", "expires": 1797724800,
     "chat": "claude-h4c1d9-1", "kind": "chat", "provider": "claude", "send": false, "member": false,
     "used_by": null}
  ],
  "chats": [
    {"id": "claude-h4c1d9-1", "host": "h4c1d9e07a2b", "revision": 3, "kind": "chat", "provider": "claude",
     "label": "Claude", "send": false, "member": false, "enrolled": 1797724000}
  ]
}
```

- A host's `state` is `new` (a grant with no key yet), `enrolled` or `removed`. A removed host keeps its row with
  no key, so its ID is never given out again.
- A chat ID follows `registry.LINK_ID` (`registry.py:29`). The default is `<provider>-<the first six characters
  of the host ID after its h>-<n>`.
- `kind` is `chat` or `runner` (a per-turn runner member has no session, card-171 section 4.6).
- `used_by` holds the key digest of the connector that redeemed the code, until the code expires. It makes a
  repeated redemption safe (failure F1).

**The console's journal** (`remote.journal`), one SQLite file, opened only by `remote/journal.py`:

| Table | Columns | Meaning |
|---|---|---|
| `commands` | `cmd_id` (32 hex, primary key), `host`, `chat`, `kind`, `ref`, `state`, `result`, `reason`, `offered_at`, `finished_at` | one row for each command that left or may have left the console. `state` is `offered`, `done` or `uncertain` |
| `schema_versions` | `module`, `version` | as in the room store |

The journal holds no message text and no decision detail. `ref` is the approval request ID of a `decide` and the
wake ID of a `wake`, and null otherwise; `(chat, kind, ref)` is unique where `ref` is not null. Rows older than 7
days are pruned once an hour, and at most 10,000 are kept.

**The connector's folder**, on the agent host, of the owner's account, mode `0700`:

| File | Content |
|---|---|
| `connector.json` (mode `0600`) | `schema`, `url`, `pins` (one or two), `host`, `key`, `next_key`, `pending` (an enrollment in progress), `chats` (each: the console's chat ID, the local registration ID, `kind`, and for a room member `wake_socket` and `member`) |
| `registrations/` | the owner's registration files, exactly as `parlor-room link` writes them (`registry.py:310-347`) |
| `journal.db` | one table `taken`: `cmd_id` (primary key), `chat`, `kind`, `state` (`taken`, `done` or `void`), `result`, `reason`, `taken_at`. No text. Pruned like the console's journal |
| `member.sock` | the local member socket for room members of this host (section 3.6) |
| `connector.lock` | an exclusive lock: one connector for one folder |

The connector runs `registry.Registry` on `registrations/` with one local grant: its own UID, that folder, the
roots its owner names at start. So every check of the security model's "Registration grants" runs on the host where
the files are.

### 3.4 The remote routes

All routes are on the remote listener only. The page's listener does not know them, and the remote listener
serves no page file and no `/api/` route. Every route is a `POST` with one JSON object and a `Content-Length`.

The checks run in this order, and a handler never sees a request that failed one:

1. The peer address is inside `remote.clients`.
2. TLS 1.3 with the remote certificate. An address has at most 8 connections before it is authenticated.
3. The method and the path are known. `Transfer-Encoding` is refused. The length is inside the route's limit.
   The whole request arrives inside 10 seconds.
4. `Authorization: Parlor-Remote <host id>:<key>`: the host exists, its state is `enrolled`, and the digest of the
   key equals `key` or `next_key`. `enroll` for a host in state `new` is the one request without this header.
5. The protocol version of the request is one the console speaks (section 3.8).
6. A request that names a chat: the binding exists, belongs to that host and carries the host's revision.

| Route | Request | Answer | Limit of the body |
|---|---|---|---|
| `/remote/v1/enroll` | `code`, `key` (a new host), `provider`, `label`, `release`, `protocol` | `host`, `revision`, `chat` (the binding) | 4 KiB |
| `/remote/v1/hello` | `protocol` (lowest and highest), `release`, `epoch` (32 hex, new at each start of the connector), `now`, `chats` (each: `id`, `provider`, `ready`, `wake`, `owner_alive`) | `protocol` (the one chosen), `release`, `now`, `revision`, `chats` (each with `send`, `member`, `approvals`), `limits`, `next_pin`, `rekey`, `open` (command IDs the console does not know the outcome of) | 16 KiB |
| `/remote/v1/state` | `chat`, `epoch`, `n`, `owner_alive`, `snapshot` | `ok`, `n` (the highest the console holds) | 1 MiB |
| `/remote/v1/poll` | `epoch`, `wait` (0 to 25), `results` (at most 8) | `commands` (at most two: one urgent, one other) | 256 KiB |
| `/remote/v1/result` | `epoch`, `results` (at most 8) | `ok` | 256 KiB |
| `/remote/v1/member` | `chat`, `checks`, `request` (one member request, as on the member socket) | `answer` (one member answer) | `MAX_JSON` (`messages.py:7`) |
| `/remote/v1/image` | `chat`, `request` (the member request `image`) | the JSON line and then the bytes, as on the member socket | 4 KiB |
| `/remote/v1/rekey` | `new_key` | `ok` | 4 KiB |
| `/remote/v1/leave` | `chat` | `ok` | 4 KiB |

A result is `{"cmd_id", "result", "reason", "data"}`. `result` is one of `done`, `refused`, `unconfirmed`,
`unsupported` or `unknown`. A command is `{"cmd_id", "chat", "kind", "args", "wait"}` (section 3.5).

**Error answers.** One JSON object `{"error": "<word>", "retry_after": <seconds or null>}`:

| Code | Word | When |
|---|---|---|
| 400 | `invalid_request` | a missing or malformed field, a body that is not one object, a cut body |
| 401 | `remote_auth_refused` | an unknown host, a wrong key, a removed host, a bad, used or expired code. Always the same body |
| 403 | `chat_not_bound` | the chat is not a binding of this host, or the binding does not allow this route (`member`) |
| 404 | `unknown_route` | any other path or method |
| 409 | `stale_epoch` | a request of an epoch that is not the host's newest |
| 409 | `chat_limit` | the code is good and the host has `max_chats` bindings. The code stays usable until it expires |
| 413 | `body_too_large` | a length above the route's limit |
| 426 | `upgrade_required` | no protocol version in common (section 3.8) |
| 429 | `rate_limited` | a full counter, with `Retry-After` |
| 503 | `console_busy` | no free worker or no free transfer slot |

**The rules of a state** (order, repeat, a cut, a slow connection):

- **Order.** The console keeps one slot for each chat: the newest state, its `epoch` and its `n`. It takes a state
  only when `epoch` is the host's current one and `n` is higher than the one it holds.
- **Repeat.** A state with an `n` the console already holds changes nothing and gets `200` with the held `n`. So
  the connector may send a state again after a lost answer.
- **A cut in the middle.** A body shorter than its `Content-Length` is never parsed (`server.py:393` does the
  same). The slot keeps the earlier state.
- **A slow connection.** The connector also keeps one slot for each chat, not a queue. While one state is on its
  way, a newer one replaces the waiting one. So a slow connection shows an older state and never builds a backlog.
  At most one state a second for a chat, as `Session.snapshot` reads at most once a second (`sessions.py:136`).
- **What the console keeps of a state.** Only the keys of `Snapshot` (`snapshot.py:57-69`) and of `Event`
  (`snapshot.py:8-20`), plus `earlier`. Every text passes `display_text` with the limits of `messages.py`. At most
  80 events. `pending` is dropped unless the binding has `approvals`. `send` is true only when the binding has
  `send`, as `sessions.py:126` does for a local session. An unknown key is dropped; a wrong type refuses the
  state with `400`.
- **Event IDs** are the adapter's (`transcript.py:575`). They are stable for a transcript, so a state that is
  sent twice draws each message once.

### 3.5 Commands: the six verbs

What the console may ask of a connector. No setting adds a verb.

| Kind | `args` | Urgent | The connector does | Safe to run twice |
|---|---|---|---|---|
| `send` | `text`, `generation` | no | `Session.send` on the local session (`sessions.py:149`), through the owner's gate | **no** |
| `control` | `action` (`stop`), `token`, `generation` | yes | `Session.control` (`sessions.py:156`) | no (it names one turn, but is never repeated) |
| `decide` | `request`, `decision` | no | `Session.decide` (`sessions.py:163`) | **no** |
| `history` | `generation`, `before` | no | `adapter.earlier_page` (`transcript.py:597`) | yes, a read |
| `wake` | `id`, `cause` | no | `room/endpoint.ask` on the local wake socket (`room/endpoint.py:54`) | **no** |
| `stop_wake` | `id`, `wake` | yes | `room/endpoint.ask` with `stop` | no |

- **One command of a chat at a time,** beside one urgent one. Stop never waits behind a send.
- **A command is offered only to a poll that waits now.** With no waiting poll of the host's current epoch, the
  console refuses at once with a clean "no" and writes nothing: the page says "Host not connected", and a wake
  gets `refused`, `unavailable`, `written` false (`room/endpoint.py:50`). Nothing is kept for later.
- **The two journals** make "at most once" true. The console writes `offered` before the bytes of the command
  leave. The connector writes `taken` before it calls the gate, and refuses a `cmd_id` it has ever seen. Section
  5.3 has the order and every restart.
- **Waits.** The console waits 8 seconds for the result of `send`, `control` and `decide` (the gate works to 3.5
  seconds, `transcript.py:678`), 10 seconds for `history` and 6 seconds for `wake` and `stop_wake` (the endpoint
  works to 4 seconds, `room/endpoint.py:30`). After the wait the command is `uncertain`. A result that arrives
  inside 120 seconds more (`transcript.LATE_RECEIPT_SECONDS`, `transcript.py:30`) still replaces `uncertain`.
- **The real checks stay on the host.** `generation` is the view token of the host's adapter. The host's adapter
  compares it with its transcript (`transcript.py:673`), so a send that was written for an older view is refused
  where the transcript is.
- **Receipts.** The host's adapter keeps the receipt watch of today (`transcript.py:466-475`). Its word travels in
  the next state as `delivery`: `pending`, `confirmed` or `unconfirmed`. The page shows the words of the security
  model: "Sent. Receipt pending.", "Delivered.", and the warning of an unconfirmed send.

### 3.6 The room with a member on another host

A member row of the room gains one optional key, `host`: a remote grant with `member` true. Such a row has no
`wake_socket` (a path on another computer means nothing to the console); the connector's file holds it.

| Part | Local member (today) | Member on an agent host |
|---|---|---|
| Read, ack, post, working, decline, idle | the member command on the console's member socket (`room/cli.py:190`) | the same command on `member.sock` of the connector, which passes the request to `/remote/v1/member` |
| Who the caller is | peer UID, token, ancestry (`room/members.py:281-296`) | the host key and the binding name the member; the token is checked as today (`room/members.py:251-253`); the connector checks the peer UID and the ancestry locally and says so in `checks` |
| The member file | `console_uid` is the console's account (`room/cli.py:177`) | `socket` is `member.sock` and `console_uid` is the owner's own UID: the socket belongs to the connector, and the connector's pin proves the console |
| Wake and stop | `endpoint.ask` on the wake socket (`room/wake.py:563`) | a `wake` command; the connector calls `endpoint.ask` on the local wake socket and returns its `Answer` unchanged |
| Active or offline | the owner process runs (`room/members.py:128-139`) | the host is connected and the connector's last `owner_alive` for that chat is true |
| Busy sign | `Session.working_now` (`sessions.py:103`) | the same call: the remote adapter answers from the newest state |
| A runner | `room/runner.py` on the console's host | `room/runner.py` on the agent host, unchanged: it is woken through the local wake socket and uses `room/cli.py` on `member.sock` |
| An image | the verb `image` on the member socket | `/remote/v1/image`; `cli.fetch_image` checks the count, the SHA-256 and the type as today |

- **Delivery does not change.** `fanout.stage` writes the delivery row; the member reads with `after: null` until
  it acknowledges (architecture, section 10.1, point 15). A host that was away reads what it missed when it
  returns. There is no push of message text to a host.
- **Every member verb is safe to repeat** over a cut: `read` and `ack` change nothing twice, and `post`, `working`
  and `decline` carry an ID derived from the trigger, so a repeat returns the stored answer (card-171, section
  4.2). The connector does not repeat a member request itself: the member command reports no answer, and the
  agent runs it again.
- **A wake is asked once.** `offered` without a result becomes `no_answer`, which the wake controller records as
  `uncertain` and never sends again (`room/endpoint.py:11`).
- **Standing.** The room stays a local room: all its hosts are of one site. The owner's member file still pins
  `local` or `shared` (card-171, section 4.2), so an owner on an agent host decides whether an operator message
  stands as terminal text there (open point 4).
- **One image transfer at a time for a host**, 60 seconds for the whole transfer, no resume: a cut transfer
  starts again from the first byte.

### 3.7 Limits

| Limit | Value |
|---|---|
| Host records | 8 |
| Chats of one host | `max_chats`, at most 16; remote chats of a site: 32 |
| A chat code | 32 random bytes, 10 minutes, one use, one open code for one chat ID |
| Failed redemptions and failed keys | 5 a minute for a peer address, 30 a minute for the site; then `429` (the counters of card-172, section 4.7, in their own instance) |
| Connections of the remote listener | 32 at once; 4 for one host (poll, state, member, image); 8 for one address before it is authenticated |
| Request read deadline | 10 seconds; an image answer: 60 seconds |
| Poll wait | at most 25 seconds; the connector's socket timeout is 35 seconds |
| "Not connected" | 40 seconds with no request; a room member is offline after 60 seconds |
| Reconnect | after 1, 2, 4, 8, 16, 32, then 60 seconds, each with up to 20 percent of random extra time |
| A state | 1 MiB, one a second for a chat |
| Hellos | 6 in 10 minutes for a host; more marks it `contested` (failure F9) |
| Key age | the console asks for a new key after 30 days |
| Clock difference shown | above 120 seconds |

### 3.8 Versions

The console and a connector run different releases for a while. The rules:

1. **The path holds the protocol family** (`/remote/v1/`). `hello` and `enroll` carry the lowest and the highest
   protocol number the connector speaks and its release; the console answers with the number it chose: the
   highest that both speak.
2. **A console speaks its own number and the one before.** So the order of an upgrade is fixed: the console
   first, then the hosts, one by one. A connector that is newer than the console speaks the console's number.
3. **No number in common:** `426 upgrade_required`. The connector stops asking for one hour and says so on its
   terminal. The page shows the trust word "Needs update" and the host's release. Nothing else of the host works.
4. **Unknown keys are ignored** by both sides. A meaning never changes inside one protocol number.
5. **An unknown command kind** gets the result `unsupported`: a clean "no", nothing was done. The console sends a
   kind only when the connector's protocol number has it.
6. **A state is cut down to the keys the console knows** (section 3.4), so a newer adapter on a host cannot put an
   unknown field on the page.
7. **The files have a `schema` number.** A side that finds a higher number than it knows refuses the file and
   changes nothing in it.

### 3.9 Modules, files and the calls between them

A new package, `parlor_room/remote/`. Each file is one module with one owner task. `remote/interfaces.py` holds
the records and one `typing.Protocol` for each module; `tests/remote_fakes.py` holds one fake for each. A module
is found by its name (`remote.module("hub")`); a file that is not there yet counts as "not built".

| File | Side | Owns | Calls it offers |
|---|---|---|---|
| `protocol.py` | both | route names, limits, error words, the validators of every body (pure functions), the choice of a protocol number | `check_hello(body)`, `check_state(body)`, `check_command(body)`, `check_result(body)`, `choose(low, high)` |
| `config.py` | console | the `remote` block and the remote grants | `parse(config) -> RemoteConfig or None` |
| `hosts.py` | console | the state file | `issue_code(host, terms, now)`, `redeem(code, key, claim, now) -> Binding`, `authenticate(host, key) -> HostAuth or None`, `stage_key(host, digest)`, `remove_host(host)`, `remove_chat(chat)`, `describe()` |
| `pins.py` | both | the pin of a certificate, the connector's TLS context, the comparison | `pin(der) -> str`, `connect(url, pins, timeout) -> connection` |
| `hub.py` | console | what is in memory for each host: the epoch, the waiting poll, the newest state of each chat, the last contact | `hello(auth, epoch, now)`, `put_state(host, chat, epoch, n, state) -> n`, `newest(chat)`, `connected(host)`, `wait(host, epoch, seconds) -> commands`, `offer(host, command) -> bool`, `drop(host)` |
| `journal.py` | console | the console's journal | `offered(command)`, `done(cmd_id, result)`, `start_pass() -> count`, `stored(chat, kind, ref)` |
| `commands.py` | console | a command from its start to its outcome | `submit(chat, kind, args, ref=None) -> Outcome`, `finish(host, results)`, `open_ids(host)` |
| `listener.py` | console | the HTTPS listener, the checks of section 3.4, the nine routes | `serve(settings)` |
| `adapter.py` | console | `RemoteAdapter` (the `Adapter` of `snapshot.py:72`) and the list of remote sessions | `RemoteSessions(settings).current() -> dict` |
| `actions.py` | console | `send`, `control`, `decide` and `earlier_page` of a remote chat, over `commands.submit` | the four methods |
| `api.py` | console | the page's routes for hosts (section 3.10) | `ROUTES` |
| `room_bridge.py` | console | a remote member: who it is, whether it is active, its wake, its member requests | `owner(member)`, `active(member)`, `ask(member, word, request_id, cause, wake_id) -> Answer`, `relay(auth, chat, checks, request) -> dict`, `host_removed(host)` |
| `room_images.py` | console | the image answer for a remote member | `send_image(auth, chat, request, output)` |
| `cert_tool.py` | console | making the remote certificate with the system's `openssl` | `make(folder) -> (certificate, key)` |
| `cli.py` | console | `parlor-room host code`, `host list`, `host remove`, `host cert` | `add_arguments`, `run` |
| `connector_file.py`, `private_files.py` | host | `connector.json`, its lock, the owner-only checks of a folder and a file | `load(folder)`, `save(file)`, `private(path)` |
| `private_files_windows.py` | host | the same checks on Windows | `private(path)`, `lock(path)` |
| `connector_journal.py` | host | the connector's journal | `take(command) -> bool`, `done(cmd_id, result)`, `result(cmd_id)`, `void(cmd_id)`, `start_pass()` |
| `local_chats.py` | host | the local registry and one `Session` for each bound chat | `state(chat) -> bytes or None`, `session(chat)`, `owner_alive(chat)` |
| `executor.py` | host | the six verbs of section 3.5 | `execute(command) -> Result` |
| `connector.py` | host | the loop: hello, states, poll, results, the waits between tries | `run(folder)` |
| `rekey.py` | host | a new key and a new pin, in two steps | `rotate(file, connection)`, `take_pin(file, pin)` |
| `member_proxy.py` | host | `member.sock`: the peer check, the ancestry check, one request to `/remote/v1/member` | `serve(folder)` |
| `member_images.py` | host | the `image` verb on `member.sock` | `relay(channel, request)` |
| `connector_cli.py` | host | `parlor-room connector enroll`, `run`, `leave`, `status` | `add_arguments`, `run` |

**Changes outside the package**, each in one task:

- `sessions.py`: `Settings` parses the `remote` block and joins the remote sessions as a third source beside the
  static ones and the registry (`sessions.py:236-238`). `Session` takes a row with `remote` and builds a
  `RemoteAdapter` (`sessions.py:61`). `description()` gains `host` (`{"id", "label", "state", "last_contact"}`)
  for a remote chat. `owner()` answers `(None, None)` for it.
- `server.py`: the commands `host` and `connector` go to `remote/cli.py` and `remote/connector_cli.py`, as
  `member` goes to `room/cli.py` (`server.py:531-537`); `serve` starts the remote listener beside the page's.
- `routes.py`: `remote.api` joins `MODULES` (`routes.py:17`); a remote module that is not built adds no route.
- `audit.py`: the fields `host_id` and `session_id` join the allow-list (`audit.py:9-11`). The architecture page
  already names `session_id` (section 3.4); the code does not have it.
- `site_config.py`: the member key `host` (`site_config.py:36`).
- `room/members.py` and `room/wake.py`: a member with `host` asks `remote.room_bridge` for its owner, its activity
  and its wake (`room/members.py:107-139`, `room/wake.py:563`).

**The stub rule.** A missing module refuses or does nothing; it never allows an action. A `remote` block starts
only when `config`, `hosts`, `pins`, `hub`, `listener` and `adapter` are built. A grant with `send` or `approvals`
needs `journal`, `commands` and `actions` as well; a grant with `member` needs `room_bridge` too. A connector runs
only with `connector_file`, `local_chats`, `connector` and `pins`; it answers `unsupported` to every command
while `executor` and `connector_journal` are missing.

### 3.10 The page and its routes

| Route | Minimum role | Meaning |
|---|---|---|
| `GET /api/hosts` | owner | each host record: `id`, `label`, the grant, `revision`, `trust`, `last_contact`, `release`, `clock_differs`, and its chats with their states |
| `POST /api/hosts` | owner | make a remote grant; the answer holds the new ID and the terminal command for the first code |
| `POST /api/hosts/update` | owner | change the label or the grant, with the settings revision (`409 stale_revision`) |
| `GET /api/hosts/preview` | owner | what a removal affects: the chats, the room members, the open triggers and the open commands, as counts and labels |
| `POST /api/hosts/remove` | owner | remove one host, with its revision |
| `POST /api/hosts/chat/remove` | owner | remove one chat binding |

The roles are the ones of card-172, in its `PERMISSIONS` table (its task 4). No route makes a chat code: the
terminal stays the only place that admits something new, as for a sign-in link (card-172, section 1, decision 3).
A chat row of `/api/sessions` carries `host`, so a viewer sees which host a chat is on and whether it is connected.

`trust` is one word, first match wins: `removed`, `contested`, `needs_update`, `never_connected`, `connected`,
`not_connected`.

A new browser module `web/hosts/` fills the `settings` slot (the Hosts section, owner only) and the `menu:session`
slot (the host of the open chat: label, trust word, last contact, the other chats of that host). The chat list
shows the host's label as the row's subtitle. Both are Preact components over the answers above.

**The commands.**

| Command | Runs as | Does |
|---|---|---|
| `parlor-room host code CONFIG --host ID --provider P [--id CHAT] [--label TEXT] [--send] [--member] [--runner ID]` | the enrollment account at a terminal, the check of `server.py:563-565` | prints one chat code, once: `<the console's remote URL>/#h=<host id>&pin=<64 hex>&code=<43 characters>` |
| `parlor-room host list CONFIG`, `host remove CONFIG ID`, `host cert CONFIG` | the console's account | lists, removes one host (the same write as the page), makes the remote certificate |
| `parlor-room connector enroll FOLDER CODE --session LOCAL_ID [--wake-socket PATH]` | the owner on the agent host | redeems the code for one registration of `FOLDER/registrations/` |
| `parlor-room connector run FOLDER --root PATH [--url URL]` | the owner | the connector |
| `parlor-room connector leave FOLDER CHAT`, `connector status FOLDER` | the owner | ends one binding from the host's side; prints the state with no secret |

A chat code is a secret for ten minutes. Like a sign-in link it is kept out of logs and passed to the owner
privately.

## 4. Trust

### 4.1 Enrollment: what each side proves

1. An owner of the site makes a remote grant in **Settings → Hosts** (or in the configuration file). The grant is
   the limit of what the host can ask for, as a registration grant is.
2. At the console's terminal, the enrollment account runs `parlor-room host code`. The console writes the digest
   of the code with its terms: the host, the chat ID, the provider, `send` and `member` (never above the grant).
3. On the agent host, the owner links the session into `FOLDER/registrations/` and runs `connector enroll`.
4. The connector opens TLS to the URL of the code and compares the certificate's SHA-256 with the pin of the
   code. **It sends nothing before the two are equal.**
5. For a host in state `new`, the connector makes the host key (32 random bytes), writes it into `connector.json`
   as `pending`, and sends the code and the key. For an enrolled host it sends the code under its key.
6. Under one lock the console checks the digest, the deadline, the host's state and revision, the provider and
   the chat count. It consumes the code and writes the binding (and, for a new host, the key digest) in one file
   replace. Two redemptions of one code have one winner.

| Side | What it proves | By what |
|---|---|---|
| The console, to the connector | that it holds the private key of the certificate whose pin the terminal printed | the TLS 1.3 handshake, and the comparison before the first request byte |
| The connector, to the console, at enrollment | that it holds a code from the console's terminal that is ten minutes old at most and unused | the digest of the code |
| The connector, later | that it is the connector that redeemed the first code of this host record | the host key, in each request, inside the pinned TLS |
| The owner, on the host | that the session is theirs | the local registration and `registry.verify`; this proof stays on the host |

What the console does **not** learn: that the transcript is real, that the owner process runs, that the account
is the one it expects. For a remote chat these are the connector's word (section 4.2).

**Replacing a key.** After 30 days the console sets `rekey` in its hello answer. The connector makes a new key,
writes it as `next_key`, and posts it under the old key. The console stores its digest as `next_key`. The first
request under the new key makes it the key and drops the old one. Both sides hold both keys in between, so a cut at
any point locks nobody out (failure F21).

**Revoking.** Three scopes, each one write under the lock of the state file:

| Scope | Action | Effect |
|---|---|---|
| One chat | **Remove chat**, or `connector leave` on the host | that binding is gone; the host's other chats stay |
| One host | **Remove host**, or `parlor-room host remove` | the host's state is `removed`, its revision moves, its key digests, codes and bindings are deleted. Every request of that host fails from the next one on; its waiting poll is closed inside one second |
| A grant change (`send` off, a provider less) | **Settings → Hosts** | the revision moves; bindings above the new grant are removed, the others are written with the new revision |

A code and a key are separate things: a code that was never used dies with the host's revision, and removing a host
does not need the code that enrolled it.

### 4.2 Local proofs that do not cross a network

| Proof of today | Where the code uses it | Across a network | What replaces it |
|---|---|---|---|
| Peer UID of a Unix socket (`SO_PEERCRED`) | `local_socket.py:9-20`; the gate's caller (`terminal_gate.py:416`), the gate's owner (`transcript.py:712-716`), the wake endpoint (`room/endpoint.py:67`), a room member (`room/members.py:219`), the member socket's owner (`room/cli.py:177`) | A TCP peer has an address and no account | The console is proved by the pin. The host is proved by its key. The local half of each path keeps its peer UID check: the connector is the caller of the gate and of the wake socket, on the same host |
| Owner and creator of a Windows named pipe | `windows_pipe.py:229`, and the pipe refuses remote clients by design (`windows_pipe.py:33`) | The same | The same |
| File owner (`st_uid`) | a registration file (`registry.py:183-194`), a transcript (`registry.py:131-133`, `transcript.py:458`), a socket (`registry.py:151-155`) | The console cannot stat a file of another computer | The connector runs `registry.verify` and the adapter on the host. The console holds the binding instead: it takes a state only for a chat that this key enrolled |
| Folder mode | the grant folder (`registry.py:173-180`), the access folder (`access.py:35-42`), the member socket's folder (`room/members.py:445`) | The same | Each side checks its own folders: the console its state folder, the connector its own folder. Nothing about a mode is sent |
| Process identity (PID with start ticks) | a new registration (`registry.py:140-142`), a live owner (`transcript.py:413-415`), a member's ancestry (`room/members.py:256-278`) | `/proc` of another computer cannot be read | The connector checks and reports `owner_alive` and `checks`. The console treats a false or missing word as "no" |
| Transcript identity (`st_dev:st_ino`) | the generation of a view (`transcript.py:462-465`) | A number of another file system proves nothing | The console never sees it. The view token (32 random hex digits) stays the only value the page sends back |
| A terminal on the console's host | who may issue a link (`server.py:563-565`) | It does not need to cross | It stays: a chat code is printed there |
| The peer address | the client ranges (`server.py:168-170`) | It crosses, and it proves nothing | It stays a filter. No decision of this design rests on an address |

**So a remote chat is what its host says.** The page shows the host beside every remote chat for this reason. It
is the standing that the security model already gives the Windows Codex read link: something to read, not proof
of what the agent said or did.

### 4.3 What an attacker at each place can and cannot do

| Place | Can | Cannot |
|---|---|---|
| Another computer of the private network, with no key | reach the remote listener when its address is in `remote.clients`; use up failed tries until the counters refuse it | read anything; enroll (no code); learn whether a host ID exists (one `401` body) |
| On the path between a host and the console | see the sizes and the times of the traffic; cut it | read or change it (TLS 1.3); stand in for the console (the pin); replay a request with effect (a state needs a higher `n`, a command result names a `cmd_id` the console offered, a code works once) |
| Someone who sees a chat code after it was used | nothing | use it again; use it under another key (`401`) |
| Someone who gets a chat code inside its ten minutes, before the owner uses it | enroll one chat of their own computer under that host record, with the terms of the code. The owner's own enrollment then fails, which shows it | enroll a second chat; raise `send` above the code; read any other chat. An owner of the site removes the host |
| A program of another account on an agent host | nothing: the connector's folder is mode `0700`, its sockets are the owner's | read the key; use `member.sock` (peer UID) |
| Another program of the owner's account on an agent host | everything the connector can: read the key, post states, post as the host's room members. This is the limit of today as well: any program of an account can read its transcript and its token file (card-171, section 4.3) | act for another host; pass a browser route |
| A stolen or removed host (section 4.5) | until it is removed: what the row above says | after it is removed: anything at the console |
| A signed-in viewer or operator | see a host's label and whether it is connected | see a key, a pin's private half or a code; make a code; change a grant; remove a host |
| An owner of the site, in the browser | make and change grants, remove hosts and chats | make a chat code (the terminal does); read a key; turn on `send` for a chat that is enrolled (a new code is needed) |
| Another account on the console's host | nothing: the state folder is private | read digests or the journal |
| A console that is taken over | type text into the sessions whose owners turned `send` on, wake members, read what the hosts send | run a command on a host, read a file there, reach a session that its owner did not register, turn on a gate that its owner left off, send a verb outside the six |

The console's private key of the remote certificate is the one secret whose loss touches every host: its holder
can stand in for the console. It is replaced by a new certificate (section 4.4), not by a change on a host record.

### 4.4 Transport security with the standard library only

- **Which certificate.** One self-signed certificate for the remote listener, with an EC key on the curve P-256,
  valid for ten years, in the console's private folder (key mode `0600`). It is separate from the page's
  certificate, so the renewal of the page's certificate never touches a connector.
- **Who makes it.** Python's standard library can load a certificate and cannot make or sign one: `ssl` has
  `load_cert_chain` and no generator, and its own documentation sends the reader to the `openssl` program for a
  self-signed certificate (checked). So `parlor-room host cert CONFIG` runs the system's `openssl` with a fixed
  argument list and no shell, as the gates run `tmux` (`terminal_gate.py:97`). Where there is no `openssl`, it
  prints the one command for the operator and exits with 1. No package joins the product.
- **How the connector checks it.** A client context for TLS 1.3 only, with `check_hostname` off and `verify_mode`
  `CERT_NONE`, then `getpeercert(binary_form=True)`, which gives a client the server's certificate whether or not
  it was validated (checked in the `ssl` documentation), then SHA-256 and `hmac.compare_digest` against the one
  or two pins of `connector.json`. No request byte is written before the comparison. No certificate authority,
  no name and no date takes part.
- **How it is renewed.** The operator makes the new certificate and names it as `next_certificate`. From then on
  the console's hello answer carries `next_pin`, and each connector writes it as its second pin. When
  **Settings → Hosts** shows that every host has it, the operator makes it the certificate. A connector that was
  away for the whole time stops at "the console's certificate changed" and is enrolled again, or its owner runs
  `connector run --pin NEW` with a pin from the console's terminal. A new pin is taken only over a connection
  that the old pin proved.
- **When the private key may be known to someone else,** staging is not safe: the holder of the old key could
  announce a pin of their own. Then the operator replaces the certificate at once and every host is enrolled
  again. This is the one event that touches all hosts.
- **When a clock is wrong.** The check of the certificate uses no clock, so a connector with a wrong clock still
  connects, and an old certificate does not stop it. A chat code's ten minutes run on the console's clock alone.
  The key age runs on the console's clock. "Not connected" and every wait use a monotonic clock. What a wrong
  clock does change: the times of a host's transcript rows are the host's, so the page shows "Clock differs by
  about N minutes" for a host whose `now` in hello differs by more than 120 seconds. The receipt match of a send
  compares the host's clock with the host's transcript (`transcript.py:275`) and is not affected.
- **No signed requests.** A request signature with a time stamp would add a clock rule and a replay window. The
  pinned TLS connection already carries the key safely.

### 4.5 One host is removed or stolen

**What that host could read while it was enrolled:**

- its own transcripts (it has them anyway);
- every operator message that was sent to its chats;
- for each of its room members: the messages of that room which were delivered to the member, and the images it
  fetched. A room is one conversation, so this is the room's history from the member's first delivery on;
- the labels the console sent it: none of other hosts, none of people.

**What it could do:**

- show the operator invented text in its own chats, and claim a receipt for a send that it swallowed;
- post in a room as its own members, inside the room's rules: a reply needs an open trigger, the limits and the
  mutes hold;
- answer a wake falsely;
- use up its own rate limits.

**What it could not do:** read a chat of another host or of the console's host, send to one, pass a browser route,
see mail, make a code, change a grant, speak as the operator (the role comes from the connection, card-171 section
3.1), or approve anything.

**The one action.** **Settings → Hosts → Remove**, or `parlor-room host remove CONFIG ID` at the console. It is
one replace of the state file (section 4.1). After it:

1. every request with the host's key gets `401`, and the waiting poll is closed inside one second;
2. the host's chats leave the chat list on the next read (at most one second, as a registration does);
3. its commands that were `offered` become `uncertain`; nothing new is offered;
4. its room members are offline: no trigger, no wake, `403 member_not_active` for a post; their open triggers are
   cancelled with the reason "member removed".

**No change to the others.** No other host holds a secret that the removed host knew. The pin is public. Each host
has its own key. So no other host is asked to do anything, and the remote certificate stays.

What a removal cannot do: take back what the host already read. The administrator also replaces the room token of
each member that ran there (`parlor-room member token`), because the token file was on that disk; a token alone
passes nothing without a host key.

### 4.6 The action log

New actions, each with `result` and at most the fields `host_id`, `session_id`, `correlation_id` (the command ID),
`code`, `count` and `duration_ms`: `host_code`, `host_enroll`, `host_auth` (refusals only), `host_rekey`,
`host_remove`, `host_contested`, `remote_command` (one record when a command ends, with its result word).

Never recorded: a code, a key, a digest, a pin, a peer address, a label, a path, message text.

## 5. Failure states

Each row ends as a rule and as a test in one named task of section 7. "Repeat" says what is safe to do again.

### 5.1 Enrollment

| # | Event order | What the user sees | Repeat | Rule | Test |
|---|---|---|---|---|---|
| F1 | The connector writes `pending` with its key (durable). It posts the code. The console consumes the code and writes the binding (durable). **The answer is lost, or the connector stops before it writes the binding.** It posts the same code again under the same key | The enrollment succeeds on the second try | Safe: the same code under the same key returns the same binding until the code expires | A used code is answered again only for the key digest in `used_by`; for any other key it is `401` | task 5 |
| F2 | As F1, and the code expires before the connector tries again | The host's terminal says the code is no longer good. The page shows the chat as "Never connected" | The owner of the site removes that chat and prints a new code | A binding with no contact is shown as such and is removed by hand; nothing guesses | task 5, task 15 |
| F3 | The connector restarts between `pending` and its post | Nothing at the console | Safe: nothing was sent | `pending` holds the key before any byte leaves | task 14 |
| F4 | Two connectors post one code at the same moment | One succeeds; the other gets `401` | The loser needs a new code | One lock, one winner | task 5 |
| F5 | The certificate at the URL does not match the pin of the code | The host's terminal says so. Nothing at the console | Safe after the cause is found | Nothing is sent before the pin matches | task 6 |
| F6 | A code is used for a host record that has a key, without that key | `401` | No | A code alone never replaces a host's key | task 5 |
| F7 | A wrong code, many times | `401`, then `429` with the wait | After the wait | The two counters; one body for every bad code | task 8 |

### 5.2 The state of a chat

| # | Event order | What the user sees | Repeat | Rule | Test |
|---|---|---|---|---|---|
| F8 | A state is cut in the middle | The earlier state stays on the page | Safe: the connector sends the newest state again | A body that is shorter than its length is never parsed | task 8 |
| F9 | Two connectors run with one `connector.json` (a copy on a second computer, or a restored backup). Each hello makes a new epoch, and the other one's requests get `409 stale_epoch` | The trust word "Contested: two programs use this host's key", after 6 hellos in 10 minutes | The owner of the site removes the host and enrolls the real one again | The newest hello owns the host; a contest is shown and never settled by the console | task 7 |
| F10 | A state arrives twice, or an older one after a newer one | No change | Safe | `n` must be higher than the held one; a repeat is answered and ignored | task 7 |
| F11 | The connection is slow | An older state, and the "Last contact" time | Nothing to do | One slot for a chat on each side; no queue | task 12 |
| F12 | The console restarts. Its memory of states is empty | Each remote chat shows "Waiting for the host" and no messages, for at most the reconnect time | Nothing to do | A connector's hello is followed by the full state of every chat | task 12, task 18 |
| F13 | The connector restarts | "Not connected", then the chat as before. A receipt watch that ran in the old process is gone: the send keeps "Not confirmed" | Nothing to do | A new epoch replaces the old one | task 12 |
| F14 | The host sleeps, or its address changes | "Not connected" with the last contact, then the chat again | Nothing to do | No decision rests on an address; nothing is queued for a host that is away | task 12, task 18 |
| F15 | The host's clock is wrong by an hour | The chat works. "Clock differs by about 60 minutes" in the host's menu | Nothing to do | No check of the remote connection reads a host's clock | task 6, task 9 |
| F16 | A remote chat's ID is later given to a configured or registered session | The local session keeps the ID; the remote chat is not listed, and one audit record says so | The owner of the site removes the binding and enrolls it under another ID | The order of `registry.py:262` holds: an earlier source keeps an ID | task 9 |
| F17 | The state file is damaged or has an unknown schema | No host connects. `parlor-room check` names the file | After the file is repaired or the hosts are enrolled again | A file that cannot be read as a whole admits nobody | task 5 |

### 5.3 A send, a stop and a decision

The four durable writes of one command, in order: **C1** the console writes `offered`; **H1** the connector writes
`taken`; **H2** the connector writes `done` with the result; **C2** the console writes `done` with the result.
Between C1 and H1 the bytes of the command cross; between H1 and H2 the gate runs; between H2 and C2 the result
crosses.

| # | Event order | What the user sees | Repeat | Rule | Test |
|---|---|---|---|---|---|
| F18 | The console restarts **before C1** | The request fails; the draft stays | Safe: nothing was written or sent | Nothing leaves before C1 | task 21 |
| F19 | The console restarts **between C1 and the first byte of the command** | "Not confirmed" for that send | At the next hello the console lists the command as `open`; the connector answers `unknown` and writes `void`; the page then says "Not sent" and the user may send again | The start pass turns every `offered` into `uncertain`; only the connector's word `unknown` clears it | task 19, task 31 |
| F20 | The command is cut in the middle, or the connector stops **before H1** | As F19 | As F19 | A command is parsed only when it is whole; a `void` ID is refused for ever | task 20, task 31 |
| F21 | The connector stops **between H1 and H2**: the gate may or may not have typed | "Not confirmed". If the transcript later shows the text, the user sees it there | **Not safe to repeat blindly.** The page says: "Check the conversation before you send it again" | At its start the connector turns every `taken` into `done` with `unconfirmed`; it never runs that ID | task 20, task 31 |
| F22 | The connection is cut, or the console restarts, **between H2 and C2** | "Not confirmed" for some seconds, then the real outcome | Nothing to do: the connector posts a result until it gets `200`, and the console takes a result once | A result for an `uncertain` command replaces it; a second result for one ID is ignored | task 21, task 31 |
| F23 | The result takes longer than 8 seconds | "Not confirmed", and "Delivered." when the result or the host's receipt arrives inside two minutes | Nothing to do | A wait that ends is `uncertain`, never "failed" and never a new try | task 21 |
| F24 | The host is not connected when the user sends | "Host not connected. Your message stays here." | Safe | With no waiting poll nothing is written and nothing is kept for later | task 21 |
| F25 | A send is open and the user presses Stop | Stop goes at once | Stop is not repeated by the console; the user may press it again | One urgent command beside one other for a chat | task 21, task 22 |
| F26 | Two windows decide one permission prompt | Both show the first decision | Safe: the second gets the stored outcome | One decision for a request ID, by the unique `ref` of the journal | task 19, task 23 |
| F27 | An earlier page is asked over a slow connection | "Refresh the conversation" after 10 seconds | Safe: a read | `history` writes no journal row and may be asked again | task 23 |
| F28 | The same `cmd_id` reaches the connector twice | Nothing twice | Safe | The connector answers a known ID with its stored result | task 20 |

### 5.4 The room

| # | Event order | What the user sees | Repeat | Rule | Test |
|---|---|---|---|---|---|
| F29 | A member's `post` is stored by the room; the answer is lost on the way to the host | The reply is in the room once. The agent's command reports no answer | Safe: the same command returns the stored reply | The ID of a reply comes from its trigger; the connector repeats no member request itself | task 26, task 32 |
| F30 | A wake is due and the host is not connected | The chip stays "Waiting" or "Offline" | The wake controller looks again by its own table | No waiting poll is a clean "no": no charge is kept (`rate.release`, `wake_ledger.void`) | task 26 |
| F31 | A wake command was offered and no result came in 6 seconds | "Not confirmed" at the member | **Never asked again** | `offered` with no result is `no_answer`, and the controller records `uncertain` | task 26, task 32 |
| F32 | An image transfer is cut | The member command deletes the part and exits with an error | Safe: the transfer starts again | `cli.fetch_image` checks the count and the SHA-256 before the file gets its name | task 28, task 29 |
| F33 | A host is removed while its member has an open trigger | The chip says "Offline"; no reply arrives | Nothing to do | A member of a removed host is not active; its triggers are cancelled, also by a pass at start | task 26 |
| F34 | The connector says `checks` are not all true, or sends none | The member's request is refused; one audit record | After the cause is found on the host | A missing local check is a "no" | task 26, task 27 |

### 5.5 Keys, certificates and versions

| # | Event order | What the user sees | Repeat | Rule | Test |
|---|---|---|---|---|---|
| F35 | A new key. The connector writes `next_key` (durable), posts it; the console writes its digest as `next_key` (durable); the connector uses it; the console makes it the key (durable); the connector drops the old key (durable). **A stop or a cut between any two of these** | Nothing | Safe at every point: the connector tries `next_key` first and the old key after a `401`; the console accepts both until the new one was used | Both sides hold both keys from the first write to the last | task 5, task 24 |
| F36 | The console's certificate is replaced without `next_certificate` | Every host: "Not connected". Each connector's terminal: "the console's certificate changed" | The operator puts the old certificate back and stages the new one, or the hosts are enrolled again | A connector sends nothing to a certificate it does not hold a pin for | task 6, task 24 |
| F37 | A connector is too old or too new for the console | The trust word "Needs update" and the release | After the update | `426`, and a wait of one hour between tries | task 8, task 12 |
| F38 | The console asks for a command kind that the connector does not know | The action is refused as "not supported on that host" | After the update | `unsupported` is a clean "no" | task 22 |
| F39 | A host is removed while it is connected | Its chats leave the list inside two seconds; the other hosts show no change | Nothing to do | One write; the stream and the poll look at the state file again each second | task 5, task 18 |

## 6. Sources

"Checked" means the page was opened on 2026-12-21. "From memory, not checked" means exactly that. A port from Go,
C or TypeScript to Python is a rewrite and counts as learn only, as the architecture page says. **This design takes
no outside code.** If a build task finds a line worth taking, it follows the
[license rule](../sources/README.md#license-rule) and writes its notice into `notices/<module>.txt`.

| Part | Open project | License | Verdict | What to take | What not to copy |
|---|---|---|---|---|---|
| A connector that reaches out and polls | [Buildkite agent](https://github.com/buildkite/agent) (the repository page; its README names "polling" as the agent's task; no file pinned) | MIT (checked) | learn only (Go) | the agent opens every connection, registers once with a token and then works under a credential of its own | its job model: the server hands the agent commands to run. A connector runs six fixed verbs |
| The same, second view | `actions/runner`, the listener (an [outside description](https://depot.dev/blog/github-actions-runner-architecture-part-1-the-listener) was checked; the repository and its license are from memory, not checked) | MIT (from memory, not checked) | learn only (C#) | a session for each start of the runner, a long poll for messages, a token that only registers | the same |
| A code with a pin | Kubernetes, [`kubeadm join`](https://kubernetes.io/docs/reference/setup-tools/kubeadm/kubeadm-join/) (documentation, checked) | Apache-2.0 (from memory, not checked) | learn only (Go) | one command carries a token and a SHA-256 pin; the joining side checks the pin before it trusts anything; the pin may be given twice for a rotation | the switch that skips the pin; a token that works many times for a day. It pins the public key; this design pins the whole certificate (open point 2) |
| An identity that is the hash of a certificate | Syncthing, ["Understanding Device IDs"](https://docs.syncthing.net/dev/device-ids.html) (checked) | MPL-2.0 (checked on the [repository page](https://github.com/syncthing/syncthing)) | learn only (the license) | the SHA-256 of the certificate in DER form, compared after the handshake, with no certificate authority | discovery, relays, the check digits |
| Announcing the next pin | OpenSSH `UpdateHostKeys`, as the [IETF draft](https://datatracker.ietf.org/doc/draft-ietf-sshm-hostkey-update/) describes it (the draft was checked; the OpenSSH license is from memory, not checked) | BSD style (from memory, not checked) | learn only (C) | a new key is learned only over a connection that an old key proved; publish first, use later | it is not for a key that someone else may hold; section 4.4 says the same |
| A key with an age, and removal as its own act | Tailscale, ["Key expiry"](https://tailscale.com/kb/1028/key-expiry) (documentation, checked) | BSD-3-Clause for the client (from memory, not checked) | learn only | a key that grows old is replaced; revoking the first token does not remove what it enrolled, so removal is a separate action | a person signing in again every half year: here the connector replaces its key itself |
| A record before the act, and `uncertain` | [agent-outbox · `store.py`](https://github.com/itzKLAUS/agent-outbox/blob/a3f61de634ad/src/agent_outbox/store.py) (checked: its states and its `resolve`) | MIT, as the [sources index](../sources/index.md) records it; the license file was not opened | learn only | a row is written before the act; an unclear end becomes `uncertain` and is not tried again; only evidence resolves it | its leases, its `retry_safe` mode and its repeated tries |
| Signed requests | [relayledger · `signing.py`](https://github.com/ABRJrocks/relayledger/blob/5897e24de270/src/relayledger/signing.py) (checked: an HMAC over a time stamp and the body, 300 seconds of tolerance, no nonce) | MIT, as the sources index records it; the license file was not opened | **not used** | the reason it is not used: it needs two clocks that agree and lets a request repeat inside the window | all of it |
| TLS, the pin, sockets, SQLite | Python's [`ssl`](https://docs.python.org/3/library/ssl.html) (checked: `getpeercert`, the PSK calls of 3.13, the advice to use `openssl`), `http.client`, `http.server`, `sqlite3`, `secrets`, `hmac` | the standard library | taken as is | everything of the transport | TLS with a shared key: it needs Python 3.13, and the project supports 3.11 (`pyproject.toml:9`) |
| Hosts in the chat list | [nanobot · `remote-instances.ts`](../sources/projects/nanobot.md#host-grouping) (the project page of this repository) | MIT | adapt (S) | group chats by host, and check each chat's permission on its own | its profile records |
| "Connected" in the page | [OpenClaw · `gateway-browser-socket.ts`](../sources/projects/openclaw.md#connection-check) | MIT | adapt (M) | one health answer, a deadline, a clear "not reachable" | its socket: the page asks `/api/hosts` and opens no connection to a host |
| The removal preview | [OpenClaw · `member-devices.tsx`](../sources/projects/openclaw.md#removal-preview) | MIT | learn only | show the count of what a removal ends before it happens | a removal that takes other records with it |
| Waiting between tries | [OpenClaw · `chat-outbox-retry.ts`](../sources/projects/openclaw.md#reconnect-retry) | MIT | learn only | grow the wait, add random time | repeating a write: the connector repeats only states, hellos and results |
| One decision for a prompt | [OpenClaw · `exec-approval.ts`](../sources/projects/openclaw.md#resolve-once) | MIT | learn only | one stored decision for a request ID; a late one gets the stored outcome | nothing else |
| One record out of many, ended alone | [Zulip · `sessions.py`](../sources/projects/zulip.md#single-session-removal) | Apache-2.0 | learn only | index by owner and record, end open views | its Django session store |

**Parlor Room's own code, taken as is or imported:** the file discipline of `access.py` (lock, temporary file,
replace, digests); `registry.Registry`, `registry.verify` and `registry.link` on the agent host; `Session` and
every adapter on the agent host; `room/endpoint.ask` and its `Answer`; `room/cli.py`; `config_store.save_config`;
the checks of `server.py` as the model of the remote listener; `windows_pipe.py` for the Windows host.

**Built new, and why:** the remote routes and the two journals. No source of the table has an input path that must
type at most once into a terminal session, and none has Parlor Room's snapshot.

## 7. Build tasks

Each item is one pull request and one coding run of about 30 minutes, with 1 to 6 files. **Sizes:** `mech` is an
edit with no design choice left. `build` is feature work inside a settled interface. `deep` holds a security
boundary or a race: its pull request states the safety reasoning, adds tests that fail without the change, and
gets a review by two different models.

All tests use invented data, temporary folders, loopback sockets and a certificate made for the test run (a test
that needs `openssl` skips where it is missing). No test sends anything to a real agent. Tasks 2 and 3 fix every
shared name; after them a task writes only its own module file and its own test file, against the fakes of task 2.
A page of `docs/` belongs to the task that names it.

### Plan and skeleton

1. **mech: Record v0.4 in the architecture page and the roadmap.**
   Files: `docs/architecture.md`, `ROADMAP.md`. After: this design.
   Copy sections 3.9 and 3.10 into the architecture page (the package, its files, the changes outside it, the stub
   rule, the source rows). Link this page from the roadmap's v0.4 section.
   Tests: every link of both pages resolves.

2. **build: The shared names of `remote/`.**
   Files: `parlor_room/remote/__init__.py`, `parlor_room/remote/protocol.py`,
   `parlor_room/remote/interfaces.py`, `tests/remote_fakes.py`, `tests/test_remote_protocol.py`, `pyproject.toml`.
   After: this design.
   The module list, `module(name)` and "not built"; every limit, route name and error word of sections 3.4 to
   3.8; one validator for each body; the records and one `Protocol` for each row of section 3.9; one fake for
   each.
   Tests: each validator with a missing field, a wrong type, an unknown key and a body at its limit; the choice of
   a protocol number (F37); a missing module reads as "not built".

3. **deep: Join the console to the package.**
   Files: `parlor_room/remote/config.py`, `parlor_room/sessions.py`, `parlor_room/server.py`,
   `parlor_room/routes.py`, `parlor_room/audit.py`, `tests/test_remote_wiring.py`. After: 2.
   The `remote` block and its start checks, the third source of sessions, `host` in a description, the two
   commands, the listener beside the page's, `remote.api` in the module tuple, two audit fields. Where the
   `PERMISSIONS` table of card-172 exists, the six rows of section 3.10 join it here.
   Tests: no block, no listener and no change; a block with a module missing refuses to start; plain HTTP
   refused; a grant above its limits refused; a route of the page is not served by the remote listener and the
   reverse; an audit call with `key` fails.

4. **deep: The room's seam for a remote member.**
   Files: `parlor_room/site_config.py`, `parlor_room/room/members.py`, `parlor_room/room/wake.py`,
   `tests/test_remote_room_seam.py`. After: 2.
   The member key `host`; `Roster.owner`, `is_active` and the wake ask `room_bridge` for such a member; with no
   `room_bridge` the member is offline and its wake is "not reached".
   Tests: a row with `host` and `wake_socket` refused; a row with `host` and no grant with `member` refused; a
   local member unchanged (the existing tests stay green); a remote member with the fake bridge.

### View a chat of another host (the first version)

5. **deep: The state file.** Files: `parlor_room/remote/hosts.py`, `tests/test_remote_hosts.py`. After: 2.
   Tests: F1, F2, F4, F6, F17, F35 (the console's half), F39; a code above its grant; `chat_limit` keeps the
   code; a removed host's ID is not given out again; a grant change removes the bindings above it.

6. **build: The pin.** Files: `parlor_room/remote/pins.py`, `tests/test_remote_pins.py`. After: 2.
   Tests: F5, F36 (nothing is written to a wrong certificate: the test server records every byte), two pins, a
   certificate past its date still passes (F15), TLS 1.2 refused.

7. **build: The hub.** Files: `parlor_room/remote/hub.py`, `tests/test_remote_hub.py`. After: 2.
   Tests: F9, F10; a second poll of one host ends the first; `connected` over a simulated clock; `drop` ends a
   waiting poll inside one second.

8. **deep: The remote listener.** Files: `parlor_room/remote/listener.py`, `tests/test_remote_listener.py`.
   After: 2.
   Tests: F7, F8; each route with each failed check of section 3.4, in order; one `401` body for five causes;
   each limit of section 3.7; `Transfer-Encoding` refused; a stalled request ends at its deadline.

9. **build: The remote adapter and the remote sessions.** Files: `parlor_room/remote/adapter.py`,
   `tests/test_remote_adapter.py`. After: 2.
   Tests: F16; the key list of a state; text limits; `send` false without the binding's `send`; "Waiting for the
   host" and "Host not connected" by the hub's answers; the clock difference (F15); `working_now` from the newest
   state.

10. **build: The connector's file.** Files: `parlor_room/remote/connector_file.py`,
    `parlor_room/remote/private_files.py`, `tests/test_remote_connector_file.py`. After: 2.
    Tests: a folder or file of another mode or owner refused; a link refused; an unknown schema refused and left
    unchanged; a second connector on one folder refused by the lock; a save is atomic.

11. **build: The local chats of a connector.** Files: `parlor_room/remote/local_chats.py`,
    `tests/test_remote_local_chats.py`. After: 2.
    Tests: a registration outside the roots, of another owner or with an ended owner process gives no state; a
    state only when it changed; `owner_alive`; no `earlier` cursor while `executor` is not built.

12. **deep: The connector's loop.** Files: `parlor_room/remote/connector.py`,
    `tests/test_remote_connector.py`. After: 2.
    Tests: F11, F12, F13, F14, F37; the waits between tries; one slot for a chat; a `401` stops the loop with a
    message and no further try; a result is posted until it gets `200`.

13. **build: The console's host commands.** Files: `parlor_room/remote/cli.py`,
    `tests/test_remote_cli.py`. After: 2.
    Tests: `host code` without a terminal and without the enrollment account refused; the code is printed once
    and is in no audit record; `host remove` makes the same write as the page; `host list` shows no digest.

14. **build: The connector's commands.** Files: `parlor_room/remote/connector_cli.py`,
    `tests/test_remote_connector_cli.py`. After: 2.
    Tests: F3; `enroll` for a registration that `registry.verify` refuses sends nothing; `status` prints no key;
    `leave` removes one chat and keeps the others.

15. **build: The page's routes for hosts.** Files: `parlor_room/remote/api.py`,
    `tests/test_remote_api.py`. After: 2, and task 4 of card-172 for the roles.
    Tests: F2 (the trust word); each route as each role and signed out; a stale revision; the preview's counts;
    no route answers a code, a key or a digest.

16. **build: The Hosts section and the host of a chat in the menu.**
    Files: `parlor_room/web/hosts/index.js`, `parlor_room/web/hosts/host-list.js`,
    `parlor_room/web/hosts/removal.js`, `parlor_room/web/hosts/hosts.css`, `notices/hosts.txt`,
    `tests/test_hosts_view.js`. After: 2, and task 8 of card-172 for the capability of a slot entry.
    Tests: each trust word; the preview before a removal; a removal of one host leaves the rows of the others;
    hostile text in a label; the section is hidden from an operator.

17. **build: The host under a chat's name.**
    Files: `parlor_room/web/sessions/chat-list.js`, `parlor_room/web/sessions/sessions.css`,
    `tests/test_sessions_host.js`. After: 3.
    Tests: a local chat has no subtitle; a remote one shows the label and "Not connected"; 360 px wide.

18. **deep: The first version as a whole.**
    Files: `tests/test_remote_flow.py`, `docs/remote-hosts.md` (new), `docs/configuration.md`,
    `docs/security-model.md`. After: 3 and 5 to 15.
    One console and two connectors on loopback: enroll two chats of one host with two codes, read both, stop and
    start a connector (F12, F14), remove one host while both are connected (F39), and see the other host
    unchanged.

### Commands: send, stop, earlier pages, decisions

19. **deep: The console's journal.** Files: `parlor_room/remote/journal.py`,
    `tests/test_remote_journal.py`. After: 2.
    Tests: F19 (the start pass), F26 (one decision for a request); no text column; pruning.

20. **deep: The connector's journal.** Files: `parlor_room/remote/connector_journal.py`,
    `tests/test_remote_connector_journal.py`. After: 2.
    Tests: F20, F21, F28; a stop of the process between the write and the sync, with a copy of the file from each
    point.

21. **deep: A command from start to outcome.** Files: `parlor_room/remote/commands.py`,
    `tests/test_remote_commands.py`. After: 2.
    Tests: F18, F22, F23, F24, F25; `offered` is written before the hub is asked; no second offer of one ID; a
    result of an ID that was never offered is ignored.

22. **deep: The six verbs on the host.** Files: `parlor_room/remote/executor.py`,
    `tests/test_remote_executor.py`. After: 2.
    Tests: F25, F38; a send where the local session has `send` off is refused and types nothing; `taken` is
    written before the gate is called; a known ID returns its stored result and calls nothing.

23. **build: The actions of a remote chat.** Files: `parlor_room/remote/actions.py`,
    `tests/test_remote_actions.py`. After: 2.
    Tests: F26, F27; the words the page gets for `refused`, `unconfirmed`, `unsupported` and "not connected"; a
    send for a binding without `send` writes no journal row.

24. **deep: A new key and a new pin on the host.** Files: `parlor_room/remote/rekey.py`,
    `tests/test_remote_rekey.py`. After: 2.
    Tests: F35 (a stop after each of its writes), F36; a `next_pin` is taken only from a hello answer of a pinned
    connection.

25. **mech: Make the remote certificate.** Files: `parlor_room/remote/cert_tool.py`,
    `tests/test_remote_cert_tool.py`. After: 2.
    Tests: the fixed argument list; the key's mode; no `openssl` prints the command and exits with 1; an existing
    file is never replaced.

### The room over the remote connection

26. **deep: The room's bridge.** Files: `parlor_room/remote/room_bridge.py`,
    `tests/test_remote_room_bridge.py`. After: 2 and 4.
    Tests: F29, F30, F31, F33, F34; a member request of a chat without `member` refused; a wrong token refused
    with the member's audit record; a request for a member of another host refused.

27. **build: The member socket of a connector.** Files: `parlor_room/remote/member_proxy.py`,
    `tests/test_remote_member_proxy.py`. After: 2.
    Tests: F34; a caller of another account refused before a byte is read; a caller outside the owner process's
    descendants refused; no request is repeated.

28. **build: An image for a remote member.** Files: `parlor_room/remote/room_images.py`,
    `tests/test_remote_room_images.py`. After: 2.
    Tests: F32 (the console's half); one transfer at a time for a host; the 60 second deadline; a member without
    a delivery row gets `404 no_image`.

29. **build: The image verb on a connector.** Files: `parlor_room/remote/member_images.py`,
    `tests/test_remote_member_images.py`. After: 2.
    Tests: F32 (the host's half): a cut answer leaves no named file.

### Windows

30. **build: A connector on Windows.** Files: `parlor_room/remote/private_files_windows.py`,
    `tests/test_remote_windows.py`. After: 2.
    The owner-only check of the folder and the file by their access lists, and the lock, with the calls that
    `windows_pipe.py` already has. Tests (they skip on other systems): a file that another account can read is
    refused; a reparse point is refused; a second connector is refused.

### The whole

31. **deep: Every restart of a send.** Files: `tests/test_remote_restarts.py`, `docs/remote-hosts.md`,
    `docs/using-the-page.md`. After: 18 and 19 to 25.
    A console, a connector and a fake gate that counts what it typed. The test stops one side at each point of
    section 5.3 (F19 to F22) and requires: the gate typed at most once, and the page's word is "Not confirmed"
    wherever the outcome is not known.

32. **deep: The room with a member on another host.** Files: `tests/test_remote_room.py`,
    `docs/room-runner.md`. After: 18 and 26 to 29.
    One local member, one live member and one runner on a connector: a mention, a wake, a reply, a lost answer
    (F29), a wake with no result (F31), an image, and a removal of the host during an open trigger (F33).

33. **mech: The upgrade guide.** Files: `README.md`, `docs/setup-and-recovery.md`. After: 31 and 32.
    The order of an upgrade (section 3.8), the first host from the grant to the first chat, the staging of a new
    certificate, and the one action for a stolen host.

### What can run together

| Step | Tasks that can run at the same time | Waits for |
|---|---|---|
| A | 1, 2 | this design |
| B | 3, 4 | 2 |
| C | 5 to 17 and 19 to 30 (25 tasks; 15 and 16 also wait for card-172) | 2; 17 for 3; 26 for 4 |
| D | 18 | 3 and 5 to 15 |
| E | 31, 32 | 18; 31 for 19 to 25; 32 for 26 to 29 |
| F | 33 | 31 and 32 |

No two tasks of one step name the same file. `docs/remote-hosts.md` is named by 18 and by 31, which are in
different steps.

**The longest chain** is six tasks: 2, 3, one task of step C, 18, 31, 33. The first version (section 2) is done
with step D.

## 8. Open points for the owner

1. **One listener or two.** This design gives the remote routes their own port, so that a firewall can keep agent
   hosts away from the page and browsers away from the remote routes, and so that a host cannot use up the page's
   16 workers (`server.py:155`). The other choice is one port with a path prefix. **Recommendation: two.**
2. **What the pin covers.** The whole certificate (simple, 10 lines, the Syncthing form), or only its public key
   (the kubeadm form), which would survive a renewal with the same key and needs a small DER reader in the
   product. **Recommendation: the whole certificate**, with its own certificate for ten years and the staging of
   section 4.4.
3. **Where a chat code is made.** Only at the console's terminal, as a sign-in link is, or also in
   **Settings → Hosts** for an owner of the site. **Recommendation: the terminal only.** A code admits a computer
   that will send text to the page, and the terminal is the one place a browser session cannot reach.
4. **The standing of an operator message at a member on another host.** In a local room it stands as text typed
   in the terminal. The message now crosses a network first. **Recommendation: keep it**, because the connector
   proves the console by its pin and the owner's member file still pins `local` or `shared`; say in the setup page
   that an owner who does not want it pins `shared`.
5. **A late receipt after a connector restart.** Today the send stays "Not confirmed" (F13, F21). The connector
   could keep the transcript position and a hash of the text in its journal and look once more after its start.
   **Recommendation: not in v0.4.** "Not confirmed" is true, and the user sees the transcript.
6. **The age of a key.** 30 days, replaced by the connector itself. **Recommendation: yes.** It costs the owner
   nothing and limits what a copied `connector.json` is worth.
7. **Decisions on permission prompts for a remote chat.** The design has the command and the one-decision rule
   (F26). The security model allows browser approvals only after a proof that requests and resolutions reach a
   second client. **Recommendation: keep `approvals` false for every remote grant in v0.4** and refuse `true` at
   start; turn it on with the provider's proof, in its own change.
8. **One connector for several accounts of one agent host.** It would need a connector with more rights than any
   owner. **Recommendation: no.** One connector for one account; two accounts of one computer are two host
   records.
9. **The remote listener without the v0.3 sign-in.** The roadmap says Parlor is never reachable from another host
   without sign-in. The remote routes need no browser sign-in, but **Settings → Hosts** needs the owner role.
   **Recommendation: a `remote` block refuses to start while the access file is version 1.**
10. **Windows as an agent host.** The connector itself is the standard library and runs there: `ssl`,
    `http.client`, `sqlite3`, and the owner-only checks through `windows_pipe.py` (task 30). What a Windows host
    can offer follows what its local adapters can do today: the Codex read link is read-only
    (`windows_codex.py`, security model), the Claude Code piece is a read-only observer
    (`windows_claude_observer.py:1`), and a room on Windows is refused (architecture, section 10.1, point 5).
    **Recommendation: in v0.4 a Windows agent host is view-only**: `send` and `member` are refused for a host
    whose connector says it runs on Windows, until the Windows gate has its own proof of the calling program.
    The connector runs there as a program of the signed-in account, not as a service of the system.
11. **The numbers of section 3.7** (40 seconds to "Not connected", 25 second polls, 8 hosts, 32 remote chats) are
    first values. **Recommendation: take them, and look again after two weeks of use.**
12. **Smaller states.** A state is at most 1 MiB and is sent whole. `zlib` of the standard library would cut it to
    a fraction, at the price of a limit on the unpacked size. **Recommendation: not in v0.4**; measure first.
