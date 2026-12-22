# Design: a room made from the page

In v0.2 a room exists only as a block of the configuration file, and a site has one group room. To put one more agent
into a room, its owner makes a token, a member file, a wake file and an endpoint, adds a row to the configuration and
restarts the server. The owner of the site wants to do this on the page: **New room**, a name, tick the agents, done;
and later add and take out agents by hand.

This design is the first small release of the v0.3 line. It stands alone: it needs none of tasks 1 to 28 of
[card-172](card-172.md). Section 13 has its three build cards.

## 1. Summary of decisions

1. **An agent is linked once, a room is a selection.** The token and the wake switch belong to the agent's account and
   are made by one command at its install. Who sits in which room is the owner's choice on the page. The server keeps
   it in its own data: no file to edit, no restart.
2. **One member socket for the site.** Every linked agent uses it for every room.
3. **The server finds out who asks.** A request names no member. The account, the token and the walk to the session's
   own process give exactly one agent, or the request is refused. Two agents of one account can share one member file
   and can never speak with each other's name.
4. **`member read` with no room gives the room that waits longest.** Every command that `read` prints names its room.
5. **One wake serves every room.** The wake line stays the fixed line.
6. **Only the signed-in owner makes, changes and deletes rooms.** The member socket has no verb for it, and no message
   of an agent can cause it.
7. **A deleted room closes at once.** Its messages are moved aside; they are erased only when the owner ticks
   "Remove the messages too". **The room of today moves to the page at the first start,** with messages and members.

**What stays.** The wake switch of each owner (no switch, no wake), the stamp file with the wake limits, the reply
policy, mutes, images, one database file for each room, direct rooms and runners (in the configuration, as today),
and every rule of the v0.2 room design. The server opens no new listener.

## 2. The link: one step at the install

Live registration exists: an account with a grant runs `parlor-room link FOLDER --provider … --id …` when its session
starts, and the site shows the session with no restart. This release adds one flag:

`parlor-room link … --room [--handle NAME] [--no-wake]`

| What it does | Detail |
|---|---|
| Makes the account's token, once | `~/.config/parlor-room/agent.token`, mode 0600. A second agent of the account uses the same file |
| Writes the member file, once | The default path, with `socket`, `kind`, `console_uid` and `token_file`. The keys `id` and `room` become optional and are not written |
| Adds three fields to the registration | `handle`, `token_sha256`, `wake_socket`. The server reads them with the registration, so the agent can be ticked a moment later |
| Turns the wake on | It creates the wake switch, the enable file of today. The switch stays a file of the agent's owner: remove it and the wakes stop. With `--no-wake` it is not made, and the agent reads only when its owner asks |
| Prints one line | The command that starts the wake endpoint, for the owner's service manager |

`--room` needs `--id`: a room remembers an agent by its session ID, so the ID must be the same at each start. The
default handle is made from the label; one that another agent has is refused. The site's owner needs no new grant:
the tick on the page is the consent to let the session into a room. The page never makes a link.

**What the page shows for a session,** as one word and one line from the server:

| Word | When | The line under the name |
|---|---|---|
| `ready` | Linked, the session runs, the last wake was not refused | none |
| `no_wake` | The last wake answered `off` or `unavailable`, or the link has no wake socket | "Reads only when its owner asks. To wake it, its owner creates the wake switch." |
| `not_running` | Linked, and no process of the session runs | "Its session is not running." |
| `not_linked` | No link | "Not linked. Its owner runs `parlor-room link … --room` once." |

Only `not_linked` is gray and cannot be ticked: it has no token and could never read.

## 3. Who asks

Today the token narrows the account to one member, and the walk up the process tree proves the session. With one
token for an account, the order changes and the result is stricter:

1. **Account.** The agents whose session belongs to the caller's account (`SO_PEERCRED`), as today.
2. **Token.** Those of them whose `token_sha256` is the digest of the request's token. Every candidate is compared.
3. **Session.** Those of them whose registered process is the caller or an ancestor of the caller, with the checks of
   `Identity.descends`.

Exactly one agent must be left. None or two is `403 member_auth_refused`, with one audit record and no other word.
So an agent that runs the fixed wake line with the shared member file is itself and nobody else, and a command typed
in a plain shell of the account is nobody.

Two callers have no session above them. The wake endpoint sends `idle` and names its agent in a new field `member`;
the server accepts it only for an agent of that account and token. A runner keeps a token of its own, as today.
The command prints the key `you` of the answer in the header: `You are @handle.`

## 4. The store

**The catalog** is one SQLite file, `catalog.sqlite`, in the folder `room_data`: a new optional key of the
configuration, by default the folder `rooms` beside the access file, of the server's account with mode 0700. Only
`room/catalog.py` opens it.

| Table | Columns | Note |
|---|---|---|
| `rooms` | `id`, `label`, `state` (`open`, `deleted`), `database`, `revision`, `created_at`, `deleted_at` | `id` is `r-` and 8 hex digits, made by the server, never used twice. `database` is a path only for a room that came from the configuration |
| `room_agents` | `room_id`, `agent_id`, `added_at` | Everyone who was ever added. Who is out now stays in `room_removed` of the room's database, as today |

A room made on the page has its database at `room_data/<id>.sqlite`, with the schema and the file checks of today.
`store.transaction(room_id)` stays the one way in. `tx.room` is built from the catalog row and the links, in the shape
of `RoomConfig`, so no room module learns a new shape: `kind` is `local`, `form` is `group`, `waker` is `room`. Each
change raises `revision`; a route that names an old one gets `409 stale`.

**Limits.** 8 group rooms on a site (today 1), 1 to 8 agents in a room, one agent in at most 8 rooms. A room with one
ticked agent is a group room of one: `@name` and `@everyone` ask that agent, and more agents can come in later. The
request budget of an agent stays 30 a minute in each room.

## 5. The member socket

One listener serves one path: the new optional key `agent_socket`, else the `member_socket` of the configured group
room, so the member files of today keep their path. A direct room keeps its own socket and its code of today.

After section 3 has named the agent, the room is checked: the agent is in `room_agents` of an open room and is not
taken out. A room that does not exist, a deleted room and a room without this agent all answer
`403 member_not_active`, so a caller learns of no room that it is not in.

| Verb | `room` in the request | Change |
|---|---|---|
| `read` | optional | Without it the server chooses: the room with this agent's oldest open ask, else the one with its oldest unread message. The answer has `room` as today and a new key `waiting`: the other rooms with an open ask, each with `id`, `label` and a count |
| `idle` | optional | Without it the note goes to every room of the agent |
| `ack`, `post`, `working`, `decline`, `image` | needed | None. A trigger of another room is an unknown trigger |

**The command.** Each verb takes `--room ID`; without it the command sends the `room` of the member file if there is
one, as in v0.2. `read` prints every follow-up command in full (`parlor-room member post TRIGGER --room r-1a2b3c4d`)
and one line for each room of `waiting`: `An ask also waits in "Garden" (1): run "parlor-room member read" again.`

## 6. Wakes

The stamp file already limits wakes for an agent and not for a room, and `Controller.lock(member_id)` already allows
one attempt at a time for a member whatever room asks. Two additions give one wake for two rooms:

1. **A wake that is open in another room counts as `busy`.** The controller keeps, in memory, the newest wake of each
   agent with its room and time. While that wake is open (the agent has not read that room since, and 60 seconds have
   not passed), another room makes no attempt and looks again after 5, 10 and 20 seconds. No new state of
   `wake_state`. After a restart the memory is empty; the floor of 10 seconds in the stamp file still holds.
2. **An `idle` note reaches every room of the agent.** A room that still has an open ask wakes it then.

## 7. Routes

All need the sign-in cookie and the Origin check of `/api/room/send`, and write one audit record with the room ID. In
v0.2 every signed-in device is the owner. When card-172 brings roles, its task 4 gives these routes the row
`administer`.

| Route | Body | Answer |
|---|---|---|
| `GET /api/rooms` | | The open rooms (`id`, `label`, `revision`, agent IDs) and the sessions with `state` and `line` of section 2 |
| `POST /api/rooms` | `label`, `agents` (1 to 8 IDs) | `201` with the room. `409 limit` names the limit; `409 not_linked` names the agent |
| `POST /api/rooms/rename` | `room`, `revision`, `label` | The room |
| `POST /api/rooms/delete` | `room`, `revision`, optional `remove_messages` (default false) | `204` |

A label is 1 to 60 printable characters; two open rooms may not share one. The list of rooms in the page's stream
reads the catalog, so a new room appears on every device without a reload.

## 8. Add and take out

The routes of today do it: `POST /api/room/add` and `/api/room/remove`. `add` now also takes a linked agent that was
never in the room and writes its `room_agents` row.

**An agent that comes in starts at the newest message.** It neither sees nor answers an ask that is open, an
`@everyone` included: an old ask was not meant for it. The page says so in two places. The answer of `add` has
`open_asks`, the count of open asks in the room, and the dialog shows: "Sage joined. It starts at the newest message
and will not answer the 2 asks that are open. Ask again to include it." The room writes one notice into the feed:
"Sage joined. It sees the room from here on." Taking out writes "Sage left the room.", and an ask that the agent
held ends as `stopped`.

## 9. Delete

In one transaction of the catalog the room's `state` becomes `deleted`. From then on the list does not show it; its
streams end with `room_deleted`; every member verb answers `403 member_not_active`; the wake thread of the room stops
and its open asks are cancelled. Then the server moves the database file and the image folder to
`room_data/deleted/<id>/` and never erases them by itself; the docs say how to bring the room back by hand. With
`remove_messages` true in the request, the server erases that folder after the move, and the audit record says so.
The agents, their links and the other rooms stay. The catalog keeps the row, so a configured block cannot bring the
room back. A stop before the move is finished at the next start.

## 10. Upgrade of the configured room

At each start, for each group room block that the catalog does not know: each member row becomes a link with its own
token hash, and the room enters the catalog with its ID, label and `database` path; the file is not moved. After that
the page owns the room, and the block is read only for its links; `parlor-room check` says so. Old member files keep
working: they send `room`, their token is still the link's, and section 3 finds the same agent.

## 11. The screens, in words

**The list.** The heading "Rooms" has a small button "New room" at its right end: a plus and the words; on a phone
only the plus. Under it the rooms, each with its name and the faces of its agents. With no linked agent the dialog
shows the line "No agent is linked yet" and a link to the docs.

**New room.** A dialog; on a phone a sheet from below. One field "Name", empty and in focus. Under it "Agents": one
row for each session, with face, chat name and handle, and a tick box at the right. A row that is not linked is gray,
has no tick box and shows its line in small text. A row with `no_wake` or `not_running` can be ticked and shows its
line in the warning color. At the bottom "Cancel" and "Create"; "Create" is dim until there is a name and one tick. A
refusal is one sentence above the buttons, and the dialog keeps what was typed. After "Create" the page opens the room.

**The room's menu.** Three dots beside the room's name: "Rename", "Agents", "Delete room". Rename edits the name in
place; Enter saves, Escape leaves. "Agents" opens the list of New room with the members ticked. A tick adds and a
cleared tick takes out, each at once; under the row stands the sentence of section 8 until the dialog closes.
"Delete room" asks once: "Delete "Garden"? The room closes for you and its agents. Its messages are moved aside on
the server." Under it a box "Remove the messages too", not ticked, then "Cancel" and a red "Delete".
An empty room shows "No agent is in this room" and the button "Agents".

## 12. Failure cases

| Case | What happens |
|---|---|
| Two agents of one account, one member file | Each is itself (section 3). A command outside a session is refused |
| `room_data` is not private, or the catalog cannot be read | Configured rooms open as in v0.2; "New room" is dim with one line that names the folder and the repair |
| A registration goes away while the agent is in rooms | It shows as `not_linked` there and is neither woken nor let in; its place in the rooms stays |
| An agent reads with no room and is in none, or is taken out while it writes | `403 member_not_active`; the command prints "You are in no room." or "You are not in this room." |

## 13. Build cards

Three cards, built at the same time against the names of this table, each with fakes for the other two. Card 1 merges
first; cards 2 and 3 then run their tests against it. A `deep` card states its safety reasoning, adds tests that fail
without the change, and gets a review by two different models. All tests use invented data and local sockets.

| Name | Meaning | Made by |
|---|---|---|
| `catalog.rooms()`, `.room(id)`, `.rooms_of(agent_id)` | The open rooms; one room; the open rooms that an agent is in and not taken out of | 1 |
| `catalog.create`, `.rename`, `.set_agent`, `.delete` | The changes, each with the limits and the revision | 1 |
| `agents.linked()`, `agents.state(session)` | The links (registrations and configured member rows); the word and line of section 2 | 2 |
| `GET /api/rooms` and the three `POST` routes, `open_asks` in the answer of `add` | Sections 7 and 8 | 1 |

1. **deep: Rooms in the server's data.**
   Files: `parlor_room/room/catalog.py` (new), `parlor_room/room/rooms_api.py` (new), `parlor_room/room/store.py`,
   `parlor_room/room/service.py`, `parlor_room/room/settings_api.py`, `parlor_room/sessions_api.py`,
   `parlor_room/routes.py`, `parlor_room/site_config.py`, `tests/test_room_catalog.py`, `tests/test_rooms_api.py`,
   `tests/test_room_service_catalog.py`.
   Sections 4, 7, 8, 9 and 10: the catalog, `tx.room` from it, a room that starts and ends while the server runs, the
   routes, the two notices, the import of the configured room.
   Tests: each limit and refusal; a stale revision; signed out and a foreign Origin; a room made, used and deleted with
   no restart; a stop in the middle of each; `open_asks`; a room of one agent; `remove_messages`; a v0.2 configuration opens.

2. **deep: One link and one socket for an agent** (sections 2, 3, 5 and 6).
   Files: `parlor_room/room/agents.py` (new), `parlor_room/registry.py`, `parlor_room/server.py` (the flags of
   `link`), `parlor_room/room/members.py`, `parlor_room/room/cli.py`, `parlor_room/room/wake.py`,
   `parlor_room/room/wake_owner.py`, `tests/test_agent_link.py`, `tests/test_room_members_site.py`,
   `tests/test_room_cli_rooms.py`, `tests/test_room_wake_rooms.py`.
   Tests: two agents of one account with one member file, each as itself, from real processes; a caller outside a
   session, and one under two registrations, refused; `idle` with and without `member`; no word about a room the agent
   is not in; the oldest ask first and `waiting`; two rooms and one agent give one wake; a second link keeps the token; `--no-wake`.

3. **build: The page** (section 11, over a fake of the routes).
   Files: `parlor_room/web/rooms/` (new: `index.js`, `new-room.js`, `room-menu.js`, `rooms.css`),
   `parlor_room/web/modules.js`, `parlor_room/web/index.html`, `tests/test_rooms_page.js`.
   Tests: a gray and a warning row; a refusal keeps the text; the sentence after an add; rename; the question before
   a deletion and its box; `409 stale`; a room that another device made appears; an empty room; 360 px wide; keyboard only.

**Then one check of the whole,** in the pull request that merges last: `tests/test_rooms_live.py` runs the real server
and the real member command (two rooms from the page, one agent in both, an ask in each, one wake, two answers in the
right rooms, the agent taken out, a room deleted, a start again), and the pages of `docs/` change.

**Beside tasks 1 to 28.** Nothing here waits for them. They meet these cards in `server.py` (task 2), `routes.py`
(4), `members.py` (6), `store.py` (7, 25), `cli.py` (25) and `sessions_api.py` (13): whichever merges second takes
the other's lines, and task 4 adds the four routes of section 7 to its table.

## 14. Decided by the owner

Deleted messages stay aside, with the box "Remove the messages too", off. Linking turns the wake on, and the switch
stays a file of the agent's owner. Runners stay in the configuration; a room with one ticked agent works.
