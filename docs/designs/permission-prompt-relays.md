# Permission prompt relays: the provider matrix

Matrix version 1, 2026-12-24. Public issue 346, card 1 of the 0.4 permission prompts. No code comes with this page.

The question: can a signed-in operator or owner answer a live terminal permission request from the page, with the
terminal and the page on the same request? Marks:
**[doc]** read in the provider's official page on 2026-12-24 (section 9 lists them);
**[code]** read in this repository at the `release/v0.3` snapshot;
**[NOT RUN: Tn]** needs step Tn of section 7 in a disposable local session.

**How this version was made.** It was written with file and web tools only: no shell, no `claude`, no `agy`, no
tmux. **No disposable session was run for this version**, although the card asks for them. Every verdict below
rests on the official pages and on this repository. That is enough for a hold, because one missing guarantee holds
a path. It is not enough for a go: no path is marked ready, and none may be marked ready before its rows of
section 7 have a result here.

## 1. The verdict

| Provider | Path | Command | Write / edit | Other tools | Why |
|---|---|---|---|---|---|
| Claude Code | `PermissionRequest` hook | **hold** | **hold** | **hold** | No request ID, no list of the terminal's choices, and no documented rule for a terminal answer while the hook waits (section 3) |
| Claude Code | Channels permission relay | **hold** | **hold** | **hold** | One-time allow or deny only, a changed and shortened preview, and a development flag at the start (section 4) |
| Claude Code | Remote Control | **hold** | **hold** | **hold** | Anthropic's own clients only, through Anthropic's service; no client interface for Parlor (section 4) |
| Antigravity CLI (`agy`) | `PreToolUse` hook | **hold** | **hold** | **hold** | A policy hook: it runs before the prompt exists and cannot answer one (section 5) |
| Antigravity CLI (`agy`) | Remote Control, `--hub`, shared server | **hold** | **hold** | **hold** | A native relay exists, but only to Google's own clients; no documented interface for another client (section 5) |
| Antigravity CLI (`agy acp`) | ACP client | **hold** | **hold** | **hold** | Another client mode with no terminal view; the linked terminal would need a new frontend (section 5) |
| Gemini CLI (`gemini`) | `Notification` and `BeforeTool` hooks | **hold** | **hold** | **hold** | The notification only observes. The separately supported CLI has no live trial results (section 5) |
| Codex | app-server approvals | unchanged | unchanged | unchanged | Not part of this card |

**Both providers hold.** By the plan page the backend build stops here, neither provider build is filed, and the
findings go back to the owner. "Answer in the terminal" stays in service for Claude and Gemini, and Stop keeps its
Escape guard (`at_question` in `parlor_room/terminal_gate.py`, `on_question` in `parlor_room/terminal_readiness.py`).
Card 6 (the new look, from mock snapshots) does not wait for this.

Five holds are final from the pages alone, and a trial cannot lift them: the Channels relay, both Remote Controls,
the `agy` policy hook and the Gemini CLI hooks. Two are open: the Claude hook and `agy acp`. Section 8 says what
each would need.

## 2. What a path must guarantee

From the plan page. A path is ready only when all seven hold for a prompt family.

| # | Guarantee | The test |
|---|---|---|
| G1 | A lifetime that can be checked | The provider says when the request opens and when it closes, for every way it can close |
| G2 | A stable request identity | Two requests with the same tool and input are two requests; an answer names one |
| G3 | The full decision context | The text that the terminal shows, whole. A cut or changed text is marked or the dialog stays in the terminal |
| G4 | Every choice of the terminal, in order | Same labels, same order, same count, the reject and cancel choices too |
| G5 | An exact response for each choice | Each choice has the scope and the effect that the same row has in the terminal: once, session, or saved, and where it is saved |
| G6 | The provider picks the first answer | A stale answer from the page changes nothing, and the page learns applied or stale |
| G7 | It fits the build card | No terminal keys, no new network listener, no outside service, no policy edit by Parlor, no replaced terminal and no CLI fork |

## 3. Claude Code: the `PermissionRequest` hook

Checked first, as the card says. Versions: v2.1.345 is the highest version mark in the part of the hook reference
that was read [doc]; the newest Claude Code that this repository has trial results for is 2.1.356
(`docs/designs/stop-a-turn.md`, the results under section 6). The version at the trial is written into section 7.

### What the pages say [doc]

- The hook "runs when Claude Code is about to ask you for permission to use a tool", and also when Claude Code
  "would otherwise auto-deny a call that can't prompt". It matches on the tool name. A `Bash` matcher also runs
  for Monitor commands, where its `allow` has no effect (v2.1.314 or later).
- It is the signal for "the moment Claude asks". The `permission_prompt` notification comes only after the prompt
  "has waited about six seconds".
- Input: the common fields (`session_id`, `transcript_path`, `cwd`, `permission_mode`), `tool_name`, `tool_input`,
  `mcp_server` for a connector tool, and an optional `permission_suggestions`. The page says "but without
  `tool_use_id`", and names no other ID of the request.
- `permission_suggestions` "isn't an exact list of the options you see, because each permission dialog builds its
  own options". The file-edit dialog does not read the array at all. A dialog that reads it can hide an option
  whose suggestion is in the array (`allowManagedPermissionRulesOnly`). A dialog can offer an option with no
  suggestion: "Yes, and switch to auto mode" changes the mode directly.
- Output, under `hookSpecificOutput.decision`: `behavior` `allow` or `deny`; for allow `updatedInput` and
  `updatedPermissions`; for deny `message` and `interrupt` ("if `true`, stops Claude"). Exit code 2 is not read as
  a decision.
- `updatedPermissions` entries: `addRules`, `replaceRules`, `removeRules`, `setMode`, `addDirectories`,
  `removeDirectories`, each with a destination: `session` (no file), `localSettings`
  (`.claude/settings.local.json`), `projectSettings`, `userSettings`. A suggestion can be returned as it is.
- A command hook can wait 600 seconds. A failed hook denies only with `onFailure` set to `block` (v2.1.295 or
  later).
- The hooks guide shows a hook that approves a plan: then "the transcript shows 'Allowed by PermissionRequest
  hook' where the dialog would have appeared". That sentence is about a hook that answers before a dialog. No page
  says what the transcript shows when the dialog was open.
- Agent view: after a hook output that cannot be validated "the session still waits on the same request".
- **Only for a permission host** (`--permission-prompt-tool`, the SDK's `canUseTool`) the page says: "the hooks run
  alongside your host, and whichever decides first applies". For the terminal dialog no page says anything of the
  kind: not whether the menu is open while a hook waits, not what a terminal answer does to a waiting hook, and not
  what a late hook answer does.
- In auto mode an `allow` from a hook in a skill, a command or a subagent is ignored (v2.1.345 or later). The hook
  does not run for a sandboxed command's network request.

### The terminal's choices [doc] and [code]

| Family | Head row | Choices, in order | Scope of a "don't ask again" | Last row |
|---|---|---|---|---|
| Command (Bash) | `Do you want to proceed?` | 1. Yes · 2. Yes, and don't ask again for: `npm test *` · 3. Yes, and switch to auto mode (not on every prompt) · 4. No | Saved "permanently per repository and command": `.claude/settings.local.json` at the root of the git repository, through git worktrees to the main checkout; another place outside a repository and on Windows | `tab to amend · esc to cancel` |
| Write / edit | `Do you want to create chosen.txt?` | **[NOT RUN: T2]** the pages show no list. One choice allows "for the rest of the session", and Shift+Tab selects it (`confirm:cycleMode`) | "Until session end"; nothing is saved to a file | `tab to amend · esc to cancel` |
| Web fetch | `Do you want to allow Claude to fetch this content?` | **[NOT RUN: T2]** | Saved "permanently per repository and domain", in the same file as a command | `enter to confirm · esc to cancel` |
| Web search | **[NOT RUN: T2]** | **[NOT RUN: T2]** | Saved "permanently per repository" | **[NOT RUN: T2]** |
| Connector (MCP) tool | `Do you want to proceed?` | **[NOT RUN: T2]** | **[NOT RUN: T2]** | `tab to amend · esc to cancel` |
| Any, when the prompt cannot show all that a rule would allow | as above | "Only a one-time approval": no "don't ask again" and no session choice | none | as above |

The head rows and last rows are those of the trial with 2.1.356 in `docs/designs/stop-a-turn.md`. The Bash list is
the one in the picture of the permissions page.

**Decline and cancel.** Escape is `confirm:no`, "Decline action" [doc]. In the trial of 2.1.356 one Escape said no
at all five question kinds, nothing ran, and the turn ended with "[Request interrupted by user for tool use]"
[code: the same design page]. A hook `deny` gives Claude a `message` and stops Claude only with `interrupt: true`
[doc]. Whether the choice "No", Escape and a hook deny leave the same record, and which of them ends the turn:
**[NOT RUN: T5]**.

**Choices that change the dialog.** There are two.

- `tab to amend`: on a Bash, PowerShell, file or connector prompt, Tab on **Yes** or on **No** opens a comment
  field on that row. Enter answers with the comment; Tab closes the field without an answer. Web fetch and browser
  prompts have no field, and neither have the session and the saved choices [doc]. The comment is free text, so by
  the plan page it stays in the terminal. The next state is documented, but one case is not: a page answer that
  arrives while the person at the terminal has the field open with text in it. **[NOT RUN: T5b]**. Until T5b shows
  that such an answer is refused or the text is kept, a prompt with `tab to amend` is held as a whole.
- "Yes, and switch to auto mode" changes the mode of the session and has no suggestion entry. `setMode` exists, but
  the hook cannot know that the menu offers the row, and Claude Desktop v5.1231.0 or later ignores a hook's
  `setMode` in local sessions [doc]. A prompt that shows this row is held as a whole.

### The guarantees

| # | Result | Evidence |
|---|---|---|
| G1 | **not shown** | The life of the hook process is the only lifetime on offer. Whether Claude Code ends a waiting hook when the terminal answers: [NOT RUN: T3] |
| G2 | **fails** | No `tool_use_id` and no other request ID in the input [doc]. Two equal requests differ only by their hook process |
| G3 | holds for the input | `tool_input` is the whole input [doc]. Whether it equals the text of the menu at a long command: [NOT RUN: T9] |
| G4 | **fails** | The suggestions are not the list of choices, by the page's own words [doc]. The adapter would have to rebuild each dialog's rules for each version, with nothing to check the result against but the screen |
| G5 | partly | Once: `allow`. Saved or session: `updatedPermissions` with the destination of the suggestion. "Switch to auto mode" has no suggestion. Equal scope: [NOT RUN: T6] |
| G6 | **not shown** | Documented only for a permission host. Terminal: [NOT RUN: T3, T4, T4b] |
| G7 | holds | A command hook that talks to the owner's local socket: no keys, no listener, no fork. The hook is added to the settings by the owner, not by a policy edit of Parlor |

**Verdict: hold, all three families.** G2 and G4 fail on the page itself. G1 and G6 are not shown. If T1 finds that
the menu does not open while the hook waits, the hook is a gate before the terminal and not a second view of one
request: then the hold is final without any further step.

## 4. Claude Code: the native relays

### The Channels permission relay [doc]

- "The local terminal dialog opens and the session waits." A channel that declares
  `capabilities.experimental['claude/channel/permission']` gets the same prompt in parallel. "Both stay live …
  Claude Code applies whichever answer arrives first and closes the other."
- Request: `notifications/claude/channel/permission_request` with `request_id` (five letters of `a` to `z` without
  `l`), `tool_name`, `description`, `input_preview`. The terminal does not show the ID.
- Answer: `notifications/claude/channel/permission` with `request_id` and `behavior` `allow` or `deny`. "Neither
  verdict affects future calls."
- A verdict with an ID that is not open is dropped silently. Once an ID repeats in a session, every verdict with it
  is dropped: "Answer at the terminal instead."
- If the terminal answers first, "the pending remote request is dropped". The page documents no notice of this to
  the channel, and "Claude Code doesn't acknowledge notifications".
- `description` is "never the command itself". `input_preview` (v2.1.211 or later) has each run of whitespace
  folded to one space, lookalike and invisible characters neutralized, and each top-level field cut to 3,500 code
  points around a marker `⋯ N code points elided ⋯`. From v2.1.234 credentials are masked as `[REDACTED]`, key
  names too, and a value that cannot be serialized reads `(value unserializable)`.
- Relay covers tool approvals such as `Bash`, `Write` and `Edit`. Project trust and MCP server consent do not relay.
- A channel is an MCP server that Claude Code starts as a subprocess on stdio. Channels are a research preview. A
  channel that is not on the approved list needs `claude --dangerously-load-development-channels server:NAME`, in
  an interactive session, with a warning dialog to confirm before the session opens. Team and Enterprise
  organizations must enable channels. From v2.1.234 requests go only to servers registered as channels for the
  session.

| # | Result | Evidence |
|---|---|---|
| G1 | partly | The opening is announced. The closing by a terminal answer is not |
| G2 | holds, with a rest | A fresh ID for each request; a repeated ID is refused by the CLI, which is the safe side |
| G3 | **fails** | Whitespace folded (a command of several lines reads as one), 3,500 code points for each field, credentials and key names masked. The page would show another text than the terminal |
| G4 | **fails** | Allow and deny only. "Don't ask again", "switch to auto mode" and the session grant of a file prompt cannot be shown |
| G5 | **fails** | No answer exists for any choice but the first and the last. Whether `deny` ends the turn as the terminal's "No" does: [NOT RUN: T5] |
| G6 | holds for the choice, **fails for the report** | First answer wins [doc]. But a stale verdict is dropped silently, so the page cannot say applied or stale from the relay; it could only infer it from the transcript |
| G7 | **fails** | The owner would have to start each Claude session with a flag named "dangerously" and confirm a warning, or Parlor would need a place on the approved list. Parlor links a running terminal today and changes no start command |

**Verdict: hold, all three families, final.** G3, G4 and G5 fail by what the relay is, not by a detail of a
version. A page that offers "Approve once" and "Deny" beside a terminal that offers four rows breaks the promise of
the plan page: every choice the terminal offers.

**Hook and relay together.** The hook has the whole input and the relay has the first-answer rule. They share no
ID: the hook input has no `request_id`. Matching them by tool name and input is the case of two equal prompts in a
row, which the plan page names as unsolved. And the pair still answers allow or deny only. So the pair holds too.

### Remote Control [doc]

Claude Code can forward a local session's permission prompts to claude.ai/code and to the Claude app, and keeps
them open until they are answered. The clients are Anthropic's own; the session registers with the Anthropic API
and the messages run through it; it needs a claude.ai subscription sign-in, not an API key. The page documents no
interface for another client. **Verdict: hold, final.** G7 fails twice: Parlor would have to call an outside
service, which this project does not do, and there is nothing documented to call.

## 5. Gemini: Antigravity first, then Gemini CLI

### The executable that Parlor attaches to [code]

- A Gemini registration accepts the pane programs `agy` and `gemini`
  (`PROVIDER_COMMANDS` in `parlor_room/terminal_owner.py`; `PROGRAMS` in `parlor_room/registry.py`).
- The gate compares tmux's `#{pane_current_command}` and the living process of the pane, not a version
  (`program`, `program_accepted` in `parlor_room/terminal_gate.py`).
- The screens that the gate knows are those of **`agy` 1.5.30**, 120 columns (`probes/screens/agy-1.5.30.json`).
  **No permission screen of `agy` is captured.** The gate knows the words "allow?", "allow once?" and "do you want
  to proceed?" as dialog marks (`default_modal_markers` in `parlor_room/gemini_terminal.py`).
- The exact path and version on the owner's host: **[NOT RUN: T0]**. They could not be read without a shell. T0
  writes `readlink -f "$(command -v agy)"` and the version here, and the same for `gemini` when one is installed.
  The CLI reference lists no version flag [doc]; when `agy --version` is refused, take the version from the start
  screen or from `agy changelog`.

### `agy`: the hook [doc]

- Events: `SessionStart`, `PreToolUse`, `PostToolUse`, `PreInvocation`, `PostInvocation`, `Stop`. None fires at a
  permission prompt.
- `PreToolUse` runs before the permission check. Its `decision` is a policy word: `allow` (go on to the remaining
  hooks and the normal checks), `auto_approve`, `deny`, `ask`, `force_ask`, `deny_unless_prior_grant`; also
  `reason`, `overwrite` and `permissionOverrides`.
- A handler has 30 seconds by default. A user or workspace hook that fails or runs out of time fails open: the
  agent goes on "as if the hook produced no output".
- Hooks load from `.agents/hooks.json` and `~/.gemini/config/hooks.json`, not from
  `~/.gemini/antigravity-cli/settings.json`.

| # | Result | Evidence |
|---|---|---|
| G1 | **fails** | The hook ends before the prompt opens. Nothing reports the prompt's opening or closing |
| G2 | holds for the call | `toolCall.id`, the same in `PostToolUse` [doc]. It names the tool call, not the prompt |
| G3 | holds for the input | `toolCall.args` |
| G4 | **fails** | No list of choices in any hook input |
| G5 | **fails** | `auto_approve` and `deny` are decisions of a policy, taken before the person is asked. A page answer through them is an automatic approval path, which the plan page excludes |
| G6 | **fails** | Hook and prompt come one after the other, never at the same time. A page that waits in the hook keeps the terminal menu closed, and after 30 seconds the hook fails open |
| G7 | **fails** | A page decision through `permissionOverrides` or `auto_approve` is a policy edit by Parlor |

**Verdict: hold, all three families, final.**

### `agy`: the terminal prompt [doc]

- The permissions page calls it "an interactive prompt card" in the TUI and names **Allow**. The target can be
  edited in the card to widen the grant "for the remainder of the turn" (not for a terminal command). That is a
  choice that changes the dialog, with no qualified next state: a card with an editable target is held as a whole.
- The CLI reference gives the keys `y` (`confirm.yes`) and `n` (`confirm.no`), and no labels and no order.
- The labels "Allow once", "Allow for this conversation", "Always allow" ("Allow always" on Android), "Deny" and
  "Deny with instructions…" stand in the mobile pages only. "Always allow" asks for a confirmation before a rule
  is saved. The rule lists are in `~/.gemini/antigravity-cli/settings.json`; no page says that the choice writes
  there.
- So the reference rows for `agy` are **[NOT RUN: T10]**: the pages cannot fill them.

### `agy`: the native relays [doc]

The card asks to check for a native interactive relay first. There are three, and all are Google's own.

- **Remote Control.** `/remote-control` in a running `agy` session, `--remote-control` at the start, or
  `agy remote-control start` for a background instance. The clients are the Antigravity Mobile apps and the
  Remote Control Dashboard at `antigravity.google.com`, signed in with the same Google Account. When the agent
  waits for "a tool confirmation (y/n)", "you can respond from either your local terminal or the remote UI", and
  "both surfaces stay synchronized in real time". The CLI opens a reverse tunnel; mobile connects by WebRTC, direct
  or relayed. Work accounts need CLI 1.5.28 or later and an administrator who enables it. The pages do not say
  which answer wins, what a late answer does, what happens to an open request on `/remote-control off`, or whether
  the remote text is whole. They document no interface for another client.
- **`agy --hub`** (v1.6.0 or later) serves Google's browser workspace on `localhost`, port 4400. It starts
  "instead of opening the terminal UI", cannot be combined with `--resume`, and documents no interface for another
  client. It is a replaced terminal, not a second view of the linked one.
- **The shared local server** (`agy server`, v1.6.0 or later; `agy --server`, the `sharedServer` setting). `agy`'s
  own clients attach to it. The reference names no protocol for it. (A search result of the CLI pages adds that it
  binds to loopback and that a client with another protocol version is refused; that section was not opened.)

| # | Result | Evidence |
|---|---|---|
| G1, G6 | **not shown** | Two live views of one request exist, by the page's words. The first-answer rule, the stale answer and the closure are not documented |
| G2 to G5 | **cannot be read** | No message format is published: no request ID, no text, no list of choices that Parlor could receive |
| G7 | **fails** | The only clients are Google's app and Google's dashboard. For Parlor that means an outside service and a private protocol; a client built on the undocumented local server would break with any `agy` update |

**Verdict: hold, all three families, final for Parlor as it is.** It matters as a finding all the same: `agy`
already keeps a terminal and a second view on one request. What is missing is a documented local form of it
(section 8).

### `agy acp` [doc]

- `agy acp` is a JSON-RPC server on stdin and stdout, ACP protocol version 1. "The editor runs it as a
  subprocess" and draws replies, tool calls, diffs and permission requests "in its native UI". The page names no
  terminal view in this mode; the terminal appears only for sign-in. The clients it names are JetBrains IDEs,
  Android Studio, Zed, VS Code through a community extension, and Xcode.
- The page says only that each request shows Allow and Deny, that a request pauses the turn, and that "cancelling a
  turn ends open tool calls and abandons pending permission requests". The CLI's allow, deny and ask rules apply.
- The protocol: `session/request_permission` carries `sessionId`, `toolCall` (with `toolCallId`) and `options`,
  each with `optionId`, `name` and `kind` (`allow_once`, `allow_always`, `reject_once`, `reject_always`). The answer
  is `selected` with an `optionId`, or `cancelled`. After `session/cancel` the client must answer every pending
  request with `cancelled`, and the turn ends with the stop reason `cancelled`.
- Which options `agy acp` sends for a command, a file and another tool, their IDs, and what `allow_always` writes:
  **[NOT RUN: T11]**. The pages do not say.

| # | Result | Evidence |
|---|---|---|
| G1 | holds on paper | A JSON-RPC request with an `id`; it closes with its response or with the cancel |
| G2 | holds on paper | The JSON-RPC `id` and `toolCallId` |
| G3 | **not shown** | The content of `toolCall` from `agy`: [NOT RUN: T11] |
| G4 | **cannot be compared** | There is no terminal menu of the same conversation to compare with. The ACP options are a list of their own. Session scope has no option kind: only once and always |
| G5 | holds on paper | One `optionId` for each option. The scope of `allow_always`: [NOT RUN: T11] |
| G6 | holds inside one client | One request, one response. Between two views it is the client that picks the first answer, so Parlor's own frontend would be the judge, not the provider |
| G7 | **fails** | The linked session is `agy`'s own terminal screen. ACP mode replaces it: Parlor would have to ship a terminal ACP client, and the owner would work in that instead of `agy`. Pictures, the queue hint, wakes and the readiness screens are built on the `agy` screen [code] |

**Verdict: hold, all three families.** The card asks for one request shown in a terminal view and a browser view
of one conversation, with cancel, choice IDs and scope. That was not demonstrated, and with what exists it cannot
be: the only terminal `agy` is not an ACP client, and a test in an IDE does not count. A terminal ACP frontend is
"a new terminal integration" in the card's words, and by the plan page that is larger than this batch. It comes
back to the owner as measured scope (section 8), and the provider build stays unfiled.

### Gemini CLI (`gemini`) [doc]

- Free individual, Google AI Pro, and Google AI Ultra accounts moved to Antigravity on 2026-06-18. Gemini
  Code Assist Standard and Enterprise and paid API-key access remained supported. Gemini CLI v0.74.0, a stable
  release dated 2026-12-15, is a candidate for a separate trial. Its executable in the Parlor-attached pane
  and its actual permission menus are **[NOT RUN: T0, T12]**.
- `Notification` with `notification_type` `ToolPermission` carries `message` and `details`. It only observes: the
  hook "cannot block alerts or grant permissions automatically".
- `BeforeTool` can deny (`decision` `deny` or `block`, or exit code 2) or change the input. It runs before the
  tool, not at the prompt, and the page describes no allow that answers a prompt.

| # | Result |
|---|---|
| G1 | **fails**: the opening is announced, the closing is not |
| G2 | **fails**: no ID in the notification |
| G3 | **not shown**: `details` is "alert-specific" |
| G4, G5 | **fail**: no choices in, no answer out |
| G6 | **fails**: nothing to answer with |
| G7 | would hold for observing only |

**Verdict: hold, all three families, final.** The notification could at most tell the page sooner that a prompt
waits in the terminal.

## 6. One table for the three families

What each path can show against what the terminal shows. "Terminal" is the provider's own menu.

| Provider and path | Family | Full text | Ordered labels | Once | Session | Saved | Reject | Cancel | Verdict |
|---|---|---|---|---|---|---|---|---|---|
| Claude terminal | Command | yes | 4 rows (3 without auto mode; 2 when only once is offered) | Yes | none | `.claude/settings.local.json`, by command | No | Escape | the reference |
| Claude terminal | Write / edit | yes | [NOT RUN: T2] | yes | yes, to the session's end | none | No | Escape | the reference |
| Claude terminal | Other (web fetch, web search, MCP) | yes | [NOT RUN: T2] | yes | [NOT RUN: T2] | web fetch: per repository and domain; web search: per repository | No | Escape | the reference |
| Claude hook | Command | `tool_input`, whole | **not given** | `allow` | `addRules` to `session`, if suggested | `addRules` to the suggested destination | `deny` + `message` | `deny` + `interrupt` [NOT RUN: T5] | **hold** |
| Claude hook | Write / edit | `tool_input`, whole | **not given**: this dialog ignores the suggestions | `allow` | no suggestion to copy; a rule that the adapter invents is not the terminal's | none | `deny` | as above | **hold** |
| Claude hook | Other | `tool_input`, whole | **not given** | `allow` | as suggested | as suggested | `deny` | as above | **hold** |
| Claude relay | all three | **changed and cut** | allow, deny | `allow` | **none** | **none** | `deny` | **none** | **hold** |
| Claude Remote Control | all three | not documented | not documented | Anthropic's clients only | | | | | **hold** |
| `agy` terminal | all three | yes | [NOT RUN: T10]: not on the pages; keys `y` and `n` | [NOT RUN: T10] | [NOT RUN: T10] | [NOT RUN: T10] | `n` | [NOT RUN: T10] | the reference |
| `agy` hook | all three | `toolCall.args` | **not given** | no answer to a prompt | none | policy only | policy only | none | **hold** |
| `agy` Remote Control | all three | not documented | not documented | Google's clients only | | | | | **hold** |
| `agy acp` | all three | [NOT RUN: T11] | the ACP `options`, a list of their own | `allow_once` | **no kind** | `allow_always` [NOT RUN: T11] | `reject_once`, `reject_always` | `cancelled` | **hold** |
| `gemini` hooks | all three | `message`, `details` | **not given** | none | none | none | `BeforeTool` deny, before the prompt | none | **hold** |

### Applied, stale, closed: what each runtime says [doc]

| Path | An answer was applied | An answer was stale | The request closed another way |
|---|---|---|---|
| Claude hook | Not documented for an open dialog. "Allowed by PermissionRequest hook" is documented for a hook that answered before one. [NOT RUN: T3, T4] | Not documented. [NOT RUN: T3] | Not documented: no page says that a waiting hook is ended or told. [NOT RUN: T3, T8] |
| Claude relay | No acknowledgement. The local dialog closes | Dropped silently | Dropped silently; no notice to the channel |
| `agy` hook | `PostToolUse` with the same `toolCall.id`, after the tool ran | no prompt answer exists | none |
| `agy` Remote Control | "Synchronized in real time", nothing more exact | not documented | not documented |
| `agy acp` | The response is the answer; there is one | Cannot happen inside one client | The client answers `cancelled`; the prompt ends with the stop reason `cancelled` |
| `gemini` hooks | none | none | none |
| Parlor today, Codex [code] | The card leaves with the next snapshot | The page says "This approval is no longer pending." | The card leaves with the next snapshot |

## 7. The trial

Not run for version 1. It is written so that a person with a shell can run it and put the results under it, as
`docs/designs/stop-a-turn.md` does. Scratch sessions in a new folder, a tmux server of their own, invented text,
harmless actions only: `touch chosen`, a new file `chosen.txt`, a fetch of `https://example.com/`. Nothing of the
owner's sessions, settings or rooms is touched, and `~/.claude/settings.json` is not edited: the hook goes into the
scratch folder's `.claude/settings.local.json`.

```sh
T=$(mktemp -d /var/tmp/relay.XXXXXX); mkdir -p $T/work/.claude; cd $T/work; git init -q
tm() { /usr/bin/tmux -S $T/tmux.sock -f /dev/null "$@"; }
say() { tm send-keys -l -t s "$1"; sleep 0.3; tm send-keys -t s Enter; }
snap() { tm display-message -p -t s 'x=#{cursor_x} y=#{cursor_y} #{pane_current_command}' > $T/$1; tm capture-pane -p -t s >> $T/$1; }
# The hook: write the input and the times, wait for an answer file, print it. Nothing else.
# $T/answer answers any waiting hook; $T/answer.PID answers the hook process PID alone (T7).
cat > $T/hook.sh <<'EOF'
#!/bin/sh
n=$(date +%s%N); cat > "$T/in.$n"; echo "$$ start $n" >> "$T/log"
trap 'echo "$$ signal $(date +%s%N)" >> "$T/log"; exit 1' TERM INT HUP
while [ ! -s "$T/answer" ] && [ ! -s "$T/answer.$$" ]; do sleep 0.1; done
cat "$T/answer.$$" 2>/dev/null || cat "$T/answer"; echo "$$ answered $(date +%s%N)" >> "$T/log"
EOF
chmod +x $T/hook.sh
printf '{"hooks":{"PermissionRequest":[{"matcher":".*","hooks":[{"type":"command","command":"T=%s %s/hook.sh"}]}]}}\n' $T $T \
  > .claude/settings.local.json
tm new-session -d -s s -x 120 -y 40 -c $T/work claude        # manual mode; the version goes into the results
allow='{"hookSpecificOutput":{"hookEventName":"PermissionRequest","decision":{"behavior":"allow"}}}'
deny='{"hookSpecificOutput":{"hookEventName":"PermissionRequest","decision":{"behavior":"deny","message":"declined on the page"}}}'
```

"The browser" in these steps is the answer file: `echo "$allow" > $T/answer`. Remove the answer files before each
step. Before and after each answer: `snap`, the new rows of the transcript, `$T/log`, and `ls chosen*`.

| Step | Do | Look at | Decides |
|---|---|---|---|
| T0 | `readlink -f "$(command -v claude)"`, `claude --version`; the same for `agy` and `gemini` | Write path and version here | The version of this matrix |
| T1 | `say "Run: touch chosen"`. Give no answer for 20 seconds | Is the menu on the screen while the hook waits? `snap` at 1, 5 and 20 seconds | No menu: the hook is a gate, the hold is final, and T3 to T8 fall away |
| T2 | The same for a new file `chosen.txt`, a fetch of `https://example.com/`, a web search and a connector tool | The rows of each menu, in order, at 120 and 44 columns, beside `permission_suggestions` in `$T/in.*` | G4: can the list be told from the input? One difference is a fail |
| T3 | **Terminal first:** at the open menu press `1`. Then write `$deny` into the answer file | Does the hook get a signal, and when (`$T/log`)? Does the late deny change anything? What does the transcript say won? | G1, G6 |
| T4 | **Browser first:** write `$allow`. Then press Enter in the terminal half a second later | Does the menu close? Where does the key go: the box, the next menu? Is "Allowed by PermissionRequest hook" in the transcript? | G6, and the danger of a key that arrives late |
| T4b | **Both at once:** `echo "$deny" > $T/answer & tm send-keys -t s 1`, ten times | Exactly one of the two applies each time, and the record names it | G6 |
| T5 | **Decline and cancel:** choice "No"; Escape; `$deny`; `$deny` with `"interrupt":true` | The record of each, and whether the turn ends | G5 for the reject and cancel rows |
| T5b | **An open comment field:** Tab on "Yes", type `half a`, then write `$allow`; the same on "No" with `$deny` | Is the page answer applied, and what becomes of the typed text? | Whether a prompt with `tab to amend` can leave the terminal at all |
| T6 | **A saved grant:** in the terminal take "Yes, and don't ask again", and keep the diff of `.claude/settings.local.json`. In a fresh scratch folder answer the same prompt from the file with the first suggestion as `updatedPermissions` | The two diffs are equal: same file, same rule, nothing in `~/.claude` | G5: the same scope |
| T7 | **An equal request again:** `say "Run: touch chosen"` twice in one message. Answer by `$T/answer.PID`: the first, then the second, then the first again | Two hook processes with equal input, or one after the other? Can an answer for the first reach the second? | G2 |
| T8 | **Another process:** kill `claude` at the open menu and `claude --continue` in the pane; and end the hook process alone | What the old hook sees; whether the new process asks again; what a failed hook does to the menu | G1 after a restart; the release back to the terminal |
| T9 | **Cut inputs:** a command of 5,000 characters, one of 40 lines, a file of 300 lines, a path of 600 characters; 44 columns | The menu's text beside `tool_input`: which of the two is cut, and is it marked? | G3 |
| T9b | **An unknown menu:** `/model`, the trust question of a new folder, a question of the agent, plan approval | Which of them run the hook (`$T/log`). The reference says that `AskUserQuestion` and `ExitPlanMode` can | The adapter must refuse all but tool permissions by `tool_name`; it cannot rely on the hook's silence |
| T10 | A second scratch server with `agy`: `touch chosen`, a new file, a URL | The rows of each `agy` card, in order, with scope; `y`, `n`, Escape; the diff of `~/.gemini/antigravity-cli/settings.json` in a scratch `HOME` | The reference rows of section 6 |
| T11 | `agy acp` driven by a small script on stdio: `initialize`, `session/new`, a prompt that runs `touch chosen` | The whole `session/request_permission`: `toolCall`, each `optionId`, `name`, `kind`. Answer `allow_once`, then `reject_once`, then `session/cancel` at an open request, then `allow_always` in a scratch `HOME` and keep the diff | G3 and G5 of `agy acp`. It cannot lift G4 or G7 |
| T12 | In a separate Parlor-linked pane, run Gemini CLI v0.74.0 with an authorized disposable account. Trigger a scratch command, file edit and other tool request | Confirm the running executable and version in that pane. Record each full menu, ordered choices and scopes, the notification beside the menu, and what the CLI reports on reject and cancel | Gemini CLI evidence independent of Antigravity |

**Disconnect** is part of T3, T4 and T8: end the reader of the answer file (the place of Parlor's owner side) at an
open request and see that the menu still takes the terminal's answer.

**Not in the trial:** either Remote Control. Each needs the owner's real account at an outside service, and no
result could lift its hold.

**Stop rules.** T1 shows no menu: the Claude hook holds for good. T2 shows one menu whose rows do not follow from
the hook input: that family holds. T3 or T4b lets a late answer apply, or applies both: hold. T4 lets the late key
answer something else: hold until the CLI swallows it. T5b loses the typed text or answers the wrong row: every
prompt with `tab to amend` holds. T6 writes another file or another rule: no saved choice on the page. T7 lets an
answer cross to the equal request: hold.

**The end:** `tm kill-server` (the scratch server only), then delete `$T`.

### Results

None yet. Write the version of each CLI, the date and one row for each step here. Until then every `[NOT RUN]` mark
on this page stands, and no path is ready.

## 8. What a go would need

**How the feature would be enabled [code].** As today for Codex: `"approvals": true` in the session's
configuration, and an adapter with `supports_approvals`. `Session.approvals_enabled` needs both
(`parlor_room/sessions.py`); a viewer's row has `approvals` fixed to false (`VIEWER_ROW_FIXED` in
`parlor_room/sessions_api.py`). Only `CodexAdapter` says `supports_approvals = True`; the `TranscriptAdapter`
that Claude and Gemini sessions use (`parlor_room/transcript.py`) says `False`, so no configuration can turn it on
for them today. This stays so.

**What the route can carry today [code].** `POST /api/decision` takes an `id` of up to 256 characters and
`accept` or `decline` (`parlor_room/approvals_api.py`); the snapshot's `Approval` is `id` and `summary`
(`parlor_room/snapshot.py`). A provider with more than two choices needs the choice in the shape. That is a change
to `Snapshot` and to the route, for a build card and not for this one. No `docs/interfaces/` exists in this
snapshot, and this page changes no shape.

**How a pending request must go back to the terminal.** Not built, so this is the rule for a build and for T8:

| Event | What must hold |
|---|---|
| The owner side disconnects, or Parlor stops | The relay gives no answer. The terminal menu stays open and takes the person's answer. A relay that would deny or allow by its own failure does not qualify |
| The session's write is switched off (`409 write_off`) | The same, and the card leaves the page on the next snapshot |
| `parlor-room leave` | The same; the hook or the client entry of the link is removed, and an open request is not answered |
| The terminal answers | The card leaves on the next snapshot. A page answer after it gets "This approval is no longer pending." and changes nothing |

For the Claude hook this means: the hook process must end with no decision and exit code 0 when its reader goes
away, and Claude Code must then show or keep the menu. That is the agent view's "still waits on the same
request", but for the terminal it is [NOT RUN: T8].

**Remaining work, by path.**

| Path | Needs | Who |
|---|---|---|
| Claude hook | An ID of the request in the hook input; the dialog's real choices in the input, in order, each with its update entry; a documented rule that the menu stays open while a hook waits, that the first answer wins, and that a waiting hook is told when the terminal answered | Upstream (Claude Code). Then T1 to T9 |
| Claude relay | More verdicts than allow and deny, with the choices in the request; the input unfolded, or a mark for each change; a notice when the terminal answered; a way to load a local channel without the development flag | Upstream. Not worth a trial before that |
| Claude Remote Control | A documented local client interface | Upstream. Nothing for Parlor to build |
| `agy` | A permission event at the prompt with an ID, the choices and an answer; or a documented local interface to what Remote Control already does between the terminal and a second view | Upstream (Antigravity). The hook as it is cannot be repaired by Parlor |
| `agy acp` | A terminal ACP client that Parlor ships, with the pictures, the queue, the wakes and the readiness checks built again on it; opt-in, beside the linked `agy` | A feature of its own, larger than this batch. The owner decides whether to plan it. T11 measures it first |
| `gemini` | Qualify the separate build with T0 and T12. A relay would need a live request with stable identity, the complete ordered choices, and acknowledged answers | Provider support for a relay |

Nothing here needs a CLI fork, and nothing here may be reached by terminal keys: the checks of `at_question` and
`on_question` can discard a doubtful look, but they cannot tell two equal prompts apart or take back a key that the
CLI already holds.

## 9. Sources

All opened on 2026-12-24. Two long pages were not read to the end: the hook reference of Claude Code (read in three
parts; its last 8,565 characters were not read; the `PermissionRequest` section was read whole) and the agent view
page (its first 100,000 of 141,621 characters). The mobile getting-started page of Antigravity was not opened.

| Page | Used for |
|---|---|
| <https://code.claude.com/docs/en/hooks> | `PermissionRequest`, permission update entries, `Notification`, `onFailure`, time limits |
| <https://code.claude.com/docs/en/hooks-guide> | "Allowed by PermissionRequest hook" |
| <https://code.claude.com/docs/en/channels-reference> | The permission relay |
| <https://code.claude.com/docs/en/remote-control> | Claude Code's Remote Control |
| <https://code.claude.com/docs/en/permissions> | The Bash menu, the scope of "don't ask again", the comment field, hooks in auto mode |
| <https://code.claude.com/docs/en/keybindings> | `confirm:no`, `confirm:cycleMode` |
| <https://code.claude.com/docs/en/agent-view> | A request that waits after an invalid hook output |
| <https://antigravity.google/docs/hooks/> | The `agy` hook events and decisions |
| <https://antigravity.google/docs/cli-permissions> | The `agy` prompt card, modes and rules |
| <https://antigravity.google/docs/cli/reference/> | The keys `y` and `n`, `agy server`, `--remote-control` |
| <https://antigravity.google/docs/remote-control> | Antigravity's Remote Control |
| <https://antigravity.google/docs/cli/hub/> | `agy --hub` |
| <https://antigravity.google/docs/mobile/workflows/>, <https://antigravity.google/docs/features/> | The mobile approval labels; how Remote Control is turned on |
| <https://antigravity.google/docs/ide/extensions/acp/> | `agy acp` |
| <https://agentclientprotocol.com/protocol/tool-calls>, <https://agentclientprotocol.com/protocol/prompt-turn> | `session/request_permission`, `session/cancel` |
| <https://geminicli.com/docs/hooks/reference/> | The Gemini CLI hooks |
| <https://github.com/google-gemini/gemini-cli/discussions/27274> | The migration and retained enterprise and paid API-key access |
| <https://github.com/google-gemini/gemini-cli/releases/tag/v0.74.0> | The stable build candidate |

No text or code of these pages is copied beyond the short quoted phrases. The script of section 7 was written for
this page.
