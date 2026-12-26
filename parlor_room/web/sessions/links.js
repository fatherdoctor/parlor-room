// The quick links that a user adds in Settings. They stand in the side menu after the links of the configuration. The
// server keeps and checks them (settings_api.py), so every device shows the same ones.
import { request } from "../core/api.js";
import { upcalls } from "../core/legacy-dom.js";
import { createSlice, getState, useStore } from "../core/store.js";
import { html, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";

const MAX_LINKS = 20; // As in settings_api.py.
const INVALID = "A link needs a name of up to 60 characters and a full address that starts with http:// or https://.";
const FAILED = "Could not save the links. Try again.";
const CHANGED = "The links changed on another device. Check the latest list before trying again.";
// `person` counts the sign-outs: each one brings an empty form.
const slice = createSlice("ui.quickLinks", { links: [], note: "", person: 0 });
const linkState = state => state["ui.quickLinks"];
const { renderSessions } = upcalls("renderSessions");
const usable = row => typeof row?.label === "string" && typeof row.url === "string" && /^https?:\/\//i.test(row.url);
const same = (a, b) => a.label === b.label && a.url === b.url;
const fields = ({ label, url }) => ({ label, url });

let confirmed = []; // What the server has, as far as this page knows.
let waiting = []; // The changes that it did not answer yet, oldest first. The first one is on its way.
let savedAt = -Infinity; // The last save or list in use. An answer that was asked for before it is old.
let nextId = 0; // A row has an id of this page, so that it stays the same row when its name changes.

export function ownLinks() {
  return linkState(getState()).links.filter(usable);
}

function show(links, note = linkState(getState()).note) {
  const before = linkState(getState());
  const changed = links.length !== before.links.length
    || links.some((row, index) => row.id !== before.links[index].id || !same(row, before.links[index]));
  if (changed || note !== before.note) slice.update(() => ({ ...before, links: changed ? links : before.links, note }));
  if (changed) renderSessions();
}

// The site block of an answer of /api/sessions that was asked for at `askedAt`.
export function applySiteLinks(site, askedAt = performance.now()) {
  if (waiting.length || askedAt < savedAt) return;
  savedAt = askedAt;
  const unused = [...confirmed];
  const rows = Array.isArray(site?.quickLinks) ? site.quickLinks.filter(usable) : [];
  confirmed = rows.map(({ label, url }) => {
    const index = unused.findIndex(row => same(row, { label, url }));
    return index < 0 ? { id: ++nextId, label, url } : unused.splice(index, 1)[0];
  });
  show(confirmed);
}

// Nobody is signed in any more. An answer that is still on its way finds its change gone.
export function clearLinks() {
  const dropped = waiting;
  waiting = [];
  confirmed = [];
  savedAt = performance.now();
  slice.update(state => ({ ...state, person: state.person + 1 }));
  show(confirmed, "");
  for (const act of dropped) act.done(FAILED);
}

function shown(note) {
  show(waiting.reduce((links, act) => act.checked ? links : act.apply(links), confirmed), note);
}

// `apply` gives the list with one change, or the same list when the row is gone. The page shows the change at once, but
// not one with typed text: `checked` waits for the server. The promise gives the words of a refusal, and "" when the
// change was saved.
function enqueue(apply, note, checked = false) {
  return new Promise(done => {
    const start = !waiting.length;
    waiting.push({ apply, done, checked });
    shown(note);
    if (start) void saveLinks();
  });
}

// One save at a time, each with the whole list. A refused change goes, and the ones after it still count.
async function saveLinks() {
  while (waiting.length) {
    const act = waiting[0];
    const next = act.apply(confirmed);
    let saved = confirmed;
    let failure;
    try {
      if (next !== confirmed) {
        const links = next.map(fields);
        const answer = await request("/api/settings/links", { base: confirmed.map(fields), links });
        if (!Array.isArray(answer?.links) || answer.links.length !== links.length
          || answer.links.some((row, index) => !row || !same(row, links[index]))) {
          throw new TypeError("Missing saved links");
        }
        saved = answer.links.map(({ label, url }, index) => ({ id: next[index].id, label, url }));
      }
    } catch (error) {
      failure = error?.status === 409 ? CHANGED : error?.status === 422 ? INVALID : FAILED;
    }
    // Sign-out can drop this act even while its answer is coming back.
    if (waiting[0] !== act) return;
    if (failure === CHANGED) {
      // The queued changes were made against the same old list.
      const refused = waiting;
      waiting = [];
      savedAt = performance.now();
      show(confirmed, CHANGED);
      for (const change of refused) change.done(CHANGED);
      try {
        const askedAt = performance.now();
        const answer = await request("/api/sessions");
        if (answer?.site) applySiteLinks(answer.site, askedAt);
      } catch {
        // The next sessions answer can still bring the latest list.
      }
      return;
    }
    // Nothing to change: another device took the row away meanwhile.
    if (next === confirmed) failure = FAILED;
    confirmed = saved;
    savedAt = performance.now();
    waiting.shift();
    // A form shows its refusal beside its fields.
    shown(act.checked ? undefined : failure);
    act.done(failure ?? "");
  }
}

function moveRow(links, id, step) {
  const index = links.findIndex(row => row.id === id);
  const target = index + step;
  if (index < 0 || target < 0 || target >= links.length) return links;
  const moved = [...links];
  [moved[index], moved[target]] = [moved[target], moved[index]];
  return moved;
}

// The form of one link: a new one, or `row` to change it.
function LinkForm({ row, onSave, onCancel, nameRef, full = false }) {
  const [label, setLabel] = useState(row?.label ?? "");
  const [url, setUrl] = useState(row?.url ?? "");
  const [busy, setBusy] = useState(false);
  const [refusal, setRefusal] = useState("");
  const submitting = useRef(false);
  const form = useRef();
  // Whether the user is still here when the answer comes. Some browsers give a pressed button no focus.
  const here = () => document.activeElement === document.body || form.current?.contains(document.activeElement);

  async function submit(event) {
    event.preventDefault();
    if (submitting.current) return;
    submitting.current = true;
    setBusy(true);
    setRefusal("");
    const refused = await onSave({ label: label.trim(), url: url.trim() }, here);
    submitting.current = false;
    setBusy(false);
    setRefusal(refused);
    if (!refused && !row) {
      setLabel("");
      setUrl("");
    }
  }

  // A change that is on its way cannot be taken back, and its refusal needs the form.
  function cancel() {
    if (!submitting.current) onCancel();
  }

  function escape(event) {
    if (row && event.key === "Escape" && !event.isComposing) {
      // Escape closes the form and leaves the dialog open.
      event.preventDefault();
      cancel();
    }
  }

  if (full && !label && !url) return null;

  return html`
    <form class="link-form" ref=${form} noValidate autocomplete="off" onSubmit=${submit} onKeyDown=${escape}>
      <label>Link name
        <input type="text" autocomplete="off" value=${label} ref=${nameRef} readOnly=${busy}
               onInput=${event => setLabel(event.target.value)} />
      </label>
      <label>Link address
        <input type="text" autocomplete="off" inputmode="url" autocapitalize="off" spellcheck="false"
               placeholder="https://example.com/" value=${url} readOnly=${busy}
               onInput=${event => setUrl(event.target.value)} />
      </label>
      <p class="refusal" role="alert">${refusal}</p>
      <div class="link-actions">
        <button type="submit" class="secondary" aria-disabled=${String(busy)}>${row ? "Save" : "Add link"}</button>
        ${row && html`<button type="button" class="secondary" aria-disabled=${String(busy)}
          onClick=${cancel}>Cancel</button>`}
      </div>
    </form>
  `;
}

export function LinksSetting() {
  const { links, note, person } = useStore(linkState);
  const [editing, setEditing] = useState(null);
  const listRef = useRef();
  const addName = useRef();
  const editName = useRef();
  const focus = useRef(); // Where the focus goes with the next draw, because the pressed button can go away.
  const editRow = links.find(row => row.id === editing?.id);
  // Keep the draft if another device changed or removed its row.
  const missing = editing && editing.person === person && !editRow;
  const rows = missing ? [...links, editing] : links;

  useLayoutEffect(() => {
    if (editing && editing.person !== person) setEditing(null);
    const target = focus.current;
    if (!target) return;
    focus.current = null;
    // A full list has no form for a new link.
    const node = target === "add" ? addName.current ?? listRef.current?.querySelector('[data-action="change"]') : target === "edit" ? editName.current
      : target.node ?? listRef.current?.querySelector(`[data-link="${target.id}"] [data-action="${target.action}"]`);
    if (node && document.activeElement !== node) node.focus({ preventScroll: true });
  });

  function finishEdit(edit, here = () => true) {
    const focusBack = here();
    setEditing(current => {
      if (current !== edit) return current;
      // The row can be gone: another device removed it.
      const stays = linkState(getState()).links.some(row => row.id === edit.id);
      if (focusBack) focus.current = stays ? { id: edit.id, action: "change" } : "add";
      return null;
    });
  }

  function move(row, step, event) {
    const current = linkState(getState()).links;
    const moved = moveRow(current, row.id, step);
    if (moved === current) return;
    focus.current = { node: event.currentTarget };
    const place = moved.findIndex(link => link.id === row.id) + 1;
    void enqueue(items => moveRow(items, row.id, step), `${row.label}, ${place} of ${moved.length}`);
  }

  function remove(row) {
    const current = linkState(getState()).links;
    const index = current.findIndex(link => link.id === row.id);
    if (index < 0) return;
    const neighbor = current[index + 1] ?? current[index - 1];
    if (!neighbor) focus.current = "add";
    else focus.current = neighbor === editRow ? "edit" : { id: neighbor.id, action: "remove" };
    void enqueue(items => items.some(link => link.id === row.id) ? items.filter(link => link.id !== row.id) : items,
      `${row.label} removed`);
  }

  async function add(values, here) {
    const row = { ...values, id: ++nextId };
    const refusal = await enqueue(items => items.length < MAX_LINKS ? [...items, row] : items, "", true);
    if (!refusal) {
      const now = linkState(getState()).links;
      // The form goes away with the last free place.
      if (here()) focus.current = now.length < MAX_LINKS ? "add" : { id: row.id, action: "change" };
      show(now, `${row.label} added`);
    }
    return refusal;
  }

  async function change(edit, values, here) {
    if (!editRow) return CHANGED;
    const refusal = await enqueue(items => items.some(row => row.id === edit.id)
      ? items.map(row => row.id === edit.id ? { ...row, ...values } : row) : items, "", true);
    if (!refusal) finishEdit(edit, here);
    return refusal;
  }

  return html`
    <h3>Quick links</h3>
    <p class="dialog-note">In the side menu, below the chats, for everyone who signs in here.</p>
    <ol class="link-rows" ref=${listRef}>
      ${rows.map((row, index) => html`
        <li key=${row.id} data-link=${row.id}>
          ${row === editRow || row === editing ? html`
            ${missing && html`<p class="dialog-note">This link changed or was removed. Copy your text before cancelling.</p>`}
            <${LinkForm} row=${editing} nameRef=${editName}
                         onSave=${(values, here) => change(editing, values, here)}
                         onCancel=${() => finishEdit(editing)} />
          ` : html`
            <strong>${row.label}</strong>
            <span class="link-address">${row.url}</span>
            <div class="link-actions">
              <button type="button" class="secondary" aria-label=${`Move ${row.label} up`}
                      aria-disabled=${String(index === 0)} onClick=${event => move(row, -1, event)}>Up</button>
              <button type="button" class="secondary" aria-label=${`Move ${row.label} down`}
                      aria-disabled=${String(index === links.length - 1)}
                      onClick=${event => move(row, 1, event)}>Down</button>
              <button type="button" class="secondary" data-action="change" aria-label=${`Change ${row.label}`}
                      onClick=${() => { focus.current = "edit"; setEditing({ ...row, person }); }}>Change</button>
              <button type="button" class="secondary" data-action="remove" aria-label=${`Remove ${row.label}`}
                      onClick=${() => remove(row)}>Remove</button>
            </div>
          `}
        </li>
      `)}
    </ol>
    <${LinkForm} key=${person} onSave=${add} nameRef=${addName} full=${links.length >= MAX_LINKS} />
    ${links.length >= MAX_LINKS && html`<p class="dialog-note">${MAX_LINKS} links are the most.</p>`}
    <p class="dialog-note" role="status">${note}</p>
  `;
}
