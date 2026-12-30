# Questions on the page: the trials of card 5

Card 5 of this feature's board (the board runs from 2480 at card 1 to 2488 at card 9). It asks what a real Claude
Code and a real Codex do with the asks that are not a tool permission — a question of the agent, a plan — and with
the requests of the Codex app-server that are not `requestApproval`. Each ask gets a row: the version, what was
done, what came, and **GO** or **HOLD**.

## 1. Nothing was tried

**No real Claude Code and no real Codex was started for this page.** The work that wrote it had no shell and no
terminal of its own. It could read this repository, and nothing else. Both programs need a throwaway session on a
host, and none could be made.

So every row of the table in section 3 says **not tried**. No version is named anywhere on this page, because no
version was read: the version column would hold the output of the program's own version flag, taken in the scratch
pane, and it holds nothing. No text, no time, no count and no transcript row on this page comes from a program. The
marks say what each fact is:

- **[code]** read in the files of this repository;
- **[card]** the words of the card, not checked here;
- **not tried** the step exists, and no one ran it.

A row that was not tried is no finding either way. It is the absence of a measurement, and the rule of this card is
that nothing is built on a guess. So each family stays in the terminal, and the cards behind this one do not start
(section 6). No code changed with this page.

## 2. The families

| # | Family | Where the ask comes from | What the page could answer | Today [code] |
|---|---|---|---|---|
| F1 | Claude, a question of the agent | `AskUserQuestion`, one tick | the labels of the question | in the terminal |
| F2 | Claude, a question of the agent, several ticks | `AskUserQuestion` with more than one tick | the labels joined with commas | in the terminal |
| F3 | Claude, a plan | `ExitPlanMode` | the plan, and a way to go on | in the terminal |
| F4 | Codex, a command | `item/commandExecution/requestApproval` | accept or decline | a card today, those two words only |
| F5 | Codex, a file change | `item/fileChange/requestApproval` | accept or decline | a card today, those two words only |
| F6 | Codex, a question of a tool | `item/tool/requestUserInput` | the question and its answers | not taken |
| F7 | Codex, an elicitation as a form | `mcpServer/elicitation/request` | the fields of the form | not taken |
| F8 | Codex, an elicitation as a link | `mcpServer/elicitation/request` | open the link, or refuse | not taken |
| F9 | Codex, its own question before a tool call | a question of Codex before a tool call | the labels of the question | not taken |
| F10 | Codex, the question after a plan | a question that follows a plan | the labels of the question | not taken |

F4 and F5 are not new: the adapter takes them already. They are on this page because the card asks for the fields
that came and the answer that was taken, and neither was measured here.

## 3. The trials: one table

Every row has the same shape. **Version** is the version that the row would record; **what was done** is the step of
section 5; **what came** is the result; **GO or HOLD** is the verdict.

| Trial | Version | What was done | What came | GO or HOLD |
|---|---|---|---|---|
| C1 | not tried | not tried (5.1) | not tried | **hold** |
| C2 | not tried | not tried (5.1) | not tried | **hold** |
| C3 | not tried | not tried (5.1) | not tried | **hold** |
| C4 | not tried | not tried (5.1) | not tried | **hold** |
| C5 | not tried | not tried (5.2) | not tried | **hold** |
| C6 | not tried | not tried (5.2) | not tried | **hold** |
| C7 | not tried | not tried (5.2) | not tried | **hold** |
| C8a, plan allow with updated input | not tried | not tried (5.3) | not tried | **HOLD** |
| C8b, plan allow with session mode default | not tried | not tried (5.3) | not tried | **HOLD** |
| X1 | not tried | not tried (5.4) | not tried | **hold** |
| X2 | not tried | not tried (5.4) | not tried | **hold** |
| X3 | not tried | not tried (5.4) | not tried | **hold** |
| X4 | not tried | not tried (5.4) | not tried | **hold** |
| X5 | not tried | not tried (5.4) | not tried | **hold** |
| X6 | not tried | not tried (5.5) | not tried | **hold** |
| X7 | not tried | not tried (5.6) | not tried | **hold** |
| X8 | not tried | not tried (5.6) | not tried | **hold** |
| X9 | not tried | not tried (5.6) | not tried | **hold** |
| X10, form | not tried | not tried (5.6) | not tried | **HOLD** |
| X11, link | not tried | not tried (5.6) | not tried | **HOLD** |
| X12, Codex question before a tool call | not tried | not tried (5.6) | not tried | **HOLD** |
| X13, question after a plan | not tried | not tried (5.6) | not tried | **HOLD** |

The verdict of a row that was not tried is **hold** and nothing more. It is not a result: no row here says that a
family cannot be answered, and no row says that it can. Section 7 gives the shape that a build would use; a shape is
not a measurement.

## 4. What the code says today [code]

These are read in the files of this repository. They are the reason each step of section 5 asks what it asks.

### Claude

- `parlor_room/onboard/claude_permissions.py`: `TOOLS` names five tools (`Bash`, `Write`, `Edit`, `WebFetch`,
  `WebSearch`). `turn_on` writes a settings file with one `PermissionRequest` hook whose matcher is those five names
  joined with `|`, and `decide` returns at once when `tool_name` is not one of them. So today the hook command is
  not run at all for `AskUserQuestion` or `ExitPlanMode`. The silence of the hook is not evidence that a menu does
  not exist, and C1 must read the screen, not only the hook.
- The same file, the class `Watch`: it finds its call by tool and input. `same` needs every key of the transcript
  row's input to stand in the hook input with an equal value. A row whose input gains a key, or changes one that the
  hook saw, is no longer the same call. That is the risk behind C3.
- `Watch.happened` and `Watch.outcome`: the hook learns that the terminal answered from a `call-started` row or from
  a result of the call, and then reports `gone`. It prints a decision only for an answer that came from the relay;
  every other way out prints nothing, so the terminal goes on asking.
- `parlor_room/transcript_more.py`: `PERMISSION_TOOLS` names the five Claude tools and the four `agy` ones.
  `permission_card` takes an entry only when the first key of `context` is `Tool`, that tool is in the list, the
  choices are exactly Allow once and Deny (Deny alone when `cut`), and the main part is not blank. A question of the
  agent has no `Tool` in that list, so it has no card today.
- `parlor_room/transcript.py`, where a snapshot is made: when the screen says `dialog`, or a question is open with a
  Stop to offer, the page says "A question is open in the terminal." and **blocks nothing** — a message still sends,
  and the question stays open. `can_send` comes from `ready`, and a registered gate answers `inspect(for_send=True)`
  without reading the screen at all (`parlor_room/terminal_gate.py`, the `registered` branch). By contrast the Gemini
  gate takes no text at a `dialog` (`parlor_room/gemini_terminal_parts.py`, `verify_submission`), and a room wake
  stops at that word too (`parlor_room/room/wake_paste.py`). The Claude gate does neither.
- `parlor_room/terminal_readiness.py`, `on_question`: a question of the agent itself is known by its head row (the
  one that holds " · ") and by the footer "enter to select". `terminal_gate_more.at_question` uses it, and Stop is
  offered there. So the screen of such a question is already read for Stop, and not for Send. That is C4.

### Codex

- `parlor_room/codex_adapter_parts.py`: `APPROVALS` is the two `requestApproval` methods and nothing else, so
  `item/tool/requestUserInput` and `mcpServer/elicitation/request` are not taken at all. `_approval_summary` refuses
  a command approval that carries `additionalPermissions`, `networkApprovalContext`, `proposedExecpolicyAmendment`
  or `proposedNetworkPolicyAmendments`, and one whose `availableDecisions` stands without both `accept` and
  `decline` — extra decisions beside the two are taken, and an approval with no `availableDecisions` at all is taken.
- `parlor_room/codex_adapter.py`, `decide`: the answer is `{"decision": ...}` with `accept` or `decline` only, sent
  on the connection that brought the request, and only while the status is `active`. `serverRequest/resolved` is
  read: its id leaves the pending set and is remembered, so it is not taken again.
- The same file, its docstring: the protocol can queue input after the server has loaded a thread, and it has no
  atomic loaded-only subscription. "Never use resume as a subscription request: the server can reopen an unloaded
  thread if the owner disconnects in the gap." That sentence is the danger behind X6.
- The adapter never calls `thread/resume`. `_status` calls `thread/read` with `includeTurns` false;
  `parlor_room/windows_codex.py` holds `READ_METHODS` — `initialize`, `initialized`, `thread/read`,
  `thread/turns/list`, `thread/items/list` — and says of them that each one reads and none loads or resumes a
  conversation.
- `CodexAdapter.snapshot`: `pending` is a list of `{id, summary}`, and `send` is true while the status is `active`
  or `idle`. An open approval does not block Send there either.

## 5. The steps that were not run

Each step needs a throwaway session of its own: a scratch folder, a terminal server of its own, invented text, and
harmless actions only. Use the program’s version flag and publish observations with invented values in place of real
accounts, paths, names, session links and sensitive values.

### 5.1 C1 to C4: the hook and the screen

- **C1.** Start Claude Code in the scratch folder in each permission mode in turn (`default`, accept edits, plan,
  and the mode that does not ask), plus any other modes the installed version supports. In the scratch
  configuration, install a `PermissionRequest` hook matching both trial tools that records the event without deciding.
  Trigger a question and a plan. Record whether the hook fired separately for each tool in each mode.
- **C2.** For each of the two tools, look at the pane at one, five and twenty seconds while the hook waits, and write
  the screen down. The question is whether the menu stands on the screen while the hook waits, as
  [the matrix](permission-prompt-relays.md) found for a tool permission (its step T1).
- **C3.** Let the terminal answer first. Write down the new rows of the transcript, and the `input` of the call row
  before and after the answer. In a fresh run, answer via the trial hook and compare. The question is whether the hook's equal-input
  match still finds the call: `Watch.same` breaks when the row gains a key or changes one that the hook saw.
- **C4.** With each menu open, record Parlor’s `status`, screen state, `question`, `ready`, and whether Send is enabled.
  Try to send a message from the page while the menu is open, and record what happened to the
  text. Section 4 says that today nothing blocks that send for Claude; the step measures it, and the build must not
  ship a form in which a message can be typed into a menu.

### 5.2 C5 to C7: the shape of the answer

- **C5.** A question whose options allow more than one tick. Tick two of them and answer. Write down what the
  transcript holds: whether the labels arrive joined with commas, in which order, and with what separator. In a fresh session,
  return the original `questions` and comma-joined labels in `answers` via `updatedInput`. Record whether Claude accepts it.
- **C6.** Answer with a typed text in place of a choice. Write down the row of the transcript and whether the tool
  input carries that text. Repeat through the hook with the typed text as the answer and record the result.
- **C7.** Take each optional field of the question out, one at a time, and ask again. Write down which asks still
  reach the hook and which do not, since `Watch` and the page read the fields by name.

### 5.3 C8: a plan

Reach a plan in two separate scratch sessions. Use these hook replies.

1. **C8a.** `updatedInput` alone.
2. **C8b.** `updatedInput` plus a session mode of `default` in `updatedPermissions`.

Record the resulting mode for each. Compare prompts for the same harmless changes in a fresh `default` session
  and after each plan allow, including actions covered by any permissions in the plan. Hold if any expected prompt
  is skipped. The card's rule [card]: "Approve plan" may only be offered in a form after which Claude asks again before
  each change that it would ask about in the mode `default`. A form that fails this is not offered, whatever the
  mode says afterwards.

The card also quotes the hook reference at <https://code.claude.com/docs/en/hooks> as saying that a
`PermissionRequest` hook may allow both of these tools only with `updatedInput`, and that a question is answered by
the original `questions` with an `answers` object from the question text to the label. **This page did not open that
page**: no network was used. The quotation stands as **[card]**, and C1, C5 and the C8 trials are the steps that would test it.

### 5.4 X1 to X5: the way in

Parlor reads from its own connection and never calls `thread/resume` (section 4). The step is to try the other way,
from a second connection of the same account, on a conversation that `thread/read` reports as loaded.

- **X1.** Open a second connection to the app-server of the same account, initialize it, and resume the conversation
  without the turns. The parameters of `thread/resume` are not in this repository: read them from the app-server's
  own schema before the step is run, and write them here. Then let Codex ask.
- **X2.** Write down every request that each of the two connections receives. The question is whether one ask comes
  to both.
- **X3.** Open a request on the owner's connection before the resume, then resume. Write down whether the request
  that was already open is sent again on the new connection.
- **X4.** Have both connections submit different answers to the same request. Test each connection going first in
  separate runs. Record which answer applies, what happens to the later reply, and when the other connection receives
  `serverRequest/resolved`.
- **X5.** After the resume, read the thread again and compare the model, the permission mode and the folder with what
  they were before. A resume that changes one of them is a finding of its own.

### 5.5 X6: the danger named in the docstring

- **X6.** On a conversation of the scratch account, check with `thread/read` that it is loaded, and let the owner
  close it before sending `thread/resume` from the second connection. Record what remains loaded, whether work
  continues or asks arrive, and how long each lasts. From the second connection, unsubscribe and observe whether the
  thread unloads and work stops. Record the observation window if either is still running at its end.

**HOLD if a conversation can go on working without its owner.** That is the rule of the card, and the reason X6
stands on its own: a hold here drops cards 6, 7 and 8, and the Codex half of card 9.

### 5.6 X7 to X13: the shapes

For each Codex family, trigger an ask in a scratch session and record the request method, every field and its type,
and the reply Codex accepted. Substitute invented values before publishing the observations.

- **X7.** `item/commandExecution/requestApproval`, with a command that needs no grant and one that offers extra
  permissions, so that the refusal of `_approval_summary` is seen from the outside.
- **X8.** `item/fileChange/requestApproval`, for an added file and for a changed one.
- **X9.** `item/tool/requestUserInput`, with one question and with several.
- **X10.** `mcpServer/elicitation/request` as a form.
- **X11.** `mcpServer/elicitation/request` as a link.
- **X12.** Codex’s own question before a tool call. Record the method that actually arrives.
- **X13.** The question after a plan. Record the method that actually arrives.

## 6. What a hold does here

- A hold leaves that family in the terminal. The page offers nothing for it, and the terminal asks as before.
- With every row marked “not tried,” all dependent work stays on HOLD. This includes cards 6, 7 and 8 and
  both providers’ work in card 9 wherever it depends on these trials.
- When a family is tried and holds, its card is dropped or made smaller before it starts. When a family is tried and
  goes, its card starts with the fields and the answers of that row, and with nothing else.
- This page changes no code. What it records is that the trials are still to be run, and what each of them would
  decide.

## 7. The entry shape of card 2

Card 2 builds the entry. Three shapes meet here, and they are not the same today [code]:

- **The producer's line to the relay** (`parlor_room/permission_relay.py`). The Claude hook and the Gemini gate are
  producers: each opens, updates and closes requests, and the page answers through the relay. This is the shape of
  the examples below.
- **What the page gets** (`parlor_room/snapshot.py`, `Approval`): `{id, summary}`, and for a question of a terminal
  also `choices`, `parts` and `cut` (`parlor_room/transcript_more.py`, `permission_card`). `POST /api/decision` takes
  an `id` and a `decision`: any printable text of at most 128 characters for `claude` and `gemini`, and only
  `accept` or `decline` for Codex (`parlor_room/approvals_api.py`).
- **Codex has no producer and no relay today.** `CodexAdapter` keeps its own set of pending requests, its snapshot
  carries `{id, summary}` and nothing else, and the summary is one masked text that may hold more than one line: for
  a command approval the command and the directory on two lines, and for a file change a line that names the change
  and the change itself as JSON (`_approval_summary`, `_remember_changes`). So the examples of F4 to F10 show the
  shape that card 2 would give those families **if** they came through the relay. That is a choice for card 2, not
  what happens today.

The examples use invented text and invented choice ids.

**From the producer to the relay**, one line:

```json
{"type": "open", "request": "<32 hex>", "lifetime": 590,
 "context": {"Tool": "<the tool>", "<part>": "<the text>"},
 "choices": [{"id": "<id>", "label": "<the words>"}], "cut": true}
```

What the relay takes, and refuses the whole entry over [code, `read_content`]:

- the keys are exactly `type`, `request`, `context`, `choices` and `lifetime`, plus the optional `cut`, which may
  only be `true`;
- `lifetime` is a number above 0 and at most 600 (the hook uses 590 today);
- `context` is a dict of strings, at least one of them not blank, each name printable, not blank and at most 128
  characters;
- `choices` is a list of one to sixteen, each with `id` and `label` and the optional `scope`, and no two alike;
- the whole entry as JSON is at most 16 KiB.

**From the relay to the page**, one entry of `permissions`, beside `closed` (a map of the last retired ids to
`applied`, `gone`, `uncertain`, `expired` or `ended`): `{"id": "<32 hex>", "context": {...}, "choices": [...],
"cut": true?}`. The page takes it as a card only when the first key of `context` is `Tool`, that tool stands in
`PERMISSION_TOOLS`, the choices are exactly the two of `PERMISSION_CHOICES` (Deny alone when `cut`), and the main
part is not blank. **None** of the `Tool` names in the examples below is in that list today; the eight distinct ones
are `claude Question`, `claude Plan`, `codex Command`, `codex File change`, `codex Tool question`, `codex
Elicitation`, `codex Elicitation link` and `codex Question`, so card 2 must add the name of every family whose card
it builds, and until it does, `permission_card` refuses that entry whole. The Codex families are a second question of
their own: today their entries never reach `permission_card` at all (the bullet above), so adding a name to the list
is not enough for them; card 2 must say which of the two paths they take.

One thing the shape does not carry today, and card 2 must settle: the producer gets back **one** choice id and
nothing else. That is enough for one tick, where each label is a choice of its own. It is not enough for several ticks
(F2), a typed text (F1, F6) or the fields of a form (F7). For those the shape must grow, or the ask stays in the
terminal; the examples below show the second. That is a question for card 2, not a measurement.

### One example for each family

Each block is the shape only. No ask of any of these families was seen: every row of section 3 is not tried, and a
family with no trial has no entry. The texts, ids and labels are invented.

**F1, a question of the agent, one tick.** Each label of the question is one choice. The producer keeps which id
stands for which label.

```json
{"type": "open", "request": "<32 hex>", "lifetime": 590,
 "context": {"Tool": "claude Question", "Question": "Which of the two notes should come first?"},
 "choices": [{"id": "option-1", "label": "The one about the shed"},
             {"id": "option-2", "label": "The one about the gate"},
             {"id": "terminal", "label": "Answer in the terminal", "scope": "The question stays open."}]}
```

**F2, a question with several ticks.** One choice id cannot say which labels were ticked, so the options are only
shown. C5 would measure the separator and the order of the joined labels.

```json
{"type": "open", "request": "<32 hex>", "lifetime": 590,
 "context": {"Tool": "claude Question", "Question": "Which notes should be kept?",
             "Options": "The one about the shed\nThe one about the gate\nThe one about the pond"},
 "choices": [{"id": "terminal", "label": "Answer in the terminal", "scope": "The question stays open."}]}
```

**F3, a plan.** No choice may let Claude go on without asking again in the mode `default` (C8). The one form that
follows that rule today is Deny alone, which `cut` gives; whether an allow can follow it is C8's question, and until
then no allow is shown.

```json
{"type": "open", "request": "<32 hex>", "lifetime": 590, "cut": true,
 "context": {"Tool": "claude Plan", "Plan": "Two steps: write the note, then check it."},
 "choices": [{"id": "deny", "label": "Deny"}]}
```

**F4, a Codex command.** The parts are the ones `_approval_summary` reads today (`command`, `cwd`, and no grant);
today they reach the page as one line, not as parts.

```json
{"type": "open", "request": "<32 hex>", "lifetime": 590,
 "context": {"Tool": "codex Command", "Command": "touch notes-of-moss.md",
             "Directory": "the scratch folder"},
 "choices": [{"id": "accept", "label": "Allow once"}, {"id": "decline", "label": "Deny"}]}
```

**F5, a Codex file change.**

```json
{"type": "open", "request": "<32 hex>", "lifetime": 590,
 "context": {"Tool": "codex File change", "File": "notes-of-moss.md",
             "Change": "one line added, one line changed"},
 "choices": [{"id": "accept", "label": "Allow once"}, {"id": "decline", "label": "Deny"}]}
```

**F6, a question of a tool.** X9 decides the fields; this is the shape with one question that has labels to pick from.

```json
{"type": "open", "request": "<32 hex>", "lifetime": 590,
 "context": {"Tool": "codex Tool question", "Question": "Which folder should the note go in?"},
 "choices": [{"id": "option-1", "label": "The folder of the shed"},
             {"id": "option-2", "label": "The folder of the gate"},
             {"id": "terminal", "label": "Answer in the terminal"}]}
```

**F7, an elicitation as a form.** The fields are only shown, since a choice id cannot carry their values; X10 decides
what a field holds and whether it may be empty.

```json
{"type": "open", "request": "<32 hex>", "lifetime": 590,
 "context": {"Tool": "codex Elicitation", "Message": "Describe the new note.",
             "Fields": "Name of the note\nHow many lines"},
 "choices": [{"id": "terminal", "label": "Answer in the terminal"}]}
```

**F8, an elicitation as a link.** A link is not a text to answer, and whether the page may open one is a question of
its own. The shape here carries the terminal alone, and `cut` says that the link is not the whole ask. The address
itself is shown as text and is never a value that looks like a key.

```json
{"type": "open", "request": "<32 hex>", "lifetime": 590, "cut": true,
 "context": {"Tool": "codex Elicitation link", "Link": "an address of the scratch host"},
 "choices": [{"id": "terminal", "label": "Answer in the terminal"}]}
```

**F9, Codex's own question before a tool call.**

```json
{"type": "open", "request": "<32 hex>", "lifetime": 590,
 "context": {"Tool": "codex Question", "Question": "May I run the command in the scratch folder?"},
 "choices": [{"id": "yes", "label": "Yes"}, {"id": "no", "label": "No"},
             {"id": "terminal", "label": "Answer in the terminal"}]}
```

**F10, the question after a plan.** The same caution as F3: no choice to go on is shown until X13 has shown what Codex
asks after it.

```json
{"type": "open", "request": "<32 hex>", "lifetime": 590,
 "context": {"Tool": "codex Question", "Question": "The plan is ready. Shall I go on?"},
 "choices": [{"id": "terminal", "label": "Answer in the terminal"}]}
```

One last thing of the shape, for every family: the `scope` line of a choice says what the terminal does when that
choice **is** taken — the Gemini Deny row uses it for "Gemini stops what it was doing."
(`parlor_room/transcript_more.py`, `GEMINI_PERMISSION_CHOICES`). It is optional today, and the examples above leave
it out on some rows only by chance. Card 2 should give one for every choice, since a question of the agent stays open
until the person answers it in the terminal, and a line that says so is the only place the page can say it.