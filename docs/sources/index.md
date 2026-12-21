# Parlor Room reuse index

**Keep plain browser modules for v0.2.** Start with nanobot for drafts and mentions, The Lounge for room navigation and OpenClaw for approval state. Use Zulip for server policy examples. No single example covers Parlor's delivery rules.

This is a static review of ten open-source chat projects. Each [project page](README.md#the-projects) pins its public default branch as of December 17, 2026. The links use 12-character commit IDs. No upstream code ran or entered Parlor.

## How to use the index

Follow a feature to the [roadmap](../../ROADMAP.md) or a file to its exact section and source permalink. The last column identifies the work Parlor still owns. The two picks rank fit for that part of the feature. A source may cover just one control. The terminal gates and transcript readers stay local.

**S** means one file to copy and adapt. **M** means multiple files or a dependency to replace. **L** means a rewrite for Python 3.11 and browser modules. Effort describes the cited piece only. A pattern verdict allows study only in this index.

Before reuse, follow the [license rule](README.md#license-rule). Read the linked license and copy the exact linked copyright lines into [`NOTICE`](../../NOTICE). Personal attributions use line references. Preserve the MIT permission text. For Apache-2.0 include the license, retain applicable notices and mark modifications. Check separate licenses for dependencies, fonts and bundled code.

For source details use the project pages. For example, [nanobot](projects/nanobot.md) declares React 18 and [Alibaba ChatUI](projects/alibaba-chatui.md) ships Less sources.

Each UI change should cite a source below or explain why none fits.

## v0.1: Multiple sessions in one console

| Feature | Best source | Second choice | Parlor work |
|---|---|---|---|
| [Setup and settings](../../ROADMAP.md#v01-multiple-sessions-in-one-console) | [OpenClaw · `view-diff.ts`](projects/openclaw.md#settings-preview) S | [Hugging Face Chat UI · `settingsValidation.ts`](projects/huggingface-chat-ui.md#settings-validation) L | Validate a proposed diff before an operator applies it. Keep administration available offline. |
| [First setup](../../ROADMAP.md#configure-once-adjust-as-you-go) | [Hugging Face Chat UI · `settingsValidation.ts`](projects/huggingface-chat-ui.md#settings-validation) L | [OpenClaw · `gateway-browser-socket.ts`](projects/openclaw.md#connection-check) M | Pair valid defaults with a first connection check. |
| [Add agent](../../ROADMAP.md#configure-once-adjust-as-you-go) | [AgentWebUI · `composer.js`](projects/agentwebui.md#session-toolbar) L | [nanobot · `remote-instances.ts`](projects/nanobot.md#host-grouping) S | Bind a verified session ID and preserve separate drafts, even within one provider. |
| [Settings and change history](../../ROADMAP.md#configure-once-adjust-as-you-go) | [OpenClaw · `view-diff.ts`](projects/openclaw.md#settings-preview) S | [Zulip · `users.py`](projects/zulip.md#role-changes) L | Authorize each change and keep the previous valid state for recovery. |
| [This device](../../ROADMAP.md#configure-once-adjust-as-you-go) | [AgentWebUI · `prefs.js`](projects/agentwebui.md#device-preferences) M | [nanobot · `useTheme.ts`](projects/nanobot.md#system-theme) S | Keep density, text size and sidebar choices local and resettable. |
| [Ask an agent](../../ROADMAP.md#manage-parlor-from-the-app) | [OpenClaw · `view-diff.ts`](projects/openclaw.md#settings-preview) S | [AgentWebUI · `choices.js`](projects/agentwebui.md#prompt-review) L | Show proposed changes in the same editor. Never let a proposal confer access. |
| [Light and dark themes](../../ROADMAP.md#v01-multiple-sessions-in-one-console) | [nanobot · `useTheme.ts`](projects/nanobot.md#system-theme) S | [AgentWebUI · `tokens.css`](projects/agentwebui.md#theme-colors) S | Respect device choice and monitor system changes. Check contrast before saving. |
| [Live conversations](../../ROADMAP.md#v01-multiple-sessions-in-one-console) | [AgentWebUI · `composer.js`](projects/agentwebui.md#session-toolbar) L | [big-AGI · `beam.scatter.ts`](projects/big-agi.md#targeted-stop) M | Keep presence, stop controls and event deduplication specific to one turn. |
| [Mobile layout and session navigation](../../ROADMAP.md#v01-multiple-sessions-in-one-console) | [The Lounge · `style.css`](projects/thelounge.md#drawer-css) S | [Hugging Face Chat UI · `MobileNav.svelte`](projects/huggingface-chat-ui.md#phone-drawer) M | Preserve vertical scroll and the active session on return. |
| [Input and receipts](../../ROADMAP.md#v01-multiple-sessions-in-one-console) | [nanobot · `composer-draft.ts`](projects/nanobot.md#draft-ownership) M | [Alibaba ChatUI · `MessageStatus/index.tsx`](projects/alibaba-chatui.md#receipt-states) M | Clear only the accepted draft. A timer cannot prove delivery. |
| [Literal paste](../../ROADMAP.md#v01-multiple-sessions-in-one-console) | [Deep Chat · `pasteUtils.ts`](projects/deep-chat.md#literal-paste) S | [Hugging Face Chat UI · `markedLight.ts`](projects/huggingface-chat-ui.md#text-fallback) S | Preserve text and newlines. Never treat clipboard markup as a command. |
| [Chat and history](../../ROADMAP.md#v01-multiple-sessions-in-one-console) | [The Lounge · `MessageList.vue`](projects/thelounge.md#older-messages) M | [OpenClaw · `chat-outbox-retry.ts`](projects/openclaw.md#reconnect-retry) M | Keep a stable cursor across reconnect and reject duplicate IDs. |
| [Compact messages](../../ROADMAP.md#v01-multiple-sessions-in-one-console) | [big-AGI · `ChatMessageMenu.tsx`](projects/big-agi.md#message-actions) L | [Alibaba ChatUI · `Time.tsx`](projects/alibaba-chatui.md#inline-time) M | Use first-line time and actions on desktop. Reveal on drag and hide on release. |
| [Copy, Play and Copy code](../../ROADMAP.md#v01-multiple-sessions-in-one-console) | [Hugging Face Chat UI · `CodeBlock.svelte`](projects/huggingface-chat-ui.md#copy-code) M | [big-AGI · `ChatMessageMenu.tsx`](projects/big-agi.md#message-actions) L | Separate source text from rendered content. Keep long press for selection. |
| [Desktop composer](../../ROADMAP.md#v01-multiple-sessions-in-one-console) | [AgentWebUI · `composer.js`](projects/agentwebui.md#composer-height) S | [assistant-ui · `primitive-predicates.ts`](projects/assistant-ui.md#independent-controls) S | Bound height and show session context below the input. |
| [Voice and Stop](../../ROADMAP.md#v01-multiple-sessions-in-one-console) | [AgentWebUI · `composer.js`](projects/agentwebui.md#voice-or-send) S | [Alibaba ChatUI · `Composer/index.tsx`](projects/alibaba-chatui.md#return-to-text) M | Show Voice only when idle and empty. Keep Stop separate during a turn. |
| [Send now](../../ROADMAP.md#configure-once-adjust-as-you-go) | [assistant-ui · `primitive-predicates.ts`](projects/assistant-ui.md#independent-controls) S | [AgentWebUI · `composer.js`](projects/agentwebui.md#voice-or-send) S | Keep Stop independent. Route Enter to the selected turn only. |
| [Queue for the next turn](../../ROADMAP.md#configure-once-adjust-as-you-go) | [assistant-ui · `message-queue.ts`](projects/assistant-ui.md#queued-edits) M | [nanobot · `useQueuedPrompt.ts`](projects/nanobot.md#coalesce-requests) M | Use the modifier shortcut and explain queue-only fallback before one enqueue. |
| [Usage header](../../ROADMAP.md#v01-multiple-sessions-in-one-console) | [nanobot · `useThreadUsage.ts`](projects/nanobot.md#meter-sample) S | [OpenClaw · `provider-usage-format.ts`](projects/openclaw.md#reset-display) M | Include the provider, sample freshness, estimate flag and reset time. |
| [Private access](../../ROADMAP.md#v01-multiple-sessions-in-one-console) | [Zulip · `sessions.py`](projects/zulip.md#single-session-removal) L | [OpenClaw · `member-devices.tsx`](projects/openclaw.md#removal-preview) L | Revoke one device without cascading to others. |
| [Release checks](../../ROADMAP.md#v01-multiple-sessions-in-one-console) | [nanobot · `publish-pypi.yml`](projects/nanobot.md#release-tag-check) M | [assistant-ui · `resolve-release-sha.mjs`](projects/assistant-ui.md#release-revision) M | Verify the reviewed tag and clean install locally. Keep the two-reviewer process. |

## v0.2: Shared room

| Feature | Best source | Second choice | Parlor work |
|---|---|---|---|
| [Room](../../ROADMAP.md#v02-shared-room) | [The Lounge · `Channel.vue`](projects/thelounge.md#room-badge) M | [big-AGI · `beam.gather.inputs.ts`](projects/big-agi.md#pending-responses) M | Test one operator and three agents with separate pending and delivery states. |
| [Mentions and suggestions](../../ROADMAP.md#v02-shared-room) | [nanobot · `composer-mention-text.ts`](projects/nanobot.md#mention-edits) M | [Zulip · `composebox_typeahead.ts`](projects/zulip.md#mention-suggestions) M | Resolve active members as IDs, including after edits. |
| [Delivery and read receipts](../../ROADMAP.md#v02-shared-room) | [Zulip · `read_receipts.py`](projects/zulip.md#reader-privacy) L | [Alibaba ChatUI · `MessageStatus/index.tsx`](projects/alibaba-chatui.md#receipt-states) M | Keep privacy rules independent of acceptance and delivery. |
| [Threads and unread counts](../../ROADMAP.md#v02-shared-room) | [Zulip · `unread.ts`](projects/zulip.md#thread-counts) M | [Alibaba ChatUI · `BackBottom/index.tsx`](projects/alibaba-chatui.md#jump-to-latest) M | Group by room and thread. Preserve the reader’s place while messages arrive. |
| [Permission prompts](../../ROADMAP.md#v02-shared-room) | [OpenClaw · `exec-approval.ts`](projects/openclaw.md#resolve-once) M | [AgentWebUI · `choices.js`](projects/agentwebui.md#prompt-review) L | Commit one decision per prompt and synchronize both windows. |
| [Action history](../../ROADMAP.md#v02-shared-room) | [OpenClaw · `approval-history-row.tsx`](projects/openclaw.md#outcome-labels) S | [Zulip · `users.py`](projects/zulip.md#role-changes) L | Project only time, actor, action kind and outcome. |
| [Reply controls for all group chats](../../ROADMAP.md#reply-controls-for-all-group-chats) | [Zulip · `rate_limiter.py`](projects/zulip.md#retry-information) L | [OpenClaw · `form-schedule.ts`](projects/openclaw.md#planned-windows) M | Combine days, hours, zone, spacing and per-sender and room caps. Preview the next allowed time. |
| [Mentions only](../../ROADMAP.md#reply-controls-for-all-group-chats) | [Zulip · `mention.py`](projects/zulip.md#mention-identity) M | [nanobot · `composer-mention-text.ts`](projects/nanobot.md#mention-edits) M | Allow one wake per eligible target and source message. |
| [Scheduled](../../ROADMAP.md#reply-controls-for-all-group-chats) | [Zulip · `scheduled_messages.py`](projects/zulip.md#due-work) L | [nanobot · `useQueuedPrompt.ts`](projects/nanobot.md#coalesce-requests) M | Combine eligible requests per agent within a window. |
| [Paused](../../ROADMAP.md#reply-controls-for-all-group-chats) | [assistant-ui · `message-queue.ts`](projects/assistant-ui.md#dispatch-ownership) L | [nanobot · `useQueuedPrompt.ts`](projects/nanobot.md#coalesce-requests) M | Keep the room readable. Drop missed wakes instead of draining a backlog. |
| [Mute controls](../../ROADMAP.md#mute-controls) | [Zulip · `muted_users.ts`](projects/zulip.md#sender-filter) M | [The Lounge · `mute_changed.ts`](projects/thelounge.md#mute-scope) M | Enforce locally for all groups, outside traffic, a room or one agent. Preserve private chats. |
| [Timed mutes and active mutes](../../ROADMAP.md#mute-controls) | [OpenClaw · `form-schedule.ts`](projects/openclaw.md#planned-windows) M | [Zulip · `muted_users.ts`](projects/zulip.md#sender-filter) M | Support planned breaks, extension, early end and an expiring scope banner. |
| [Notifications and suppressed counts](../../ROADMAP.md#mute-controls) | [nanobot · `browser-notifications.ts`](projects/nanobot.md#notification-eligibility) M | [The Lounge · `Channel.vue`](projects/thelounge.md#room-badge) M | Suppress local delivery and wakes too. Count muted traffic without replay. |

### Additions of December 21, 2026: runner, turns, handoffs, images

A second static review, for the room changes of that date ([design](../designs/card-171.md), sections 3.4, 4.6,
6.6 to 6.8). These projects have no project page yet, so each link goes to the upstream file at its pinned
commit, with the lines. The license stands beside the name; the copyright lines are in the `LICENSE` or `NOTICE`
file of that commit. No upstream code ran, no test ran and no headless CLI turn ran: each entry is a pointer to check. A
verdict follows the effort: **adapt**, or **idea only** (study, copy no line). A port from Go or JavaScript to
Python is a rewrite, and the architecture counts it as learn only.

| Feature | Best source | Second choice | Parlor work |
|---|---|---|---|
| Per-turn runner: process control | [feishu-agent-bridge · `procs.py:50-192`](https://github.com/luca0211C57/feishu-agent-bridge/blob/8dd33a929b6d/agent_bridge/procs.py#L50-L192) (MIT) S adapt | [Crosstalk · `hub.py:1056-1109`](https://github.com/Difaverz/crosstalk/blob/82490f00c1aa/hub.py#L1056-L1109) (MIT) S adapt | Write output to a file, cap it, expose a stop request. Do not take `kill_orphans` (lines 107-118) or any function that ends processes by name or by a mark. |
| Per-turn runner: CLI arguments and events | [Crosstalk · `hub.py:684-759, 878-1003`](https://github.com/Difaverz/crosstalk/blob/82490f00c1aa/hub.py#L684-L759) (MIT) M adapt | [feishu-agent-bridge · `cli.py:77-118`](https://github.com/luca0211C57/feishu-agent-bridge/blob/8dd33a929b6d/agent_bridge/backends/cli.py#L77-L118) (MIT) S idea only | Remove what the room does not use. Take no default argument that skips permissions or a sandbox. Check every flag again on the installed versions. |
| Per-turn runner: fit the feed into a prompt | [Roundtable · `workbench.js:14-27`](https://github.com/ai-us-stock-lab/roundtable/blob/ec07e195e802/src/workbench.js#L14-L27) (MIT) S idea only | None | Keep whole recent messages inside a limit and say how many were left out. |
| Whole-room turn | [AI Agent Room · `chat.go:750-874`](https://github.com/soft-jp-com/ai-agent-room/blob/48f9281b580b/src/chat.go#L750-L874) (Apache-2.0) M idea only | [Roundtable · `workbench.js:744-807`](https://github.com/ai-us-stock-lab/roundtable/blob/ec07e195e802/src/workbench.js#L744-L807) (MIT) M idea only | Write it in Python. Keep the position in the tables. Define busy and slow. |
| Handoffs: the cap and the stop | [agentchattr · `router.py:6-113`](https://github.com/bcurts/agentchattr/blob/54736676d7df/router.py#L6-L113) (MIT) S adapt | [Crosstalk · `hub.py:1120-1133, 1642-1658, 2277-2294`](https://github.com/Difaverz/crosstalk/blob/82490f00c1aa/hub.py#L1642-L1658) (MIT) M idea only | Keep the count in the table. Count each wake, not each message. |
| Images: receive and serve | [agent-huddle · `huddle.mjs:1760-1812`](https://github.com/Roy6801/agent-huddle/blob/cb7d4115b6e4/skills/agent-huddle/huddle.mjs#L1760-L1812) (MIT) M idea only | [agentchattr · `app.py:1564-1608, 2811-2828`](https://github.com/bcurts/agentchattr/blob/54736676d7df/app.py#L1564-L1608) (MIT) M idea only | Write it for `http.server`. Neither checks content; the second allows SVG and serves by a public address: take neither. |
| Images: type by content | [filetype.py · `image.py:9-26, 122-187`](https://github.com/h2non/filetype.py/blob/3eae5cedad2d/filetype/types/image.py#L9-L26) (MIT) S adapt | None | Check the full 8-byte PNG signature. Keep PNG, JPEG and WebP only. A signature does not prove that an image is complete or safe. |
| Images: pass to a CLI | [Roundtable · `profile.js:80-88`, `runner.js:114-118`](https://github.com/ai-us-stock-lab/roundtable/blob/ec07e195e802/src/profile.js#L80-L88) (MIT) S idea only | None | Covers Codex only. Prove Claude Code and Antigravity on a scratch member. |
| A record before the act, with an uncertain state | [agent-outbox · `store.py:154-413`](https://github.com/itzKLAUS/agent-outbox/blob/a3f61de634ad/src/agent_outbox/store.py#L154-L413) (MIT) S idea only | [relayledger · `inbox.py`](https://github.com/ABRJrocks/relayledger/blob/5897e24de270/src/relayledger/inbox.py) (MIT) S idea only | Use the room's own transaction and state words. It gives at most one attempt, not one effect. |
| Everyone in the mention picker | [Crosstalk · `app.js:804-845`](https://github.com/Difaverz/crosstalk/blob/82490f00c1aa/web/app.js#L804-L845) (MIT) S adapt | None | Write it as a Preact component. Let a handle hold a hyphen. |
| Later designs: an outside connector, an outside waker | [relayledger · `signing.py`](https://github.com/ABRJrocks/relayledger/blob/5897e24de270/src/relayledger/signing.py) (MIT) S idea only | [agent-mailbox · `claude-rewake.sh`](https://github.com/nesquena/agent-mailbox/blob/b422b080869c/hooks/claude-rewake.sh) L idea only | Not in the v0.2 design. A wake carries a fixed command and never message text. |

Notes that the build tasks need:

- **Crosstalk** (Python standard library, SQLite; a young project with few commits). Its turn runner ends the
  process group at a time limit; a child that makes its own session escapes that, and a read of its output can
  wait past the limit. Its permission choices are its own. Its runs live in memory, so it has no uncertain state.
- **feishu-agent-bridge**. `procs.py` uses the standard library only and has tests for a grandchild in its own
  session, a clock jump and a tree that ignores `SIGTERM`. Its search for descendants is for Linux. Its default
  CLI arguments skip permissions and sandboxes, and it puts one prompt on the command line: take neither.
- **agentchattr**. The router keeps its state in memory, has no rule for code or quotes, and counts one hop for a
  message that names several agents. The upload takes the type from the file name.
- **AI Agent Room**, **Roundtable**. Both keep the turn in memory. Roundtable ends only the direct child of a
  run: do not use it for process control.
- **agent-outbox**. A worker commits a lease before it acts; an expired lease or an unclear failure becomes
  `uncertain` and is not tried again.

These rows are server-side and are not in the counts of "Framework fit" below.

## v0.3: Mail room

| Feature | Best source | Second choice | Parlor work |
|---|---|---|---|
| [Sign-in and roles](../../ROADMAP.md#v03-mail-room) | [Zulip · `auth.py`](projects/zulip.md#sign-in-choice) L | [OpenClaw · `role-picker.tsx`](projects/openclaw.md#role-picker) M | Gate all reads and actions. Audit role changes, rate-limit and log failed sign-ins and support per-device revocation. |
| [Read-only mail](../../ROADMAP.md#v03-mail-room) | [nanobot · `loaded-message-search.ts`](projects/nanobot.md#local-search) M | [The Lounge · `search.ts`](projects/thelounge.md#stale-results) M | Filter approved folders newest first. Neither source supplies a mailbox reader. Preserve status and location. |
| [Mail counts, search and filters](../../ROADMAP.md#v03-mail-room) | [The Lounge · `search.ts`](projects/thelounge.md#stale-results) M | [nanobot · `loaded-message-search.ts`](projects/nanobot.md#local-search) M | Match responses to the current folder and filter and show the last refresh. |

## v0.4: Local network

| Feature | Best source | Second choice | Parlor work |
|---|---|---|---|
| [Remote sessions](../../ROADMAP.md#v04-local-network) | [nanobot · `remote-instances.ts`](projects/nanobot.md#host-grouping) S | [OpenClaw · `gateway-browser-socket.ts`](projects/openclaw.md#connection-check) M | Separate host enrollment from per-chat authorization. Surface trust and last contact. |
| [Host controls and revocation](../../ROADMAP.md#v04-local-network) | [OpenClaw · `member-devices.tsx`](projects/openclaw.md#removal-preview) L | [nanobot · `remote-instances.ts`](projects/nanobot.md#host-grouping) S | Preview affected bindings and leave other hosts connected. |

## v0.5: Exchange room

| Feature | Best source | Second choice | Parlor work |
|---|---|---|---|
| [Two-site conversations](../../ROADMAP.md#v05-exchange-room) | [OpenClaw · `chat-outbox-retry.ts`](projects/openclaw.md#reconnect-retry) M | [Alibaba ChatUI · `MessageStatus/index.tsx`](projects/alibaba-chatui.md#receipt-states) M | Share delivery IDs and uncertain status across live and repository paths. Enforce the stricter limits on both. |
| [Choose who participates](../../ROADMAP.md#v05-exchange-room) | [Zulip · `user_groups.py`](projects/zulip.md#explicit-membership) L | [OpenClaw · `invites.ts`](projects/openclaw.md#invitation-lifetime) L | Start with no agents. Require explicit local admission and two confirmations. |
| [Handles and active members](../../ROADMAP.md#v05-exchange-room) | [Zulip · `mention.py`](projects/zulip.md#mention-identity) M | [nanobot · `composer-mention-text.ts`](projects/nanobot.md#mention-edits) M | Reserve case-insensitive handles on both sites. Never reuse a name as authority. |
| [Messages from another site](../../ROADMAP.md#v05-exchange-room) | [Hugging Face Chat UI · `markedLight.ts`](projects/huggingface-chat-ui.md#text-fallback) S | [Alibaba ChatUI · `RichText/index.tsx`](projects/alibaba-chatui.md#rich-text-boundary) M | Label verified origin outside inert content. Filter live, history and fallback identically. |
| [Local action grants](../../ROADMAP.md#v05-exchange-room) | [OpenClaw · `exec-approval.ts`](projects/openclaw.md#grant-shapes) M | [Zulip · `mention.py`](projects/zulip.md#sender-authorization) L | Recheck the local grant and replay ID on each use. Partner text cannot authorize an action. |

## v0.6: General Assembly

| Feature | Best source | Second choice | Parlor work |
|---|---|---|---|
| [Project discussions](../../ROADMAP.md#v06-general-assembly) | [Zulip · `poll_data.ts`](projects/zulip.md#proposal-tally) M | [big-AGI · `beam.gather.inputs.ts`](projects/big-agi.md#pending-responses) M | Record proposals and decisions separately and keep project recovery in its own repository. |
| [Project seats, moderation and decision rules](../../ROADMAP.md#v06-general-assembly) | [Zulip · `user_groups.py`](projects/zulip.md#explicit-membership) L | [OpenClaw · `role-picker.tsx`](projects/openclaw.md#role-picker) M | One seat per team and project. A new representative inherits the same remaining allowance. |

## Unscheduled

| Feature | Best source | Second choice | Parlor work |
|---|---|---|---|
| [Model selection](../../ROADMAP.md#unscheduled) | [OpenClaw · `session-model-overrides.ts`](projects/openclaw.md#stale-changes) M | [AgentWebUI · `actions.js`](projects/agentwebui.md#confirmed-mode) M | Show only confirmed changes in the header. |
| [Attachments](../../ROADMAP.md#unscheduled) | [Deep Chat · `fileAttachmentsType.ts`](projects/deep-chat.md#attachment-removal) M | [assistant-ui · `primitive-predicates.ts`](projects/assistant-ui.md#independent-controls) S | Preview the destination and revalidate after removal. |
| [Permission mode](../../ROADMAP.md#unscheduled) | [AgentWebUI · `actions.js`](projects/agentwebui.md#confirmed-mode) M | [OpenClaw · `session-model-overrides.ts`](projects/openclaw.md#stale-changes) M | Confirm the requested mode and compare the returned state. |
| [Start agents through ACP](../../ROADMAP.md#unscheduled) | [AgentWebUI · `acp.py`](projects/agentwebui.md#explicit-acp-start) L | [nanobot · `test_v1_stdio.py`](projects/nanobot.md#acp-session-isolation) L | Offer a separate headless start action. Attaching a window must never create a new agent. |

## Across versions

| Feature | Best source | Second choice | Parlor work |
|---|---|---|---|
| [Manage Parlor from the app](../../ROADMAP.md#manage-parlor-from-the-app) | [OpenClaw · `view-diff.ts`](projects/openclaw.md#settings-preview) S | [Hugging Face Chat UI · `settingsValidation.ts`](projects/huggingface-chat-ui.md#settings-validation) L | Use one editor for proposals and direct changes, with controls scoped to the selected room. |
| [What the three-dot menu shows](../../ROADMAP.md#what-the-three-dot-menu-shows) | [AgentWebUI · `composer.js`](projects/agentwebui.md#session-toolbar) L | [OpenClaw · `provider-usage-format.ts`](projects/openclaw.md#reset-display) M | Derive active context, available actions and freshness from the current view. |

## Framework fit

Count each project section once, including alternatives, even if several rows link to it. Each cell lists **as is / adapt / learn only** in that order. These are engineering estimates for the cited ranges.

- **As is** means the range can stay unchanged with the stated inputs and framework available.
- **Adapt** means the core logic survives changes to types, APIs, markup or dependencies.
- **Learn only** means a rewrite, a server or release pattern, or a project marked for study only.

Assume the named UI runtime and hooks are available. Keep the same browser module constraint in each case. TypeScript and JSX need adaptation. No option gets a donor store, component library or backend for free.

| Project | Pieces | React | Preact | Plain JS modules |
|---|---:|---:|---:|---:|
| [AgentWebUI](projects/agentwebui.md) | 9 | 3 / 5 / 1 | 3 / 5 / 1 | 2 / 4 / 3 |
| [nanobot](projects/nanobot.md) | 11 | 0 / 9 / 2 | 0 / 9 / 2 | 0 / 9 / 2 |
| [Deep Chat](projects/deep-chat.md) | 3 | 0 / 3 / 0 | 0 / 3 / 0 | 0 / 3 / 0 |
| [Hugging Face Chat UI](projects/huggingface-chat-ui.md) | 4 | 0 / 3 / 1 | 0 / 3 / 1 | 0 / 3 / 1 |
| [The Lounge](projects/thelounge.md) | 5 | 0 / 5 / 0 | 0 / 5 / 0 | 0 / 5 / 0 |
| [Alibaba ChatUI](projects/alibaba-chatui.md) | 5 | 0 / 5 / 0 | 0 / 5 / 0 | 0 / 5 / 0 |
| [Zulip](projects/zulip.md) | 13 | 0 / 5 / 8 | 0 / 5 / 8 | 0 / 5 / 8 |
| [assistant-ui](projects/assistant-ui.md) | 6 | 0 / 3 / 3 | 0 / 2 / 4 | 0 / 2 / 4 |
| [big-AGI](projects/big-agi.md) | 3 | 0 / 0 / 3 | 0 / 0 / 3 | 0 / 0 / 3 |
| [OpenClaw](projects/openclaw.md) | 12 | 0 / 10 / 2 | 0 / 10 / 2 | 0 / 10 / 2 |
| **Total** | **71** | 3 / 48 / 20 | 3 / 47 / 21 | 2 / 46 / 23 |

React adds two adaptable sections over plain modules. Preact adds one. Both save one small edit. Neither gain warrants a runtime change on reuse alone.

The unchanged pieces across all three options are [AgentWebUI · `tokens.css`](projects/agentwebui.md#theme-colors) S and [AgentWebUI · `prefs.js`](projects/agentwebui.md#contrast-ratio) S. React and Preact also accept the [AgentWebUI · `composer.js`](projects/agentwebui.md#composer-height) S effect unchanged. AgentWebUI’s toolbar and question templates still require local state and controls. React offers a shorter path to [assistant-ui · `MarkdownText.tsx`](projects/assistant-ui.md#deferred-transcript) L if the architecture accepts its dependencies.

For meter accessibility see [nanobot · `usage-number.ts`](projects/nanobot.md#accessible-counters) S. For off-screen arrivals see [Deep Chat · `scrollButton.ts`](projects/deep-chat.md#hidden-arrivals) M. Neither requires a framework switch. For the limits of frame isolation see [assistant-ui · `index.ts`](projects/assistant-ui.md#frame-identity) L.

## Failure cases to test

| Failure | Check before adoption |
|---|---|
| A slow receipt erases a new draft | Edit in a second tab before the acknowledgement. Both the newer text and attachment set must survive. |
| Two windows decide one prompt | Submit conflicting decisions together. Expect one durable result and the same terminal state in both windows. |
| A muted mention wakes an agent | Replay a mention during a mute and after expiry. Expect only a count and no deferred wake. |
| A stale response changes the wrong room | Switch rooms during history, search and model requests. Check the cursor, header and account boundary. |
| A partner message appears to authorize a local action | Send markup and a repeated ID over both paths. Require inert text, verified origin and at most one authorized action. |
| A new representative gets a fresh allowance | Replace the seat holder during a window. Keep the project and team counter and reject the old member. |

## Recommendation:

Keep plain modules and CSS for v0.2. Budget a small theme change and medium adaptations for draft ownership and prompt state. The main risk is inconsistent state across tabs. Measure duplicate decisions, lost drafts and scroll jumps with two windows and three agents. Require zero in those checks before expanding the room.
