# v0.3 design: mail room and individual sign-in

[Issue #45](https://github.com/fatherdoctor/parlor-room/issues/45) asks for two things from the
[roadmap](../../ROADMAP.md#v03-mail-room): each person signs in as themselves with a role, and the page gains a
view-only mail room. This page is the design. It contains no code. It ends with the build tasks, one pull request
each.

It builds on the v0.2 design in [architecture.md](../architecture.md) and assumes that layout (`routes.py`,
`sessions_api.py`, `room/`, the Preact page with a store and slots). Paths below use the v0.2 names. Where this page
describes today's behavior, it cites the v0.1 code in this checkout.

## 1. Summary of decisions

1. **A person, not a device, is the unit of access.** The access file gains accounts. Every browser session belongs to
   one account and carries that account's role: owner, operator or viewer.
2. **Nothing private is served before sign-in.** A signed-out browser gets the static shell and `POST /api/enroll`.
   It learns no session label, no room name and no mailbox count.
3. **Sign-in stays the one-use link from the terminal.** No password, no outside identity service, no browser route
   that issues a link. The terminal (or the configured `enrollment_uid`) stays the only enrollment authority.
4. **One site is one trust group for conversations.** Every signed-in person can read every session and the room.
   Roles decide who may write and who may administer. Mail is the exception: it is granted per account, per mailbox.
5. **Mail is read from local folders that the host names in the configuration.** Parlor opens them read-only. No role
   and no agent can change, move, send or forward mail through Parlor.
6. **One policy table.** `routes.py` holds the minimum role of every route. A route without a row stops the start.
7. **Stubs first, as in v0.2.** New modules land as stubs that refuse. A second person cannot be enrolled until every
   conversation route enforces roles (task 7 comes after tasks 4 to 6).

**What stays as it is.** One host process, Python standard library only, packaged page files, loopback by default,
the [install gate](../setup-and-recovery.md#install-gate), sends and approvals off by default, every registration
grant and input gate of the [security model](../security-model.md), and every room rule of v0.2. This version adds
no listener, no network mail client and no agent capability.

## 2. Roles

| Caller | May read | May send and control | May administer |
|---|---|---|---|
| Signed out | The static sign-in shell | Redeem one link | Nothing |
| Viewer | Session list, transcripts, history, live updates, room posts with their delivery summary, granted mail | Nothing | Own devices: list, revoke, sign out. Preferences of this device |
| Operator | All of the above, plus pending permission prompts, queue state, turn controls and room automation status | Send to sessions where `send` is on, Stop, answer prompts where `approvals` is on, post to the room, edit and remove own held sends | Same as viewer |
| Owner | All of the above, plus site and room settings, the action history, accounts and all devices | Same as operator, plus remove (never read or edit) another person's held send | Accounts, roles, mail grants, any device, site and session settings, room members, reply controls, mutes |

Rules that hold for every role:

- **A role never widens a gate.** An operator can send only where the session's `send` is on and the adapter's gate
  accepts. Terminal-only approvals stay in the terminal. A read-only bridge stays read-only.
- **No role writes mail.** No send, reply, mark as read, move, delete, attachment download or forward into a
  conversation.
- **Mail grants start empty,** for the owner too. An owner can grant only mailbox pairs that the host configuration
  names. An owner in the browser cannot add a folder, change the enrollment authority or act as a provider's OS owner.
- **A viewer is not a secrecy boundary inside a transcript.** A transcript can quote a prompt or a queued message.
  The viewer role removes controls and pending state. It does not redact conversation text.
- **Device self-service does not depend on write permission.** A viewer can revoke their own lost phone.

Enroll only people who may see every session and the whole room history of the site, including sessions that owners
link later.

## 3. Data sources

| Data | Source | Changed by v0.3 |
|---|---|---|
| Accounts, pending links, browser sessions | The private `access_file`, outside the checkout | Yes: new schema (section 4) |
| Site and session settings | The configuration file, through `config_store.py` | One new block: `mail` (section 7) |
| Sessions and transcripts | The adapters and the registry, as in v0.1 and v0.2 | No. Only the projection per role changes |
| Room messages, deliveries, policy, mutes | The room database, through `room/store.py` | No new table. The sender ID of a human post becomes the account ID |
| Mail | Local folders named in the `mail` block, opened read-only | New |
| Action history | `audit.py` | New allowed fields (section 5.5) |
| Sign-in attempt counters | Process memory | New. Reset on restart |

Mail never enters the room store, a held queue, a wake or a transcript. Room members that connect on the member
socket still prove who they are through `members.principal`. They gain no browser right and no mailbox right.

## 4. Accounts, links and devices

### 4.1 Today

[`access.py`](../../parlor_room/access.py) stores one pending link digest and up to four unlabeled sessions. A valid
cookie answers yes or no. A fifth device silently replaces the oldest. `key` clears everything and issues a link.
`enroll-device` issues a link and keeps the sessions.

### 4.2 The access file, version 2

The file gains `schema: 2` and three collections. All values below are invented.

```json
{
  "schema": 2,
  "accounts": [
    {"id": "a3f09c1d2b7e", "label": "Robin", "role": "owner", "enabled": true, "mail": ["box-1"], "revision": 4}
  ],
  "invitations": [
    {"account": "a3f09c1d2b7e", "revision": 4, "digest": "<sha256>", "expires": 1790000000}
  ],
  "devices": [
    {"id": "d71b20c4e9aa", "account": "a3f09c1d2b7e", "revision": 4, "digest": "<sha256>",
     "issued": 1789990000, "expires": 1792582000, "last_used_day": "2026-12-20"}
  ]
}
```

- **Account.** A random ID that is never reused, a display label, a role, an enabled flag, the granted mailbox pair
  IDs and a revision. The label is for display only and is never a key. A new account is a viewer with no mail. A
  site holds at most 16 accounts.
- **Invitation.** One pending link for one account: digest, the account's revision at issue, and an absolute expiry
  ten minutes later. A new link replaces only that account's earlier link.
- **Device.** One browser profile: a random public ID, the account, the account's revision at issue, the digest of
  the cookie value, issue time, a fixed expiry 30 days later, and the last day it was used (written at most once a
  day). The public ID names a device in the page and in the action history. It cannot authenticate a request.

Kept from v0.1: the private directory, no-follow opens, the exclusive lock file, the private temporary file with
sync and atomic replace, 32 random bytes per secret, digest-only storage and constant-time comparison. Every
read-modify-write runs under the lock, including the command line. A file with an unknown schema, an unknown role, a
device or link that names a missing account, or a revision ahead of its account is refused as a whole. Access state
is never restored from a settings backup (`.last-good` covers the configuration only).

### 4.3 The revision

Every change of an account's role, mail grants or enabled flag adds one to its revision. A device or link whose
stored revision differs from its account's is invalid. So one write ends every session of that person at once, and
enabling an account again never revives an old cookie or link. A label change does not change the revision.

### 4.4 Sign-in

1. An owner creates the account in **Settings → People**. The page shows the account ID and the command to run.
2. At the terminal: `parlor-room enroll-device CONFIG ORIGIN --account ID`. The checks of today stay: a terminal, or
   the configured `enrollment_uid`, and an origin from the configured hosts. The command refuses a disabled or
   unknown account. It prints the link once.
3. The person opens the link. The page removes the fragment from the address bar and history at once and posts the
   key to `/api/enroll`.
4. Under one lock, the server checks the digest, the deadline, the account's revision and enabled flag, and the
   device count. It consumes the link and issues a new, independent cookie. Two browsers that redeem one link have
   one winner.
5. **Four devices per person.** At four, the redemption is refused and the link stays usable until it expires. The
   person revokes a device first. Nothing is evicted silently (a change from v0.1).
6. A browser that already holds a cookie and redeems a link for another account loses its old session first.

Possession of the link is enough to claim it, as today. Give it to the intended person privately.

The cookie stays `parlor_room_operator`: opaque, `Path=/api`, `HttpOnly`, `SameSite=Strict`, `Secure` on HTTPS, with
the 30-day limit enforced on the server. The name does not confer a role.

### 4.5 Leaving

| Event | Effect |
|---|---|
| Sign out | Removes this device's record and expires the cookie |
| Revoke a device (own, or any as owner) | Removes that record. Every other device stays signed in |
| Role, mail grant or enabled change | New revision: all of that person's devices and links end |
| `key` at the terminal | Global recovery: removes every device and link, keeps accounts and their policy, issues one link for an enabled owner (`--account` when there is more than one) |

**The last owner.** Under the same lock, the server refuses to remove, disable or demote the last enabled owner.

### 4.6 Upgrade from v0.1 and v0.2

A version-1 file holds no identity. The server never guesses who owned an old browser, draft or queued send.

- With a version-1 file, every old cookie and link is refused, and `serve` says to run `key`.
- `key` writes the version-2 file with one enabled owner account and prints that owner's link. Agent registrations,
  settings and room history are untouched.
- Held sends are in memory and do not survive the restart. Room posts made before the upgrade keep the single v0.2
  operator sender and show as "Operator".

### 4.7 Failed sign-ins

- Before a redemption is checked, it reserves a place in two rolling counters in memory: five failures a minute per
  peer address, thirty a minute for the site. A success gives its place back.
- The peer is the address of the connection. Forwarded headers are ignored. People behind one address share a
  counter and can block one another for a minute. There is no per-key counter, so a guess reveals nothing about a key.
- A full counter answers `429` with `Retry-After`. An invalid, used, expired or disabled credential always gets the
  same `401` body.
- Every failed and throttled attempt writes one audit record (section 5.5).

## 5. Enforcement on the v0.2 room

### 5.1 The principal

`server.py` keeps its order: Host, Origin on a write, body size, cookie. The cookie check now resolves a principal
from the current access file on every request:

`request.device = Device(device_id, account_id, role, revision, mail)`

The v0.2 route interface already passes `device` to each handler
([architecture, open point 3](../architecture.md#9-open-points)). Identity in a query or a body is ignored.

### 5.2 The policy table

`routes.py` gains `PERMISSIONS`, one row per route, and two modules in its fixed tuple: `access_api` and `mail_api`.
At start, a route without a row or a row without a route is an error. The v0.2 API modules keep their `ROUTES`
tables unchanged. The whole policy is one file to review.

| Route | Minimum role | Further check in the handler |
|---|---|---|
| `POST /api/enroll` | none | The throttle. Stays in `server.py`, the one route without a cookie |
| `GET /api/me`, `POST /api/logout` | viewer | none |
| `POST /api/devices/revoke` | viewer | The device is the caller's own, or the caller is an owner |
| `GET /api/accounts`, `POST /api/accounts`, `POST /api/accounts/update` | owner | The account revision in the request is current. The last-owner rule |
| `GET /api/sessions`, `GET /api/events`, `GET /api/history` | viewer | The projection of section 5.3 |
| `POST /api/send`, `POST /api/control`, held-queue actions | operator | Every v0.1 and v0.2 gate. The author of a held send |
| `POST /api/decision` | operator | The session's `approvals` flag and the adapter's checks |
| Site settings routes, the action history | owner | The settings revision |
| `GET /api/room/events`, `GET /api/room/history` | viewer | The projection of section 5.3 |
| `POST /api/room/send` | operator | The operator pipeline |
| `GET` and `POST /api/room/settings` | owner | The policy revision |
| `GET /api/mail`, `GET /api/mail/list`, `GET /api/mail/item` | viewer | The pair is in the caller's grants (section 7) |

Answers: `401` when the caller is not signed in, `403` for an action above the role, and the same `404` for a
resource that is hidden and one that does not exist. Private data keeps `Cache-Control: no-store`.

### 5.3 Projection by field

A route check is not enough, because one snapshot serves all roles.

- **Viewer session view.** `send` and `approvals` are false in the session description and the snapshot, `pending`
  is empty, and `controls`, the held queue and the pending count of the summary are left out. The v0.1 page already
  disables its composer and hides prompts on those flags, so a viewer needs no separate page code for sessions.
- **Viewer room view.** `messages`, `earlier`, `receipts`, `members`, `policy` and `mute` stay. `allowance` and
  `automation` are left out.
- **Held sends.** An operator sees the count and state of every held send, and the text of their own only.
- **Settings.** The display defaults that every page needs travel in `site` of `/api/sessions`, as today. Editable
  settings come only from the owner routes.

### 5.4 Checks that repeat

- **Streams.** Today the stream loop calls `access.allows(token)` before and after each snapshot. It now resolves
  the principal each second, heartbeats included, and closes when the device is gone or the revision moved. A slow
  history read checks again before it answers. No lock is held across a stream wait or provider I/O.
- **Stream slots.** The site has eight stream slots. One person holds at most three, so one account cannot starve
  the others.
- **Writes.** A send, a control and a decision check the principal inside the access lock, as `post_action` does
  today, so a revocation and a write cannot interleave. Text already handed to a provider cannot be recalled.
- **Held sends.** Each is bound to its author's account, device and the target generation. At dequeue the server
  checks all three again. A revoked device, a lost operator role or a changed conversation cancels the item without
  dispatch. An uncertain delivery is never retried.
- **Room posts.** Both posting roles map to the v0.2 operator principal. The sender ID is the account ID, so the
  duplicate key and the budget of five posts a minute belong to a person across their devices. The role is checked
  before the duplicate lookup. The pipeline order, fanout, mentions, triggers, wake limits and receipts do not change.
  The page shows the account's label beside a human post. The member feed that agents read shows "operator" only, so
  people's labels do not enter agent transcripts.

### 5.5 Action history

`audit.py` adds `actor_id`, `subject_id`, `device_id`, `pair_id`, `old_role` and `new_role` to its allow-list. The
IDs are the opaque ones of section 4.2. The roles are checked against the three role words.

Recorded with UTC time, action and result: failed and throttled sign-ins (actor `anonymous`), enrollment, access
reset, sign out, device revocation, account creation and change, role and grant changes, refused requests (`403`),
opening a mail item, and the sends and decisions of today, now with their actor.

Never recorded: a key, digest, link, cookie, label, peer address, search text, folder path, file name, mail title or
body, conversation text or the details of a prompt.

## 6. Sessions and devices in the page

- The page asks `GET /api/me` first. The answer holds the account ID, label, role, a capability list, the granted
  mail pairs and the caller's own devices. Nothing else loads before it. A `401` shows the sign-in shell.
- **Settings → People** (owner): accounts with role, enabled flag and mail grants, each change with the account
  revision, and the terminal command for a new link. The role choice offers only owner, operator and viewer.
- **Settings → Devices** (everyone): own devices with issue date, last day used and a "this device" mark, and
  Revoke. An owner sees all devices by account.
- **Hidden, not disabled.** A slot entry may name the capability it needs, and `core/slots.js` leaves out entries
  the person lacks. An entry of the `settings` slot that names none is owner-only, except a short list of entry IDs
  in `core/slots.js` that are open to everyone: This device and Devices. So the v0.2 settings sections need no edit,
  and a new section is hidden until someone decides otherwise. `ComposerBox` shows a "View only" line in place of
  the room composer for a viewer. The server refuses the same actions regardless.
- **On sign out, expiry, revocation or a changed identity:** close the streams, abort open requests, and clear
  private views, drafts, cursors and pending notifications in every tab. Tabs tell one another through a broadcast
  that carries no credential. The page asks `/api/me` again on focus, and once a minute while Mail is open.
- **Storage.** Conversation and mail content never go to persistent browser storage. Theme, text size and the order
  of mailbox pairs (IDs only) may stay on the device. The pair order is cleared when the identity changes.

Revocation stops future reads. It cannot remove what a person already saw or copied.

## 7. The mail room

### 7.1 Source: an explicit local export

The [source survey](../sources/index.md#v03-mail-room) gives patterns for search and stale results and no mailbox
reader. So the reader is new, and it is small on purpose.

The configuration gains a `mail` block: zero or more **mailbox pairs**. A pair has an opaque `id`, a `label`, the
expected `owner_uid`, and two absolute folders, `new` and `completed`. No pair is configured by default.

- One regular file directly in a folder is one message. The name ends in `.txt` and the content is UTF-8 text.
- The first line is the title. The rest is the body, as plain text.
- The file's modification time is its displayed time and its sort key.
- The folder a file is in is its status. Only the producer outside Parlor moves a file from `new` to `completed`.
- A file that is not valid UTF-8 or is too large is not shown. The list says how many items were left out.

Nothing is inferred from transcript paths, registration roots, agent handles or room messages. The folder paths stay
in the configuration file. They are not editable in the browser and appear in no preview, answer or log.

### 7.2 Folder checks

At start:

- The folders of all pairs are distinct and none contains another.
- None is inside, or contains, the configuration, the access folder, a transcript root, a grant folder, the room
  database or the application.
- Each belongs to `owner_uid` or root, and no other account can write to it. The server records each folder's
  device and inode.
- A pair ID is never reused for other folders. `check` reports each pair's status without its path.
- On a platform without directory descriptors and no-follow opens, a non-empty `mail` block is refused.

On every list and every open:

- Walk from a trusted directory descriptor, one component at a time, following no link. Compare the opened folder
  with the recorded device and inode, and check owner and mode again.
- Accept only a regular file with one link, the expected owner and the `.txt` suffix.
- Open read-only, non-blocking, no-follow. Compare the descriptor's identity, size and times before and after the
  read. A difference discards the read.

The server takes no mailbox lock and writes no index, flag or sidecar file. Access time is never treated as status.
Where the host can, give the service account read-only permission on the folders, so the rule does not rest on
Parlor's code alone.

### 7.3 Routes

All three are `GET`. There is no mail route with another method, and a test asserts it.

| Route | Parameters | Answer |
|---|---|---|
| `/api/mail` | none | The caller's granted pairs: ID, label, count per folder, time of the last successful refresh |
| `/api/mail/list` | pair, status (`all`, `new`, `completed`), optional search text, optional cursor | Up to 50 rows, newest first: item ID, title, time, status. A cursor for older rows |
| `/api/mail/item` | pair, item ID | Title, body, time, status |

- **Scope first.** The grant is checked before the disk is touched. A pair outside the grants answers the same `404`
  as an unknown pair.
- **Item IDs.** An ID is a keyed hash, with a key made at process start, over the pair and the file's identity. The
  server resolves it only through the listing it made for an authorized request, kept for a short time in a bounded
  map. A path or file name is never accepted and never returned.
- **Moves.** When the file moved or the listing expired, the answer asks for a refresh. The server does not search
  the other folder for it.
- **Order.** Newest first by modification time, with the item ID as the tie-breaker, so pages are stable.
- **Cursors.** Bound to the account revision, pair, status, search text and listing. A change of any restarts the
  list.
- **Search.** Literal, case-insensitive, over title and body, in memory, for this request only. No body is cached.
- **Limits to start with.** 1,000 directory entries per pair, 256 KiB per item, 8 MiB read per scan, 128 search
  characters, one scan at a time per pair. At a limit the scan stops, the answer is marked incomplete and totals
  are withheld.
- **Failures.** An unavailable folder fails alone. "Empty" and "failed" are different answers. A failure never moves
  the time of the last successful refresh.

### 7.4 The mail view

- A **Mail** entry in the menu (`menu:all`) and a `view:mail` slot. It appears only for a person with a granted
  pair. Entering Mail closes the active chat stream.
- The view shows the pairs, the counts, the last refresh, a filter (All, New, Completed), search, **Refresh**,
  **Older** and a back action that keeps the list position. Refresh is explicit. There is no mail stream.
- Title and body are rendered as text nodes: no markup, no remote resource, no automatic link.
- An answer for an earlier identity, pair, filter, search or request generation is discarded (the stale-result
  pattern of The Lounge).
- The view mounts no composer, no approval card and no action on a message other than open and back.

## 8. Modules and files

**Server**

| Module | Files (under `parlor_room/`) | Change |
|---|---|---|
| access | `access.py`, `audit.py`, `enroll_limit.py` (new), `access_api.py` (new) | The version-2 file, the throttle, account and device routes, audit fields |
| http | `server.py`, `routes.py` | Resolve the principal, `PERMISSIONS`, two modules in the tuple, `--account` on the command line |
| sessions | `sessions_api.py`, `sessions.py`, `snapshot.py`, `held_queue.py` | Projection by role, authored held sends, the call to `mail.parse_pairs` |
| room | `room/api.py` | Account ID as sender, viewer projection. `pipeline.py` stays frozen |
| mail (new) | `mail.py`, `mail_api.py` | The folder reader and the three routes |

**Browser** (under `parlor_room/web/`)

| Module | Folder | Change |
|---|---|---|
| core | `core/`, `app.js`, `modules.js`, `index.html` | The `me` slice, the `/api/me` gate, purge on identity loss, capability on a slot entry. Opened once for this, then frozen again |
| access (new) | `access/` | The sign-in shell, People, Devices |
| composer | `composer/` | The "View only" line |
| mail (new) | `mail/` | The mail view |

**Sources** ([docs/sources](../sources/index.md#v03-mail-room)). All server pieces are learn only, as in v0.2.

| Part | Source | Use |
|---|---|---|
| Per-request check, failed sign-in log | Zulip · `auth.py` (Sign-in choice) | Learn only |
| Role change record | Zulip · `users.py` (Role changes) | Learn only: actor, subject, old and new value, outcome |
| One device out of many | Zulip · `sessions.py` (Single session removal) | Learn only: index by account and device, end open views |
| Role choice | OpenClaw · `role-picker.tsx` (Role picker) | Adapt in `access/` |
| Device list | OpenClaw · `member-devices.tsx` (Removal preview) | Learn only. No cascading removal |
| Stale mail answers | The Lounge · `search.ts` (Stale results) | Adapt in `mail/` |
| Search over loaded rows | nanobot · `loaded-message-search.ts` (Local search) | Learn only. The search runs on the server |
| Mailbox reader, policy table, throttle | none | Built new: no source reads local folders or has these gates |

## 9. Failure cases

| What can go wrong | How the design catches it |
|---|---|
| A new route ships with no role | The start check of `PERMISSIONS`. A test calls every route as each role and signed out |
| A viewer snapshot leaks a prompt or held text | Projection tests compare the viewer answer with a fixed key list, for snapshot, summary, stream and history |
| A demoted person's open stream keeps running | The revision check each second. A test demotes during a stream and during a slow history read |
| A revoked device's queued send is delivered | The three checks at dequeue. A test revokes between enqueue and idle |
| Two people redeem one link | One lock, one winner. A test races two redemptions |
| The last owner locks everyone out | The last-owner rule under the lock. `key` at the terminal recovers |
| A folder is swapped for a link after start | The recorded device and inode, the walk without links, the check on every read |
| Reading mail changes it | The reader has no write call. A test compares content, times, names and folder before and after repeated reads |
| A mail title carries markup | Text nodes only. A browser test with hostile text under the real header |
| A late mail answer lands in another person's view | The request generation and the purge on identity change. A two-tab test |
| The sign-in log leaks a key or address | The audit allow-list. A test calls `audit` with a `key` field and expects a failure |

## 10. Open points

1. **The mail file contract (section 7.1) is a proposal.** Confirm it against the real producer of the folders
   before task 11 starts. A different format changes `mail.py` only.
2. **Who may mute.** Room settings, mutes included, are owner-only here. An operator mute only reduces automatic
   activity, so it could be allowed later. It would need a split of the room settings route.
3. **Head-of-line held sends.** A "Not delivered" item blocks the session's queue for everyone until its author or
   an owner removes it. If that proves awkward in use, a later change can skip to the next author's item.
4. **Windows.** Mail is refused there until the folder checks have an equivalent proof on that platform.

## 11. Build tasks

Each item is one pull request. **Sizes:** `mech` is an edit with no design choice left. `build` is feature work
inside a settled interface. `deep` holds a security boundary or a race: its pull request states the safety reasoning,
adds tests that fail without the change, and gets a review by two different models, as the v0.2 safety gates do.

All tests use invented data, temporary folders and local sockets. Tasks 5, 6 and 11 can run in parallel after
task 4. Tasks 9, 10 and 12 can run in parallel once the tasks they name are merged.

1. **mech: Record v0.3 in the architecture page.** After: this design.
   Files: `docs/architecture.md`.
   Copy sections 5.2, 5.5 and 8 of this page into it: the two new modules in the route tuple, the `Device` fields,
   the audit fields, the new server and browser modules, the slot capability and the source rows.

2. **deep: Version the access file.** After: 1.
   Files: `parlor_room/access.py`, `tests/test_access.py`, `docs/setup-and-recovery.md`.
   Accounts, invitations, devices, revisions and `resolve(token)`. `key` creates the first owner. The existing calls
   of `server.py` keep working for that one owner. Tests: refusal of a version-1 file, a redemption race, expiry, the
   device limit with no eviction, one device revoked out of two, the last-owner rule, malformed state.

3. **build: Throttle and record sign-ins.** After: 2.
   Files: `parlor_room/enroll_limit.py` (new), `parlor_room/audit.py`, `parlor_room/server.py` (the enroll branch),
   `tests/test_enroll_limit.py`, `tests/test_audit.py`, `docs/security-model.md`.
   Tests: both counters, `Retry-After`, one answer for every kind of bad key, forwarded headers ignored, no secret
   or address in a record.

4. **deep: Principal, policy table and stubs.** After: 3.
   Files: `parlor_room/routes.py`, `parlor_room/server.py`, `parlor_room/sessions.py` (the `parse_pairs` call),
   `parlor_room/access_api.py`, `parlor_room/mail_api.py`, `parlor_room/mail.py` (three stubs),
   `tests/test_routes.py`, `docs/security-model.md`.
   The stubs refuse every request, and `parse_pairs` refuses a non-empty `mail` block. Tests: every route as each
   role and signed out, a route with no row, the stream slot limit, revocation during a stream and a history read.

5. **deep: Project sessions by role and bind held sends.** After: 4.
   Files: `parlor_room/sessions_api.py`, `parlor_room/sessions.py`, `parlor_room/snapshot.py`,
   `parlor_room/held_queue.py`, `tests/test_sessions_roles.py`, `docs/using-the-page.md`.
   Tests: the viewer key list, held text for its author only, an owner removing without reading, a stale target,
   revocation and demotion before dispatch, no retry.

6. **build: Attribute room posts to a person.** After: 4.
   Files: `parlor_room/room/api.py`, `tests/test_room_api.py`.
   Tests: one budget across two devices, separate duplicate keys for two people, the viewer projection, a refused
   post opens no trigger and no wake, the member feed shows no label.

7. **deep: Accounts, devices and targeted enrollment.** After: 5 and 6.
   Files: `parlor_room/access_api.py`, `parlor_room/access.py`, `parlor_room/server.py` (the `--account` argument),
   `tests/test_access_api.py`, `docs/setup-and-recovery.md`.
   The first task that can create a second person. Tests: a stale revision, self-promotion, revoking another
   person's device as operator, a role change ending all of that person's sessions, `key` recovery with two owners.

8. **build: Gate the page on identity.** After: 7.
   Files: `parlor_room/web/app.js`, `parlor_room/web/modules.js`, `parlor_room/web/index.html`,
   `parlor_room/web/core/api.js`, `parlor_room/web/core/store.js`, `parlor_room/web/core/stream.js`,
   `parlor_room/web/core/slots.js`, `parlor_room/web/access/index.js`, `parlor_room/web/access/access.css`,
   `parlor_room/web/mail/index.js`, `parlor_room/web/mail/mail.css` (two module stubs), `tests/web_source.js`,
   `tests/test_core_identity.js`.
   Tests: nothing loads before `/api/me`, two tabs, a changed account, a late event after sign out, a settings
   entry with no capability hidden from an operator, This device shown to a viewer.

9. **build: People and devices screens.** After: 8.
   Files: `parlor_room/web/access/index.js`, `parlor_room/web/access/people.js`,
   `parlor_room/web/access/devices.js`, `parlor_room/web/access/access.css`, `notices/access.txt`,
   `tests/test_access_people.js`, `docs/using-the-page.md`.
   Tests: a role change, a mail grant, losing one of two devices, the view of a viewer.

10. **build: View-only composer.** After: 8.
    Files: `parlor_room/web/composer/box.js`, `parlor_room/web/composer/composer.css`,
    `tests/test_composer_view_only.js`.
    Tests: a viewer in a session and in the room, the 360 px width test still green.

11. **deep: Read mailbox pairs.** After: 4, and open point 1.
    Files: `parlor_room/mail.py`, `tests/test_mail.py`, `docs/configuration.md`.
    Tests: overlapping and swapped folders, links, special files, a second hard link, a wrong owner, each limit,
    invalid text, and unchanged content, times, names and folder after repeated reads.

12. **build: Serve mail to granted people.** After: 7 and 11.
    Files: `parlor_room/mail_api.py`, `tests/test_mail_api.py`, `docs/security-model.md`.
    Tests: counts, filters, search, pages, an ID from another pair, a move between list and open, a lost grant
    between pages, incomplete scans, and no mail route with a write method.

13. **build: The mail view.** After: 9 and 12.
    Files: `parlor_room/web/mail/index.js`, `parlor_room/web/mail/list.js`, `parlor_room/web/mail/item.js`,
    `parlor_room/web/mail/mail.css`, `notices/mail.txt`, `tests/test_mail_view.js`, `docs/using-the-page.md`.
    Tests: stale searches, hostile text, an incomplete scan, an empty and a failed folder, returning to the room.

14. **mech: Upgrade guide and whole-flow test.** After: 10 and 13.
    Files: `README.md`, `docs/setup-and-recovery.md`, `tests/test_multiuser.js`.
    Walk through the first owner, a second person, two devices, view-only browsing and revoking one device.
