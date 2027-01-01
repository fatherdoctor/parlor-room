# Stop in a one-on-one chat

The owner asked for it: no voice button in a chat, and a Stop button while an agent works and nothing is typed (blank text is nothing). Marks:
**[code]** read in this repository at v0.2.1; **[NOT KNOWN: Sn]** needs step Sn of section 6. No code comes with this page.

## 1. What the person sees

| The agent | The box | The one round button at the right |
|---|---|---|
| works, and can be stopped | empty | Stop: a square |
| works | has text | the arrow; Send goes into the running turn |
| idle, or works and cannot be stopped | empty | a gray arrow |
| idle | has text | the arrow |

- The voice button goes. A room has no Stop.
- After a press: "Stopping…". Then "Stopped." only when the gate answered `pressed` and the turn is gone; "The turn ended." when it
  was over before the key; or "Could not stop:" with the reason. A second press for one turn does nothing.
- **A send that is tapped twice must not become a Stop.** After a send the box is empty and the agent works, so Stop
  comes to the place under the finger. Stop takes a press only when it began at least one second **since Stop became the button**; an
  earlier press does nothing, and a new one is needed. Enter in an empty box never stops.

## 2. What exists today [code]

- **Codex has Stop, on the page too.** The bridge gives a token for the running turn, `sessions.read` passes `active` and
  `stop`, `sessions_api.control` takes `stop`, and `renderTurnControls` shows a separate button beside Voice. It calls
  `turn/interrupt` with the turn's ID. It needs the owner's send switch. Only its place on the page changes.
- **Claude and Gemini answer `unsupported`,** because Escape names no turn. Their gates know the turn: the ID of the last
  prompt in the transcript (`current_turn`), given in `status()` while the screen is `busy`. The adapter drops it.
- The gate's look: `classify_terminal` says `draft` before it looks for a turn, so a working screen with text in its prompt
  is `draft`, not `busy`. `dialog` comes before both, for the words that it knows.
- **`busy` alone does not prove an empty prompt.** With the cursor on no prompt row (a pager, a question, an unknown menu) the
  word is `busy` too when a turn marker is drawn (`terminal_readiness.py`, lines 167, 176 and 186).

## 3. What each gate can prove

| Question | Codex | Claude and Gemini |
|---|---|---|
| Which turn stops? | The one with this ID, or none | The one that runs at the key press. That it is the shown one is proved up to the last look |
| Is a menu open? | Not relevant | Known words, and the empty prompt row with its rule line. A menu that leaves both in place with the cursor there, and has no known word, is not seen |
| Did it stop? | The turn's state | The screen turns idle; Claude also writes "[Request interrupted by user]" |
| Can it act twice? | No: the ID is used up | Only by the rule of section 4, point 5 |

## 4. The key press (Claude, and Antigravity CLI without the question of step 2 and the Ctrl+U of step 6)

The request names the transcript, the owner generation and the turn that the page showed. Under `input_lock`:

1. The owner's switch is on, the pane, the program and the process are the registered ones, as for a send.
2. One look at the screen. Escape is allowed on two screens, and every other screen refuses:
   - **A turn at work:** the reason is `busy`, **and** the cursor stands on a prompt row that is exactly an empty prompt, with
     a rule line under it. A row with a vim badge or the word "compacting" refuses.
   - **A question that we know** (Claude only; the rule is below, the trial in section 6): the reason is `dialog` or `busy`, and
     `on_question` says yes. Escape says **no** to the question, nothing of the asked action runs, and the turn ends. Stop
     never says yes. For this screen all pane fields, the cursor too, are equal before and after the capture.

   The four pane fields and the program are equal before and after the capture. Stop is offered on the page by the same test.
3. The transcript is the named file, and its latest turn is the named turn. No ID means no Stop.
4. `if-shell -F` with the pane fields, the program and the owner tag, then `send-keys Escape`: one key, one command.
   At a question the cursor of the look is in the condition too. It stands on the chosen row, so an answer in the
   terminal, or another choice, between the look and the key gives `stale`, and no key leaves.
5. **Once.** The gate remembers the turn that it pressed for and refuses it for good. Between any two Escapes, and after the
   start of the gate, 5 seconds pass: Escape twice can open the history of Claude Code. A failure is never pressed again.
   The memory ends with the gate. What holds after a restart: the pause of 5 seconds, a new look, and a new generation, so an old
   token is refused. The same turn can then get a second Escape, but only when it still works and the person presses again.
6. **A message that comes back.** Escape in the first second or two, before the answer starts, puts the person's message back into the
   terminal's box (section 6, S1c). The next message would be glued to it. So the gate looks once more after half a second. When
   the box was empty before, and now holds exactly the text of the stopped prompt on one row, it presses Ctrl+U once: Claude Code
   keeps a cleared text for Ctrl+Y. Any other text stays, and the page says "Stopped. There is text in the
   terminal's box." This is the only other key. After an Escape at a question no message comes back: no second look, and
   no key.
7. It answers and presses nothing more. **The page judges the result** from the stream: after `pressed`, no turn or another
   one is "Stopped."; the same turn after 8 seconds is "Could not stop". The refusal `ended` is "The turn ended." So the session is not locked while it waits.

**The rule for a question that we know** (`on_question` in `parlor_room/terminal_readiness.py`). All of it must hold; in
doubt the answer is no:

- The last row that is not blank ends in `esc to cancel` and also holds `tab to amend`, `enter to confirm` or
  `enter to select`.
- The cursor stands on the `❯` of a row `❯ N. text` above that row. The choices of the list start in one column and are
  numbered from 1 up without a gap; a choice can go over more rows, with its text right of the numbers. No other row of the
  list has the sign, and only blank rows stand between the list and the last row.
- Right above the first choice stands a row that starts with `Do you want to` (the question can go over three rows in a
  narrow pane). Or, only with `enter to select`, the first row under the nearest rule line above holds ` · `: the head
  row of a question of the agent itself, such as ` Ask · Color`.
- A rule line (`is_rule_line`) stands above that, and every row from it on can be read.

So the chosen row can be any choice. The `/model` menu, each other menu that a person opened and the trust question of a
new folder have a list and such a last row, but neither head: they refuse with `dialog`, as before. The words of a
question in a reply or in a message are no question: there the cursor stands in the box, on no `❯ N.` row, and the last
row is the footer.

**What the gate says to the page.** `status()` has `question`: true while such a question is open. It then gives the
turn's ID and offers Stop also when the word of the screen is `dialog`, which has no phase. The adapter gives a token for
phase `busy` or for `question`, so no other `dialog` gets one, and `controls.active` is true while Stop is offered. The
page keeps the Stop button and writes under the chat: "Answer in the terminal, or press Stop: it says no and ends the
turn." Without a Stop to press the line is the one of before: none is offered, a draft in the page's box has put Send in
its place, or it was pressed already. A "yes" from the page does not exist.

**Who may.** Only `POST /api/control`, with the sign-in cookie and the Origin check, for a session whose send switch is on. The gate
takes it only from the server's account. No verb of the member socket, no room route, no wake and no message can cause a stop.
**The record.** One audit line for each request: `gate_stop`; `pressed`, `refused` or `unconfirmed`; the turn's ID as
`correlation_id`; the reason word as `code`. The server writes `turn_control` as today. No text of the screen is in either.

## 5. The races

| What happens in between | Answer |
|---|---|
| The turn ended before the look | Refused: "The turn ended." |
| It ends between the look and the key | One Escape reaches an idle, empty prompt. Nothing happens (S2) |
| A question that we know is open (section 4, step 2) | One Escape says no to it; nothing of the asked action runs, and the turn ends |
| That question is answered in the terminal between the look and the key | The cursor moved: tmux answers `stale`, no key leaves, and the turn is free again |
| Another question, a pager or an unknown menu is open | Refused: the cursor is on no empty prompt row |
| A permission menu opens between the look and the key | Escape says no to it, and the turn ends (S3) |
| A new turn starts between | It is stopped instead. The look and the key are milliseconds apart; tmux cannot compare the turn. This rest stays and is written in the security page |
| The owner presses Escape at the same moment | Two Escapes. Within about half a second the history opens; it changes nothing by itself (S4). The gate sends no key to close it |
| Text stands in the terminal's prompt | Refused: "There is text in the terminal's box." So nothing of it can be lost |
| A message was sent into the turn and not read yet | It starts the next turn at once (S5). The page says "Stopped.", and the agent works on that message |
| A send or a wake holds the lock | Refused: "Try again in a moment." |
| The agent ended; a shell is in front | The program check refuses. In the last milliseconds an Escape in a shell runs nothing |
| A tool runs that ignores the interruption | "Could not stop" after 8 seconds. The reason: "It still works." |
| Vim mode | In INSERT, Escape changes only the mode, and the turn goes on (S6). A badge refuses. In NORMAL one Escape stops, and a paste still arrives as text |

A refusal before the gate (409 or 404) says writing is off for `write_off` (409), or says the stop was not taken and changes to "The turn ended." when the page sees that turn end.

A refusal is a sentence on the page (`MessageError`, 422). An answer that is lost is "Could not stop: no answer", and the
stream still shows the truth.

## 6. The trial, before the gate is built

Scratch sessions in a new folder, a tmux server of their own, invented text. Write the version and each result here.

```sh
T=$(mktemp -d /var/tmp/stop.XXXXXX); mkdir $T/work; cd $T/work; git init -q
tm() { /usr/bin/tmux -S $T/tmux.sock -f /dev/null "$@"; }
tm new-session -d -s s -x 120 -y 40 -c $T/work claude        # second run: agy
say() { tm send-keys -l -t s "$1"; sleep 0.3; tm send-keys -t s Enter; }
esc() { tm send-keys -t s Escape; }
word() { PYTHONPATH=$REPO python3 -c 'import sys; from parlor_room.terminal_readiness import *
head, _, body = open(sys.argv[1], "rb").read().partition(b"\n"); x, y = (int(v[2:]) for v in head.decode().split()[:2])
rows = plain_rows(body); print(classify_terminal(rows, x, y), x, *map(repr, rows[y:y + 2]))' $T/$1; }   # REPO: this checkout
snap() { tm display-message -p -t s 'x=#{cursor_x} y=#{cursor_y} #{pane_current_command}' > $T/$1; tm capture-pane -e -p -t s >> $T/$1; }
```

Before and after each `esc`: `snap NAME-0`, wait 1 second, `snap NAME-1`, and read the new rows of the transcript. **For every
picture write down what `word NAME` prints:** the classifier's word, the cursor's row and the row under it.

| Step | Do | Look at |
|---|---|---|
| S1 | `say "Run sleep 60, then say done"`, allow it, `esc` while it runs. Again while it writes a long text | Does it stop? How soon? The exact record in the transcript. Does `sleep` still run (`pgrep -f 'sleep 60'`)? |
| S2 | `esc` once at the idle, empty prompt; 3 seconds later `say "Say blue"` | Does anything open or change? Does the message arrive whole? |
| S3 | `say "Run: touch chosen"`, `esc` at the permission menu | No file `chosen`. Does the turn end? |
| S4 | `esc; esc` at the idle prompt, and `esc` twice in a turn, 0.2, 1 and 3 seconds apart | From which distance does no history open? |
| S5 | In a turn: `say "Then say green"`, then `esc` | Where is the text: prompt, next turn, gone? |
| S6 | Vim mode on, in a turn, `esc` | Does the turn stop? Which mode is it in after it? |
| S7 | In a turn: `tm send-keys -l -t s "half a"`, then `esc` | Is the text still there? (For a later version: today this refuses) |
| S9 | A question of the agent ("Ask me with your question tool: blue or green?") is open. Look first; then `esc` | The word, the cursor row. Section 4 must refuse this screen. What Escape does to the question |
| S10 | The transcript viewer (Ctrl+O) is open during a turn. Look first; then `esc` | The same. Does the viewer close, and does the turn go on? |
| S11 | A subagent or a background command runs, then `esc` | What stops and what goes on |

**Codex:** a scratch thread on a scratch app-server. Start a turn with `sleep 60`; `turn/interrupt` with its ID: the time to idle, and
the state of the turn. Then with an old ID: an error, and the new turn goes on.
**The end:** `tm kill-server` (the scratch server only), then delete the folder `$T`.

**Stop rules.** S1: the cursor is not on the empty prompt row while the agent works: Stop could never be offered, so think again
before the build. S1 fails, S3 says yes to the menu, or S9 or S10 passes the look of section 4: no Stop for that program. S2
changes something: no Stop until the gate can tell. S4 decides the 5 seconds. S6 changes the mode only: no Stop with vim mode.

### Results: Claude Code 2.1.355, 2026-12-22

A scratch session, model Haiku 5.5, 120 x 40, manual mode, tmux; each case once or twice. "Empty" is the test of section 4, step 2. The word is that of
`classify_terminal` before the key.

| Case | Word | Empty | What one Escape did |
|---|---|---|---|
| S1a: a command runs (`sleep 42`) | `busy` | yes | Idle in under 0.3 seconds; the command was ended; the record "[Request interrupted by user for tool use]" |
| S1b: writes a long text | `busy` | yes | Stopped; the text so far stays; "[Request interrupted by user]" |
| S1c: 0.7 seconds after the prompt | `busy` | yes | Stopped, **no record, and the prompt is back in the box**. The same once at 3.5 seconds, before any answer |
| S2: idle, empty | `ready` | yes | Nothing. The next message arrived whole |
| S3: permission for a command | `dialog` | no | Said no; nothing ran; the turn ended |
| S3: permission for a file | **`busy`** | no | The same |
| S4: idle, two Escapes | | | 0.5 seconds apart: the Rewind list opens. 0.8, 1 and 2 seconds: nothing. In a turn 0.2, 1 and 3 seconds: no list |
| S5: a message waits in Claude's queue | `draft` | no | Stopped; the waiting message became the next turn at once. Its hint in the box reads as a draft, so Stop refuses here |
| S6: vim, INSERT | `ready` | yes | **Only the mode changed; the turn went on.** Without "esc to interrupt" and with a notice row the working screen even reads `ready` |
| S6: vim, NORMAL | `busy` | yes | Stopped |
| S7: "half a" in the box | `draft` | no | Stopped, and the text stayed |
| S9: a question of the agent | **`busy`** | no | The question was declined, the turn ended |
| S10: transcript viewer | `busy` | no | The viewer closed, the turn went on |
| S11: a background command and a text | `busy` | yes | The text stopped; the background command went on |

**Two more facts.** For some seconds after its start an idle Claude Code shows "◐ medium · /effort" above the box. The sign counts as a spinner, so
the idle screen reads `busy` with an empty prompt. One Escape there does nothing, but a wake waits: `has_spinner` must leave that row
out. And the trust question of a new folder reads `busy` too; its cursor is on no prompt.

**The verdict for Claude:** Stop may press Escape once, under step 2 and with step 6 of section 4. The pause can stay 5 seconds; 1 was enough here.
Not tried: a subagent, a very narrow pane, another version.

### Results: an open question, Claude Code 2.1.356, 2026-12-22

Public issue 318. Manual mode, tmux, each question at 120 and at 44 columns. Five kinds of question and two widths: 10 of
10 times one Escape said no, nothing ran, the turn ended, the box was empty after 1.5 seconds, and the record got
"[Request interrupted by user for tool use]". The word is that of `classify_terminal` before the key.

| Question | Word | The question row | The last row |
|---|---|---|---|
| a command | `dialog` | `Do you want to proceed?` | `tab to amend · esc to cancel` |
| a new file | `busy` | `Do you want to create chosen.txt?` | `tab to amend · esc to cancel` |
| a tool of a connector (MCP) | `dialog` | `Do you want to proceed?` | `tab to amend · esc to cancel` |
| a web page | `busy` | `Do you want to allow Claude to fetch this content?` (two rows at 44 columns) | `enter to confirm · esc to cancel` |
| a question of the agent itself | `busy` | free text under a row ` Ask · Color` | `↑/↓ to navigate · enter to select · esc to cancel`; at 44 columns `enter to select · esc to cancel` |

The terminal cursor stands on the `❯` of the chosen row: column 1 for the new file and the web page, column 2 for the
question of the agent. The rule takes the column from the cursor. A person can move it to any choice with the arrow keys. `busy` is the word here only because "esc to cancel" is in the last row, so
neither word tells a question from a menu: the rule of section 4 does.

**Not captured:** the `/model` menu and the trust question of a new folder. The test screens for them are built from the
rule: a list and such a last row, no row `Do you want to`, no head row with ` · ` under the rule line. Both refuse.

**The verdict:** at these five questions Stop may press Escape once, under the rule of section 4. A question of another
kind, another version that draws them in another way, and a "yes" from the page are not part of it: they refuse.

### Results: Antigravity CLI (`agy`) 1.5.30, 2026-12-23

A scratch session, 120 x 40, manual mode (reached from `auto` with Shift+Tab twice), a tmux 3.5a server of its own. "Empty" is the test of
section 4, step 2. The word is that of `classify_terminal` before the key, with the cursor and the rows that `word` printed.

| Case | Word | Empty | Cursor, its row and the row under it | What one Escape did |
|---|---|---|---|---|
| S1a: a command runs (`sleep 60`) | `busy` | yes | `x=2 y=27`, `>`, a rule line | Idle (`ready`) in 0.27 seconds; the command was ended (`pgrep`); the record has a `GENERIC` step with the status `CANCELED` and the text "Step was canceled" |
| S1b: a long text, before the first token | `busy` | yes | `x=2 y=17`, `>`, a rule line | Idle in 0.28 seconds; **no record of the interruption**, only the `USER_INPUT` with the status `DONE` |
| S1b: a long text (the numbers 1 to 200), while it writes | `busy` | yes | `x=2 y=37`, `>`, a rule line | Idle in 0.26 seconds; the text so far (1 to 11) stays; the record has a `PLANNER_RESPONSE` with the status `CANCELED` and that text |
| S2: idle, empty | `ready` | yes | `x=2 y=8`, `>`, a rule line | Nothing opened or changed after 1 second. The message sent 3 seconds later arrived whole |
| S3: permission for a command (`touch chosen`) | **`busy`** | no | `x=0 y=34`, the footer `esc to cancel ...`, a blank row | Said no; no file `chosen`; idle in 0.27 seconds; the turn ended; the record as in S1a |
| S3: permission for a file (`Allow access to this file?`) | **`busy`** | no | `x=2 y=11`, `● Running (ls -la ...) (ctrl+o to expand)`, a blank row | Said no; idle in 0.30 seconds; the turn ended; the record as in S1a |

In the three cases of S1 the screen showed `⎿  Interrupted · What should Antigravity CLI do instead?`.

**Two facts for the gate.** In the modes `auto` and `plan` the empty prompt row holds a dim hint (`> Auto mode: ... (shift+tab to cycle)`).
The reader of the screen takes it away, so both the word and the test for an empty prompt see an empty row. And at the permission for a
command the cursor stands on the footer, not on `> 1. Yes`: step 2 of section 4 refuses both permission menus.

**The verdict for `agy` 1.5.30:** S1, S2 and S3 passed. Stop may press Escape once, under step 2 of section 4, and never at a question. The
gate presses no Ctrl+U there: that key was not tried. Not tried: S4 to S11, so a message in the queue refuses.

**The program `gemini` was not tried.** It offers no Stop, and its gate refuses.

## 7. What is built

1. **build: the page.** One button, no voice, the words of section 1. Codex gets its Stop there at once; Claude and Gemini show a
   gray arrow until their gates offer one. A gate from before gives nothing to stop, so the page never offers it.
2. **deep: the gate and the adapter, for Claude,** after the trial of Claude. One reader for the gate.
3. **build: the same for Antigravity and Gemini,** only for the program that passed the trial: `agy`.

Stop follows the owner's send switch. An owner turns it off alone with `"stop": false` in `automatic`.
