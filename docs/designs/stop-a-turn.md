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
- After a press: "Stopping…", then "Stopped.", or "Could not stop:" with the reason. A second press for one turn does nothing.
- **A send that is tapped twice must not become a Stop.** After a send the box is empty and the agent works, so Stop
  comes to the place under the finger. Stop takes a press only when it began at least one second after Stop was **drawn**; an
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

## 4. The key press (Claude; Gemini when section 6 allows it)

The request names the transcript, the owner generation and the turn that the page showed. Under `input_lock`:

1. The owner's switch is on, the pane, the program and the process are the registered ones, as for a send.
2. One look at the screen: the reason is `busy`, **and** the cursor stands on a prompt row that is exactly an empty prompt, with
   a rule line under it. Every other screen refuses. The four pane fields and the program are equal before and after the
   capture. A row with a vim badge or the word "compacting" refuses. Stop is offered on the page by the same test.
3. The transcript is the named file, and its latest turn is the named turn. No ID means no Stop.
4. `if-shell -F` with the pane fields, the program and the owner tag, then `send-keys Escape`: one key, one command.
5. **Once.** The gate remembers the turn that it pressed for and refuses it for good. Between any two Escapes, and after the
   start of the gate, 5 seconds pass: Escape twice can open the history of Claude Code. A failure is never pressed again.
   The memory ends with the gate. What holds after a restart: the pause of 5 seconds, a new look, and a new generation, so an old
   token is refused. The same turn can then get a second Escape, but only when it still works and the person presses again.
6. It answers at once and presses nothing more. **The page judges the result** from the stream: no turn, or another one, is
   "Stopped."; the same turn after 8 seconds is "Could not stop". So the session is not locked while it waits.

**Who may.** Only `POST /api/control`, with the sign-in cookie and the Origin check, for a session whose send switch is on. The gate
takes it only from the server's account. No verb of the member socket, no room route, no wake and no message can cause a stop.
**The record.** One audit line for each request: `gate_stop`; `pressed`, `refused` or `unconfirmed`; the turn's ID as
`correlation_id`; the reason word as `code`. The server writes `turn_control` as today. No text of the screen is in either.

## 5. The races

| What happens in between | Answer |
|---|---|
| The turn ended before the look | Refused: "The turn has ended." |
| It ends between the look and the key | One Escape reaches an idle, empty prompt. What it does there is **[NOT KNOWN: S2]** |
| A question, a pager or an unknown menu is open | Refused: the cursor is on no empty prompt row |
| A permission menu opens between the look and the key | Escape most likely says no to it **[NOT KNOWN: S3]**. It must never say yes. The turn may end by it: that was asked for |
| A new turn starts between | It is stopped instead. The look and the key are milliseconds apart; tmux cannot compare the turn. This rest stays and is written in the security page |
| The owner presses Escape at the same moment | Two Escapes. The history can open; it changes nothing by itself **[NOT KNOWN: S4]**. The gate sends no key to close it |
| Text stands in the terminal's prompt | Refused: "There is text in the terminal's box." So nothing of it can be lost |
| A message was sent into the turn and not read yet | It may come back into the prompt, or start the next turn **[NOT KNOWN: S5]** |
| A send or a wake holds the lock | Refused: "Try again in a moment." |
| The agent ended; a shell is in front | The program check refuses. In the last milliseconds an Escape in a shell runs nothing |
| A tool runs that ignores the interruption | "Could not stop" after 8 seconds. The reason: "It still works." |
| Vim mode | Escape may only change the mode, and the next message would act as commands **[NOT KNOWN: S6]** |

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

## 7. What is built

1. **build: the page.** One button, no voice, the words of section 1. Codex gets its Stop there at once; Claude and Gemini show a
   gray arrow until their gates offer one. A gate from before gives nothing to stop, so the page never offers it.
2. **deep: the gate and the adapter, for Claude,** after the trial of Claude. One reader for the gate.
3. **build: the same for Antigravity and Gemini,** only for the program that passed the trial.

Stop follows the owner's send switch. An owner turns it off alone with `"stop": false` in `automatic`.
