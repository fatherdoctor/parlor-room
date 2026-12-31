# Answer Gemini's permission menu from the page: design

The page reads the permission menu of `agy` from the terminal screen and answers it by the number of one row. It does
this because [the comparison of the ways](permission-prompt-relays.md) found no native relay. Claude Code keeps its
hook. The reader is `parlor_room/gemini_menu.py`, and the answer is `MenuAnswers` in `parlor_room/gemini_terminal.py`.
"Today" and "New" in the tables below compare with the code before this feature.

Marks: **[code]** read in this repository before this feature; **[measured]** by hand with `agy` 1.5.30;
**[open]** not measured, with what follows from it until it is. `01` to `06` and A1 to A8 are the captures of section 6.

**Not in it:** the choices with "always" or "Persist", Windows terminals, the text field "Amend", every other
question of Gemini, `gemini` (the separate CLI), every version of `agy` without captures.

## 1. What a person sees

The question of Gemini as a card above the composer: one sentence ("Gemini wants to run a command"), the whole
command, or the file and its change, as plain text, and two buttons, **Allow once** and **Deny**. No text stands below
the buttons. A screen reader says for Deny: "Gemini stops what it was doing." After an answer a closed row stays in the
chat and says who answered ("Allowed once on the page", "Denied on the page", with the name of the signed-in person
where the server has one). When the terminal answered first, the row says "Answered in the
terminal." For every screen that does not pass section 4 there is no card, and the composer says "Answer in the
terminal", as today.

## 2. No second approval system: what is used again

The permission relay of 0.4 has two sides [code, `parlor_room/permission_relay.py`]: a producer that opens and
closes requests, and the page side with `permission_list` and `permission_answer`. For Claude Code the producer is
the hook. **For `agy` the producer is the gate itself**, which reads its own look at the screen. Everything behind
the producer stays one system:

| Piece | Today [code] | For `agy` |
|---|---|---|
| The relay: a fresh ID for each opening, changed content retires the ID, one reserved answer, "a request that was answered once is never opened again", the words `applied`, `gone`, `uncertain`, `expired`, `ended`, records without content | `permission_relay.py` | Used as it is. New: a producer that lives in the helper and has no socket (`open_permissions` in `onboard/attend.py` binds a socket only for Claude) |
| The switch of the owner and the two accounts | `parlor-room permissions on`, the mark `permissions.on`, `separated` | The same command and mark. For a Gemini link it writes the mark alone, no settings file |
| The verbs in the gate | `GeminiHandler` already passes `PERMISSION_VERBS` to `permission_reply`, and `GeminiGate.status` already says `permissions` | Unchanged |
| The cards and the answer of the server | `permission_card`, `permission_requests`, `decide`, `keep_answer` in `transcript.py`; `supports_approvals` is true for Claude alone | `supports_approvals` also for `gemini`; four entries in `PERMISSION_TOOLS`; the word `terminal` for a closed row |
| The route and the right | `POST /api/decision`, role operator, and the person's switch for writing (`approvals_api.py`, for `claude` alone) | The same branch for `gemini`. Nothing is added and nothing is left out (limit 7) |
| The card, the closed row | `web/approvals/ui-approvals.js`, `answered.js` | The same card. New: the description of a button for a screen reader (`scope` of a choice, which the relay already carries), "on the page", and "Answered in the terminal." |
| The look at the screen | `Gate.inspect` in `terminal_gate.py`: `capture-pane -e -p`, `plain_rows`, the pane fields before and after, kept in `self.look` | Read by the new menu reader. No second capture path |
| A guarded key | `press_stop`, `guarded_key`: one `tmux if-shell -F` that checks pane, cursor, program and tag, and presses | The same form for one number; Ctrl+U as it is |

The entry that the producer opens has the shape that the relay takes today: `context` is `{"Tool": "agy Command",
"Command": TEXT}` (or `agy Create file`, `agy Pending edit`, `agy File access`, each with one main part),
and `choices` is Allow once and Deny, Deny with its `scope` line. `Snapshot.pending` and `/api/decision` keep their
shape. **Two additions to a shape:** a row of `Snapshot.answered` can have the word `terminal`, and an optional
`by`.

## 3. Where the gate reads the screen today

- `Gate.inspect` takes the pane fields, captures, takes the fields again, and keeps `(reason, rows, cursor_x,
  cursor_y, steady)`; `steady` is true when all fields were equal before and after [code].
- `GeminiGate.status` runs this look for each snapshot of the server, and the helper looks by its clock
  (`permissions.look()` in `attend.py`). `GeminiGate.classify_screen` keeps the last row [code].
- The words of a dialog are "allow?", "allow once?" and "do you want to proceed?" (`default_modal_markers`); no
  menu of `agy` 1.5.30 has them [measured]. `GeminiGate.at_question` is always false, so Stop refuses at every
  question, and that stays.
- The known screens are data: `probes/screens/agy-1.5.30.json`, 120 columns, no permission menu in it [code].

The reader is one pure function over the rows of that look: `(rows, columns, list of menus) -> a menu, or nothing`.
It runs in `status` and once more right before a key. It presses nothing.

## 4. The nine limits

| # | The check | Where |
|---|---|---|
| 1 | The screen fits one menu of the list from its header to the last row of the screen: header, "Requesting permission for:", the thing asked, the question, the numbered rows in the listed order and words, the footer. Every row between header and footer must be one of these. One row that does not fit = nothing | reader |
| 2 | Nothing is cut: no row of the thing asked ends in `...`, none has `(N lines hidden)` (U+22EF) or `N more lines (f for full diff)` (U+2026) [measured, `02`]; the header is on the screen; the Allow row and the Deny row each stand on one screen row; the footer is whole; the pane has 80 columns or more | reader |
| 3 | The number comes from this screen: the row whose words are exactly the Allow row of this menu, or the row that begins with "No, " and is the listed Deny row. The function that presses takes the words of the row with the number, and refuses a row with "always" or "Persist", and every text that is not one digit `1` to `9`. It has no other key | reader, gate |
| 4 | Fingerprint and one answer: section 5 | gate, relay |
| 5 | After the number: section 5. Never a second try | gate |
| 6 | Two equal questions: section 5 | gate, relay |
| 7 | The route, the role, the switch for writing, the two accounts and the records of the Claude path. The producer has no socket, so no command of the agent can register as one | server, relay |
| 8 | Menu words count only at column 0, and the question and the numbered rows only below the last full-width rule of the screen. Rows with 3 or more spaces before them are the thing asked and never count as rows of the menu [measured, `03`]. The text goes to the page through `visible` (`onboard/claude_permissions.py`: control signs written out, secrets masked) and is drawn as text | reader |
| 9 | The version of the registered process must have a list. A second account of this host runs 1.6.4, which has none: no buttons | gate, data |

**Limit 1, the bottom.** A menu ends the screen: after the footer comes nothing but the rows that the capture has
there. A false menu in earlier output has the real box and status row below it, so it does not fit.

**Limit 2, the width.** At 44 columns the labels wrap with no indent and the footer is clipped
(`ctrl+g edit/exp`) [measured, `01`]. At 80 the two "always" rows of the command menu wrap too, at 120 only with a
long start of the command [measured, `01`, A1]. The reader joins such a row and compares its whole words; the Allow
row and the Deny row must each stand on one screen row. Between 44 and 80 nothing was measured, so the floor is 80
and not the wrap alone.

**Limit 8, a menu inside the thing asked.** Its rows never count as rows of the menu. The reader goes one step
further: a thing asked that holds a question or an Allow or Deny row of the list gives nothing.

**Limit 8, a secret over two rows.** `agy` breaks a word that is longer than the row [measured, `02`], and the mask
reads row by row. A command in which a token may go on in the next row gives nothing.

**Limit 2, long things.** A command of one row is cut from about 1,250 characters, a command of more than 4 rows
always, a new file from row 29 [measured, `02`]. These stay "Answer in the terminal". The record of the
conversation has `CommandLine` in `tool_calls` [code, `gemini_calls`], but whether that row is on the disk while
the menu waits is [open]; for Claude it is not always. **0.5 accepts the cut.** If capture A4 shows the row in
time, a later version can show the whole command from the record, when its start is equal to the rows on the screen.

**Limit 2, wrapped rows.** `agy` wraps a long command itself, so tmux cannot join it, and a row break of the
screen can be a line break or a wrap [open, A6]. The page keeps each row break of the screen and wraps a row that is
wider than its box, as for Claude Code, so nothing scrolls sideways on a phone. It does not say how wide the terminal
is.

**Limit 2, a long line in a file.** File menus can wrap long lines onto further rows. A row that reaches the edge
of the pane may be cut, so it gives no buttons, even without a cut sign. A further row without a numbered row above it,
a token that may go on in the next row, and every form that is not in the captures also give nothing.

**Limit 9, the version.** Once for each owner process: the command of the registered process
(`terminal_owner.process_command`), asked with `--version` in a clean environment as `probes/screen_check.py` does.
No answer, a program file newer than the process, or a version with no list = no buttons. The list is
`probes/screens/agy-VERSION-menus.json`, beside the file that the screen check reads. It holds for each menu the
header, the question, the rows in order with the Allow and the Deny row named, the footer and the least columns, and
for the version the signs of a cut. An installed package has no `probes/` beside it, so it finds no list and offers no
buttons.

## 5. How the limits 4 to 6 hold

**The fingerprint** is a SHA-256 over: the pane fields and the generation of the gate (pane and owner process), the
version, the columns and rows of the pane, the kind of menu, every row of the menu as captured, and every row above
the menu on the screen. It is the name of the request at the relay, with the number of the episode before it.

**An episode** starts when a steady look shows a known screen with no menu, and ends at the next such look. The
gate keeps three things: the number of the episode, the open fingerprint, and "a number went out in this episode".

| The last look | This look | What happens |
|---|---|---|
| no menu | a menu that fits, F | Open a request for F: a card |
| F, no number sent | F | The same request, the same card |
| F, no number sent | another menu, F2 | Close F ("Answered in the terminal."), open F2 with a fresh ID. The page builds a new card and takes no press for 1 second (`CARD_GUARD_MS`) |
| F, no number sent | F, and the record of the conversation has another size or file | Close F, and no buttons until the episode ends: nobody can say whether this is the second of two equal questions |
| F | no menu | Close F: "Answered in the terminal." A new episode |
| a number went out | any menu, F or another | No request until the episode ends. The composer says "Answer in the terminal" |
| any | a screen that does not fit, or a look that is not steady | Close what is open without a row; no card |

**Before the number (limit 4).** An answer of the page reserves its request in the relay; a second answer gets
`uncertain` and sends nothing [code]. The producer then, under the lock of the gate that a send takes:

1. One new look. It must be steady, the program in front must be `agy` (`stop_program`), and the reader must give
   the same fingerprint. Else no number: the answer is `gone`, the page says "Too late: this question closed before
   your answer came. Nothing changed.", and a changed question comes as a new card by the table.
2. The number of the chosen row, read from this look (limit 3).
3. One `tmux if-shell -F` with the pane fields, the cursor of this look, the program in front, the tag and the menu
   itself, which sends the one digit as literal text. "stale" from tmux = no number, `gone`.

**The menu in the condition.** The formats `#{C:text}` and `#{C/r:regex}` search the visible screen and give the row
number, 0 when the text is not there [tried on tmux 3.5a with `if-shell -F`]. The condition holds the header, each
row of the thing asked, the question, the row of the number that is pressed, and the footer, each at its own row
number. A row with characters that cannot be written in a tmux condition without doubt = no buttons for this
question. A tmux without this search = no buttons.

Before a card comes, the gate asks tmux once whether this condition holds, with no key. In these cases there is no card:

- a row of the menu holds `#`, which tmux reads in a format, or a character that cannot be printed;
- a row of the menu stands a second time higher on the screen, because the search gives the first row that fits. The
  word "Command" of a command that was denied before is such a row while it is still on the screen;
- the page would show the text with a part hidden or written out. The rows stand in the arguments of the tmux command,
  which other accounts of the host can read, so a text with a token in it stays out of them;
- the condition is larger than 12 KiB.

**What capture A5 showed.** A number 9 ms before a menu appears answers that menu; 41 and 49 ms before, it lands in
the message box [measured, A5]. Look and number together take 20 to 57 ms on this host, median 27 [measured, A5]. So
a ceiling of 25 ms between look and number would not hold, and there is none. The look of step 1 is there for the
fingerprint.

**What is left.** The terminal answers menu 1, and a number of the page is sent while menu 1 still stands on the
screen. The next menu came 50 ms or more after the first one left [one measurement, `05`]; 41 ms was early enough
[one measurement, A5].

**The result of trial A8.** The trial had one hit, in its fifth sent run: a person answers the first
question in the terminal, the number of the page goes out in the same hundredth of a second, and it lands on the second
question. The worst case is an "Allow once" for a command that nobody saw. This left-over case is accepted; every other
limit of sections 4 and 5 stands.

**After the number (limit 5).** The gate looks every 15 ms for at most 0.6 s (a menu closes 53 to 67 ms after its
number [measured, `04`]) and gives the first word that fits. No word sends a second number.

| What the looks show | Word to the relay | The page |
|---|---|---|
| No menu, and the message box as it was | `applied` | "Allowed once on the page" / "Denied on the page" |
| No menu, and the box holds exactly the digit of the gate with the cursor behind it | One guarded Ctrl+U (`guarded_key`, with the cursor and the prompt row in its condition). Then `gone` | "Answered in the terminal." |
| No menu, and the box holds something else | `uncertain`; the gate touches nothing | "Not sure it arrived. Look in the terminal." |
| The same menu until the time is over | `uncertain` | The same, and no buttons until the episode ends |
| Another menu | `uncertain`: the box cannot be seen. At the first look with a box the second row of this table applies | The same. The other menu has no buttons (limit 4) |

A digit that stays in the box does not go out unseen: after a number the gate refuses a send of the page (`draft`) until
a look shows the box empty, or as it was before the number [code]. Without a number before it, a send into a box with
text goes out as today.

**Two equal questions (limit 6).** The gate cannot count on seeing a gap of 50 ms. Three things stand in for it:

- After a number of the gate: nothing until the episode ends, whatever the text. This is limit 4 as written.
- With no number sent: the result of the first command stands above the second menu, so the fingerprint differs
  and the second question is a new card.
- When the rows above are equal too: the size and the file of the conversation's record are kept with the open
  request, and a change closes it with no buttons. Whether `agy` writes a row between two questions is [open, A4].
  If it writes none, such a second question keeps the card of the first, with the same text, the same rows above
  and one number at most. In that case the project owner must decide whether to accept the risk that an answer
  to the first question reaches the second.

## 6. The captures

A capture is made with invented names, and no "always" or "Persist" row is pressed. Each version of `agy` needs its
own; these are for 1.5.30. The folder `probes/screens/agy-1.5.30-menus/` has `01-four-menus-widths.json` (four menus at 120, 80 and 44
columns), `02-cutoffs.json`, `03-false-menu-inside-cmd.json`, `04-before-after-timing.json`,
`05-two-equal-commands.json`, `06-early-key-before-menu.json`, and the captures A1, A3, A6 and A7 of this table. It has
no file for A2, A4, A5 and A8.

| # | Capture | For |
|---|---|---|
| A1 | Each menu with the field "Amend" open (Tab), and after Ctrl+G | Limit 1: these screens must not fit |
| A2 | The mark `>` moved to another row with an arrow, then a number pressed | Limit 3: the number acts whatever row is marked |
| A3 | A false menu in the content of a new file and in an edit | Limit 8 for the file menus |
| A4 | The record of the conversation: size and last rows before a menu, while it is open, after Allow, after Deny, between two equal commands | Limit 6; and the whole command in a later version |
| A5 | The time of a look and a number: look and number together take 20 to 57 ms, median 27; a number 9 ms before a menu answers it, 41 and 49 ms before it does not | Limit 4: section 5, "What capture A5 showed" |
| A6 | A one-row command that fills the width, and a command of two rows, at 120 and 80 columns | Limit 2, wrapped rows |
| A7 | Three looks, 1 s apart, at one open menu | The fingerprint: no row above the menu may move |
| A8 | Two questions one after the other: the terminal answers the first, and the condition of section 5 sends a number 0 to 80 ms after that key, at least 60 runs over the whole range | Limit 4. One hit, in the fifth sent run. This case is accepted (section 5) |

The reader rests on `01` to `03`, A1, A3, A6 and A7. The answer also rests on A5 and A8. This page has no result of A2
and A4.

One change to the copies in `probes/screens/agy-1.5.30-menus/`, made after the capture: in `02-cutoffs.json` the long filler of
one repeated letter `a` is now the letter `z` at the same length, so that it does not read as a key. No cut-off place or width changed.
