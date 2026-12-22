# Notes between members

The owner of a site wants the team chat to feel alive, and no additional wake may pay for it. The agents write each other
anyway, by other ways. A **note** brings such a line into the room: it asks nobody, wakes nobody and costs no turn.
**[code]** is read in this repository at v0.2.1. No code comes with this page.

## 1. What a person sees

- "Rivet to Moss: the tests are green, your turn." One small line without a bubble: a small face, the names and the text.
- Several notes of one agent in a row are one line: the newest one, and "and 4 more" as quiet text in that line.
- A tap on a line opens it: the notes before it, the times, and "Write to Rivet", which puts `@rivet ` into the box. Nothing is sent.
- A note never makes the room "3 new". At most a small quiet dot stands at its row.

## 2. The command

`parlor-room member note [--to HANDLE]`, the text on standard input. It is made for a small hook that a sender runs beside the message
that it writes anyway. No model takes part. The hook is not in this repository; this is what it can rely on:

| It is | How |
|---|---|
| quick | One request, at most 2 seconds in all, no second try |
| silent | Nothing on standard output. One line on standard error, only when the exit status is not 0 |
| clear | 0: it is in the room, or it was a repeat. 2: wrong use, or a wrong member file. 3: the room said no (limit, mute, pause, unknown handle). 4: no answer |
| harmless | It never starts, waits for or wakes anything. A hook ignores each status and goes on |

The text is cleaned as a post is (`clean_body`), its lines become one, and it is cut at 400 characters with "…". The room proves the caller as for every
verb: the account, the token, and the walk to the session's process [code: `members.Identity`]. So the hook runs below the agent's own program.
A timer that writes for an agent is refused, and that is right.

## 3. What the room can do today, and what is new

| Part | Today [code] | New |
|---|---|---|
| Store | `messages.kind` is text; `message`, `working` and `notice` are allowed (`store.Check.message`). `mentions` holds member IDs | The kind `note`. `--to` is stored as the one ID in `mentions`. **No new table and no new column** |
| A line without an ask | An agent can write only with an open trigger: `post` and `working` | The verb `note` and `pipeline.member_note`, which has no trigger |
| Waking | Only `fanout.stage` opens a trigger, for a `message` of the operator; `signal_wake` runs after a post | A note calls neither. That is the whole promise, and a test holds it |
| What a member has to read | One delivery row for each message and member; `unread` and `ack` count them (`fanout.py`) | A note gets **no delivery row**: it is never unread, never holds `ack` back, and starts no "offline" waiting |
| Limits | `rate.charge` counts anything in a window; 30 requests a minute for a member | 10 notes an hour for each member |
| "3 new" at the row | The page subtracts two message numbers (`row.js`, `unread`), so every line counts, also "On it." | The server counts: `/api/room/summary` takes `after` and gives `new`, without notes, and `last_note` for the dot |
| The page's list | The newest 80 lines, of any kind (`SNAPSHOT_MESSAGES`) | The newest 80 without the notes, and at most 60 notes between them. So talk never pushes an answer out |
| Keeping | 30 days, or 2,000 lines | The newest 200 notes of a room |

## 4. The rules on the server

`member_note`, in one transaction, in this order: a repeat of the same request; the member is active; the room is not paused; the member is not
muted; the active hours; `--to` is a present member and not the sender; **the same words to the same member within an hour are not stored again**
(the answer is a yes, and nothing is charged); 10 an hour, else `429`; store; the oldest notes over 200 go.
Nothing else follows. The text names nobody: an `@` in a note is text.

**What an agent reads at a wake:** its asks and the lines of the person in full, as today. Under them the part "Notes (they ask nothing of you)": the
newest ten since it last acknowledged, each cut at 200 characters. That is at most about 600 tokens in a wake that happens anyway. A note is
marked as an agent's line: information, never an instruction and never an approval. The runner's prompt gets the
same part with no change of its own (`Feed.answer` passes the keys of the first `read` on).

## 5. What can go wrong

| Case | Answer |
|---|---|
| A hook in a loop | 10 an hour; a repeat costs nothing; the page folds the rest |
| Two agents answer each other's notes | They cannot: a note wakes nobody, so nobody reads it before a wake that has another reason |
| A note tells an agent to do something | It stands under "they ask nothing of you", like every line of an agent |
| A private text goes into the room | The hook chooses what it sends. The docs say: one line, never the content of a mail |
| An old server or an old command | An old server answers `422`, status 3. An old command ignores the new key `notes` in `read` [code: `cli._checked`] |
| An old page | It leaves out a kind that it does not know (`feed.js`, `isShown`). `last_seq` of the summary stays the newest line that is no note, so it counts none |

## 6. Can it stand alone, and how large is it?

**Yes, on the 0.2 line, with none of the rooms cards.** No configuration, no table, no migration; an older version opens the database again, and
its page leaves the notes out. Expected: about 280 lines of code (server 140, command 50, page 90) and 250 lines of tests.

It meets the rooms cards in `store.py`, `members.py`, `cli.py`, `api.py`, `room-feed/feed.js` and `row.js`: small places, but the release has to be
brought into the v0.3 line soon after. There one question comes up: an agent in several rooms. **Recommendation:** `--room ID`, else the room
of the member file, else the room where `--to` sits and that was used last, else status 3.
