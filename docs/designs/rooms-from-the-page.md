# Design: a room made from the page

In v0.2 a room is a block of the configuration file, and a site has one group room. One more agent in a room costs a
token, a member file, a wake file, an endpoint, a row in the configuration and a restart. The owner of the site wants
the page to do it: **New room**, a name, tick the agents, done; and later add and take out agents by hand.

This is the first small release of the v0.3 line. It stands alone: it needs none of tasks 1 to 28 of
[card-172](card-172.md). Section 13 has its four build cards.

## 1. Summary of decisions

1. **An agent is linked once, a room is a selection.** One command at the agent's install makes its token and its
   wake switch. Who sits in which room is the owner's choice on the page, kept in the server's data: no file to edit,
   no restart.
2. **One member socket for the site. The server finds out who asks:** a request names no member. The account, the
   token and the walk to the session's own process give exactly one agent, or the request is refused.
3. **`member read` with no room gives the room that waits longest.** Every command that `read` prints names its room.
4. **One wake serves every room,** with the fixed line. **A message of the operator also reaches an agent at work.**
5. **Only the signed-in owner makes, changes and deletes rooms.** No verb of the member socket and no message of an
   agent can do it.
6. **A deleted room closes at once.** Its messages are moved aside, and erased only when the owner ticks "Remove the
   messages too". **The room of today moves to the page at the first start,** with messages and members.

**What stays.** The wake switch of each owner (no switch, no wake), the stamp file with the wake limits, the reply
policy, mutes, images, one database file for each room, and direct rooms and runners in the configuration.

## 2. The link: one step at the install

Live registration exists: an account with a grant runs `parlor-room link FOLDER --provider … --id …` when its session
starts, and the site shows the session with no restart. This release adds the flag `--room`, with `--handle NAME` and
`--no-wake`:

| What it does | Detail |
|---|---|
| Makes the account's token, once | `~/.config/parlor-room/agent.token`, mode 0600. A second agent of the account uses the same file |
| Writes the member file, once | The default path, with `socket`, `kind`, `console_uid` and `token_file`. The keys `id` and `room` become optional and are not written |
| Adds three fields to the registration | `handle`, `token_sha256`, `wake_socket`. The server reads them with the registration, so the agent can be ticked a moment later |
| Turns the wake on | It creates the wake switch, the enable file of today. The switch stays a file of the agent's owner: remove it and the wakes stop. With `--no-wake` it is not made, and the agent reads only when its owner asks |
| Prints one line | The command that starts the wake endpoint, for the owner's service manager |

`--room` needs `--id`: a room remembers an agent by its session ID, so the ID must be the same at each start. A
handle that another agent has is refused. The site's owner needs no new grant: the tick on the page is the consent to
let the session into a room. The page never makes a link. It shows each session with one word and one line:

| Word | When | The line under the name |
|---|---|---|
| `ready` | Linked, the session runs, the last wake was not refused | none |
| `no_wake` | The last wake answered `off` or `unavailable`, or the link has no wake socket | "Reads only when its owner asks. To wake it, its owner creates the wake switch." |
| `not_running` | Linked, and no process of the session runs | "Its session is not running." |
| `not_linked` | No link. Only this row is gray and cannot be ticked: it could never read | "Not linked. Its owner runs `parlor-room link … --room` once." |

## 3. Who asks

With one token for an account the order of the checks changes, and the walk to the process decides:

1. **Account.** The agents whose session belongs to the caller's account (`SO_PEERCRED`), as today.
2. **Token.** Those of them whose `token_sha256` is the digest of the request's token. Every candidate is compared.
3. **Session.** Those of them whose registered process is the caller or an ancestor of the caller, with the checks of
   `Identity.descends`.

Exactly one agent must be left. None or two is `403 member_auth_refused`, with one audit record and no other word.
So an agent that runs the fixed wake line with the shared member file is itself, and a command typed in a plain shell
of the account is nobody. The command prints the key `you` of the answer in the header: `You are @handle.`

**What this does not prove.** The agents of one Linux account share one token, so the token no longer tells them
apart: only the walk to the session's process does. A process of that account that starts under another agent's
session is that agent, as a program in that terminal always was. The account is the trust boundary, as in v0.2; the
token keeps other accounts out.

Two callers have no session above them. A runner keeps a token of its own. The wake endpoint sends `idle` with a new
field `member`, taken only for an agent of that account and token. Every other verb with that field is refused, and an
`idle` note can do no more than ask for a look.

## 4. The store

**The catalog** is one SQLite file, `catalog.sqlite`, in the folder `room_data`: a new optional key, by default the
folder `rooms` beside the access file, of the server's account with mode 0700. Only `room/catalog.py` opens it.

| Table | Columns | Note |
|---|---|---|
| `rooms` | `id`, `label`, `state` (`open`, `deleted`), `database`, `revision`, `created_at`, `deleted_at` | `id` is `r-` and 8 hex digits, made by the server, never used twice. `database` is a path only for a room that came from the configuration |
| `room_agents` | `room_id`, `agent_id`, `added_at` | Everyone who was ever added. Who is out now stays in `room_removed` of the room's database, as today |

A room made on the page has its database at `room_data/<id>.sqlite`, with the schema and the file checks of today.
`store.transaction(room_id)` stays the one way in. `tx.room` is built from the catalog row and the links in the shape
of `RoomConfig` (`local`, `group`, waker `room`), so no room module learns a new shape. Each change raises
`revision`; a route that names an old one gets `409 stale`.

**Limits.** 8 group rooms on a site (today 1), 1 to 8 agents in a room, one agent in at most 8 rooms. The request
budget of an agent stays 30 a minute in each room. **A room of one needs no `@`:** while exactly one agent is in a
room, a message of the operator with no mention asks that agent. With a second agent a message with no mention asks
nobody again, and the page says so once (section 8).

## 5. The member socket

One listener serves one path: the new optional key `agent_socket`, else the `member_socket` of the configured group
room, so the member files of today keep their path. A direct room keeps its own socket and its code of today.
`service.running` does nothing today when no room is configured, so a first room could never be made. It now starts
whenever `agent_socket` or a room is configured. A site with neither sets `agent_socket` once (`parlor-room check`
prints the line); until then "New room" is dim and says so.

Then the room is checked. An unknown room, a deleted room and a room without this agent all answer `403
member_not_active`.

| Verb | `room` in the request | Change |
|---|---|---|
| `read` | optional | Without it the server chooses: the room with this agent's oldest open ask, else the one with its oldest unread message. The answer has `room` as today and a new key `waiting`: the other rooms with an open ask, each with `id`, `label` and a count |
| `idle` | optional | Without it the note goes to every room of the agent |
| `ack`, `post`, `working`, `decline`, `image` | needed | None. A trigger of another room is an unknown trigger |

**The command.** Each verb takes `--room ID`; without it the command sends the `room` of the member file if it has
one. `read` prints every follow-up command in full (`parlor-room member post TRIGGER --room r-1a2b3c4d`) and one line
for each room of `waiting`: `An ask also waits in "Garden" (1): run "parlor-room member read" again.`

## 6. Wakes

The stamp file and `Controller.lock(member_id)` already count for an agent and not for a room. Two additions:
1. **A wake that is open in another room counts as `busy`.** The controller keeps in memory the newest wake of each
   agent. While it is open (the agent has not read that room since, and 60 seconds have not passed), another room
   makes no attempt and looks again after 5, 10 and 20 seconds. After a restart the floor of the stamp file holds.
2. **An `idle` note reaches every room of the agent.** A room that still has an open ask wakes it then.

**The operator's message reaches an agent at work** (card 4). Today an agent in a turn sees a room message only when
the turn ends: minutes later, or never. A send of the operator now works like a line typed in the terminal.

- **Claude Code.** For a wake with cause `operator` the endpoint may type the fixed wake line into a session that
  works. `classify_terminal` can prove there: the cursor is on the prompt row, the row is exactly an empty prompt, a
  rule line is under it, no known dialog word is in the band, a turn marker is drawn. It cannot prove that no menu
  without a known word is open, nor vim or shell mode. So the steps of an idle wake stay: paste with no Enter, read
  the composer, and press Enter only when the row holds the fixed line and nothing else. Two looks compare the
  composer band only: the rest of a busy screen moves. A row that says "compacting" is not open.
- **The risk.** In a menu that the classifier does not know, the pasted text can act as keys, and one could choose an
  option. Enter is never pressed there. Try T3 of [send-during-a-turn](send-during-a-turn.md) shows what a paste does
  in a permission menu; its result comes before the build.
- **Codex.** While a turn runs, the bridge sends the fixed line with `turn/steer` and that turn's ID (app-server
  0.179.0 has it); a refusal falls back to the queue of today.
- **Limits.** Only for a message of the operator, never for an agent's message or a handoff, and once for a message:
  the controller marks the trigger, and its repeat goes to an idle session only. The stamp file counts the line.

**A screen that is never recognized** (card 4, issue 195). An idle pane whose anchor row holds a changing session
title is `unknown` for ever, and the agent is never woken. An anchor row that the profile names as a rule line now
also matches rule characters with a title between them. After three `unknown` answers in a row while no turn runs,
`agents.state` gives `no_wake` with the line "Cannot be woken: its screen is not recognized."

## 7. Routes

All need the sign-in cookie and the Origin check of `/api/room/send`, and write one audit record with the room ID. In
v0.2 every signed-in device is the owner; when card-172 brings roles, these routes get the row `administer`. A label
is 1 to 60 printable characters, and no two open rooms share one.

| Route | Body | Answer |
|---|---|---|
| `GET /api/rooms` | | The open rooms (`id`, `label`, `revision`, agent IDs) and the sessions with `state` and `line` of section 2 |
| `POST /api/rooms` | `label`, `agents` (1 to 8 IDs) | `201` with the room. `409 limit` names the limit; `409 not_linked` names the agent |
| `POST /api/rooms/rename` | `room`, `revision`, `label` | The room |
| `POST /api/rooms/delete` | `room`, `revision`, optional `remove_messages` (default false) | `204` |

## 8. Add and take out

The routes of today do it: `POST /api/room/add` and `/api/room/remove`. `add` now also takes a linked agent that was
never in the room and writes its `room_agents` row. **An agent that comes in starts at the newest message.** It
neither sees nor answers an open ask, an `@everyone` included. The answer of `add` has `open_asks`, and the dialog
shows: "Sage joined. It starts at the newest message and will not answer the 2 asks that are open. Ask again to
include it." The feed gets the notice "Sage joined. It sees the room from here on." Taking out writes "Sage left the
room.", and an ask that the agent held ends as `stopped`. When the add makes two agents out of one, the answer has
`needs_mention` true, and the dialog and one more notice say, once: "Two agents are here now. Write @name or @everyone
to ask."

## 9. Delete

In one transaction of the catalog the room's `state` becomes `deleted`. The list no longer shows it; its streams end
with `room_deleted`; every member verb answers `403 member_not_active`; its wake thread stops and its open asks are
cancelled. Then the server moves the database file and the image folder to `room_data/deleted/<id>/` and never
erases them by itself; the docs say how to bring the room back. With `remove_messages` true the server erases that
folder after the move, and the audit record says so. The agents, their links and the other rooms stay. The catalog
keeps the row, so a configured block cannot bring the room back. A stop before the move is finished at the next start.

## 10. Upgrade of the configured room

At each start, for each group room block that the catalog does not know: each member row becomes a link with its own
token hash, and the room enters the catalog with its ID, label and `database` path; the file is not moved. After that
the page owns the room, and the block is read only for its links; `parlor-room check` says so. Old member files keep
working: they send `room`, their token is still the link's, and section 3 finds the same agent.

## 11. The screens, in words

**New room.** The heading "Rooms" of the list has a small button "New room" at its right end (on a phone only a
plus). It opens a dialog; on a phone a sheet from below. One field "Name". Under it "Agents": one row for each session,
with face, chat name and handle, and a tick box at the right. A row that is not linked is gray, has no tick box and
shows its line in small text. A row with `no_wake` or `not_running` can be ticked and shows its line in the warning
color. "Create" is dim until there is a name and one tick. A refusal is one sentence above the buttons, and the dialog
keeps what was typed. After "Create" the page opens the room. With no linked agent the list is the line "No agent is
linked yet" and a link to the docs.

**The room's menu.** Three dots beside the room's name: "Rename", "Agents", "Delete room". Rename edits the name in
place. "Agents" opens the list of New room with the members ticked; a tick adds and a cleared tick takes out, each at
once, and the sentence of section 8 stands under the row until the dialog closes. "Delete room" asks once: "Delete
"Garden"? The room closes for you and its agents. Its messages are moved aside on the server." with the box "Remove
the messages too", not ticked, and a red "Delete". An empty room shows "No agent is in this room" and the button
"Agents".

## 12. Failure cases

- **`room_data` is not private, or the catalog cannot be read:** configured rooms open as in v0.2, and "New room" is
  dim with one line that names the folder and the repair.
- **A registration goes away while the agent is in rooms:** it shows as `not_linked`, is neither woken nor let in, and
  keeps its place. **An agent with no room, or taken out while it writes:** `403 member_not_active`.
- **The turn ends between the look and the paste:** a screen that changed takes nothing; the next look is an idle wake.

## 13. Build cards

Four cards. Cards 1 and 3 are built at the same time. Card 2 comes after card 1, because both change `server.py` and
`service.py`; card 4 comes after card 2. A `deep` card states its safety reasoning, adds tests that fail without the
change, and gets a review by two different models. All tests use invented data and local sockets. **The fakes:**
card 1 makes `tests/rooms_fakes.py` with `FakeAgents` (`linked`, `state`) and uses it until card 2 brings
`room/agents.py`; card 2 uses the real catalog for `rooms_of`; card 3 uses a fake of the routes.

**The names.** Card 1 makes `catalog.rooms()`, `.room(id)`, `.rooms_of(agent_id)`, `.create`, `.rename`,
`.set_agent` and `.delete` (each change with the limits and the revision) and the routes of sections 7 and 8. Card 2
makes `agents.linked()` and `agents.state(session)`: the links, and the word and line of section 2.

1. **deep: Rooms in the server's data.**
   Files: `parlor_room/room/catalog.py` (new), `parlor_room/room/rooms_api.py` (new), `parlor_room/room/store.py`,
   `parlor_room/room/service.py`, `parlor_room/room/settings_api.py`, `parlor_room/room/api.py`,
   `parlor_room/sessions_api.py`, `parlor_room/server.py`, `parlor_room/routes.py`, `parlor_room/site_config.py`,
   `tests/rooms_fakes.py`, `tests/test_room_catalog.py`, `tests/test_rooms_api.py`, `tests/test_room_service.py`.
   Sections 4, 7, 8, 9 and 10: the catalog, `tx.room` from it, the start with no configured room, rooms that start
   and end while the server runs, the routes, the notices, the import of the configured room. Tests: each limit and
   refusal; a stale revision; signed out; a foreign Origin; a first room on a site with none; a room made, used and
   deleted with no restart; a stop in the middle; `open_asks`; a room of one with no `@`; `needs_mention`;
   `remove_messages`; a v0.2 configuration opens.

2. **deep: One link and one socket for an agent** (sections 2, 3, 5 and 6, points 1 and 2). After: 1.
   Files: `parlor_room/room/agents.py` (new), `parlor_room/registry.py`, `parlor_room/server.py` (the flags of
   `link`), `parlor_room/room/service.py` (the one listener), `parlor_room/room/members.py`, `parlor_room/room/cli.py`,
   `parlor_room/room/wake.py`, `parlor_room/room/wake_owner.py`, `tests/test_agent_link.py`,
   `tests/test_room_members_site.py`, `tests/test_room_cli_rooms.py`, `tests/test_room_wake_rooms.py`.
   Tests: two agents of one account with one member file, each as itself, from real processes; a caller outside a
   session, and one under two registrations, refused; `member` with `idle` from the endpoint, and refused with every
   other verb; no word about a room the agent is not in; the oldest ask first and `waiting`; two rooms, one agent,
   one wake; a second link; `--no-wake`.

3. **build: The page** (section 11, over a fake of the routes).
   Files: `parlor_room/web/rooms/` (new: `index.js`, `new-room.js`, `room-menu.js`, `rooms.css`),
   `parlor_room/web/modules.js`, `parlor_room/web/index.html`, `tests/test_rooms_page.js`.
   Tests: a gray and a warning row; a refusal keeps the text; the sentence after an add; rename; the question before
   a deletion and its box; `409 stale`; a room that another device made; an empty room; 360 px wide; keyboard only.

4. **deep: The operator's message reaches an agent at work, and a screen that is not recognized** (section 6).
   After: 2, and the result of try T3 written into the pull request.
   Files: `parlor_room/terminal_readiness.py`, `parlor_room/room/wake_paste.py`, `parlor_room/room/wake_owner.py`,
   `parlor_room/codex_read_bridge.py`, `parlor_room/room/wake.py`, `parlor_room/room/agents.py`,
   `tests/test_readiness.py`, `tests/test_room_wake_paste.py`, `tests/test_room_wake_owner.py`,
   `tests/test_codex_read_bridge.py`, `tests/test_room_wake.py`.
   Tests, with screens captured from scratch sessions: a busy screen with an empty prompt takes the line once; a
   dialog, a draft, a menu with no known word, "compacting" and a moved composer take nothing and no Enter; cause
   `auto`, a handoff and the repeat never type into a turn; `turn/steer` with the turn's ID, and its fallback; a
   titled divider is a rule line and plain text is not; the line after three `unknown`.

**The whole,** in the pull request of card 2: `tests/test_rooms_live.py` runs the real server and member command (a
first room on an empty site, two rooms with one agent in both, one wake, two answers in the right rooms, the agent
taken out, a room deleted, a start again), and the pages of `docs/` change. **Beside tasks 1 to 28:** nothing here
waits for them. They meet these cards in `server.py` (2), `routes.py` (4), `members.py` (6), `store.py` (7, 25),
`cli.py` (25) and `sessions_api.py` (13); whichever merges second takes the other's lines.

## 14. Addition: the @ names

An agent gets its @ name (its **handle**) when it is linked, and the owner of the site can change it later in the room,
with no restart. A handle is only a word for people and agents. Everything is kept by the agent's ID: stored mentions,
open asks, wakes, read marks, the token. So a change touches none of them.

**At the link.** `link --room --handle NAME` asks for a handle; the rules of a configured one hold: 2 to 24 of `a-z`, `0-9` and `-`, not
`everyone`, `all`, `operator`, `you`, `room` or `notice`, and not the handle of another agent. The command checks the form, the server the rest.
Without the flag the command suggests one from the **screen name** of the agent -- the name that a person gave it, else its label -- and from its ID only
when that name gives none. One rule makes the default: small letters, accents taken off, and every character that is not `a-z` or `0-9` removed, so
"Juniper Vale" gives `junipervale` and "Dr. Moss-Hill 2" gives `drmosshill2`. The name is cut at the end at 20, and a word that the site keeps for
itself gives none. A handle that a person typed or gave with `--handle` is taken as it is, with its "-" too. A screen name can come from the agent, so
**a suggestion counts only after a yes of the person at the terminal**: `Use @junipervale? [y/N, or another name]`. In a script there is nobody to
ask: the agent is then linked with no handle, and its row on the page is gray: "It has no @ name yet. Its owner runs link once with --handle."
The server keeps the accepted handle in the catalog (table `agent_handles`: `agent_id`, `handle`), so a later link needs no flag and asks nothing.
When another agent of the site already has that @ name, the first free number from 2 stands directly behind it, and no "-" (`junipervale2`).
This changes section 2: the registration may come without a handle.

**In a room.** The dialog with the name, the color and the face of an agent gets a third field, "@ name". It counts in this
room, as the chat name does. Rules: 2 to 20 of `a-z`, `0-9` and `-`, with a letter or digit at both ends; not `everyone`, `all`, `you`,
`operator`, `room` or `notice`; not the handle or the chat name of another agent of the room, also of one that was taken out.
Capital letters are made small. An old handle of another agent is refused while it is reserved. Handles of up to 24 characters from a configuration stay valid.
When the owner types a chat name, the page offers the whole name in the form of the default, with one tap ("Use @junipervale" for "Juniper Vale"):
the page and the server have that one rule, and a name that gives no @ name has no offer. It never changes the handle by itself. The rule lives in
`default_handle` of `site_config.py` and in `handleFrom` of `web/room-feed/rename.js`, and the two give the same word for the same name: a space, an
accent, a "-", an emoji only, a name longer than 20, a reserved word and a single letter.

**An old handle stays reserved for its agent in this room for 30 days.** People go on to write it out of habit, and it must not reach another
agent. The dialog of that agent says so in one line, "@helper still goes to Fern until January 21.", with the button "Free it now". After the
30 days, or when it was freed, another agent of the room may take it. Until one does, it still works for Fern.

**Kept in the room's database:** `room_handles` (`handle`, `member_id`, `since`, `current`, `reserved_until`). The first change writes the old handle
too. The configured or linked handle counts while no row is `current`.

| Question | Answer |
|---|---|
| `@old` in a new message | Goes to the agent that held it last. Nobody else can take it for 30 days, unless the owner frees it; after that, until another agent takes it |
| An old message | Its mention is stored by ID. It shows as it was written, and stays marked: the page gets `handles` of each member, every one that it ever had, the present one first |
| The "@" list | The present handles only |
| An open ask, a wake on its way | Not touched |
| What the agent sees | Its next `read` says `You are @new.` Other agents see the new handle in `from`, for old messages too |
| An agent comes into a room where its handle is taken | Taken or reserved: it gets the first free number from 2 directly behind it, and no "-" (`junipervale2`), and the answer of `add` says it |
| A pitch, a draft or a habit with `@old` | Works, by the first row |
| Two changes at once | One transaction each; the second gets `409 handle_taken` |

A member keeps its last eight old handles, and every reserved one. **The route** is `POST /api/room/profile` with an optional key `handle`: missing
changes nothing, so an older page does no harm; null gives the default back. A second optional key `free` names one old handle
of this member to free. The answers are `422 invalid_handle`, `409 handle_taken` and `409 handle_reserved` with the agent's name and the
day. The snapshot gives each member `reserved`: its old handles with their last day. No agent and no verb of the member socket can change a handle.

**Build cards:** one for the server's half (after card 2) and one for the page's half (at any time; without
`handles` in the snapshot it shows no field).
