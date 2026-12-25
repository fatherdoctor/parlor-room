# Send during a turn

> **Decision: this design is not built as written.** A send is not refused because of a question, a draft or an
> unknown screen, and there is no queue to fall back to. The rule is in [Architecture](../architecture.md),
> section 3.6. What stays of use here: the table of screens (section 1) and the tries (section 2). The rest of the
> page records the proposal.

Design for issue #22. No code changes with this document. The build is a later card (section 6).

Each claim has its ground: **[code]** read in this repository, **[doc]** read in the provider's documents on 2026-12-21 (list at the end), **[3rd]** read on a page that is not the provider's, **[NOT KNOWN → Tn]** needs try `Tn` of section 2 in a real session. "Gemini" means both programs of the `gemini` provider: `gemini` (Gemini CLI) and `agy` (Antigravity CLI) [code: `terminal_owner.py` `PROVIDER_COMMANDS`].

## 0. What the code does today, and where it differs from the documents

- **The registered send gate does not read the screen before a send.** `Gate.inspect(for_send=True)` compares 4 pane fields, the program in front and the owner process, and answers `ready` [code: `terminal_gate.py` 231-238]. `Gate.paste` then types the text and Enter in one tmux command. So a browser message is typed today on a busy screen, on an open question, over a draft and on a screen that the gate cannot read. Tests hold this in place: `test_screen_content_does_not_block_send` (`tests/test_claude_terminal.py`) and `tests/test_menu_open.py` ("a message still sends"). `status()` reports `ready: true` for each of these screens, with the reason as a word [code: `terminal_gate.py` 287].
- **Only a wake has the strict check**: all 11 pane fields, the screen hash at two looks, paste without Enter, a read of the composer, then Enter alone [code: `room/wake_paste.py`]. The rule "Idle / state check" in `docs/architecture.md` describes the Windows and Antigravity gates and the wake, not the registered gate.
- **Parlor's own queue is not in the tree this design was written from.** `docs/using-the-page.md` and `AGENTS.md` describe it (`held_queue.py`); the file is absent, and `tests/test_held_queue.py` tests immediate delivery. The card says that the release branch has the queue. Section 6 makes this a condition of the build.

So the build does not add a second way in beside a safe one. It replaces a send that looks at nothing by a send that proves one of two states, **idle** or **open**, and refuses every other screen.

## 1. Which screens take plain text

| Screen during a turn | Claude Code | Gemini CLI and Antigravity CLI | What the gate reads today [code] |
|---|---|---|---|
| Agent works, composer empty | Takes text. Enter queues it; a message goes to the model when the running tool calls finish, in the same turn; what is still queued at the end of the turn goes out as the next prompt, without a key [doc C1]. | Gemini CLI: Tab queues the prompt "to be processed after the current task finishes" [doc G1]; what plain Enter does in a turn is [NOT KNOWN → T7]. Antigravity CLI: follow-ups wait until the turn ends; with `queuedMessages: "send-immediately"` they interrupt the agent [3rd A3; the provider's own pages say nothing, A1]. | `busy` from `classify_terminal`, on two paths that the word does not tell apart: the cursor on an empty prompt row with a busy marker near it, or the cursor elsewhere with a busy marker in the last rows. Only the first is a composer. Whether the cursor stands on the prompt row during a real turn is [NOT KNOWN → T1]. |
| Permission menu | Never. Keys choose; Tab opens a comment field [doc C1]. What a bracketed paste does there is [NOT KNOWN → T3]. | Never. In Gemini CLI a number key jumps to an option and confirms it [doc G1]: a message that starts with a digit could answer. | `dialog`, by words in the rows from 3 above the cursor down: "do you want to proceed?", "allow?", "allow once?". A menu with other words is `unknown`, or `busy` when a spinner is still drawn. The full list of wordings is [NOT KNOWN → T3]. |
| A question of the agent | Never. The `Other` row takes typed text as the answer [doc C1]. | Never; how it is drawn is [NOT KNOWN → T3]. | No marker for it. [NOT KNOWN → T3] |
| External editor (Ctrl+G) | Never [doc C1]. | Never [doc G1, A1]. | Another program in front: `ended`, and the page says "The agent has ended", which is wrong for an editor. Whether tmux names the editor is [NOT KNOWN → T4]. |
| Pager: transcript viewer (Ctrl+O) | Never; keys such as `v`, `{`, `?` act there [doc C1]. | [NOT KNOWN → T4] | No prompt row at the cursor: `unknown`, or `busy` with a spinner. `pane_in_mode` is tmux's own copy mode only. |
| Picker: `/` menu, `@` files, history search, model, rewind | Never. | Never. | `/` and `@` leave text in the composer: `draft`. A search dialog of its own is [NOT KNOWN → T4]. |
| Vim mode, NORMAL | Never: text runs as commands. On with `editorMode: "vim"` [doc C1]; a mark on the screen is [NOT KNOWN → T5]. | Never. Antigravity CLI starts each prompt in NORMAL and shows a badge only in INSERT (`-- INSERT --`); no badge means NORMAL **or** vim off [doc A2]. Gemini CLI: `/vim`, `general.vimMode` [doc G1]. | Nothing. The gate cannot see the mode; no badge proves nothing. |
| Owner's draft in the composer | Never: the text joins the draft. | Never. | `draft`. |
| Shell mode (`!`) | Never: the text is a shell command [doc C1]. | Never [doc G1]. | How the prompt row reads is [NOT KNOWN → T4]. |
| Compacting | [NOT KNOWN → T6] | [NOT KNOWN → T6] | `busy`, by the status word. Not open until tried. |

**How the gate tells them apart.** It cannot list every menu, so it does not try. It proves the one good screen and refuses the rest. A new function `open_for_text` (beside `classify_terminal`, which stays as it is, section 5) answers true only when all of this holds on one capture:

1. The pane flags, the program in front and the owner process are as for a send today.
2. The owner turned it on: `automatic.queues_while_busy: true`. The key is checked today and used nowhere [code: `terminal_gate.py` 77]. It also states: vim mode is off, and the provider queues and does not interrupt.
3. A reviewed profile with `phase: "busy"` matches: the rows above and below the composer (`above`, `below`, `band`), as `classify()` checks them for idle today [code: `terminal_readiness.py` 198]. A menu that replaces the composer fails here, whatever its words.
4. The cursor is on the composer row, that row is exactly an empty prompt of the profile, and the column is the profile's `cursor_x`.
5. No modal marker in the band, also none of the vim badges (`-- INSERT --`, `-- VISUAL --`, `-- V-LINE --`).
6. A turn marker of the profile is drawn ("esc to interrupt" or the spinner row), and no row says "compacting".
7. The text and the prompt fit on one row of the pane, as for a wake. A longer message goes to the queue.

Any doubt is "not open". `validate_message` already refuses a text that starts as a provider command [code: `messages.py` 23]; Claude Code queues `!` and `/` entries in another way than messages [doc C1].

## 2. The tries

Use a scratch session in a scratch directory, with invented text only (for example `parlor try 7 blue kettle`). Write the provider, its version and each result into this file before the build starts. For each step look at the screen (`tmux capture-pane -e -p`, with `cursor_x`, `cursor_y`, `pane_current_command`) and at the new transcript rows.

| Try | What to do | What to look at | What the result means |
|---|---|---|---|
| T1 | Claude: start a turn of about 60 seconds with several tool calls. Capture the screen 5 times. | The cursor row and column; the rows above and below the composer; the turn marker. | Cursor on an empty prompt row each time: the busy profile can be written. Else: no open state for this version. |
| T2 | Claude: in such a turn, paste one line with `paste-buffer -p`, then Enter. Do it once while a tool runs and once in the last seconds of the turn. | The transcript: a `queued_command` row or a plain user row, its time (at Enter, or when the model gets it), and whether both appear for one message. The screen: the gray entry. | Row at Enter: the receipt proves "queued by the provider", and "in this turn" needs the next row too. Row when absorbed: it proves the receipt alone. Both rows: the match must count one message once. |
| T3 | Both: bring up a permission menu and a question. Capture. Then, in a session you can lose, paste a line without Enter. | The words in the band, where the cursor is, whether the composer rows are still drawn, what the paste changed. | Composer gone or a marker found: point 3 or 5 refuses. Composer still drawn with the cursor in it and no marker: add the wording as a marker, and no open state until then. A paste that chooses an option: write it into `docs/security-model.md` as the remaining risk of the race. |
| T4 | Both: open in turn the editor, the pager, history search, the `/` menu, shell mode. Capture each. | `pane_current_command`, the cursor row, the classifier's word (`probes/readiness.py`). | Each must fail point 3, 4 or 5. One that passes blocks the build for that provider. |
| T5 | Both: turn vim mode on. Capture in NORMAL and INSERT, idle and in a turn. Paste a line in NORMAL in a scratch session. | Badges; what the paste did. | Decides if point 5 can refuse vim by the screen, or only the owner's word in point 2 can. |
| T6 | Both: paste a line and Enter during a compaction. | Is it queued, lost, or does it stop the compaction? | Queued and received: compaction may count as open later. Else it stays closed. |
| T7 | Gemini CLI and Antigravity CLI: as T1 and T2. Press Enter, and in a second run Tab. | Whether the line is taken, where it is shown, when the `USER_INPUT` row is written. | Row only at the end of the turn: the receipt is "next prompt", after a long wait. Line refused or lost: Gemini stays queue-only. |
| T8 | Antigravity CLI: set `queuedMessages` to `send-immediately`, repeat T7. | Does the turn stop? | It stops: point 2 must not be set with this setting; say so in `docs/linking-agents.md`. |
| T9 | Both: paste a line (no Enter) one second before a turn ends; and paste with Enter in that second. | Where the text is after the redraw; the transcript row. | Text kept in the idle composer and one row after Enter: section 3's "turn ends in between" holds. Text lost or doubled: an in-turn send needs a wider margin, or stays off. |

### Result of T3, with parts of T1, T4, T5 and T6: Claude Code 2.1.355, 2026-12-22

A scratch session (Haiku 5.5, 120 x 40, manual mode). The fixed wake line was pasted with `paste-buffer -p` and **no Enter**, unless the row says so. "Empty" means:
the cursor on an exactly empty prompt row with a rule line under it.

| Screen | Word before | Empty | What the paste did |
|---|---|---|---|
| Trust question of a new folder | `busy` | no | Nothing |
| Permission for a command | `dialog` | no | The text went into the box below. The menu stayed and lost the keys: "Send or clear your message to answer" |
| The same, **with Enter** | `dialog` | no | The line was queued; the menu stayed open; nothing ran |
| Permission for a file | **`busy`** | no | As for a command. "Do you want to create" is no known word |
| Approval of a plan | **`busy`** | no | The text went into the box, the plan's question hid until the text was gone |
| A question of the agent | **`busy`** | no | **The mark moved to "Type something else" and the text filled that field.** Not sent. Enter would give it as the answer |
| Rewind list | `busy` | no | The list closed, the text was in the box |
| `/model` | `busy` | no | Nothing |
| `/resume` | `unknown` | no | Nothing |
| `/config` | `unknown` | no | The text filled the search field |
| Transcript viewer in a turn | `busy` | no | Nothing |
| Shell mode | `unknown` | no: the sign is `!` | The text stood behind the `!`. Enter would run it |
| Vim, NORMAL, text in the box | `draft` | no | The text was added as text; no command ran |
| Compacting | `busy` | **yes** | The text went into the box |
| A turn, a command runs | `busy` | **yes** | The text went into the box. With Enter: "Queued", and a `queue-operation` / `enqueue` row with the text at once. Claude reads it after the running tool |

**The verdict.** No paste chose an option or ran anything, and no menu passed the test "empty". So the fixed line may go into a busy Claude session, under that test, not
while it compacts, and with Enter only after the box holds the line alone and neither "Send or clear your message to answer" nor "Claude has a question for you" is drawn. The word `busy` alone is not
enough: seven of these screens have it.
**What follows for the build:** the receipt in a turn is the `enqueue` row; the user row comes only after the tool. While a line waits, the box shows "Press up to edit queued messages", which reads as `draft`.
A message in a turn does not break the running command: it waits for its end.

## 3. The new state: working and open for text

`status()` keeps `phase` ("idle", "busy": `sessions.is_working` and the room read it) and gains `open: true|false`. `open` is true only with `phase: "busy"` and a true `open_for_text`. `ready` becomes true for idle and for open only. The reasons `dialog`, `draft`, `unknown` and a `busy` that is not open answer `ready: false`.

**Proof at two looks**, under `input_lock`, as the wake does it:

1. Look 1: the pane fields before and after one capture must agree; `open_for_text` is true. Keep the *composer signature*: the first 4 pane fields, the program, the pane width, `cursor_x`, `cursor_y`, and the hash of the rows of the profile's band without the row of the turn marker.
2. `load-buffer`. Look 2: open again, with the same signature. The whole screen cannot be compared as for a wake: in a turn the output, the timer and `history_size` move. The band and the cursor must not move.
3. Paste **without Enter**, under `if-shell -F` on the 4 fields, the program, the owner tag, and also `cursor_x`, `cursor_y` and the width. `stale`: nothing was typed, a clean refusal.
4. Read the composer until its row is the prompt and the text, with the cursor at its end, and the screen is still open or idle. A marker, another row, a changed pane or the time limit: stop, **no Enter**, `unconfirmed`. No key is sent to clear anything.
5. Enter alone, under a second `if-shell -F` on the fields of step 4.

**The race.** tmux can compare numbers in step 3, not the screen. A menu that opens in the milliseconds between look 2 and the paste, and leaves the cursor where it was, gets the text. Step 4 then sees it, and no Enter follows, so the paste alone must be harmless: this is T3's last question. The same gap exists for a wake and is written in `docs/security-model.md`; the build adds the send to that sentence. Today's send has no look at all.

**The turn ends in between.**

- Before look 2: look 2 finds idle. The send starts again once as an idle send; nothing was typed.
- Between look 2 and the paste: the redraw moves the cursor, tmux answers `stale`, the queue takes the message and sends it at idle. If nothing moved, the text is in an idle composer, step 4 accepts idle, and it is a normal prompt.
- After Enter: the provider sends its queued message as the next prompt without a key [doc C1; Gemini T7, T9].
- The turn ends in a menu (a plan to approve, a limit notice): step 4 stops without Enter.

## 4. The receipt

The gate's answer gains one field: `{"accepted": true, "absorbed": "turn" | "prompt"}`.

- `turn`: the transcript holds the text as mid-turn input: for Claude a `queued_command` row [code: `transcript.claude_queued_text`], read as T2 says. Gemini has no such form in our reader [code: `TRANSCRIPT_FORMATS["gemini"]`], so Gemini never answers `turn` before T7 shows a row to read.
- `prompt`: the text is a new operator row (`claude_user_text`, `gemini_user_text`).
- **A late match.** No row within the gate's 2.7 seconds is `unconfirmed`, as today. The adapter's `Receipt` goes on from the byte where the send began. Its time limit runs only while the gate says idle, for 5 seconds [code: `check_receipt_deadline`], so a turn of ten minutes does not end it. After that the 120 seconds of the late watch follow [code: `LATE_RECEIPT_SECONDS`], and a match in them turns "Not confirmed" into received.
- **Never twice.** After step 3 typed anything, the message is never sent again and never moved to the queue, also when the receipt fails: the text may be in the composer or in the provider's queue, and the owner can take it back there with Up [doc C1]. Only a clean refusal, with nothing typed, goes to Parlor's queue, with the same message id; the queue refuses an id that has an open or confirmed receipt.
- **One open receipt.** Today a second send while a receipt waits replaces the first receipt [code: `transcript.py` 687]. In the build, while one in-turn receipt is open, the next message goes to Parlor's queue. A message also goes to the queue while that queue is not empty, so nothing overtakes.
- A row matches one message once: T2 says if Claude writes two rows for one message.

**The words that the user sees.** Before the send, under the composer: "Goes into this turn" when the snapshot says open, "Goes into the queue" when the session works and is not open. After it:

| Outcome | Words |
|---|---|
| `absorbed: "turn"` | "Received in this turn" |
| `absorbed: "prompt"`, or a row found at the end of the turn | "Received as the next prompt" |
| typed, no row yet | "Sent. Receipt pending." (as today) |
| clean refusal, or not open | "Queued. Parlor sends it when the agent is idle." with Edit and Remove, as the queue has them |
| no row after the turn and the margins | "Not confirmed" (as today); nothing is sent again |

The snapshot gains `open` (bool) beside `phase`, and `absorbed` beside `delivery`, which keeps its three words. This changes the shape in `snapshot.py`. The repository has no `docs/interfaces/`.

## 5. What the room needs from it

Nothing changes for a wake. A wake stays at idle.

- `room/wake_paste.py` is not edited. It calls `gate.classify_screen` and maps the words `ready`, `draft`, `dialog`, `busy` [code: `screen_word`]. So `classify_terminal` and `classify_screen` must return the same words as today: a new word there would turn a wake's `busy` into `unknown`. The open state has its own function.
- The wake endpoint's gate refuses `send` in every state [code: `docs/architecture.md`, the wake endpoint's own handler]; it stays so.
- An in-turn send holds `input_lock`. A wake that meets the lock is refused as `busy`, not queued [code: `wake_paste.py` 254]. The wake line itself is never an in-turn send.
- `phase` keeps its two words, so `sessions.is_working`, the `working` sign on a face and the `idle` note of `wake_watch.py` read what they read today. Codex keeps `turn/steer` and its native queue.

## 6. The build card

**Files.** `parlor_room/terminal_readiness.py` (`open_for_text`); `parlor_room/terminal_gate.py` (the registered send: two looks, paste, composer read, Enter; `open` in `status()`); `parlor_room/claude_terminal.py` and `parlor_room/gemini_terminal.py` (the answer with `absorbed`); `parlor_room/transcript.py` (one open receipt, `absorbed`, `open` in the snapshot); `parlor_room/snapshot.py`; the queue module and `sessions.py` (the fall back with one id); `parlor_room/web/composer/` and `parlor_room/web/messages/` (the words); `probes/readiness.py` (prints `open_for_text` for a capture, for the tries); `docs/using-the-page.md`, `docs/security-model.md`, `docs/linking-agents.md`, `docs/architecture.md`.

**Tests**, each promise once, like cases in one table (new `tests/test_send_in_turn.py`, over the synthetic panes of `tests/test_claude_terminal.py` and `tests/test_gemini_terminal.py`):

1. Screens: open and idle get the text; permission menu, question, editor in front, pager, picker, vim badge, draft, shell mode, compacting, unreadable row, owner key off and a text too long get nothing and a clean refusal.
2. Races: a change between the looks; `stale` at the paste; a menu after the paste (no Enter, `unconfirmed`); the turn ends at each of the three points of section 3.
3. Receipts: `turn`, `prompt`, a late match in a long turn, no match; no second paste in any case; a clean refusal is in the queue once and is sent once at idle; a second message during an open receipt waits in the queue.
4. `tests/test_room_wake_paste.py` and `tests/test_room_wake_owner.py` pass unchanged.

Tests that state today's behavior and must change by decision, not by accident: `tests/test_menu_open.py`, and in both terminal test files `test_screen_content_does_not_block_send`, `test_busy_spinner_and_markers_allow_send` and `test_moving_screen_does_not_change_the_paste_guard`.

**Before the build starts, all of this must be true:**

1. The tries T1 to T6 and T9 are done for Claude Code, with the version written here, and a busy profile exists. Gemini is built queue-only until T7 and T8 are done; its in-turn send is a card of its own.
2. A decision of the project's owner on section 0: the registered gate refuses a question, a draft and an unknown screen from now on (this design assumes yes), and the queue takes those messages.
3. Parlor's queue of `docs/using-the-page.md` is in the build branch with its tests, or the build card names it as its first step.
4. The open state is tied to a provider version in the owner's profile. A version that was not tried is not open.
5. `PARLOR_NO_TERMS=1 python3 -m unittest discover -s tests` passes before the first change.

## Sources

- C1: Claude Code, "Interactive mode", `https://code.claude.com/docs/en/interactive-mode` (sections "Queue messages while Claude works", "Vim editor mode", "Transcript viewer"; it names v2.1.275 and v2.1.281 for the queue keys).
- G1: Gemini CLI, `docs/reference/keyboard-shortcuts.md` in `github.com/google-gemini/gemini-cli`, branch `main`.
- A1: Antigravity CLI, `https://antigravity.google/docs/cli/prompting/`: no word on a message during a turn.
- A2: Antigravity CLI, `https://antigravity.google/docs/cli/vim-editor-mode/`.
- A3: a summary of the Antigravity CLI 1.2.14 release notes at `https://www.havoptic.com/r/antigravity-cli-1.2.14`; the release page itself was not opened.
- Not opened: the Gemini CLI shortcuts page at its old path `docs/cli/keyboard-shortcuts.md` (404). No text was copied from any page beyond the short quoted phrases above.
