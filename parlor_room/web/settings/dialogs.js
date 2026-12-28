// The dialogs of the settings module: Text size, Theme, and Settings, which shows the `settings` slot. Also the person and
// the gear in the foot of the side menu.
import { anchorDialog } from "../lib/anchored-dialog.js";
import { element } from "../core/legacy-dom.js";
import { me } from "../core/me.js";
import { useSlot } from "../core/slots.js";
import { useStore } from "../core/store.js";
import { html, render, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";
import { usePerson } from "./person.js";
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
    <div class="display-choices" role="radiogroup" aria-labelledby=${`${id}-title`}>
      ${options.map(([option, label]) => html`<button type="button" role="radio" aria-checked=${String(value === option)}
        tabindex=${value === option ? 0 : -1} onClick=${() => chooseDisplay(name, option)}
        onKeyDown=${event => {
          const keys = ["ArrowDown", "ArrowRight", "ArrowUp", "ArrowLeft", "Home", "End"];
          if (!keys.includes(event.key)) return;
          event.preventDefault();
          const index = options.findIndex(([item]) => item === option);
          const next = event.key === "Home" ? 0 : event.key === "End" ? options.length - 1 :
            (index + (event.key === "ArrowDown" || event.key === "ArrowRight" ? 1 : -1) + options.length) % options.length;
          chooseDisplay(name, options[next][0]);
          event.currentTarget.parentElement.children[next].focus();
        }}>${label}<span aria-hidden="true">${value === option ? "✓" : ""}</span></button>`)}
    </div>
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

const wideScreen = () => typeof window.matchMedia === "function" && window.matchMedia("(min-width: 44.0625rem)").matches;

// One section for each entry of the slot, by order. An entry that draws nothing leaves its section empty, and
// settings.css hides that section.
function Settings() {
  useStore(me);
  const entries = useSlot("settings");
  const container = useRef(null);
  const [wide, setWide] = useState(wideScreen);
  const [sections, setSections] = useState([]);
  const [selected, setSelected] = useState(null);
  useLayoutEffect(() => {
    if (typeof window.matchMedia !== "function") return;
    const media = window.matchMedia("(min-width: 44.0625rem)");
    const update = () => setWide(media.matches);
    media.addEventListener?.("change", update);
    return () => media.removeEventListener?.("change", update);
  }, []);
  useLayoutEffect(() => {
    if (!wide) return;
    const scan = () => {
      const next = [...container.current.children].flatMap(node => {
        const title = node.querySelector("h1, h2, h3, h4, h5, h6")?.textContent.trim();
        return title ? [{ node, title }] : [];
      });
      setSections(previous => previous.length === next.length && previous.every((item, i) =>
        item.node === next[i].node && item.title === next[i].title) ? previous : next);
      setSelected(previous => next.some(item => item.node === previous) ? previous : next[0]?.node ?? null);
    };
    const observer = new MutationObserver(scan);
    observer.observe(container.current, { childList: true, subtree: true, characterData: true });
    scan();
    return () => observer.disconnect();
  }, [wide]);
  useLayoutEffect(() => {
    if (!wide) return;
    for (const node of container.current.children) node.toggleAttribute("data-selected", node === selected);
  }, [wide, sections, selected]);
  return html`
    <div class="settings-sidebar">
      <h2 id="settings-title">Settings</h2>
      ${wide && html`<nav aria-label="Settings sections" class="settings-nav">
        ${sections.map(({ node, title }) => html`<button type="button" key=${node} aria-current=${node === selected ? "true" : undefined}
          onClick=${() => setSelected(node)}>${title}</button>`)}
      </nav>`}
    </div>
    <div class="settings-main">
      ${wide && html`<form method="dialog" class="desktop-window-close"><button type="submit" aria-label="Close settings" title="Close">×</button></form>`}
      <div class="settings-sections" ref=${container}>
        ${entries.map(Entry => html`<section key=${Entry} class="settings-section"><${Entry} /></section>`)}
      </div>
      <form method="dialog" class="settings-close">
        <button type="submit" class="secondary" autofocus>Done</button>
      </form>
    </div>
  `;
}

// The entry of the More menu that opens Settings. settings.css hides it while no section draws anything.
export function SettingsMenuItem() {
  return html`
    <button type="button" id="open-settings" role="menuitem" aria-haspopup="dialog"
            aria-controls="settings-dialog">Settings</button>
  `;
}

// Who uses the page, in the foot of the side menu: the chosen name, else the one of the account, else "You". Before the
// first list nobody is signed in, and nobody is shown. The face is the markup of room-feed/members.js, which stands above
// this module.
function RailPerson() {
  const person = usePerson();
  const { label } = useStore(me);
  const known = useStore(({ site }) => Boolean(site));
  if (!known) return null;
  const name = person.profile.name ?? (label || person.name);
  return html`
    <span data-role="operator" data-color=${person.color}><span class="face" data-face=${person.face ?? "blank"}
      aria-hidden="true"></span></span>
    <span class="name" title=${name}>${name}</span>
  `;
}

// The listener is on the document because the menu module draws the buttons and may draw them again.
function openDialog(event) {
  const gear = event.target.closest("#rail-settings");
  if (gear) {
    // Not every browser gives a pressed button the focus, and the dialog gives it back at the end.
    gear.focus();
    // The entry of the menu opens the dialog, because other modules read their lists again when it is pressed.
    element("open-settings").click();
    element("settings-dialog").dataset.menuOpener = "false";
    return;
  }
  const opener = event.target.closest("#open-text-size, #open-theme, #open-settings");
  if (opener) {
    const dialog = element(opener.getAttribute("aria-controls"));
    if (dialog.id === "settings-dialog") dialog.dataset.menuOpener = String(Boolean(opener.closest("#app-menu")));
    if (dialog.id !== "settings-dialog") {
      const more = element("open-menu");
      const anchor = opener.getBoundingClientRect().width ? opener : more;
      dialog.classList.add("desktop-panel");
      dialog.showModal();
      anchorDialog(dialog, anchor);
      if (wideScreen()) dialog.addEventListener("close", () => more?.focus(), { once: true });
      if (wideScreen()) dialog.querySelector('[role="radio"][aria-checked="true"]')?.focus();
    } else dialog.showModal();
  }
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
  dialog.setAttribute("class", "settings-dialog desktop-window");
  dialog.addEventListener("close", () => {
    if (dialog.dataset.menuOpener === "true") element("open-menu")?.focus();
    delete dialog.dataset.menuOpener;
  });
  dialog.setAttribute("aria-labelledby", "settings-title");
  document.body.append(dialog);
  render(html`<${Settings} />`, dialog);
  // A test of the settings alone has no side menu.
  const place = element("rail-person");
  if (place) render(html`<${RailPerson} />`, place);
}
