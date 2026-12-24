# Design: a linked session is found again after it restarts

Issue #304. A design page; no code comes with it. Marks: **[code]** read in this repository at `release/v0.3`, with file
and line; **[NOT KNOWN → Rn]** needs try `Rn` of section 11. A **link** is the registration of a session with the page. A
**helper** is an owner-side process of one session: the send gate, the wake endpoint, or the Codex bridge. The **row** is
the line of the session on the page.

## 1. The wish, and four cases of one afternoon

After a restart of a linked session its link is dead until a person registers it again and starts its helpers by hand.
The wish: the page finds the session again by itself, the helpers outlast the session and come back when they end, the
row says what happens, and only the same named session of the same account is accepted.

| # | The case | Its cause, in general words | The answer |
|---|---|---|---|
| 1 | A session was restarted. Its row and its wake helper named the old process; a person wrote the new one into a configuration | A link is a process number, in four files | Sections 4 and 9: the helper proves the new process and writes it down itself |
| 2 | A gate ended alone and nobody saw it | A helper lives in the process group of whatever started it; nobody looks at a helper | Sections 5 and 7: a unit starts it again in 5 seconds, and the page looks every 10 seconds |
| 3 | A restarted Codex session met its old app-server, which was still ending, and went round in a loop | The start does not wait for the end of the old one, and nothing limits the tries | Section 8: wait for the end, at most 20 seconds, and at most 5 starts |
| 4 | The wake helper stayed down, with no sign on the page | The page asks a wake endpoint nothing until a wake, and then shows a wrong reason | Sections 5 and 7: gate and wake endpoint are one process, and the endpoint answers `status` |

## 2. What the code does today [code]

| What | Where | Today |
|---|---|---|
| A link is a process number | `registry.py:525-529`, `onboard/join.py:478-480`, `:548`, `:621` | The link, `session.json` and `member.json` each hold the PID and the start ticks. Each restart makes all of them wrong |
| The page checks the process once | `registry.py:164-170`, `:212-214`, `:370-375` | Only for a new or changed file. After a restart of the page, a file with an ended process is refused, and the row is gone |
| The page follows a gate | `transcript.py:774-790`, `:884-893`, `sessions.py:127-128` | When the pinned process is gone, the adapter asks the gate for `status` and takes the process that the gate reports, if it lives and belongs to the owner. Only for a session with a gate and a written transcript. Every other one says "Session moved. Ask the administrator to reconnect it." for good (`transcript.py:821-829`) |
| The wake helper finds again | `room/wake_owner.py:238-247`, `:312-313` | Only at the next wake, and it tells nobody |
| Nothing is written back | `terminal_owner.py:279-302` | A found process is kept in memory. A helper that starts while its session is away ends at once (`terminal_owner.py:313-319`, `claude_terminal.py:413-415`, `room/wake_owner.py:593-594`) |
| The member command | `onboard/member_files.py:234-256` | It finds its member file by the pinned process above it. After a restart it finds none: **the wake is typed, and the agent cannot read the room** |
| How a helper starts | `onboard/join.py:351-379`, `scripts/parlor-agent:119-139` | A transient unit of `systemd-run --user --collect`: no restart, gone after a reboot. Else `Popen(start_new_session=True)`: a new session, but the control group of the caller. Where the caller runs inside a service, a restart of that service ends the helper. The script puts each helper in a tmux session |
| The helper's command | `onboard/join.py:310-312`, `main.py:56-79`, `onboard/__init__.py:10-13` | `join` starts `parlor_room attend ID`. **No such command is in the tree** (card 5 of [first-install](first-install.md), line 317, is not built), so `Join.start` fails for each agent that needs a helper |
| Codex | `registry.py:187-192`, `codex_adapter.py:112`, `:271-279`, `:299-301`, `:478-482`, `:772-774` | No process is pinned. The bridge connects again at the next request. It proves the account, the socket and the thread, and never loads a thread. Nothing in the tree starts an app-server, so the missing wait of case 3 is in each installation's own start script |
| The row | `transcript.py:986-994`, `web/messages/ui-messages.js:74-76`, `room/agents.py:16-23`, `:101`, `room/wake.py:57-59` | A gate that is gone: "… is unreachable". A wake helper that is gone answers nothing, the room reads `unavailable`, shows "Reads only when its owner asks", and looks again each 300 seconds |
| No second send | `terminal_gate.py:356-358`, `:389-404`, `transcript.py:1146-1151`, `:1213-1221`, `room/wake.py:172-178`, `:698` | A typed message is never typed again. A new generation of the gate refuses every draft and token of the old one. A wake without an answer is `uncertain` for good |

**Does a gate find its session again by the name? Yes, while the gate runs. No test proves it against a real restart.** `inspect` calls `find_again` whenever the registered process or pane is gone (`terminal_gate.py:227-248`), so each `status` question searches. `rediscover` (`terminal_owner.py:243-304`) accepts when the tmux socket is at the registered path in a folder of this account (`:193-203`); the tag of the server is the registered one **or empty** (`:249-251`); exactly one living pane in a session of the registered name has, below it, a process of this account with one of `owner_commands` whose group is in front of the terminal (`:235-241`, `:256-277`); and `owner_current()` holds for what was found (`:289`). It then takes a new generation (`:302`). `tests/test_terminal_owner.py:69-178` tests this with invented process tables. Its five limits:

1. **It needs the name.** The registration has `session_name` (`join` writes it, `onboard/join.py:549`), or the gate read it at its start while the process lived (`terminal_owner.py:185-191`). Without a name the answer is no (`:246-247`).
2. **It is memory only,** as the table says. The unit of the stopgap works only while the session is there at each start.
3. **The conversation is not compared.** The check is "the registered transcript exists" (`terminal_gate.py:218-221`). Another agent of the same program in a session of that name is accepted, a message is typed into it, and the page shows the old conversation and "unconfirmed".
4. **After a restart of the tmux server the tag proves nothing.** An empty tag is accepted, the new socket is taken (`terminal_owner.py:245`, `:286`), and the gate sets the tag itself (`:293-299`).
5. **The page hears it only through a gate.** A session that is only read, and each wake endpoint, has no such way.

## 3. The smallest design

1. **One rule says who is the same session.** The owner's side decides it with the seven proofs of section 4.
2. **One helper for one agent: `parlor-room attend ID`,** the helper that first-install planned. It holds the gate and the wake endpoint, or the bridge. It does not end with the session: it waits for the named session. A unit keeps it.
3. **The helper writes down what it proved:** `session.json`, `member.json` and the link. The page reads the link, as today.
4. **Two looks, and no person.** The helper looks at its session, and the page looks at each helper. A look types nothing.
5. **The row says it:** "Reconnecting…", then as before, or after 90 seconds what is wrong.
6. **A relink sends nothing.** It gives a new generation, so every draft, token and receipt of the old process ends.

Constants, all in one place of the code: `LOOK_SECONDS = 10`, `AWAY_LOOK_SECONDS = 2` (the helper, in the first 60 seconds
that its session is away), `LOST_SECONDS = 90`, `END_WAIT_SECONDS = 20`, `STARTS = 5` in 300 seconds.

## 4. How does Parlor know that a new process is the same named session of the same user?

The helper decides, as the owner's account: only that account can read its process table, its tmux server and its files.
The page believes the helper because the kernel names the account at the socket (`transcript.py:1282-1286`) and the link
lies in a folder that only its owner can change (`registry.py:245-252`). All seven must hold. One that fails means no.

| # | Proof | Today [code] | The change |
|---|---|---|---|
| 1 | **The account.** Each process is read with the helper's own UID; the page checks that the process of the link lives and belongs to the grant's account | `terminal_owner.py:34-45`, `registry.py:212-214` | None |
| 2 | **The terminal server and its socket.** The registered path, in a folder of the account that no other can write, and a socket of the account | `terminal_owner.py:193-203` | The device and inode of the socket change only by the rule "the server restarted" below |
| 3 | **The session name,** or the session's `@parlor_room_session` | `terminal_owner.py:265-268` | A registration without one is never relinked; `join` writes it, and the page of `link` says so |
| 4 | **The owner tag** of the server is the registered one | `terminal_owner.py:249-251` | An empty tag is no longer accepted in silence: the rule below |
| 5 | **The program and its place.** A command of `owner_commands`, in the group in front of the terminal of that pane, below the pane's first process; and the same working folder as the record | `terminal_owner.py:53-61`, `:77-95`, `:205-224`; the folder as in `onboard/member_files.py:215-216` | The folder is new in the gate |
| 6 | **The conversation.** The new process runs the registered one | Nothing | Claude: the program's own record of exactly this process (PID and start ticks, `onboard/find.py:155-169`) names the session whose file is the registered transcript (`:176`). Codex: the thread ID (`codex_adapter.py:478-482`). Antigravity: see below |
| 7 | **Exactly one fits** | `terminal_owner.py:276` | None |

- **Two processes fit.** None is accepted and nothing is typed. No "the newest wins". The row says after 90 seconds: "Two sessions have its name. Its owner ends one of them."
- **Another program took the name.** Proof 5 fails. The row says "Reconnecting…", then "Its session does not run." An agent of the same program with another conversation fails proof 6 for Claude.
- **Another conversation in the same named session (Claude).** After `/clear` in the registered process (the same PID and start ticks) the helper follows the new file, as `follow` allows today (`claude_terminal.py:120-177`, `registry.py:389-405`). A **new** process with another conversation fails proof 6, also in the same folder: nothing is written or typed, and after 90 seconds the row says: "Another conversation runs under its name. Its owner runs `parlor-room join`." So a session that is started again without its conversation waits for its owner.
- **Antigravity does not say which file it writes** (`onboard/find.py:41`, `:348`) [NOT KNOWN → R2], and Claude's record is not documented. Without proof 6 the relink rests on 1 to 5 and 7, and one more rule: the first input after the relink must get its receipt in the registered transcript (`terminal_gate.py:615-636`). Without it the helper takes the relink back, types nothing more, and the row says: "A message was typed, and its conversation did not show it. Its owner looks at the session and runs `parlor-room join`." The helper writes `member.json` only at that receipt: until then the new process has no member file and reads no room as this agent. So at most one line reaches a stranger of the same account, name and program.
- **The tmux server restarted, so the tag is gone.** The helper sets the tag again only when `join` itself made it for this socket (`tag.json` with `made`, `onboard/join.py:555-570`), and proofs 1, 2, 3, 5 and 7 hold, and proof 6 holds by a record. A tag that the owner set by hand, and an Antigravity session, wait for the owner: "tmux was started again. Its owner runs `parlor-room join`." Another tag refuses, as today. This is safe to the same degree as the first `join`: the tag keeps mistakes out, not the account, which can read and set it. The account is the border (`docs/linking-agents.md:94-101`).
- **No proof reads the screen.** A helper that compared a line of the screen letter by letter answered "unknown" for good after that line changed. After a restart the screen can differ. The helper forgets its last look at a relink, as `follow` does (`claude_terminal.py:175`). A screen that is not recognized is a finding of section 7, never a "no" here.

## 5. Where do the helpers run? Are they needed?

**They are needed.** An agent can belong to another account than the page, and only its owner's account can type into
its terminal. For an agent of the page's own account the page's service could hold the gate, but then a restart of the
page for a release would end every link, and the server would type, which it does not today
(`docs/designs/first-install.md:108`). So the page's service looks (section 7) and never types.

**One process for one agent, outside every session.** `attend` holds both sockets. When one of its two parts ends, the
process ends with an error, and the unit starts it whole. So a gate cannot end alone.

| The computer has | How the helper is kept |
|---|---|
| A systemd user manager | `join` writes `~/.config/systemd/user/parlor-room-attend-<tag>@.service` once and enables one instance for each agent, in place of the transient unit of `start_service`. `<tag>` is the folder tag of today's unit name (`onboard/join.py:355`), and the unit holds the environment of its copy (`:315-322`), so a second copy never takes a helper of the first. `Restart=always`, `RestartSec=5`, at most 5 starts in 300 seconds, `WantedBy=default.target`. It starts at boot when the account lingers; `join` looks, and prints the one line `loginctl enable-linger` when it does not |
| systemd, and no user manager for this account (a service account) | `parlor-room unit ID --system` prints the same unit with `User=` for the administrator, who installs it. This is the stopgap of today, made lasting. Parlor never asks for administrator rights itself. The first command of the unit is `parlor-room unit ID --take-over` (below) |
| Linux with no such service manager | The helper starts in the background, as `start_helper` does, with a small parent that starts it again by the same numbers. It is gone after a reboot: `join` prints a `@reboot` line for `crontab`. `join` says: "Nothing keeps this helper. It ends with what started this command." The note is in `helper.json`, and `doctor` repeats it |
| macOS, Windows | They do not get it. The owner's side reads `/proc` (`terminal_owner.py:34-45`), and the rooms need Linux (`docs/linking-agents.md:38`) |

**Who ends the first helper of a service account** (decided 2026-12-22). `join` starts a helper in the background, and it
holds the lock of the agent until the administrator's unit is there. So the unit runs `parlor-room unit ID --take-over`
before it starts its own helper. The command runs as the account of the agent and gives no new power. It ends only the
helper and the small parent of that ID, and it writes into `helper.json` that the system keeps this helper. From then on
`join` starts no helper in the background for this agent.

**An upgrade.** At each look the helper reads the version on the disk (`version.py:12-18`). When it is another one, it
waits for the input lock, ends with status 0, and the unit starts the new code. `join` ends an old helper as today.

## 6. What does the row say while a session is away?

| When | The row | The chat |
|---|---|---|
| From the first look that fails: at most 10 seconds after the end | "Reconnecting…" | The conversation stays. The box keeps its text. Send is off |
| It came back | As before: "Connected" or "Working". The same name, rooms and powers | A draft stays. A message that was on its way says "not sure" (section 10) |
| 90 seconds after the first failed look | "<Name> did not come back." and one reason | One of the sentences of sections 4, 7 and 8 |

The looks go on after that: each 10 seconds for 10 minutes, then each 60 seconds. A session that comes back after a day
is found in the same way. In a room the member keeps its place. Its word stays `not_running`, with the same sentence.
A wake for it waits as today (`room/wake.py:57-59`). After a relink the helper sends one `idle` note
(`room/wake_owner.py:418-428`), so a waiting wake goes out at once (`room/wake.py:573-584`). 90 seconds is a first value:
the proof measures the time to return [NOT KNOWN → R3] and sets it to two times the slowest return.

## 7. Who checks each link and each helper, and who gets the finding?

| Who looks | At what | How often | What it does by itself | Tries and pauses | When it gives up |
|---|---|---|---|---|---|
| The helper | Its session: proofs 1 to 7 | Each 10 seconds, and before each input as today. Each 2 seconds in the first 60 seconds away | Relinks, writes the three files, sends one `idle` note | No limit: a look costs nothing | Never. The row says it after 90 seconds |
| The service manager | The helper process | At its end | Starts it again | 5 starts in 300 seconds, 5 seconds apart | The unit is `failed`. The row: "Its helper does not run. Its owner runs `parlor-room join`." systemd refuses a start by hand too while the limit holds, so `join` first runs `systemctl --user reset-failed` for this unit. When the unit still does not start, `join` stops with an error and starts no helper in the background. For a unit of the administrator, `join` prints the two commands for the administrator |
| The page's server, one thread | Each helper socket of each linked session, with or without an open page | Each 10 seconds | Nothing but the row: it cannot start a process of another account | No limit | Never |
| `parlor-room doctor` | All of it, when a person runs it | Once | Nothing | None | Its sentences |

**What a look may do.** Read `/proc`; ask tmux with `list-panes`, `show-options`, `display-message` and `capture-pane`; ask
a gate for `status` (`terminal_gate.py:657-659`), a wake endpoint for the new `status`, a bridge for `health`
(`codex_read_bridge.py:52`, `:525-531`), which reads the state of the thread and no turn. **Never:** `send-keys`,
`paste-buffer`, `thread/queue/add`, `turn/steer`, a resume of a thread, a model, a wake. A test holds this list.

**The new `status` of the wake endpoint.** Today it answers only a wake (`room/wake_owner.py:483-504`). The request
`{"type": "status", "id"}` gets `{"id", "up", "available", "reason"}` from `owner_current`, the switch and the pinned
transcript. It takes no stamp and no lock, and it types nothing. An endpoint from before answers `{"id": null, "accepted": false}`
(`room/wake_owner.py:471-473`); the page then knows only that something listens.

**Who gets the finding.** The row and the member's line in a room; one audit record `link_health` for each change of the
word, with the fields that the log allows (`docs/security-model.md:77`); the helper's log; and `doctor`.

**What `onboard/doctor.py` checks already.** The site is valid (`:225-236`); the server answers on its port (`:152-198`); a browser is signed in; the folders are private. For each agent that `join` linked: the record names the process that runs, and a helper process exists (`Links.helper`, `:61-73`); the gate does not say `unknown` two times (`is_strange`, `:114-130`); the page's answer for its powers (`:81-98`); the member command works (`:100-111`). It does not check that the wake socket answers, an agent linked with `link`, or the bridge, and it runs only when a person runs it. **The design uses these checks as they are:** they move into one function that `doctor` and the looks call, and `doctor` gains the three.

## 8. Is there one way for Claude, Codex and Gemini, that any installation can use?

Yes: `parlor-room join` once, and `attend` from then on. Any Linux installation can use it. What differs:

| | Claude Code | Antigravity, Gemini | Codex |
|---|---|---|---|
| The helper holds | The gate and the wake endpoint | The same | The bridge (`onboard/join.py:528-534`) |
| Found by | Proofs 1 to 7 | Proofs 1 to 5 and 7, and the first receipt | The account at the app-server socket, the socket path, the thread ID. No pane, no tag, no pinned process |
| The conversation | The program's record of the process | Not provable from outside [R2] | The thread itself |
| A new conversation | `/clear` in the same process: followed. In a new process: the owner runs `join` | The owner runs `join` | Another thread is another agent |
| After the tmux server restarted | By itself, with a record and a tag of `join` | The owner runs `join` | Not concerned |
| "Did not come back", special | — | — | "Codex runs, and this conversation is not open in it. Open it in its terminal." The bridge never loads it (`codex_adapter.py:772-774`) |
| The member file | The helper writes the new process | The same | The same, when one process and one thread have the folder (`onboard/find.py:244-260`) [NOT KNOWN → R4] |

**The wait for the end (case 3).** Whoever starts an app-server at a socket path first asks that path. While something
answers there, it reads the process at the other end (`local_socket.py:18-23`) and waits for the end of that process, at
most 20 seconds, with a look each half second. After the limit it starts nothing and ends with an error. The unit counts
that as one of its 5 starts, so there is no endless loop. The row: "Codex did not end. Its old app-server still runs."
`attend` has this as one function, and the planned `start-agent` and the Codex part of `docs/linking-agents.md` use it.
A start script calls it as `python3 -m parlor_room.onboard.attend --wait-end PATH`.

**How that sentence reaches the row** (decided 2026-12-22). After the limit the function writes a private note,
`app_server.json`, into the folder of each linked agent of this account whose app-server socket is that path: the process
ID and the start ticks of the old app-server, and nothing else. When the path is free, it removes the note. The bridge
gives the reason `old_server` only while exactly that process answers at the path. So a note goes out of date by itself
when the process ends. While it holds, `old_server` comes before every other reason, also when the thread is open. The
note only puts a word on the row: it starts nothing and ends nothing.

## 9. Can the link change with no restart of the page?

Yes. Most of it exists: the page reads the link folder each second (`registry.py:46`, `:326`), a link whose transcript
changed keeps its session (`:389-405`), and the caller check of a room reads the adopted process (`sessions.py:127-128`).
Three changes. `Registry.same_agent` also keeps the session when only `owner_process` changed, with the same token hash:
today that makes a new session and loses the receipt of a message on its way. No configuration names a process of a
linked session any more: the helper writes the link. And **an away row**: today `verify` refuses a link whose process ended or whose
send socket is gone (`registry.py:212-217`, `:223-227`), so after a restart of the page the row is missing. A link of `join` (with `asks`) that passes every other check then gives a row from its ID, name and program alone. It opens no transcript and no socket, sends nothing, lets nobody speak in a room (`not_running`), and shows only for an agent that the person allowed. The full session comes only when the link passes all of `verify`, as today.

## 10. A message on its way, and the permission to send

**Never twice.** Nothing in this design sends. A relink is a new generation (`terminal_owner.py:302`), and the page then makes a new view and ends the open receipt as "unconfirmed" (`transcript.py:1146-1151`). A paste without Enter is `ended`, and the text goes back into the box (`terminal_gate.py:477-478`, `transcript.py:1222-1224`). A wake that got no answer is `uncertain` and is never sent again for that ask (`room/wake.py:172-178`); its stamp was on the disk before the paste. A Codex call without an answer is not repeated (`codex_adapter.py:735-753`). Only the person sends again. A helper that starts also deletes the tmux buffers `parlor-room-probe-PID` of processes that ended (`terminal_gate.py:458`): after a kill, such a buffer holds the text of a message.

**Who decides about the permission.** Three permissions exist, and none belongs to a process alone:

| Permission | Whose it is | At a relink |
|---|---|---|
| The owner's switch and stop files | The owner of the agent, by file | Untouched. The helper never makes a switch |
| "Allow" and the two powers on the page | The person at the page, for the agent with its ID, its token hash and its account (`onboard/powers.py:8-9`, `:270-274`) | Kept only with all proofs of section 4. The helper makes no token. Another token asks anew |
| The generation, the view, the Stop token, the receipt, the pin of the wake | The old process | All end. The page reads the new state before any send is taken (`terminal_gate.py:356-358`) |

**Why it is safe.** The owner's account decides who the session is, and the person at the page decided for that agent of that account. A process that passes the seven proofs was started by the account itself, under that name, in its own terminal server, with that conversation. The page and other accounts can forge none of it. A program of the same account can forge all of it, today too.

## 11. What is left out, the ways it can go wrong, and the proof

**Left out.** Parlor still starts no agent (`docs/linking-agents.md:3`): the restart itself stays with the owner. A
session row of the configuration with a pinned process and no helper is not relinked: link it instead. macOS and Windows.
A session outside tmux. A runner, which has its journal. An answer to a permission question of a restarted session. A
gate inside the page's service (section 5). A choice between two that fit.

| What goes wrong | The answer |
|---|---|
| The helper writes `session.json`, and the note of the first wake names that file by its time (`room/wake_first.py:10-11`) | A relink needs a pinned transcript (`room/wake_owner.py:238-241`), so no unproven file becomes a proven one. A test holds it |
| The session comes back while the helper restarts | The helper's first look finds it. A start after a clean end, as at an upgrade, counts as one of the 5 too |
| The process number is given out again | Start ticks beside each PID, as today (`onboard/member_files.py:95-98`) |
| The helper ends between its three writes | Each file is one rename. `session.json` first, the link last. The next look writes the rest |
| Two helpers for one agent | The socket is bound once (`local_socket.py:26-42`); the second one ends, and the unit stops after 5 starts |
| The page restarts while a session is away, or the computer restarts | The row stays, as an away row (section 9). 90 seconds after the start of the page it says "<Name> did not come back." |
| The owner tag was set by hand, and tmux restarted | No relink. The row names `join` |
| A reboot | With linger, the units start; each waits for its session. Without it, `doctor` says so |
| The look itself is slow | Each question has its time limit of today (0.7 and 4 seconds). The thread asks one helper at a time |

**The proof,** first on a second copy of Parlor ([Two copies](../two-copies.md)), with one session of each program:

1. Restart each session, one at a time; then two together; then all. End one helper alone. Restart the tmux server.
2. Each row says "Reconnecting…" and returns by itself. **The time from the end to "Connected" is measured** and written
   into this page. `LOST_SECONDS` follows from it.
3. A different process of the same user is refused: another program under the name, a second pane that fits, another
   conversation, another tmux server at the path.
4. After each return, **a wake from the room reaches each member, and the member answers in the room**. "Connected" does
   not prove that: the member file must name the new process.
5. A message is sent at the moment of the restart, 20 times. The new process gets it 0 times; the old one at most once.
6. A session that does not come back says so after 90 seconds, with its reason, also when the page restarted meanwhile.
   A helper that is ended 6 times says so, and `join` starts its unit again at once.

**Tries.** R1: `claude --resume ID` goes on in the same file. R2: `agy` names its conversation, in a file or its command
line. R3: the time to return of each program. R4: which process stands above the member command of a Codex thread.

## 12. The build cards, in order

| # | Card | Files, and their tests | Tier | Size |
|---|---|---|---|---|
| 1 | The seven proofs in `rediscover`; its answer is a word; the rule for a restarted tmux server; the proof of the conversation comes in as a function, so that no import goes in a circle | `terminal_owner.py`, `terminal_gate.py`, `claude_terminal.py`, `gemini_terminal.py`, `room/wake_owner.py`. Tests: `test_terminal_owner.py`, `test_new_conversation.py`, `test_room_wake_first.py`, `test_room_wake_owner.py`, `test_room_wake_owner_agy.py`, `test_claude_terminal.py`, `test_gemini_terminal.py`, `test_owner_gate.py` | T-HIGH, deep | M |
| 2 | `status` of the wake endpoint | `room/wake_owner.py`, `room/endpoint.py`, `docs/security-model.md`. Tests: `test_room_wake_owner.py`, `test_room_wake_owner_agy.py`, `test_room_endpoint.py`, `test_stop_turn.py` | T-MED | S |
| 3 | `attend`: both parts in one process, the look, the three writes, the `idle` note, the end at another version, the old buffers. It is card 5 of first-install with one line changed: it does not end with the agent | `onboard/attend.py` (new), `onboard/__init__.py`, `onboard/find.py`, `onboard/member_files.py`. Tests: `test_onboard_attend.py` (new), `test_onboard_find.py`, `test_onboard_join.py`, `test_room_cli_agent_file.py` | T-HIGH, deep | L |
| 4 | The unit, the three kinds of computer, `join` clears the count of starts, `leave` takes the unit away | `onboard/join.py`, `onboard/units.py` (new), `onboard/words.py`. Tests: `test_onboard_join.py` (it replaces `start_service` at line 89), `test_onboard_units.py` (new) | T-MED | M |
| 5 | The page: the look of the server, the session that stays, the away row, the row words | `sessions.py`, `registry.py`, `transcript.py`, `room/agents.py`, `web/messages/ui-messages.js`, `web/sessions/ui-sessions.js`, `docs/security-model.md`. Tests: `test_registry.py`, `test_parlor_room.py`, `test_send_gate_down.py`, `test_transcript_display.py`, `test_room_catalog.py`, `test_room_wake_rooms.py`, `test_chat_list.js`, `test_turn_controls.js`, `test_send_now.js`, `test_rooms_page.js` | T-MED, deep | M |
| 6 | Codex: the wait for the end, and the bridge's word for a thread that is not loaded | `codex_read_bridge.py`, `onboard/attend.py`, `docs/linking-agents.md`. Tests: `test_codex_read_bridge.py`, `test_codex_reconnect.py` | T-MED | S |
| 7 | `doctor`: one function for the checks, and the three new ones | `onboard/doctor.py`, `onboard/words.py`. Tests: `test_onboard_doctor.py` | T-LOW | S |
| 8 | The proof of section 11 as a test with invented agents, as `test_room_live.py:341` does it for the room; the run on the second copy; the pages | `tests/test_relink_live.py` (new), `docs/linking-agents.md` ("When a provider restarts"), `docs/security-model.md`, `docs/setup-and-recovery.md` | T-MED | M |

Cards 1 and 2 need nothing. Card 3 needs 1 and 2. Cards 4, 5 and 6 need 3. Cards 7 and 8 come last. The tests of each
card were found by a search of `tests/` for each name that the card changes.

**Does version 0.3 change the file already?** The worktree of this page holds one commit, so this is read from marks
in the code and from the designs of the 0.3 line, not from a comparison with 0.2.8. The build confirms it with one diff.

| File | 0.3 changes it | The mark |
|---|---|---|
| `onboard/join.py`, `doctor.py`, `find.py`, `member_files.py`, `words.py`, `__init__.py` | Yes: new in 0.3 | The package of [first-install](first-install.md) |
| `registry.py`, `sessions.py` | Yes | The field `asks` and the stored answers (`registry.py:34-36`, `sessions.py:304`) |
| `terminal_gate.py`, `claude_terminal.py`, `transcript.py` | Yes | A conversation with no file yet, and `/clear` (`terminal_gate.py:218-221`, `claude_terminal.py:120`) |
| `room/wake_owner.py`, `room/endpoint.py`, `codex_read_bridge.py`, `room/agents.py` | Yes | The wake into a running turn, and [rooms from the page](rooms-from-the-page.md) |
| `terminal_owner.py`, `gemini_terminal.py`, the two files of `web/` | Not shown by the tree | The diff decides |

**So: version 0.3, as its next beta,** if the diff confirms it. The files marked "Yes" are open in 0.3 already. For the
four of the last row a diff with 0.2.8 says before card 1 whether this opens a file of 0.2. 0.3 has `join` already, which starts a helper that does not exist yet: to release it without cards 1 to 4 releases
a link that ends at each restart. If the beta cannot wait, cards 2, 5 and 7 go first: they only look and tell.
