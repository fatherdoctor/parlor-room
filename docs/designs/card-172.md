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
7. **No second person before the checks exist.** The route that makes an account refuses until every conversation route
   enforces roles (section 11, task 26).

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
| `POST /api/send`, `POST /api/control` | operator | Every v0.1 and v0.2 gate. The author of a held send, once the queue of issue #22 exists |
| `POST /api/decision` | operator | The session's `approvals` flag and the adapter's checks |
| `GET /api/room/events`, `GET /api/room/history`, `GET /api/room/summary` | viewer | The projection of section 5.3 |
| `GET /api/room/image` | viewer | As today: the room and the image exist |
| `POST /api/room/send`, `POST /api/room/image` | operator | The operator pipeline |
| `POST /api/room/nudge` | operator | The word is in `offers` |
| `POST /api/room/mute`, `/remove`, `/add`, `/profile` | owner | The word is in `offers`; for `profile`, the checks of a chat name |
| `GET /api/mail`, `GET /api/mail/list`, `GET /api/mail/item` | viewer | The pair is in the caller's grants (section 7) |

Site settings and room settings have no route today. A later route brings its own row: owner.

Answers: `401` when the caller is not signed in, `403` for an action above the role, and the same `404` for a
resource that is hidden and one that does not exist. Private data keeps `Cache-Control: no-store`.

### 5.3 Projection by field

A route check is not enough, because one snapshot serves all roles.

- **Viewer session view.** `send` and `approvals` are false in the session description and the snapshot, `pending`
  is empty, and `controls`, the held queue and the pending count of the summary are left out. The v0.1 page already
  disables its composer and hides prompts on those flags, so a viewer needs no separate page code for sessions.
- **Viewer room view.** `room_generation`, `room`, `messages`, `earlier`, `images`, `members`, `removed`, `policy` and
  `mute` stay. `allowance` and `automation` are left out.
- **What a role may do with a member.** `offers` holds only the words whose route the role may call, so the page draws
  no dead entry.
- **Held sends** (with the queue of issue #22). An operator sees the count and state of every held send, and the text of
  their own only.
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
- **Held sends** (with the queue of issue #22). Each is bound to its author's account, device and the target generation.
  At dequeue the server
  checks all three again. A revoked device, a lost operator role or a changed conversation cancels the item without
  dispatch. An uncertain delivery is never retried.
- **Room posts.** Both posting roles map to the v0.2 operator principal. The sender ID is the account ID, so the
  duplicate key and the budget of five posts a minute belong to a person across their devices. The role is checked
  before the duplicate lookup. The pipeline order, fanout, mentions, triggers, wake limits and receipts do not change.
  The snapshot and the history name the authors under `people`, and the page shows the account's label beside a human
  post. The member feed that agents read shows "operator" only, so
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
  in `core/slots.js` that are open to everyone: Devices. "This device" is no entry of the slot: `settings/dialogs.js`
  draws it last, for everyone. So the v0.2 settings sections need no edit, and a new section is hidden until someone
  decides otherwise. A viewer sees a "View only" line in place of the room's message bar. The server refuses the same
  actions regardless.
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
| http | `server.py`, `routes.py`, `main.py` (new: `main()` moved out of `server.py`) | Resolve the principal, `PERMISSIONS`, two modules in the tuple, `--account` on the command line |
| sessions | `sessions_api.py`, `sessions.py`, the queue module of issue #22 | Projection by role, authored held sends, the call to `mail.parse_pairs` |
| room | `room/api.py`, `room/api_images.py` | Account ID as sender and as the name of both budgets, projection by role |
| room, before sign-in | `room/roster.py` (new, moved out of `room/members.py`), `private.py` (new) | The clean ground of section 11: no new behavior |
| room, replies | `room/triggers.py`, `room/pipeline.py`, `room/store.py`, `room/fanout.py` | A final message names its ask; a call that broke off has a visible end |
| mail (new) | `mail.py`, `mail_api.py` | The folder reader and the three routes |

**Browser** (under `parlor_room/web/`)

| Module | Folder | Change |
|---|---|---|
| core | `core/`, `app.js`, `modules.js`, `index.html` | The `me` slice, the `/api/me` gate, purge on identity loss, capability on a slot entry. A new folder needs its line in `modules.js` and its stylesheet link in `index.html` |
| access (new) | `access/` | The sign-in shell, People, Devices |
| room-feed | `room-feed/index.js`, `room-feed/feed.js`, `room-feed/message.js` (new, moved out of `feed.js`) | The "View only" line; the label beside a person's post |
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
| A second person exists before every route knows roles | `POST /api/accounts` refuses until task 26, which comes after every check |
| A demoted person's open stream keeps running | The revision check each second. A test demotes during a stream and during a slow history read |
| A revoked device's queued send is delivered | The three checks at dequeue. A test revokes between enqueue and idle |
| A post budget per person, an image budget per device | An image binds to a post through the name of the post's budget (`room/images.py`, `attach`). Task 22 changes both names in one pull request |
| Two people redeem one link | One lock, one winner. A test races two redemptions |
| The last owner locks everyone out | The last-owner rule under the lock. `key` at the terminal recovers |
| A folder is swapped for a link after start | The recorded device and inode, the walk without links, the check on every read |
| Reading mail changes it | The reader has no write call. A test compares content, times, names and folder before and after repeated reads |
| A mail title carries markup | Text nodes only. A browser test with hostile text under the real header |
| A late mail answer lands in another person's view | The request generation, and a changed identity loads the page again. A two-tab test |
| An unconfirmed room post of one person appears for the next | The page keeps such a post in the tab's session storage. A changed identity clears it before the page loads again |
| The sign-in log leaks a key or address | The audit allow-list. A test calls `audit` with a `key` field and expects a failure |

## 10. Open points

1. **The mail file contract (section 7.1) is a proposal.** Confirm it against the real producer of the folders
   before task 10 starts. A different format changes `mail.py` only.
2. **Who may mute.** Mute, remove, add and the chat name of a member are owner-only here, and Nudge is for operators
   too. An operator mute only reduces automatic activity, so it could be allowed later. That is one word in
   `PERMISSIONS`.
3. **Head-of-line held sends.** A "Not delivered" item blocks the session's queue for everyone until its author or
   an owner removes it. If that proves awkward in use, a later change can skip to the next author's item.
4. **Windows.** Mail is refused there until the folder checks have an equivalent proof on that platform.
5. **Reading the action history.** Section 2 gives it to an owner, and no route or screen for it is designed. The
   records are in the server's log. **Recommendation:** leave it there in v0.3.
6. **An ask that only ran out of its hour.** Task 24 writes a notice when a call broke off, ran out of its time or was
   stopped. An ask that nobody answered simply ends today, and the room is meant to be quiet.
   **Recommendation:** no notice for it.
7. **The answer and its ask on the page.** Task 7 carries the link in the data. **Recommendation:** the page draws
   nothing for it in v0.3.
8. **"Mail behind a chat line"** stands in the roadmap for v0.3 and not in this design. **Recommendation:** move that
   row to the next version. A room can already link a reference to an outside address.

## 11. Build tasks

Each item is one pull request and one coding run of about 30 minutes, with its tests. **Sizes:** `mech` is an edit with
no design choice left. `build` is new code inside a settled interface. `deep` holds a security boundary or a race: its
pull request states the safety reasoning, adds tests that fail without the change, and gets a review by two different
models.

**How the plan is made wide.** Tasks that remove lines come first. Tasks 4 and 8 fix every shared name, for the server
and for the page. After them a task is built against those names, the fakes of `tests/v03_fakes.py` and the answers that
sections 5 and 7 describe. "After" names only what a task cannot be built without, or an earlier task that edits the
same file. No two tasks of one step name the same file. Words for the pages of `docs/` go into the pull request under
"For the docs"; only the task that names a page edits it.

**No second person before the checks exist.** This is a refusal in the code and not an order of the tasks:
`POST /api/accounts` answers `503 not_built` from task 4 on, and task 26 fills it.

**[Issue #22](https://github.com/fatherdoctor/parlor-room/issues/22) goes first** where the two meet. It edits
`sessions.py`, `snapshot.py` and `terminal_gate.py`, and it brings the queue that
[the page guide](../using-the-page.md) describes and the code does not have. Tasks 23 and 25 wait for it. Task 10 adds
one call to `sessions.py` and does not wait: whichever merges second takes the other's lines in.

All tests use invented data, temporary folders and local sockets.

### 11.1 The shared names

| Name | Meaning | Made by |
|---|---|---|
| `access.principal(token)` | `Principal(device_id, account_id, role, revision, mail)` of a cookie, or None | 4 for the file of today, where every valid cookie is one owner; 12 |
| `access.accounts()`, `access.change(edit)` | The accounts and devices without a digest; one read, `edit(record)` and write under the lock, with the last-owner rule | 12; the fake: 4 |
| `routes.PERMISSIONS`, `routes.capabilities(role)` | The minimum role of each route; the words `read`, `write` and `administer` that a role has, as the columns of section 2 | 4 |
| `enroll_limit.Limit.reserve(peer)`, `.give_back(peer)` | The seconds to wait, 0 when the try may go on; a success gives its place back | 9 |
| `mail.parse_pairs(config)`, `mail.Reader(pairs)` with `counts`, `page` and `item` | The checked pairs; the three reads of section 7.3 for one pair | 10; the fake: 4 |
| `core/me.js` | The store slice `me` with the answer of `/api/me`. Before task 16 it holds one owner | 8 |
| `provide(slot, { …, needs })` | The capability that an entry needs. A `settings` entry without one needs `administer` | 8 |
| `people` in the room's snapshot and history | The label of each account that wrote a message in it, by account ID | 22; used by 21 |

### 11.2 Step 1: remove, and fix the names

1. **mech: The tests of stubs and the exact-function tables go.** After: this design.
   Files: `tests/test_room_stubs.py`, `tests/test_room_pipeline.py`, `tests/test_room_members.py`.
   Delete the tests of a stub's behavior (55 of them are always skipped), the start-check tests with a missing mark, and
   the tables that list every function of a room module. The two checks of the fakes look only at the calls that a fake
   has. `test_room_pipeline.py` takes `main` from `parlor_room.__main__`, so task 2 does not meet it.
   Tests: a new top-level function in `room/policy.py` breaks no test; the rest passes unchanged. About 350 lines less.

2. **mech: `main()` out of `server.py`, and packages by pattern.** After: this design.
   Files: `parlor_room/server.py`, `parlor_room/main.py` (new), `parlor_room/__main__.py`, `pyproject.toml`, and the
   imports and patches of `tests/test_parlor_room.py`, `tests/test_http_bytes.py`, `tests/test_registry.py`,
   `tests/test_room_cli.py`, `tests/test_setup_refusals.py`, `tests/test_room_member_image.py` and
   `tests/test_first_setup.py`.
   Move the function as it is. `[tool.setuptools.packages.find]` with `parlor_room*` takes the place of the fixed list.
   Tests: every subcommand as before; the release check installs and starts the server.

4. **deep: The server's shared names.** After: this design.
   Files: `parlor_room/routes.py`, `parlor_room/access.py` (`principal` for the file of today),
   `parlor_room/access_api.py`, `parlor_room/mail_api.py` (both new, every route answers `503 not_built`),
   `tests/v03_fakes.py`, `tests/test_routes.py`.
   `PERMISSIONS` as section 5.2 has it, `capabilities`, the five fields on `Device`, two names in `MODULES`. The
   assertion that writes `routes.MODULES` a second time goes, and the test takes `main` from `parlor_room.__main__`.
   Tests: a route with no row and a row with no route are errors; every route of the real table has its row; the fake
   access and the fake reader answer in the shape of 11.1.

8. **build: The page's shared names.** After: this design.
   Files: `parlor_room/web/modules.js`, `parlor_room/web/index.html`, `parlor_room/web/core/slots.js`,
   `parlor_room/web/core/me.js` (new), `tests/test_page_names.js`, and the stubs that later tasks fill:
   `parlor_room/web/access/` with `index.js`, `people.js`, `people.css`, `devices.js` and `devices.css`, and
   `parlor_room/web/mail/` with `index.js`, `view.js` and `mail.css`.
   Two lines in the module list, three stylesheet links, the slot `view:mail`, `needs` on a slot entry.
   Tests: an entry that the role may not use is left out; a `settings` entry without `needs` is hidden from an operator;
   with the owner of today the page looks as before.

9. **build: The throttle and the audit fields.** After: this design.
   Files: `parlor_room/enroll_limit.py` (new), `parlor_room/audit.py`, `tests/test_enroll_limit.py`,
   `tests/test_audit.py`.
   Tests: both counters over a simulated clock, a success gives its place back, two peers, the six new fields, a role
   that is none of the three words, a `key` field fails.

10. **deep: Read mailbox pairs.** After: this design, and open point 1.
    Files: `parlor_room/mail.py` (new), `parlor_room/sessions.py` (the call of `parse_pairs`), `tests/test_mail.py`,
    `docs/configuration.md`.
    Tests: overlapping and swapped folders, links, special files, a second hard link, a wrong owner, each limit, invalid
    text, and unchanged content, times, names and folder after repeated reads; a configuration without `mail` is as
    before.

### 11.3 Step 2: twelve tasks at once

3. **mech: The stub machinery goes.** After: 1.
   Files: `parlor_room/room/__init__.py`, the line `BUILT = True` in the modules of `parlor_room/room/`, the three
   guards in `room/wake_owner.py`, `room/runner.py` and `codex_read_bridge.py`, and the assertions about `BUILT` and
   `ALLOW_STUBS` in the tests of those modules.
   Only deletions, one to eight lines in a file. `MODULES` stays for the order of the schemas, and the refusal of a room
   on Windows stays. Tests: a room starts; a room on Windows does not; no `BUILT` is left.

11. **deep: Ask the table on every request.** After: 2, 4 and 9.
    Files: `parlor_room/server.py`, `tests/test_server_roles.py`.
    The start check of the table, `403` above the role, the principal again at each look of a stream and before a slow
    answer, three streams for one person, the throttle at `/api/enroll`, the actor in each record.
    Tests: every route as each role and signed out, over the fake access; a demotion during a stream and during a
    history read; the slot limit; `429` with `Retry-After`; one body for every kind of bad key; a forwarded header
    changes nothing.

12. **deep: Version the access file.** After: 2 and 4.
    Files: `parlor_room/access.py`, `parlor_room/main.py` (`--account`), `tests/test_access_file.py`,
    `tests/test_access_accounts.py` (new), `tests/test_parlor_room.py`.
    Accounts, invitations, devices, revisions. `key` makes the first owner. Tests: refusal of a version-1 file, a
    redemption race, expiry, the fifth device refused with nothing evicted, one device revoked out of two, the
    last-owner rule, a link for a disabled account, malformed state.

13. **deep: Sessions by role.** After: 4.
    Files: `parlor_room/sessions_api.py`, `tests/test_sessions_roles.py`.
    The viewer's form is made from the answer that the session gives, so `sessions.py` and `snapshot.py` stay as they
    are. Tests: the key list of a viewer for the list, the summary, the stream and a page of history; an operator's
    answers are as before.

14. **deep: Accounts and devices.** After: 4.
    Files: `parlor_room/access_api.py`, `tests/test_access_api.py`.
    `GET /api/me`, the list and the change of an account, the revocation of a device. Making an account still refuses.
    Tests, over the fake: a stale revision, self-promotion, another person's device as operator, the last owner, no
    digest and no link in any answer.

15. **build: Serve mail to granted people.** After: 4.
    Files: `parlor_room/mail_api.py`, `tests/test_mail_api.py`.
    Tests, over the fake reader: a pair outside the grants and an unknown pair give the same `404` before the reader is
    asked; filters, search and pages; a grant lost between two pages; an incomplete scan; no mail route has another
    method than `GET`.

16. **build: Identity before anything else.** After: 8.
    Files: `parlor_room/web/app.js`, `parlor_room/web/core/me.js`, `parlor_room/web/core/stream.js`,
    `tests/test_core_identity.js`.
    `/api/me` comes first. A lost or changed identity ends the streams, clears the saved room posts and loads the page
    again, so nothing of the person before is left in memory. Tests: no other request before `/api/me`; two tabs; a
    changed account; a late event after sign-out.

17. **build: The People section.** After: 8.
    Files: `parlor_room/web/access/people.js`, `parlor_room/web/access/people.css`, `notices/access.txt`,
    `tests/test_access_people.js`.
    Tests: a role change and a mail grant with the account's revision; the command for a new link; a refusal is words
    on the page; hostile text in a label.

18. **build: The Devices section.** After: 8.
    Files: `parlor_room/web/access/devices.js`, `parlor_room/web/access/devices.css`, `tests/test_access_devices.js`.
    Open to everyone. "Sign out this device" stays where it is, in `settings/dialogs.js`. Tests: revoking one of two
    own devices; an owner sees all by account; a viewer sees their own.

19. **build: The mail view.** After: 8.
    Files: `parlor_room/web/mail/index.js`, `parlor_room/web/mail/view.js`, `parlor_room/web/mail/mail.css`,
    `notices/mail.txt`, `tests/test_mail_view.js`.
    Tests: a stale search answer, hostile text, an incomplete scan, an empty and a failed folder, the place in the list
    after Back, and the room as it was.

20. **build: A viewer in a room.** After: 8.
    Files: `parlor_room/web/room-feed/index.js`, `tests/test_room_view_only.js`.
    The line "View only" in place of the message bar, and no chat-name controls without `administer`. The menu of a face
    needs nothing: it draws the words of `offers`. Tests: a viewer and an operator, 360 px wide.

21. **build: The name beside a person's post.** After: 8.
    Files: `parlor_room/web/room-feed/message.js` (new), `parlor_room/web/room-feed/feed.js`,
    `tests/test_room_feed.js`.
    First move `Message()` and its helpers out of `feed.js` as they are. Then a post of another person shows the label
    from `people`, and an own one still says "You". Tests: two people, a post from before the upgrade ("Operator"), an
    account that is gone.

### 11.4 Step 3

5. **deep: One check for owner-only files, first half.** After: 3.
   Files: `parlor_room/private.py` (new), `parlor_room/room/runner.py`, `parlor_room/room/wake_stamp.py`,
   `parlor_room/room/wake_ledger.py`, `parlor_room/room/wake_owner.py`, `tests/test_private.py`.
   `file(info)`: a regular file of this account with mode 0600. `folder(info)`: a folder of this account with no right for
   anybody else. The copies differ today: a folder with mode 0500 passes for the stamp file and is refused for the
   runner. Tests, one table: owner, kind and each mode, for both calls.

6. **mech: The roster out of `members.py`.** After: 3.
   Files: `parlor_room/room/roster.py` (new), `parlor_room/room/members.py`.
   Move `Site`, `Removal`, `Profiles` and `Roster` as they are; `members.py` imports them, so no caller changes. The
   proof of a caller, the verbs and the socket stay. Tests: the existing ones, unchanged.

7. **build: A final message names the ask that it answers.** After: 3.
   Files: `parlor_room/room/triggers.py`, `parlor_room/room/pipeline.py`, `parlor_room/room/store.py`,
   `parlor_room/room/fanout.py`, `tests/test_room_triggers.py`, `tests/test_room_store.py`, `tests/test_room_fanout.py`.
   `consume` gives the `seq` of the message that asked, as `working` does, and the reply keeps it in the column `for_seq`
   that is there today. The page's event and a member's `read` give the ID of that message as `in_reply_to`. No new
   column. In `read`, a message of a person is always from `operator`, whatever its sender ID is; task 22 needs it.
   Tests: a reply, a reply by handoff, a message that answers nothing, an ask that was pruned, a row from before the
   change, a payload that names an ask of its own.

22. **deep: Room posts by person, and the room by role.** After: 3 and 4.
    Files: `parlor_room/room/api.py`, `parlor_room/room/api_images.py`, `tests/test_room_api.py`,
    `tests/test_room_api_images.py`.
    The account ID as the sender of a post, and as the name of the budgets of posts and of images, both in this pull
    request. `people`. The viewer's room without `allowance` and `automation`, and `offers` with only the words that the
    role may use. Tests: one budget across two devices; an image sent from one device and posted from the other; the same
    `client_msg_id` from two people; a refused post opens no trigger and no wake; the key list of a viewer.

23. **deep: Held sends by author.** After: 13, and issue #22.
    Files: the queue module that issue #22 makes, `parlor_room/sessions.py`, `parlor_room/sessions_api.py`,
    `tests/test_held_authors.py`.
    Tests: the text for its author only; an owner removes without reading; a stale target; a revocation and a demotion
    between enqueue and dispatch; nothing is sent twice.

### 11.5 Steps 4 and 5: the whole

24. **build: A call that broke off has a visible end.** After: 7.
    Files: `parlor_room/room/triggers.py`, `tests/test_room_triggers.py`.
    When a member ends an ask with `failed`, `timeout` or `stopped`, the room writes one notice with the `for_seq` of
    the ask. The room already says "Wakes stopped for …" and names the limit of handoffs; those stay the only others.
    Tests: one notice for one ask, also after a repeat and a restart; none after `declined`; none after a reply.

25. **deep: One check for owner-only files, second half.** After: 5 and 7, and issue #22.
    Files: `parlor_room/terminal_owner.py`, `parlor_room/terminal_gate.py`, `parlor_room/codex_read_bridge.py`,
    `parlor_room/first_setup.py`, `parlor_room/room/store.py`, `parlor_room/room/cli.py`.
    The copies in these six files use `private.py`. Tests: the existing ones of each file; a database with mode 0400 is
  refused
    with words that name the mode.

26. **deep: The second person.** After: 10, 11, 12, 14, 15, 22 and 23.
    Files: `parlor_room/access_api.py`, `tests/test_second_person.py`.
    `POST /api/accounts` makes an account. This is the first moment at which two people can exist, so the test runs the
    real server with the real access file: every route of the table as owner, operator, viewer and signed out; a role
    change ends that person's streams and devices and no other's; no label in what an agent reads; `key` recovers with
    two owners.

27. **build: The page with two people.** After: 16 to 21, and 26.
    Files: `tests/test_multiuser.js`.
    The first owner, a second person, two devices, a viewer in a chat, in a room and in Mail, and one revoked device.

28. **mech: The pages of the documentation.** After: 26.
    Files: `docs/architecture.md`, `docs/security-model.md`, `docs/using-the-page.md`, `docs/setup-and-recovery.md`,
    `README.md`, `AGENTS.md`.
    The words that each pull request left under "For the docs", the module tables of section 8 and the upgrade guide.

### 11.6 What can run together

| Step | Tasks that can run at the same time | Count | Waits for |
|---|---|---|---|
| 1 | 1, 2, 4, 8, 9, 10 | 6 | this design; 10 also for open point 1 |
| 2 | 3, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21 | 12 | 3 for 1; 11 for 2, 4, 9; 12 for 2, 4; 13 to 15 for 4; 16 to 21 for 8 |
| 3 | 5, 6, 7, 22, 23 | 5 | 5, 6, 7 for 3; 22 for 3, 4; 23 for 13 and issue #22 |
| 4 | 24, 25, 26 | 3 | 24 for 7; 25 for 5, 7 and issue #22; 26 for 10, 11, 12, 14, 15, 22, 23 |
| 5 | 27, 28 | 2 | 26; 27 also for 16 to 21 |

**The longest chain** is five tasks: 1, 3, 22, 26, 27. A second of the same length is 4, 13, 23, 26, 27, and it also waits
for issue #22. When that issue is late, everything but 23, 25, 26, 27 and 28 can still be built.

The numbers 4 (the policy table) and 8 (the capability of a slot entry) are kept, because later design pages name them.
