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
   switches and "Allow". No command gives a power, whoever runs it, so an agent cannot say yes for itself. An agent
   of another Linux account gets its powers from its own owner, by that owner's link command (section 4).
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
  finds the command. When it does not, each helper types the wake's command with its full path **[NOT KNOWN:
  T4]**, and our messages print the full path too. So no ask fails in silence.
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
| The conversation | The transcript that this process writes **[NOT KNOWN: T1]**. With two candidates it asks: "Type one word in that session now", and takes the file that grows | The thread of its app-server socket **[NOT KNOWN: T2]** |
| A place to type | The tmux pane whose process is the agent or its parent, from `tmux list-panes -a` on the account's own tmux server | Not needed: the app-server takes the message |
| The name | The last part of the working folder, first letter large: "Shop". The @ name by the rule of the rooms design | The same |

**An agent in a plain terminal is linked to read, and its session is never ended.** The page can write only to a
terminal that a small program named tmux holds; setup says so with the next command (section 5, step 2).

**`parlor-room start-agent claude|codex|agy [-- its own options]`** is the kind way into tmux. Run in the folder of
the work, it starts the agent inside tmux in this same window (it installs nothing; when tmux is missing it names the
system's install line). It prints four lines and waits for Enter: `Your agent runs inside tmux, a program that keeps
it running when this window closes. To leave it running: press Ctrl+B, then D. To come back: parlor-room start-agent
claude. It waits on the page for your "Allow".` The helper links the agent when its conversation exists. A second
call in the same folder comes back to the running agent and starts no second one. For Codex it starts the agent with
the app-server socket that the page reads. When no agent runs at all, setup prints this command.

## 4. `parlor-room join`: one command for one agent

`parlor-room join [NAME]` links one agent of this account that runs: the one that is its own ancestor when it runs
under an agent, else the one that the person chooses from a list. It has no flag and no question for a power, so
it is the same in a person's hands, in a script and in an agent's. It prints: `Shop waits on the page. Open Parlor
Room and press Allow.` It stops at the first failure with the sentence of `doctor`. In this order it:

| Step | Detail |
|---|---|
| Makes the agent's folder | `~/.config/parlor-room/agents/<id>/`, mode 0700. The ID is `<program>-<name>`, numbered when taken, and stays the same at each start |
| Makes the token and the member file | In that folder, mode 0600, never replaced. The file also holds the agent's process ID and start time |
| Writes the gate's registration | Pane, tmux socket, process, start times, transcript, a new owner tag [code: `terminal_owner.py`]. It sets the tag on the account's tmux server, as the docs tell the owner to do today, and says so |
| Marks the helper "the page decides" | One key of the helper's own file, written only when the server runs as this same account. No enable file is made; the owner's two stop files are looked for (below) |
| Starts the helper | `parlor-room attend <id>`: one process with the gate and the wake endpoint of this agent, as a user service when there is one, else in the background with a log file. It ends when the agent's process ends |
| Writes the link | The registration of today in the link folder, with the fields of the rooms design (`handle`, `token_sha256`, `wake_socket`). The server shows the agent with no restart |

After a restart of the agent, `start-agent` or `join` brings it back with what the owner allowed: the server keeps
it by the agent's ID. `parlor-room leave [NAME]` stops the helper and removes the link.

**The tap.** The page shows a linked agent that has no answer yet as a card: "Shop wants to join", the folder and the
program, two switches, "You can write to it" and "The room can wake it", both on, and the buttons **Allow** and
"Not now". `POST /api/agents/allow` (`agent`, `write`, `wake`) needs the sign-in cookie and the Origin check of a
send, and writes an audit record. The server keeps the answer in its own data (`room_data/agents.sqlite`, opened only
by `onboard/powers.py`). The two switches stay in the agent's details for a later change. Until "Allow", the agent is
in no list, cannot be read on the page and can be put in no room.

**How the tap reaches the gate.** The server types nothing; the helper does. Before each message and each wake, the
helper asks the server: it connects to the server's `agent_socket`, checks with `SO_PEERCRED` that the other end is
the console's account, and sends the verb `powers` with the agent's token. The answer names `write` and `wake`. It
believes no other account and keeps no answer, so a switch that is turned off counts at the next message; no answer
means no. Every check of today's gate stays: the pane, the process, the program, the conversation, the caller's
account, one input at a time [code: `terminal_gate.py`]. At the first allowed wake the helper adds for Claude Code
the one rule that lets the session run `parlor-room member` without a dialog **[NOT KNOWN: T3]**.

**The agent owner's stop.** `parlor-room stop NAME [--write] [--wake]` makes a stop file in the agent's folder; the
helper looks for it before it asks the server, and no tap gets past it. `parlor-room stop NAME --off` removes it.

**An agent of another Linux account.** The page's owner cannot say yes for it. Its own owner runs one command in his
account, after the grant of today: `parlor-room join --site FOLDER [--write] [--wake]`. That run is his yes: it makes
the enable files of today, and its helper is not marked "the page decides". On the page, "Allow" takes it into the
list; its switches show what its owner gave and can only take away.

**One member file for each agent.** The fixed wake line names no file, so `parlor-room member`, with no `--member` and
no `PARLOR_ROOM_MEMBER`, looks through `agents/*/member.json` for the one whose process is its own ancestor. It finds
one, or it refuses and names `--member FILE`. The server's walk to the process stays as a second proof.

## 5. The ten minutes, as one story

What the person does, and what the person sees. Each step is one picture in `docs/first-ten-minutes.md`. At the start
one Claude Code is open in a plain terminal, as most people have it.

| # | The person does | The person sees |
|---|---|---|
| 1 | Copies three lines from the README: `git clone …`, `cd parlor-room`, `./parlor-room setup` | The first question |
| 2 | Presses Enter three times (the name, the start, Shop) | `Shop is on the page, to read. Parlor Room cannot write into this terminal. Next time, start it with: parlor-room start-agent claude`, then the end of setup with the link |
| 3 | Opens the link, presses "Sign in" | The page with one card: "Shop wants to join". "You can write to it" is dim, with the line "It runs in a plain terminal." **Allow** |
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
| The port is free or ours | `Port 8447 belongs to another program. Run: parlor-room setup --port 8448` |
| A device is signed in | `No browser is signed in. Run: parlor-room key` |
| The folders are private (without it, rooms are off) | `<folder> can be read by others. Run: chmod 700 <folder>` |
| Each agent: its process is alive, and the helper runs for it | `Shop was started again. Run: parlor-room join` in its terminal |
| Each agent: the page can write to it | `Shop runs in a plain terminal, so the page can only read it. Next time start it with: parlor-room start-agent claude` |
| Each agent: it was allowed | `Shop waits for you. Open the page and press Allow.` With a power off: `Shop gets no messages from the page: the switch "You can write to it" is off` (or `its owner's stop file is set: parlor-room stop shop --off`) |
| The command's name | `Your agents cannot find parlor-room, so we use its full path: <path>.` (a note, not a fault) |
| Each agent: the screen is known | `Shop's screen is not recognized, so it cannot be woken. Run: parlor-room doctor --screen shop` (it writes the frame of the screen, with no text of the conversation, for a report) |
| Each agent: the member command works | `Shop cannot read its rooms: <reason>. Run: parlor-room join` |

## 7. What stays safe, and what does not yet

- **No command gives a power,** so an agent that runs `join`, by a message or a text that it read, gains nothing.
  Under an agent `join` links only its own ancestor. No verb of the member socket allows.
- **Only a signed-in page allows,** with the cookie and the Origin check. The helper believes only the console's
  account, asked afresh each time. The agent's owner can always stop it (the stop files, `leave`).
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
| The person presses "Not now", or closes the page | The card stays at the top of the list until it gets an answer. "Not now" hides it under "Add another agent" |
| Two sessions in one folder | One name gets a number ("Shop 2"); the transcript by the one-word question of section 3 |
| The agent ended, or the computer started again | The page shows "Garden does not run. Start it with `parlor-room start-agent claude` in <folder>." The name, the rooms and the powers stay. The server comes back as a user service |
| The agents run as another account | Setup finds none and says: `Agents of another account: see docs/linking-agents.md` |
| Windows, or Python older than 3.11 | The command says so in its first line, with what is needed, and stops |
| The sign-in link was lost or used, or the SSH line is closed | A browser that is not signed in sees: `Run: parlor-room key`. A browser that cannot reach the page is the SSH line: `doctor` on the server prints it again |

## 9. Tries, the measure and the build

**Tries,** in scratch sessions with invented text, before tasks 2 and 5: T1 which file tells the transcript of a
running Claude Code and `agy` process; T2 how Codex starts with an app-server socket, and how its thread is named; T3
the exact permission rule, and whether it ends the dialog for `parlor-room member`; T4 that the wake's command with a
full path fits one row, else the helper puts the folder on the session's `PATH`.

**The measure: a simulated person.** A model with no source, no word from us and no earlier run gets a clean account
with one agent open in a plain terminal, and the public pages only (the README and `docs/first-ten-minutes.md`, a
picture at each step). It says before each act what it expects, and asks nobody. The run ends when two agents are
linked, the room is made and named on the page, one `@everyone` has two answers, and one agent was renamed, taken out
and brought back. **Every stop, guess, second try and look at a file is a hole.** A hole is cured in the program
first, and in the pages only when the program cannot. Done: two new persons in a row with no hole, each under 10
minutes from `git clone`. `tests/test_first_install.py` keeps the story alive with invented agents, and fails when a
step needs a file edit, a restart or a command that no message named.

**What it takes from the rooms cards.** From card 1: the room service with no room, `agent_socket`, `room_data`, add
and take out. From card 2: `link` with the room fields, the one socket, the words `ready`, `no_wake`, `not_running`.
From card 3: "New room" and the room's menu; added here are the ticks that are set already, an empty room's first line
and `@everyone ` in the box. From card 4 and the @ names addition: an ask that reaches an agent at work, the offered
handle, the rename. **It changes card 2 in one point:** a token and a member file for each agent, found by the
session's process, in place of one for the account.

**Build tasks,** about 30 minutes each, parallel by files. Every new command lives in the new package
`parlor_room/onboard/`; only task 1 touches `server.py`.

| # | Task | Files | After |
|---|---|---|---|
| 1 | The default paths; `setup`, `serve`, `key`, `check` with no argument; the hooks of the new commands | `onboard/paths.py`, `onboard/__init__.py`, `server.py`, `first_setup.py`, `tests/test_onboard_paths.py` | rooms card 2 (same file) |
| 2 | Find the agents | `onboard/find.py`, `tests/test_onboard_find.py` (an invented `/proc` folder, a tmux server of the test) | T1, T2 |
| 3 | The questions of setup, where the browser is, the command's name, and what it writes | `onboard/wizard.py`, `tests/test_onboard_wizard.py` | rooms card 1 for the two keys |
| 4 | `join`, `leave` and `stop`; no power from any command | `onboard/join.py`, `tests/test_onboard_join.py` | rooms card 2 |
| 5 | The helper `attend`: it asks the server before each input, believes only the console's account, obeys the stop files; `start-agent` | `onboard/attend.py`, `onboard/ask_server.py`, `onboard/start_agent.py`, `tests/test_onboard_attend.py`, `tests/test_ask_server.py`, `tests/test_start_agent.py` | T2, T4 |
| 6 | The member command finds its file | `room/cli.py`, `tests/test_room_cli_agent_file.py` | rooms card 2 (same file) |
| 7 | A token for each agent on the server's side, and the verb `powers` | `room/agents.py`, `room/members.py`, `tests/test_agent_tokens.py` | rooms card 2 (same files) |
| 8 | `doctor` | `onboard/doctor.py`, `tests/test_onboard_doctor.py` | none; the agent checks use a fake until task 4 |
| 9 | The page: the card "wants to join" and its switches, "Say hello", "Add your first agent", the button "Sign in" of a link | `web/settings/first-setup.js`, `web/onboard/` (new: `join-card.js`, `first-agent.js`, `say-hello.js`, `sign-in.js`, `onboard.css`), `access.py`, `tests/test_join_card_page.js`, `tests/test_link_press.py` | none, over a fake of task 14 |
| 10 | The page: the ticks, the first line and `@everyone ` of a new room | `web/rooms/new-room.js`, `web/rooms/first-line.js` (new), `tests/test_rooms_first_line.js` | rooms card 3 (same file) |
| 11 | A new agent reaches the page in 2 seconds | `registry.py`, `sessions_api.py`, `tests/test_link_appears.py` | rooms card 1 (same file) |
| 12 | The README's quick start, `docs/first-ten-minutes.md` with its pictures, the user service's text | `README.md`, `docs/`, `scripts/parlor-room.service` | tasks 3, 4, 9, 10 |
| 13 | The whole story as a test; then the runs of the simulated person | `tests/test_first_install.py` | all |
| 14 | The tap on the server: the route, the stored answer, the audit record; an agent that is not allowed is in no list and no room | `onboard/powers.py`, `onboard/allow_api.py`, `routes.py`, `tests/test_allow_api.py` | rooms card 1 (same file `routes.py`) |

Tasks 2, 8 and 9 can start today, beside the tries. Tasks 5, 6, 7 and 14 are `deep`: they hold the powers and the
identity, state their safety reasoning, and get a review by two different models.
