// One message as a Preact component. A session and a room draw their messages with it (docs/architecture.md, section 5.4).
import { renderMarkdown } from "../lib/markdown.js";
import { PictureCanvas, fileFacts, isTextKind, showLarge } from "../lib/pictures.js";
import { html, render, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";
import { Bubble, Stamp } from "./bubble.js";
import { openNotSentMenu } from "./not-sent.js";
import { Receipt, isMarked, keepFocus, onPress } from "./receipt.js";
import { elapsedLabel, rowClock, rowDate } from "./transcript-view.js";
import { copyReply } from "./ui-actions.js";

// The time of an item, or null when it has none that can be shown.
export function rowTime(item) {
  if (!Number.isSafeInteger(item.timestamp) || item.timestamp <= 0) return null;
  const date = new Date(item.timestamp * 1000);
  if (!Number.isFinite(date.getTime())) return null;
  const title = (item.time_source === "turn_start" ? "Turn started " : "") + rowDate.format(date);
  return html`<time class="row-time" dateTime=${date.toISOString()} title=${title}>${rowClock.format(date)}</time>`;
}

export function addCodeBar(pre) {
  const copy = button => {
    const code = button.closest("pre")?.querySelector("code");
    if (code) copyReply(button, code.textContent, code);
  };
  const bar = document.createElement("div");
  bar.className = "code-bar";
  render(html`<button type="button" class="code-copy" aria-label="Copy code"
    title="Copy" onMouseDown=${keepFocus} onClick=${onPress(copy)}></button>`, bar);
  pre.prepend(bar);
}

// lib/markdown.js builds DOM nodes, so Preact owns only the box around them. They are replaced only when the text
// changes: another redraw of the row leaves a selection in the text alone.
export function Markdown({ text, literal = false, codeBars = false }) {
  const box = useRef(null);
  useLayoutEffect(() => {
    box.current.replaceChildren(...renderMarkdown(text, { literal }).childNodes);
    if (codeBars) for (const pre of box.current.querySelectorAll("pre")) addCodeBar(pre);
  }, [text, literal, codeBars]);
  return html`<div class="copy markdown" ref=${box}></div>`;
}

const NO_PICTURE = "Picture not available";
// Twice the widest place on the page, for a screen with small pixels.
const PLACE_SIDE = 832;

// One picture of a message. Its size is known before it is there, so its place does not change when it comes. `file` is there
// while only this page has the picture; a canvas draws it.
function PicturePlace({ picture, session, alt }) {
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  if (picture.removed === true) return html`<p class="picture-gone">Picture removed</p>`;
  const { file, width, height } = picture;
  const known = /^[0-9a-f]{32}$/.test(picture.id ?? "");
  const src = !file && known ? `/api/picture?${new URLSearchParams({ session, id: picture.id })}` : null;
  const missing = failed || (!file && !src);
  const press = button => {
    if (!missing) return showLarge({ opener: button, src, file, alt, width, height, title: "Picture", missing: NO_PICTURE });
    setFailed(false);
    setAttempt(attempt + 1);
  };
  // `loading` stands before `src`: the browser starts to load at the moment it gets the address.
  return html`
    <button type="button" class="picture-open" aria-haspopup=${missing ? null : "dialog"} title=${missing ? "Load again" : "Open the picture"}
      style=${{ "--picture-ratio": String(width / height || 1), "--picture-width": `${width || 1}px` }} onClick=${onPress(press)}>
      ${missing ? html`<span class="picture-missing">${NO_PICTURE}</span>`
        : file ? html`<${PictureCanvas} file=${file} side=${PLACE_SIDE} label=${alt} place />`
        : html`<img key=${attempt} loading="lazy" decoding="async" width=${width} height=${height} alt=${alt} src=${src}
          onError=${() => setFailed(true)} />`}
    </button>
  `;
}

function Pictures({ pictures, session, from }) {
  const many = pictures.length > 1;
  return html`<div class="pictures" data-count=${pictures.length} role="group" aria-label=${many ? "Pictures" : "Picture"}>
    ${pictures.map((picture, index) => html`<${PicturePlace} key=${picture.clientId ?? picture.id} picture=${picture} session=${session}
      alt=${`Picture${many ? ` ${index + 1}` : ""} from ${from}`} />`)}
  </div>`;
}

// The folds that the reader opened, by the ID of the file: the message of the transcript that takes the place of a sent one
// is another row, and it stays open.
const openFiles = new Set();

// The file of a message: its name and size, and for a text the start of its content behind a fold. Everything of it is
// text, and nothing of it is a link: no route gives a file back.
function FileBox({ file }) {
  const about = file.removed === true ? "File removed" : file.unknown === true ? "Not known here" : null;
  const head = html`<b class="file-name">${file.name}</b> <span class="file-facts">${about ?? fileFacts(file)}</span>`;
  if (about || !isTextKind(file.kind)) return html`<div class="file-box file-head">${head}</div>`;
  // Called at the press too: the browser says "toggle" in a later task, and the row can be built anew before that.
  const keep = open => {
    // Read at the press: an upload gives the file of a sent message its ID later.
    for (const key of [file.id, file.clientId]) {
      if (key) openFiles[open ? "add" : "delete"](key);
    }
  };
  return html`
    <details class="file-box" data-file=${file.id ?? file.clientId} open=${openFiles.has(file.id) || openFiles.has(file.clientId)}
      onToggle=${({ currentTarget }) => keep(currentTarget.open)}>
      <summary class="file-head" onClick=${({ currentTarget }) => keep(!currentTarget.parentElement.open)}>${head}</summary>
      <pre tabindex="0" aria-label="Content of the file">${file.preview}</pre>
      ${file.cut ? html`<p>The rest is not shown. The agent has the whole file.</p>` : null}
    </details>
  `;
}

// The command that showed a picture, folded below its caption. As in a line of steps, its words are text and never markup.
function StepBox({ title, text }) {
  return html`<details class="file-box">
    <summary class="file-head">${title}</summary>
    <pre tabindex="0" aria-label="Text of the step">${text}</pre>
  </details>`;
}

// The browser skips the content of a settled row that is out of sight (messages.css). It does so only after the row was laid
// out once and its height is known: with a guess the list would change its height, and the text would move below the reader.
// `data-measured` says that the height is there.
let rowWatcher = null;
const rowWidths = new WeakMap(); // row -> the width that its height belongs to

function measureRows(entries) {
  const stale = [];
  for (const { target: row, contentRect: { width, height } } of entries) {
    if (!row.isConnected) rowWatcher.unobserve(row);
    // A list that is not shown has no height.
    if (!row.isConnected || !height) continue;
    if (row.dataset.measured && rowWidths.get(row) !== width) {
      stale.push(row);
      continue;
    }
    rowWidths.set(row, width);
    row.style.setProperty("--row-height", `${height}px`);
    row.dataset.measured = "true";
  }
  // At another width the lines break elsewhere, so these rows are laid out again. In the next frame, because an observer must
  // not change the sizes that it reports.
  if (stale.length) requestAnimationFrame(() => {
    for (const row of stale) {
      delete row.dataset.measured;
      rowWatcher.unobserve(row);
      rowWatcher.observe(row);
    }
  });
}

// --- The inline editor and the Edit and Remove of a message that waits in the queue ---
// Adapted from `renderQueued`, `startEdit`, `cancelEdit`, `saveEdit` and `removeQueued`.
// Source: https://github.com/fatherdoctor/ha_codex, codex-cli-worker/web/assets/chat-thread.js
// Revision: c2d381147c03
// License: MIT, its full text is in NOTICE.
// Copyright (c) 2026 Yoav Mor
// Copyright (c) 2026 The Backshop
// Changed: a Preact component. The text of the editor lives with the message in the outbox (ui-outbox.js), the requests are
// in composer/ui-composer.js, and Enter saves on a phone too.

// `editor` is { text } while the editor is open, and `busy` is "edit" or "remove" while the request runs. A locked button
// keeps the focus, so it is not `disabled`.
function WaitingChange({ item: { change, editor, busy } }) {
  const [blank, setBlank] = useState(Boolean(editor) && !editor.text.trim());
  const locked = busy ? "true" : undefined;
  const save = () => {
    if (!busy && editor.text.trim()) change("edit", editor.text);
  };
  const press = action => onPress(() => {
    if (!busy) change(action);
  });
  if (!editor) {
    return html`<div class="waiting-change" role="group" aria-label="Waiting message">
      <button type="button" class="secondary" data-action="open" aria-disabled=${locked} onMouseDown=${keepFocus}
        onClick=${press("open")}>Edit</button>
      <button type="button" class="secondary" data-action="remove" aria-disabled=${locked} onMouseDown=${keepFocus}
        onClick=${press("remove")}>${busy === "remove" ? "Removing…" : "Remove"}</button>
    </div>`;
  }
  const edit = ({ currentTarget }) => {
    editor.text = currentTarget.value;
    setBlank(!editor.text.trim());
  };
  // A key in the middle of an input method's word is left alone.
  const key = event => {
    if (event.isComposing || event.keyCode === 229) return;
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      if (!busy) change("cancel");
    } else if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      save();
    }
  };
  return html`<div class="waiting-change" role="group" aria-label="Edit the waiting message" aria-busy=${locked}>
    <textarea data-action="text" aria-label="Text of the waiting message" enterkeyhint="done" readOnly=${Boolean(busy)}
      rows=${Math.min(8, Math.max(2, editor.text.split("\n").length))} value=${editor.text} onInput=${edit} onKeyDown=${key} />
    <button type="button" class="secondary" data-action="cancel" aria-disabled=${locked} onMouseDown=${keepFocus}
      onClick=${press("cancel")}>Cancel</button>
    <button type="button" class="primary" data-action="save" aria-disabled=${busy || blank ? "true" : undefined}
      onMouseDown=${keepFocus} onClick=${onPress(save)}>${busy ? "Saving…" : "Save"}</button>
  </div>`;
}

// `item` has the keys of an Event of snapshot.py: `id`, `kind`, `role`, `text`, `timestamp`, `file` and `pictures`, and then the
// `session` of its pictures. The text of a `picture` is its caption, and never markup. One that a command of Codex showed
// has the title of that step in `summary` and its words in `step`. A message that the user
// sent in this page can have `delivery` and a status `line` (ui-outbox.js). Failed sends can also have options, and one that
// waits in the queue has `change` while it can be edited or removed there.
export function MessageRow({ item }) {
  const text = typeof item.text === "string" ? item.text : "";
  const role = item.role === "user" ? "user" : "assistant";
  const delivery = role === "user" ? item.delivery ?? (item.sent === true ? "sent" : null) : null;
  const sent = delivery === "sent";
  const marked = isMarked(delivery);
  const time = rowTime(item);
  const duration = role === "assistant" && Number.isFinite(item.duration_seconds)
    && item.duration_seconds >= 0 && item.duration_seconds <= Number.MAX_SAFE_INTEGER
    ? elapsedLabel(Math.floor(item.duration_seconds)) : null;
  const title = delivery === "unsure" ? item.doubt ?? "Not sure it arrived" : "Not sent";
  function openOptions(opener) {
    const reason = delivery === "unsure" ? "Look before you send it again." : item.line;
    const entries = [
      ...(item.canResend === false ? [] : [{ words: "Send again", act: () => item.again("send") }]),
      { words: "Edit", act: () => item.again("edit"),
        then: () => document.getElementById("message")?.focus({ preventScroll: true }) },
      { words: "Remove", act: () => item.again("remove") },
    ];
    openNotSentMenu(opener, reason, entries, title);
  }
  const options = item.line && item.again ? openOptions : undefined;
  const line = options ? `${title}.` : item.line;
  const receipt = marked && html`<${Receipt} delivery=${delivery} line=${line} again=${options}
    more=${options ? "Check options" : undefined} />`;
  const after = item.change ? [receipt, html`<${WaitingChange} item=${item} />`] : receipt;
  const bubble = useRef(null);
  useLayoutEffect(() => {
    if (!globalThis.ResizeObserver) return;
    rowWatcher ??= new ResizeObserver(measureRows);
    // The ref of a component is the component, and its `base` is the node of the row.
    rowWatcher.observe(bubble.current.base);
  }, []);
  return html`
    <${Bubble} ref=${bubble} id=${item.id != null ? String(item.id) : undefined} 
      role=${role === "user" ? "operator" : "agent"} name=${`${role}${sent ? " sent" : ""}`} after=${after}
      foot=${(time || duration) && html`<${Stamp} time=${time} duration=${duration} />`}
      data-sent=${sent ? "true" : undefined} data-raw-text=${text} data-waiting=${item.change ? "true" : undefined}
      data-editing=${item.editor ? "true" : undefined}>
      ${item.pictures?.length ? html`<${Pictures} pictures=${item.pictures} session=${item.session}
        from=${role === "user" ? "you" : "the agent"} />` : null}
      ${item.kind === "picture" ? html`<div class="copy">${text}</div>`
        : html`<${Markdown} text=${text} codeBars=${role === "assistant"} />`}
      ${item.kind === "picture" && item.step ? html`<${StepBox} title=${item.summary} text=${item.step} />` : null}
      ${item.file ? html`<${FileBox} file=${item.file} />` : null}
    </${Bubble}>
  `;
}
