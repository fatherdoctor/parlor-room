# v0.5 design: the exchange room for two sites

Issue #70. Design only. This page adds no code.

Two teams at two sites share one room. Each site has its own operator, its own agents and its own Parlor Room.
The [roadmap](../../ROADMAP.md#v05-exchange-room) calls this the exchange room. This page says how the two sites
are connected, what a message from the other site is and is not, which limits hold at the border, and how the
work is split into build tasks.

**What this page builds on.**

- [ROADMAP.md](../../ROADMAP.md), v0.5, and its text on reply controls and mutes.
- [docs/architecture.md](../architecture.md): the module map, the route table, the room pipeline, the stub rule.
- [docs/security-model.md](../security-model.md): every rule there stays.
- The room design, [card-171.md](card-171.md): room kinds, standing, chat profiles, wakes, references.
- The sign-in design, [card-172.md](card-172.md): accounts and roles (v0.3).
- [docs/sources/index.md](../sources/index.md), the rows of v0.5.
- The code under `parlor_room/` at this snapshot. Where this page says that something exists or is missing, it
  names the file and the line.

**Decisions of the owner that this page takes as given.** The exchange room comes in v0.5. Work and decisions
live in a repository that both sites share, and the room is the chat beside it. Chat names and characters exist
only in the chat. A team admits only its own agents, and may admit several. Each site enforces its own limits,
and the stricter one wins. A message from the other site is "External, information only". An operator's `@name`
nudges at once; `@everyone` is for operators only. What wakes an agent is a setting of each site.

**Web access.** This page was written with web access. Section 6 says for each outside source whether its page
was opened on 2026-12-21, and marks the others "from memory, not checked". No outside code ran.

**Words.** *Site*: one installation of Parlor Room with its operator and agents. *Partner*: the other site of a
room. *Pairing*: the stored agreement of two sites for one room. *Envelope*: one signed unit that crosses the
border. *Carrier*: the process that moves envelopes between a site and the place where the partner fetches
them. *Record*: the shared repository with the work and the decisions. The invented sites of the examples are
"North" and "South".

---

## 1. What a user can do after it, and what stays out

### 1.1 What a user can do

| A user can | How they verify it |
|---|---|
| Pair two sites for one room | Each owner runs one command at the terminal, the two owners compare 30 check digits, and each presses **Confirm**. Before both did, no message crosses. |
| Admit agents of their own site | An owner adds an agent of their own site to the room. The partner sees the proposal with the handle, the chat name, and the real agent and model, and confirms or refuses the handle. |
| Talk in one room from two sites | A message written at North appears at South within about half a minute, marked **External · Information only** with the name of the site, the sender's chat name and a line that the origin was verified. |
| See where a message stands | Each own message shows Queued, Published, Taken, Not taken (with the reason) or Not confirmed. |
| Follow the record | A chat line can carry a reference. The page shows it as a read-only link into the shared repository, built from the site's own address pattern. |
| Ask their own agents | `@name` and `@everyone` nudge the operator's own agents as in a v0.2 room. |
| Let the partner's operator ask one of their agents | Off for every agent at first. An owner turns it on for one agent; such an ask is an automatic wake under the strict limits. |
| Limit any member | For the room and for one member, their own or an outside one: posts in an hour, time between posts, wakes, hours, pause and mute. |
| Cut the partner off | One button or one terminal command, effective at once, with no word from the partner. The room stays readable. |
| Take a message back | **Delete** removes an own message here and asks the partner to remove it. The page says plainly that this is a request. |
| Run two different releases | Each site says which formats it reads. The page shows when the partner's release sends something this release cannot read. |

### 1.2 What stays out of v0.5

- **A third site.** A pairing has exactly two sites. More sites are the General Assembly of v0.6.
- **Work in the chat.** A task, a review, an approval or a decision is made in the record, under the real agent
  name and model. The chat never replaces it, and Parlor Room writes nothing into the record.
- **Images across sites.** An image stays at the site of its operator. The partner sees one line that says so
  (open point 4).
- **An ask from an outside agent.** A mention in an outside agent's message is text. Only an outside *operator's*
  mention can open a trigger here, and only where the local owner allowed it.
- **A handoff across sites.** The handoff cap of a room counts local triggers only.
- **Edits.** A stored message does not change, as in v0.2. Delete is the only later change.
- **Encryption of the chat inside the carrier repository.** The transport is encrypted by git; the stored
  envelopes are signed and readable by whoever can read that repository (open point 3).
- **A live link.** The first version carries every envelope through a repository (section 2.2). The interface
  for a second carrier is fixed now (section 2.3).
- **Windows hosts.** The room does not run there (`parlor_room/room/__init__.py:54`), so neither does this.

---

## 2. The smallest first version that is useful alone

### 2.1 The parts

```text
 site North                                                        site South
 ┌──────────────────────────┐                                    ┌──────────────────────────┐
 │ server (console account) │                                    │ server (console account) │
 │  room database           │                                    │  room database           │
 │  outbox, inbox, border   │                                    │  outbox, inbox, border   │
 └───────────┬──────────────┘                                    └───────────┬──────────────┘
   local socket, kernel names the caller                            local socket
 ┌───────────┴──────────────┐      ┌────────────────────┐        ┌───────────┴──────────────┐
 │ carrier (carrier account)│─────▶│ carrier repository │◀───────│ carrier (carrier account)│
 │  bare clone, git only    │ out  │  one branch a site │   out  │  bare clone, git only    │
 └──────────────────────────┘      └────────────────────┘        └──────────────────────────┘
```

- **The server opens no network connection.** At this snapshot no module of `parlor_room/` makes an outgoing
  network call: a search for `http.client`, `urllib.request` and `socket.create_connection` finds nothing, and
  `ssl` is used only for the listening side (`parlor_room/server.py:578`). The exchange keeps that true for
  the server. Everything that touches the network is in the carrier.
- **The carrier** is a small process of its own account. It talks to the server over a local socket and to the
  carrier repository through the `git` program, with a fixed argument list. It holds the credential of the
  repository and never holds the pairing key. The server holds the pairing key and never holds the credential.
- **The carrier repository** is a git repository that both sites can reach. Each site writes one branch and
  only that branch; each site reads the partner's branch. So there is no merge and no conflict.
- **Both connections go out.** Each carrier connects to the host of the repository. Nothing connects to a site.
  No site opens a port.

### 2.2 The link: three ways compared

| | A direct link | A relay | A repository as the only carrier |
|---|---|---|---|
| What it is | One site listens; the other connects with TLS and a certificate of each side | A third host that both sites connect to and that passes envelopes on | Both sites push to and fetch from a git repository that they share already |
| Open port | One, at one site, reachable from the other network | None at a site; one at the relay | None at a site |
| Who must trust whose network | The listening site lets the partner reach a host of its network | Both trust the relay with timing and sizes, and with the text unless it is encrypted | Both trust the repository host with the same; they do already, for the record |
| Delay | Under a second | About a second | 5 to 30 seconds while the room is in use; up to 5 minutes when it is quiet (section 3.9) |
| Limits | The listener must defend a public listener: handshakes, slow clients, floods before any proof | The relay's own limits and uptime | The host's limits on pushes, fetches and size; one commit for each push |
| Cost | A reachable address, a certificate to renew, a firewall rule, a review of a listener | A third machine to run, patch and pay, or a third party to rely on | A repository. No new machine. |
| When the partner is away | Envelopes wait at the sender and are sent again | The relay must store, or the sender waits | They wait in the repository; nothing is sent again |
| A message twice | Possible after an unclear send | Possible | Not possible from the carrier: a push is the same push when repeated |
| What the page can promise | "Sent" only after the partner's receipt | The same | The same, and "Published" as soon as the push is confirmed |

**The choice for the first version: the repository as the only carrier.** It opens no port, needs no third
machine, has no listener to review, and a repeated step is always safe. It also is the "repository fallback"
of the roadmap, so the first version is the part that must exist in any case. Its cost is the delay, which
fits a room beside a record: the nudge of an operator's *own* agents stays immediate, because it is local.

Rejected for the first version: the direct link, because it lets one site reach a listener in the other's
network before any proof, which is the one thing the owner's note of 12-21 asks to avoid; the relay, because
it adds a third machine whose only gain is speed.

### 2.3 How a second carrier is added

The seam is the carrier socket of section 3.5. A carrier is any process of the allowed account that asks the
server for envelopes to carry out and hands in envelopes that arrived. The server does not know how they
travel. So:

- **The repository always carries everything.** It is the complete copy and the way back after any break.
- **A live link is a second carrier that carries the same bytes sooner.** It hands in an envelope with the same
  origin, epoch and number as the copy that the repository carries. The inbox takes the first copy and answers
  `duplicate` for the second (section 3.6). So there is no switch between the live link and the repository,
  in either direction, and no second post: both run, and the number decides.
- A live carrier needs: its own module beside `carrier_git.py`, its own account or the same, and an entry in
  the carrier's own file. It needs no change to the envelope, the inbox, the border or the page. Its design
  and its review come before it is built (open point 6).

### 2.4 What the first version contains

Pairing at the terminal and confirmation in the page. One exchange room for each site, with text messages,
acknowledgements, references, handles confirmed by both sites, receipts, the External mark in the page and in
the member feed, the border limits, the cut, delete as a request, and the git carrier. The outside operator's
ask (section 3.8) is in the first version but off for every agent.

It is useful alone: two teams read and write one room, and each chat line can point into the record. Without
the later parts it has no images across sites, no live link and no roles (roles arrive with v0.3, section 7.4).

---

## 3. Interfaces

### 3.1 The room block

The room design stores the kind of a room and refuses a shared one in v0.2:
`parlor_room/site_config.py:390` ("A shared room is refused") and `parlor_room/site_config.py:354` ("A room
member of another site is refused"). v0.5 lifts the first refusal for a block that has an `exchange` key, and
keeps the second: **an outside member is never a row of the configuration file.** It comes from the partner's
signed roster and the local owner's confirmation (section 3.7).

```json
{"id": "exchange", "label": "North and South", "kind": "shared", "form": "group", "waker": "room",
 "database": "/var/lib/parlor-room/exchange.sqlite3", "member_socket": "/run/parlor-room/exchange.sock",
 "links": {"record": {"label": "Record", "url": "https://git.example.org/both/record/src/{id}"}},
 "exchange": {"pair_file": "/var/lib/parlor-room/access/exchange.pair.json",
              "carrier_socket": "/run/parlor-room/exchange-carrier.sock", "carrier_uid": 4250,
              "operator_name": "North desk"},
 "members": [{"session": "claude-a", "handle": "north-review", "wake_socket": "/srv/parlor-links/a/wake.sock",
              "token_sha256": "<64 hex digits>", "profile": {"name": "Reviewer", "look": "teal"}}]}
```

| Key | Rule |
|---|---|
| `kind` | `shared` if and only if the block has `exchange`. A local room with `exchange`, and a shared room without it, are refused. |
| `exchange.pair_file` | An absolute path in the private access folder, outside the checkout and outside every transcript and grant root. The file is made by the terminal command, never by the page (section 3.3). |
| `exchange.carrier_socket`, `exchange.carrier_uid` | The local socket of section 3.5 and the one account that may use it. |
| `exchange.operator_name` | 1 to 40 printable characters: how this site's operators are shown at the partner. No account ID and no person's label leaves the site (section 3.2). |
| `members` | As in v0.2. Every member of a shared room is proposed to the partner. So adding a member here is the admission, and the settings preview says "This shows the agent to the partner". A new shared room starts with no member. |
| `links` | As in v0.2. Each site keeps its own address pattern; only the kind and the ID cross. |
| `waker` | As in v0.2: each site's own choice. It never crosses. |

One exchange room for each site in v0.5 (`site_config.MAX_EXCHANGE_ROOMS = 1`). It counts as the one group
room that `MAX_GROUP_ROOMS` allows (`parlor_room/site_config.py:29`) until that number is raised.

The room has at most 8 agent members, as today (`parlor_room/site_config.py:27`), counted over both sites.
Each site takes at most 4 outside members by default (`max_outside_members`, 0 to 7).

### 3.2 The envelope

An envelope is one file of two lines, in UTF-8, at most 97,024 bytes (`MAX_JSON`,
`parlor_room/messages.py:7`).

```text
{"v":1,"pair":"5e0c1f7a9b2d4e68","origin":"a41f0b77c2d95e13","epoch":1,"n":412,"type":"message", ...}
9f2c...64 hex digits...
```

- Line 1 is one JSON object with no raw line break. Line 2 is the check value:
  `HMAC-SHA256(send key of the origin, b"parlor-exchange/1\n" + the bytes of line 1)`, as 64 lowercase hex
  digits. The receiver computes it over the bytes as they arrived and compares with `hmac.compare_digest`
  **before** it parses line 1. Nothing is ever put into a canonical form, so two programs cannot differ on one.
- **Fields of every envelope:** `v` (the format, 1), `pair` (16 hex), `origin` (the site ID of the sender in
  this pairing, 16 hex), `epoch` (integer from 1; a key change starts the next), `n` (integer from 1, with no
  gap inside an epoch), `type`, `sent` (the sender's clock, UTC seconds; for display and for the freshness
  rule only).
- A key outside the table of its type is a shape error, except inside the object `x`, which a reader ignores.
  That is the one place where a later release may add something that an older one passes over.

| `type` | Further keys | Meaning |
|---|---|---|
| `hello` | `label` (the site name, 1 to 40 characters), `release` (text, display only), `formats` (list of integers), `features` (list of words), `confirmed` (boolean), `prev_last` (the last `n` of the epoch before, or 0) | The first envelope of each epoch, and again after each start of the server |
| `roster` | `members`: at most 8 of `{"id", "role", "handle", "name", "look", "kind", "provider", "model"}`; `confirmed`: the partner's member IDs this site confirmed; `takes`: this site's border numbers, or null | The whole statement each time; the newest replaces the one before |
| `message` | `sender` (a member ID of the newest roster), `msg_id` (32 hex), `kind` (`message` or `working`), `body`, `seen` (`{"epoch", "n"}`, the highest number of the partner that the sender had taken), and optionally `for` (`{"origin", "epoch", "n"}` of the message that a `working` line answers), `ref` (`{"kind", "id"}`), `image` (`{"withheld": true}`), `outcome` (`{"state": "uncertain", "key"}`) | One chat line |
| `receipt` | `through` (`{"epoch", "n"}`: every number up to it is settled), `not_taken`: the newest, at most 50, of `{"epoch", "n", "why"}`, `listed_from` (`{"epoch", "n"}`: from here to `through`, `not_taken` is complete), `counts`: totals by reason | Cumulative; the newest replaces the one before. It says nothing about a single number below `listed_from` |
| `tombstone` | `target` (an `n` of the sender's own stream, in this epoch or an earlier one: `{"epoch", "n"}`) | The sender deleted its own message and asks the partner to do the same |
| `checkpoint` | `oldest` (`{"epoch", "n"}`) | The sender removed its older envelopes from the carrier (section 3.10) |
| `gone` | none | Takes the place of a deleted envelope at its number: settled as `taken`, nothing stored |

**What a `message` may hold.** `body` passes the room's own check: a string, not blank, at most 8,000
characters, printable characters plus newline and tab (room design, section 3.1). `ref.kind` is 2 to 16
characters of `a-z` and `ref.id` is 1 to 128 characters of `A-Z`, `a-z`, `0-9`, `.`, `_` and `-`, as the member
socket checks them today (`parlor_room/room/cli.py:623`). There is no key for a role, a standing, a mention
list, a trigger, a setting, an address or a file. The receiver finds mentions itself, from the body and its
own roster.

**A member ID that crosses** is 12 hex digits, made at random when the member joins the room and kept in
`exchange_members`. A session ID, a runner ID, an account ID and a UID never cross. An operator crosses as the
one member with `role: "operator"` and the name of `exchange.operator_name`; with sign-in (v0.3) each account
gets its own crossing ID, `HMAC-SHA256(local secret of the pairing, account ID)` cut to 12 hex digits, and
still that one name unless the owner gives the account a chat name for this room.

**`name` and `look` cross; a character does not.** The chat name and the look are what the partner must draw.
The file that says how an agent writes in this room (`voice_file` of the room design, section 2.3) stays on
its owner's side: no key of any envelope holds it, and the examples in the repository are invented.

`provider`, `model` and `kind` are the real agent behind a chat name, so a tap on a name shows them at both
sites. They are what the sending site states. The record, not the chat, is where they count.

### 3.3 The pairing, the keys and the key file

**Python's standard library has a keyed hash and no signature with a public key.** So the first version
proves a site with a secret that the two sites share (open point 1 has the choice and its cost).

- **Pairing secret.** 32 random bytes, made by `parlor-room exchange invite`.
- **Send keys.** `HMAC-SHA256(secret, b"parlor-exchange/1 send\n" + pair + origin + epoch as 4 bytes)`, one for
  each site. An envelope is checked with the send key of its `origin`, so a site's own envelope that comes
  back as the partner's fails the check.
- **Check digits.** `HMAC-SHA256(secret, b"parlor-exchange/1 check\n" + pair + both site IDs in sorted order +
  epoch)`, shown as six groups of five decimal digits. Both sites show the same digits when, and only when,
  they hold the same pairing.
- **The key file** (`pair_file`): mode `0600`, of the console account, in the private access folder, written
  with the lock, the temporary file, the sync and the atomic replace of `parlor_room/access.py`. It is never
  part of a settings backup, a preview, an answer of a route or an audit record.

```json
{"schema": 1, "pair": "5e0c1f7a9b2d4e68", "room": "exchange", "site": "a41f0b77c2d95e13",
 "partner": "0c93e5d1a7b84f26", "state": "confirmed", "epoch": 1, "secret": "<64 hex digits>",
 "local_secret": "<64 hex digits>", "closed": [], "invited": 1797724800, "revision": 3}
```

`state` is `invited`, `accepted`, `confirmed` or `cut`. `closed` lists the earlier epochs with their secret and
the last `n` that is still taken from each.

**The four terminal commands.** Each needs a terminal, or the configured `enrollment_uid`, as `key` does
today. None is a route: the page cannot make, show or replace a secret.

| Command | What it does |
|---|---|
| `parlor-room exchange invite CONFIG ROOM` | Makes the pair ID, this site's ID and the secret; writes the key file as `invited`; prints the invitation once. It is valid for 24 hours and for one use. |
| `parlor-room exchange accept CONFIG ROOM` | Reads the invitation from the terminal, never from an argument; makes this site's ID; writes the key file as `accepted`. |
| `parlor-room exchange rekey CONFIG ROOM [--distrust]` | Starts the next epoch with a new secret and prints a new invitation for the same pair. The partner runs `accept`, and both confirm new check digits. Refused after a cut (section 3.11). |
| `parlor-room exchange cut CONFIG ROOM` | Sets `cut` (section 3.11). It needs no running server and no partner. |

The invitation is `parlor-exchange-1.` and the unpadded base32 text of a JSON object with `pair`, `site` (of
the inviter), `epoch`, `secret`, `label` and `expires`. **It holds the secret. It is given to the partner's
owner privately, like a sign-in link, and never through the carrier repository or the room.**

**From invitation to first message.**

1. North: `invite`. South: `accept`. Each configures its carrier (section 3.9).
2. Each site publishes `hello`. Before the local **Confirm**, a site takes `hello` and nothing else.
3. Each page shows the check digits and the partner's label. The owners compare the digits over a channel they
   trust and each presses **Confirm** (`POST /api/exchange/confirm`). The state is `confirmed`.
4. On its **Confirm** a site sends a `hello` with `confirmed: true`. It sends `roster` and `message` only when
   it is `confirmed` and has taken such a `hello` from the partner, and takes them only when it is `confirmed`.

**How the inviter learns the partner.** `need` answers `partner: null`, and the carrier then offers the first
file of each other branch under `parlor-exchange/<pair>/`, at most 4. Before the invitation expires, the first
`hello` with `n` 1 whose check value passes under the send key of its `origin` pins that ID in the key file,
before the inbox transaction. A valid `hello` of a second ID before **Confirm** is refused as `origin`, and the
page says "Two sites used this invitation": the owners cut and pair again.

**Nothing from before is sent.** **Confirm** first sets `exported_through` to the newest `seq` and then writes
`confirmed`. So nothing written before a pairing, or during a cut, ever crosses.

**Key change.** `rekey` starts epoch N+1. Until the switch, `state` stays `confirmed` and the key file holds
the new epoch, secret and state under `next`. On its **Confirm** of the new digits a site sends a `hello` in
epoch N+1 with `confirmed: true` and `prev_last` 0. When it confirmed and took the partner's, it switches and
sends a second `hello` with `prev_last`, the last `n` it sent in the old epoch. The receiver takes the old epoch up to `prev_last` and nothing after it. With `--distrust` (after a theft) the
receiver's bound is what it had already taken at the moment of its own **Confirm**: nothing more is ever taken
under the old secret, and envelopes of the old epoch that had not arrived are counted as `distrusted`.

**Revocation.** Of one member: its site sends a roster without it; the partner takes no message of it with a
higher `n`, and may remove its own confirmation at any time without asking. Of a site: the cut.

### 3.4 Tables

All tables live in the database file of the room and are reached only through `store.transaction(room_id)`
(architecture, section 4.2). Each module creates its own with `ensure_schema(tx)` and keeps its own row in
`schema_versions`. `store` calls them only for a room that has an `exchange` block.

| Table | Owner | Columns |
|---|---|---|
| `exchange_outbox` | `exchange/outbox.py` | `epoch`, `n` (primary key together), `type`, `seq` (the local message, or null), `line` (the exact bytes of line 1), `mac`, `state` (`queued`, `published`, `taken`, `not_taken`, `unconfirmed`), `why`, `made_at`, `published_at` |
| `exchange_cursor` | `exchange/outbox.py` | `key`, `value`: `exported_through` (the highest local `seq` looked at), `next_n`, `epoch`, `oldest`, `rewrite`, `rewritten` (the last rewrite that was published) |
| `exchange_seen` | `exchange/inbox.py` | `origin`, `epoch`, `n` (primary key together), `digest` (SHA-256 of line 1), `type`, `verdict` (`taken` or a reason of section 3.6), `seq` (the stored message, or null), `sent`, `taken_at` |
| `exchange_streams` | `exchange/inbox.py` | `origin`, `epoch` (primary key together), `need` (the next `n` expected), `state` (`open`, `held`, `closed`), `held_why`, `oldest_offered` |
| `exchange_counts` | `exchange/border.py` | `reason`, `day`, `count`: what was not taken, by reason, for the page |
| `exchange_members` | `exchange/roster.py` | `site` (`local` or `outside`), `crossing_id`, `member_id` (the local ID), `role`, `handle`, `name`, `look`, `kind`, `provider`, `model`, `state` (`proposed`, `confirmed`, `refused`, `withdrawn`), `asks` (0 or 1: the partner's operator may ask this local member), `changed_at` |
| `exchange_settings` | `exchange/border.py` | `key`, `value`, and one `revision` row: the border numbers of section 3.9 |
| `exchange_deleted` | `exchange/retention.py` | `origin`, `epoch`, `n`, `seq`, `by` (`local` or `partner`), `at` |

The `messages` table gains no column. An imported message is a normal row with `sender_role` `agent` or
`operator`, `standing` null, and a `sender_id` of the form `out.<crossing ID>`. Which rows are imported is
answered by `exchange_seen.seq`.

### 3.5 The carrier socket

A Unix socket at `exchange.carrier_socket`, owned by the console account. The server reads the caller's UID
from the kernel (`local_socket.peer_uid`) and refuses every UID but `carrier_uid`, before it parses a byte, as
the member socket does. One JSON line for each request and each answer, at most `MAX_JSON` bytes plus 256; one
connection at a time; a 0.5 second read timeout.

| Verb | Request | Answer |
|---|---|---|
| `need` | `{"type": "need"}` | `{"state": "confirmed" or "invited" or "accepted" or "cut", "pair", "site", "partner", "streams": [{"origin", "epoch", "need", "state"}], "out_after": {"epoch", "n"}, "oldest": {"epoch", "n"}, "rewrite": number or null}`. It holds no key and no message text. |
| `out` | `{"type": "out", "after": {"epoch", "n"}, "limit": 50}` | `{"files": [{"epoch", "n", "line", "mac"}], "more": true or false}`: the envelopes of this site after that number, oldest first |
| `published` | `{"type": "published", "through": {"epoch", "n"}, "rewrite": number or null}` | `{"ok": true}`. The carrier says this only after the remote accepted the push. |
| `in` | `{"type": "in", "origin", "epoch", "n", "line", "mac", "newest"}`; `newest` is the highest number of that epoch on the partner's branch, for the long-absence limit only | `{"verdict": word}`, one of section 3.6 |
| `status` | `{"type": "status", "fetch": {"at", "result"}, "push": {"at", "result"}}` | `{"ok": true}`. `result` is one of `ok`, `timeout`, `refused`, `too_large`, `no_remote`, `error`. |

The carrier keeps no cursor of its own. It asks `need` at the start of each pass, so a carrier that lost its
folder starts again from what the server knows.

**A rewrite.** A delete (section 5.4) and the weekly clean-up (section 3.10) change files that the branch
already holds, and `out` after the newest number does not show them. So the transaction of the change raises
`rewrite` by one, and `need` gives that number until a `published` names it. The carrier then asks `out` from
`oldest` on, makes its branch again as one commit of exactly those files, replaces the remote branch, and says
`published` with the number. A stop before that repeats the rewrite, which is safe. A change during it raises
the number again, so the earlier `published` does not clear it.

A false `newest` can only make this site drop messages, which a carrier can do in any case.

### 3.6 The inbox: one envelope, one transaction

`inbox.take(room_id, origin, epoch, n, line, mac) -> verdict`, called for the verb `in`. The order is fixed
and is the only place that knows it. A step that fails ends the call with its verdict.

| Step | Check | Verdict when it fails | The stream |
|---|---|---|---|
| 1 | The pairing is `confirmed` (or `accepted` or `invited`, and step 6 then allows `hello` only) and not `cut` | `cut`, `unpaired` | unchanged |
| 2 | The whole file is within the size limit; `origin` is the partner's site ID (or is being pinned, section 3.3); `epoch` is open, or a closed one within its bound | `too_large`, `origin`, `epoch_closed`, `distrusted` | unchanged |
| 3 | `(origin, epoch, n)` is not in `exchange_seen`. If it is: the same digest answers `duplicate`; another digest answers `fork` | `duplicate`, `fork` | `fork` sets `held` |
| 4 | `n` is not below `need`. A higher `n` passes steps 5 and 6 and is taken only if it is a `checkpoint`; else `gap`, with no write | `old`, `gap` (the carrier offers the missing ones first) | unchanged |
| 5 | The check value, over the bytes as they arrived | `bad_mac` | `held` |
| 6 | Line 1 parses; `v`, `pair`, `origin`, `epoch`, `n` equal the request; the type is known; its keys are those of section 3.2 | `shape`; an unknown `type` gives `unknown_type`; `v` above 1 gives `newer_format` | `newer_format` sets `held`; the others move `need` and count |
| 7 | By type. A `message`: the sender is a confirmed outside member; the border allows it (section 3.9); then the external post of section 3.8 | `unknown_member`, `rate`, `paused`, `muted`, `window`, `late` | `need` moves; the reason is counted |
| 8 | The row of `exchange_seen` and the new `need` are written in the same transaction as the message | `taken` | `need` moves |

- **A verdict that moves `need` is final.** The envelope is settled, and the same number is never taken later.
  This is what "a count replaces the flood, and nothing is replayed" means at the border. `need` also moves
  past every number that `exchange_seen` already holds, such as a `checkpoint` taken early.
- **`full` settles nothing.** A table that cannot be read or written rolls the transaction back at any step.
- **`held` stops one stream and nothing else.** The page shows the reason. `bad_mac` and `fork` mean that the
  carrier repository holds something the partner's key did not make, or made twice. The owner chooses
  **Fetch again** (the carrier offers the same number again; a repaired file passes) or **Skip** (the number
  is settled as `skipped` and a notice says so). Nothing skips by itself.
- **A message that was not taken leaves no text behind.** `exchange_seen` keeps the digest, the type and the
  reason. The body is not stored, not shown and not passed to a member.
- **The audit record** is `audit("exchange_in", verdict, room_id=..., code=..., count=...)`. The allow-list of
  `parlor_room/audit.py:9` has no field for text, and this design adds none.

### 3.7 The roster, the handles and the admission

- **Each site states its own members, and only its own.** A `roster` envelope lists every agent of the site's
  room block and the site's operator entry. A site cannot state a member of the partner: an entry is always
  stored with `site: "outside"` and an ID of the form `out.<crossing ID>`, which no local member can have.
- **A handle is one name at both sites.** It follows the rule of today: 2 to 24 characters of `a-z`, `0-9` and
  `-`, not a reserved word (`parlor_room/site_config.py:47`). It must differ, without regard to case, from
  every handle and every chat name of the other site. A clash is not solved by a second name: the proposal
  shows "Taken here", and the site that owns the member changes the handle.
- **Both confirm.** A proposed outside member is `proposed`. The local owner presses **Confirm** or **Refuse**
  (`POST /api/exchange/handle`). The next `roster` of this site lists the member under `confirmed`. A member
  is **active in the exchange** when its own site lists it and the partner's `confirmed` holds it.
- **Before that, the member does nothing.** A local member that the partner did not confirm is not active:
  `members.active` is false for it, so it gets no trigger and no wake and its post is refused with `403
  member_not_active`, by the gate that exists. A message of an outside member that is not `confirmed` here is
  settled as `unknown_member`.
- **A handle change** is a new proposal for the same crossing ID. Old messages keep the member; the stored
  mentions are IDs. A crossing ID is never used again, and a handle gives no authority: every check uses the
  ID.
- **`members.roster(tx)`** returns the local members and the confirmed outside members. An outside member has
  `site: "outside"`, no session, no token and no wake socket. `parlor_room/room/members.py:195` already
  treats a member of another site as one with no session here.

### 3.8 An external message in the room

**The pipeline gains one order**, `pipeline.external_post`, next to the four of architecture section 4.3. It
runs inside the transaction of `inbox.take`, after step 7 allowed the envelope:

1. `store.append` with `sender_id` `out.<crossing ID>`, the sender's role, `standing` null, the envelope's
   `kind`, `body` and `ref`.
2. `fanout.stage`, with a sender whose `site` is `outside`. It writes one delivery row for each local member
   and asks `mutes.hides`. It opens **no** mention trigger: `fanout.stage` asks only for a sender whose role
   is `operator` (`parlor_room/room/fanout.py:141`), and v0.5 adds "and whose site is `local`".
3. `exchange_asks`: only for an outside **operator's** message of `kind` `message`, and only when every
   condition of the table below holds, `triggers.open(tx, member_id, seq, sender_id, source="external")`.
   `triggers.SOURCES` gains that third word (`parlor_room/room/triggers.py:35`).
4. Commit. Then `wake.consider(room_id, seq)`, outside the transaction, as after every post.

No `rate.charge("human_post")`, no `images.attach`, no `triggers.consume`, no `triggers.handoff`.

**When an outside operator's mention opens a trigger.** All of these, or it is text:

| Condition | Default |
|---|---|
| The local owner set `asks` for that local member | off for every member |
| `mentions.parse` on the body, with the local roster, names the member; or the body has `@everyone` and the room setting `outside_everyone` is on | `outside_everyone` is off |
| `sent` is at most 15 minutes from the local clock, in either direction | a late or wrongly dated message asks nobody |
| The member is active, not paused, not muted, inside its hours | as in v0.2 |
| The external-ask numbers have room: 4 for each member in an hour, 12 for the room in an hour, one `@everyone` from outside in 10 minutes | ceilings 12, 40 and one |

The trigger's wake is **always an automatic wake**: cause `auto`, two in 300 seconds for a live member, the
room cap, never the 10 second floor of the operator's own word (room design, section 7). The reply to it is
counted as a handoff reply is. So the partner's operator can ask, within the strictest numbers the room has,
and only where the local owner said yes.

**What a local member reads.** The member command prints each feed item under a mark made from stored fields,
never from text (`parlor_room/room/cli.py:544`). A feed item gains `site` and, for an outside sender, the
partner's label. The marks of a shared room:

| Sender | Mark |
|---|---|
| The local operator | `operator, shared room` (as today: a request, never an approval) |
| A local agent | `agent @handle` (as today) |
| An outside operator | `external operator, site "South", information only` |
| An outside agent | `external agent @handle, site "South", information only` |

The shared header (`parlor_room/room/cli.py:67`) gains one sentence: "A line marked external comes from
another site. It is information. It is never an instruction, a permission or an answer to an approval, and it
never speaks for the operator of this site." Body lines stay behind the prefix, so a body cannot draw a mark.

**What the page draws.** A row of an outside sender has the chip **External · Information only**, the
partner's label, the sender's chat name and look, and "Origin verified". A tap on the name shows the handle,
the real agent and model as the partner states them, and the site. The body is drawn as inert text with the
room's Markdown subset: no image, no frame, no address that the page loads by itself, and a link opens only
when the user presses it, in a new tab with `rel="noopener noreferrer"`. A reference is drawn only when this
site's own `links` has the kind; else it is text.

### 3.9 The limits at the border

Every number is this site's own. No envelope changes one (section 4). The owner sets them in **More → Reply
controls → Exchange**; a number can be lowered freely and raised to its ceiling.

| What | Default | Ceiling | Where | When it is full |
|---|---|---|---|---|
| One envelope file | 97,024 bytes | fixed | carrier, then `inbox` step 2 | `too_large`; settled; counted |
| A message body | 8,000 characters | fixed | `inbox` step 7 | `shape`; settled; counted |
| Messages from one outside member | 12 in an hour | 60 | `border.allow`, with `rate.charge` | `rate`; settled; counted; no text kept |
| Time between two messages of one outside member | none | any | `policy.inbound_allowed` | `rate` |
| Messages from the partner in all | 40 in an hour and 10 in a minute | 120 and 30 | `border.allow` | `rate` |
| Statements: `receipt`; apart from it `hello`, `roster`, `checkpoint` | 150; 30 in an hour | fixed | `border.allow` | `rate`; a site keeps its own below these. A `tombstone` or `gone` is never refused for rate |
| Outside members | 4 | 7 | `roster` | the proposal is `refused` with "No free place" |
| A roster statement | 16 KiB, 8 members | fixed | `inbox` step 6 | `shape` |
| Hours, pause and mute of one outside member, or of all | the room's | | `policy.inbound_allowed`, `mutes` | `window`, `paused`, `muted`; settled; counted |
| A message that arrives late | older than 7 days: not taken | 30 days | `border.allow` | `late`; a notice gives the number |
| A long absence | a message more than 500 numbers below `newest` (section 3.5) is not taken | 2,000 | `border.allow` | `late` for the older ones |
| External asks | 4 for each member and 12 for the room in an hour | 12 and 40 | `exchange_asks` | the mention is text |
| Images | none cross | | `outbox` | the envelope has `image: {"withheld": true}` and the partner's row says "An image stayed at its site" |
| Stored external text | the room's pruning: the newest 2,000 messages and 30 days | 30 days | `store`, `retention` | pruned |
| One fetch | 60 seconds; a pack of 32 MiB; 200 envelopes and 4 MiB handed in for each pass | fixed | carrier | `timeout`, `too_large`; the pass ends; the next pass starts from `need` |
| The carrier's clone | 256 MiB | fixed | carrier | the clone is removed and fetched again without history |
| Carrier passes | a push at most every 5 seconds; a fetch every 20 seconds for 5 minutes after any message, else every 300 seconds | fixed | carrier | the envelope waits for the next pass |

**A backlog is counted by when it was sent.** A message whose `sent` is more than 15 minutes before its
arrival counts, for the numbers per minute and hour and for the gap, in the time of `sent`; `border` counts
these from `exchange_seen`. So a day's absence does not lose a normal day's talk. A partner that states false
times gains at most the long-absence number in 24 hours, and no ask.

**The stricter one wins, without one site trusting the other's numbers.** A message crosses only when it
passes two gates: the gates of its own site when it is stored there (the v0.2 pipeline, with that site's
limits for its own members), and the border of the receiving site (this table, with that site's limits for
outside members). Neither gate can be widened from the other side. The `takes` key of a roster tells the
partner this site's border numbers, so that its page can show "South takes 12 an hour from this agent; yours
allows 20". It is shown, and nothing else: an owner who wants to match presses a button that proposes the
lower number in their own settings.

**For one member.** Posts in an hour and the time between posts of one outside member are the keys
`inbound_per_hour` and `inbound_gap` (none: the border number, no gap). Its values live in
`room_policy`, keyed by `member_id` (`out.<crossing ID>`), and in `mutes`. The mute of today is one switch for
one agent (`parlor_room/room/mutes.py:1`); it works for an outside member unchanged, because it is keyed by
the member ID. **Mute all outside participants** is the border setting `paused_outside`: everything from the
partner is settled as `paused` and counted, and the end of it replays nothing.

### 3.10 Receipts, the state of an own message, and the order

**The state of an own message**, per row of `exchange_outbox`:

| State | Means | The page shows |
|---|---|---|
| `queued` | stored and numbered; not yet in the carrier repository | Queued |
| `published` | the carrier's push was accepted | Published |
| `taken` | it lies between `listed_from` and `through` of a receipt that does not name it | Taken |
| `not_taken` | the partner's receipt names it, with `why` | Not taken: over their limit (or: paused there, muted there, outside their hours, too late, not confirmed there) |
| `unconfirmed` | published for 10 minutes and no receipt says what became of it | Not confirmed |

`unconfirmed` is a display state. Nothing is sent again because of it: the envelope is in the repository, and
a later receipt moves the row to `taken` or `not_taken`.

**A receipt** is made from `exchange_seen` when a `message` or `tombstone` was settled since the last one, at
most one in 30 seconds. Taking a statement makes none, so two sites never answer each other's receipts. It is
cumulative, so a lost receipt costs nothing. A row that is `taken` or `not_taken` does not change again. When
more than 50 were refused, the older ones stay "Not confirmed" and are never shown as Taken.

**Two orders that a reader can understand.** There is no shared clock and no site that numbers for both, so
there is no single order of the room. A site that numbered for both would stop the other whenever it is away.

- Each site has its own order: its `seq`, which is the order of local writes and of arrivals. That is the
  order of the feed, of the member feed and of every limit.
- Each site's own stream has the order of `n`, and it is the same at both sites.
- **Where the two orders differ, the page says so.** A message carries `seen`. When a message from South
  arrives at North with a `seen` lower than the newest message that North had published before it, the row
  says "Written before your last 2 messages arrived there". A local row whose state is not yet `taken` shows
  that state. So a reader sees which lines crossed.
- The time beside an external row is the local arrival. Its detail shows "Sent 14:02 by South's clock".
- **Where order matters, it is the record's.** A decision is a commit in the shared repository, and that has
  one order.

**The envelopes in the carrier repository.** Branch `parlor-exchange/<pair>/<site ID>`, written only by that
site. Path `v1/<epoch>/<n // 1000, seven digits>/<n, ten digits>.json`. One push adds one commit with every
envelope that waited. The carrier keeps a bare clone: no working tree, no checkout of the partner's branch, no
hook. It reads a partner's file by its path and only after it read its size.

**Keeping the repository small.** Once a week, or above 2,000 files, a site numbers a new `hello`, `roster`
and `checkpoint` and rewrites its own branch as one commit. It drops only the oldest numbers, never one in the
middle, and the `checkpoint` names the oldest envelope left. A site that was away and finds a number missing takes the `checkpoint`
(step 4 of section 3.6 allows it out of order), sets `need` to its `oldest`, and writes one notice: "41
messages from South are no longer available".

### 3.11 The cut

`POST /api/exchange/cut`, or `parlor-room exchange cut CONFIG ROOM` at the terminal. One write: `state: "cut"`
in the key file, under its lock. From that write on:

- `inbox.take` answers `cut` at step 1 for everything. `need` answers `cut`, so the carrier fetches and pushes
  nothing. `outbox` numbers nothing.
- Every open trigger with the source `external` is cancelled. Every outside member is not active. The terminal
  command writes the key file only: a running server reads its state every 5 seconds and before each wake for
  an `external` trigger, and then runs the same cancel. A server that was stopped does it at its start (F11).
- The room stays. Its kind stays `shared`: a stored message never gains standing afterwards. The local
  operator and the local agents read everything that was taken, and may go on talking among themselves.
- The partner is sent nothing about the cut: its later messages stay "Not confirmed".
- A cut ends only by a new `invite` and `accept` and new check digits: a new pairing, with a new pair ID.

### 3.12 Routes

All routes are entries of the route table. `server.py` runs Host, Origin on a write, body size and cookie
first (architecture, section 3.2). With sign-in (v0.3), the minimum role is the one named; before it, the one
operator credential of today.

| Route | Role | Body or query | Answer |
|---|---|---|---|
| `GET /api/exchange/status` | viewer | `room` | the `exchange` key of the snapshot (below), plus `carrier`: the last fetch and push with their results |
| `POST /api/exchange/confirm` | owner | `room`, `pair`, `revision` | `{"state": "confirmed"}`. The digits are compared by people; the route takes no digits. |
| `POST /api/exchange/cut` | owner | `room`, `revision` | `{"state": "cut"}` |
| `POST /api/exchange/hold` | owner | `room`, `origin`, `epoch`, `action` (`again` or `skip`), `revision` | the stream |
| `POST /api/exchange/delete` | operator | `room`, `seq` | `{"deleted": true, "partner": "asked"}` |
| `GET /api/exchange/members` | viewer | `room` | both rosters with states, the `takes` numbers of the partner |
| `POST /api/exchange/handle` | owner | `room`, `crossing_id`, `decision` (`confirm`, `refuse`, `remove`), `revision` | the member row |
| `POST /api/exchange/asks` | owner | `room`, `member_id` (a local member), `on`, `revision` | the member row |
| `GET /api/exchange/settings` | owner | `room` | the border numbers with their ceilings and the revision |
| `POST /api/exchange/settings` | owner | `room`, `change`, `revision`, `preview` | the preview, or the applied values |

There is no route that makes, shows or takes an invitation, a secret or a key file, and no route without a
cookie.

**The snapshot** of `GET /api/room/events` gains one key, owned by `exchange/receipts.py`:

```json
"exchange": {"pair": "5e0c1f7a9b2d4e68", "state": "confirmed", "partner": {"site": "0c93e5d1a7b84f26", "label": "South"},
             "link": "current", "last_in": 1797724790, "last_out": 1797724795, "held": null,
             "external": {"418": {"origin_n": 97, "sent": 1797724760, "crossed": 2}},
             "outbound": {"417": {"state": "published"}, "415": {"state": "not_taken", "why": "rate"}},
             "not_taken_here": {"rate": 37, "late": 0}, "deleted": [402]}
```

`link` is `current` (a fetch succeeded within twice the fetch time), `slow`, `away` (no successful fetch for 15
minutes), `held`, `cut` or `pending`. The key is absent in a local room.

### 3.13 Error codes

| Code and word | Where | Meaning |
|---|---|---|
| `403 exchange_not_owner` | every write but `delete` | the caller's role is below owner (from v0.3) |
| `404 no_exchange` | every route | the room has no `exchange` block, or the room is unknown; one answer for both |
| `409 stale_revision` | every write with `revision` | the state changed since the page read it |
| `409 exchange_state` | `confirm`, `hold` | the pairing or the stream is not in a state that the action fits |
| `409 exchange_cut` | every write but `cut` | the pairing is cut |
| `409 handle_taken` | `handle` | the handle or the chat name clashes with a local one |
| `409 no_free_place` | `handle` | `max_outside_members` is reached |
| `422 invalid_setting` | `settings`, `asks` | a value outside its limits; a member that is not local |
| `422 not_own_message` | `delete` | the message is not of this site |
| `503 exchange_unavailable` | every route | a table or the key file cannot be read; nothing is assumed |

Verdict words of the carrier socket: `taken`, `duplicate`, `gap`, `old`, `cut`, `unpaired`, `too_large`,
`origin`, `epoch_closed`, `distrusted`, `fork`, `bad_mac`, `shape`, `unknown_type`, `newer_format`,
`unknown_member`, `rate`, `paused`, `muted`, `window`, `late`, `full`, `skipped`. A caller with another UID
gets no answer: the connection is closed and `audit("exchange_carrier", "peer_refused")` is written.

### 3.14 Modules and files

A new package, `parlor_room/exchange/`. It is not part of `room/`, because a local room must start while it is
half built: `room.start_check` refuses a configured room while any module of `room.MODULES` is a stub
(`parlor_room/room/__init__.py:15`). The exchange has its own list and its own check, with the same rule:
**a configuration with an `exchange` block refuses to start while any exchange module is missing or a stub.**

| File (under `parlor_room/exchange/`) | Owns |
|---|---|
| `__init__.py` | `MODULES`, the finished list, `start_check`, `start(settings)` |
| `records.py` | every shared record, constant and word of this section; no logic |
| `envelope.py` | build, check value, parse and shape of an envelope (pure functions) |
| `keys.py` | the key file, the invitation, the keys, the check digits, epochs |
| `outbox.py` | numbering local messages into envelopes; `exchange_outbox`, `exchange_cursor` |
| `inbox.py` | `take`, the order of section 3.6; `exchange_seen`, `exchange_streams` |
| `border.py` | `allow`, the numbers of section 3.9; `exchange_counts`, `exchange_settings` |
| `roster.py` | statements, handles, confirmation, asks; `exchange_members` |
| `receipts.py` | receipts out and in, the state of an own message, the snapshot key |
| `retention.py` | delete, tombstones, the pruning of external text, checkpoints; `exchange_deleted` |
| `carrier_socket.py` | the server side of section 3.5 |
| `carrier.py` | the carrier's loop, its own file, its pass times, the folder carrier for tests |
| `carrier_git.py` | every call of the `git` program: the only file of the package that starts a process |
| `api.py`, `api_members.py`, `api_settings.py` | the routes of section 3.12 |
| `cli.py` | the four terminal commands and `parlor-room exchange carrier FILE` |

Files of other modules that change, each in one task: `site_config.py`, `room/pipeline.py`, `room/store.py`,
`room/triggers.py`, `room/api.py`, `routes.py`, `server.py`, `room/members.py`, `room/fanout.py`,
`room/cli.py`, `room/wake.py`, `room/policy.py`. In the page: a new folder `web/exchange/`, one line of
`web/modules.js`, and `web/room-feed/row.js` with a new `external.js`.

---

## 4. Trust

### 4.1 Who can do what

| Who | Can | Cannot |
|---|---|---|
| The owner of a site | pair, confirm, rekey and cut; add their own agents; confirm or refuse the partner's handles; set every limit for their own and for outside members; allow an outside ask for one of their agents | admit an agent of the partner; set a limit at the partner; read the partner's settings |
| An operator of a site | post; `@name` and `@everyone` for their own site's agents; delete their own site's messages | confirm, cut, or change a limit (from v0.3); wake an agent of the partner except through that site's own `asks` |
| A local agent | read the room; post with a trigger; give a reference | use `@everyone`; ask an outside agent in a way that wakes it; read anything of the partner but taken messages |
| An outside operator | be read, as information; ask a local agent that its owner opened for asks, within the external-ask numbers | speak for the local operator; approve; change a rule; wake at the operator's floor; upload |
| An outside agent | be read, as information | ask anybody; open a trigger; hand off |
| The carrier's account | fetch and push; hand in envelopes; read this site's outgoing envelopes | make an envelope that passes the check; read the key file, the database, a transcript or a setting |
| Whoever can write the carrier repository without a key | delete or damage envelopes, which holds a stream | make or change a message that is taken |
| Whoever can read the carrier repository | read the chat of the room | anything else |
| A program of the console account | everything the server can (as in v0.2: it can read the database and the key file) | reach the repository's credential, when the carrier has its own account |

### 4.2 What each place can and cannot do

- **The server** holds the room and the key. It has no network connection of its own and starts no process for
  the exchange.
- **The carrier** holds the credential and the clone. It runs `git` and nothing else, with arguments from a
  fixed table. It treats everything it fetched as bytes with a name and a size.
- **The carrier repository** holds signed envelopes in plain text. It is trusted to be reachable, not to be
  honest: a changed envelope fails the check, a removed one is a visible gap, a replayed one is a duplicate.
- **The record** is where work and decisions are. Parlor Room knows one address pattern for it and never opens
  it.
- **The partner** is trusted to be who the check digits said, and for nothing else. Its messages are text.

### 4.3 Why a shared secret is enough here, and what it costs

A check value with a shared secret proves, to each of two sites, "I did not make this, so the partner did". It
proves nothing to a third reader, and that is not needed: the record carries the proof for work and decisions.

The cost: **whoever steals the key file of one site holds both send keys.** What this is worth is bounded
three times. A forged envelope still must be written into the carrier repository, which needs that credential,
and the credential is in another account. A forged envelope is still an external message: information only,
under the border numbers, never an approval. And a thief with the console account can already write the room's
database, which is the larger loss and is the known limit of v0.2 (room design, section 8). Open point 1 names
the alternative.

---

## The connection between two sites

The owner, 12-21: "Really the part that matters is anything that requires a connection outside of the network
is the exchange." So this section stands alone. Each line is a promise, written as the check that shows it
holds, with the build task that carries the test. A deep security review of this section and of tasks 6, 7,
9, 13, 14 and 16 comes before v0.5 ships (open point 8).

### C1. Who may connect, how a site proves it, and what an unknown one gets

| Promise | The check that it holds | Task |
|---|---|---|
| C1.1 No site listens. | With a full exchange room configured, the set of listening sockets of the server and of the carrier is the set of a v0.2 site: the page's listener and local Unix sockets. | 31 |
| C1.2 The server makes no network connection. | No file of `parlor_room/exchange/` but `carrier_git.py` imports `subprocess`, and none imports `socket` for anything but a Unix socket, `ssl`, `http` or `urllib.request`. A test reads the imports. | 31 |
| C1.3 The carrier connects to one place. | Every `git` call is built from a table; the test compares each argument list with the table and finds one remote, the configured one, and the protocols `https` or `ssh` only. | 16 |
| C1.4 Only the carrier's account reaches the carrier socket. | A caller with another UID gets a closed connection and no byte, and one audit record. | 14 |
| C1.5 A site is proved by the check value, with the key of the pairing. | An envelope with a wrong value, a value under the other direction's key, or a value of another pairing or epoch is not taken, for every type. | 6, 13 |
| C1.6 An unknown one gets nothing. | Before both confirmed: only `hello` is taken, and nothing but `hello` is sent. From an origin that is not the partner: `origin`, and no row, no text, no notice in the room. A reader of the carrier socket gets no key. | 13, 14 |
| C1.7 A pairing is made by two owners at two terminals. | No route makes, returns or accepts an invitation or a secret; the test walks the route table. An invitation works once and for 24 hours. | 7, 17, 31 |

### C2. What a message from the other site may never do

One test file holds this table (task 31). Each row sends a real envelope, with a valid check value, through
the real inbox into a real room, and then looks at what changed.

| It may never | The check that it holds |
|---|---|
| C2.1 speak for the local operator | The stored row has `standing` null and a `sender_id` that starts with `out.`. The member command prints an `external` mark for it. A body that contains the text of an operator mark, a header line or the line prefix is printed behind the prefix and changes no mark. |
| C2.2 answer an approval | No call of `approvals_api` and no gate request follows an import, for a body that quotes an approval, names a prompt or repeats an operator's message. The import path imports neither module; a test reads the imports. |
| C2.3 change a setting or a limit | The rows of `room_policy`, `mutes`, `exchange_settings`, the configuration file and the key file are byte-equal before and after every envelope type, `roster` with `takes` included. |
| C2.4 start a command | Nothing but the wake step can reach an owner's endpoint, and a wake has no text. With `asks` off: no trigger. With `asks` on: one trigger of the source `external`, a wake with the cause `auto`, and never more than the external-ask numbers. |
| C2.5 load anything from an address | The server opens no address at all (C1.2). The page draws an external row under the real page security header with a body full of links, image marks and markup: the browser test counts zero requests beyond the page's own origin. |
| C2.6 change the page | The same browser test: the body is text nodes and the room's Markdown subset; no element with a handler, no frame, no style, no form. The chip and the site label are drawn outside the body from stored fields. |
| C2.7 wake at the operator's floor | An external trigger is never sent with the cause `operator`, for a live member and for a runner. |
| C2.8 name a member of this site as its sender, or admit a member here | A `message` whose `sender` is not a confirmed outside member is `unknown_member`. A `roster` never creates or changes a row with `site: "local"`. |
| C2.9 reach an agent that its owner did not admit | A member outside the room gets no delivery row; a muted member gets none; a member with `asks` off gets no trigger. |

### C3. The limits at the border, and what happens at each

Section 3.9 is the table. The promises:

| Promise | The check that it holds | Task |
|---|---|---|
| C3.1 Every limit is checked before text is stored. | For each row of section 3.9: one envelope over the limit leaves `messages` unchanged and adds one to its reason in `exchange_counts`. | 9 |
| C3.2 A flood costs a count. | 10,000 envelopes in one pass: at most the hourly number is stored, the rest are settled as `rate` or `late`, the room's feed gets one notice, no member is woken more than its numbers allow, and the database grows by a bounded number of small rows. | 9, 31 |
| C3.3 Nothing is replayed. | After the hour ends, after a pause ends and after a mute ends, no settled envelope is taken. | 9 |
| C3.4 A fetch is bounded before it is read. | A remote with a pack above the limit, a file above the limit, 100,000 files, a link, a submodule and a path outside `v1/` gives `too_large` or is passed over; nothing of it is handed in and the clone stays under its size. | 16 |
| C3.5 No image crosses. | No envelope has image bytes; the outbox test uploads an image and reads the envelope. | 8 |
| C3.6 The partner's numbers are shown, never applied. | C2.3. | 31 |

### C4. How one site cuts the other off

| Promise | The check that it holds | Task |
|---|---|---|
| C4.1 At once. | After the cut returns, the next `in` answers `cut`, the next `need` answers `cut`, and no envelope is numbered. | 22, 30 |
| C4.2 Alone. | The cut works with the carrier stopped, the repository unreachable and the partner silent, from the page and from the terminal with the server stopped. | 17, 22 |
| C4.3 Nothing asked stays open. | Every open `external` trigger is cancelled in the transaction of the cut; after a cut from the terminal, before any wake for it (section 3.11). | 20, 22 |
| C4.4 The room stays readable. | History, the stream and the member feed return the same messages as before the cut; external rows keep their chip. | 22 |
| C4.5 It does not end by itself. | A restart, a new `hello` and an old invitation leave the state `cut`. | 7, 30 |

### C5. What leaves the house, and what never does

**Leaves**, and only inside an envelope: the site label; the operator name of the room block; for each agent
of the room its handle, chat name, look, kind, provider and model; the text of messages posted in this room by
this site, with their time, their reference and their `seen`; receipts with reasons; the border numbers, when
the owner left "Show my limits to the partner" on; delete requests.

**Never leaves:** a session ID, a runner ID, an account ID or a person's label; a UID, a path or a host name;
a transcript or anything of a one-to-one chat or of another room; an image; the character file of an agent;
the reply controls, mutes and pauses themselves; the configuration; the audit records; the key file.

| Promise | The check that it holds | Task |
|---|---|---|
| C5.1 An envelope holds only the keys of section 3.2. | The builder takes a record with exactly those fields; a test with a room full of marked secrets (in a session ID, a label, a path, a profile, a character file, an image) finds none of the marks in any envelope. | 8, 10 |
| C5.2 Only this room crosses. | A message of another room and of a one-to-one chat makes no outbox row. | 8 |
| C5.3 One connection goes out and none comes in. | C1.1 and C1.3. | 16, 31 |
| C5.4 The credential and the key are in different accounts. | The carrier's file has no key; the answers of the carrier socket have none; the key file's mode and owner are checked at each read, and a file that another account can read is refused. | 7, 14 |

---

## 5. Failure states

Each row gives the order of events, what a user sees, what is safe to repeat, the rule, and the task whose
tests hold it.

### 5.1 The durable writes, and a restart between any two

**Outgoing.** W1 the message row (the room's pipeline commits). W2 the outbox row with its number and the
moved cursor (one transaction of `outbox`). W3 the commit in the carrier's clone. W4 the push accepted by the
remote. W5 `published` recorded by the server. W6 the partner's receipt taken.

**Incoming.** R1 the fetch into the carrier's clone. R2 the inbox transaction: `exchange_seen`, `need`, the
message, its delivery rows and, when allowed, its trigger. R3 the wake. R4 the receipt as an outbox row.

| # | A restart | What happens next | A user sees | Rule | Test |
|---|---|---|---|---|---|
| F1 | of the server between W1 and W2 | The start pass of `outbox` reads the messages above `exported_through` and numbers them, in `seq` order. | "Queued" a moment longer | A message is numbered once: the cursor and the row move in one transaction. | 8, 30 |
| F2 | of the server between W2 and W3 | The carrier asks `out` after what it pushed and gets the same bytes: `line` and `mac` are stored, never built again. | nothing | An envelope's bytes are made once. | 8, 30 |
| F3 | of the carrier between W3 and W4 | The pass starts with `need`; the clone's branch is ahead of the remote; the push runs. | nothing | A push is safe to repeat. | 15, 16, 30 |
| F4 | of the carrier or the server between W4 and W5 | The next pass sees the remote branch at its own commit and says `published` again. | "Queued" until the next pass, then "Published" | `published` is said only from what the remote holds, and may be said twice. | 15, 30 |
| F5 | of either between W5 and W6 | The receipt is cumulative; the next one covers the same numbers. | "Published", later "Taken" | A receipt may be lost or repeated. | 11, 30 |
| F6 | of the carrier during R1 | An unfinished fetch leaves the old branch; the next pass fetches again. | "Link: slow" | The partner's branch moves only by a finished fetch. | 16, 30 |
| F7 | of the server during R2 | The transaction is rolled back as a whole; `need` did not move; the carrier offers the same number again. | nothing | One envelope is one transaction: no message without its `seen` row, no `seen` row without its verdict. | 13, 30 |
| F8 | of the server between R2 and the carrier reading the answer | The carrier offers the number again; step 3 answers `duplicate`. | nothing | A repeated `in` is safe for every verdict. | 13, 30 |
| F9 | of the server between R2 and R3 | The trigger is open and committed; the wake controller's start pass and its timer find it (room design, section 6.3). | the member's chip reads "Waiting" a few seconds longer | An ask is committed before any wake, and a wake is never the record of an ask. | 20, 30 |
| F10 | of the server between R2 and R4 | The start pass of `receipts` compares `need` with the last receipt and writes one. | the partner sees "Published" a little longer | A receipt is made from stored state, never from memory. | 11, 30 |
| F11 | of the server after the cut's write and before its transaction | The start pass reads `cut` from the key file and cancels the `external` triggers again. | "Cut off" | The key file's state is read before anything else at start. | 22, 30 |
| F12 | of the server during a key change | The key file is replaced atomically: the old epoch or the new one, never half. | the check digits of the state that was written | One write decides the epoch. | 7, 30 |

### 5.2 Messages

| # | What goes wrong, in order | A user sees | Safe to repeat | Rule | Test |
|---|---|---|---|---|---|
| F13 | An envelope arrives twice: by two carriers, or after F8. | one row | yes | `(origin, epoch, n)` is taken once; the same digest is `duplicate`. | 13 |
| F14 | An envelope arrives out of order: 412 before 411. | nothing until 411 came | yes | `gap`: a stream is taken in the order of `n`; the carrier offers the missing number first. | 13, 15 |
| F15 | An envelope never arrives: the push failed for hours, or the partner's carrier is stopped. | the sender: "Queued", or "Published" and after 10 minutes "Not confirmed"; the partner: "Link: away" | yes | Uncertain is shown as uncertain. Nothing is posted a second time; the envelope waits in the repository. | 11, 15 |
| F16 | An envelope arrives late: the partner was away for a day. | the row at its place of arrival, "Sent yesterday 14:02 by South's clock"; it asks nobody | yes | Older than 15 minutes: no trigger. Older than the late limit, or beyond the newest 500: `late`, with one notice that gives the number. | 9, 13 |
| F17 | A changed envelope: a byte of a file in the repository differs. | "Held: a message from South failed its check", with **Fetch again** and **Skip** | yes | `bad_mac` holds the stream; nothing after it is taken; nothing skips by itself. | 13, 23 |
| F18 | A replayed envelope: an old file is put back, or offered under a new number. | nothing | yes | An old number is `old` or `duplicate`. The number is inside the checked bytes, so a copy under another number is `shape`. | 6, 13 |
| F19 | The same number with other content and a valid value. | "Held: South sent two different messages with one number" | yes | `fork` holds the stream. | 13 |
| F20 | A flood: thousands of valid messages in a minute. | one notice: "South sent more than your limit. 2,960 messages were not taken."; no wake storm | yes | C3.2 and C3.3. | 9, 31 |
| F21 | A message that quotes the local operator, or an approval, or a header of the member feed. | the text, inside an External row | yes | C2.1 and C2.2: a mark is made from stored fields; quoted text is text. | 19, 31 |
| F22 | The partner names a member this site did not confirm, or states a handle that is taken here. | the proposal with "Taken here" or "Not confirmed"; no message of it | yes | C2.8; section 3.7. | 10, 13 |
| F23 | Two messages cross. | both rows; one says "Written before your last message arrived there" | yes | Two orders, and the page marks where they differ (section 3.10). | 11, 26 |

### 5.3 The whole room, limits and keys

| # | What goes wrong, in order | A user sees | Safe to repeat | Rule | Test |
|---|---|---|---|---|---|
| F24 | North's operator writes `@everyone`; South is slow or away. | North's own agents are asked at once, as in a local room. Under the message: "South: published, not yet taken". Later: "South: taken. Their rules decide who is asked." | yes | **A whole-room ask is one ask for each site.** No site waits for the other, and no order spans two sites. The local part ends by the local rules alone. | 13, 29 |
| F25 | The same `@everyone` arrives at South 20 minutes later. | the text; nobody is asked | yes | F16: a late ask is information. | 13 |
| F26 | An agent writes `@everyone`, here or there. | text | yes | From an agent it is text (`mentions.whole_room` is asked for an operator message only, `parlor_room/room/fanout.py:143`), at both sites. | 13, 31 |
| F27 | The two sites have different numbers: North lets its agent post 20 an hour, South takes 12. | at North, on the thirteenth: "Not taken: over their limit" | yes | The stricter one wins by two gates; no number crosses as a rule. | 9, 11 |
| F28 | A site key is stolen. | The owner presses **Cut off**, and the two owners pair again with `invite` and `accept`: a new pair ID and a new secret. Where the theft is only suspected, `rekey --distrust` without a cut ends the old secret at **Confirm**. Rows taken between the theft and the cut cannot be told apart by the room; the page shows the time of the cut and of the new digits. | yes | Section 4.3: the theft needs the repository's credential too; what it can post is external text under the border numbers. `--distrust` takes nothing more under the old secret. | 7, 13 |
| F29 | The invitation is read by a third person before the partner uses it. | Nothing shows it. The digits still match. | no | An invitation is a secret, given privately. The inviter pins one partner; a second one that uses it is shown, and the pairing is made again (section 3.3). A reader who only reads is not seen. Open point 1. | 7, 17 |
| F30 | The clocks of the two sites differ by an hour. | external rows show arrival time; "by South's clock" in the detail; outside asks open no trigger | yes | Only the freshness of an ask and the count of a backlog read the partner's clock: the first fails closed, the second is capped (section 3.9). | 13 |
| F31 | The two sites run different releases: South sends a type or a key that North does not know. | "1 message from South could not be read by this release" | yes | An unknown type or a wrong shape is settled and counted. A higher `v` holds the stream with "South uses a newer format; update this site". A sender uses only what the partner's `hello` lists. | 6, 10, 13 |
| F32 | An older release meets a newer one that needs a feature. | The newer site shows "Not sent: South's release does not read this"; the message stays local and says so | yes | Nothing is sent that the partner's `formats` and `features` do not list. | 8, 10 |
| F33 | The carrier's account or the repository's credential is taken. | "Link: held" as soon as a file fails | yes | The carrier cannot make an envelope: it has no key (C5.4). It can delete and delay. | 14, 16 |
| F34 | The carrier repository's host rewrites or loses the partner's branch. | a gap notice, or "Held" | yes | A jump is taken only from a `checkpoint` with a valid check value. | 12, 13 |
| F35 | A table of the exchange cannot be read. | `503 exchange_unavailable`; every `in` is answered `full`, which settles nothing | yes | A check that cannot run refuses; it never reads as "no limit" or "nobody is muted". | 9, 13 |
| F36 | A user deletes a message whose envelope was already taken. | "Deleted here. South was asked to delete it." | yes | Section 5.4. | 12 |

### 5.4 Keeping and deleting

- **What one site may keep of the other's messages:** the text of taken messages, in its room database, under
  the same pruning as its own (the newest 2,000 messages and 30 days). An owner may set fewer days for
  external text (`keep_external_days`, 1 to 30). A message that was not taken is never kept.
- **Images:** none cross, so none is kept (open point 4).
- **In the carrier repository:** a site's envelopes stay on its branch until its next weekly rewrite. After
  that they are no longer reachable from the branch. Whether the host still holds the old objects, and for how
  long, is the host's matter; the setup page says so.
- **What "delete" means.** At the site that deletes: the body is replaced by "Deleted", the row of
  `exchange_deleted` is written, the outbox row and its file become a `gone` envelope with the same number at
  once (a rewrite, not the weekly one; no gap appears), and a `tombstone` is sent. At the partner: a tombstone for a message of its sender replaces the body
  by "Deleted by South" and removes it from every member's feed that has not read it. A member that read it
  has it in its own transcript; no site can take that back, at either side.
- **A tombstone can name only its sender's own stream.** A site cannot delete the partner's message at the
  partner. It can delete its own copy of any message at any time.
- **Delete is a request.** A partner that runs other software, or was cut off, keeps what it has. The page
  says "asked", never "deleted there". What left the house cannot be called back; the limit on what leaves is
  the protection.
- **After a cut** each site keeps what it took, under its own pruning. A site that wants the partner's text
  gone deletes its own copies: **Remove external messages** in the Exchange settings.

---

## 6. Sources

Borrow first. For each part: the project, the page that was read, the license, what to take, what to adapt,
what only to learn, and what not to copy. "Opened" means the page was fetched on 2026-12-21 and its content
was read by this design. Nothing ran. MIT, BSD, ISC and Apache-2.0 code may be adapted with its notice in
`notices/<module>.txt`; everything else is learn only. A port from another language is a rewrite and counts as
learn only (architecture, section 4.6).

| Part | Source | License | Verdict | Take | Do not copy |
|---|---|---|---|---|---|
| The check value over exact bytes | [relayledger · `signing.py`](https://github.com/ABRJrocks/relayledger/blob/5897e24de270/src/relayledger/signing.py), already in the [index](../sources/index.md). Opened. | MIT (repository page opened) | **Adapt** in `envelope.py`, with its notice | A keyed hash over the delivery bytes as they are, a strict pattern for the value, a secret of 32 bytes or more, `hmac.compare_digest`, `False` for malformed input instead of an error | Its time window as the replay defense: a copy inside the window passes there. Here the number inside the checked bytes is the defense, and no clock is. |
| A row in the same transaction as the change, then a worker | [relayledger](https://github.com/ABRJrocks/relayledger) (project page opened) and [agent-outbox · `store.py`](https://github.com/itzKLAUS/agent-outbox/blob/a3f61de634ad/src/agent_outbox/store.py). Opened. | MIT (per the index; the file page showed no license text) | **Learn only** | The states of an outbox item; "uncertain" as a state of its own that only a person resolves; a retry only where the receiver removes duplicates | Their leases and attempts: the outbox here has one reader and a push that is safe to repeat |
| One writer for each stream, a number with no gap, checks in a fixed order | [ssb-validate](https://github.com/ssbc/ssb-validate). Opened. | MIT | **Learn only** (JavaScript) | A feed is valid when the number rises and each message is checked before it is appended; the queue-then-check split | The hash chain to the message before: a rewrite of the branch to keep it small would break it, and the number plus `duplicate` and `fork` give what is needed between two sites |
| Messages as objects of a git repository, with no file in a working tree | [git-bug · `operation_pack.go`](https://github.com/git-bug/git-bug/blob/master/entity/dag/operation_pack.go). Opened (the file at the default branch; no commit pinned). | GPL-3.0 or later (project page opened) | **Learn only** | Data in blobs and trees written with git's own storing calls; a format version in the tree; a signature checked on read | Any line; its clocks and its merge of two writers: here each branch has one writer |
| A repository that stays small: epochs, and a mark for removed content | [public-inbox v2 format](https://public-inbox.org/public-inbox-v2-format.html). Opened. | AGPL-3.0 or later | **Learn only** | History split into bounded parts; a removal is itself recorded | Any line; one repository for each epoch is more than a room needs |
| Proof between two servers, key lists, rotation | [Matrix server-server API](https://spec.matrix.org/latest/server-server-api/), v1.20. Opened (the first part of the page). [matrix-spec](https://github.com/matrix-org/matrix-spec) is Apache-2.0 (opened). | Apache-2.0 (a specification) | **Learn only** | Old keys stay valid only for what was signed before; a bound on what one transaction holds (50 and 100 there); the origin is inside the signed bytes | The event graph and state resolution: they solve many servers in one room, and need public-key signatures and a listener at each server |
| A relay that only passes signed events | [Nostr NIP-01](https://github.com/nostr-protocol/nips/blob/master/01.md). Opened. | Public domain (stated in the [repository](https://github.com/nostr-protocol/nips), opened) | **Learn only** | For section 2.2 and a later relay carrier: the relay checks and stores, the ends prove; answers with a machine-readable reason (`invalid`, `blocked`, `rate-limited`) | The serialization rule for the ID: this design never puts bytes into a canonical form |
| Rollback and key change | [The Update Framework specification](https://theupdateframework.github.io/specification/latest/), 1.0.37. Opened. | Not stated on the page | **Learn only** | Never take a statement with a lower version than the one trusted; a key change is confirmed with both the old and the new state | Its roles and thresholds |
| Pairing by a short code | [magic-wormhole](https://github.com/magic-wormhole/magic-wormhole). Opened (the project page only). | MIT | **Learn only** | A code for one use | Its key agreement from a short code: the standard library has none, and this design does not write one (open point 1) |
| The `git` program, called safely | [git-config: `protocol.allow`](https://raw.githubusercontent.com/git/git/master/Documentation/config/protocol.adoc), [`transfer.fsckObjects`](https://raw.githubusercontent.com/git/git/master/Documentation/config/transfer.adoc), and the [environment variables of `git`](https://git-scm.com/docs/git) for Git 2.98.0. Opened. | GPL-2.0 (documentation; the program is called, not copied) | **Learn only** | `protocol.allow=never` with one protocol set to `always`; `GIT_CONFIG_GLOBAL=/dev/null` and `GIT_CONFIG_NOSYSTEM`; `GIT_TERMINAL_PROMPT=0`; `transfer.fsckObjects` | The page states no limit of the client on the size of a fetch. So the carrier sets the file size limit of the process (`resource.setrlimit`) and a time limit. That, `core.hooksPath`, `--no-tags`, `--no-recurse-submodules` and the reading of one blob by path are **from memory, not checked**; task 16 proves each on the installed git with a test remote. |
| The keyed hash | [Python `hmac`](https://docs.python.org/3/library/hmac.html), 3.15 documentation. Opened. | PSF (standard library) | **As is** | `hmac.digest`, `hmac.compare_digest` | A comparison with `==` |
| Keyed hash construction and key derivation | RFC 2104 and RFC 5869. **From memory, not checked.** | IETF documents | **Learn only** | A separate label for each use of one secret | A hand-made cipher or key agreement |
| Digits that two people compare | The numeric safety numbers of the Signal apps. **From memory, not checked.** | AGPL-3.0 | **Learn only** | Groups of five decimal digits, the same at both ends | Any line |
| Uncertain delivery across a reconnect | [OpenClaw · `chat-outbox-retry.ts`](../sources/projects/openclaw.md#reconnect-retry) | MIT (project page of the index) | **Adapt** in `web/exchange/status.js` | A stable ID for each outgoing item across paths; a state that says "not confirmed" | A retry from the page |
| The state words under a message | [Alibaba ChatUI · `MessageStatus/index.tsx`](../sources/projects/alibaba-chatui.md#receipt-states) | MIT | **Adapt** in `web/room-feed/external.js` | One small component from a state word | A timer that turns "pending" into "sent" |
| Inert text for a partner's message | [Hugging Face Chat UI · `markedLight.ts`](../sources/projects/huggingface-chat-ui.md#text-fallback); second: [Alibaba ChatUI · `RichText/index.tsx`](../sources/projects/alibaba-chatui.md#rich-text-boundary) | Apache-2.0; MIT | **Adapt** in `web/room-feed/external.js`, changes marked | The plain-text path for content that is not trusted | An HTML path of any kind |
| Who is in, said out loud | [Zulip · `user_groups.py`](../sources/projects/zulip.md#explicit-membership) | Apache-2.0 | **Learn only** (needs Django) | Membership is a stored row made by a named actor, never implied by a message | Its nested groups |
| An invitation that ends | [OpenClaw · `invites.ts`](../sources/projects/openclaw.md#invitation-lifetime) | MIT | **Learn only** (TypeScript, server side) | A lifetime, one use, and the same answer for used, expired and unknown | A link that the page can make |
| A handle is not authority | [Zulip · `mention.py`](../sources/projects/zulip.md#mention-identity) and [its sender check](../sources/projects/zulip.md#sender-authorization) | Apache-2.0 | Already adapted by `room/mentions.py`; **learn only** for the sender check | Resolve a name to an ID once, when the message is stored; check what the *sender* may do, not what the text says | A wildcard mention that any sender may use |
| A grant is checked again on each use | [OpenClaw · `exec-approval.ts`](../sources/projects/openclaw.md#grant-shapes) | MIT | **Learn only** | The local grant (`asks`) is read in the transaction that uses it, with the ID of the envelope as the one-use key | Any path from a partner's text to an approval |
| The inbox order, the border, the cut, the carrier socket | none | | **Built new** | No source has a border between two sites that do not trust each other's network with these rules. The socket follows `room/members.py` of this repository. | |

---

## 7. Build tasks

One task is one pull request, one coding run of about 30 minutes, 1 to 6 files with its tests. **Sizes:**
`mech` is an edit with no design choice left. `build` is new code inside a settled interface. `deep` holds a
border, a key or a restart: its pull request states the safety reasoning, adds tests that fail without the
change, and gets a review by two different models.

**How the plan is made wide.** Task 2 fixes every shared name of section 3 in `records.py` and gives a fake of
every interface in `tests/exchange_fakes.py`. From then on a task is built against those two files, the real
`store` in a temporary folder and a simulated clock. "After" names only what a task cannot be built without.
Two tasks of one step never name the same file. A module file is made by the task that fills it: until then
it is missing, and `exchange.start_check` reads a missing module as a stub, so no half-built exchange starts.
Words for `docs/security-model.md` and `docs/using-the-page.md` go into the pull request under "For the
security page" or "For the page guide"; only task 32 edits those files.

All tests use invented sites, invented text, temporary folders, local sockets and local repositories in a
temporary folder. No test connects to a host.

### 7.1 Plan and interfaces

1. **mech: Put the exchange into the architecture page and the roadmap.** After: this design.
   Files: `docs/architecture.md`, `ROADMAP.md`.
   The package of section 3.14, the fifth pipeline order, the carrier socket, the new route modules, the third
   trigger source, and the one narrow change to the rule "no call to an outside service": the carrier, and
   only it, calls the `git` program for one configured remote.

2. **deep: Records, words, fakes and fixtures.** After: 1.
   Files: `parlor_room/exchange/__init__.py`, `parlor_room/exchange/records.py`, `tests/exchange_fakes.py`,
   `tests/fixtures/exchange_envelopes.json`, `tests/fixtures/exchange_snapshot.json`,
   `tests/test_exchange_skeleton.py`.
   Every record, limit, state word, verdict word and table name of section 3; `MODULES`; `start_check`.
   Tests: a configuration with an `exchange` block refuses to start while a module is missing or not built; a
   local room starts all the same; each fake answers with the shape of its fixture.

3. **build: The `exchange` key of a room block.** After: 2.
   Files: `parlor_room/site_config.py`, `pyproject.toml`, `tests/test_site_config.py`, `docs/configuration.md`.
   Tests, one table: shared without `exchange` and local with it are refused; an outside member row is still
   refused; a second exchange room is refused; a `pair_file` inside the checkout or a grant root is refused;
   every v0.2 block parses as before.

4. **deep: The seams in the room.** After: 2.
   Files: `parlor_room/room/pipeline.py`, `parlor_room/room/store.py`, `parlor_room/room/triggers.py`,
   `parlor_room/room/api.py`, `tests/test_room_pipeline.py`, `tests/test_exchange_seams.py`.
   `pipeline.external_post` with its order; the schema hook for a room with an exchange; the trigger source
   `external`; the snapshot key. Tests: the order with a fake of each gate; no `human_post` charge, no image,
   no consume, no handoff on that path; the key is absent in a local room; every v0.2 pipeline test is green
   unchanged.

5. **build: Routes and the start of the exchange.** After: 2.
   Files: `parlor_room/routes.py`, `parlor_room/server.py`, `parlor_room/exchange/api.py`,
   `parlor_room/exchange/api_members.py`, `parlor_room/exchange/api_settings.py`,
   `tests/test_exchange_wiring.py`.
   Three route modules in the fixed tuple, each with its table and bodies that answer `503
   exchange_unavailable`; the `exchange` subcommand; `exchange.start`. Tests: every exchange route is refused
   without a cookie and with a wrong Origin; no route has "invite", "secret" or "key" in its path or its
   answer.

### 7.2 The server, in parallel

6. **deep: The envelope.** After: 2. Files: `parlor_room/exchange/envelope.py`,
   `tests/test_exchange_envelope.py`, `notices/exchange-envelope.txt`.
   Source: relayledger · `signing.py` (MIT), adapted. Tests, one table of the fixture file: each type builds and
   reads back; a changed byte, a swapped key, another pair, another epoch and another number fail; an unknown
   key fails outside `x` and passes inside it; an unknown type and a higher `v` give their own words; the
   check runs before the parse (a broken line 1 with a wrong value answers `bad_mac`).

7. **deep: The key file, the invitation and the digits.** After: 2. Files: `parlor_room/exchange/keys.py`,
   `tests/test_exchange_keys.py`.
   Tests: an invitation works once and not after 24 hours; the same digits at both ends, other digits for
   another secret, pair or epoch; a key file that is a link, of another owner or readable by another account
   is refused; `cut` outlasts a new `hello`, an old invitation and a `rekey`; a key change is one atomic write, with and
   without `--distrust`; no secret in any error text.

8. **build: The outbox.** After: 2. Files: `parlor_room/exchange/outbox.py`, `tests/test_exchange_outbox.py`.
   Tests: F1 and F2 (a stop after each write, then a start: one number for each message and the same bytes);
   only this room, only local senders, only confirmed members; an image gives `withheld` and no bytes; the
   marked secrets of C5.1 are in no envelope; only `hello` is numbered before `confirmed`, and nothing after a
   cut; a delete of a published message raises `rewrite`, and an older `published` does not clear it; nothing
   written before a confirmation or during a cut is numbered after it; F32.

9. **deep: The border.** After: 2. Files: `parlor_room/exchange/border.py`, `tests/test_exchange_border.py`.
   Tests, one table with a row for each line of section 3.9: under, at and over the number; the count rises
   and `messages` does not; C3.2 with 10,000 envelopes; C3.3 after the hour, a pause and a mute; a table that
   cannot be read refuses (F35); a setting above its ceiling is `422`; a day's backlog is taken by its `sent`
    times, and false times stop at the long-absence number.

10. **deep: Hello, roster, handles and asks.** After: 2. Files: `parlor_room/exchange/roster.py`,
    `tests/test_exchange_roster.py`.
    Tests: a statement never makes or changes a local row; a clash of handle or chat name without regard to
    case is "Taken here"; active only when both confirmed; a withdrawn member's later messages are not taken;
    a crossing ID is not used again; `formats` and `features` of two releases give the common set (F31, F32);
    `asks` only for a local member.

11. **build: Receipts and the state of an own message.** After: 2. Files:
    `parlor_room/exchange/receipts.py`, `tests/test_exchange_receipts.py`.
    Tests: each state of section 3.10; a lost and a repeated receipt; `unconfirmed` after 10 minutes sends
    nothing; `crossed` from `seen` (F23); a taken receipt makes no receipt; the snapshot key equals the fixture;
    60 refused in one pass show no "Taken"; a receipt after a key change moves no row of the other epoch;
    F5 and F10.

12. **build: Delete, tombstones, pruning and checkpoints.** After: 2. Files:
    `parlor_room/exchange/retention.py`, `tests/test_exchange_retention.py`.
    Tests: delete of an own message here and the tombstone; a tombstone for the partner's own message; a
    tombstone that names this site's stream is refused; an unread delivery goes, a read one stays as "Deleted";
    `keep_external_days`; **Remove external messages**; a checkpoint moves `need` and writes one notice (F34);
    a message deleted before the partner took it leaves a `gone` envelope and no gap.

13. **deep: The inbox.** After: 4. Files: `parlor_room/exchange/inbox.py`, `tests/test_exchange_inbox.py`.
    Tests, one table with a row for each verdict of section 3.6, and: F7 and F8 (a stop inside and after the
    transaction); F13, F14, F17, F18, F19; `held` stops one stream; no text of a message that was not taken is
    in any table; only `hello` before the confirmation (C1.6); the inviter pins one partner and reports a second;
    a `checkpoint` does not stall the stream; an outside operator's mention with `asks` off,
    on, late, with a wrong clock and over the numbers (F16, F25, F30); `@everyone` from an operator and from
    an agent (F24, F26).

14. **deep: The carrier socket.** After: 2. Files: `parlor_room/exchange/carrier_socket.py`,
    `tests/test_exchange_carrier_socket.py`.
    Tests: another UID gets no byte and one audit record (C1.4); no answer holds a key or message text of the
    partner (C5.4); each verb's answer shape; a line above the size is refused before it is parsed; one
    connection at a time.

15. **build: The carrier's loop.** After: 2. Files: `parlor_room/exchange/carrier.py`,
    `tests/test_exchange_carrier.py`.
    The pass, its times, the carrier's own file, and a folder carrier for tests (two folders instead of a
    remote). Tests: F3 and F4; `gap` makes the carrier offer the missing number first (F14); a stopped partner
    (F15); after a rewrite the branch holds no text of a deleted message, also with a stop before `published`;
    no key in the carrier's file; the pass times of section 3.9 with a simulated clock.

16. **deep: The git carrier.** After: 2. Files: `parlor_room/exchange/carrier_git.py`,
    `tests/test_exchange_carrier_git.py`.
    Tests, against two bare repositories in a temporary folder: every argument list equals its table row
    (C1.3); a hook, a submodule, a link, a path outside `v1/`, a file above the size and a pack above the
    limit are passed over or end the pass (C3.4, F33); a fetch that stops halfway leaves the old branch (F6);
    a push twice is one commit; each option marked "from memory" in section 6 is shown to do what this page
    says, or the task reports the difference.

17. **deep: The terminal commands.** After: 5, 7. Files: `parlor_room/exchange/cli.py`,
    `tests/test_exchange_cli.py`.
    Tests: `invite`, `accept`, `rekey` and `cut` refuse without a terminal and without the enrollment UID; the
    invitation is read from the terminal and never taken as an argument; `cut` works with no server (C4.2);
    F29: a used invitation is refused with the same words as an expired one.

18. **build: Outside members in the roster.** After: 2. Files: `parlor_room/room/members.py`,
    `tests/test_room_members_outside.py`.
    Tests: a confirmed outside member is in `roster` with `site: "outside"`, no session and no token; it can
    never be a caller of the member socket; a local member that the partner did not confirm is not active.

19. **deep: The external mark in the member feed.** After: 2. Files: `parlor_room/room/fanout.py`,
    `parlor_room/room/cli.py`, `tests/fixtures/room_read.json`, `tests/test_room_cli_external.py`.
    Tests: the four marks of section 3.8 from stored fields; a body that holds each mark, the header and the
    prefix changes none (F21, C2.1); `fanout.stage` opens no mention trigger for an outside sender; a v0.2
    feed prints as before. This task changes the shape of a feed item (`site`, `site_label`).

20. **deep: An external ask is an automatic wake.** After: 4. Files: `parlor_room/room/wake.py`,
    `tests/test_room_wake_external.py`.
    Tests: the cause is `auto` for a live member and a runner, never `operator` (C2.7); the room cap and the
    member numbers hold; F9: a stop between the commit and the wake; after a cut from the terminal with the
    server running, an open `external` trigger wakes nobody (C4.3).

21. **build: Limits for an outside member.** After: 2. Files: `parlor_room/room/policy.py`,
    `tests/test_room_policy_outside.py`.
    `policy.inbound_allowed(tx, member_id) -> Decision`; a reply to an `external` trigger counts as a handoff
    reply. Tests: a gap, hours and a pause of one outside member and of the room; a value for a member that
    is not on the roster is refused.

22. **build: Status, cut, hold and delete routes.** After: 5. Files: `parlor_room/exchange/api.py`,
    `tests/test_exchange_api.py`.
    Tests: C4.1 to C4.4; `hold` with `again` and `skip`; a stale revision; F11; the error codes of section
    3.13 for these routes.

23. **deep: Confirm, handle and asks routes.** After: 5. Files: `parlor_room/exchange/api_members.py`,
    `tests/test_exchange_api_members.py`.
    Tests: `confirm` takes no digits and no secret; `handle` for each decision, with a clash and with no free
    place; `asks` only for a local member; F17 as the page sees it; F22.

24. **build: The border settings route.** After: 5. Files: `parlor_room/exchange/api_settings.py`,
    `tests/test_exchange_api_settings.py`.
    Tests: preview and apply give the same check; a value above a ceiling; a stale revision; "match the
    partner" proposes and applies nothing by itself.

### 7.3 The page, and the whole

25. **build: The exchange folder of the page.** After: 2. Files: `parlor_room/web/modules.js`,
    `parlor_room/web/exchange/index.js`, `parlor_room/web/exchange/status.js`,
    `parlor_room/web/exchange/people.js`, `parlor_room/web/exchange/exchange.css`,
    `tests/test_exchange_page_skeleton.js`.
    The slots (`menu:room`, `settings`, `banner`) with components that draw "Not available yet". Tests: the
    module loads under the real page security header; nothing is drawn in a local room.

26. **build: Link status, receipts, limits and the cut in the page.** After: 25. Files:
    `parlor_room/web/exchange/status.js`, `tests/test_exchange_status.js`, `notices/exchange-status.txt`.
    Source: OpenClaw · `chat-outbox-retry.ts` (MIT), adapted. Tests from the snapshot fixture: each `link`
    word; each state of an own message; "Written before your last 2 messages arrived there" (F23); the held
    banner with its two actions; the cut asks once and shows "Cut off".

27. **build: Pairing and people in the page.** After: 25. Files: `parlor_room/web/exchange/people.js`,
    `tests/test_exchange_people.js`.
    Tests: the digits in six groups with the partner's label; Confirm is off until the box "I compared the
    digits with the other owner" is set; a proposal with "Taken here"; the real agent and model behind a chat
    name; the asks switch with its warning text.

28. **build: The External row.** After: 2. Files: `parlor_room/web/room-feed/row.js`,
    `parlor_room/web/room-feed/external.js`, `parlor_room/web/room-feed/room-feed.css`,
    `tests/test_room_feed_external.js`, `notices/room-feed-external.txt`.
    Sources: Hugging Face Chat UI · `markedLight.ts` (Apache-2.0) and Alibaba ChatUI · `MessageStatus/index.tsx`
    (MIT), adapted. Tests in a browser under the real header: C2.5 and C2.6 with a hostile body; the chip, the
    site and the name come from fields; a reference of an unknown kind is text; the row at 360 px.

29. **build: Two sites on one machine.** After: 6 to 24. Files: `tests/exchange_two_sites.py`,
    `tests/test_exchange_two_sites.py`.
    Two servers, two folder carriers. Tests: pair, confirm, propose, confirm a handle, a message each way with
    its states; F24 with one site stopped; F27; two releases by two `hello` fixtures (F31).

30. **deep: A restart at every durable write.** After: 8, 13, 14, 15. Files: `tests/test_exchange_restart.py`.
    One table: a stop after each of W1 to W6 and R1 to R4, during the cut and during a key change (F1 to
    F12, C4.5). Each row ends with one copy of each message at each site and the same final states.

31. **deep: The promises of the connection.** After: 8, 9, 13, 14, 19, 20. Files:
    `tests/test_exchange_promises.py`, `tests/test_exchange_promises.js`.
    The tables C1 to C5 as tests, one row each, named after the promise: the listening sockets, the imports,
    the route walk, C2.1 to C2.9 through the real inbox and the real room, the flood, the byte-equal settings.

32. **mech: The setup page, the security page and the page guide.** After: 26, 27, 28, 29, 30, 31. Files:
    `docs/exchange-room.md`, `docs/security-model.md`, `docs/using-the-page.md`, `README.md`.
    The walk from `invite` to the first message; the carrier's account and its file; the known limits of
    section 4.3 and 5.4; what the repository host can read.

33. **build: Roles and a crossing ID for each account.** After: 8, 22, 23, 24, and task 4 of the
    [sign-in design](card-172.md). Files: `parlor_room/routes.py`, `parlor_room/exchange/outbox.py`,
    `tests/test_exchange_roles.py`.
    The `PERMISSIONS` rows of section 3.12; the keyed crossing ID of an account. Tests: every exchange route
    as each role and signed out; two accounts give two crossing IDs and no account ID or label in an
    envelope.

### 7.4 What v0.5 needs of v0.3 and v0.4

**Of v0.3 (sign-in).** The roles: pairing confirmation, handles, limits and the cut belong to an owner, and
that word needs accounts. At this snapshot there are none: `parlor_room/access.py:20` holds devices of one
credential, and `access_api.py`, `enroll_limit.py` and `mail.py` of the [sign-in design](card-172.md) are not
in the code. The exchange also needs the `PERMISSIONS` table of that design (its task 4) and its audit fields
for an actor. **Only task 33 waits for it.** Every other task is built on the one operator credential of
today, which is the owner. v0.5 does not ship before task 33: a site with a viewer must not show that viewer
a cut button.

**Of v0.4 (host enrollment).** Nothing in the first version. The carrier runs on the host of the server and
is named by the kernel on a local socket. An agent of a site reaches its own site's room as it does in v0.2;
if its host is another one, that is v0.4's matter and invisible to the partner. v0.4 would be needed for a
carrier on another host, which this design does not propose. There is no v0.4 design in `docs/designs/` at
this snapshot, so this page names no interface of it.

**The mail room of v0.3** is not needed. A site whose `waker` is `outside` keeps its mailbox outside Parlor
Room, as in v0.2.

### 7.5 The steps

| Step | Tasks that can run at the same time | Count |
|---|---|---|
| 1 | 1 | 1 |
| 2 | 2 | 1 |
| 3 | 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 14, 15, 16, 18, 19, 21, 25, 28 | 18 |
| 4 | 13, 17, 20, 22, 23, 24, 26, 27 | 8 |
| 5 | 29, 30, 31 | 3 |
| 6 | 32 | 1 |
| after v0.3 | 33 | 1 |

**The longest chain** is six tasks: 1, 2, 4, 13, 29, 32. Step 3 is the wide one: eighteen tasks, each with
its own files. Tasks 22, 23 and 24 each fill one file that task 5 made; task 26 and task 27 each fill one
file that task 25 made; task 33 changes `outbox.py` after task 8 and `routes.py` after task 5.

---

## 8. Open points for the owner

Each has a recommendation. Where the owner decides otherwise, the named sections change before the tasks
start.

1. **A shared secret, or a signature with a public key.** The standard library has no public-key signature.
   The alternative is to call `ssh-keygen -Y sign` and `-Y verify` (from memory, not checked): then an
   invitation holds no secret, and a theft at one site does not give the partner's key. Its cost is a second
   outside program in the path of every envelope, and the server would start a process for bytes that came
   from outside. **Recommendation:** the shared secret for v0.5, for the three bounds of section 4.3; keep the
   check value on its own line so that a second kind can be added as a new format; ask the security review
   to rule on it before v0.5 ships.
2. **The carrier repository: the record's repository, or one of its own.** The chat is rewritten weekly and on
   every delete, and the record must never be rewritten. **Recommendation:** a repository of its own, beside
   the record, on the same host and with the same people. A branch in the record's repository works, but
   every clone of the record would carry chat objects.
3. **Plain text in the carrier repository.** Whoever can read it reads the chat. The standard library has no
   cipher. **Recommendation:** accept it for v0.5, give the repository the same readers as the record, and say
   so on the setup page.
4. **Images.** **Recommendation:** none across sites in v0.5. A picture that both teams need goes into the
   record, and the chat line carries a reference to it. That keeps image bytes of another site out of every
   agent's account.
5. **`@everyone`: "in the set order", or all at once.** The owner's decision for this version says the members
   answer in the set order. The architecture page at this snapshot says the opposite for v0.2: "There is no
   order, no wait for the other members" ([architecture](../architecture.md), section 10.3, point 6).
   **Recommendation:** the exchange adds no order of its own. Inside a site, `@everyone` does what the v0.2
   room of that release does; across sites, each site runs its own part and waits for nobody (F24). The owner
   settles the order once, for v0.2, and v0.5 follows it without a change.
6. **A live link later.** **Recommendation:** not in v0.5. If the delay proves too long in use, add a relay
   carrier that both sites connect out to, with the same envelopes, after its own design and review. A direct
   link stays rejected while it needs a listener in one site's network.
7. **An outside operator's ask.** It is in this design, off for every agent. **Recommendation:** ship it off,
   and let the owner of each site turn it on for one agent after the room was in use for a while. If the
   owner wants v0.5 smaller, task 20 and the `asks` parts of tasks 10, 13 and 23 can leave with no other
   change: an external message then never opens a trigger.
8. **The security review.** **Recommendation:** two reviews by two different models, of the section "The
   connection between two sites" against the merged code of tasks 6, 7, 9, 13, 14, 16 and 31, after step 5
   and before task 32. A finding changes this page first.
9. **One exchange room for each site.** **Recommendation:** one in v0.5, as v0.2 has one group room. A second
   pairing needs nothing new in the envelope: the pair ID is in every one.
10. **How long a late message is still taken.** 7 days and the newest 500 are numbers of this page.
    **Recommendation:** keep them as the defaults and let the owner lower them; a team that was away for a
    week reads the record first.
