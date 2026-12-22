# Design: the first install

The first goal of the rooms release: a person who has never seen Parlor Room follows the public pages only, and in
**ten minutes, with no guess,** has two agents in a named room that both answer. Today that takes a grant in the
configuration, a registration file with process numbers, a gate, a token, a hash, a member file, a wake file, two
endpoints and a restart. Marks: **[code]** read in this repository; **[NOT KNOWN: Tn]** needs try `Tn` of section 9.
No code comes with this page.

## 1. Summary of decisions

1. **Three commands, no file to edit.** `parlor-room setup` makes the site and offers the agents that run.
   `parlor-room join` links one agent, in one step. `parlor-room doctor` says what is wrong and how to cure it.
2. **No path to type.** Every command works with no argument. The site lives in `~/.config/parlor-room/`, its data in
   `~/.local/state/parlor-room/`. A path given as today still counts.
3. **The first install is one Linux account** that runs both the page's server and the agents. Agents of another
   account keep the way of today (a grant, then `join --site FOLDER`).
4. **A power is given on the terminal, by the agent's owner.** The page shows a command and never gives a power. Read,
   send and wake are three separate yeses, and each is a file of the owner that the owner can remove.
5. **One helper for one agent.** `join` starts it; it holds the send gate and the wake endpoint of that session and ends
   with it. No JSON, no process number and no hash is shown to a person.
6. **Each agent has its own token and its own member file.** The member command finds its file by its own session.
7. **Nothing listens outside `127.0.0.1`.** Setup writes a loopback site only. For a phone it prints a line that
   keeps it so.
8. **Every message names the next command.** A stop or a guess of a new person is a fault of the program first: it
   gets a better default or a sentence with the command. The text of the docs is the cure only when the program has none.

## 2. `parlor-room setup`

It asks at most five questions. Enter takes the answer in brackets. With `--yes` it asks none and gives no power.

| # | Question | What the answer does |
|---|---|---|
| 1 | `Name of your site [Parlor Room]:` | The site's name. The time zone comes from the system; no question |
| 2 | `Start Parlor Room now, and at each login? [Y/n]` | Yes: a user service (`systemctl --user`), when the system has it. Else setup starts the server in the background now and prints `parlor-room serve` for the next time |
| 3 | `Found: Claude Code in ~/work/shop. Link it as "Shop", @shop? [Y/n/other name]` | Once for each agent that it found (section 3). Yes links it to read |
| 4 | `May the page type your messages into Shop? Without it you can only read. [Y/n]` | The send switch of that agent |
| 5 | `May a room wake Shop with one fixed line? Without it Shop answers only when you ask it in its terminal. [Y/n]` | The wake switch of that agent |

Questions 3 to 5 repeat for each agent that was found, at most 8; `a` at question 3 takes the same answers for all.
Each answer is typed by the owner on the owner's terminal, so the default "yes" is still the owner's yes.

**What it writes,** all with the checks of today's `setup` [code: `first_setup.py`]:

- The configuration: loopback, port 8447 (the next free one up to 8457 when it is taken), the access folder, one grant
  for this account with its link folder, `agent_socket` and `room_data`. So the rooms service runs from the first
  start, and "New room" works with no further edit.
- A link `~/.local/bin/parlor-room` to the checkout's command, when no `parlor-room` is on the `PATH`. The fixed wake
  line needs the command by this name. When `~/.local/bin` is not on the `PATH`, the helper gives the agent's wake a
  full path instead **[NOT KNOWN: T5]**, so the person has nothing to do.
- For each agent with a yes: what `join` writes (section 4).

**What it prints last:** the one-use sign-in link, "Open it in this computer's browser. It works once.", and for a
phone `ssh -L 8447:127.0.0.1:8447 USER@HOST`. Setup never writes another address into `binds`. Run again, it changes
nothing that exists, offers only agents that are not linked, and prints a new link only with `--new-link`.

## 3. How the agents are found

The command reads `/proc` for processes of its own account whose program is `claude`, `codex`, `agy` or `gemini`.
It never reads another account's process and never asks for more rights.

| What it needs | Claude Code, Antigravity | Codex |
|---|---|---|
| The conversation | The transcript that this process writes **[NOT KNOWN: T1]**. With two candidates it asks: "Type one word in that session now", and takes the file that grows | The thread of its app-server socket **[NOT KNOWN: T2]** |
| A place to type | The tmux pane whose process is the agent or its parent, from `tmux list-panes -a` on the account's own tmux server | Not needed: the app-server takes the message |
| The name | The last part of the working folder, first letter large: "Shop". The @ name by the rule of the rooms design | The same |

**An agent outside tmux can be read and not written to.** Setup says so in one sentence with the cure:
`Shop runs outside tmux. To write to it from the page, close it and run: tmux new -s shop 'claude --continue'`.
Then it asks: `Done? Press Enter and I look again. [Enter/skip]`. A Codex with no app-server socket gets, in the same
form, the one line that starts it with one. When no agent runs at all, setup prints the same line for each program
that is installed, and looks again after Enter.

## 4. `parlor-room join`: one command for one agent

```
parlor-room join [--send] [--wake] [--name NAME] [--handle NAME]
```

- **In a shell of the agent's account,** it lists the agents that are not linked and asks questions 3 to 5.
- **In the agent's own terminal** (Claude Code and Antigravity run a line that starts with `!`), it takes the agent
  that is its own ancestor and the tmux pane of its environment **[NOT KNOWN: T4]**. Nothing is guessed. No question
  can be asked there, so the flags are the yeses: the owner types `--send` and `--wake`, or leaves them out.

It prints one line: `Shop is linked. Read: yes. Send: yes. Wake: no (give it later: parlor-room join --wake).`
It stops at the first failure with the sentence of `doctor`. In this order it:

| Step | Detail |
|---|---|
| Makes the agent's folder | `~/.config/parlor-room/agents/<id>/`, mode 0700. The ID is `<program>-<name>`, numbered when taken, and stays the same at each start |
| Makes the token and the member file | In that folder, mode 0600, never replaced. The file also holds the agent's process ID and start time |
| Writes the gate's registration | Pane, tmux socket, process, start times, transcript, a new owner tag [code: `terminal_owner.py`]. It sets the tag on the account's tmux server, as the docs tell the owner to do today, and says so |
| `--send`: creates the send switch | The enable file of today. Remove it and sends stop |
| `--wake`: creates the wake switch, and adds a permission | For Claude Code it also adds the one rule that lets the session run `parlor-room member` without a dialog, in the project's local settings, and prints the rule **[NOT KNOWN: T3]** |
| Starts the helper | `parlor-room attend <id>`: one process with the gate and the wake endpoint of this agent, as a user service when there is one, else in the background with a log file. It ends when the agent's process ends |
| Writes the link | The registration of today in the link folder, with the fields of the rooms design (`handle`, `token_sha256`, `wake_socket`). The server shows the agent with no restart |

After a restart of the agent the same command, with no flag, brings it back with the powers it had: the switches are
still there. `parlor-room leave [ID]` stops the helper and removes the link and the switches.

**One member file for each agent.** The fixed wake line names no file. So `parlor-room member`, with no `--member`
and no `PARLOR_ROOM_MEMBER`, looks through `agents/*/member.json` for the one whose process is its own ancestor. It
finds one, or it refuses: `Run this in the agent's session, or name --member FILE.` Two agents of one account so
have two tokens; the server's walk to the process stays as a second proof.

## 5. The ten minutes, as one story

What the person does, and what the person sees. Each step is one picture in `docs/first-ten-minutes.md`. Two agents
run before the start, each in a tmux window: the page says so in its first lines, with the two lines that start them.

| # | The person does | The person sees |
|---|---|---|
| 1 | Copies three lines from the README: `git clone …`, `cd parlor-room`, `./parlor-room setup` | The first question, with its answer in brackets |
| 2 | Presses Enter twice (the name, the start) | `Found 2 agents.` Then a short block: "Claude Code", the folder `~/work/shop`, `Link it as "Shop", @shop? [Y/n/other name]` |
| 3 | Presses Enter three times for Shop, three times for the second agent | After each agent one line: `Shop is linked. Read: yes. Send: yes. Wake: yes.` |
| 4 | Reads the end of setup | A box: "Parlor Room runs." The link, alone on its line. "Open it in this computer's browser. It works once." |
| 5 | Opens the link | The page. At the left "Shop" and "Garden" with their faces. Shop's chat is open with the last messages of its session. Above the message box a wide button **Say hello** |
| 6 | Presses **Say hello** | The message "Hello from Parlor Room. Answer with one sentence.", then Shop's answer. In the terminal of Shop the same two lines. Under the answer, once: "This is the same session as in your terminal." and the button **New room** |
| 7 | Presses **New room** | The dialog. The field "Name" is in focus. Both agents are ticked already |
| 8 | Types "Team", presses **Create** | The room "Team" opens. One line in the empty feed: "Write @everyone to ask both, or @shop or @garden to ask one." The box holds `@everyone ` already |
| 9 | Types "what do you work on?" and sends | The message. Under each agent's face "is woken", then "works", then its answer: two answers |
| 10 | Opens Garden's face, types the name "Fern", presses **Save** | The face, the list and the old answers say "Fern". The page offers "Use @fern" with one tap |
| 11 | Opens the room's menu, **Agents**, clears Fern's tick | "Fern left the room." in the feed; one face in the head |
| 12 | Ticks Fern again | "Fern joined. It sees the room from here on." The sentence of the rooms design says to ask again |

**The page with no agent** (the person said no at question 3, or no agent ran). The site's name, then the heading
**Add your first agent**. Step 1: "Open the terminal where your agent runs." Step 2: a dark box with the command and
a button "Copy". Two tick boxes over the box change the text of the command only: "It may get my messages" adds
`--send`, "A room may wake it" adds `--wake`; both start ticked. For Claude Code and Antigravity the text starts with
`! `; a small switch "I use a shell" takes the `! ` away. Step 3: "It appears here by itself.", with a slow pulse.
Within 2 seconds of the command the agent's row takes the place of the pulse, and its chat opens with **Say hello**.
A small line at the bottom: "The page cannot link an agent. Only the command in its terminal can." Under a list with
agents, the link "Add another agent" opens this view again.

**A link without a power** shows what is missing where the person looks: a chat without send has a dim box and the
line "Read only. To write to it, run `parlor-room join --send` in its terminal." An agent without wake is `no_wake`
in "New room", with the line of the rooms design and the same form of command.

## 6. `parlor-room doctor`

It prints one line for each check: `ok`, or one sentence that names the fault and the command that cures it. It
changes nothing, sends nothing and wakes nothing. The exit status is 0 when all are ok. `setup`, `join` and the
page's link "Something does not work?" use the same sentences. It checks the site and each agent of this account.

| Check | The sentence when it fails |
|---|---|
| A configuration exists and is valid | `No site yet. Run: parlor-room setup` |
| The server runs and answers on its port | `Parlor Room does not run. Run: parlor-room serve` (or the `systemctl --user` line) |
| The port is free or ours | `Port 8447 belongs to another program. Run: parlor-room setup --port 8448` |
| A device is signed in | `No browser is signed in. Run: parlor-room key` |
| `parlor-room` is on the `PATH` | `Your agents cannot find the command. Run: ln -s … ~/.local/bin/parlor-room` |
| The folders are private | `<folder> can be read by others. Run: chmod 700 <folder>` |
| Each agent: its process is alive, and the helper runs for it | `Shop was started again. Run: parlor-room join` in its terminal |
| Each agent: it has a tmux pane | `Shop runs outside tmux, so the page can only read it. Close it and run: tmux new -s shop '…'` |
| Each agent: the switches | `Shop takes no messages from the page. Run: parlor-room join --send` (the same for `--wake`) |
| Each agent: the screen is known | `Shop's screen is not recognized, so it cannot be woken. Run: parlor-room doctor --screen shop` (it writes the frame of the screen, with no text of the conversation, for a report) |
| Each agent: the member command works | `Shop cannot read its rooms: <reason>. Run: parlor-room join` |
| The room service runs | `Rooms are off: <folder> is not private. Run: chmod 700 <folder>` |

## 7. What stays safe

- **The page gives no power.** No route links an agent, creates a switch or starts a helper. The tick boxes of the
  empty page change text in the browser only.
- **Any process of the account can run `join`,** an agent too: it could give itself the send and the wake of its own
  session. That is so today, because the switches are plain files of the account. The account is the boundary. A room
  still takes an agent only by the tick of the signed-in owner of the site.
- **In a session, `join` links only its own ancestor,** so a message of a room cannot make an agent link a neighbor.
- **`join` changes two things outside our folders,** and says both: the owner tag on the account's tmux server, and
  with `--wake` one permission rule of the project. `leave` takes both back.
- **Setup opens nothing to the network.** For a site that someone changed by hand, `doctor` says:
  `The site listens on <address> with no HTTPS in front. See docs/security-model.md`.
- No token, hash or one-use link goes into a log, the page or `doctor`'s lines. The sign-in link is printed once, on
  the terminal that asked.

## 8. Failure cases

| Case | What happens |
|---|---|
| No agent runs at setup, or one runs outside tmux | The line that starts it, then "Press Enter and I look again" (section 3). With "skip" the page shows "Add your first agent" |
| Two sessions in one folder | One name gets a number ("Shop 2"); the transcript by the one-word question of section 3 |
| The agent is started again | The helper ended with it. The page shows "Its session is not running. Run `parlor-room join` in its terminal." The name, the rooms and the powers stay |
| The computer starts again | The server comes back as a user service; each agent after its own `join` |
| An old checkout's `parlor-room` is first on the `PATH` | `doctor` and `join` compare versions with the server and name the path |
| The agents run as another account | Setup finds none and says: `Agents of another account: see docs/linking-agents.md` |
| A second person of the team | Each person has an own site. One site for a team needs roles, a later release |
| Windows, or Python older than 3.11 | The command says so in its first line, with what is needed, and stops |
| The sign-in link was lost or used | The page for a device that is not signed in says: `Run: parlor-room key`. That command, with no argument, prints a new link |

## 9. Tries, the measure and the build

**Tries,** in scratch sessions with invented text, before tasks 2 and 4 start:
T1 which file tells the transcript of a running Claude Code and `agy` process; T2 how a running Codex names its
app-server socket and thread; T3 the exact permission rule, and whether a rule in the project's local settings ends
the dialog for `parlor-room member`; T4 that `!` in Claude Code and `agy` gives the command the pane's environment;
T5 that a wake line with a full path still fits one row, or the helper must put the folder on the session's `PATH`.

**The measure: a simulated person.** A model that has no source, no word from us and no earlier run gets a clean
account with two scratch agents and the public pages (the README and `docs/first-ten-minutes.md`, with a picture at
each step). It says before each act what it expects, and may ask nobody. The run ends when two agents are linked,
the room is made and named on the page, one `@everyone` has two answers, and one agent was renamed, taken out and
brought back. **Every stop, guess, second try and look at a file is a hole.** A hole is cured in the program first
(a default, a sentence with the next command), and in the pages only when the program cannot. Then a new person, who
has seen nothing, runs again. Done means: two runs in a row with no hole, each under 10 minutes on the clock from
`git clone`. The budget: 1 minute for the README, 2 for setup, 1 for the sign-in and "Say hello", 2 for the room and
the ask, 2 for rename, take out and bring back, 2 spare. A test, `tests/test_first_install.py`, keeps the same story
alive with invented agents, and fails when a step needs a file edit, a restart or a command that no message named.

**What it takes from the rooms cards.** From card 1: the room service that starts with no room, `agent_socket`,
`room_data`, add and take out. From card 2: `link` with the room fields, the one socket, the words `ready`, `no_wake`,
`not_running`. From card 3: "New room" and the room's menu; this design adds the ticks that are set already, the
first line of an empty room and the `@everyone ` in the box. From card 4: an ask that reaches an agent at work. From
the @ names addition: the offered handle and the rename. **It changes card 2 in one point:** a token and a member
file for each agent, found by the session's process, in place of one for the account.

**Build tasks,** about 30 minutes each, parallel by files. Every new command lives in the new package
`parlor_room/onboard/`; only task 1 touches `server.py`.

| # | Task | Files | After |
|---|---|---|---|
| 1 | The default paths; `setup`, `serve`, `key`, `check` with no argument; the hooks of the new commands | `onboard/paths.py`, `onboard/__init__.py`, `server.py`, `first_setup.py`, `tests/test_onboard_paths.py` | rooms card 2 (same file) |
| 2 | Find the agents | `onboard/find.py`, `tests/test_onboard_find.py` (an invented `/proc` folder, a tmux server of the test) | T1, T2 |
| 3 | The questions of setup and what it writes | `onboard/wizard.py`, `tests/test_onboard_wizard.py` | rooms card 1 for the two keys |
| 4 | `join` and `leave` | `onboard/join.py`, `tests/test_onboard_join.py` | rooms card 2, T3, T4 |
| 5 | The helper `attend` | `onboard/attend.py`, `tests/test_onboard_attend.py` | T5 |
| 6 | The member command finds its file | `room/cli.py`, `tests/test_room_cli_agent_file.py` | rooms card 2 (same file) |
| 7 | A token for each agent on the server's side | `room/agents.py`, `room/members.py`, `tests/test_agent_tokens.py` | rooms card 2 (same files) |
| 8 | `doctor` | `onboard/doctor.py`, `tests/test_onboard_doctor.py` | none; the agent checks use a fake until task 4 |
| 9 | The page: "Say hello", "Add your first agent", the lines for a missing power | `web/settings/first-setup.js`, `web/onboard/` (new: `first-agent.js`, `say-hello.js`, `onboard.css`), `tests/test_first_agent_page.js` | none |
| 10 | The page: the ticks, the first line and `@everyone ` of a new room | `web/rooms/new-room.js`, `web/rooms/first-line.js` (new), `tests/test_rooms_first_line.js` | rooms card 3 (same file) |
| 11 | A new agent reaches the page in 2 seconds | `registry.py`, `sessions_api.py`, `tests/test_link_appears.py` | rooms card 1 (same file) |
| 12 | The README's quick start, `docs/first-ten-minutes.md` with its pictures, the user service's text | `README.md`, `docs/`, `scripts/parlor-room.service` | tasks 3, 4, 9, 10 |
| 13 | The whole story as a test; then the runs of the simulated person | `tests/test_first_install.py` | all |

Tasks 2, 5, 8 and 9 can start today, beside the tries. Tasks 4, 6 and 7 are `deep`: they hold the powers and the
identity, state their safety reasoning, and get a review by two different models.
