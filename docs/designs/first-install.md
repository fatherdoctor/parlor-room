# Design: the first install

The first goal of the rooms release: a person who has never seen Parlor Room follows the public pages only, and in
**ten minutes, with no guess,** has two agents in a named room that both answer. Today that takes a grant in the
configuration, a registration file with process numbers, a gate, a token, a hash, a member file, a wake file, two
endpoints and a restart. Marks: **[code]** read in this repository; **[NOT KNOWN: Tn]** needs try `Tn` of section 9.
No code comes with this page.

## 1. Summary of decisions

1. **Four commands, no file to edit, no path to type.** `parlor-room setup` makes the site and links the agents that
   run. `join` links one agent. `start-agent` starts one so that the page can write to it. `doctor` says what is
   wrong and how to cure it. Each works with no argument.
2. **The first install is one Linux account** for the page's server and the agents.
3. **The owner allows an agent on the page, with one tap.** A linked agent shows as "wants to join" with two
   switches and "Allow". No command gives a power to an agent of this account. The commands that could be a way
   around the tap refuse under an agent and without a terminal (section 7). An agent of another Linux account gets
   its powers from its own owner, by that owner's link command (section 4).
4. **One helper for one agent,** with the send gate and the wake endpoint of that session. No JSON, no process
   number and no hash is shown to a person. **Each agent has its own token and member file,** found by its session.
5. **Nothing listens outside `127.0.0.1`.** Setup writes a loopback site only.
6. **Every message names the next command.** A stop or a guess of a new person is a fault of the program first: it
   gets a better default or a sentence with the command. The docs are the cure only when the program has none.

## 2. `parlor-room setup`

It asks three questions. With `--yes` it asks none and links what it finds.

| # | Question | What the answer does |
|---|---|---|
| 1 | `Name of your site [Parlor Room]:` | The site's name. The time zone comes from the system; no question |
| 2 | `Start Parlor Room now, and each time you sign in to this computer? [Y/n]` | Yes: a user service (`systemctl --user`), when the system has it. Else setup starts the server in the background now and prints `parlor-room serve` for the next time |
| 3 | `Found: Claude Code in ~/work/shop. Show it on the page as "Shop", @shop? [Y/n/other name]` | Once for each agent that it found (section 3), at most 8. Yes links it. It then waits on the page for "Allow" |

Setup gives no power. It ends with: `2 agents wait for you on the page. Open it and press Allow.`

**What it writes,** all with the checks of today's `setup` [code: `first_setup.py`]:

- The configuration: loopback, port 8447 (the next free one up to 8457), the access folder, one grant for this
  account with its link folder, `agent_socket` and `room_data`. So "New room" works with no further edit.
- **The command's name, with nothing left to the `PATH`.** Setup puts a link `parlor-room` into the first folder of
  the person's `PATH` that lies in the home folder, else into `~/.local/bin`, and asks a new login shell whether it
  finds the command. `start-agent` puts that folder on the `PATH` of its session. For an agent that ran before, `join`
  reads the `PATH` of its process; when the command is not found there, the room does not wake it, and its row says
  "Start it again with: parlor-room start-agent claude". The wake line itself never changes (T4). Our messages print the
  full path when the person's shell does not find the name.
- For each agent with a yes at question 3: what `join` writes (section 4).

**The sign-in, last.** A one-use link must reach the right browser, so setup looks where the person sits:

- **At this computer** (a desktop session, no SSH): "Open this link in your browser here. It works once."
- **Through SSH, or with no desktop:** no link yet. `Your browser is on another computer. In a terminal on THAT
  computer run:  ssh -N -L 8447:127.0.0.1:8447 USER@HOST  and leave it open. It carries the page through your SSH
  sign-in; nothing is opened to the network. Then press Enter here.` After Enter comes the link
  `http://127.0.0.1:8447/…` with "Open it in the browser of your own computer."
- **A look does not use the link up.** Its page shows "Sign in this browser to <site>?" with one button, and only
  the press uses the link. `parlor-room key` with no argument prints a new one.

## 3. How the agents are found

The command reads `/proc` for processes of its own account whose program is `claude`, `codex`, `agy` or `gemini`.

| What it needs | Claude Code, Antigravity | Codex |
|---|---|---|
| The conversation | Claude Code writes `~/.claude/sessions/<PID>.json` with the session ID and the start ticks of its process; the transcript is the file with that ID below `~/.claude/projects/` (T1). Without that file it asks: "Type one word in that session now", and takes the file that grows. Antigravity: the second way until it is tried | The app-server's list of loaded threads, each with its folder and state (T2) |
| A place to type | The tmux pane whose process is the agent or its parent, from `tmux list-panes -a` on the account's own tmux server | Not needed: the app-server takes the message |
| The name | The last part of the working folder, first letter large: "Shop". The @ name by the rule of the rooms design | The same |

**An agent in a plain terminal is linked to read, and its session is never ended.** The page can write only to a
terminal that a small program named tmux holds; setup says so with the next command (section 5, step 2).

**`parlor-room start-agent claude|codex|agy [-- its own options]`** is the kind way into tmux. Run in the folder of
the work, it starts the agent inside tmux in this same window (it installs nothing; when tmux is missing it names the
system's install line). It prints four lines and waits for Enter: `Your agent runs inside tmux, a program that keeps
it running when this window closes. To leave it running: press Ctrl+B, then D. To come back: parlor-room start-agent
claude. It waits on the page for your "Allow".` The card on the page comes at once. **Before the first message there is no
transcript file** (T1), so the gate and the page take an agent without one: an empty conversation, whose file the first
message makes. After `/clear` the same process writes another file; the helper reads the session ID before each input and
gives the server the new one. A second
call in the same folder comes back to the running agent and starts no second one. For Codex it starts the agent with
the app-server socket that the page reads. When no agent runs at all, setup prints this command.

## 4. `parlor-room join`: one command for one agent

`parlor-room join [NAME]` links one agent of this account that runs: the one that is its own ancestor when it runs
under an agent, else the one that the person chooses from a list. It has no flag and no question for a power, so
it is the same in a person's hands, in a script and in an agent's. It stops at the first failure with the sentence of `doctor`. In this order it:

| Step | Detail |
|---|---|
| Makes the agent's folder | `~/.config/parlor-room/agents/<id>/`, mode 0700. The ID is `<program>-<name>`, numbered when taken, and stays the same at each start |
| Makes the token and the member file | In that folder, mode 0600, never replaced. The file also holds the agent's process ID and start time |
| Writes the gate's registration | Pane, tmux socket, process, start times, transcript, a new owner tag [code: `terminal_owner.py`]. It sets the tag on the account's tmux server, as the docs tell the owner to do today, and says so |
| Marks the helper "the page decides" | One key of the helper's own file, written only when the server runs as this same account. No enable file is made; the owner's two stop files are looked for (below) |
| Starts the helper | `parlor-room attend <id>`: one process with the gate and the wake endpoint of this agent, as a user service when there is one, else in the background with a log file. It ends when the agent's process ends |
| Writes the link | The registration of today in the link folder: `send` true when the helper can type into the agent, the room's fields (`handle`, here a suggestion only; `token_sha256`; `wake_socket`), and one new field `asks`: `{"program", "folder", "wake"}`. A link with `asks` waits for the tap. One without it, by `parlor-room link`, works as before |
| Asks the server | The verb `powers` below, for up to 5 seconds, and prints the line of the table in section 4.3 |

After a restart of the agent, `start-agent` or `join` brings it back with what the owner allowed: the server keeps
it by the agent's ID **and the hash of its token**, so another agent that takes an old ID asks anew. `parlor-room leave
[NAME]` stops the helper and removes the link; the agent's folder stays. The token goes too, so after `leave` an agent that
was allowed asks once more. It stays only when the server says `not_now` or `taken_back`, so no `join` brings such a card back,
and for an agent of another account. When the server does not answer within 2 seconds, the token goes.

**The tap.** The page shows a linked agent that has no answer yet as a card: "Shop wants to join", its @ name in a field, the
folder and the program, two switches, "You can write to it" and "The room can wake it", both on, and the buttons **Allow**
and **Not now**. Until "Allow" the agent is nowhere: in no list, no stream, no history, no room and no mention, and its ID
gives the same `404` as an unknown one. Sections 4.1 to 4.3 have each field and each word.

**How the tap reaches the gate.** The server types nothing; the helper does. Before each message and each wake, the
helper asks the server: it connects to the server's `agent_socket`, checks with `SO_PEERCRED` that the other end is
the console's account, and sends the verb `powers` with the agent's token. The answer is `{"answer", "write", "wake"}`: the state of section 4.3, and
two booleans that are true only for `allowed`. It believes no other account and keeps no answer, so a switch that is turned off counts at the next message; no answer
means no. Every check of today's gate stays: the pane, the process, the program, the conversation, the caller's
account, one input at a time [code: `terminal_gate.py`]. At the first allowed wake the helper adds for Claude Code
the one rule that lets the session run `parlor-room member` without a dialog: `Bash(parlor-room member:*)` in
`.claude/settings.local.json` of the agent's folder (T3). It works in a session that runs.

**The agent owner's stop.** `parlor-room stop NAME [--write] [--wake]` makes a stop file in the agent's folder; the
helper looks for it before it asks the server, and no tap gets past it. `parlor-room stop NAME --off` removes it, and
refuses under an agent like the commands of section 7.

**An agent of another Linux account.** The page's owner cannot say yes for it. Its own owner runs one command in his
account, after the grant of today: `parlor-room join --site FOLDER [--write] [--wake]`. That run is his yes, so with one of
the two flags it refuses under an agent and without a terminal (section 7). It makes the enable files of today, and its
helper is not marked "the page decides". On the page, "Allow" takes it into the list; its switches show what its owner gave and can only take away. With a switch off the server itself
answers a send with `409 write_off`, and wakes nobody there.

**One member file for each agent.** The fixed wake line names no file, so `parlor-room member`, with no `--member` and
no `PARLOR_ROOM_MEMBER`, looks through `agents/*/member.json` for the one whose process is its own ancestor. It finds
one, or it refuses and names `--member FILE`. The server's walk to the process stays as a second proof.

### 4.1 `GET /api/agents`

Every agent whose link has `asks` and is there now. An agent of a link without `asks` is not in it, and has no switches on the page.

```json
{"agents": [{"id": "claude-shop", "label": "Shop", "program": "claude", "folder": "~/work/shop", "handle": "shop",
             "state": "asks", "running": true, "can_write": true, "can_wake": true, "why": null,
             "write": false, "wake": false, "since": 1766412000}]}
```

| Field | Type | What it is |
|---|---|---|
| `id`, `label` | text | As in `/api/sessions` |
| `program` | `claude`, `codex`, `agy` or `gemini` | For the words and for `start-agent`. Any other word refuses the link |
| `folder` | text, at most 200 characters | Where it runs, the home folder as `~`. Only shown |
| `handle` | text or null | `allowed`, `taken_back`: its @ name. Before: the first free one, from the link's `handle`, else from the label, with a number when it is taken. Null: the person must type one |
| `state` | `asks`, `not_now`, `allowed`, `taken_back` | Section 4.3 |
| `running` | boolean | Its process lives. Always true for Codex while its bridge answers |
| `can_write`, `can_wake` | boolean | The switch can be turned on. False: it is dim |
| `why` | null, `no_terminal`, `owner_says_no` | Why one of them is false: a plain terminal, or its owner in the other account |
| `write`, `wake` | boolean | What counts now. Always false when `state` is not `allowed` |
| `since` | whole number | The start of this state, in Unix seconds; for `asks`, when the server first saw the link |

The order: `asks` first, the oldest first; then the others by label. **Who:** a signed-in device with the role owner. Below it the answer
is `403 not_allowed`, and the page shows no card and no switch. **When:** the page asks at its start and with each refresh of the chat
list (10 seconds); every 2 seconds while "Add your first agent" or "Add another agent" is open and the page is visible; and
right after its own change. It is not in a stream. `404`: an older server, and the page is as before. `503 agents_off`: the stored answers
cannot be read; nobody is allowed then, and the page says `line`.

### 4.2 The four changes

All are `POST` with JSON, the cookie and the Origin check of a send, and the device is asked again under the access lock. Role: owner. The answer is `200`
with `{"agent": …}`, the row of 4.1 after the change. One change is one transaction in `room_data/agents.sqlite`.

| Route | Fields | When it is allowed | Audit action |
|---|---|---|---|
| `/api/agents/allow` | `agent`, `handle`, `write`, `wake`, all needed | `asks`, `not_now`, `taken_back` | `agent_allow` |
| `/api/agents/not-now` | `agent` | `asks`; again on `not_now` or `taken_back` changes nothing | `agent_not_now` |
| `/api/agents/powers` | `agent`, and `write` or `wake` or both | `allowed`; what is not named stays | `agent_powers` |
| `/api/agents/take-back` | `agent` | `allowed`; again on `taken_back` changes nothing | `agent_take_back` |

| Refusal | When, and what the page does |
|---|---|
| `401`, `404 unknown_agent` | The device has no access now, as today. No such link now: the card goes |
| `409 answered`, with `agent` the row | Another device was first, or the state does not allow this change. The page shows the row |
| `409 no_terminal`, `409 owner_says_no` | `write` or `wake` is true and cannot be. The switch goes off and dim, with its line |
| `422 invalid_handle`, `409 handle_taken` | The rule of a chosen handle (2 to 20), and the handle of any other agent of the site, also one that is away. At the field, in the words of the dialog of a face |
| `422 invalid_setting` | A switch that is no boolean, or none is named |
| `503 agents_off`, with `line` | Nothing was stored. The page says the line |

`handle_reserved` does not come here: an old handle is reserved in one room only, and there the agent gets a number. **The audit record** holds the action, the
result, `member_id` (the agent) and `code`: `write_wake`, `write`, `wake` or `none` for what counts after it, or the word of the refusal. No handle, label or folder.

### 4.3 The states

| State | The page | `parlor-room join` prints |
|---|---|---|
| unknown: no link, or not read yet | Nothing | `The page does not see Shop yet. Run: parlor-room doctor` |
| `asks` | The card at the top of the chat list, on each device | `Shop waits on the page. Open Parlor Room and press Allow.` |
| `not_now` | No card. A row under "Add another agent": "Shop · Not now" with **Allow**, which opens the card | `Shop was put off on the page. Open "Add another agent" there and press Allow.` |
| `allowed` | In the chat list; the two switches and "Take back" in its details | `Shop is on the page.` For each switch that is off, also: `"You can write to it" is off. Turn it on in its details on the page.` In a plain terminal: the sentence of section 6 |
| `taken_back` | As `not_now`, with "Shop · Taken back". In its rooms: "Not allowed now. Allow it under Add another agent." | `Shop has no access now. Open "Add another agent" on the page and press Allow.` |
| gone: `leave`, or the link was removed | Not in the list. In its rooms the line of an agent that is not linked | `join` links it again. After `leave`: the line of `asks` for an agent that was allowed, and of `not_now` or `taken_back` for one that was refused. When only the link was removed: the line of the state that it had |

A process that ended is not "gone": the row stays, `running` is false, and the page says the line of section 8. **"Not now" is kept until the person says
something else.** No `join`, no restart and no message brings the card back. Only an agent with a new token is a
new one: it asks anew, with nothing of the old answer. A `not_now` or `taken_back` whose link is
away for 30 days is forgotten, and then it asks anew; an `allowed` is kept. "Take back" asks once ("Shop leaves the page. Its session goes on."), ends both powers at
the next message, and leaves its places in the rooms: a new "Allow" brings it back there, with the @ name that it had.

## 5. The ten minutes, as one story

What the person does, and what the person sees. Each step is one picture in `docs/first-ten-minutes.md`. At the start
one Claude Code is open in a plain terminal, as most people have it.

| # | The person does | The person sees |
|---|---|---|
| 1 | Copies three lines from the README: `git clone …`, `cd parlor-room`, `./parlor-room setup` | The first question |
| 2 | Presses Enter three times (the name, the start, Shop) | `Shop is on the page, to read. Parlor Room cannot write into this terminal. Next time, start it with: parlor-room start-agent claude`, then the end of setup with the link |
| 3 | Opens the link, presses "Sign in" | The page with one card: "Shop wants to join". Both switches are dim, with the line "It runs in a plain terminal." **Allow** |
| 4 | Presses **Allow** | "Shop" in the list with its last messages. The box is dim: "Read only. To write to an agent, start one with `parlor-room start-agent claude` in a terminal." with "Copy" |
| 5 | Opens a new terminal window, goes to a folder of work, pastes the command, presses Enter | The four lines about tmux, then the agent's own screen. On the page a card: "Garden wants to join", both switches on |
| 6 | Presses **Allow** | Garden's chat opens, with a wide button **Say hello** above the box |
| 7 | Presses **Say hello** | The message "Hello from Parlor Room. Answer with one sentence.", then Garden's answer; in Garden's terminal the same two lines. Under the answer, once: "This is the same session as in your terminal." and "For a team chat you need two agents that the page can write to. Start one more: `parlor-room start-agent claude`" |
| 8 | Does steps 5 and 6 again in another folder, for "Desk" | "Desk" in the list. The line under the answer becomes the button **New room** |
| 9 | Presses **New room** | The dialog. "Name" is in focus. Garden and Desk are ticked. Shop has no tick and the line "Reads only: the page cannot write to it." |
| 10 | Types "Team", presses **Create** | The room "Team" opens. One line in the empty feed: "Write @everyone to ask both, or @garden or @desk to ask one." The box holds `@everyone ` already |
| 11 | Types "what do you work on?" and sends | The message. Under each face "is asked", then "works", then its answer: two answers |
| 12 | Opens Desk's face, types the name "Fern", presses **Save** | The face, the list and the old answer say "Fern". The page offers "Use @fern" with one tap |
| 13 | Opens the room's menu, **Agents**, clears Fern's tick, then ticks it again | "Fern left the room.", then "Fern joined. It sees the room from here on." |

**The page with no agent.** The heading **Add your first agent**, and three steps. Step 1: "Open a new terminal window
on the computer where Parlor Room runs, in the folder of your work." Step 2: a dark box with `parlor-room start-agent
claude` and "Copy"; three small buttons above it change the word to `codex` or `agy`. Under it: "It runs already?
`parlor-room join`, in any terminal of that computer." Step 3: "It asks here to join.", with a slow pulse. The card
takes its place within 2 seconds. "Add another agent" under the list opens this view again.

**The words on the page** are "read", "write" and "wake". A power that is off shows where the person looks, as the
switch itself: in the dim box of a chat, and in "New room" as "Garden is not woken in team chats" with its switch.

## 6. `parlor-room doctor`

It prints one line for each check: `ok`, or one sentence that names the fault and the command that cures it. It
changes nothing, sends nothing and wakes nothing. The exit status is 0 when all are ok. `setup`, `join` and the page's
link "Something does not work?" use the same sentences.

| Check | The sentence when it fails |
|---|---|
| A configuration exists and is valid | `No site yet. Run: parlor-room setup` |
| The server runs and answers on its port | `Parlor Room does not run. Run: parlor-room serve` (or the `systemctl --user` line) |
| The port is free or ours | Stop the other program, or edit the configuration file named by `doctor` to change `port` and the port in each entry in `hosts`. |
| A device is signed in | `No browser is signed in. Run: parlor-room key` |
| The folders are private (without it, rooms are off) | `<folder> can be read by others. Run: chmod 700 <folder>` |
| Each agent: its process is alive, and the helper runs for it | `Shop was started again. Run: parlor-room join` in its terminal |
| Each agent: the page can write to it | `Shop runs in a plain terminal, so the page can only read it. Next time start it with: parlor-room start-agent claude` |
| Each agent: it was allowed | `Shop waits for you. Open the page and press Allow.` With a power off: `Shop gets no messages from the page: the switch "You can write to it" is off` (or `its owner's stop file is set: parlor-room stop shop --off`) |
| The command's name | `Your agents cannot find parlor-room, so we use its full path: <path>.` (a note, not a fault) |
| Each agent: the screen is known | `Shop's screen is not recognized, so it cannot be woken. Run: parlor-room doctor --screen shop` (it writes the frame of the screen, with no text of the conversation, for a report) |
| Each agent: the member command works | `Shop cannot read its rooms: <reason>. Run: parlor-room join` |

## 7. What stays safe, and what does not yet

- **No command gives a power to an agent of this account,** so an agent that runs `join`, by a message or a text that it
  read, gains nothing. Under an agent `join` links only its own ancestor. No verb of the member socket allows.
- **The ways around the tap refuse.** A new sign-in link would let an agent press "Allow" for itself. So `key`,
  `enroll-device`, the link at the end of `setup`, `stop --off`, and `join --site` with `--write` or `--wake` stop with one
  sentence when an agent's program is among their ancestors, or when input and output are no terminal: `Run this
  yourself, in a terminal of your own.` A configured `enrollment_uid` replaces the terminal, as today, and not the first check.
- **The limit, in one sentence for the page and the docs:** this stops a text that talks an agent into it; an agent that sets
  out to do it can start a terminal of its own, away from its ancestors, and only the sign-in for each person closes that.
- **Only a signed-in page allows,** with the cookie and the Origin check. The helper believes only the console's
  account, asked afresh each time. The agent's owner can always stop it with `parlor-room stop` (the stop files).
  "Take back" and `stop` hold until the person says something else. `leave` ends the link, and an agent that was allowed
  asks once more at its next `join`.
- **Nothing that protects today is taken out:** the gate's checks, the wake's limits and stamp file, the reply policy,
  the caller's account, the enable files of every registration made the old way. An agent of another account is never
  allowed by the page's owner alone.
- **Outside our folders** `join` sets the owner tag on the account's tmux server, and the helper adds one permission
  rule of the project at the first allowed wake. Both are said, and `leave` takes both back.
- **Setup opens nothing to the network.** For a site that someone changed by hand, `doctor` says: `The site listens
  on <address> with no HTTPS in front. See docs/security-model.md`. No token, hash or link goes into a log.

**What a stolen page can do** (these two sentences go into the security page): "Whoever holds a signed-in page of
this site can allow every agent of the server's account that asked to join, and can then write into its terminal;
text typed into a terminal is a command. A sign-in for each person is planned; until then keep the page on this
computer, and run `parlor-room key` when a device is lost." A process that already runs as the server's account can
answer the helper in the server's place. Both wait for the sign-in release. **For reviews from now on:** a finding
that needs a thief who is already inside is a line in the follow-ups of the sign-in release, not a FAIL.

## 8. Failure cases

| Case | What happens |
|---|---|
| No agent runs at setup | Setup prints `parlor-room start-agent claude` for each program that is installed; the page shows "Add your first agent" |
| Two sessions in one folder | One name gets a number ("Shop 2"); the transcript by the one-word question of section 3 |
| The agent ended, or the computer started again | The page shows "Garden does not run. Start it with `parlor-room start-agent claude` in <folder>." The name, the rooms and the powers stay. The server comes back as a user service |
| The agents run as another account | Setup finds none and says: `Agents of another account: see docs/linking-agents.md` |
| Windows, or Python older than 3.11 | The command says so in its first line, with what is needed, and stops |
| The sign-in link was lost or used, or the SSH line is closed | A browser that is not signed in sees: `Run: parlor-room key`. A browser that cannot reach the page is the SSH line: `doctor` on the server prints it again |

## 9. Tries, the measure and the build

**Tries,** in scratch sessions with invented text, 2026-12-22, Claude Code 2.1.355 and Codex 0.179.0:

| Try | Result |
|---|---|
| T1 | `~/.claude/sessions/<PID>.json` has the session ID, the folder and the start ticks, equal to field 22 of `/proc/PID/stat`. The transcript exists only after the first message. `/clear` gives the same process a new ID and a new file. The process holds no open descriptor of its transcript. The file is Claude Code's own and not documented: the growing file stays as the second way. `agy`: not tried |
| T2 | `codex app-server daemon start` makes `$CODEX_HOME/app-server-control/app-server-control.sock` (a link). `thread/loaded/list` and `thread/read` name each thread with its folder and state, with no sign-in needed. A thread does not say which window shows it: with two in one folder, ask. Not tried: that a plain `codex` window joins that server |
| T3 | Without the rule each new command asks. With `Bash(parlor-room member:*)` a fresh wake runs `read` and `post` with no dialog, also with a pipe or a text block before it; `parlor-room member read; touch x` still asks. The full path needs a rule of its own. After a refused dialog the agent hesitates to run the command again, so the rule comes before the first wake |
| T4 | The line has 57 characters. With a path of 33 it has 79 and fits a pane from 82 columns; the endpoint refuses a line over 60. So the line stays as it is, and the `PATH` carries the name |

**The measure: a simulated person.** A model with no source, no word from us and no earlier run gets a clean account
with one agent open in a plain terminal, and the public pages only (the README and `docs/first-ten-minutes.md`, a
picture at each step). It says before each act what it expects, and asks nobody. The run ends when two agents are
linked, the room is made and named on the page, one `@everyone` has two answers, and one agent was renamed, taken out
and brought back. **Every stop, guess, second try and look at a file is a hole.** A hole is cured in the program
first, and in the pages only when the program cannot. Done: two new persons in a row with no hole, each under 10
minutes from `git clone`. `tests/test_first_install.py` keeps the story alive with invented agents, and fails when a
step needs a file edit, a restart or a command that no message named.

**Build cards,** nine, in this order. Every new command lives in the package `parlor_room/onboard/`.

| # | Card | After |
|---|---|---|
| 1 | The commands with no argument, the default paths, and the check for a person at a terminal | the command line in `main.py` |
| 2 | An agent with no message yet, and after `/clear` (deep) | the @ names; Stop for Claude |
| 3 | Find the agents, and `doctor` | nothing |
| 4 | The tap on the server: one token for each agent, `powers`, the stored answer (deep) | the @ names, and a message that reaches an agent at work |
| 5 | The helper `attend`: it asks before each input (deep) | 2, 4 |
| 6 | `join`, `leave`, `stop`, and the member command that finds its file | 1, 3, 4 |
| 7 | `start-agent` and the questions of `setup` | 5, 6 |
| 8 | The page: the card, the first agent, "Say hello", the first line of a room | 4 |
| 9 | The story as a test, the README, the ten minutes in pictures, the security page | all |

Card 9 takes the script `scripts/parlor-agent` and `docs/first-install.md` away: they carry a new person until then. The
runs of the simulated person come after card 9.
