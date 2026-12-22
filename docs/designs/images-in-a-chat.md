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
- A request with an ID that is known gives the state back and types nothing. The owner's side remembers the last 64 IDs too and refuses a second one.
- Nothing is tried again by itself, not by the page, the server or the helper. A second send is a new ID, and only the person makes it: "Not sure it
  arrived. Look before you send it again", and two presses. A receipt that comes late turns `unsure` into `delivered`.

### Claude: the order matters [trial]

| Case | What happened |
|---|---|
| The path inside a sentence | It stays text. Claude wants to read the file and **asks for permission** |
| Path, text and Enter with no wait between | **The text was sent without the picture**, and the sign stood alone in the box |
| The sign came after | About 40 ms for a small file, 220 ms for 1 MiB, more than 4 seconds for 27 MiB |
| A file that is missing or not readable | It stays text |
| The file is deleted after the sign | The picture still arrives |
| A draft was in the box | Ctrl+S puts it aside. After Enter Claude **brings it back by itself**, also with two lines and in a turn |
| A draft was in the box, and we stop | Ctrl+U empties the box, Ctrl+S brings the draft back, whole |

A number of signs alone does not say which pictures are sent. So with pictures the gate works **only in a box that it has seen empty**:

1. The box is empty, or Ctrl+S makes it empty. It looks again. Not empty, or a draft was put aside before: `unsent`, "The terminal has a draft."
2. For each ID in order: the path of this ID alone in a paste, then wait until the box holds **exactly** the signs so far and one new one, with the next
   number. At most 1.5 seconds each. Because the box was empty and each step added one, the order of the signs is the order of the IDs.
3. The text in a paste of its own. The box must still begin with exactly these signs. Then the look at the process as today, then Enter.
4. Anything else before Enter: no Enter, Ctrl+U, look that the box is empty, Ctrl+S when a draft was put aside. `unsent`: "The picture did not
   reach Claude. Nothing was sent." If a person types there meanwhile, the gate presses nothing more.

A send with pictures has 8 seconds in all; one without keeps its 2.7 seconds and its rules, and never touches a draft.
**The receipt** compares four things with the submission: the text without the signs, the number of pictures, the names in the record against the IDs
in their order, and the time. When the text fits and a name does not, it is `unsure`, never `delivered`.

### Gemini
The same steps with its own sign, which stands over the box. agy **copies the file under a name of its own** [trial], so its record
does not show our ID: the empty box, the count at each step, the text and the time are the proof. A way to put a draft aside is not known: with a draft in the
box the answer is `unsent`.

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

**(a) `parlor-room show FILE "caption"`**, run by the agent:

1. It runs in the agent's account. It opens the file with that account's rights, cleans it with `image_check`, and refuses other types and more than 5 MiB.
   It writes the clean copy as `<id>` into the same private folder.
2. It prints one line: `Shown in the chat: <id> caption`. It needs no key, no address and no server.
3. The transcript holds this line as the answer of a command. The page draws the picture at that place. The server's record binds the ID to this session,
   this entry and the direction "from the agent", at the first sight; the same ID in another entry or session shows nothing.
4. The server asks the owner's side for `<id>` over its socket, once, and checks the bytes. The owner's side opens only a plain file of its
   folder, no link. **No side opens a path that a transcript names.**

A made-up line shows nothing: the ID must be in that owner's folder. For Claude, one rule lets it pass with no question:
`Bash(parlor-room show:*)`. A Codex in its sandbox may not write there [trial];
the owner can add the folder to `writable_roots`. For the pictures that Codex makes itself this is not needed.

**(b) Without a new habit**

| | What the record gives today | This page |
|---|---|---|
| Claude, a file tool | **Nothing.** The program knows a tool `SendUserFile`, but a plain terminal session does not have it [trial] | (a) is the way |
| Claude reads a picture | The bytes are in the transcript | The row says "Image not shown". It is Claude's look, not a message |
| Codex makes a picture | An item `imageGeneration` with the PNG in `result`, in the event and in the history [trial] | Drawn like (a), from the bytes of `result`. Its `savedPath` is not used |
| Gemini makes a picture | A link to a JPEG file in the answer [trial] | The link stays text; (a) is the way |

## 5. Keeping, and the limits

| | The room [code] | A chat |
|---|---|---|
| Types | PNG, JPEG, WebP; a moving one is refused; **no GIF** | The same on the server; the page and `show` turn nothing else in. A GIF becomes a still on the page; `show` refuses it |
| A message | One picture | Up to four |
| Size | 10 MiB, 8,192 pixels a side, 32 million in all | 1 MiB from the page, 5 MiB from `show`, the same pixels |
| All together | 1 GiB a room; the oldest over a day go first | 1 GiB for all chats, the same rule |
| Age | **No 30 days of its own.** A picture goes with its message: after 30 days, or later while it is one of the newest 2,000 | 30 days, then the caption and "Picture removed" |

A chat reaches back 7 days at most [code: `history`], so a person will seldom see "Picture removed". The owner's folder keeps its files 30 days too:
the agent may still need the file ("put this into the page").

**No second store of files.** The check, the cleaning, the folder with its rights and the answer headers are those of the room. The room's list is
bound to a room and to one picture for each message, so the chats get a list of their own (`pictures.sqlite` beside the access file).

## 6. What can go wrong

| Case | Answer |
|---|---|
| An older helper | It names no `pictures` in its status: no "+", and the server refuses such a send. It must never type the text alone |
| A picture that is really a page or a script | Only checked types; `nosniff` and the sandbox header of the room |
| No receipt after Enter | `unsure`. The pictures stay with the message, for a second send that the person decides |
| The server stops between `asked` and the answer | At the start each `asked` becomes `unsure` |

## 7. The changes, in order

1. The reader and long records (section 2). 2. The list, the routes and `show`. 3. The way to Claude and Codex, and the records back. 4. The page. 5. Gemini.

## 8. The drawing

A phone, a chat with one agent named Kite. On the right the person's bubble: two small pictures side by side, a kitchen shelf and a
hand-drawn plan, and under them "Which shelf fits the plan?". On the left Kite's answer in two lines, and under it one wide picture, a simple
drawing of a shelf with three boards, with the caption "The shelf with your measures". At the bottom the box: "+" at the left, one waiting picture
with an "x" above the text, the send button at the right. No path, no file name, no terminal. Next to it, smaller, the same picture large on a dark ground with a close button.
