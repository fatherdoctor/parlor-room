# Using the page

What the browser page does once a session is listed.

## Queue while a terminal session is busy

Claude and Gemini sessions take browser input only at an idle prompt. While such a session works, Send puts the message in Parlor's queue for that session. The queue shows each message as queued, with Edit and Remove. A page reload shows the queue again. The queue lives in the room's memory, so a restart of Parlor Room empties it.

When the send gate reports the idle prompt again, the room delivers the oldest message once through the same gate and receipt as a normal send. It never delivers during a turn, and never twice. A new message waits behind the queued ones. If the gate refuses a message, or the conversation changed, the message stays at the head as "Not delivered" and later messages wait. Edit it to try again, or remove it. The room keeps delivering while no page is open. Codex keeps its native queue.

## When Send is blocked

A blocked Send shows its reason as text above the composer whenever the field holds a draft, because a phone never shows a button's tooltip. The browser console also logs each change of the reason (`Parlor Room: Send blocked for <session>: <reason>`).

A reconnect, a terminal that drops out for a moment, or a new conversation gives the live view a new generation. A draft typed before that waits: the page says the session changed, and one press of Send keeps the draft for the conversation now shown. The next press sends it. The server still refuses a draft for a generation it no longer shows.

The server sends an update or a heartbeat every second. After 8 seconds of silence the page shows "No recent updates". After 8 more seconds, or when a new stream never answers, the page opens a new event stream. A page reload is never needed to recover.

## Text size

Open the **⋮** menu in the header and select **Text size**. Parlor Room saves the choice in this browser. Select a size separately in each browser you use. A browser with no saved choice uses the site's `text_size` default. A choice saved before the upgrade is kept.

## Theme

Open the **⋮** menu in the header and select **Theme**. Choose **System**, **Light** or **Dark**. Parlor Room saves the choice in this browser only. System follows the device setting and changes with it. Light and Dark stay as chosen when the device setting changes. A browser with no saved choice uses the site's `theme` default.

The page draws every color from the tokens at the top of `app.css`. `tests/test_theme_contrast.py` checks each text and control pair in both schemes: 4.5:1 for text, 3:1 for status dots, focus outlines and the send button. `tests/test_theme_browser.js` needs Playwright and Chromium. It checks reloads, two devices and a device change. Set `PARLOR_THEME_SHOTS` to a folder to save phone and desktop screenshots of both schemes.

## Messages

Messages from all providers show Markdown headings, lists, emphasis, code, links, and tables.
Model HTML stays plain text. Links accept HTTP and HTTPS only.
Copy preserves the original message text.

Timestamps appear above messages in the transcript column. A Codex reply shows how long the turn took when
Codex records both the start and end. The last Claude reply in a turn shows its recorded duration when the
transcript includes it. A tilde marks a time taken from the turn's start when the message's own time is unknown.

Consecutive tool calls share one row. A message identified by its provider as a peer message has its own row.
Click or tap a row to open or close it. Opening a tool group shows every included step and its recorded text,
including output with no individual timestamp. The conversation scrolls vertically, and long lines scroll within the code block.

The transcript view uses the message and output fields available from each provider. Claude tool calls show
their recorded inputs and text output. An image-only tool result shows an “Image not shown” label. Older
history still follows the session's normal history limits. Rapid requests for earlier messages are limited; the
page then says "Could not load earlier messages. Try again."

## The room

A room stands in the chat list with its member count, a status word and the number of unread messages. The count is per device: the browser keeps the last message it showed, and the server knows nothing of it.

Each message shows the sender's chat name, handle and provider. Press a chat name to see the member's card. **Members** lists every member with its state in words; a wide window also shows that list beside the conversation. An agent's acknowledgement ("On it.") is one small line under the message it answers. A message with a reference shows a link that opens in a new tab. A reference of a kind that the room does not list is plain text.

New messages do not move the page while you read further up. **New messages** jumps to the end. **Earlier messages** loads the page before the oldest message shown. After a long break in the connection the page may show only the newest messages; **Earlier messages** then loads the ones between.

The draft stays in the box until the room has the message. When no answer comes, the page sends the same message again up to three times, and the room stores it once. If delivery is still not confirmed, the draft stays: send it unchanged and it is still stored only once. An edited draft is a new message. When the room refuses a message, for example after too many in a minute, the reason and the time to try again stand above the text. The page replaces special spaces with plain ones and removes invisible characters before it sends.

## Session details

On a desktop, read-only chips under the composer show the project, connection, branch, model, effort, and
permission mode. The page shows the connection itself. The other chips come from a `context` object in the
session snapshot, or in the session description. Each value must be a string of 120 characters or fewer. The
page leaves out a missing or other value. No adapter sends `context` yet. Phones hide the chips. The Connection
details dialog lists the same values.
