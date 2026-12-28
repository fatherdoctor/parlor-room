// The dialogs of the settings module: Text size, Theme, and Settings, which shows the `settings` slot. Also the person and
// the gear in the foot of the side menu.
import { anchorDialog } from "../lib/anchored-dialog.js";
import { browserStorage, clearDrafts } from "../lib/device-prefs.js";
import { request } from "../core/api.js";
import { element, upcalls } from "../core/legacy-dom.js";
import { me } from "../core/me.js";
import { useSlot } from "../core/slots.js";
import { useStore } from "../core/store.js";
import { html, render, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";
import { usePerson } from "./person.js";
import { chooseDisplay, displaySettings } from "./ui-settings.js";

// A call into the module above this one (see core/legacy-dom.js).
const { endSession } = upcalls("endSession");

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

async function signOut() {
  try {
    await request("/api/logout", {});
  } catch (error) {
    // Without a cookie this device is signed out already.
    if (error.status !== 401) throw error;
  }
  // No draft is offered for recovery, because the next person at this computer would read it.
  endSession();
  element("settings-dialog").close();
  clearDrafts(browserStorage());
  try {
    // A room message that was not confirmed waits here, with its text, for a reload of the tab.
    sessionStorage.clear();
  } catch {
    // Storage can be turned off. It then holds nothing.
  }
  // Room drafts, images and requests on their way live in other modules. A reload drops them all, and the page then
  // starts at its sign-in screen. The address loses the name of the open chat first.
  window.history.replaceState(null, "", window.location.pathname);
  window.location.reload();
}

const wideScreen = () => typeof window.matchMedia === "function" && window.matchMedia("(min-width: 44.0625rem)").matches;

function ThisDevice() {
  // A server from before passkeys gives no `mode`, and signs in with links.
  const way = useStore(state => me(state).mode === "passkey" ? "your passkey" : "a new access link");
  const loss = `You need ${way} to sign in again. Drafts on this page are lost.`;
  const [asking, setAsking] = useState(false);
  const [note, setNote] = useState("");
  const [wide, setWide] = useState(false);
  const question = useRef(null);
  const sent = useRef(false);
  const drawn = useRef(false);
  const opener = useRef(null);
  const cancel = useRef(null);
  // The pressed button goes away with each change, so the focus moves to the one that took its place.
  useLayoutEffect(() => {
    if (drawn.current) {
      if (asking && wide) question.current?.showModal();
      (asking ? cancel : opener).current?.focus();
    }
    drawn.current = true;
  }, [asking]);

  function ask(value) {
    if (value) setWide(wideScreen());
    setAsking(value);
    setNote("");
  }

  async function confirm(event) {
    // The second press of a double click answers no question.
    if (event.detail > 1 || sent.current) return;
    sent.current = true;
    setNote("Signing out…");
    try {
      await signOut();
    } catch {
      sent.current = false;
      setNote("Could not sign out. This device may still be signed in. Try again.");
    }
  }

  return html`
    <h3>This device</h3>
    ${!asking || wide ? html`
      <p class="dialog-note">Other devices stay signed in.</p>
      <button type="button" key="ask" class="secondary" ref=${opener} onClick=${() => { if (!asking) ask(true); }}>Sign out this device</button>
    ` : null}
    ${asking && !wide ? html`
      <p>Sign out this device? ${loss}</p>
      <button type="button" key="cancel" class="secondary" ref=${cancel} onClick=${() => ask(false)}>Cancel</button>
      ${" "}<button type="button" key="confirm" class="secondary" onClick=${confirm}>Sign out</button>
    ` : null}
    ${asking && wide ? html`
      <dialog class="desktop-window desktop-question" ref=${question} aria-labelledby="sign-out-title"
              onClose=${() => ask(false)}>
        <h3 id="sign-out-title">Sign out this device?</h3>
        <p>${loss}</p>
        <div class="desktop-actions">
          <button type="button" class="secondary" ref=${cancel} onClick=${() => question.current.close()}>Cancel</button>
          <button type="button" class="primary" onClick=${confirm}>Sign out</button>
        </div>
        <p class="dialog-note" role="status">${note}</p>
      </dialog>
    ` : null}
    ${!wide || !asking ? html`<p class="dialog-note" role="status">${note}</p>` : null}
  `;
}

// One section for each entry of the slot, by order, and the one of this device last. An entry that draws nothing
// leaves its section empty, and settings.css hides that section.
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
        <section key="this-device" class="settings-section this-device"><${ThisDevice} /></section>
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
