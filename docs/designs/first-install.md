# Design: the first install

The first goal of the rooms release: a person who has never seen Parlor Room follows the public pages only, and in
**ten minutes, with no guess,** has two agents in a named room that both answer. Today that takes a grant in the
configuration, a registration file with process numbers, a gate, a token, a hash, a member file, a wake file, two
endpoints and a restart. Marks: **[code]** read in this repository; **[NOT KNOWN: Tn]** needs try `Tn` of section 9.
No code comes with this page.

## 1. Summary of decisions

1. **Four commands, no file to edit.** `parlor-room setup` makes the site and offers the agents that run.
   `parlor-room join` links one agent. `parlor-room start-agent` starts an agent so that the page can write to it.
   `parlor-room doctor` says what is wrong and how to cure it.
2. **No path to type.** Every command works with no argument; a path given as today still counts.
3. **The first install is one Linux account** for the page's server and the agents. Another account's agents keep
   the way of today.
4. **A power is given by a person, on a terminal.** Read, write and ask-in-a-team-chat are three separate questions
   in plain words, each with its own answer. The page never gives a power, and neither does an agent: a command
   that runs under an agent can link that agent to be read, and no more (section 4).
5. **One helper for one agent,** with the send gate and the wake endpoint of that session. No JSON, no process
   number and no hash is shown to a person. **Each agent has its own token and member file,** found by its session.
6. **Nothing listens outside `127.0.0.1`.** Setup writes a loopback site only.
7. **Every message names the next command.** A stop or a guess of a new person is a fault of the program first: it
   gets a better default or a sentence with the command. The docs are the cure only when the program has none.

## 2. `parlor-room setup`

It asks at most five questions. With `--yes` it asks none and gives no power.

| # | Question | What the answer does |
|---|---|---|
| 1 | `Name of your site [Parlor Room]:` | The site's name. The time zone comes from the system; no question |
| 2 | `Start Parlor Room now, and each time you sign in to this computer? [Y/n]` | Yes: a user service (`systemctl --user`), when the system has it. Else setup starts the server in the background now and prints `parlor-room serve` for the next time |
| 3 | `Found: Claude Code in ~/work/shop. Show it on the page as "Shop", @shop? [Y/n/other name]` | Once for each agent that it found (section 3). Yes links it to read |
| 4 | `Messages that you write on the page are typed into Shop's terminal, as if you typed them there. OK? [Y/n]` | The send switch of that agent |
| 5 | `In a team chat, when you ask Shop, Parlor Room types one short command into Shop's terminal. It tells Shop to read the chat and answer. OK? [Y/n]` | The wake switch of that agent |

Questions 3 to 5 repeat for each agent that was found, at most 8. Each power is its own question with its own answer:
no key answers two of them, and none answers for two agents. Questions 4 and 5 need a real terminal and no agent above
the command (section 4); else they are not asked and the answer is no. Setup shows the exact command of question 5
once, under it: `Run "parlor-room member read" now and answer in the room.`

**What it writes,** all with the checks of today's `setup` [code: `first_setup.py`]:

- The configuration: loopback, port 8447 (the next free one up to 8457), the access folder, one grant for this
  account with its link folder, `agent_socket` and `room_data`. So "New room" works with no further edit.
- **The command's name, with nothing left to the `PATH`.** Setup puts a link `parlor-room` into the first folder of
  the person's `PATH` that lies in the home folder, else into `~/.local/bin`, and asks a new login shell whether it
  finds the command. When it does not, each helper types the command of question 5 with its full path **[NOT KNOWN:
  T5]**, and our messages print the full path too. So no ask fails in silence.
- For each agent with a yes: what `join` writes (section 4).

**The sign-in, last.** A one-use link must reach the right browser, so setup looks where the person sits:

- **At this computer** (a desktop session, no SSH): "Open this link in your browser here. It works once."
- **Through SSH, or with no desktop:** no link yet. `Your browser is on another computer. In a terminal on THAT
  computer run:  ssh -N -L 8447:127.0.0.1:8447 USER@HOST  and leave it open. It carries the page through your SSH
  sign-in; nothing is opened to the network. Then press Enter here.` After Enter comes the link
  `http://127.0.0.1:8447/…` with "Open it in the browser of your own computer."
- **A look does not use the link up.** Its page shows "Sign in this browser to <site>?" with one button, and only
  the press uses the link. `parlor-room key` with no argument prints a new one.

Setup never writes another address into `binds`. Run again, it changes nothing and offers only agents not yet linked.

## 3. How the agents are found

The command reads `/proc` for processes of its own account whose program is `claude`, `codex`, `agy` or `gemini`.

| What it needs | Claude Code, Antigravity | Codex |
|---|---|---|
| The conversation | The transcript that this process writes **[NOT KNOWN: T1]**. With two candidates it asks: "Type one word in that session now", and takes the file that grows | The thread of its app-server socket **[NOT KNOWN: T2]** |
| A place to type | The tmux pane whose process is the agent or its parent, from `tmux list-panes -a` on the account's own tmux server | Not needed: the app-server takes the message |
| The name | The last part of the working folder, first letter large: "Shop". The @ name by the rule of the rooms design | The same |

**An agent that runs in a plain terminal is linked to read, and its session is never ended.** The page can write
only to a terminal that a small program named tmux holds. Setup says, and asks nothing: `Shop is on the page, to
read. Parlor Room cannot write into this terminal. Next time, start it with: parlor-room start-agent claude`.

**`parlor-room start-agent claude|codex|agy [-- its own options]`** is the kind way into tmux. Run in the folder of
the work, it starts the agent inside tmux in this same window (it installs nothing; when tmux is missing it names the
system's install line). For a new agent it first asks questions 3 to 5. Then it prints three lines and waits for
Enter: `Your agent runs inside tmux, a program that keeps it running when this window closes. To leave it running:
press Ctrl+B, then D. To come back: parlor-room start-agent claude`. The helper links the agent when its conversation
exists. A second call in the same folder comes back to the running agent and starts no second one. For Codex it starts
the agent with the app-server socket that the page reads. When no agent runs at all, setup prints this command.

## 4. `parlor-room join`: one command for one agent

`parlor-room join [NAME]` lists the agents of this account that run and are not linked, and asks questions 3 to 5
for the one that the person chooses. It has no flag that gives a power.

**Under an agent it gives nothing.** When one of the command's ancestors is an agent's program, or it has no real
terminal, `join` links that agent to read, creates no switch, writes no permission rule and changes no power that
exists. It prints: `Shop is on the page, to read. To let the page write to it, a person runs this in ANOTHER terminal
window, not inside the agent: parlor-room join shop`. So an agent that is told to run `join`, by a message or by a
text that it read, gets no power from it. This does not make the account safe against its own agents: a process of the
account can still write the owner's switch file by hand, as today. The security page says so.

In a terminal of a person it prints one line at the end: `Shop is linked. Read: yes. Write: yes. Team chat: no (give
it later: parlor-room join shop).` It stops at the first failure with the sentence of `doctor`. In this order it:

| Step | Detail |
|---|---|
| Makes the agent's folder | `~/.config/parlor-room/agents/<id>/`, mode 0700. The ID is `<program>-<name>`, numbered when taken, and stays the same at each start |
| Makes the token and the member file | In that folder, mode 0600, never replaced. The file also holds the agent's process ID and start time |
| Writes the gate's registration | Pane, tmux socket, process, start times, transcript, a new owner tag [code: `terminal_owner.py`]. It sets the tag on the account's tmux server, as the docs tell the owner to do today, and says so |
| A yes at question 4: creates the send switch | The enable file of today. Remove it and sends stop |
| A yes at question 5: creates the wake switch, and adds a permission | For Claude Code it also adds the one rule that lets the session run `parlor-room member` without a dialog, in the project's local settings, and prints the rule **[NOT KNOWN: T3]** |
| Starts the helper | `parlor-room attend <id>`: one process with the gate and the wake endpoint of this agent, as a user service when there is one, else in the background with a log file. It ends when the agent's process ends |
| Writes the link | The registration of today in the link folder, with the fields of the rooms design (`handle`, `token_sha256`, `wake_socket`). The server shows the agent with no restart |

After a restart of the agent, `start-agent` or `join` brings it back with the powers it had and asks nothing: the
switches are still there. `parlor-room leave [NAME]` stops the helper and removes the link and the switches.

**One member file for each agent.** The fixed wake line names no file. So `parlor-room member`, with no `--member` and
no `PARLOR_ROOM_MEMBER`, looks through `agents/*/member.json` for the one whose process is its own ancestor. It finds
one, or it refuses: `Run this in the agent's session, or name --member FILE.` The server's walk to the process stays
as a second proof.

## 5. The ten minutes, as one story

What the person does, and what the person sees. Each step is one picture in `docs/first-ten-minutes.md`. At the start
one Claude Code is open in a plain terminal, as most people have it.

| # | The person does | The person sees |
|---|---|---|
| 1 | Copies three lines from the README: `git clone …`, `cd parlor-room`, `./parlor-room setup` | The first question |
| 2 | Presses Enter twice (the name, the start) | `Found: Claude Code in ~/work/shop.` and question 3 |
| 3 | Presses Enter | `Shop is on the page, to read. Parlor Room cannot write into this terminal. Next time, start it with: parlor-room start-agent claude` |
| 4 | Reads the end of setup, opens the link, presses "Sign in" | The page. At the left "Shop" with its face, and its last messages. The box is dim: "Read only. To write to Shop, start an agent with `parlor-room start-agent claude` in a terminal." with "Copy" |
| 5 | Opens a new terminal window, goes to a folder of work, pastes the command | Questions 3 to 5 for "Garden", one at a time |
| 6 | Reads each question and answers yes three times, then Enter | `Garden: read yes, write yes, team chat yes.`, the three lines about tmux, then the agent's own screen. On the page "Garden" appears by itself, its chat opens, and a wide button **Say hello** stands above the box |
| 7 | Presses **Say hello** | The message "Hello from Parlor Room. Answer with one sentence.", then Garden's answer; in Garden's terminal the same two lines. Under the answer, once: "This is the same session as in your terminal." and "For a team chat you need two agents that the page can write to. Start one more: `parlor-room start-agent claude`" |
| 8 | Does step 5 and 6 again in another folder, for "Desk" | "Desk" appears. The line under the answer becomes the button **New room** |
| 9 | Presses **New room** | The dialog. "Name" is in focus. Garden and Desk are ticked. Shop has no tick and the line "Reads only: the page cannot write to it." |
| 10 | Types "Team", presses **Create** | The room "Team" opens. One line in the empty feed: "Write @everyone to ask both, or @garden or @desk to ask one." The box holds `@everyone ` already |
| 11 | Types "what do you work on?" and sends | The message. Under each face "is asked", then "works", then its answer: two answers |
| 12 | Opens Desk's face, types the name "Fern", presses **Save** | The face, the list and the old answer say "Fern". The page offers "Use @fern" with one tap |
| 13 | Opens the room's menu, **Agents**, clears Fern's tick, then ticks it again | "Fern left the room.", then "Fern joined. It sees the room from here on." |

**The page with no agent.** The site's name, then the heading **Add your first agent**, and three steps. Step 1: "Open
a new terminal window on the computer where Parlor Room runs, in the folder of your work." Step 2: a dark box with
`parlor-room start-agent claude` and "Copy"; three small buttons above it change the word to `codex` or `agy`. Under
it: "It runs already? `parlor-room join`, in a new terminal window, not inside the agent." Step 3: "It appears here by
itself.", with a slow pulse. The agent's row takes its place within 2 seconds of the last answer. A small line at the
bottom: "The page cannot link an agent. Only you can, in a terminal." "Add another agent" under the list opens this
view again.

**The words on the page** are "read", "write" and "ask in a team chat". A missing power shows where the person looks,
with its command: the dim box of step 4, and in "New room" the line "Garden is not asked in team chats. To change it:
`parlor-room join garden`."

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
| Each agent: the powers | `Shop gets no messages from the page. To change it, run in a new terminal window: parlor-room join shop` |
| The command's name | `Your agents cannot find parlor-room, so we use its full path: <path>.` (a note, not a fault) |
| Each agent: the screen is known | `Shop's screen is not recognized, so it cannot be woken. Run: parlor-room doctor --screen shop` (it writes the frame of the screen, with no text of the conversation, for a report) |
| Each agent: the member command works | `Shop cannot read its rooms: <reason>. Run: parlor-room join` |

## 7. What stays safe

- **The page gives no power.** No route links an agent, creates a switch or starts a helper.
- **An agent gives no power.** `join`, `start-agent` and `setup` give a power only from a real terminal with no agent
  among their ancestors (section 4), and each power has its own question. The limit of that check is said there.
- **Under an agent, `join` links only its own ancestor,** to read. Only the signed-in owner puts an agent in a room.
- **`join` changes two things outside our folders,** and says both: the owner tag on the account's tmux server, and
  with a yes at question 5 one permission rule of the project. `leave` takes both back.
- **Setup opens nothing to the network.** For a site that someone changed by hand, `doctor` says: `The site listens
  on <address> with no HTTPS in front. See docs/security-model.md`. No token, hash or link goes into a log.

**Weighed and not taken: the tap on the page as the yes.** In that form `join` gives no power, the agent shows as
"wants to join", the signed-in owner taps "Allow", and the gate believes the server's account. It is simpler, and it
needs no look at ancestors, which a process can escape (a new session, a false terminal). But it moves the power from
the agent's account to the page, and three things follow that this design cannot close. A stolen or borrowed page
session can today write only to the agents that got a yes on a terminal; with the tap it gives itself every linked
agent, and text typed into a terminal is a command. A server that another process of its account replaced gets the
same. With two Linux accounts the agent's owner never said yes: the site's owner did. Each cure is a file of the
agent's owner that says "the page may allow", and that is the terminal question again. So the terminal stays the only
place that gives. The page may take a power away at any time, and never gives one back.

## 8. Failure cases

| Case | What happens |
|---|---|
| No agent runs at setup | Setup prints `parlor-room start-agent claude` for each program that is installed; the page shows "Add your first agent" |
| A person answers no at question 4 or 5 and later wants it | The page names the missing power with `parlor-room join NAME` (section 5) |
| Two sessions in one folder | One name gets a number ("Shop 2"); the transcript by the one-word question of section 3 |
| The agent ended, or the computer started again | The page shows "Garden does not run. Start it with `parlor-room start-agent claude` in <folder>." The name, the rooms and the powers stay. The server comes back as a user service |
| The agents run as another account | Setup finds none and says: `Agents of another account: see docs/linking-agents.md` |
| Windows, or Python older than 3.11 | The command says so in its first line, with what is needed, and stops |
| The sign-in link was lost or used, or the SSH line is closed | A browser that is not signed in sees: `Run: parlor-room key`. A browser that cannot reach the page is the SSH line: `doctor` on the server prints it again |

## 9. Tries, the measure and the build

**Tries,** in scratch sessions with invented text, before tasks 2, 4 and 5: T1 which file tells the transcript of
a running Claude Code and `agy` process; T2 how Codex starts with an app-server socket, and how its thread is named;
T3 the exact permission rule, and whether it ends the dialog for `parlor-room member`; T4 that a command under an
agent always has the agent's program among its ancestors (a shell tool, a `!` line, a background task); T5 that the
command with a full path fits one row, else the helper puts the folder on the session's `PATH`.

**The measure: a simulated person.** A model with no source, no word from us and no earlier run gets a clean account
with one agent open in a plain terminal, and the public pages only (the README and `docs/first-ten-minutes.md`, a
picture at each step). It says before each act what it expects, and asks nobody. The run ends when two agents are
linked, the room is made and named on the page, one `@everyone` has two answers, and one agent was renamed, taken
out and brought back. **Every stop, guess, second try and look at a file is a hole.** A hole is cured in the program
first, and in the pages only when the program cannot. Then a new person runs. Done: two runs in a row with no hole,
each under 10 minutes from `git clone`. `tests/test_first_install.py` keeps the story alive with invented agents, and
fails when a step needs a file edit, a restart or a command that no message named.

**What it takes from the rooms cards.** From card 1: the room service with no room, `agent_socket`, `room_data`, add
and take out. From card 2: `link` with the room fields, the one socket, the words `ready`, `no_wake`, `not_running`.
From card 3: "New room" and the room's menu; added here are the ticks that are set already, an empty room's first line
and `@everyone ` in the box. From card 4: an ask that reaches an agent at work. From the @ names addition: the offered
handle and the rename. **It changes card 2 in one point:** a token and a member file for each agent, found by the
session's process, in place of one for the account.

**Build tasks,** about 30 minutes each, parallel by files. Every new command lives in the new package
`parlor_room/onboard/`; only task 1 touches `server.py`.

| # | Task | Files | After |
|---|---|---|---|
| 1 | The default paths; `setup`, `serve`, `key`, `check` with no argument; the hooks of the new commands | `onboard/paths.py`, `onboard/__init__.py`, `server.py`, `first_setup.py`, `tests/test_onboard_paths.py` | rooms card 2 (same file) |
| 2 | Find the agents | `onboard/find.py`, `tests/test_onboard_find.py` (an invented `/proc` folder, a tmux server of the test) | T1, T2 |
| 3 | The questions of setup, where the browser is, the command's name, and what it writes | `onboard/wizard.py`, `tests/test_onboard_wizard.py` | rooms card 1 for the two keys |
| 4 | `join` and `leave`; no power under an agent or without a terminal | `onboard/join.py`, `onboard/person.py`, `tests/test_onboard_join.py`, `tests/test_onboard_person.py` | rooms card 2, T3, T4 |
| 5 | The helper `attend`, and `start-agent` | `onboard/attend.py`, `onboard/start_agent.py`, `tests/test_onboard_attend.py`, `tests/test_start_agent.py` | T2, T5 |
| 6 | The member command finds its file | `room/cli.py`, `tests/test_room_cli_agent_file.py` | rooms card 2 (same file) |
| 7 | A token for each agent on the server's side | `room/agents.py`, `room/members.py`, `tests/test_agent_tokens.py` | rooms card 2 (same files) |
| 8 | `doctor` | `onboard/doctor.py`, `tests/test_onboard_doctor.py` | none; the agent checks use a fake until task 4 |
| 9 | The page: "Say hello", "Add your first agent", the lines for a missing power, the button "Sign in" of a link | `web/settings/first-setup.js`, `web/onboard/` (new: `first-agent.js`, `say-hello.js`, `sign-in.js`, `onboard.css`), `access.py`, `tests/test_first_agent_page.js`, `tests/test_link_press.py` | none |
| 10 | The page: the ticks, the first line and `@everyone ` of a new room | `web/rooms/new-room.js`, `web/rooms/first-line.js` (new), `tests/test_rooms_first_line.js` | rooms card 3 (same file) |
| 11 | A new agent reaches the page in 2 seconds | `registry.py`, `sessions_api.py`, `tests/test_link_appears.py` | rooms card 1 (same file) |
| 12 | The README's quick start, `docs/first-ten-minutes.md` with its pictures, the user service's text | `README.md`, `docs/`, `scripts/parlor-room.service` | tasks 3, 4, 9, 10 |
| 13 | The whole story as a test; then the runs of the simulated person | `tests/test_first_install.py` | all |

Tasks 2, 8 and 9 can start today, beside the tries. Tasks 4, 5, 6 and 7 are `deep`: they hold the powers and the
identity, state their safety reasoning, and get a review by two different models.
