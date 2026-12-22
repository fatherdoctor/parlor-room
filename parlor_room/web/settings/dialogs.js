// The dialogs of the settings module: Text size, Theme, and Settings, which shows the `settings` slot.
import { element } from "../core/legacy-dom.js";
import { useSlot } from "../core/slots.js";
import { useStore } from "../core/store.js";
import { html, render } from "../vendor/preact-htm.js";
import { chooseDisplay, displaySettings } from "./ui-settings.js";

const TEXT_SIZES = [["small", "Small"], ["standard", "Standard"], ["large", "Large"], ["extra-large", "Extra large"]];
const THEMES = [["system", "System"], ["light", "Light"], ["dark", "Dark"]];

// One display setting. `name` is its device preference; the select has the id `id`, and the heading labels it.
function Chooser({ id, name, options }) {
  const value = useStore(state => displaySettings(state)[name].value);
  return html`
    <select id=${id} aria-labelledby=${`${id}-title`} autofocus value=${value}
            onChange=${event => chooseDisplay(name, event.target.value)}>
      ${options.map(([option, label]) => html`<option value=${option}>${label}</option>`)}
    </select>
  `;
}

function TextSize() {
  return html`
    <h2 id="text-size-title">Text size</h2>
    <${Chooser} id="text-size" name="textSize" options=${TEXT_SIZES} />
    <form method="dialog"><button type="submit" class="secondary">Done</button></form>
  `;
}

function Theme() {
  return html`
    <h2 id="theme-title">Theme</h2>
    <p id="theme-note" class="dialog-note">This device only. System follows the device setting.</p>
    <${Chooser} id="theme" name="theme" options=${THEMES} />
    <form method="dialog"><button type="submit" class="secondary">Done</button></form>
  `;
}

// One section for each entry of the slot, by order. An entry that draws nothing leaves its section empty, and
// settings.css hides that section.
function Settings() {
  const entries = useSlot("settings");
  return html`
    <h2 id="settings-title">Settings</h2>
    ${entries.map(Entry => html`<section class="settings-section"><${Entry} /></section>`)}
    <form method="dialog" class="settings-close">
      <button type="submit" class="secondary" autofocus>Done</button>
    </form>
  `;
}

// The entry of the More menu that opens Settings. settings.css hides it while no section draws anything.
export function SettingsMenuItem() {
  return html`
    <button type="button" id="open-settings" role="menuitem" aria-haspopup="dialog"
            aria-controls="settings-dialog">Settings</button>
  `;
}

// The listener is on the document because the menu module draws the buttons and may draw them again.
function openDialog(event) {
  const opener = event.target.closest("#open-text-size, #open-theme, #open-settings");
  if (opener) element(opener.getAttribute("aria-controls")).showModal();
}

// The two dialog elements are in index.html; what they hold is drawn here, in place of the markup they came with.
export function mountDisplayDialogs() {
  for (const [id, Content] of [["text-size-dialog", TextSize], ["theme-dialog", Theme]]) {
    const dialog = element(id);
    dialog.replaceChildren();
    render(html`<${Content} />`, dialog);
  }
  document.addEventListener("click", openDialog);
}

// Called once, after every module has filled its slots.
export function mountSettings() {
  const dialog = document.createElement("dialog");
  dialog.id = "settings-dialog";
  dialog.setAttribute("class", "settings-dialog");
  dialog.setAttribute("aria-labelledby", "settings-title");
  document.body.append(dialog);
  render(html`<${Settings} />`, dialog);
}
