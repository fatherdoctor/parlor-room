# Permission prompt relays: the provider matrix

Matrix version 3, 2026-12-26 (version 2: 2026-12-25; version 1: 2026-12-24). Public issue 346, card 1 of the 0.4
permission prompts. Version 3 adds [what was built](#what-was-built) and
[new measurements](#measured-on-2026-12-26-with-claude-code-21358); the other sections stay as of version 2.

The question: can a signed-in operator or owner answer a live terminal permission request from the page, with the
terminal and the page on the same request? Marks:
**[doc]** read in the provider's official page on 2026-12-24 (section 9 lists them);
**[code]** read in this repository at the `release/v0.3` snapshot;
**[NOT RUN: Tn]** needs step Tn of section 7 in a disposable local session.

**How this version was made.** Version 1 (2026-12-24) was written with file and web tools only, from official
pages and this repository, with no disposable session run. For version 2 (2026-12-25), the Claude Code steps T0 to
T9b in section 7 were run by hand in disposable local sessions; Gemini steps T10 to T12 were not run, and missing
Gemini runs leave their hold standing.

## 1. The verdict

| Provider | Path | Command | Write / edit | Other tools | Why |
|---|---|---|---|---|---|
| Claude Code | `PermissionRequest` hook ("Allow once" and "Deny" only) | **go** | **go** | **go** | Decided by the owner (2026-12-25 12:17): page offers "Allow once" and "Deny" for tool permissions and states other choices are in the terminal; `AskUserQuestion`, plan approval, and unknown tools stay in the terminal; no saved choice; typed terminal comment is lost (known limit) |
| Claude Code | `PermissionRequest` hook (full choice list) | **hold** | **hold** | **hold** | Commands fail G4 and G5 (suggestions and saved rule differ from terminal menu, sections 3 and 7); MCP and 44 columns not run |
| Claude Code | Channels permission relay | **hold** | **hold** | **hold** | One-time allow or deny only, a changed and shortened preview, and a development flag at the start (section 4) |
| Claude Code | Remote Control | **hold** | **hold** | **hold** | Anthropic's own clients only, through Anthropic's service; no client interface for Parlor (section 4) |
| Antigravity CLI (`agy`) | `PreToolUse` hook | **hold** | **hold** | **hold** | A policy hook: it runs before the prompt exists and cannot answer one (section 5) |
| Antigravity CLI (`agy`) | Remote Control, `--hub`, shared server | **hold** | **hold** | **hold** | A native relay exists, but only to Google's own clients; no documented interface for another client (section 5) |
| Antigravity CLI (`agy acp`) | ACP client | **hold** | **hold** | **hold** | Another client mode with no terminal view; the linked terminal would need a new frontend (section 5) |
| Gemini CLI (`gemini`) | `Notification` and `BeforeTool` hooks | **hold** | **hold** | **hold** | The notification only observes. The separately supported CLI has no live trial results (section 5) |
| Codex | app-server approvals | unchanged | unchanged | unchanged | Not part of this card |

**Claude Code goes for the decided small path; Gemini holds.** By the project owner's decision (2026-12-25 12:17),
for Claude Code the page offers only **"Allow once"** and **"Deny"** for all tool permissions, and says that the
other choices are in the terminal; no saved choice is offered. `AskUserQuestion`, plan approval, and unknown tools
stay in the terminal. A comment typed at the terminal in that moment is lost without notice (a known limit). Under
the plan page's full-choice requirement ("every choice the terminal offers"), commands and the full list of choices
stay on **hold**.

**Gemini (`agy` and `gemini`) stays on hold.** Steps T10 to T12 were not run; missing Gemini runs are no finding,
and their verdict is **hold**. "Answer in the terminal" stays in service for Gemini and for Claude prompts that stay
in the terminal, and Stop keeps its Escape guard (`at_question` in `parlor_room/terminal_gate.py`, `on_question` in
`parlor_room/terminal_readiness.py`). Card 6 (the new look, from mock snapshots) does not wait for this.

Five holds are final from the pages alone, and a trial cannot lift them: the Channels relay, both Remote Controls,
the `agy` policy hook and the Gemini CLI hooks. The Claude hook is no longer an open question: its small "Allow
once" / "Deny" path is **go** (decided 2026-12-25 12:17), and its full choice list stays on **hold**. `agy acp`
(T11), `agy` (T10), and `gemini` (T0, T12) were not run and remain on **hold**; section 8 says what each would need.

**Changed in version 3:** "all tool permissions" above and "Other tools: go" in the table are wider than what was
built: the page takes five tools, and no connector tool.

## What was built

The small path: the page answers "Allow once" or "Deny" for `Bash`, `Write`, `Edit`, `WebFetch` and `WebSearch`. All
else stays in the terminal, helper agents and Gemini included. It is off until the owner of an agent turns it on
([Linking agents](../linking-agents.md#answer-claude-codes-permission-questions-from-the-page)); the checks are in
[Security model](../security-model.md#input-gates).

| Piece | File in `parlor_room/` |
|---|---|
| The command `permissions`, the hook, and the look into the transcript | `onboard/claude_permissions.py` |
| The private socket of the helper, one request ID and one answer | `permission_relay.py`, `onboard/attend.py` |
| The field `approvals` of the link | `registry.py` |
| The card's data, the answer, and the lines of answered requests | `transcript.py`, `approvals_api.py` |
| The card and the lines | `web/approvals/` |

## Measured on 2026-12-26 with Claude Code 2.1.358

- The hook input has `session_id`, `transcript_path`, `cwd`, `tool_name`, `tool_input`, `permission_suggestions` and
  `hook_event_name`, and for a helper agent also `agent_id`. It has no ID of the call.
- "Yes" at the terminal: the hook hears nothing and runs on. The transcript at once gets a `call-started` row with
  `toolUseId`, `name` and `input`, and later the result, a `user` record with `permissionDecision`
  (`source: user_temporary`). WebSearch writes no `call-started` row.
- "No", Escape and the end of Claude Code: the hook gets a signal.
- Allow by the hook: `call-started` at once, about 0.3 s later an attachment `hook_permission_decision` with `allow`,
  then a result whose `permissionDecision.source` is `hook`. Deny: the same attachment with `deny`, no `call-started`,
  and a result with `is_error`.
- **Unlike version 2:** when one message holds several calls, the `assistant` record with a `tool_use` block can come
  only after the menu was answered. So the hook finds its call by tool and input, and `call-started` is the first sign
  that the terminal answered.
- Two equal calls are asked one after the other. The second hook starts after the first call has its `call-started`
  row.
- The `input` of a `tool_use` row can lack a field with a default value (`replace_all` of Edit) that the hook input has.

## 2. What a path must guarantee

From the plan page. The full-choice contract requires all seven guarantees for each prompt family. Section 1 records the owner's separate two-choice decision.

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
that was read [doc]; `docs/designs/stop-a-turn.md` has results for 2.1.356. The live trial in section 7 (T0 to T9b)
ran on 2026-12-25 with **Claude Code 2.1.358** (model Haiku 5.5, manual mode, project and local settings only, no
MCP server, 120 columns, an isolated terminal server, invented files; the user settings file had the same checksum
before and after).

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
  says what the transcript shows when the dialog was open (observed in T4/T4b, section 7).
- Agent view: after a hook output that cannot be validated "the session still waits on the same request".
- **Only for a permission host** (`--permission-prompt-tool`, the SDK's `canUseTool`) the page says: "the hooks run
  alongside your host, and whichever decides first applies". For the terminal dialog no page says anything of the
  kind: not whether the menu is open while a hook waits, not what a terminal answer does to a waiting hook, and not
  what a late hook answer does (observed in T1, T3, T4, T4b, section 7).
- In auto mode an `allow` from a hook in a skill, a command or a subagent is ignored (v2.1.345 or later). The hook
  does not run for a sandboxed command's network request.

### The terminal's choices [doc], [code] and section 7 (T2, T6, 120 columns)

| Family | Head row | Choices, in order (T2 at 120 columns) | Scope / suggestions in T2 and T6 | Last row |
|---|---|---|---|---|
| Command (Bash) | `Do you want to proceed?` | 1. Yes · 2. `Yes, and always allow access to FOLDER from this project` (for `touch`) or `Yes, and don't ask again for: python3 *` · 3. `Yes, and switch to auto mode` · 4. No | `touch` suggestions: `addDirectories` (session) + `setMode acceptEdits`; menu has no accept-edits row, auto-mode row has no suggestion, and row 2 wrote nothing to `.claude/settings.local.json` (next `touch` asked again). For `python3 -c 'print(9)'`, menu saved `Bash(python3 *)`, while first suggestion saved `Bash(python3 -c 'print\(9\)')` in `.claude/settings.local.json` | `tab to amend · esc to cancel` |
| Write / edit | `Do you want to create chosen.txt?` | 1. Yes · 2. `Yes, and switch to accept edits ... for this session (shift+tab)` · 3. No | Suggestion: `setMode acceptEdits` (`session`). Fitted in T2 (write and edit) | `tab to amend · esc to cancel` |
| Web fetch | `Do you want to allow Claude to fetch this content?` | 1. Yes · 2. `Yes, and don't ask again for example.com` · 3. `No, and tell Claude what to do differently` | Suggestion: rule `WebFetch(domain:example.com)`, `localSettings`. Fitted in T2 | `enter to confirm · esc to cancel` |
| Web search | — | 1. Yes · 2. `Yes, and don't ask again for Web Search commands in FOLDER` · 3. No | Suggestion: rule `WebSearch`, `localSettings`. Fitted in T2 | — |
| Connector (MCP) tool | `Do you want to proceed?` | **[NOT RUN: T2]** | **[NOT RUN: T2]** | `tab to amend · esc to cancel` |
| Any, when the prompt cannot show all that a rule would allow | as above | "Only a one-time approval": no "don't ask again" and no session choice [doc] | none | as above |

44 columns was not run in T2.

**Decline and cancel (T5 and transcript record).** Escape is `confirm:no`, "Decline action" [doc]. In T5, terminal
"No" and Escape both signaled the hook process at once, nothing ran, and the turn ended with `[Request interrupted
by user for tool use]`. A page `deny` without `interrupt: true` stopped the tool, passed the message to Claude,
kept the turn going, and recorded `hook_permission_decision` (`deny` and `toolUseID`) in the transcript. A page
`deny` with `interrupt: true` left no `hook_permission_decision` entry (the same record as terminal "No") and ended
the turn. A terminal "Yes" left the tool result alone.

**Choices that change the dialog (T5b).**

- `tab to amend`: on a Bash, PowerShell, file or connector prompt, Tab on **Yes** or on **No** opens a comment
  field on that row. Enter answers with the comment; Tab closes the field without an answer. Web fetch and browser
  prompts have no field, and neither have the session and the saved choices [doc]. In T5b, when the comment field
  was open with typed text (`"half a"` on Yes, `"half b"` on No), both a page `allow` and a page `deny` applied, and
  **the typed text was lost without a word**. For the decided small path ("Allow once" and "Deny" only), the owner
  accepted this loss as a known limit.
- "Yes, and switch to auto mode" changes the mode of the session and has no suggestion entry. `setMode` exists, but
  the hook cannot know that the menu offers the row, and Claude Desktop v5.1231.0 or later ignores a hook's
  `setMode` in local sessions [doc]. In the decided small path, no saved or mode-switch choice is offered on the
  page.

### The guarantees (after T0 to T9b)

| # | Result | Evidence |
|---|---|---|
| G1 | **partly** | Terminal "No", Escape (T5), and ending Claude (T8) signal/end the hook process at once. Terminal "Yes" (T3) runs the tool while the hook gets NO signal and keeps waiting; the transcript shows the tool result. Killing the hook alone (T8) keeps the menu open and terminal "Yes" works |
| G2 | **no ID in hook input; sequential in practice** | No `tool_use_id` in the hook input [doc]. In T7, two equal calls in one message prompt one after the other, each with its own hook process; both calls stand in the transcript with their IDs before they are answered (**not always, see version 3**), and a second answer for the first reaches nothing |
| G3 | **holds** | `tool_input` is whole [doc]. In T9, a 1,766-character one-line command was cut with `…` in the menu while `tool_input` had all of it, and a 42-line command showed `↑ 11 more lines` on screen while `tool_input` had all. Not run: 5,000-character command, 44 columns, 300-line file, 600-character path |
| G4 | **fails for commands** | In T2, `touch` had `addDirectories` + `setMode acceptEdits` suggestions while the menu showed no accept-edits row and showed an auto-mode row with no suggestion. Write, edit, fetch and search fitted in one trial each at 120 columns. MCP tool and 44 columns not run |
| G5 | **once-allow and deny hold; saved command grant fails** | `allow` once and `deny` (with or without `interrupt: true`) hold (T4, T5). In T6, for `python3 -c 'print(9)'` the menu saved `Bash(python3 *)` in `.claude/settings.local.json`, while the first suggestion saved `Bash(python3 -c 'print\(9\)')`; `touch`'s "always allow access to FOLDER" wrote nothing there and asked again |
| G6 | **holds** | Held in all 12 tries (T3, T4, T4b: 1 terminal-first, 1 page-first, 10 simultaneous with 6 terminal and 4 page). Exactly one answer applied each time; a late answer changed nothing. In T4, page allow closed the menu at once (`Allowed by PermissionRequest hook`). In T4b, a late `1` stayed unsent in the message box when the page won. No explicit stale acknowledgment was observed |
| G7 | **holds** | A command hook talking to the owner's local socket needs no terminal keys, no new listener and no CLI fork. In T9b, `AskUserQuestion` ran the hook while `/model` and folder trust did not; the adapter must filter non-permission tools by `tool_name` (plan approval was not run and also stays in the terminal) |

**Verdict:**
- **Full choice list: hold.** Commands fail G4 and G5 (terminal choices and saved rules do not match hook
  suggestions), and MCP, plan approval, and 44 columns were not run.
- **Small path ("Allow once" and "Deny" only): GO.** Decided by the project owner (2026-12-25 12:17): for Claude
  Code the page offers only **"Allow once"** and **"Deny"** for all tool permissions, and says that the other
  choices are in the terminal. `AskUserQuestion`, plan approval, and unknown tools stay in the terminal. No saved
  choice is offered. Losing a comment typed at the terminal in that moment is a known limit (T5b). This decision
  replaces every earlier statement that called the Claude hook open.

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
| Claude terminal | Command | truncated in both long cases (T9) | 4 rows (`touch` / `python3 *` in T2; 3 without auto mode; 2 when only once is offered) | Yes | unverified (`touch` row 2 wrote no rule to local settings and the next call prompted in T6) | `.claude/settings.local.json`, by command (`Bash(python3 *)` in T6) | No | Escape | the reference |
| Claude terminal | Write / edit | yes | 3 rows in T2 (120 cols): Yes; accept edits for session (shift+tab); No | Yes | yes, to the session's end | none | No | Escape | the reference |
| Claude terminal | Other (web fetch, web search, MCP) | yes | fetch and search: 3 rows in T2 (120 cols); MCP: [NOT RUN: T2] | Yes | none for fetch/search; MCP: [NOT RUN: T2] | fetch: `.claude/settings.local.json` (`WebFetch(domain:...)`); search: `WebSearch` | No | Escape | the reference |
| Claude hook | Command | `tool_input`, whole (T9) | **not given**; differs from `permission_suggestions` (T2) | `allow` | `addDirectories` / `setMode` suggested, menu differs (T2) | `addRules` saves a different rule than menu (T6) | `deny` + `message` | `deny` + `interrupt` (T5: same record as "No", ends turn) | **go** for "Allow once" / "Deny" only (decided 12-25); **hold** for full choice list |
| Claude hook | Write / edit | `tool_input`, whole | **not given** (fitted `setMode acceptEdits` in T2) | `allow` | `setMode acceptEdits` (not offered in decided small path) | none | `deny` | as above | **go** for "Allow once" / "Deny" only (decided 12-25); **hold** for full choice list |
| Claude hook | Other | `tool_input`, whole | **not given** (fetch/search fitted in T2; MCP [NOT RUN: T2]) | `allow` | none (fetch/search); MCP [NOT RUN: T2] | `localSettings` (fetch/search; not offered in decided small path) | `deny` | as above | **go** for "Allow once" / "Deny" only (decided 12-25); **hold** for full choice list |
| Claude relay | all three | **changed and cut** | allow, deny | `allow` | **none** | **none** | `deny` | **none** | **hold** |
| Claude Remote Control | all three | not documented | not documented | Anthropic's clients only | | | | | **hold** |
| `agy` terminal | all three | yes | [NOT RUN: T10]: not on the pages; keys `y` and `n` | [NOT RUN: T10] | [NOT RUN: T10] | [NOT RUN: T10] | `n` | [NOT RUN: T10] | the reference |
| `agy` hook | all three | `toolCall.args` | **not given** | no answer to a prompt | none | policy only | policy only | none | **hold** |
| `agy` Remote Control | all three | not documented | not documented | Google's clients only | | | | | **hold** |
| `agy acp` | all three | [NOT RUN: T11] | the ACP `options`, a list of their own | `allow_once` | **no kind** | `allow_always` [NOT RUN: T11] | `reject_once`, `reject_always` | `cancelled` | **hold** |
| `gemini` hooks | all three | `message`, `details` | **not given** | none | none | none | `BeforeTool` deny, before the prompt | none | **hold** |

### Applied, stale, closed: what each runtime says [doc] and section 7

| Path | An answer was applied | An answer was stale | The request closed another way |
|---|---|---|---|
| Claude hook | Docs do not cover an open dialog. In T4, page `allow` closes the menu at once (`Allowed by PermissionRequest hook`), and the transcript records `hook_permission_decision` (`allow` or `deny` + `toolUseID`) unless `interrupt: true` | In T3, a hook `deny` 1.5 s after terminal "Yes" changed nothing. No explicit stale acknowledgment was observed | Terminal "No", Escape (T5), and ending Claude (T8) signal/end the hook at once; terminal "Yes" (T3) sends NO signal and leaves the hook waiting (the transcript shows the tool result); killing the hook alone (T8) leaves the menu open |
| Claude relay | No acknowledgement. The local dialog closes | Dropped silently | Dropped silently; no notice to the channel |
| `agy` hook | `PostToolUse` with the same `toolCall.id`, after the tool ran | no prompt answer exists | none |
| `agy` Remote Control | "Synchronized in real time", nothing more exact | not documented | not documented |
| `agy acp` | The response is the answer; there is one | Cannot happen inside one client | The client answers `cancelled`; the prompt ends with the stop reason `cancelled` |
| `gemini` hooks | none | none | none |
| Parlor today, Codex [code] | The card leaves with the next snapshot | The page says "This approval is no longer pending." | The card leaves with the next snapshot |

## 7. The trial

For version 1, no step was run. For version 2 (2026-12-25), the Claude Code steps T0 to T9b were run by hand
(results below); Gemini steps T10 to T12 and the unrun Claude cases listed below were not run. Scratch sessions
in a new folder, a tmux server of their own, invented text, harmless actions only: `touch chosen`, a new file
`chosen.txt`, a fetch of `https://example.com/`. Nothing of the owner's sessions, settings or rooms is touched, and
`~/.claude/settings.json` is not edited: the hook goes into the scratch folder's `.claude/settings.local.json`.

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

**Release check.** T8 stopped the hook itself. The answer-file harness does not exercise Parlor's owner-side
disconnect, write-off or leave.

**Not in the trial:** either Remote Control. Each needs the owner's real account at an outside service, and no
result could lift its hold.

**Stop rules.** T1 shows no menu: the Claude hook holds for good. T2 shows one menu whose rows do not follow from
the hook input: that family holds. T3 or T4b lets a late answer apply, or applies both: hold. T4 lets the late key
answer something else: hold until the CLI swallows it. T5b answers the wrong row: hold. T5b lost the typed text, which the owner accepted for the two-choice path in section 1. T6 writes another file or another rule: no saved choice on the page. T7 lets an
answer cross to the equal request: hold.

**The end:** `tm kill-server` (the scratch server only), then delete `$T`.

### Results: Claude Code 2.1.358, 2026-12-25

Run by hand on 2026-12-25: Claude Code 2.1.358, model Haiku 5.5, manual mode, settings of the project and local
files only, no MCP server, 120 columns, a terminal server of its own, invented files; the user settings file had
the same checksum before and after.

| Step | Result |
|---|---|
| T0 | Claude Code 2.1.358 (exact host path omitted on this public page). `agy` and `gemini`: **NOT RUN** |
| T1 | The menu IS on the screen while the hook waits: at 1, 5 and 20 seconds. The hook is a second view, not a gate |
| T2 command | Rows: 1 Yes; 2 "Yes, and always allow access to FOLDER from this project" (for `touch`) or "Yes, and don't ask again for: python3 *"; 3 "Yes, and switch to auto mode"; 4 No. Suggestions for `touch`: `addDirectories` (session) + `setMode acceptEdits`. The menu has no accept-edits row, and the auto-mode row has no suggestion |
| T2 edit | 1 Yes; 2 "Yes, and switch to accept edits ... for this session (shift+tab)"; 3 No. Suggestion: `setMode acceptEdits` (session). Fits |
| T2 write | "Do you want to create chosen.txt?": the same three rows and the same suggestion as edit. Fits |
| T2 fetch | 1 Yes; 2 "Yes, and don't ask again for example.com"; 3 "No, and tell Claude what to do differently". Suggestion: rule `WebFetch(domain:example.com)`, `localSettings`. Fits. No comment field; `enter to confirm` |
| T2 search | 1 Yes; 2 "Yes, and don't ask again for Web Search commands in FOLDER"; 3 No. Suggestion: rule `WebSearch`, `localSettings`. Fits |
| T3 terminal first | "Yes" at the terminal: the tool runs, the hook gets NO signal and keeps waiting. A deny written 1.5 s later changes nothing |
| T4 page first | The menu closes at once, the screen says "Allowed by PermissionRequest hook". An Enter 0.5 s later goes into the empty message box and does nothing |
| T4b both at once, 10 times | Exactly one answer applied each time: 6 terminal, 4 page. Where the page won, the late "1" stands as text in the message box (not sent) |
| Record | A page answer leaves `hook_permission_decision` with `allow` or `deny` and the `toolUseID` in the transcript (2 allows, 6 denies). A deny with `interrupt: true` leaves none. A terminal "Yes" leaves the tool result alone |
| T5 | Terminal "No" and Escape: the hook gets a signal at once, nothing runs, the turn ends ("[Request interrupted by user for tool use]"). Page deny: nothing runs, Claude gets the message and goes on. Page deny with `interrupt: true`: same record as "No", the turn ends |
| T5b comment field open | The page's allow and the page's deny are both applied. The typed text is LOST ("half a", "half b"), without a word |
| T6 saved grant | NOT EQUAL. For `python3 -c 'print(9)'` the menu saves `Bash(python3 *)`; the first suggestion saves `Bash(python3 -c 'print\(9\)')`. Same file (`.claude/settings.local.json`), another rule. The menu's "always allow access to FOLDER" wrote nothing to that file, and the next `touch` asked again |
| T7 equal requests | Two equal calls in one message are asked ONE AFTER THE OTHER, each with its own hook process. A second answer for the first one reaches nothing. Both calls stand in the transcript, with their IDs, before they are answered (**not always, see version 3**) |
| T8 hook killed alone | The menu stays and the terminal's "Yes" works |
| T8 Claude ended | The hook gets a signal and no hook process stays. `claude --continue` does not ask again: the call is shown as interrupted |
| T9 | A one-line command of 1,766 characters: the menu cuts it with "…"; `tool_input` has all of it. A command of 42 lines: the screen says "↑ 11 more lines"; `tool_input` has all |
| T9b | A question of the agent DOES run the hook (`AskUserQuestion`): refuse by `tool_name`. `/model` and the trust question of the folder do not run it |
| T10 (`agy` terminal) | **NOT RUN** (verdict stays **hold**) |
| T11 (`agy acp`) | **NOT RUN** (verdict stays **hold**) |
| T12 (`gemini` CLI) | **NOT RUN** (verdict stays **hold**) |

**Not run:** Parlor disconnect, write-off and leave with a pending request, a connector (MCP) tool (T2), plan approval (T9b), 44 columns (T2/T9), a file of 300 lines (T9), a
path of 600 characters (T9), a command of 5,000 characters (the model shortened it to 1,766 in T9), and everything
of Gemini (T0 for `agy` and `gemini`, and T10 to T12). Missing Gemini runs are no finding: their verdict is
**hold**.

**What it means for the matrix:**

- G1: the end of the hook process shows "No", Escape and the end of Claude, but NOT a terminal "Yes". The
  transcript shows that one (the tool result of the call).
- G2: no ID in the hook input. But requests come one at a time, and the open call is in the transcript with its ID
  (**not always, see version 3**).
- G3: holds; the page can show more than the terminal.
- G4: FAILS for commands. The choices cannot be told from the input. Write, edit, fetch and search fitted in this
  one trial each.
- G5: once-allow and deny hold. A saved choice for a command does not: another rule.
- G6: holds in all 12 tries: one answer applies, a late one changes nothing.
- By the plan's words ("every choice the terminal offers") commands stay on **hold**.
- **Owner decision (2026-12-25 12:17):** for Claude Code the page offers only **"Allow once"** and **"Deny"**, for
  all tool permissions, and says that the other choices are in the terminal. `AskUserQuestion`, plan approval and
  unknown tools stay in the terminal. No saved choice. A comment typed at the terminal in that moment is lost: a
  known limit. Verdict for this small path: **GO**. The full list of choices stays **hold**.

## 8. What a go would need

**Changed in version 3:** the Claude hook path for "Allow once" and "Deny" is built, and the `TranscriptAdapter` takes
approvals for Claude Code. What this section says about `release/v0.3` and about "not built" is no longer true for that
path ([What was built](#what-was-built)).

**How the feature would be enabled [code].** As today for Codex: `"approvals": true` in the session's
configuration, and an adapter with `supports_approvals`. `Session.approvals_enabled` needs both
(`parlor_room/sessions.py`); a viewer's row has `approvals` fixed to false (`VIEWER_ROW_FIXED` in
`parlor_room/sessions_api.py`). Only `CodexAdapter` says `supports_approvals = True`; the `TranscriptAdapter`
that Claude and Gemini sessions use (`parlor_room/transcript.py`) says `False`, so no configuration can turn it on
for them in `release/v0.3`. Gemini stays off; the decided Claude Code small path ("Allow once" and "Deny" only)
goes to its build card.

**What the route can carry today [code].** `POST /api/decision` takes an `id` of up to 256 characters and
`accept` or `decline` (`parlor_room/approvals_api.py`); the snapshot's `Approval` is `id` and `summary`
(`parlor_room/snapshot.py`). The decided Claude Code path ("Allow once" and "Deny" only) fits this two-choice
shape. A provider or path with more than two choices needs the choice in the shape. That is a change to `Snapshot`
and to the route, for a build card and not for this one. No `docs/interfaces/` exists in this snapshot, and this
page changes no shape.

**How a pending request must go back to the terminal.** Not built, so this is the rule for a build:

| Event | What must hold |
|---|---|
| The owner side disconnects, or Parlor stops | The relay gives no answer. The terminal menu stays open and takes the person's answer. A relay that would deny or allow by its own failure does not qualify |
| The session's write is switched off (`409 write_off`) | The same, and the card leaves the page on the next snapshot |
| `parlor-room leave` | The same; the hook or the client entry of the link is removed, and an open request is not answered |
| The terminal answers | The card leaves on the next snapshot. A page answer after it gets "This approval is no longer pending." and changes nothing |

For the Claude hook this means: the hook process must end with no decision and exit code 0 when its reader goes
away, and Claude Code must then show or keep the menu. T8 showed that killing the hook process alone leaves the
menu open on screen and responsive to the terminal's "Yes".

**Remaining work, by path.**

| Path | Needs | Who |
|---|---|---|
| Claude hook ("Allow once" / "Deny" only, **GO**) | Build card: refuse `AskUserQuestion`, plan approval (`ExitPlanMode`), and unknown tools by `tool_name`; pair the sequential hook with the open call in the transcript and retire the waiting hook when the transcript shows a terminal "Yes"; exit 0 with no decision on disconnect, write-off, or leave; show "Allow once" and "Deny" with a note that other choices are in the terminal, and document the lost-comment limit (T5b) | Parlor build card (decided 2026-12-25 12:17) |
| Claude hook (full choice list, **hold**) | An ID of the request in the hook input; the dialog's real choices in the input, in order, each with its update entry; a documented rule that the menu stays open while a hook waits, that the first answer wins, and that a waiting hook is told when the terminal answered; plus tests for MCP, 44 columns, and plan approval | Upstream (Claude Code) for the full-choice contract |
| Claude relay | More verdicts than allow and deny, with the choices in the request; the input unfolded, or a mark for each change; a notice when the terminal answered; a way to load a local channel without the development flag | Upstream. Not worth a trial before that |
| Claude Remote Control | A documented local client interface | Upstream. Nothing for Parlor to build |
| `agy` | A permission event at the prompt with an ID, the choices and an answer; or a documented local interface to what Remote Control already does between the terminal and a second view; T10 for terminal reference rows | Upstream (Antigravity). The hook as it is cannot be repaired by Parlor |
| `agy acp` | A terminal ACP client that Parlor ships, with the pictures, the queue, the wakes and the readiness checks built again on it; opt-in, beside the linked `agy` | A feature of its own, larger than this batch. The owner decides whether to plan it. T11 measures it first |
| `gemini` | Qualify the separate build with T0 and T12. A relay would need a live request with stable identity, the complete ordered choices, and acknowledged answers | Provider support for a relay |

Nothing here needs a CLI fork. Nothing here may be reached by terminal keys, with one exception: the checks of
`at_question` and `on_question` can discard a doubtful look, but they cannot tell two equal prompts apart or take
back a key that the CLI already holds.

**Changed on 2026-12-27 (owner's decision for 0.5):** for `agy` alone, the page may answer the permission menu by
the number of one row, "Allow once" or "Deny", inside the limits of
[Answer Gemini's permission menu from the page](gemini-permission-menu.md). That design says how it bounds the two
weaknesses named above: a fingerprint of the question, one number for each question, and a look before and after
it. The holds of `agy` in sections 1 and 5 are about a native relay and stand; Claude Code keeps its hook.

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
