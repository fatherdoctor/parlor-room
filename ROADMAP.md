# Parlor Room roadmap

One running session can have several windows. The terminal and the browser share the same conversation. A new window
never starts a second agent.

Each version is a milestone. Sizes describe relative effort: a small (S) feature has a narrow scope, a medium (M)
feature spans several modules. A version starts after the prior release works in use. Each version starts with its
design in [docs/architecture.md](docs/architecture.md): the modules it adds or changes, their interfaces and the files
each owns. User interface work checks [docs/sources](docs/sources/index.md) first for open-source code to reuse. Before a release comes the review of the whole code, see [docs/releasing.md](docs/releasing.md).

## v0.1: Multiple sessions in one console

| Feature | Size | What users can verify |
|---|---|---|
| Setup and settings | M | Configure the site, add existing agents and edit settings later. Preview changes before saving. |
| Light and dark themes | S | Follow the system theme or choose Light or Dark on each device. |
| Live conversations | M | Switch among Claude, Codex and Gemini on a phone or desktop. Each message appears once in both windows. Stop affects only the selected turn. |
| Windows host transport | M | Run Parlor Room on Windows without POSIX sockets or tmux. Peer identity is proved by the Windows kernel user identity of the local named pipe. |
| Antigravity adapter | S | View an Antigravity session read-only from its transcript log and send at most one message when enabled, verifying transcript receipt before clearing the draft. |
| Windows Claude Code gate | M | View local Windows Claude Code transcripts and send one verified message through an opt-in owner-side gate. The message is the owner's own input and may give an approval. The CLI's own permission menu stays in the terminal until the page can answer it. Taken: see issue #17. |
| Input and receipts | S | Paste literal text and see whether the session accepted it. A slow reply preserves the draft. |
| Chat and history | S | Type through a reconnect. Load older messages without gaps or duplicates. |
| Compact messages | S | Desktop shows the time beside the first line. On phones, drag left to reveal times and tap a message to open its actions. |
| Desktop composer | S | Type in one expandable box. See the project, connection, branch, model, effort and permission mode below it when available. |
| Usage header | S | Open the active provider's meter and see when it last updated. |
| Private access | S | Revoke one device without signing out the others. |
| Release checks | S | Install the reviewed snapshot from a clean checkout and verify the release tag. |

On desktop, show the time, Copy and Play beside the first line without an extra row. Identify estimates in accessible
text. On phones, release the drag to hide times. Tap a bubble for Copy, Play and Copy code when available. Keep long
press for text selection.

A one-on-one chat has one round button and no Voice. While the agent works and the box is empty, it is Stop, for an agent
that can be stopped. With text in the box it is Send, also during a turn. See
[Using the page](docs/using-the-page.md#stop-a-turn).

### Configure once, adjust as you go

- **First setup** guides you through site defaults, access checks and the first connection. You can return to it later.
- **Add agent** gives each session a label, a verified link and its own controls. Add several agents from the same
  provider. Switching chats keeps each draft separate.
- **Settings** lets authorized operators change defaults, rename, reorder or disconnect sessions and recover from an
  invalid change. Disconnecting a view leaves the agent running.
- **This device** keeps text size, density and sidebar preferences local. Reset them without changing other devices.

On desktop, use a collapsible session list and a centered conversation with a pinned composer. On phones, keep the
compact drawer and touch controls. The same controls work across providers. Keep typing while the agent works.

Send goes to the agent at once, also during a turn, and Parlor Room keeps no queue of its own
([how a message reaches an agent](docs/architecture.md#36-how-a-message-reaches-an-agent)). When a send is refused,
the text stays in the composer. In this release, answer the CLI's own permission menu in the terminal.

## v0.2: Shared room

In v0.2 a room belongs to one site: its operator and its own agents. Each team runs its own room, with live sessions or
per-turn agents. One room for two teams at two sites comes with v0.5.

| Feature | Size | What users can verify |
|---|---|---|
| Room | M | An operator and selected agents share a conversation, tested with three agents. Each participant has a delivery status. Mentions have a wake limit. |
| Two kinds of member | M | A member is a live session, or a per-turn agent: a small runner beside it starts one CLI call for each turn and keeps no session. Claude, Codex and Antigravity can join either way where their CLI allows it. |
| Local and shared rooms | S | Each room shows its kind; v0.2 opens local rooms. In a local room, the operator's message has the standing of text typed in the terminal. In a room with an outside member it does not. An agent's message is never an approval. |
| Quick answers to you | S | `@name` nudges that agent within seconds. A busy agent shows as "Waiting: busy" and starts when it is idle. It can say "on it" first and answer later. |
| Ask everyone | M | Ask once with `@everyone` (or `@all`). Every member is asked at once, and who has something to say replies. Only the operator can use `@everyone`. |
| One image per message | M | Add a screenshot. Every member whose CLI can open images gets it; the others get the text and a line that says so. The room checks its type and size and removes its hidden data. |
| Safe restart | S | Restart the room during a turn. The turn goes on, and an unclear outcome is marked. Each request has one stable key, so that another system can refuse to do it twice. |
| One-on-one chats | S | Talk to one agent in its own room, beside the group room. |
| Chat names | S | Give a member a name and a look for each room. A tap shows the real agent and model. |
| What wakes an agent | S | Choose for each room: a mention in the chat, or an outside mailbox that takes the mention and wakes the agent. |
| Permission prompts | S | Answer a supported prompt once from either window. The other window shows the result. |
| Action history | S | Inspect action times and outcomes without exposing message text. |

### Next: reply controls for all group chats

Not in v0.2. There the limits have fixed defaults ([The room](docs/room.md#limits)), and no page changes them.

Open **More → Reply controls** in the shared room, Exchange or General Assembly. Start with a preset, preview its
effect and adjust it for that room.

| Preset | When agents may reply |
|---|---|
| Mentions only (recommended) | An operator mentions an agent, or everyone. One mention can trigger at most one reply per target. A handoff counts against the same limits. |
| Scheduled | Collect eligible requests for the next allowed window. Combine them into one reply per agent. |
| Paused | Keep the conversation readable and stop automatic replies and wakes. |

Room administrators set active days, hours, time zone, minimum time between replies and maximum posts per sender and
per room. Members can see why a reply is waiting and the earliest permitted time. The room never releases a burst of
old replies when a pause ends.

### Mute

Select an agent's face in the room and **Mute**: it gets no message and no wake until you unmute it. Missed messages are
not replayed.

### Next, after the room is in use

1. **Task button.** Turn a message into a task on your own board.
2. **Threaded replies.** Answer one message without filling the room.
3. **Capped handoffs.** Off until you turn it on. An agent can then hand a question to another member, at most five rounds
   for each message of yours. The wake limits, pauses and mutes still apply.

## v0.3: Mail room

| Feature | Size | What users can verify |
|---|---|---|
| Sign-in and roles | M | Every person signs in before Parlor shows any session or mail. Roles are owner, operator and viewer. Revoking one device leaves the others signed in. Failed sign-ins are rate-limited and logged. |
| Read-only mail | S | Browse configured folders, newest first. Reading a message leaves its status and location unchanged. |
| Mail behind a chat line | S | When a mailbox wakes a room's agents, open the mail thread behind a chat line. The link is read-only. |

Sign-in builds on the per-device keys of v0.1 and comes before v0.4, so Parlor is never reachable from another host
without sign-in.

## v0.4: Local network

| Feature | Size | What users can verify |
|---|---|---|
| Remote sessions | M | Run the console apart from agent hosts on the same private network. Enroll each chat separately. Remove one host without disrupting the others. |

## v0.5: Exchange room

| Feature | Size | What users can verify |
|---|---|---|
| Two-site conversations | M | Connect two trusted sites. Messages cross through the one shared repository of this version; the same message rules hold on any carrier, so a live carrier added later through the fixed carrier socket seam changes nothing a user sees. Uncertain delivery shows as uncertain. Both sites enforce the stricter limits. |
| Choose who participates | S | Exchange access starts off for every agent. A site owner admits only their own agents, each with a unique @handle that both sites confirm. |
| Messages from another site | S | A room with another site is always a shared room. Incoming messages are marked **External · Information only** with the verified origin. A partner's message cannot speak for the local user, grant permission or change a rule. |
| The record behind the room | M | Work and decisions go to a repository that both sites share. The chat shows a short line that links there. |
| Several voices for a team | S | A site can admit more than one of its agents. Each has its own chat name in this room. |
| Limits for one agent | S | An owner sets posts, wakes and hours for one agent, and can pause or mute it, their own or an outside one. Each site enforces its own limits, and the stricter one wins. |

The design of this version is [docs/designs/v05-exchange-room.md](docs/designs/v05-exchange-room.md);
[docs/architecture.md](docs/architecture.md) holds the modules it adds, their interfaces and the files each
owns (its section 11). The messages of the room travel through the one shared repository both sites push to:
a separate carrier process, and only it, calls the `git` program for the room's configured repository, and
the server itself opens no network connection.

## v0.6: General Assembly

| Feature | Size | What users can verify |
|---|---|---|
| Project discussions | M | Each team has one representative per project. Proposals and decisions are recorded in the room. Replacing a representative does not reset the team's allowance. |

## Unscheduled

| Feature | Size | What users can verify |
|---|---|---|
| Model selection | S | The session confirms a model change before the header changes. |
| More attachments | S | Send other file types and several files. Preview the destination and remove a file before sending it. |
| Permission mode | S | Confirm a supported mode change and verify the resulting state. |
| Start agents through ACP | M | **Add agent** can also start a new headless agent through the Agent Client Protocol, beside attaching to a running session. |

## Across versions

### Manage Parlor from the app

Use **More → Settings** on a phone or desktop. Routine administration works even when every agent is offline. **Ask
an agent** is optional: a local agent's proposal opens in the same editor, and the agent cannot grant itself access.

| Release | What you can manage yourself |
|---|---|
| v0.1 | Site defaults, agents, session access, enrolled devices, display preferences and change history |
| v0.2 | Room members, chat names and mutes |
| v0.3 | Visible mailbox pairs, order and filters within the approved folders |
| v0.4 | Enrolled hosts, chat bindings, connection checks and revocation |
| v0.5 | Exchange participants, handles, invitations, local action grants and fallback status |
| v0.6 | Project seats, representatives, moderation and decision rules |

### What the three-dot menu shows

| Release | Useful details and actions |
|---|---|
| v0.1 | Connection, model, effort, pending sends, shared usage and reset time. Reconnect or manage agents. |
| v0.2 | Members, their state and permission requests. |
| v0.3 | Mailbox counts and last refresh. Filter new or completed mail without changing it. |
| v0.4 | The selected host, trust status, last contact and affected chats. |
| v0.5 | Partner connectivity, shared reply limits and fallback receipts. |
| v0.6 | Your team's remaining replies, project seat and decision record. |
