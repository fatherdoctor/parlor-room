# Images in a chat with one agent

A person sends an agent a photo or a screenshot from the page, and an agent shows a picture in the chat. The room has images already;
this page is about the one-to-one sessions. **[code]** is read in this repository at release/v0.3. **[trial]** was tried with invented
pictures on Claude Code 2.1.355, the app-server of Codex 0.179.0 and agy 1.5.30. **[open]** is not tried. No code comes here.

## 1. What a person sees
- The "+" of the room stands in the box of a chat too: a photo, a screenshot, a pasted or dropped picture, up to four. Each waits above the
  text as a small picture with an "x". Text is optional.
- The sent bubble shows the pictures over the text. No path and no "[Image #1]" is ever shown. A tap makes a picture large.
- A picture of the agent stands at its place in the conversation, with its caption. A tap makes it large.
- "+" is there only when the agent's side says that it takes pictures. An older helper and a session that is only read have none.

## 2. A fault of today that comes first

**[trial]** A few large pictures in a Claude transcript left its chat nearly empty: the reader skipped a record over 256 KiB and stopped after 1 MiB,
and Claude writes pictures into the transcript as text. The repair is a change of its own: the picture data is cut out while the file is read, only
the rest counts, a record may have 12 MiB, and the page says "Image not shown" at the place.

## 3. From the person to the agent

**The page makes it small.** The room's store decodes no pixels, so it cannot scale [code: `image_check`]. The page draws each picture on
a canvas: at most 2,000 pixels a side, as PNG when that is at most 1 MiB, else as JPEG. That also drops the place and the camera, and
makes a still of a GIF. The server checks and cleans it again with `image_check` and takes at most 1 MiB.

**The bytes go to the agent's side, not a path.** The agent can run under another account. The server adds the pictures to the send
request on the owner's socket. The owner's side checks them, and writes them into its own folder with mode 0700, under the name `<id>.png` or
`.jpg`. No folder is shared and no permission changes.

| Agent | How it takes a picture | Tried |
|---|---|---|
| Claude | A pasted path that stands **alone in its paste** turns into `[Image #1]`. Then the text follows in a second paste, then Enter. No permission question | [trial] PNG, JPEG, WebP, GIF, a space in the name, two and more, idle and in a turn |
| Codex | `localImage` with a path, in `turn/steer` while a turn runs and in `turn/start` when it is idle | [trial] the model saw the colors in both |
| Gemini | The same as Claude; the sign is a line over the box, `1 media attached`, `2 media attached` | [trial] one, two, and in a turn; no permission question |

### One submission, one attempt
- The page gives each press on Send a **submission ID**; it is the ID of the message in the page's outbox, whose check marks show the state.
- Before a byte leaves, the server writes its own record: the ID, the session, the direction, the picture IDs **in their order**, a hash of the text, and
  the state `asked`. The state then becomes `delivered`, `unsent` or `unsure`, the three words of the marks of today.
- **`unsent` only when it is certain that no Enter was pressed** and no call to Codex left. Any time limit, lost connection or restart after that is `unsure`.
- A request with an ID that is known gives the state back and types nothing. **Both sides keep the ID on the disk before the first key**, so a send
  that ran into the time limit stays one send, also when the server and the helper both start again.
- Nothing is tried again by itself, not by the page, the server or the helper. A second send is a new ID, and only the person makes it: "Not sure it
  arrived. Look before you send it again", and two presses. A receipt that comes late turns `unsure` into `delivered`.

### Claude: the order matters [trial]

| Case | What happened |
|---|---|
| The path inside a sentence | It stays text. Claude wants to read the file and **asks for permission** |
| Path, text and Enter with no wait between | **The text was sent without the picture**, and the sign stood alone in the box |
| The sign came after | About 40 ms for a small file, 220 ms for 1 MiB, more than 4 seconds for 27 MiB |
| The file is deleted after the sign | The picture still arrives |
| A draft was in the box | Ctrl+S puts it aside. After Enter Claude **brings it back by itself**, also with two lines and in a turn |
| A draft was in the box, and we stop | Ctrl+U empties the box, Ctrl+S brings the draft back, whole |
| **Gemini:** Ctrl+U on an attached picture and a draft in the box | [code] Ctrl+U presses once and a picture that stays gets no more key; a draft gives `unsent` |

A number of signs alone does not say which pictures are sent. So with pictures the gate works **only in a box that it has seen empty**:

1. The box is empty, or Ctrl+S makes it empty. It looks again. Not empty, or a draft was put aside before: `unsent`, "The terminal has a draft."
2. For each ID in order: the path of this ID alone in a paste, then wait until the box holds **exactly** the signs so far and one new one, with the next
   number. At most 1.5 seconds each. Because the box was empty and each step added one, the order of the signs is the order of the IDs.
3. The text in a paste of its own. The box must still begin with exactly these signs, and end with the text.
4. **The guarded Enter.** A look is not exclusive: a person can type after it. So the gate turns the input of the pane off (`select-pane -d`), waits 0.1
   seconds until keys that are on their way are drawn, and looks at the whole box and the process once more. Then **one** tmux command compares the pane,
   the program, the tag and the cursor, turns the input on, and presses Enter; or it turns the input on and says `stale`. A key of the person in this
   moment is dropped, never mixed in. tmux itself turns the input on after 2 seconds, also when the gate ends [trial: tmux 3.5a].
5. A stop before Enter, and the box holds only what we typed: Ctrl+U in the same guarded way, then Ctrl+S for a draft that was put aside. The box holds
   anything else: **no more keys, nothing is deleted**, and the page adds "Your draft is put aside there. Ctrl+S brings it back."
   Both are `unsent`: "The picture did not reach Claude. Nothing was sent."

A send with pictures has 8 seconds in all; one without keeps its 2.7 seconds and its rules, and never touches a draft.
**The receipt** compares four things with the submission: the text without the signs, the number of pictures, the names in the record against the IDs
in their order, and the time. When the text fits and a name does not, it is `unsure`, never `delivered`.

### Gemini
The same steps with its own sign, which stands over the box. A Gemini chat takes one to four pictures **with a text**; a picture without a text is
refused, and while Gemini works the page says "Gemini takes no picture in this step. Send it again in a moment." Tried with a real agy 1.5.30: 20 of 20
pictures arrived, idle and in a turn, also two at once and a JPEG. agy saves pictures under its own names and can
convert a PNG to JPEG. The gate checks the pasted pictures in the box before pressing Enter. A record after that Enter
is evidence when its text and picture count match, and each name resolves to an image owned by the account in the
conversation's upload folder. The gate uses only the last part of each name. A box with a draft gives `unsent`.
After a stop the guarded Ctrl+U is pressed. When a picture stays attached, no more keys are pressed, and the next
send with pictures is refused.

### Codex
- `turn/start` and `turn/steer` say yes to a file that does not exist [trial]. So the file is written and checked before the call.
- The thread keeps the path, not the bytes [trial]. The queue keeps the bytes: a list of the queue would pass the frame limit of 4 MiB and the chat
  would lose its connection. So **a message with pictures never goes into the queue.** When Codex refuses it in this step (a review, a
  compaction), the page says "Codex takes no picture in this step. Send it again in a moment." and keeps the draft.
- The item in the thread names the path of our ID, so the receipt compares the IDs in their order. No answer to the call is `unsure`.

### Whose picture it is
The server's own record says it, not the transcript. With the receipt the record gets the ID of the message (Claude's `uuid`, the item of Codex, the step of
Gemini). A bubble shows the pictures of the submission that has its ID, and no other. A picture that the person pasted in the terminal has no
submission: "Image not shown". No path from a transcript is opened.
**Each fetch is checked again:** the sign-in; the session; that this ID belongs to this session, this message and this direction, or waits and is of this
device. Then the file is opened below the folder of the store: a plain file of this account, no link at any step, and the size and the sha256 of
the record. Else `404`.

## 4. From the agent to the person
**(a) `parlor-room show FILE "caption"`** works in all three programs. **Claude Code and Gemini bind the receipt at the gate when the command runs.**

1. The command asks the gate of its session over the owner's socket. The gate takes the process of the caller from the socket, not from its words, and it
   must descend from the agent process of **this** gate (the walk of the room's members [code: `members.Identity`]). Two sessions of one account are two processes.
2. The transcript has the running tool call already while the command runs [trial]. The gate takes the one open call whose command has
   `parlor-room show`. None or two: refused, "Run it alone".
3. The gate reads the picture's bytes from the command, cleans them (at most 5 MiB), writes the file, and keeps the receipt on the disk: a new random ID,
   the session, the ID of the tool call, the sha256. The command prints `Shown in the chat: <id> caption`.
4. The server sees this line in the answer of a call, and asks **the gate of that session** for the ID **and** the ID of that call. The gate gives the bytes only when
   both are those of the receipt. The server keeps the picture with session, call and direction. **No side opens a path that a transcript names.**

The line in another session, another call or a printed file shows nothing. The gate checks the caller before and after
reading the end of the record. It refuses an incomplete last line or an oversized record.

- **Claude Code 2.1.355** pairs the assistant’s `tool_use.id` with `tool_result.tool_use_id`. One rule lets the
  command pass with no question, `Bash(parlor-room show:*)`.
- **Gemini (agy 1.5.30)** starts a shell below agy [trial]. A nearer registered agent rules out this gate.
  After the latest `USER_INPUT`, the model’s completed `PLANNER_RESPONSE` lists `run_command` in `tool_calls`
  with a JSON-quoted `args.CommandLine`. The first result is the next step, then one per call in order.
  The matching `GENERIC` step must be absent or `RUNNING`. The receipt names the registered transcript
  (path digest, device and inode) and that result step. A `SYSTEM_MESSAGE` can wake the same turn.
- **Codex** shares a process across threads. The command needs write access to the account’s picture
  folder and leaves a receipt there without a thread. The bridge binds it once to the linked thread and item
  when a completed `commandExecution` (saved as `CommandExecution`) ran just `parlor-room show`, succeeded
  and printed only that line. Environment variables choose this route and prove no thread identity.

**(b) Without a new habit**

| | What the record gives today | This page |
|---|---|---|
| Claude, a file tool | **Nothing.** The program knows a tool `SendUserFile`, but a plain terminal session does not have it [trial] | (a) is the way |
| Claude reads a picture | The bytes are in the transcript | The row says "Image not shown". It is Claude's look, not a message |
| Codex makes a picture | 0.179.0 uses `imageGeneration` (saved as `ImageGeneration`). The 0.180.0 record uses `Extension` with `kind: image_gen.generation` | The reader takes the bytes in `result` of a successful item and binds them to its thread and item ID. A saved path alone gives “Picture made” |
| Gemini makes a picture (agy 1.5.30) | The image generator returns a JPEG path in a `SYSTEM_MESSAGE` [trial] | Gemini can run (a) on that file in the same turn. A link alone stays text |

## 5. Keeping, and the limits
| | The room [code] | A chat |
|---|---|---|
| Types | PNG, JPEG, WebP; a moving one is refused; **no GIF** | The same on the server; the page and `show` turn nothing else in. A GIF becomes a still on the page; `show` refuses it |
| A message | One picture | Up to four |
| Size | 10 MiB, 8,192 pixels a side, 32 million in all | 1 MiB from the page, 5 MiB from `show`, the same pixels |
| All together | 1 GiB a room; the oldest over a day go first | The same for all chats |
| Age | **No 30 days of its own.** A picture goes with its message: after 30 days, or later while it is one of the newest 2,000 | 30 days, then the caption and "Picture removed" |

The owner's folder keeps its files 30 days too: the agent may still need one ("put this into the page").
**No second store of files:** the check, the folder and the headers are those of the room. Only the list is new (`pictures.sqlite` beside the access file).

## 6. What can go wrong
| Case | Answer |
|---|---|
| An older helper | It names no `pictures` in its status: no "+", and the server refuses such a send. It must never type the text alone |
| No receipt after Enter | `unsure`. Its pictures stay bound to it. A second send, which the person decides, gets copies with new IDs; no new upload |
| The first one arrives after the second send | The names in the record say which it is. The first turns `delivered`; both bubbles stand there. For Gemini, if both sends have the same text and picture count, both stay `unsure` until both records are present. The oldest record then goes to the oldest send |
| A side stops between `asked` and the answer | At its start each `asked` becomes `unsure` |
| Stop is pressed right after a send with pictures | Claude puts signs and text back into the box. They stay there; the page says so [open with pictures] |

## 7. The changes, in order
1. The reader and long records (section 2). 2. The list, the routes and `show`. 3. The way to Claude and Codex, and the records back. 4. The page. 5. Gemini.

## 8. The drawing
A phone, a chat with one agent named Kite. On the right the person's bubble: two small pictures side by side, a kitchen shelf and a
hand-drawn plan, and under them "Which shelf fits the plan?". On the left Kite's answer in two lines, and under it one wide picture, a simple
drawing of a shelf with three boards, with the caption "The shelf with your measures". At the bottom the box: "+" at the left, one waiting picture
with an "x" above the text, the send button at the right. No path, no file name, no terminal. Next to it, smaller, the same picture large on a dark ground with a close button.
