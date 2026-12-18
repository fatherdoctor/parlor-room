# Using the page

What the browser page does once a session is listed.

## Queue while a terminal session is busy

Claude and Gemini sessions take browser input only at an idle prompt. While such a session works, Send puts the message in Parlor's queue for that session. The queue shows each message as queued, with Edit and Remove. A page reload shows the queue again. The queue lives in the room's memory, so a restart of Parlor Room empties it.

When the send gate reports the idle prompt again, the room delivers the oldest message once through the same gate and receipt as a normal send. It never delivers during a turn, and never twice. A new message waits behind the queued ones. If the gate refuses a message, or the conversation changed, the message stays at the head as "Not delivered" and later messages wait. Edit it to try again, or remove it. The room keeps delivering while no page is open. Codex keeps its native queue.

## Text size

Open the **⋮** menu in the header and select **Text size**. Parlor Room saves the choice in this browser. Select a size separately in each browser you use. A browser with no saved choice uses the site's `text_size` default. A choice saved before the upgrade is kept.

## Theme

Open the **⋮** menu in the header and select **Theme**. Choose **System**, **Light** or **Dark**. Parlor Room saves the choice in this browser only. System follows the device setting and changes with it. Light and Dark stay as chosen when the device setting changes. A browser with no saved choice uses the site's `theme` default.

The page draws every color from the tokens at the top of `app.css`. `tests/test_theme_contrast.py` checks each text and control pair in both schemes: 4.5:1 for text, 3:1 for status dots, focus outlines and the send button. `tests/test_theme_browser.js` needs Playwright and Chromium. It checks reloads, two devices and a device change. Set `PARLOR_THEME_SHOTS` to a folder to save phone and desktop screenshots of both schemes.

## Messages

Messages from all providers show Markdown headings, lists, emphasis, code, links, and tables.
Model HTML stays plain text. Links accept HTTP and HTTPS only.
Copy preserves the original message text.

Tool steps are hidden by default; [Configuration](configuration.md) says how to show them.

## Session details

On a desktop, read-only chips under the composer show the project, connection, branch, model, effort, and
permission mode. The page shows the connection itself. The other chips come from a `context` object in the
session snapshot, or in the session description. Each value must be a string of 120 characters or fewer. The
page leaves out a missing or other value. No adapter sends `context` yet. Phones hide the chips. The Connection
details dialog lists the same values.
