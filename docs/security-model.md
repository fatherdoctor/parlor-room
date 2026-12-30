# Security model

Parlor Room reads conversations that belong to other accounts and, when their owners allow it, passes text into
them. Each section below is one boundary: what the room checks, and what stays with the owner. The sections on the
shared room start at "Shared room: what this version runs".

## The first install

Whoever holds a signed-in owner page can allow every agent of the server's account that asked to join and can
then write into its terminal, where typed text can be a command. Each person has a sign-in of their own, and with
[passkeys](sign-in.md) on, **Allow** asks for a touch ("Sign-in with passkeys" below). Keep the page on this
computer all the same, and act at once when a device is lost.

For agents in the site's account, `join` grants no powers. When run by an agent, it links only that agent.
`key`, `enroll-device`, the sign-in link at the end of `setup`, `stop --off`, and
`join --site` with `--write` or `--wake` refuse under an agent and without a terminal. A configured
`enrollment_uid` can stand in for the terminal during enrollment. The check for an agent ancestor still applies.
This stops a text that talks an agent into running those commands. A determined agent of the same account can
start its own terminal outside that process ancestry.

`link` does not make this check, because it can run at every start of a session. It writes a link that does not ask
for **Allow**. For an agent ID with a stored answer, the server keeps the ID under that answer: such a link with
another token or from another account is not allowed, and `join` makes it ask. For an ID with no stored answer, the
link works without **Allow**, within the limits of the grant ("Registration grants" below).

Before each write or wake, the helper checks the owner's `write.stopped` or `wake.stopped` file, then asks
the server's member socket for `powers` when the page decides. It checks the server's account and treats a
missing answer as a refusal. The first allowed Claude Code wake adds the narrow
`Bash(parlor-room member:*)` rule to the project's `.claude/settings.local.json`. The owner can use
`parlor-room stop NAME` to block writes and wakes even after an Allow.

**Not now** and **Remove access** hold until the person changes the answer for that agent. Repeating `join` or
restarting the agent does not undo either choice. An answer belongs to one agent ID and one token. An agent
with a new token asks again when its link comes from `join`. If a refused link stays away for 30 days, its old
answer can expire.


## Sign-in with passkeys

[Sign-in with passkeys](sign-in.md) says what a person does. A site is in `passkey` or in `link` mode, written in the
access file, and in `passkey` mode nothing falls back: when the name or `openssl` fails, nobody signs in.

**What a touch protects.** One touch is for one act: the server binds it to the route, the exact request body, the
account, this session and the account's revision. No time counts as "fresh".

| Act | A touch |
|---|---|
| **Allow** of agents; a power switch turned on | Yes |
| A new person, a role change, a mail grant, access turned on, a sign-in link, **Add a device** | Yes |
| A computer connected by its number | Yes |
| Removing a passkey, reporting one as lost, removing what it allowed, signing out another person's device | Yes |
| Reading, messages, **Stop**, answers to prompts, rooms, taking away (a switch off, access off, own sign-out, **Not me**) | No |

**How many challenges wait.** A challenge waits in memory for its answer, for at most two minutes. The server counts
two groups apart, and each has a limit of 4 for one address and 64 for the site:

| Challenges | At the limit |
|---|---|
| Of a link or a touch: making a passkey, its proof, and a touch for one act | A new one is refused with `429` until a place is free |
| Of a sign-in | The oldest one of the address, or of the site, gives way to the new one |

So pages that are not signed in take no place of a link or a touch. A page whose sign-in challenge gave way needs one
more press. The address is the one of the connection: users behind one proxy share the 4 places.

**What a stolen cookie can still do** until its session ends: everything of its role that needs no touch. It can read,
send messages, stop a turn and answer prompts. With the role of an owner it can dismiss a waiting request of a computer
(**Not me**), and it cannot approve one or try a number. It can make no passkey, no link and no new right.

**A lost device.** "This device is lost" ends the passkey, its sessions and streams, and the links and challenges that
it made, and lists what it authorized with a touch in the last 30 days: links that were used with the passkeys made by
them, and accounts that it changed. The limits: nothing older than 30 days, nothing done at the terminal, no message or
other act without a touch, and no Allow or switch of an agent. A synced passkey ends on every device that holds it.

The page lists by the passkey that touched and by the passkey of the session that asked. The history keeps at most 100
acts for each account that made them. At the limit the oldest act through which nothing is left to take back falls
out. When there is none, a new gift is refused (a link, a role, a mailbox, access turned on) and nothing of the
request is stored. Taking a right away always happens, even when it cannot be written down. No act of another account
falls out. Whoever holds a lost device can fill that person's history, so gifts of that person can be refused until
the device is reported and its list cleaned; taking away and reporting still work. It keeps 16 reports of each
account: at that limit the oldest one of the account falls out.

**The name of a device.** When a browser makes a passkey or signs in, the server reads its `User-Agent` and keeps
one word from a list of seven: Windows PC, Mac, Linux computer, Android phone, Android tablet, iPhone, iPad. The
access file holds that word and nothing else of the text: no model, no version, no browser. The text itself is not
stored and not logged. A passkey gets the word of the browser that made it, also when another one sends the proof: the
word waits in memory for that proof. The server names a device only when the text fits the length limit, uses plain characters,
and identifies a known browser and exactly one known platform. The name helps tell devices apart. Access checks
do not use it. A sign-in also names the passkey that made it by the short public ID. Only the person, and an owner
in the list of accounts, are shown these. For an older sign-in or a link sign-in, the device list gives a null
passkey ID. An access file of 0.4.0 or of the first beta of 0.5 loads as it is, and its entries have no name.
Those earlier versions cannot read a file with the new device metadata.

**Streams.** When a session loses a right (a removed passkey or device, a role, access off, `key`), its open streams
close within a moment, not at its next request.

**Where a request comes from.** A request that changes something is a `POST` with a JSON body, the cookie (`HttpOnly`,
`SameSite=Strict`, `Secure` on HTTPS, no `Domain`), an `Origin` that is exactly the site's own, and, where the browser
sends it, `Sec-Fetch-Site: same-origin`. The passkey's answer names the origin and the site's name too.

**Link mode closes none of this.** A link from the terminal signs a browser in, and whoever holds a session's cookie
does every act of its role with no touch. There is no way in when nobody can reach the terminal.

## Connecting by number

A new computer shows a number, and an owner approves it on another device
([A second device](sign-in.md#a-second-device)). This works in `passkey` mode only. An approval needs the role of an
owner, a touch and the right number, and the server compares the number only after the touch. One request takes one
number: a wrong one ends it. No number stands on the cards of two waiting requests. An approval makes a one-time link
for the chosen account, and only the computer that asked gets it.

The limits are counted in memory. A restart of the server ends every request and starts the counts at zero.

| What | Limit | At the limit |
|---|---|---|
| Requests that wait at one moment | 4 for one address, 16 for the site | A new one is refused with `429` |
| Starts in an hour, also of requests that were cancelled, dismissed or ran out | 10 for one address, 30 for the site | A new one is refused with `429` until the oldest is an hour old |
| Wrong numbers in an hour | 3 for the account that touches | Approvals by that account are refused with `429` until the oldest is an hour old |
| Approvals in an hour | 6 for the account that touches | The same |
| The time that a request waits | 180 seconds | The request ends |
| The time that an approved request waits for its computer | 60 seconds | The request ends, and the computer starts again |
| The time that the server keeps a "no" for the computer | 30 seconds | The request is forgotten |

The address is the one of the connection, so users behind one proxy share its limits. No limit of the number way closes
the one-time link, the sign-in or `parlor-room key`.

**The device word on the card** is what the other browser says about itself. It is a hint, and no proof. The number on
the screen in front of the person is what counts.

**What the server holds.** Between the approval and the next poll of the computer, the server holds one link value for
that request in memory, for at most 60 seconds. It is in no file. Of the poll word, the private word of the computer's
request, the server keeps only a digest.

**After a wrong approval.** The other computer can make a passkey on the chosen account and then has the role of that
account, with touches. The new passkey is in **Settings** > **Devices** at once, with its device word and day.
Removing it ends its sessions and streams. Reporting it as lost lists what it made in the last 30 days, and a report for the
device that approved lists the new passkey too. These lists hold no **Allow** and no switch of an agent, so look at the
agents by hand. What was read or sent stays read and sent. An owner who cannot sign in any more runs `parlor-room key`
at the terminal; another person asks an owner for a new link.

## Every route and its role

There are three roles. A **viewer** reads, an **operator** also writes, and an **owner** also administers; each role can
do everything of the one before it. The role below is the lowest one that reaches the route. The server refuses a
lower role before it reads the body. `PERMISSIONS` in `parlor_room/routes.py` holds this policy, and the server does not start
with a route that has no row there.

"A touch" says when the route asks for a passkey in `passkey` mode. In `link` mode no route asks for one.

**Without a session.** These seven are the way in. They check the Host and the Origin, and limit the tries.

| Route | Role | A touch | What it does |
|---|---|---|---|
| `POST /api/enroll` | none | No | Signs a browser in with a one-time link |
| `POST /api/passkey/options` | none | No | Gives the browser what it needs to make a passkey from a link, or to sign in with one |
| `POST /api/passkey/register` | none | No | Checks a new passkey that a link allows and asks for its proof; does not store the passkey yet |
| `POST /api/passkey/sign-in` | none | No | Checks a passkey and signs the browser in; with a link, it first stores the new passkey |
| `POST /api/connect/start` | none | No | Starts a three-minute request in passkey mode, up to four waiting and ten starts per hour per address, sixteen waiting and thirty starts per hour per site |
| `POST /api/connect/poll` | none | No | Checks the computer's request and returns an approved link once within sixty seconds. Sign-in limits apply |
| `POST /api/connect/cancel` | none | No | Ends the computer's own request with its private word. Sign-in limits apply |

**The person and their devices.**

| Route | Role | A touch | What it does |
|---|---|---|---|
| `GET /api/me` | viewer | No | Shows the caller's own account, role, mail grants, devices and passkeys |
| `POST /api/logout` | viewer | No | Ends the caller's own session |
| `POST /api/devices/revoke` | viewer | For another person's device | Signs out one of the caller's own devices; an owner can sign out any device |
| `POST /api/devices/link` | viewer | Yes | Makes a one-time link that adds a passkey to the caller's own account; `passkey` mode only |
| `POST /api/passkeys/label` | viewer | No | Renames one of the caller's own passkeys |
| `POST /api/passkeys/remove` | viewer | Yes | Removes one of the caller's own passkeys; an owner can remove any person's. The last one of an account stays |
| `POST /api/passkeys/lost` | viewer | Yes | Reports one of the caller's own passkeys as lost, removes it and lists what it authorized |
| `POST /api/passkeys/lost/clean` | viewer | Yes | Takes back chosen entries of the list of the caller's own report |

**Reading.**

| Route | Role | A touch | What it does |
|---|---|---|---|
| `GET /api/sessions` | viewer | No | Lists the sessions and the open rooms, with the site's display settings and the trophies of each agent; every viewer gets the reason of a trophy and the label of the account that gave it; only an owner gets the names of hidden rows |
| `GET /api/events` | viewer | No | Streams one session; a viewer gets no open approvals and no controls |
| `GET /api/history` | viewer | No | Gives an earlier page of one session |
| `GET /api/search` | viewer | No | Searches the chats of the list ("Search" below) |
| `GET /api/picture` | viewer | No | Gives one picture of a one-to-one chat |
| `GET /api/room/events` | viewer | No | Streams one room; a viewer gets no wake details |
| `GET /api/room/history` | viewer | No | Gives an earlier page of one room |
| `GET /api/room/summary` | viewer | No | Gives the counts and the state of one room for its row in the list |
| `GET /api/room/image` | viewer | No | Gives one image of a room |
| `GET /api/mail` | viewer | No | Lists the mailboxes granted to the caller, with their counts; an owner needs a grant too |
| `GET /api/mail/list` | viewer | No | Lists the mail of one granted mailbox; any other mailbox is `404` |
| `GET /api/mail/item` | viewer | No | Gives one mail of a granted mailbox and leaves a `mail_open` audit record |
| `GET /api/usage` | operator | No | Shows how much of its limits each agent family has used, from the site's usage file |

**Writing.**

| Route | Role | A touch | What it does |
|---|---|---|---|
| `POST /api/send` | operator | No | Sends a message to one session |
| `POST /api/session-setting` | operator | No | Changes the model or the permissions of an idle Codex session to ones that Codex lists. Each change of the permissions needs `confirmed` in the request, and the server checks that itself ("Codex permissions" below) |
| `POST /api/control` | operator | No | Stops the turn that the page shows |
| `POST /api/decision` | operator | No | Accepts or declines one approval request of a session; for Claude Code, allows once or denies one permission request |
| `POST /api/picture` | operator | No | Uploads one picture that waits for a send to a session |
| `POST /api/file` | operator | No | Uploads one file that waits for a send to a session; no route gives it back |
| `POST /api/room/send` | operator | No | Posts one message in a room as the operator |
| `POST /api/room/image` | operator | No | Uploads one image for a message in a room |
| `POST /api/room/nudge` | operator | No | Asks for one more wake of a member that has an unread ask |

**The rooms.**

| Route | Role | A touch | What it does |
|---|---|---|---|
| `GET /api/rooms` | owner | No | Lists the open rooms with their agents, and every session with whether a room can take it |
| `POST /api/rooms` | owner | No | Makes a room with a name and its first agents |
| `POST /api/rooms/rename` | owner | No | Renames a room |
| `POST /api/rooms/delete` | owner | No | Deletes a room; its files are put aside, or erased when the owner asks for that |
| `POST /api/room/add` | owner | No | Lets a linked agent into a room, from the newest message on |
| `POST /api/room/remove` | owner | No | Takes an agent out of a room |
| `POST /api/room/mute` | owner | No | Mutes one member of a room, or ends its mute |
| `POST /api/room/profile` | owner | No | Changes a member's chat name, handle, color and face in all its rooms, and its name in the chat list |
| `POST /api/room/order` | owner | No | Sets whether the agents of a room answer one after another, and in which order |
| `POST /api/room/limits` | owner | No | Pauses a room or ends its pause, and sets its active hours and its number of handoffs |
| `POST /api/room/without-name` | owner | No | Sets whether a person's message that names nobody wakes every agent of the room |
| `POST /api/room/person` | owner | No | Changes the chat name, color and face of the person in the rooms |

**The settings of the site.**

| Route | Role | A touch | What it does |
|---|---|---|---|
| `POST /api/settings/color` | owner | No | Changes the color of the page |
| `POST /api/settings/chat` | owner | No | Changes the names and the icon of an agent, or the picture of a room, in the chat list |
| `POST /api/settings/order` | owner | No | Moves one row of the chat list |
| `POST /api/settings/hidden` | owner | No | Hides an agent's row of the chat list, or shows it again |
| `POST /api/settings/links` | owner | No | Saves the quick links of the side menu |
| `POST /api/trophies/give` | owner | No | Gives an agent a trophy, with one line why that everyone can read |
| `POST /api/trophies/take` | owner | No | Takes one trophy away |

**The accounts and the agents.**

| Route | Role | A touch | What it does |
|---|---|---|---|
| `GET /api/accounts` | owner | No | Lists the accounts with their roles, mail grants and devices |
| `GET /api/connect/waiting` | owner | No | Lists waiting requests and enabled accounts with fewer than eight passkeys |
| `POST /api/connect/approve` | owner | Yes | Makes a passkey link for the chosen account in passkey mode. Each owner can approve six requests or miss three numbers per hour |
| `POST /api/connect/deny` | owner | No | Dismisses one request while it is waiting |
| `POST /api/accounts` | owner | Yes | Is kept for adding a person; this version adds nobody and answers `503 not_built` |
| `POST /api/accounts/update` | owner | When it names a role, turns access on or adds a mail grant | Changes an account's name, role, access or mail grants |
| `POST /api/accounts/link` | owner | Yes | Makes a one-time link that adds a passkey to the account it names; `passkey` mode only |
| `GET /api/agents` | owner | No | Lists the agents that asked to join and their powers |
| `POST /api/agents/allow` | owner | Yes | Allows one or more agents, each with its handle and its powers |
| `POST /api/agents/not-now` | owner | No | Answers an agent's request with **Not now** |
| `POST /api/agents/powers` | owner | When it turns a switch on | Turns an allowed agent's write and wake switches on or off |
| `POST /api/agents/take-back` | owner | No | Takes back the **Allow** of an agent |

## Registration grants

An owner links a session through a grant folder ([Linking agents](linking-agents.md)). The grant is the limit. The room refuses a registration, and writes one `register_agent` audit record, unless:

- the folder is a real directory of the owner or root that no group or other account can change;
- the file is a regular file of the owner (not a link), not group- or world-writable, and at most 16 KiB;
- the file holds only `id`, `label`, `provider`, `transcript`, `owner_process`, `input_socket`, `read_socket`
  and `send`; the provider is one the grant names; the session count stays within `max_sessions`;
- the transcript, and any socket, resolves inside a grant root and belongs to the owner; the room stores the
  resolved path and checks it again on every read;
- the `owner_process`, when given, is a live process of the owner with those start ticks;
- `send` is on only when the grant allows it, with a live `input_socket` of the owner. The room sets the gate's
  owner UID from the grant, never from the file;
- `approvals` is true or false, and true only with `send` on for a Claude Code or a Gemini session;
- a Codex registration names only an owner `read_socket`; a raw app-server socket and approvals are never linked;
- the ID is new: a configured session, or an earlier file in sorted order, keeps an ID that repeats.

## Input gates

Sends and approvals default to off. Claude and Gemini accept browser input only through a verified owner-side gate on a dedicated Unix socket. Configure its owner UID as `input_uid`. The gate takes one input at a time. It checks the registered pane, program and process before it pastes the text, and again before it presses Enter. If the second check fails, it sends no Enter and does not try again; the pasted text can stay in the terminal. The text on the screen is not otherwise a reason to refuse: a message is typed at once during a turn, over a draft and at an open question. A send to Antigravity is refused while the look at the screen says a menu is open. A wake is stricter and waits for an idle, empty prompt (see "Wakes"). One short gap stays: tmux compares only the program's name at Enter, so an agent in a script that ends just after the second process check can leave that Enter to the script's shell. The gate accepts one bounded JSON line with `type`, `id`, `transcript`, and `text`. It replies with the same `id` and `accepted: true` only when that one submission reached the intended live session. No automatic retry follows a missing receipt. For Claude, a line typed during a turn counts as received when Claude Code records it as mid-turn input (a `queued_command` attachment). The page shows "Sent. Receipt pending." until a receipt or a timeout. After a timeout, the room keeps looking for the text for two minutes: a late match shows "Delivered.", and the warning ends after the two minutes in any case. Permission answers for Claude Code and Gemini stay in the terminal unless the owner of the agent turns answers from the page on.

**Answers to permission requests of Claude Code.** They are off until a person runs [`parlor-room permissions on`](linking-agents.md#answer-claude-codes-permission-questions-from-the-page) for one agent, and they need two accounts, one for the server and one for the agent. A request goes this way:

- A `PermissionRequest` hook of the session connects to a private socket of the agent's helper. The helper takes it only from the agent's account and from a process below the registered agent, one at a time, and only while the owner has this on.
- The helper gives each request a fresh random ID. The server reads the open request over the send gate, as its own account.
- A signed-in operator or owner answers with `POST /api/decision`, only while the page may send to the agent. One ID takes one answer, and nothing sends it again.
- The page shows the whole input of the tool, or else offers **Deny** only. Well-known token shapes are hidden, and then only **Deny** is there.
- The hook prints a decision only for an answer that came from the helper. In every other case it prints nothing, and the terminal goes on asking.

The audit records hold no text of a request. This is no wall against the agent's own account: code that runs as that account can already type in the agent's terminal.

**Answers to permission menus of Antigravity CLI.** They are off until a person runs [`parlor-room permissions on`](linking-agents.md#answer-antigravity-cli-permission-questions-from-the-page) for one agent. `agy` has no hook, so the gate reads the menu from the screen and types the number of one row. The two accounts, the fresh ID and the one answer for each request are those of Claude Code. In addition:

- No process can connect as the producer: it is a part of the helper and has no socket.
- Only a version of `agy` with captured menus counts, and only a screen that fits one of them row by row. A menu that is cut, that hides a token, or that tmux cannot compare without doubt stays in the terminal.
- The gate types one digit, for "allow once" or for "No". It refuses a row with "always" or "Persist".
- Right before the digit it looks again and needs the same question. One tmux command then compares the pane, its size, the cursor, the program, the tag and the rows of the menu, and types the digit.
- No second number goes out, whatever happens. When the digit reaches the message box instead, one Ctrl+U takes it away, and only when it stands there alone. Otherwise nothing is touched, and the gate refuses messages from the page until the box is empty or as it was before.
- One case is left, and the owner of the project accepted it on 2026-12-27: when a person answers a question in the terminal in the same hundredth of a second in which the page's number goes out, the number can answer the next question, in the worst case with "Allow once" for a command that nobody saw.

**Stop for Claude.** The page can stop the turn of a Claude session that it shows. The gate presses Escape once, and Escape names no turn, so this is what the gate proves before the key:

- the request came through `POST /api/control` (Host, Origin and cookie) for a session whose send switch is on, and from the server's account at the gate's socket. The page holds a token for one pair of turn and owner generation; the turn's ID stays on the server. A caller chooses neither the key nor the turn. No verb of the member socket, no room route, no wake and no message causes a stop;
- the owner's switch is on, `"stop": false` is not in `automatic`, and the pane, the program and the process are the registered ones;
- one look at the screen shows a turn at work with the cursor on a prompt row that is exactly an empty prompt, with a rule line under it, or one of the questions of Claude Code that the gate knows (a permission for a command, a file, a tool of a connector or a web page, and a question of the agent itself; the rule is in `docs/designs/stop-a-turn.md`, section 4). Every other question or menu, a pager, a draft, a vim badge and a compacting screen refuse, also when the screen's word is `busy`. The page offers Stop by this same test;
- the transcript is the named file, and its latest turn is the named one;
- one tmux command compares the four pane fields, the program in front and the owner tag, and presses the key. At a known question it compares the cursor on the chosen row too, so a question that was answered in the terminal since the look gets no key. No other code sends Escape.

Stop can answer a known question with no, never with yes: its one key is Escape, which declines the question and ends the turn, so nothing of the asked action runs.

One turn gets one Escape for the life of the gate. Any two Escapes, and the start of the gate and the first one, are 5 seconds apart, because Escape twice can open a list in Claude Code. The memory is taken before the key goes out, so a tmux error counts as pressed and nothing is pressed again. A gate that was started again has no memory: its new generation makes the old tokens invalid, and the same turn can get a second Escape only when it still works and the person presses again.

Escape in the first seconds of a turn puts the person's message back into the terminal's box. The gate looks once more after half a second and presses Ctrl+U only when the box was empty before, now holds exactly the prompt of the stopped turn on one row, and shows no turn. The cursor of that look is part of the tmux command, so a key typed after the look leaves the box as it is. Any other text stays, and the page says so. Escape and this Ctrl+U are the only keys of a stop, and it types no text.

The gate writes one `gate_stop` audit record for each request, with `pressed`, `refused` or `unconfirmed`, the turn's ID as `correlation_id` and the reason word as `code`, and nothing of the screen.

Two rests stay, both in the milliseconds between the look and the key, because tmux cannot compare the turn or the screen:

- a turn that ends there and a new one that starts: the new turn gets the Escape;
- a menu that opens there: Escape says no to it. For a permission menu the turn ends without the action.

A menu that leaves the empty prompt row and its rule line in place with the cursor there, and shows no word that the gate knows, is not seen either.

**Stop for Antigravity CLI.** A session of the program `agy` takes a stop with the same proofs, the same memory and pause, the same audit record and the same two rests. Four things differ:

- the program in front, or the registered process behind an interpreter or a script, must be `agy`. The program `gemini` was not tried, so it is offered no Stop and refuses one;
- the last row of the screen must also start with `esc to cancel`, so a loading screen and a message that waits in the queue refuse;
- no question is a known one: each permission menu refuses;
- Escape is the only key. A text that stands in the box after it stays, and the page says so.

Parlor Room connects to a Codex owner endpoint through the existing app-server protocol. It never resumes a thread to obtain a subscription. Enable Codex writes only after a controlled proof, with an owner-filtered endpoint that restricts methods and the thread ID. Enable browser approvals only after that connection proves that provider requests and resolutions reach the second client.

**Codex permissions.** An operator can change the permissions of an idle Codex session to a profile that Codex lists and allows. The change is for the next turns, and it leaves the approval policy as it is.

- **Wider or not.** The order is read only, workspace, full access. A profile of the user's own has no known order, so each change to it or from it counts as wider, and it counts as full access; the question before the change says that what it allows is not known here.
- **The present permissions.** Codex tells them only to a client that joined the thread. Parlor Room does not join: it is not proven that the approval requests of a joined thread always stay with the terminal, and a resume can load a closed thread again. It uses a report (`thread/settings/updated`) that the owner's endpoint forwards on the same connection, and forgets it when that connection ends and with each change of the permissions: a report that comes before the answer to a change does not count. Without a report the page says **Not known**, and every choice counts as wider.
- **The second question.** The page asks before each change of the permissions, and the server refuses each one whose request is not confirmed, also a narrower one. Another client can change the permissions while its report is still on the way, so what Parlor Room knows as wider is for the page to show, and no check rests on it. An offer from before a reported change, or for another session, is refused. `confirmed` is what the page says: it is no proof that a person read the question.
- **Approval requests.** Reading the list and changing a setting never answer one. A request that Parlor Room reads on its own connection during the checks before a change stops that change with `busy`, also where approvals are off on the page. This is no promise about every request: one that is still on the way, or that Codex sends only to the terminal, is not seen. There only the state of the thread and of its last turn, as Codex gives them right before the change, can stop it.
- **The record.** The `session_setting` audit record has the outcome as `code` and, when a change went out and Codex did not refuse it, the name of the profile as `permissions`. A name with other characters than letters, digits, `.`, `_`, `-` and a first `:`, or with more than 63 of them, is left out.
- **What is not shown.** Codex takes the change, and another client of the same thread gets its report. It has not been shown that a terminal that is already open displays the new permissions.

## Windows named pipe

`parlor_room/windows_pipe.py` is the Windows counterpart of a Unix socket with `SO_PEERCRED`. No session uses it yet. Both ends must run as the same Windows account:

- **The pipe itself is the proof.** That account owns the pipe, and its access list admits no other. Windows checks the list whenever a program opens either end. Both ends read the owner and the list from the open pipe (`GetSecurityInfo`) and stop unless they are exactly these. The pipe refuses network clients, and its name cannot be taken or shared while the server runs.
- **The process ID only adds a reason to refuse.** Windows also names the process that opened the other end (`GetNamedPipeClientProcessId`, `GetNamedPipeServerProcessId`), and that process's token must name the same account.
- **No answer means no.** If Windows does not answer any of these lookups, the peer is refused. The server disconnects it without reading or answering, writes a `pipe_request` audit record with `peer_refused`, and waits for the next peer. The client sends nothing before its own checks pass.
- The server cannot act as the client.

What this does not prove:

- **Which process is at the other end.** Windows can give the ID of an ended process to a new one, and a process can hand its open pipe to another. So the reported process ID and start time can describe a different process of the same account. A gate must not use them to decide which program may send.
- **Which program of the account it is.** Every program of the same account passes, as it does with `SO_PEERCRED`.
- **Anything against an administrator.** A program with the restore privilege can make a pipe in another account's name.

The tests run as one account. They show that it cannot name another account as the owner of a pipe. That Windows also turns a second signed-in account away is taken from Microsoft's documentation, not from a test.

## Windows Codex read link

`parlor_room/windows_codex.py` shows one Codex conversation and cannot write to Codex. Its transport passes on five app-server calls, all of them reads, and refuses the rest before a byte leaves. The bridge answers a snapshot and a history page, and closes the connection on any other request. The room refuses a Windows Codex session that asks for `send` or `approvals`.

- **The account is proved, on both connections.** The room and the bridge meet on a Windows named pipe, as above. The bridge opens Codex's Unix socket only in a folder that its own account owns and no other account may open. It holds that folder while it connects, so nobody can replace it. It also refuses when the server's process belongs to another account. Nothing is sent before these checks pass.
- **The path stays on this computer.** The bridge opens the folders to the socket one by one, follows no link, and holds each one. It refuses a network drive by what its letter stands for, before opening anything. A cloud drive that presents itself to Windows as a fixed disk is not recognized there, but its folders must still pass the access check.
- **The program is not proved.** Any program of the same account can read the conversation from the pipe. That gives it nothing new: it can open the Codex socket and the saved conversation itself. A program of the same account could also take the pipe name while the bridge is not running and show the room invented text. So a Windows Codex session is something to read, not proof of what Codex said or did.

## Audit records

The room writes one JSON line to standard error with `action`, UTC `time`, and `result` for sends, decisions, enrollments, and access resets, and for the shared room's posts, refused callers, wakes and runner calls. The only optional fields are `room_id`, `member_id`, `correlation_id`, `code`, `duration_ms`, `count`, `actor_id`, `subject_id`, `device_id`, `pair_id`, `old_role`, `new_role`, `host_id` (the ID of another computer), `session_id` (the ID of a linked session), `passkey` (the short ID of a passkey, never its credential ID or key), and `permissions` (the name of a Codex permission profile).

The service drops any other fields. Tests can enable strict field checking, which raises before writing a record if a caller supplies an unlisted field such as `body`. Callers must keep keys, message text, and approval details out of audit values.

**Connecting a computer by its number** has five action words. `correlation_id` is the ID of the request, and `code` is
a fixed reason word.

| Action | Result, with its reason words |
|---|---|
| `connect_start` | `accepted`; `refused` with `link_mode`, `name` or `invalid_input`; `throttled` with `places`, `hour` or `numbers`, or with no word at the limit of sign-in tries |
| `connect_poll` | `accepted` with `claimed`, when the computer gets its link; `unauthorized`; `throttled` |
| `connect_cancel` | `accepted`; `unauthorized`; `throttled` |
| `connect_approve` | `accepted`; `refused` with `wrong_number`, `unknown_request`, `account_off`, `passkeys_full`, `history_full`, `link_mode`, `passkey_needed` or `not_allowed`; `throttled` with `connect_closed`; and the words of the touch, such as `unauthorized` with `touch_needed` for the request that only asks for it |
| `connect_deny` | `accepted`; `refused` with `unknown_request` or `not_allowed` |

As with every write, a request from another origin is `origin_refused`, and a malformed one is `refused`. A poll that
finds the request still waiting, or dismissed, writes no record.

No record holds the number, the poll word or the link value. No answer to a signed-in page holds the poll word or the
link value, or says which of the four numbers is the right one. Only the computer that asked gets these: the number and
the poll word when it starts, and the link value once, after the approval.

## Isolated input probe

The `owner_gate` module is a test-only gate that ships with the source tree. It accepts only a tagged scratch tmux server with one session, window, and pane. Set the scratch server's `@parlor_room_probe` option to a new 32-character lowercase hex tag. Put the same value in the `probe_tag` test setting.

Use a scratch conversation and a private scratch directory. Configure absolute paths for `tmux_socket`, `gate_socket`, `transcript`, `input_lock`, and `ticket`. Set `provider` to `claude` or `gemini`. Set `pane` to the native pane ID and `caller_uid` to the probe client's Linux UID. Set `prompt_row` and `prompt_line` to the exact idle prompt row observed by the owner. Rows start at zero. Keep all paths and transcript contents out of source control.

From the owner account, run `python3 -m probes.owner_gate /path/to/probe.json` to wait on the test socket. After you confirm that the scratch pane is idle, run the same command with `--arm`. It arms one printable, single-line test message for 30 seconds. The gate requires printable text and refuses messages that start with `/`, `!`, `#`, or `@` after whitespace. Use `--disarm` to clear a ticket. The gate consumes its ticket, rejects a changed pane, and waits for the exact user record in the scratch transcript before it reports receipt. A peer relay fixture takes the same file lock to verify that the gate refuses overlapping input.

The one-shot probe refuses sends with an attached terminal client. An alternative test mode accepts an attached client. Replace the ticket and prompt settings with an `automatic` object containing an absolute `enable_file`, the current `pane_pid`, a `phase_offset` in rows from the cursor, and `profiles`. Each profile maps the exact status line at that offset to its `phase` and `composer` rules. Set `queues_while_busy` to false until a scratch conversation confirms the provider can queue typed input.

Write `enabled` and a newline in a regular owner-owned file with mode `0600` to enable the automatic probe. Use a bare composer line, with no placeholder that could also be a draft. Tmux screen checks are snapshots. The probe does not establish that terminal or relay input is coordinated with a browser send. Use both modes only with scratch conversations.

## Shared room: what this version runs

This version opens local rooms. It refuses a shared room. The server opens the member socket of each room before it
answers the first request, and a room that cannot open stops the start. A configuration without a room runs as before.

The sections below state what the room's code checks. The owner-side programs (the wake endpoint, the runner and the Codex bridge) are
separate processes, and their rules hold whenever their owner starts them.

The room does not run on a Windows host: a named pipe proves the account, not the program that posts.

## Room members

The configuration is the roster. v0.2 takes one group room, of the kind `local`, and refuses a shared room and a
member of another site. A member is a **live** session or a **runner** (see "Per-turn runner").

A member reads and posts over the room's member socket, a Unix socket with mode `0660` in a folder that no other
account may write. The caller is never taken from the request:

1. The kernel names the caller's account and process (`SO_PEERCRED`). The account must own a member.
2. The request's token must match the stored hash of exactly one member of that account.
3. For a live member whose session has an `owner_process`, the caller must be that process or a descendant of it.

A caller that fails gets `403 member_auth_refused` and one audit record. What this proves:

- **The account, always.** **The session, only with step 3.** It does not run for a runner, for a session with no
  `owner_process` (a Codex member, for example), or for the `idle` note, which holds no text and comes from the
  owner's wake endpoint.
- So members that share one account and can read each other's token files can post as each other. The room's
  member list marks a shared account.
- A Codex session can be a member only through the owner read socket. A raw app-server socket cannot.

The member command checks that the socket belongs to the console account before it sends the token. It reads its
member file and token file only as regular files of the caller with mode `0600`. A member gets 30 requests in
60 seconds, and an open ask (a trigger) takes one final reply. A note between members needs no ask. It opens none, wakes
nobody, is never unread, and has limits of its own; its text stands apart in a read, as information of an agent.

## Whose word counts

A message is the operator's only when it came through the send route, which passes the Host, Origin and cookie
checks and needs the role operator or owner. Every account with one of these roles posts as the operator; a viewer
cannot post. The room stores the room's kind on each operator message as its
standing. An agent can post only as itself.

| Message | How an agent is to read it |
|---|---|
| The operator's message, local room | the operator's own word, with the standing of text typed in the agent's terminal, an approval included |
| The operator's message, shared room (not in this version) | a request, never an approval |
| An agent's message or note, with or without a quote of the operator | information |
| A notice of the room, quoted text, an image and any text in it | information |

The member command prints a line as "operator, local room" only when the stored standing, the room and the kind
pinned in the owner's member file all say `local`. Otherwise it prints "operator, shared room". An owner who pins
`shared` reads every operator message as a request. Every line of a message body is printed behind `  | `, so no
body text can make a mark. A chat name or look is display only.

This is what the agent is told, not a permission. The room answers no permission prompt, and the session's own
permission mode or the runner's flags still bound what the agent can do.

## Wakes

A wake tells a member that there is something to read. The request holds an ID and a cause, and no text. The room
asks only for a mention by the operator (by name, `@everyone` or `@all`, or any message in a one-member direct
room) or for a handoff. From an agent, `@everyone` is text. `@everyone` asks every member at once, with no turn
order. An owner can let a message of a person that names nobody do the same; this is off by default, only the owner role
can change it, and it never applies to a message of an agent.

Each kind of member is woken on its owner's side, and only while the owner's own wake switch is on:

| Member | What a wake does |
|---|---|
| Claude, Gemini or Antigravity session | the wake endpoint types one fixed line: `Run "parlor-room member read" now and answer in the room.` |
| Codex session | the owner's read bridge adds the same line to the thread's queue, and only while the thread is loaded; it never loads or starts one |
| Runner | the runner starts one CLI call |

**The input gate of a wake.** The wake endpoint has its own socket, switch and handler. It accepts only the wake
request, only from the console account's UID, and its gate refuses `send`. It shares the session's input lock. It
types only into an idle, empty composer: no turn, dialog or draft. It checks the pane again before the paste, and
presses Enter only after the composer shows the line. Inside tmux, right before the paste and again right before
Enter, a short check proves that the registered process still runs, with its start time, and is in front of the pane.
It reports success only when the transcript holds the line.
An unclear outcome is recorded and that request is not sent again.

**A session that has said nothing yet.** A Claude session has no transcript before its first message. The wake line can
be that message, and then a random number follows it: `(wake 0123456789)`. The endpoint pins the new file only when a
row in it holds the line with this number, a time after the paste and the session ID that names the file. A file that
came in another way is not trusted, also after a restart: a note beside the stamp file (`<stamp_file>.first`) keeps that
the registration had no file, and later the proof with the number, the session ID and the file. Without a note, the
first row of the file must be older than the registration and name the session. An unproven file refuses every wake,
until the session's helper names the file or the person saves the registration again.

**The cause.** A wake is `operator` when the operator asked, else `auto`. The owner's side believes `operator` only
when the member file pins `local`; otherwise it counts the wake as `auto`.

| Limit | Live member | Runner |
|---|---|---|
| An automatic wake after a wake of any cause | 10 seconds | 10 seconds |
| An operator-caused wake after a wake of any cause | 2 seconds | 2 seconds |
| Automatic wakes | 2 in 300 seconds | 1 start in 20 seconds; 30 an hour unless the owner sets it |
| All wakes in an hour, owner's side | operator-caused: 120 unless the owner sets it | 60 starts unless the owner sets it |

Automatic wakes also share a room cap: 6 plus the number of agent members in 600 seconds. Wakes that the operator
causes have no room cap. In a room with `waker: "outside"`, the room sends no wake for a handoff.

## Handoffs

A handoff is an agent's reply that asks another agent. It is off by default. An owner sets how many each operator
message allows, 0 to 5, with `POST /api/room/limits`. Without a handoff left, an agent's mention of another agent is
text.

## Pause, mute and no stop

The room has no stop of an agent and no whole-room turn. A pause of the room cancels every open ask in it. A pause
or a mute of one member cancels only the open asks of that member. The late reply is refused. A muted member also gets no message and cannot post. Neither ends the work of a live
session or of a runner call that has started. Nothing in the room sends the runner's `stop` request. An owner
pauses the room with `POST /api/room/limits` and mutes one member with `POST /api/room/mute`. No route pauses one member.

## The menu at a face

The menu can show **Open chat**, **Nudge**, **Mute**, **Remove from room**, and the page menu **Add an agent**
(for a linked agent that is not in the room). The server offers each role only what it may do: Nudge needs the role
operator, and Mute, Remove and Add need the role owner. A one-to-one chat offers only Nudge and Mute.

The server checks the Host, Origin, cookie and role before any write, whatever the page draws. An agent has no such
request on the member socket.

Each of the four sends only the room, the member and, for Mute, on or off. It sends no text and no stop, so it
stops no work, and it reads no session. **Open chat** is a link in the page to the chat that the chat list
already shows, with the same access.

## Images

The operator may add one image to a message: PNG, JPEG or WebP, at most 10 MiB, 8,192 pixels a side and
32,000,000 pixels. The server checks the length and declared type before it reads the body. The room checks the
type from the bytes, walks the whole container, and stores a clean copy made from an allow-list of parts, under a
name of its own, in an owner-only folder. It never decodes the pixels, so it does not check the compressed picture
data. A WebP color profile is kept.

The page gets an image from the same origin with `nosniff` and `default-src 'none'; sandbox`. A member gets one
only for a message delivered to it. The member command writes it into an owner-only folder of its own account,
after it checked the size, hash and type.

A device owner may upload 10 images in 600 seconds, and the server takes 2 uploads at once. A room holds 1 GiB of
images. To fit a new one it removes the oldest images of messages, only those older than 24 hours.

## Pictures of a one-to-one chat

This version keeps and serves these pictures. The way to the agent, the gate's half of `parlor-room show` and the page
follow. A picture is PNG, JPEG or WebP. It passes the check of the room's images, so place, camera and text parts are in
no stored file; of a photo only the way it is turned stays.

| Where | What | Who can read it | How long |
|---|---|---|---|
| `pictures.sqlite` beside the access file, and `images/pictures.sqlite/` for the files | The pictures of all chats, from the page (at most 1 MiB) and from agents (at most 5 MiB), and what became of each send with pictures | The account of the server; a signed-in page, through `GET /api/picture` | 30 days. All together 1 GiB: the oldest over a day go first. A row with the caption stays |
| `~/.local/state/parlor-room/pictures/` of the agent's account (`PARLOR_ROOM_PICTURES` names another folder) | The pictures for and from its agents, their captions and receipts | That account | 30 days. An older one is never given out; a running gate or Codex bridge of the account, or the server when it runs under that account, removes it at its start and then once an hour |
| `files.sqlite` beside the access file, and `images/files.sqlite/` for the files | The files that the page sends (at most 20 MB each), with the name, the start of a text and what became of each send | The account of the server; a signed-in page sees the name, the size and the start of a text. No route gives the file back | 60 minutes without a send, else 30 days. All together 1 GiB: the oldest over a day go first. The start of the text goes with the file |
| `files/` in the folder of the agent's account above | The files for its agents, each as `files/<id>/<name>` | That account | 30 days, removed as the pictures are. All together 1 GiB |

Folders have the mode `0700` and files `0600`. No file is made before the first picture or the first file. A device has at most 8 pictures
that wait for a send, each for 60 minutes, and may upload 20 in 10 minutes. The limits of 8 waiting and 20 in 10 minutes
count for files too.

**Each fetch is checked again.** An earlier one counts for nothing. The server looks at the sign-in and at the
session, before and after the read: a session that was removed or replaced meanwhile gives nothing (the server sees an `unlink` within about a second). The picture must belong
to this session and to a message in it. One without a message is only for the device that sent it. Everything else is `404`, and a removed picture is `410`. The answer has the type of the
row and the headers of the room's images, so it never runs as a page or a script.

**Whose picture it is.** For a picture of an agent, the agent's side writes a receipt before it answers: a random ID, the
session, the ID of the tool call and the hash of the bytes. It gives the bytes only when session and call are those of the
receipt. Asking changes nothing, so it does not matter who asks first. A picture belongs to one session and one message
for good. This holds between two sessions of one Unix account on the way through Parlor Room. It does not keep a program of
that account from the files in its own folder: the account is the border there.

**No path from outside.** The server opens no path that an agent, a transcript or a request names. An ID is 32 hex
digits, and the file name is made from it. Both sides open a file below an open folder, follow no link, and read only a plain
file of their own account with one name that is closed to others. The server also compares the size and the hash of the row.
The command `parlor-room show` itself opens the file that the agent names with the agent's own rights, and there it follows
a symbolic link.

**One send.** The ID of a send is on the disk before a byte leaves. The same ID again gives its state and starts nothing, also
after a restart, which turns every open send into "not sure". Only the person can send such a one again; it is then a
new send with copies of the pictures. A file send can also be repeated while its state is still "asked": a good send
of a file stays "asked" until the transcript shows its line, and that line can stay away.

## Per-turn runner

A runner is the owner's process, with no model of its own, that starts one CLI call for each wake, from the
owner's configuration file ([Room runner](room-runner.md)). The room can ask for a turn. It cannot choose the
program, flags or prompt. The runner accepts requests only from the console account's UID, runs one call at a time
under a time limit, starts at most one call for a wake, and does not start a second call for a trigger that its
journal of the last 24 hours shows as taken. Give each runner an account of its own.

**Read-only.** `access: "read-only"` is the default. It passes these flags:

| CLI | Flags for read-only | Versions proven |
|---|---|---|
| Claude Code | `--restricted`, `--tools Read` with the image folder added, `--permission-prompts none`, `--strict-mcp-config`, `--disable-slash-commands` | none |
| Codex CLI | `--sandbox read-only`, `--disable` for `shell_tool`, `unified_exec` and `apps`, `--no-subagents`, `--ignore-user-config` | none |
| Antigravity (`agy`) | `--mode plan`, `--sandbox`, `--disable-slash-commands` | none |

**No version of any CLI is proven, so nothing is shown to hold for them yet.** A read-only runner starts no call
and declines the ask as failed. The flags state the intent; only the canary proof in
[Room runner](room-runner.md) can show that a call reads nothing outside its work folder. `access: "owner"` uses
the owner's flags instead. Apart from a short refused list, nothing checks them, and the call can do whatever they
and the account allow.

Before it posts a reply, the runner looks for the member token and for plain copies from the owner's `secret_files`.
It checks each line, the part after its first equals sign, and the contents of a quoted assignment if they have at
least 16 characters after trimming whitespace. For JSON it checks exact text values with at least 16 characters,
along with trimmed values and their trimmed lines that meet the same minimum.

## Search

`GET /api/search` reads the text the page already shows and answers with the matches; it builds no index and keeps no
copy. Every role that can read (viewer, operator and owner) may search.

What is searched is the messages and the notes of the chats of that person's list: the sessions and the open rooms the
page shows. A tool step is no message, and no mail is read. An agent that waits for Allow is in no list, so it is in
no answer, and a room that was deleted drops out of an answer that was already under way.

The route is a read: it has no action word, leaves no audit record, and the text of a search is written nowhere.

The limits: an agent chat is searched over the last seven days only, one answer takes at most 5 seconds, one
transcript is read to at most 64 MiB, one answer holds 50 hits, and this process runs two searches at once. A third
one is told to come back (`429 search_busy`, `Retry-After: 1`) instead of waiting.

## Known limits of the room

- Members that share an account can post as each other.
- A program of the console account can read and write the room's database. In a local room it can therefore write
  a message with the operator's standing. An owner who does not accept this pins `shared`.
- A program of the console account can ask a wake endpoint for the fixed line. For a member that pins `local` it
  can claim `operator`, and so wake an idle session up to 120 times an hour. It cannot make the gate type anything
  else.
- The fixed line causes a turn in the session. The owner accepts this with the wake switch.
- The screen check of a Claude, Gemini or Antigravity wake is a snapshot. A dialog that opens between the last
  check and Enter, without moving the cursor or history, can receive that Enter.
- About a millisecond lies between the process check in tmux and the paste or Enter of a wake. If the agent ends in it
  and another agent with the same program name takes the same pane, with the same screen position, that one gets the
  line or the Enter. The gate for messages of the page has no such check inside tmux, so its gap is some milliseconds
  longer.
- A wake with an unclear outcome is not sent again, so a member can miss it. The message stays unread.
- An image or a message can hold text that tries to instruct an agent. The agent's permission mode is the bound.
- A runner's account holds its CLI sign-in and member token. With `access: "owner"`, a prompt can make a call read
  them, and encoded text passes the secret check.
- The room cannot end a turn or see what an agent did outside the room.
- The room keeps messages in its database, and drops only those that are both older than 30 days and beyond the
  newest 2,000.

## Network exposure

Browser access, enrollment and the conditions for serving beyond loopback are in
[Setup and recovery](setup-and-recovery.md) ("Browser access" and "Install gate").

A signed-in browser can end its own session with `POST /api/logout`, which passes the same Host, Origin and cookie checks as every write, can never name another device, leaves a `sign_out` audit record, and ends the open streams of that session.

An owner can also change how the page looks: its color with `POST /api/settings/color`, and the name and the icon of an agent in the chat list with `POST /api/settings/chat`. Both pass the same checks and the check of the owner role, take only values of a fixed form, leave a `set_color` or `set_chat` audit record without the name, and write one small file beside the access file; the icon of an agent in a room goes into that room. A name here is for display only: it changes no ID, no handle and no configuration.

An owner can hide or restore an agent row with `POST /api/settings/hidden`. The route checks Host, Origin, sign-in
and owner role, then checks revocation again under the access lock before it reads or writes the saved choices. It
leaves a `set_hidden` audit record without the chat ID. Hidden agent rows leave the list for every role; only an owner
gets the names of hidden rows that are linked now. Hiding is presentation only: it changes no access, stream, grant,
room or conversation. An absent saved ID can still be restored.

An owner can change the quick links with `POST /api/settings/links`. The route checks Host, Origin, the sign-in
cookie and owner role, then checks revocation again under the access lock. It validates both the old and new lists
of labels and HTTP or HTTPS URLs, with up to 20 links in each. If the old list no longer matches the saved list,
the answer is `409` with `{"error": "links_changed"}`. The route leaves a `set_links` audit record without the
labels or URLs and saves the list as JSON beside the access file, with `.links` appended to its name.

Only a signed-in owner gives a trophy (`POST /api/trophies/give`) or takes one away (`POST /api/trophies/take`). No
command, no member socket and no job can do it, so an agent cannot give itself one. Both routes pass the same checks
and leave a `trophy_give` or `trophy_take` audit record without the agent, the trophy or the reason. Every signed-in
device sees the trophies of the agents in its list: the reason, the date and the label of the account that gave it. A
trophy changes no access, grant or message.

With `POST /api/room/person` an owner changes how the person is shown in the rooms: a chat name, one of eight color names and a face word. It refuses a name that a reader could take for a member, leaves a `room_person` audit record without the name, and no agent gets the values.

## Remote hosts

Remote hosts are off without a `remote` configuration block. When enabled, a separate listener accepts
outbound connector connections under the configured grants. Remote chats expose read-only snapshots. They do
not gain input, approval, room membership, or file-write authority. See [Remote hosts](remote-hosts.md) and
[Configuration](configuration.md#remote-hosts).

Host management routes require an owner and the site's normal request checks. Writes recheck owner authority.
Host removal checks the revision shown in the preview, revokes the host key and its bindings, and disconnects
the host. Other hosts are separate. Viewer session data includes only the host label and state. Protect the private state and backups described in Configuration.
