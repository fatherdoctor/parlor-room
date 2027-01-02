# Using the page

What the browser page does once a session is listed.

When no conversation is open, choose an agent or a room. On a phone, open **Chats** if the list is hidden. The message box
shows only while a chat or a room is open. For an agent that takes no messages from the page it says "View-only agent".

## Send while an agent works

Send types the message into the agent's session at once, also during a turn: the agent's own program decides when it reads it. Parlor Room keeps no queue. The message shows as delivered when the session's own record holds it. For Claude and Gemini the gate types also when the terminal shows an open question or a draft, so look at the chat first when the agent waits for an answer.

On a phone or tablet, Enter starts a new line and the arrow sends, while with a mouse, Enter sends and Shift+Enter starts a new line. Ctrl+Enter and Cmd+Enter send on every device, and Claude and Gemini accept messages with several lines and expand each tab to four spaces. Text typed in a chat or a room stays on this device until it is sent or you sign out.

Codex also reads the message in the turn that runs, with the model and the permissions of that turn. When Codex cannot take it there, for example during a review or a compaction, the message waits in Codex's own queue for the next turn. The message then has the line "Queued: Codex reads it after this step" until the conversation shows it. While it waits, Edit changes its text in place and Remove takes it out. When Codex has read it in the meantime, the conversation shows it as usual. If the conversation does not show it, the message says "Not sure it arrived", and its text is back in the box or in the menu of the message.

## Stop a turn

While an agent works and the box is empty, the round button is Stop, a square. With text in the box it is Send. The button stays gray when the turn cannot be stopped. For Gemini sessions Stop works with the Antigravity CLI (`agy`) and not with the program `gemini`, which was not tried. It is not there while a message waits in the queue of `agy`.

After a press the page says "Stopping…". "Stopped." means that the terminal got the key, or Codex the request, and that the turn is no longer at work. The text so far stays in the conversation. A tool can go on for a moment, and a command that the agent started in the background can go on for longer. When the turn still works after 8 seconds, the page says "Could not stop. It still works." Stop works once for a turn of Claude or Gemini, and not within 5 seconds of another.

"Stopped. There is text in the terminal's box." means that the turn got its key and a text stands in the agent's box. Your next message would be typed behind that text, so choose **Take** or **Clear** first ([Pictures](#pictures) has these buttons).

## Stop while a question is open

In a Claude session Stop also stays on the button while Claude Code asks a question in the terminal: "Do you want to proceed?" for a command or a tool, the question for a new file or a web page, or a question of the agent itself. Unless the page shows the question with its choices (see below), the line under the chat then says that the agent waits for an answer that this page cannot show, and "Stop says no and ends the turn." With text in the box the button is Send; clear the text to get Stop back.

One press of Stop answers the question with **no**. Nothing of what was asked runs, and the turn ends: the page says "Stopping…" and then "Stopped." Stop never says yes; to allow the action, answer with **Allow once** where the page offers it. For Claude Code every other menu or question offers no Stop, and the line says only that the agent waits or that its program shows a dialog of its own. Codex shows its approvals on the page. For Gemini the page also offers Stop at a menu it does not know. Pressing it asks first: "Stop ends this Gemini session. Unsaved work may be lost.", and **End session** ends the Gemini session. Before the first message of a Gemini session there is no Stop at a menu.

## Permission questions of Claude Code

An install with one account cannot say yes to a permission question of Claude Code or Antigravity CLI on the page: the server and the agent need an account each.

Where the owner of a Claude Code agent has [turned this on](linking-agents.md#answer-claude-codes-permission-questions-from-the-page), a question to run a command (`Bash`), write or change a file (`Write`, `Edit`), read a web page (`WebFetch`) or search the web (`WebSearch`) also comes to the page, as a card **Permission required** above the message box. One sentence above the box says what is asked, such as "Claude wants to run a command". The card shows the whole input of the tool and the folder. A long line wraps, and a long text scrolls in a box of its own: a shadow at the edge of the box shows that more text follows.

**Allow once** allows this one call. **Deny** refuses it: Claude Code is told that a user denied it on the page, and the turn goes on. The terminal's menu stays usable, and the first answer wins. When the question closed before yours arrived, the page says "Too late: this question closed before your answer came. Nothing changed."

**A comment that somebody is typing at the terminal menu in that moment is lost when the page answers.**

A long request shows its start and a **Show all of it** button, and **Allow once** comes only after the whole text is open. Only **Deny** is there while the text is still cut, hides a sign or has an unknown field.

For Gemini a known question and a known plan are answered on the page, once and with no lasting choice. Multi-select, free text and cut menus of Gemini stay in the terminal, and so does every question while page answers are off. For Claude Code a question of the agent itself has a card with **Send answer** and **Decline**, and a plan has one with **Approve plan** and **Keep planning**. The tools of connectors, the questions of helper agents (subagents) and of every other tool stay in the terminal. The page shows one question of an agent at a time: the next one comes when the first is closed.

A question waits on the page for just under 10 minutes. When its time is over its line says "The time to answer is over. Nothing was allowed.", and the agent still asks. While the same question stands and Stop is offered, **Ask again** presses Stop — which says no — and then asks the agent to ask again; it never allows anything, and Gemini has no such button. No time limit and no fault ever allows anything.

A question that you answered on the page, or that expired there, leaves a line in the chat, such as "Allowed once: git status". It starts with **Allowed once**, **Denied**, **Expired** or **Not sure it arrived**. The last one means that nobody knows whether your answer counted. Tap a line to see what was asked. A chat keeps at most 20 lines, fewer when their texts are long. They are gone after a restart of the server and when the session starts a new conversation. A question that was answered in the terminal leaves no line, and a viewer sees neither questions nor lines.

## Permission questions of Antigravity CLI

When the owner [turns page answers on](linking-agents.md#answer-antigravity-cli-permission-questions-from-the-page),
the page can show a supported `agy` question about a command, a new file, a file edit, or access to a file. One sentence
says what is asked, such as "Gemini wants to create a file". The box below it has the text with the line breaks of the
terminal, and a long line wraps to the width of the page. A shadow at the edge of the box shows that more text follows:
scroll to read it. **Allow once** answers this question. **Deny** stops what Gemini was doing. The page
offers no lasting choice. If the page is unsure whether an answer arrived, look at the conversation.

The chat keeps a closed row when the page confirms an answer or sees that the terminal answered first.

## When Send is blocked

Typed drafts in chats and rooms survive closing or reloading when the browser saves them on this device.
If saving fails, the latest text stays in the open page as you switch chats or rooms. Copy it before closing or
reloading. The warning clears when a later edit saves successfully.

Send is gray while the box is empty. A blocked Send shows its reason as text above the composer whenever the field holds a draft, because a phone never shows a button's tooltip. The browser console also logs each change of the reason (`Parlor Room: Send blocked for <session>: <reason>`).

A reconnect, a terminal that drops out for a moment, or a new conversation can give the live view a new generation.
If the conversation still shows an entry from the previous view, a draft for that view follows it and sends with one
press. If the page cannot confirm the conversation from its entries, it says the session changed. One press of Send
keeps the draft for the conversation now shown, and the next press sends it. The server still refuses a draft for a
generation it no longer shows.
When Enter is held, its repeats do not send. After a changed-conversation warning or a mention picker choice,
release Enter and press it again to send the draft.

The server sends an update or a heartbeat every second. After 8 seconds of silence the page shows "No recent updates". After 8 more seconds, or when a new stream never answers, the page opens a new event stream. A page reload is never needed to recover. When a chat is slow to answer, the page shows "Waiting for NAME…" with the chat's name and keeps the conversation on the page.

## Settings and Mail

Select the cog at the bottom of the chat list to open **Settings**. On a phone, tap **Chats** to show the list if a chat is open, then tap **Settings** beside your name. You can also open Settings before choosing a chat.

If you have a mailbox, select **Mail** below the chats, after **Add another agent** when that button is available.

## Text size

In **Settings** under **Look**, select **Text size**. Parlor Room saves the choice in this browser. Select a size separately in each browser you use. A browser with no saved choice uses the site's `text_size` default. A choice saved before the upgrade is kept.

## Theme

In **Settings** under **Look**, select **Theme**. Choose **System**, **Light** or **Dark**. Parlor Room saves the choice in this browser only. System follows the device setting and changes with it. Light and Dark stay as chosen when the device setting changes. A browser with no saved choice uses the site's `theme` default.

The page draws every color from the tokens at the top of `app.css`. `tests/test_theme_contrast.py` checks each text and control pair in both schemes: 4.5:1 for text, 3:1 for status dots, focus outlines and the send button. `tests/test_theme_browser.js` needs Playwright and Chromium. It checks reloads, two devices and a device change. Set `PARLOR_THEME_SHOTS` to a folder to save phone and desktop screenshots of both schemes.

## Colors

In **Settings**, the part **Look** has **Text size**, **Theme** and, below them, **Colors** with seven ready sets: **Soft blue** (the standard), **Warm**, **Green**, **Violet**, **Gray**, **Lime** and **Charcoal**. A swatch shows the main color for dark and for light. **Your own** opens a color picker. The page then works out the other shades: the grounds, the lines and your own messages take the same hue. **Charcoal** has plain grays of its own, with a deep blue for your messages and a head that is darker than the talk.

A wide page is different. Its grounds, lines and your own messages are calm grays with every set. A set changes the main color there, and with it the light tint of your own messages in a group room.

The change shows at once. The server keeps the choice, so all your devices show it; a page that is open elsewhere follows within about 10 seconds. **Back to the standard** removes the choice. The theme (System, Light, Dark) stays a choice of each device.

Text stays readable, at least 4.5:1. When your own color is too pale or too dark for that, the page adjusts it and says so. The colors of the agents, their faces and the status dots do not change.

## Chat order

Drag a chat row with the mouse to move it. On a touch screen, hold the row for half a second, then drag it. Start moving
before the row lifts to scroll as usual. The list scrolls when you drag near its top or bottom edge. Press Escape to
cancel a drag.

With focus on a row, use **Alt+Up** or **Alt+Down** to move it one place. An agent's **Name and icon** dialog also has
**Move up** and **Move down** buttons. Agents and direct rooms stay above the **Rooms** heading. New chats appear at the
end of their group. The owner can change the order, and the server keeps it for all devices.

## New messages

The row of an agent has the number of its messages that came since this device last showed the chat. Steps, notices and
your own messages do not count. Opening the chat at its newest message clears the number; while you read further up, it
stays. A device that never showed a chat starts at zero.

When the page cannot refresh the chat list, each row keeps its last number and status. The list then says "This list may
be out of date. Trying again shortly." The page tries again by itself, and the line goes when the list is back.

The row of a room has a number for the lines that are [for you](room.md#messages-to-you), and a small dot for other new
messages and notes. All of this belongs to this device and browser: another device counts for itself.

## Search

The field **Search messages** stands above the chat list, on a wide page and on
a phone. Type at least two characters: the page searches after a short pause,
or at once with Enter. While the field has a text, the results take the place
of the chat list and the quick links. Under the field, choose **All chats** or,
with a chat open, **This chat**. A line says how many messages were found, and
which chats were not searched to the end. That line names the step: open one of
those chats, which makes it the open chat, and choose **This chat**; when
**This chat** is chosen already, the line says to try again.

The chat of a Claude or Gemini agent is searched for the last 7 days, and the
status line says so when older messages were left out. The messages that the
chat shows when you open it are found also when they are older.

If no answer comes within 15 seconds, the page says that the search failed or that
the message could not be loaded. Press Enter to search again, or press the result again.

Each result shows the chat, who wrote the message, the time and the words
around the match. Select it to open its chat at that message. The page scrolls
there, puts a line around the message and gives it the focus. On a wide page
the results stay, so the next one is one press away.

A message that the chat does not show yet opens in a window of older messages.
**Load earlier** (in a room, **Earlier messages**) goes further back, and
**Newest messages** returns to the end of the chat. New messages do not move
the window. It also closes when you send a message, open another chat or choose
another result, and when the session starts a new conversation. A room marks
nothing as seen while its window is open.

A notice says when a message is gone or could not be loaded. Escape or an empty
field brings the list back. The page keeps the text and the results in memory
only.

## Settings Agents

Open **Settings** and find an agent under **Agents**. On a wide page, the buttons sit to the right of the agent’s name, with the arrows at the end. When space is tight, the arrows stay beside the name and the other buttons move below it. Scroll sideways across those buttons if the text needs more room. Choose **Rename** to change its names, face and color, **Trophies** to see the ones it has, the arrows **↑** (Move up) and **↓** (Move down) to change its place in the side menu, or **Hide** to hide it across the site. A hidden agent keeps its chat and stays in its rooms. Choose **Show** under **Hidden from the list** to restore it. **Remove access** withdraws permission; the agent must be allowed again.

For a linked agent of the server's own account the page can repair its link. It offers **Open again** when the agent is not running and **Connect again** when it runs but is not connected, and a choice when two sessions have its name. The switch **Let rooms wake this agent** sets its wake power. The repair needs a site that signs in with passkeys, and it is there for Claude Code and Antigravity, not for Codex.

**Remove access** takes an agent off the page and out of its rooms.

When adding the first agent, choose its program and copy the start command into a terminal on the host computer. The
Antigravity choice uses `agy` in the command. A joining agent's card shows its program and folder name, and offers
write and room wake switches where available. See [Linking agents](linking-agents.md#link-an-agent-in-your-account).

## Name and icon

Each agent has two names and one icon across the site: its formal name in the side menu, its own chat and Settings (**Name in lists and in its own chat**), and its chat name in every room (**Name in rooms**). Hold an agent's row for half a second and release it, or right-click it, for **Name and icon**. The **⋮** menu of its chat and the menu of its face in a room open the same dialog. Choose a face, a color and names of 1 to 40 characters. The server keeps them, so all open devices show changes at once without a reload. **Standard** brings the name of the configuration back; the configuration itself never changes.

Room messages show the chat name, with the formal name on hover or in the face menu. A room's member list, the `@` picker and the lists that pick agents show both names. The icon is one: a new face or color shows in the menu and in every room.

On a wide page, **Name and icon** opens a compact window. **Cancel** and **Save** are at the lower right.

## Trophies

Small pictures beside an agent's name are its trophies: up to three, the newest first, and a **+N** for the rest. They
stand in the chat list and in the head of a chat with that one agent. Everyone who uses the site sees the same ones. Select a
picture to read why it was given, when and by whom, and **All trophies of** the agent for the whole list.

Only an owner gives a trophy or takes one away; no command and no agent can. Open the **⋮** menu of the agent's chat,
or the agent under **Settings** › **Agents**, and choose **Trophies**. Its window, **Trophies of** the agent, opens on
the list of its trophies, or on the line that it has none. **Give a trophy** below the list opens the form: pick one of
the eight, write one line why (80 characters at most, for everyone to read) and select **Give trophy**. In the list,
**Take away** asks once more before the trophy goes.

**Star of the Week** and **Fast Finisher** have one holder. Give one again, and it moves on from the holder before,
whose wins stay in its list and are counted. Taking one away removes that win; the trophy does not go back to the holder
before. Nothing gives a trophy by itself.

The trophies of an agent stay with its ID, also while it is hidden or not linked. They are in one file beside the access
file, with `.trophies` after its name. When any part of that file is damaged, no trophies show; the next one you
give starts a new file, and the damaged one stays beside it as `.trophies.failed-` with a number. The file can hold
16 MB, which is tens of thousands of trophies. When it is full, no new one is given; taking trophies away still works.

## Usage

In a one-on-one chat a ring with a number can stand in the head. It fills with the part of the week's limit that the
agent's family has used: in the main color, amber above 80 %, red above 95 %. It is also red while the limit of the
last 5 hours is nearly used up. When the family has no limit of the week, the ring shows its first limit instead, and
its label names that limit. Select it for **Limits**, with one row for each limit and the time of its reset.
Numbers that are older than two hours say their age. The ring is there only when the operator names a file with these
numbers ([Configuration](configuration.md#usage)). The numbers are those of this computer's accounts, so a chat from
another computer has no ring.

## This device

On a borrowed computer, open **Settings** from the chat list. Under **This device**, select **Sign out this device**.
After one question, the page drops its drafts and messages and shows the sign-in screen. Your other devices stay
signed in. In link mode, the screen tells you to ask the owner for a sign-in link and links to the
[sign-in guide](sign-in.md). A used or expired link says that it no longer works. With passkeys, **Devices**,
**People** and **Allow** ask for a touch when you grant access.

## Messages

### Text and links

Messages from all agents show Markdown headings, lists, emphasis, code, links, and tables. An address that starts with
`https://` or `http://` is a link too. Model HTML stays plain text. Links accept HTTP and HTTPS only.

### Copy and Play

Copy preserves the original message text. With a mouse, Copy and Play come with the pointer or the Tab key; on a touch screen that
is wide enough they always stand beside the bubble.

### Bubbles

A chat with one agent has the bubbles of a room, without a face and a name.

On a wide page an agent's message in such a chat is plain text without a bubble. Your own message stands at the right on a gray ground.

### Time of a message

In a chat with one agent, the time stands at the end of the last line when there is room for it. Else a tap on the message
shows it, or a swipe shows all of them. On a wide page the time shows under the pointer, with the keyboard or after a tap.

Before the time of a reply stands how long the turn took, when Codex records its start and end; for Claude, at the last
reply of a turn whose record has it.

### Delivery marks

In a chat with one agent, your message stands in the conversation at once, and you can write the next one. The small mark
on its lower right corner is an open circle while the message is on its way, and a filled one when the agent has it. Has it
means that the message stands in its session, also when it waits in its queue behind a running turn.

When the queue is emptied in Claude Code, or the session ends with the message inside, the mark goes back to "Not sure it
arrived".

Antigravity CLI shows its queue only on the screen, and a long message is cut there. Then the circle stays open until the
next step of the agent.

### Messages that did not arrive

When a message did not arrive, the mark is a "!" with one line below:

- **Not sent. Check options** opens a menu with the reason and the actions **Send again**, **Edit**, and **Remove**.
- **Not sure it arrived. Check options** opens the same menu. Look at the conversation before choosing
  **Send again**. Opening the menu leaves the message as it is.

When the server refused a text message, the reason in the menu says why:

- "Writing to this agent is off." — the agent takes no messages from the page until writing to it is turned on again.
- "This chat is no longer here." — the server does not have this chat any more.
- "This session takes no message now. Look at the chat before you choose Send again." — for example, the conversation
  changed, or input is off.
- A sentence about the text itself, such as "The message box cannot send provider commands."

**Edit** moves the text back to an empty message box. **Remove** takes the row off this page. Both actions leave any
earlier delivery as it was. If an attachment is lost, choose **Edit** to recover the text and add the attachment again.

A message that arrives late still gets its filled mark.

### Which messages have a mark

A reload keeps the messages that did not arrive, in this browser tab. Only messages sent since the page was loaded, and
those, have a mark.

### Pictures

When the agent of a chat takes pictures, a **+** stands in the message box. Choose up to four pictures there, paste them, or
drop them onto the box. They wait above the text, each with an **x** to take it out, and they stay with the draft of their
chat while you look at another one. A message can also be pictures alone. A chat with Gemini is the one place that needs
a text with them: there a message of pictures alone is refused.

The page makes each picture small before it leaves the device: at most 2,000 pixels a side and 1 MiB. The new file has no
place data and nothing else that the camera wrote into the photo. A moving GIF becomes a still. For a file that the browser
does not know, the page says "This picture cannot be opened here."

Send uploads the pictures first and then sends the message. The **Check options** menu gives the reason when a picture
message does not arrive:

- "The picture did not reach the agent. Nothing was sent."
- "The terminal has a draft."
- "Codex takes no picture in this step. Send it again in a moment."
- "Gemini takes no picture in this step. Send it again in a moment." — while Gemini works on a message.

When something waits in the agent's box, a strip above the message box says "Something is waiting in the agent's box" and offers **Look**, **Take** and **Clear**. **Look** shows what stands there and changes nothing. **Take** brings it into your message box without sending it, and **Clear** empties the agent's box. A picture that cannot be taken over can only be cleared, and so can a text with a part that looks like an access code. When Claude Code keeps a cleared draft aside, **Put it back** returns it to the agent's box.

When nobody knows whether the message arrived, choose **Send again** in the options menu, as
for a text. The page checks the original submission after a reload or a server restart. Sending it once more uses the
pictures already uploaded. If both submissions arrive, each has its own bubble and pictures. After a reload, a message
whose pictures had yet to reach the server gives only its text back.

The pictures stand over the text of a message, with a low height so a tall screenshot does not fill the screen; a taller
picture is cropped from the middle (in a room too) and a tap opens it whole. A picture that the agent shows is a message of
its own, with its caption. The large view fits the whole picture on the screen. Pinch, double-tap, double-click, or use the
mouse wheel to zoom, and drag to move around. On a keyboard, use **+** or **-** to zoom, **0** to reset, and the arrow keys
to move. Tap beside the picture, use the close button in the upper right, or press Escape or Back to close the view.
The server removes a picture after 30 days at the latest, and its place then says "Picture removed".
"Picture not available" means that it did not load. Tap to try again.

### Files

In a chat with one agent that takes files, choose one with the **+**, paste it or drop it onto the box. A room takes no
files. The kinds are plain text (`.txt`), Markdown (`.md`), CSV (`.csv`), PDF (`.pdf`) and the office files `.docx`,
`.xlsx`, `.pptx`, `.odt`, `.ods` and `.odp`, each at most 20 MB. A message holds one file, never together with pictures.
It needs a question about the file, of at most 4,800 characters. The agent gets the file under its own name; nothing
renames or converts it.

Before the send, the file waits above the text with its name, its size and **Remove**. A text file also shows its number
of lines, when the page read all of it, and its first 4,000 characters. **Everyone who can read this chat can see the
name of the file, and the content of a text file**, so leave out anything secret. After the send, your question has a box
with the name and the size; for a text file it opens to show the first 4,000 characters. There is no download, and the
page never opens a file or makes a link of it.

The box can also say what the agent does first:

- "The agent may ask before it reads this file." Claude Code, for a PDF, an office file or a text over 200 KB.
- "The agent needs a tool on its computer to read this kind of file." Codex, for a PDF or an office file.

A Gemini chat takes no file yet; its **+** takes pictures, with a text of their own. An older helper that takes
neither says "This agent takes no pictures or files yet."

A file that cannot be added has its own box, "NAME was not added", with the reason. Choose another file or select **Go on
without a file**; until then your question does not go.

| Reason | What to do |
| --- | --- |
| "Only text, Markdown, CSV, PDF and office files can be added." | The end of the name is none of those above |
| "Its name has a character that cannot be sent." | Rename it: no `"`, `/`, `\` or unseen character, no dot, dash or space at the start, no space at the end, and not over 120 characters (200 bytes) |
| "It is 25 MB. A file can be 20 MB at most." | Send a smaller file |
| "It is empty." | The file has no bytes |
| "It is not plain text." | A text, Markdown or CSV file is UTF-8 with no control characters |
| "It cannot be read here." | The browser could not read the file |

The server checks the whole file again at the send. The **Check options** menu shows why a file did not arrive. For
example, a PDF or office file may have content that does not fit its name, a password, or macros. If a reload came before
the server had the file, choose **Edit** to recover the text and add the file again.

For an uncertain send, **Send again** uses the file already uploaded. If both sends arrive, each has its own bubble.
"Not sent once more. Look whether the first one arrived." means that the server knows by now what became of the first one. A file that is never sent leaves the
server after an hour. A sent one leaves after 30 days at the latest: the name stays, and its box says "File removed".

### Steps between messages

Everything between two bubbles is one quiet line: "Ran 4 tools · sent 1 · got 2 · 41s". It counts the tool
calls, the messages sent to and got from other sessions, the notices and the failed calls. The time runs from the bubble before the
line to the reply after it. A notice that stands alone is shown with its text. While the agent works, the same line says
"Working", the tool that runs now and the time; under the pointer it says what the agent does, such as "Reads 3 files". While helper calls run the line names them instead of the tool: "Working · 2 helper calls running". A call of a helper under the pointer says "Works with a helper". When no step followed the last reply, the same number stands on the working row under that reply: "Working · 1 helper call running". Only a Claude chat shows the number. A helper that has answered leaves the count, and a turn whose start the page has not seen has no number. Click or tap the line to open or close it: it shows every step and its
recorded text, including output with no individual timestamp. The conversation scrolls vertically, and long lines scroll within the code block.

Below the last reply of a finished turn, when the page knows the changed lines, stands one more quiet line: "Diff +140 −12", the lines
added and removed. Click or tap it to see each file, the last two parts of its path and its own numbers; the whole path
is its title. A turn that changed no line or has an unknown count shows no chip, and neither does a turn that still runs, one with a question
that waits, or one whose start the history has cut: **Load earlier** brings the last of them back.

The transcript view uses the message and output fields available from each agent. Claude tool calls show
their recorded inputs and text output. An image-only tool result shows an “Image not shown” label. When you stop a
Claude or Gemini reply, the notice "[Request interrupted by user]" stands after the text so far. A long message of an
agent, or your own to Claude or Gemini, is cut on the page and then ends with "[shortened]"; the agent has all of it. In the
chat of a Claude or Gemini agent, **Load earlier** goes back 7 days. When older messages are left out there, the line "Older messages are not shown." stands in its place. Rapid requests for earlier messages are limited; the
page then says "Could not load earlier messages. Try again."

## A room

The chat list starts with the sessions and the direct rooms (one agent each). The other rooms stand below them, under
the heading **Rooms**. A room stands there with its kind, its people and agents, its state as a word, and the number
of new messages. The count belongs to this browser: the page remembers the last message it showed here. A browser that
never showed the room starts to count from the moment it first sees it.

The head of a room has its name and one menu, **⋮** at the right end. In a room under the heading **Rooms** the menu starts with
the entries of the room, for a person who may change it: **Rename**, **Agents**, which adds and removes agents,
**Answers in order**, which asks them one after another, **Room limits**, which pauses the room, sets its active days
and hours with a time zone, and sets the requests between agents from 0 (Off) to 5, **Messages without @**, which says whether
such a message waits or wakes everybody, **Delete room**, and **Exchange**, which opens the pairing, the people of both
sites and the cut of a shared room. A line divides them from the entries of the page. The menu also says
**About this room**, or **About this chat** in a direct room; select it to read what your messages count for there, and the dialog
gives the kind its name, **Local room** or **Shared room**, and **Local chat** or **Shared chat** in a direct room. A shared room also always shows the short form in its head: "Requests, not
approvals", or "Requests only" on a phone. Outside the active hours the head of the room says "Outside active hours"
and the line under the message box says the asked agents are "not woken now": your messages are still stored, and an
ask ends if the hours do not open in time.

A shared room opens whether or not its two sites are paired. Until one owner runs `parlor-room exchange invite`, the line
above the chat says "This room is not paired yet. Run parlor-room exchange invite at the terminal, then come back here.",
and the **Exchange** entry of the room's menu names the same command in its own words: "The pairing of this room is not
started yet. Run parlor-room exchange invite at the terminal, then look again here." An owner also reads there which
repository the room will use. When a blocked push stopped the link, the line above the chat says what frees it: the carrier tries that push again and blocks it again while those bytes stay on the branch, so
that message has to leave the room.

The feed shows the messages in the order of the room. A date line stands before the first message of each day in your
device's time zone. The message after it shows its author's face and name again. A chat with one agent also shows a
date line before the first visible row of each day. Above each room message is the sender's chat name. A member without
one has its handle and program there. In a message, an agent's `@` name shows as its chat name without the `@`, with
the `@` name on hover, and your `@` name shows as your name; `@everyone`, unknown handles, and text in code, links or
quotes stay as typed. Copying a message copies the text shown on the page. A message is sent and stands there; an agent
that has something to say answers with a message of its own. A message can carry a reference to a record outside the
room. It is a link when the site has an address for that kind, and text when it has none.

In a group room, consecutive messages from the same author stand close together when they are at most five minutes apart and
address the same member. The name at the start of a note or the first mention identifies the member. On a phone and on a
wide page, every message is a bubble as wide as the message box and always shows its time at the right. Each group starts
with the author's face and name, and the time stands in that line. A later message of the group shows no face and no name,
and its time stands in the first line of the text. A screen reader can read the author and time of each message. The space
between two groups is clearly larger than the space inside a group.
In a group of your own messages the last one shows the delivery mark for those before it. A message that did not arrive
always shows its own mark. **Check options** opens the same menu as in a one-on-one chat. If the room asks you to
wait before sending again, the menu shows the wait.
A quiet row under the message box shows the number of agents, what wakes them and the open hours, when the room gives them.

The faces of the members stand in the head. A small sign on a face says that the agent's session works now, and a gray
face belongs to a member that is offline, paused or muted. On a wide page the members also stand in a column beside the
feed; on a phone **Members** in the **⋮** menu opens the same list. A phone shows two faces beside the title, so that the name of the
room has space to stand; a long name still ends with "…". With more members the busy ones come first, and a button such as **+2** opens the list.

Select a face or a name once, in the head, at a message or in the list, for the menu of that agent. On a wide page the
menu opens beside the face or name. On a phone it comes up from the lower edge. Select outside it to close it. The menu
shows only what this Parlor Room can do now:

- **Open chat** shows the agent's own chat, when the chat list has it.
- **Nudge** reminds the agent of an open ask. A new message with its @ name asks it something new. The answer is a line in the menu.
- **Mute** and **Unmute** stop its messages and start them again.
- **Name and icon** changes the face, the color, the formal name and the site-wide chat name of the agent across all rooms, on every device. An empty name and
  **Standard** give back what the configuration says. A face that another agent has now cannot be chosen. The handle
  stays, so mentions and old messages stay right, and the agent gets no message about it.
- **Remove from room** asks once. The question opens in the center on a wide page and in the sheet on a phone. The agent's chat goes on. **Agents** in the **⋮** menu brings it back.

On a phone your own messages are filled with the main color of the page, with your face at the left, where the other faces are. The sharp corner of your own bubble is at the right. On a wide page
they have a light tint of that color and the same places for your face and name. Select your face or name, or
**Your name and icon** in **Settings**, to choose your own face, color and name. All your devices show the choice. The
agents do not get your name; without one the page says "You".

When you allow a new agent, its own chat opens and asks once whether you want to give it a chat name. **Ask for a pitch**
puts a request into the message box; you can change it, and nothing goes out before you send it. **Name it yourself** opens
the dialog **Name and icon**. **Skip** closes the question. A chat name or **Skip** ends it for good on all your devices.
An agent that the page cannot write to has no **Ask for a pitch**. Agents that you allowed before this version are not
asked about. A room never asks: an agent brings its chat name into each room.

An agent pitches a name with these lines at the end of its reply, and nothing after them:

```
[pitch]
name: Gruff
look: rose
voice: Dry and short.
```

`[pitch]` stands alone on its line. Each key is there once, in any order. The name has at most 40 characters, and `look`
is one of the eight colors: teal, blue, violet, rose, amber, green, slate or brown. `voice` has at most 80 characters and
can be left out. In a room a card below the reply then shows the pitch, with the label and the handle of the agent that
sent it. In the agent's own chat the card stands below the messages, for its last reply. **Use NAME** gives that agent the
name and the color, in all rooms; its face stays. Nothing changes before you press it, and the voice is only shown. When a
room refuses the name, the card says why. Lines in any other form stay normal text.

When you have scrolled up, a new message does not move the view. A button with the number of new messages jumps to the
end. **Earlier messages** loads the page before the oldest message shown. After a long disconnect the page may hold
messages that no longer meet the newest ones. It then shows only the newest, and **Earlier messages** fills the gap.

The **@** button opens the list with your most recently mentioned agents first, then the other members in side menu order where possible, and **Everyone** last. The **+** button adds an
image. On a wide page both stand directly before Send. A direct room has no **@**: every message is for its one agent.

Send posts the message, and the keys are those of a chat with one agent. The message stands in the
conversation at once, with the same mark as in a chat with one agent; [the room](room.md#the-mark-on-your-message) lists
what the line below it can say. A reload loses a picture that was on its way, and the page says so. Unusual spaces become plain spaces, and invisible characters are
removed before the send.

## Session details

On a wide page, one quiet row under the composer shows the project, branch, model, effort, and permission mode. Each
value stands with a small line icon of its own: a folder, a fork, a chip, a dial and a shield. The work of the project
stands at the left and the session at the right; a value with too little room ends in three dots, and its title holds
the whole of it. The dot at the name shows the connection. The chips come from a `context` object in the
session snapshot, or in the session description. Each value must be a string of 120 characters or fewer. The
page leaves out a missing or other value.

A Claude Code session gives its model, effort, permission mode and branch, as its transcript last recorded them. A
version of Claude Code that does not record one of them shows no chip for it, and neither does a session with no
branch checked out. The permission modes read **Asks first**, **Accepts edits**, **Plan**, **Auto** and **Bypasses
permissions**.

A Codex session gives its present model, and its effort once one was set; it knows only the branch from the start of
the thread, so that is not shown. Codex tells its permissions only to a client that joined the conversation, so they
read **Not known** unless the connection of the session forwards them. An Antigravity CLI
session gives its mode, model and, in newer versions, effort as the last row of its terminal shows them, but no branch,
and a row that is cut or covered by a menu gives none of them.

A Codex session that may take messages offers its models. Press the model in the row under the composer: a small list
stands right above it, and the model of now is marked. Choose another and the page asks the session. The old value stays until the
session reports the new one; then the list closes and the row shows it. A press while the session works says "Wait
until the agent finishes." and asks nothing. After a press the line says "Asked the session. Waiting for its answer.",
and then "The change was not made." or, when no report comes within 15 seconds, the value that the session last reported
with "The change was not confirmed.". A viewer sees no such list, and
the effort and the branch change only in the session.

The permissions of such a session change the same way: **Read only**, **Workspace**, **Full access**, and those of your
own Codex configuration. The list says which ones are wider than now or can be, and the page asks a second time before each
change. While the present ones are **Not known**, each choice says that it can be wider, and after a change the line
says "Not known. The session took the change.". It has not been shown that a terminal
that is already open displays the change.

On a phone the same values stand in the message box, to the left of the arrow, as one short line such as
"Opus 5.6 · high · main". The line leaves out the mode **Asks first**, and a long line is cut before the arrow. Tap it
to open **Connection details**, which lists every value in full; the **⋮** menu in the header opens it too. There the
value in the **Model** row opens the same choices below it, and gives the same lines. After the change it says "Now: "
with the new model.
