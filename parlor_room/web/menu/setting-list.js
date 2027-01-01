// The choices of the model or the permission mode on a wide page: a small list right above the label that was pressed,
// and a window in the middle for the question before a change of the permissions. A phone has both in Connection details
// (live-settings.js). Both are modal dialogs, so the browser keeps the focus in them and closes them on Escape.
import { element } from "../core/legacy-dom.js";
import { useStore } from "../core/store.js";
import { PHONE } from "../shell/phone.js";
import { html, useLayoutEffect, useRef } from "../vendor/preact-htm.js";
import {
  LABELS, cancelQuestion, choose, closeSettingList, currentChoice, settingNote, settingsState, widerWords, WIDER,
} from "./live-settings.js";
import { focusChip } from "./session-details.js";

const GAP = 4;
const EDGE = 8;

// What the row of one choice says: what the permission means, and what a change to it may mean. Each of the two stands
// as its own sentence, so a description that ends without a period does not run into the next one.
export function choiceWords(choice, reported) {
  return [choice.about, widerWords(choice, reported)].filter(Boolean)
    .map(text => (/[.!?]$/.test(text) ? text : `${text}.`))
    .join(" ");
}

// The lower edge stays at the label, so a list that grows or gets a line of text goes up.
function place(node, field) {
  const label = element("composer-context").querySelector(`[data-key="${field}"]`)?.getBoundingClientRect();
  if (!label?.width) return;
  const { clientWidth, clientHeight } = document.documentElement;
  node.style.left = `${Math.max(EDGE, Math.min(label.left, clientWidth - node.offsetWidth - EDGE))}px`;
  node.style.bottom = `${clientHeight - label.top + GAP}px`;
  node.style.maxHeight = `${label.top - GAP - EDGE}px`;
}

function Question({ ui, field, note, disabled }) {
  const dialog = useRef(null);
  const { choice, offer } = ui.question;
  useLayoutEffect(() => {
    const node = dialog.current;
    node.showModal();
    node.querySelector("button").focus();
    return () => node.close();
  }, []);
  const wider = widerWords(choice, ui.fields[field]);
  const [title, words, change] = choice.full_access && !choice.warning
    ? ["Give full access?", `With “${choice.label}” the agent can do everything without asking you.`, "Give full access"]
    : [wider === WIDER ? "Give wider permissions?" : "Change the permissions?",
      `The session then has “${choice.label}”. ${choice.warning ?? ""} ${wider}`.trim(), `Change to ${choice.label}`];
  return html`
    <dialog class="setting-question" ref=${dialog} aria-labelledby="setting-question-title"
            aria-describedby="setting-question-words" onClose=${() => cancelQuestion(ui.question)}>
      <h2 id="setting-question-title">${title}</h2>
      <p id="setting-question-words">${words}</p>
      <p role="status" id="setting-question-note">${disabled ? note : ""}</p>
      <div class="actions">
        <button type="button" class="secondary" onClick=${() => cancelQuestion(ui.question)}>Cancel</button>
        <button type="button" class="primary" aria-disabled=${String(disabled)}
                aria-describedby=${disabled ? "setting-question-note" : undefined}
                onClick=${event => choose(ui.session, field, offer, choice, true, event)}>${change}</button>
      </div>
    </dialog>`;
}

function List({ ui, field }) {
  const dialog = useRef(null);
  const asked = useRef(null);
  const reported = ui.fields[field];
  const { offer } = reported;
  const now = offer && currentChoice(reported);
  const { note, disabled } = settingNote(ui, field);
  const about = choice => choiceWords(choice, reported);
  const rows = () => [...dialog.current.querySelectorAll("[role=menuitemradio]")];

  useLayoutEffect(() => {
    const node = dialog.current;
    const phone = matchMedia(PHONE);
    const follow = () => {
      // The phone layout hides the label that anchors this list.
      if (phone.matches) closeSettingList(field);
      else place(node, field);
    };
    node.showModal();
    // The browser gives the focus to the first row.
    node.querySelector('[aria-checked="true"]')?.focus();
    // A keyboard that closes can change only the visual viewport, and the label moves with it.
    const viewport = window.visualViewport;
    phone.addEventListener("change", follow);
    window.addEventListener("resize", follow);
    viewport?.addEventListener("resize", follow);
    viewport?.addEventListener("scroll", follow);
    return () => {
      phone.removeEventListener("change", follow);
      window.removeEventListener("resize", follow);
      viewport?.removeEventListener("resize", follow);
      viewport?.removeEventListener("scroll", follow);
      // While one of them is open, nothing else takes the focus.
      for (const open of document.querySelectorAll(".setting-question[open]")) open.close();
      node.close();
      // A new value builds the labels again, so the browser cannot always give the focus back.
      focusChip(element("composer-context"), field);
    };
  }, []);
  useLayoutEffect(() => { place(dialog.current, field); });
  // After the question, and when the row with the focus is gone.
  useLayoutEffect(() => {
    if (ui.question) asked.current = ui.question.choice.id;
    else if (!rows().includes(document.activeElement)) {
      const at = id => offer?.choices.findIndex(choice => choice.id === id) ?? -1;
      (rows()[at(asked.current)] ?? rows()[at(now?.id)] ?? rows()[0] ?? dialog.current).focus();
    }
  });

  function press(event) {
    const items = rows();
    const from = items.indexOf(document.activeElement);
    const to = { ArrowDown: from + 1, ArrowUp: from < 0 ? -1 : from - 1, Home: 0, End: -1 }[event.key];
    if (to === undefined || !items.length) return;
    event.preventDefault();
    items.at(to % items.length).focus();
  }

  // A press beside the list lands on the dialog itself. Its own padding does that too, and closes nothing.
  function beside(event) {
    if (event.target !== dialog.current) return;
    const { left, right, top, bottom } = dialog.current.getBoundingClientRect();
    const inside = event.clientX >= left && event.clientX <= right && event.clientY >= top && event.clientY <= bottom;
    if (!inside) closeSettingList(field);
  }

  return html`
    <dialog class="setting-list" data-field=${field} tabindex="-1" ref=${dialog} aria-label=${LABELS[field]}
            onClose=${() => closeSettingList(field)} onKeyDown=${press} onClick=${beside}>
      ${offer && html`
        <div role="menu" aria-label=${LABELS[field]}>
          ${offer.choices.map(choice => html`
            <button key=${choice.id} type="button" role="menuitemradio" aria-checked=${String(choice === now)}
                    aria-disabled=${String(disabled)} aria-describedby=${disabled ? "setting-list-note" : undefined}
                    onClick=${event => choice === now ? closeSettingList(field)
                      : choose(ui.session, field, offer.id, choice, false, event)}>
              <span>${choice.label}</span> ${about(choice) && html`<small>${about(choice)}</small>`}
            </button>`)}
        </div>`}
      <p role="status" id="setting-list-note">${note}</p>
    </dialog>
    ${ui.question && html`<${Question} ui=${ui} field=${field} note=${note} disabled=${disabled} />`}`;
}

export function SettingList() {
  const ui = useStore(settingsState);
  return ui.above && ui.open ? html`<${List} key=${ui.open} ui=${ui} field=${ui.open} />` : null;
}
