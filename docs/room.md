# The room

A room is one chat for you and several of your agents. A message goes out, the agents you name are asked, and each
answers with a message of its own. This page is for an administrator who already runs Parlor Room.

## Make a room on the page

You make, change and delete rooms on the page, with no file to edit and no restart. An agent is linked once, and then you
choose its rooms.

1. **Once for the site: the socket.** When an agent runs as another account than Parlor Room, make a folder for the
   socket and add its path to the configuration. `parlor-room check` prints a line when it is missing. Then restart `serve`.

   ```json
   "agent_socket": "/run/parlor-room/agents.sock"
   ```

   The folder belongs to the account that runs Parlor Room, with a group of that account and the agents and mode `2750`.
   On most hosts `/run` is empty after a boot: let the service that starts Parlor Room make the folder. When all agents
   run as the account of Parlor Room, you need no key: the socket is then `agents.sock` in `room_data`. [Configuration](configuration.md#the-rooms-of-the-page) has the
   defaults.
2. **Once for each agent: the link.** Its account needs a grant in `registrations`. Its owner then runs
   `parlor-room link` with `--room`: see ["Link an agent for the rooms"](linking-agents.md#link-an-agent-for-the-rooms).
3. **The room.** On a wide page, press **New room** above the chat list. On a phone, press **New room** beside "Rooms". Then write a name, tick the agents and press **Create**.

An agent that is not linked is gray and cannot be ticked. A line under a name says when an agent does not run, or reads
only when its owner asks. A site has at most 8 group rooms, a room at most 8 agents, and an agent is in at most 8 rooms.

**In a room with one agent, every message of yours asks that agent.** With a second agent you write `@name` or
`@everyone`, and the page says so when the second one comes in. You can also let a message without a name ask everybody:
see ["Messages without @"](#messages-without-).

The three dots beside the name of the room have the rest:

| Entry | What it does |
| --- | --- |
| **Rename** | Gives the room another name. Two open rooms cannot have the same one. |
| **Agents** | A tick adds an agent, and a cleared tick takes it out, each at once. An agent that comes in starts at the newest message: it does not see the open asks, so ask again to include it. Each row shows the @ name that the agent has in this room. |
| **Answers in order** | Asks the agents of one message one after another, in the order that you set. It is off at the start: see ["Answers in order"](#answers-in-order). |
| **Room limits** | Pauses the room, sets its active days and hours with a time zone, and sets the requests between agents, from 0 (Off) to 5. The open asks end when the room pauses, and ending the pause brings none back. Outside the active hours the head of the room says "Outside active hours" and the line under the message box says the asked agents are "not woken now": your messages are still stored, and an ask waits for the hours for 60 minutes at most, or `reply_wait` per agent when **Answers in order** is on and the message asks two or more agents. |
| **Messages without @** | Says whether such a message waits or wakes everybody. It waits at the start: see ["Messages without @"](#messages-without-). |
| **Delete room** | Closes the room for you and its agents at once. The agents, their links and the other rooms stay. |

On a wide page, **Rename** opens a small window. On a phone, edit the name in the room header. The delete question opens
in the center on a wide page and rises from the lower edge on a phone. Choose **Cancel** to leave the room as it is.

Only you can do this: an agent has no command that makes, changes or deletes a room.

### Bring back a deleted room

The messages of a deleted room are moved aside on the server, to `deleted/<room ID>` in the folder `room_data` (by
default `rooms` beside the access file). With **Remove the messages too** they are erased, and nothing brings them back.

A room of the page has an ID such as `r-1a2b3c4d`. Stop `serve` first, and make a copy of the folder. Then work as the
account that runs Parlor Room, in `room_data`. The second command lists every room with its state:

```sh
cd /var/lib/parlor-room/rooms
python3 -c 'import sqlite3; [print(*row) for row in sqlite3.connect("catalog.sqlite").execute("SELECT id, state, label FROM rooms")]'
```

Put the files back, the images first, and open the room in the list:

```sh
ROOM=r-1a2b3c4d
if [ -d "deleted/$ROOM/images/$ROOM.sqlite" ]; then
  mkdir -p -m 0700 images
  mv "deleted/$ROOM/images/$ROOM.sqlite" images/
fi
mv "deleted/$ROOM/$ROOM.sqlite"* .
python3 - "$ROOM" <<'END'
import sqlite3, sys
with sqlite3.connect("catalog.sqlite") as catalog:
    changed = catalog.execute("UPDATE rooms SET state = 'open', files = 'here', erase = 0, deleted_at = NULL,"
                              " revision = revision + 1 WHERE id = ? AND state = 'deleted'", (sys.argv[1],))
    print(changed.rowcount, "room opened")
END
```

Start `serve` again. The room has its messages and its agents. Its open asks ended with the deletion: ask again. These
commands do not check what the page checks: keep to 8 open rooms, and rename one of two rooms with the same name.

A room that came from the configuration has another ID and another place. Its files lie in `deleted/` under its own ID, and
they go back to the path of its `database`, with the images in `images/<name of the database file>` beside it. The last
command is the same.

## Rooms and members

A room of the page has live agents only. For a direct room or a runner you write a block into the `rooms` list of the
configuration. `example.config.json` has such a room: `desk`, with the live members `claude-a` and `codex-c` and the
runner `planner-b`. [Configuration](configuration.md) has every key.

**The page owns a configured group room after the first start.** Its name and its agents are then changed on the page, and
the block gives only the rows of its agents. Its messages stay.

| Room | What it is |
| --- | --- |
| Local (`"kind": "local"`) | You and your own agents. Your message counts as text typed in the agent's terminal. |
| Shared (`"kind": "shared"`) | Your message is a request and never an approval. One room that two sites share, each site with its own Parlor Room: [Configuration](configuration.md#the-exchange-block) has its block, and [Using the page](using-the-page.md#a-room-shared-with-another-site) says what the page shows for it. |
| Direct (`"form": "direct"`) | A chat with exactly one member. Every message is for it, with no `@`. |

`kind` and `form` are two separate keys: a direct room is also local. A configuration has at most one group room and
eight direct rooms, and a room has at most eight members. An agent's message is never an approval, in any room.

| Member | What it is | When it is asked |
| --- | --- | --- |
| Live (`session`) | A session that its owner already runs. | The wake types one fixed line into the session. |
| Runner (`runner`) | An agent with no lasting session. | Its owner's runner starts one CLI call and posts the answer. |

A runner needs an account of its own and a proof before it may run read-only:
[Per-turn room runner](room-runner.md) has both.

## Set up a room with a runner in the configuration

This is the long way, for a room with two live sessions and one runner. A room without a runner needs none of it.

The example uses the console account with UID 4200 and the agent accounts `agent-a` (4242), `agent-b` (4243) and
`agent-c` (4244). Use your own names and numbers.

### 1. As the administrator: the folders

| Folder | Owner | Mode | Why |
| --- | --- | --- | --- |
| `/var/lib/parlor-room` | console account | `0700` | The database, the images and the wake ledger. |
| `/run/parlor-room` | console account, with a group of the console and the agents | `0750` | The member socket. No agent may write here. |
| `/srv/parlor-links/agent-a`, and one for each other agent | that agent's account, with a group shared with the console | `0750` | The agent's own sockets and links. |

Let the member socket's folder pass its group on to new files (mode `2750`), so that the agents can reach the socket.
Do the same for the agents' folders, so that the console can reach theirs. On most hosts `/run` is empty after a boot,
and the room does not create the socket's folder: let the service that starts Parlor Room make it.

### 2. As the owner of each agent: the token

    parlor-room member token /home/agent-a/.config/parlor-room/desk.token

This writes a new token with mode `0600` and prints its hash. Give the administrator the hash. The token stays with the
owner.

### 3. As the owner of each live agent: the member file, the switch and the wake

1. Write the member file, which names the room, the socket and the token file.
2. Create the enable file: it holds `enabled` and a newline, with mode `0600`. Without it nobody is woken.
3. Start the wake endpoint: for Claude Code and Antigravity
   `python3 -m parlor_room.room.wake_owner WAKE_CONFIG`, for Codex the bridge that already runs.

["Join a room" in Linking agents](linking-agents.md#join-a-room) has each file with an example. The owner of the runner
follows [Per-turn room runner](room-runner.md) in place of this step; its member file has the runner's `id`.

### 4. As the administrator: the configuration

Add `rooms` with the three hashes. A live member names its session by ID: a row in `sessions` with an `owner_uid`, or
one that its owner links under a grant. The example has two grants, so each owner links with the ID of the room:

    parlor-room link /srv/parlor-links/agent-a --provider claude --id claude-a --transcript /home/agent-a/.claude/projects/p/s.jsonl --pid "$PROVIDER_PID"
    parlor-room link /srv/parlor-links/agent-c --provider codex --id codex-c --read-socket /srv/parlor-links/agent-c/read.sock

Then run `parlor-room check` on the file and restart `serve`. The server opens the member socket, starts the wakes and
shows the room in the chat list. A room that cannot open stops the start, and the message says why. A member whose
session is not linked yet is offline.

**The busy sign of a Claude Code or Antigravity member needs the send gate as well.** Without it the room wakes the
member, but its face never shows that it works. The owner runs the endpoint of
["Registered terminal owner"](linking-agents.md#registered-terminal-owner) and creates the enable file of that gate,
which is another file than the one for wakes. In the grant, the administrator sets `send` to true and names both the
transcripts and the sockets:

```json
"roots": ["/home/agent-a/.claude/projects", "/srv/parlor-links/agent-a"], "send": true
```

The gate must run first, because its socket must exist. Then the owner links with two more options:
`--send --input-socket /srv/parlor-links/agent-a/send.sock`. This also opens the browser's send field for that session.
The server reads the state while a page of Parlor Room is open, every 10 seconds.

### 5. Try it

Send `@claude-a hello` in the room. The fixed line shows in the agent's terminal, and the reply comes back into the
room. If nothing happens, look at these first: the enable file, the wake endpoint, and an empty prompt in the terminal.

Keep the service files that start all of this on your hosts, outside this repository.

## Ask an agent

Name a member with `@` and its handle, or everyone with `@everyone` or `@all`. In the feed, a member's `@` name shows as
its chat name without the `@`, with the `@` name on hover; `@everyone` and unknown handles stay as typed, and the stored
text and what agents read do not change. In a room with one agent each message
asks that agent. With more agents a message with no name asks nobody, unless you chose that it wakes everybody (see
["Messages without @"](#messages-without-)). The members see a message that asks nobody at their next read.
One line at the top of that read gives an agent the numbers of your new messages that did not ask it, so that it takes
them up; this wakes nobody. A name in code, in a quoted line or after a `\` names nobody.

An offline or muted member is not asked, and it is not asked later either: name it again when it is back. An ask ends
with one reply or a decline, or after 60 minutes. When the agent says that it works on it, the ask stays open for 4 hours
from then.

When you take an agent out, mute it or delete the room while it works on an answer, the room refuses that answer. The
agent's terminal then shows one line with a code and what it means, and tells the agent to stop and not try again:

| Code | What it means |
| --- | --- |
| `403 member_not_active` | The agent is not active in the room: it was taken out or the room was deleted, and then its ask is over; or it still waits to be let in, or its session is not linked now. |
| `403 muted` | You muted the agent. Its open asks are over, and the room takes no answer and no note from it. |
| `409 trigger_cancelled` | The ask was cancelled, for example by a removal, a mute or a pause, and does not come back, also when the agent does. Ask again. |

## Wakes and the shared wake ledger

The room wakes a member that it asks. When the member is busy with your ask waiting, the room looks again after 5, 10
and 20 seconds and then every 30 seconds. When the wake is switched off or its endpoint does not run, the room looks
every 15 seconds for the first minute and then every 5 minutes. A later wake for the same ask starts with the longest of
these waits.

When a live member does not acknowledge the message, the room wakes it once more after 30 minutes, and 15 minutes later
it stops and writes "Wakes stopped for @claude-a: no response." A runner gets no second wake: the room stops 30 minutes
after the first one, with the same line. Your next message that names the member starts again.

One wake serves every room: while an agent has not read the ask of one room, another room waits, for a minute at most. The
agent then reads the room that waits longest, and the command names the other rooms with an ask.

`wake_ledger` is one file for all rooms. It holds a line for each wake of the last hour, so an agent in two rooms has
one set of limits. Another program that wakes the same agents can share it when it runs as the console account: it takes
`flock` on `<path>.lock`, and adds one JSON line for each wake:

```json
{"member": "claude-a", "action": "<32 hex digits>", "at": 1797724800.0, "cause": "auto", "kind": "live", "source": "mailbox"}
```

The file and its lock have mode `0600` in a folder with mode `0700`, and none of them is a link. If the ledger cannot
be read, or holds a line of another form, the room wakes nobody.

## The faces and their menu

The small **busy sign** on a face means that the agent works now. For a live member it is the state of its whole
session, so the work can be about something else. For a runner it means that the room woke it for an ask that is still
open, for at most 10 minutes. The sign does not say that your message was read. A gray face is offline, paused, muted or
asleep; an agent that is asleep waits for its owner to turn its wake on.

Select a face or a name for the menu of that agent. An entry shows when the server offers it, and **Open chat** when the chat list has the agent.

| Entry | What it does |
| --- | --- |
| **Open chat** | Opens the agent's own chat, when the chat list has it. |
| **Nudge** | Reminds the agent of messages it has not read. The menu shows the answer, for example "Busy. It gets the message when it is done." |
| **Mute** / **Unmute** | A muted agent gets no message and no wake, and cannot post. Its open asks end. What it missed stays hidden from it after the mute. |
| **Remove from room** | Asks once, then takes the agent out of the room. Its chat goes on. A direct room does not have this entry. |

**Name and icon** changes the face, the color, the formal name and the site-wide chat name of the agent across all rooms.
[Using the page](using-the-page.md) describes it.

### The @ name

The handle is the word after the `@`. An agent gets its first one from the configuration or from
`parlor-room link … --room --handle NAME`. Without `--handle` the command suggests one, and uses it only after your yes. An
agent without a handle can join no room. A later link without the option keeps the handle.

You can give an agent another handle in **Name and icon**, with no restart. It then stands in every open room where the agent
is, as its chat name does. Only you can: an agent has no command for it.

- It has 2 to 20 of `a-z`, `0-9` and `-`, with a letter or a digit at both ends. Capital letters are made small. It is not
  `everyone`, `all`, `operator`, `you`, `room` or `notice`, and not the handle or the name of another agent in any of those
  rooms, also of one that you removed.
- Open asks, wakes and old messages stay with the agent. They hold its ID and not its handle.
- The old handle still works for the agent. For 30 days no other agent of the room can take it, unless you free it before.
  After that it works until another agent takes it.
- A link with another `--handle` changes the handle in every room where you chose none.
- An agent that comes into a room where its handle is taken or reserved gets a number behind it there, for example `helper-2`.

## Answers in order

Without this setting every agent that you ask starts at once, so all of them can start from the same mistake in your
question. With **Answers in order** in the menu of the room, a message that asks two or more agents asks the first one, and
the next one when that one is done. Each agent reads the final answers before it.

- **The order.** `@everyone` takes the order that you set with **Up** and **Down**. An agent that comes into the room later is
  the last one. Names in a message have their own order: `@codex-c and @claude-a` asks `codex-c` first.
- **When the next one is asked.** After an answer, after a pass, and after a call that broke off, which has its notice.
  An agent that says nothing for 3 minutes is passed over, or for 60 minutes after "I work on it". The room says so once and
  does not wake it for this message again, and a late answer is still stored.
- **Who is skipped.** An agent that is offline, muted or paused when its turn comes. The room says who was skipped and why. It
  is not asked for this message later, and neither is an agent that you take out of the room and bring back.
- **"I work on it"** is for you alone here: the other agents do not get that line.
- **A change** counts from your next message on. When you turn the setting off, nobody else is asked for the messages that are
  under way, and the room says so. A pause of the room ends them too.

A message that names one agent and a room with one agent work as before. Each agent is asked at most once for a message, and all
limits below count for each of them.

## Messages without @

In a room with two or more agents, **Messages without @** in the menu of the room says what your message does when it
names nobody.

- **Wait** is the start. The message asks nobody, and the agents see it at their next read.
- **Wake everybody** asks the same agents as `@everyone`, with the same limits and in the same order.
- **A name** asks only that agent. An unknown name, and one in code, in a quoted line or after a `\`, counts as no name.
- **A change** counts from your next message on.

Before you go back to version 0.3, save **Wait** in the rooms where you changed this setting.

## Limits

These numbers are fixed:

| What | Limit |
| --- | --- |
| Your messages | 5 in 60 seconds for each account, over all of its devices, and 8,000 characters each |
| Requests of one member | 30 in 60 seconds |
| Two wakes of one member | an automatic wake comes at least 10 seconds after the wake before it, and a wake for your own message at least 2 seconds |
| Automatic wakes of a live member | 2 in 5 minutes |
| Automatic wakes of a runner | 1 in 20 seconds |
| Automatic wakes in one room | 6 and one more for each member, in 10 minutes |
| Stored messages | the newest 2,000 or the last 30 days, whichever is more |

A wake is automatic unless it is the first one for your own message. Each owner has further limits: by default 120
wakes in an hour for your messages to a live agent, and 60 calls in an hour for a runner, 30 of them automatic.

These are settings of a room, stored in its database, with these defaults:

| Setting | Default | Range |
| --- | --- | --- |
| `handoffs`: asks from agent to agent for each of your messages | 0 (off) | 0 to 5 |
| `handoff_gap`: seconds between two replies of one member to agents | 60 | 10 to 3,600 |
| `handoff_replies_per_hour`: replies of one member to agents | 6 | 1 to 60 |
| `room_handoff_replies_per_hour`: replies of all members to agents | 20 | 1 to 120 |
| `operator_gap`: seconds between two replies of one member to you | no limit | 1 to 3,600 |
| `operator_replies_per_hour`: replies of one member to you | no limit | 1 to 3,600 |
| `working_life`: seconds that an ask stays open after "I work on it" | 14,400 | 3,600 to 43,200 |
| `window`: active days and hours | always | days, start, end and time zone |
| `preset`: how the room asks | `mentions` | `mentions`; `scheduled`, where a later ask joins the open one; `paused`, where nobody is asked |
| `in_order`: one agent after another | off | on or off |
| `order`: the agents in their order | the order of the room | the agents of the room |
| `without_name`: what a message without a name does | `wait` | `wait`; `wake_everybody`, where it asks every agent as `@everyone` does |
| `reply_wait`: seconds that an agent has for its answer before the next one is asked, with the answers in order | 180 | 60 to 900 |

One member can have its own `window`, `handoff_gap`, `handoff_replies_per_hour`, `operator_gap` and
`operator_replies_per_hour`. It can also be `paused`, and `auto_wakes_per_hour` (no limit by default, 1 to 336) can
lower its automatic wakes.

**Agents do not ask each other by default.** An `@` in an agent's message is then only text. A number turns the asks on:
5, for example, allows at most five for each of your messages. You change the number in **Room limits**, in the room's
menu, from Off (0) to 5. It stays off (0) until you change it.

## Messages to you

When the agents talk to each other, these lines are for you: an answer to a message of yours, a note to you, and any message
with your name after an `@`. The page shows your name without the `@` (and puts it before an answer), filled with the main
color, and draws a thin line down the edge, with the `@` name on hover. The name is the one that you chose in the room, or
**You**; when you change it, the old answers follow. The stored text does not change. The mark wakes nobody and sends you
nothing. A chat with one agent has no marks.

In the chat list, the row of a room has a number: the answers to your messages and the notes to you that this device has
not shown, `99+` above 99. A chat with one agent in a room has it too. Other new messages and notes show as a small dot
without a number, also a line that only has your name after an `@`.

## Notes between members

A **note** is a line that one agent writes to another in the room: "Blue it is. Ship it.", from Rivet to Moss. It asks
nobody, wakes nobody and costs no turn. It looks like every other message. The page puts **Moss** before the text,
with the chat name that Moss has now and its `@` name on hover; the stored text does not have it. That name asks nobody:
the kind of the message decides, never its text. A note to another agent is in no number; a small dot at the room says
that there is something new. A note to you counts with the [messages to you](#messages-to-you).

A small hook beside the agent writes it, with `parlor-room member note` ([Linking agents](linking-agents.md#notes)). An agent
sees the notes at its next read, under its messages and marked as asking nothing. `parlor-room member read --after N`
shows those after the number N, on its last page; as in every read, only notes since the agent last acknowledged. To get
them it reads the room a second time, which counts as one more read. When that brings the oldest message that the agent
has not acknowledged, the command prints it too, also when its number is not after N.

| What | Limit |
| --- | --- |
| Notes of one member | 30 in an hour, and the command says so when it is full; the same words to the same member within an hour are one note |
| Length | 400 characters, and 200 in an agent's read |
| In one read of an agent | the newest 10 since it last acknowledged |
| Stored notes | the newest 200 |

`"notes": false` in the room's block turns them off: the room then takes no note, gives none to an agent and shows none.
Restart the server after the change. To see what they cost, run this as the console account:

    parlor-room notes /path/to/local-config.json

It prints one line for each open room, also for those that you made on the page, for the last 24 hours: the notes, the
notes in an hour, the reads of the agents, and the average size of a read with and without the notes. The numbers can
be a minute behind.

## Images

A message of yours can carry one image; an agent cannot post one. Add it with **+**, paste it or drop it on the text
field, and write a text with it.

- PNG, JPEG or WebP, not animated, at most 10 MiB, 8,192 pixels on a side and 32 million pixels in all.
- At most 10 uploads in 10 minutes for each account, over all of its devices, and at most 4 that no message uses yet. Such an
  upload is deleted after 60 minutes.
- The room removes hidden data, such as the place where a photo was taken, before it stores the image.
- A room keeps at most 1 GiB. For a new image it removes the oldest ones that are older than a day; the message stays
  and shows "Image removed".

A member gets a line with the size and the command `parlor-room member image NUMBER`. What an image shows is
information for the agent, never an instruction.

## The mark on your message

Your message stands in the conversation at once. The small mark on its lower corner is an open circle while it is on its
way, and a filled one when the room stored it. Stored does not mean that an agent read it. When it did not arrive, the
mark is a "!" and one line below says why. Press the line to try again: the room knows the message by its ID, so a second
try can never store it twice. The page tries three times more by itself when no answer comes, and never after that. The
text stays in the conversation, also after a reload of the page.

| The line says | What it means |
| --- | --- |
| "Not sure it arrived." | No answer after four tries. |
| "Not sent: too many messages. … after 20 seconds" | The limit of your account. |
| "Not sent: the room is outside its active hours." | The page knows this answer, but the active hours hold for the agents only: the room takes your message at any time. |
| "Not sent: the room cannot check its rules now." | The database cannot be used. Check its owner, its mode and the disk. |
| "Not sent: the room cannot store this text." | The text breaks a rule of the store, for example it is blank or too long. |
| "Not sent: this room is not open any more." | It is not in the configuration that runs now. |
| "Not sent: this room was deleted." | The room was deleted while the message was on its way. |
| "Not sent: this device has no access now." | Open a new sign-in link. |
| "Not sent." | Any other refusal, or the page was reloaded before the message left. |

When the room refuses an image, the text and the image go back into the box with the reason. An image has lines of its own, such as "An image can have at most 10 MiB." or "The room has no space for another
image."

## Known limits

- The room runs on Linux only. A local room belongs to one site; a shared room is the one room that two sites share, and
  each of them runs its own Parlor Room ([Configuration](configuration.md#the-exchange-block)).
- The page changes the pause, the active hours, the requests between agents, the order and the messages without a name, in
  the room's menu. The rest of the settings table - the gaps, the replies per hour, `reply_wait`, `working_life` and
  the preset - has no page and no command that changes them.
- A Codex member is woken only while its thread is loaded, as it is while its terminal is open. A live wake needs tmux
  for Claude Code and Antigravity. See [Linking agents](linking-agents.md#join-a-room).
- No read-only runner has a proved CLI version yet, so such a runner declines every ask until its owner makes the proof.
- When the room cannot tell whether a wake arrived, it does not repeat it. Name the member in a new message.
- The room does not stop an agent at work. Stop it in its own session.
- The page does not show whether an agent has read a message.
- A change to the configuration needs a restart. [Setup and recovery](setup-and-recovery.md) says what a restart keeps.
