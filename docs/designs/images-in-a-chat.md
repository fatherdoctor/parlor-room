# Images in a chat with one agent

A person sends an agent a photo or a screenshot from the page, and an agent shows a picture in the chat. The room has images already;
this page is about the one-to-one sessions. **[code]** is read in this repository at release/v0.3. **[trial]** was tried with invented
pictures on Claude Code 2.1.355 and the app-server of Codex 0.179.0. **[open]** is not tried. No code comes here.

## 1. What a person sees

- The "+" of the room stands in the box of a chat too: a photo, a screenshot, a pasted or dropped picture, up to four. Each waits above the
  text as a small picture with an "x". Text is optional.
- The sent bubble shows the pictures over the text. No path and no "[Image #1]" is ever shown. A tap makes a picture large.
- A picture of the agent stands at its place in the conversation, with its caption. A tap makes it large.
- "+" is there only when the agent's side says that it takes pictures. An older helper, a session that is only read, and Gemini for now have none.

## 2. A fault of today that comes first

**[trial]** A chat whose transcript holds one large picture is nearly empty. The reader skips every record over 256 KiB (`MAX_TAIL`)
and stops after 1 MiB (`MAX_HISTORY_SCAN`). Claude writes a picture into its transcript as text, so 190 KiB of picture are
over the limit. With two such messages the page showed 2 entries of the conversation and none of the person's. This happens today, also when
Claude only reads a screenshot. The receipt has the same limit, so such a message would end as "not confirmed".
The repair: a long record is read whole once, up to 12 MiB, its picture data is cut out, and the small rest is used and remembered. Only
the rest counts for the 1 MiB. It is a change of its own and it helps without the rest of this page.

## 3. From the person to the agent

**The page makes it small.** The room's store decodes no pixels, so it cannot scale [code: `image_check`]. The page draws each picture on
a canvas: at most 2,000 pixels a side, as PNG when that is at most 1 MiB, else as JPEG. That also drops the place and the camera, and
makes a still of a GIF. The server checks and cleans it again with `image_check` and takes at most 1 MiB. Claude itself made a picture of
4000 x 3000 into 2000 x 1500 [trial], so nothing is lost.

**The bytes go to the agent's side, not a path.** The agent can run under another account. The server adds the pictures to the send
request on the owner's socket. The owner's side checks them, and writes them into its own folder with mode 0700, under the name `<id>.png` or
`.jpg`. No folder is shared and no permission changes.

| Agent | How it takes a picture | Tried |
|---|---|---|
| Claude | A pasted path that stands **alone in its paste** turns into `[Image #1]`. Then the text follows in a second paste, then Enter. No permission question | [trial] PNG, JPEG, WebP, GIF, a space in the name, two and more, idle and in a turn |
| Codex | `localImage` with a path, in `turn/steer` while a turn runs and in `turn/start` when it is idle | [trial] both calls and the record; what the model sees is [open] |
| Gemini | Its help names no way. Its change log says that media can be attached in a conversation | [open], a script is ready |

### Claude: the order matters [trial]

| Case | What happened |
|---|---|
| The path inside a sentence | It stays text. Claude wants to read the file and **asks for permission** |
| Path, text and Enter with no wait between | **The text was sent without the picture**, and the sign stood alone in the box |
| The sign came after | About 40 ms for a small file, 220 ms for 1 MiB, more than 4 seconds for 27 MiB |
| Two paths with a space between | Two signs. With a line break between: no signs |
| A file that is missing or not readable | It stays text |
| The file is deleted after the sign | The picture still arrives |

So the gate pastes one path, **waits until the number of signs in the box is one more**, and goes on. After 1.5 seconds with no sign it presses
no Enter. It empties the box with Ctrl+U only when the box was empty before; else it leaves all as it is. The page says "The picture did not reach Claude. Nothing was sent." and keeps the draft. The send with
pictures has 8 seconds in all, one without has the 2.7 of today. This is the one place where the gate looks at the box; it looks for the sign only.
A draft that already stands in the box is no reason to stop, as today; its own signs are counted before.
**The receipt.** The record is `[Image #7] the text`; the number counts up in a session. The receipt takes the signs off the front, compares the text
as today, and compares the number of pictures.

### Codex

- `turn/start` and `turn/steer` say yes to a file that does not exist [trial]. So the file is written and checked before the call.
- The thread keeps the path, not the bytes [trial]. The queue keeps the bytes: a list of the queue would pass the frame limit of 4 MiB and the chat
  would lose its connection. So **a message with pictures never goes into the queue.** When Codex refuses it in this step (a review, a
  compaction), the page says "Codex takes no picture in this step. Send it again in a moment." and keeps the draft.

### How the bubble finds its pictures

The record names the file: Claude in a hidden record after the message (`[Image: source: ...]`, with the same `promptId`) or in
`inlinedImagePaths` when it came during a turn; Codex in the item. The server takes the **last part of that name only**, and only when it is an ID of its own list for
this session. It opens nothing at that path. A picture that the person pasted in the terminal has no such ID: the bubble says "Picture, not from this page".

## 4. From the agent to the person

**(a) `parlor-room show FILE "caption"`**, run by the agent:

1. It runs in the agent's account. It opens the file with that account's rights, cleans it with `image_check`, and refuses other types and more than 5 MiB.
   It writes the clean copy as `<id>` into the same private folder.
2. It prints one line: `Shown in the chat: <id> caption`. It needs no key, no address and no server.
3. The transcript holds this line as the answer of a command. There the page draws the picture instead of the row. So the place is right by itself.
4. The server asks the owner's side for `<id>` over its socket, once, checks the bytes again and keeps them. **It never opens a path.**

A made-up line shows nothing: the ID must be in that owner's folder. For Claude, one rule lets it pass with no question:
`Bash(parlor-room show:*)`. A Codex in its sandbox may not write into the folder; the owner adds the folder to `writable_roots` [open].

**(b) Without a new habit**

| | What the record gives today | This page |
|---|---|---|
| Claude, a file tool | **Nothing.** The program knows a tool `SendUserFile`, but a plain terminal session does not have it [trial] | (a) is the way |
| Claude reads a picture | The bytes are in the transcript | The row says "Picture" and stays closed. It is Claude's look, not a message |
| Codex makes a picture | An own item, `imageGeneration`, with the bytes or a file ID [schema] | Drawn like (a) when it has the bytes [open: a real one] |
| Codex looks at a picture | `imageView` with a path [schema] | A row with no picture |

## 5. Keeping, and the limits

| | The room [code] | A chat |
|---|---|---|
| Types | PNG, JPEG, WebP; a moving one is refused; **no GIF** | The same on the server; the page and `show` turn nothing else in. A GIF becomes a still on the page; `show` refuses it |
| A message | One picture | Up to four |
| Size | 10 MiB, 8,192 pixels a side, 32 million in all | 1 MiB from the page, 5 MiB from `show`, the same pixels |
| Uploads | 10 in 10 minutes for a device; 4 wait, for 60 minutes | 20 in 10 minutes; 8 wait, for 60 minutes |
| All together | 1 GiB a room; the oldest over a day go first | 1 GiB for all chats, the same rule |
| Age | **No 30 days of its own.** A picture goes with its message: after 30 days, or later while it is one of the newest 2,000 | 30 days, then the caption and "Picture removed" |

A chat reaches back 7 days at most [code: `history`], so a person will seldom see "Picture removed". The owner's folder keeps its files 30 days too:
the agent may still need the file ("put this into the page").

**No second store of files.** The check, the cleaning, the folder with its rights and the answer headers are those of the room. The room's list is
bound to a room and to one picture for each message, so the chats get a list of their own (`pictures.sqlite` beside the access file).

## 6. What can go wrong

| Case | Answer |
|---|---|
| Another session's ID | The list is asked with the session; no picture |
| An older helper | It names no `pictures` in its status: no "+", and the server refuses such a send. It must never type the text alone |
| A picture that is really a page or a script | Only checked types; `nosniff` and the sandbox header of the room |
| No receipt after Enter | "Not confirmed", as today. The pictures stay in the draft |

## 7. The changes, in order

1. The reader and long records (section 2). 2. The list, the routes and `show`. 3. The way to Claude and Codex, and the records back. 4. The page.
Gemini follows when its trial is done.

## 8. The drawing

A phone, a chat with one agent named Kite. On the right the person's bubble: two small pictures side by side, a kitchen shelf and a
hand-drawn plan, and under them "Which shelf fits the plan?". On the left Kite's answer in two lines, and under it one wide picture, a simple
drawing of a shelf with three boards, with the caption "The shelf with your measures". At the bottom the box: "+" at the left, one waiting picture
with an "x" above the text, the send button at the right. No path, no file name, no terminal. Next to it, smaller, the same picture large on a dark ground with a close button.
