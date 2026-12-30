// The colors in the part "Look" of Settings: the choice of the main color. The server keeps the choice for the person, so every
// device shows the same one; this browser keeps a copy of it and of the shades for the first paint (look-start.js).
import { request } from "../core/api.js";
import { createSlice, getState, useStore } from "../core/store.js";
import { CHOSEN, COLOR_SETS, STANDARD, knownChoice, shadesOf } from "../lib/colors.js";
import { browserStorage } from "../lib/device-prefs.js";
import { html, useState } from "../vendor/preact-htm.js";

// look-start.js reads the same key.
export const COLORS_KEY = "parlor-room-colors";
const SAVE_FAILED = "Could not save the color. Try again.";
const PICKER_MS = 60000;
const SCHEMES = ["dark", "light"];

// `shown` is what the page has now, `note` a message about the last save.
const slice = createSlice("ui.colors", { shown: STANDARD, note: "" });
const colorState = state => state["ui.colors"];

let stored = STANDARD; // What the server has, as far as this page knows.
let confirmed = STANDARD; // The last choice that the person made here. A preview changes `shown` and never this.
let saving = false;
let ownUntil = -Infinity; // An answer asked for before this time is older than what the person did here.

// The tokens that the look itself has in a scheme. The page may show the other scheme, and its root element carries the
// chosen colors, so a hidden element with the attributes of the look is asked, once for each scheme of a look.
const known = new Map();
function lookTokens(scheme) {
  const { look } = document.documentElement.dataset;
  if (!look) return {}; // The page has its own style, and it keeps its colors.
  const key = `${look} ${scheme}`;
  if (known.has(key)) return known.get(key);
  const probe = document.createElement("i");
  probe.hidden = true;
  Object.assign(probe.dataset, { look, scheme });
  document.body.append(probe);
  const style = getComputedStyle(probe);
  const tokens = Object.fromEntries(CHOSEN.map(name => [name, style.getPropertyValue(`--${name}`).trim()]));
  probe.remove();
  // A style file that is still on its way has no answer yet.
  if (tokens.main) known.set(key, tokens);
  return tokens;
}

const shadesIn = (choice, scheme) => (choice === STANDARD ? {} : shadesOf(choice, scheme, lookTokens(scheme)));

// Puts the colors of the shown choice on the page. Called again when the scheme or the look changes.
function paint() {
  const root = document.documentElement;
  const { shown } = colorState(getState());
  const shades = shadesIn(shown, root.dataset.scheme);
  // A look can draw more for a ready set than its colors.
  if (Object.hasOwn(COLOR_SETS, shown)) root.dataset.colors = shown;
  else delete root.dataset.colors;
  for (const name of CHOSEN) {
    if (shades[name]) root.style.setProperty(`--${name}`, shades[name]);
    else root.style.removeProperty(`--${name}`);
  }
  // The browser's bar has the color of the page's header, as in looks.js.
  const bar = shades.header ?? getComputedStyle(root).getPropertyValue("--panel").trim();
  if (bar) document.querySelector('meta[name="theme-color"]')?.setAttribute("content", bar);
}

function show(choice, note = "") {
  slice.update(() => ({ shown: choice, note }));
  paint();
}

function keepCopy() {
  try {
    if (stored === STANDARD) browserStorage()?.removeItem(COLORS_KEY);
    else {
      browserStorage()?.setItem(COLORS_KEY, JSON.stringify({ choice: stored,
        ...Object.fromEntries(SCHEMES.map(scheme => [scheme, shadesIn(stored, scheme)])) }));
    }
  } catch {
    // Without the copy the first paint has the standard, and the answer of the server then brings the color.
  }
}

// Called once, when the page starts: the copy of this browser counts until the server answers.
export function initColors() {
  try {
    stored = knownChoice(JSON.parse(browserStorage()?.getItem(COLORS_KEY) ?? "null")?.choice);
  } catch {
    // A damaged copy, or blocked storage, is no choice.
  }
  show(stored);
  new MutationObserver(paint).observe(document.documentElement, { attributeFilter: ["data-scheme", "data-look"] });
}

// The site block of an answer of /api/sessions that was asked for at `askedAt`. An answer from before the last choice
// here is old, and it must not take that choice back.
export function applySiteColor(site, askedAt = performance.now()) {
  if (saving || askedAt < ownUntil) return;
  const choice = knownChoice(site?.color);
  if (choice === stored && choice === colorState(getState()).shown) return;
  stored = choice;
  show(stored);
  keepCopy();
}

// Shows a color at once and saves nothing: a color picker sends many of them while the person looks for one. The
// answers of the server wait for that, but not for ever, because a picker can close without a word.
export function previewColor(choice) {
  ownUntil = performance.now() + PICKER_MS;
  show(knownChoice(choice));
}

// Shows the choice at once and saves it. One save runs at a time, and the last choice wins. A preview that is on the page
// when the save ends stays there, still not saved, and keeps its time.
export async function chooseColor(choice) {
  previewColor(choice);
  confirmed = knownChoice(choice);
  if (saving) return;
  saving = true;
  try {
    for (let wanted = null; wanted !== confirmed;) {
      wanted = confirmed;
      await request("/api/settings/color", { color: wanted === STANDARD ? null : wanted });
      stored = wanted;
    }
  } catch {
    const { shown } = colorState(getState());
    show(shown === confirmed ? stored : shown, SAVE_FAILED);
    confirmed = stored;
  } finally {
    saving = false;
    const now = performance.now();
    ownUntil = colorState(getState()).shown === confirmed ? now : Math.max(ownUntil, now);
    keepCopy();
  }
}

// Both schemes of a set: its main color on its page.
function Swatch({ name }) {
  const [dark, light] = SCHEMES.map(scheme => {
    const tokens = lookTokens(scheme);
    return { ...tokens, ...shadesOf(name, scheme, tokens) };
  });
  return html`
    <span class="color-pair" aria-hidden="true" style=${{ "--dark-shade": dark.main, "--dark-ground": dark.page,
      "--light-shade": light.main, "--light-ground": light.page }}></span>
  `;
}

export function ColorSetting() {
  const { shown, note } = useStore(colorState);
  const own = shown.startsWith("#");
  // The picker keeps the last own color while the person looks at a ready set.
  const [last, setLast] = useState(COLOR_SETS[STANDARD].dark);
  const changed = own ? SCHEMES.filter(scheme => (shadesIn(shown, scheme).main ?? shown) !== shown) : [];
  const pick = event => {
    setLast(event.target.value);
    return event.target.value;
  };
  return html`
    <h3 id="colors-title">Colors</h3>
    <p class="dialog-note">On all your devices. Each choice has shades for dark and for light.</p>
    <div class="color-sets" role="radiogroup" aria-labelledby="colors-title">
      ${Object.entries(COLOR_SETS).map(([name, { label }]) => html`
        <label class="color-set" key=${name}>
          <input type="radio" name="color-set" value=${name} checked=${shown === name}
                 onChange=${() => chooseColor(name)} />
          <${Swatch} name=${name} />
          <span class="color-name">${label}</span>
        </label>
      `)}
    </div>
    <label class="own-color" data-chosen=${own ? "" : undefined}>
      <span>Your own${own ? " (in use)" : ""}</span>
      <input type="color" id="own-color" value=${own ? shown : last} onInput=${event => previewColor(pick(event))}
             onChange=${event => chooseColor(pick(event))} />
    </label>
    ${changed.length ? html`
      <p class="dialog-note">Adjusted in ${changed.join(" and ")}, so that text stays readable.</p>
    ` : null}
    <button type="button" class="secondary" onClick=${() => chooseColor(STANDARD)}>Back to the standard</button>
    <p class="dialog-note" role="status">${note}</p>
  `;
}
