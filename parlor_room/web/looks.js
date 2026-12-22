// The looks of the page. A look is one folder, look-NAME/, with a style file and a list of what it offers; docs/looks.md
// says how to make one. This file lists the folders, loads the chosen look and gives each member of a room a face
// word and a color word. It holds no color value, and the default is the only look it treats differently from the others.
// look-start.js sets the look for the first paint, before any module runs; this file then takes over.
import { provide } from "./core/slots.js";
import { createSlice, getState, useStore } from "./core/store.js";
import { browserStorage } from "./lib/device-prefs.js";
import { html } from "./vendor/preact-htm.js";

export const DEFAULT_LOOK = "clubhouse";
// Every look folder. A new look adds its name here and in look-start.js.
export const LOOKS = Object.freeze([DEFAULT_LOOK]);
export const LOOK_KEY = "parlor-room-look";

// `current` is what the shown look offers, or null while the page has Parlor's own style. `choices` is every look
// that can be chosen, with its label.
const slice = createSlice("ui.look", { wanted: DEFAULT_LOOK, current: null, choices: [] });
const lookState = state => state["ui.look"];
export const currentLook = state => lookState(state).current;

const styles = new Map();
// False until the first look is loaded or given up. Until then data-look is the work of look-start.js.
let settled = false;

const known = name => (LOOKS.includes(name) ? name : DEFAULT_LOOK);

function savedLook() {
  try {
    return known(browserStorage()?.getItem(LOOK_KEY));
  } catch {
    // Blocked storage reads as no saved choice.
    return DEFAULT_LOOK;
  }
}

async function describe(name) {
  const { default: look } = await import(`./look-${name}/look.js`);
  if (!Array.isArray(look?.schemes) || !Array.isArray(look.faces)) throw new Error(`look-${name}/look.js is incomplete.`);
  // The folder is the name: the style file is written for it.
  return Object.freeze({ ...look, name });
}

// Gives the link of the style file and adds it when the head does not have it yet. A failed one is taken out again, so
// that a later choice can try it anew.
function loadStyle(name) {
  if (!styles.has(name)) {
    const href = `/look-${name}/look.css`;
    const present = document.querySelector(`link[rel="stylesheet"][href="${href}"]`);
    if (present?.sheet?.cssRules.length) {
      styles.set(name, Promise.resolve(present));
      return styles.get(name);
    }
    // A link without rules that is not on its way has failed, and it sends no more events.
    const waiting = present && "loading" in present.dataset;
    if (present && !waiting) present.remove();
    const link = waiting ? present : document.createElement("link");
    styles.set(name, new Promise((resolve, reject) => {
      link.addEventListener("load", () => resolve(link));
      link.addEventListener("error", () => {
        styles.delete(name);
        link.remove();
        reject(new Error(`look-${name}/look.css did not load.`));
      });
    }));
    if (!waiting) {
      link.rel = "stylesheet";
      link.href = href;
      document.head.append(link);
    }
  }
  return styles.get(name);
}

// The word `group` when the style file has a rule for that face. The drawing itself is the offer, so the two always agree.
function groupWord(link) {
  const drawn = [...(link.sheet?.cssRules ?? [])].some(rule => rule.selectorText?.includes('[data-face="group"]'));
  return drawn ? "group" : undefined;
}

// The attribute stays only when the style file is there and draws the scheme in use, so no page is half styled.
function applyLook() {
  const root = document.documentElement;
  if (settled) {
    const look = currentLook(getState());
    if (look?.schemes.includes(root.dataset.scheme)) root.dataset.look = look.name;
    else delete root.dataset.look;
  }
  // The browser's bar has the color of the page's header.
  const style = getComputedStyle(root);
  const bar = style.getPropertyValue("--header").trim() || style.getPropertyValue("--panel").trim();
  if (bar) document.querySelector('meta[name="theme-color"]')?.setAttribute("content", bar);
}

// Shows a look. One that does not load gives way to the default, and a default that does not load leaves the page in
// Parlor's own style.
async function showLook(name) {
  slice.update(state => ({ ...state, wanted: name }));
  let look = null;
  try {
    const [offer, link] = await Promise.all([describe(name), loadStyle(name)]);
    look = Object.freeze({ ...offer, group: groupWord(link) });
  } catch (error) {
    console.warn(error);
  }
  if (lookState(getState()).wanted !== name) return undefined; // A later choice is on its way.
  if (!look && name !== DEFAULT_LOOK) return showLook(DEFAULT_LOOK);
  settled = true;
  slice.update(state => ({ ...state, current: look }));
  return applyLook();
}

export function chooseLook(name) {
  if (!LOOKS.includes(name)) return undefined;
  try {
    browserStorage()?.setItem(LOOK_KEY, name);
  } catch {
    // A refused save keeps the look for this page.
  }
  return showLook(name);
}

// A number that depends only on the text (FNV-1a), so one member has the same face on every device.
function number(text) {
  let hash = 0x811c9dc5;
  for (const char of text) hash = Math.imul(hash ^ char.codePointAt(0), 0x01000193);
  return hash >>> 0;
}

// Every face that a person can choose for a member.
export const allFaces = look => [...look?.faces ?? [], ...look?.more ?? []];

// The face word of each member, by id. `members` is the roster in its order: { id, role, face }. Each member in turn
// gets its own face word when the look has it and it is free, else the first free face from a place that its id gives.
// Two members share a face only when none is left. A member's face depends on the members before it and on no other.
// `person` is the face that the person who runs the room chose: no member gets it, unless it chose the same one.
// So nobody's face changes when a member joins at the end. When a member leaves, or moves in the roster, a member after
// it can change: it takes the free face if that is its own word or comes earlier in its search.
export function faceWords(members, look, person = null) {
  const faces = look?.faces ?? [];
  const chosen = allFaces(look);
  const words = new Map();
  const taken = new Set();
  for (const member of members) {
    if (member.role === "operator") {
      words.set(member.id, person ?? look?.person ?? "blank");
      continue;
    }
    const start = faces.length ? number(String(member.id)) % faces.length : 0;
    const search = [...faces.slice(start), ...faces.slice(0, start)].filter(face => face !== person);
    if (chosen.includes(member.face)) search.unshift(member.face);
    const word = search.find(face => !taken.has(face)) ?? search[0] ?? "blank";
    words.set(member.id, word);
    taken.add(word);
  }
  return words;
}

// The picture of each room in the list of chats, by id: { face, color }, the words to draw. `rooms` is { id, face } in the
// order of the list, and `face` is the choice of the person. A room keeps a choice that the look has and no room before it
// chose. The others get the first free picture in the order of the look, so two rooms have the same one only when none is
// left. A look without pictures, or none, gives the blank face.
const ROOM_GROUND = "amber";
export function roomPictures(rooms, look) {
  const pictures = look?.rooms ?? [];
  const words = new Map();
  const taken = new Set();
  const give = (id, face) => {
    words.set(id, { face, color: ROOM_GROUND });
    taken.add(face);
  };
  for (const { id, face } of rooms) if (pictures.includes(face) && !taken.has(face)) give(id, face);
  for (const [index, { id, face }] of rooms.entries()) {
    if (words.has(id)) continue;
    give(id, pictures.find(word => !taken.has(word)) ?? (pictures.includes(face) ? face : pictures[index % pictures.length] ?? "blank"));
  }
  return words;
}

// The names of the member colors that every look draws, in the order in which a member without a color gets one. The
// last two are the quiet ones: beside plain text they hardly read as a color.
const STRONG = ["teal", "amber", "blue", "rose", "green", "violet"];
const QUIET = ["brown", "slate"];

// The face word of "Everyone", which is no member: `group` when the style file of the look draws it (see groupWord). A look
// without that word, or none, gets the blank face.
export function groupFace(look) {
  return look?.group === "group" ? "group" : "blank";
}

// The color word of each member, by id, with the rule of faceWords: its own color, else the first free one from a place
// that its id gives, and a later member never changes an earlier one. Two members can have one color when both chose
// it, when a later one chose it, or when none is left.
export function colorWords(members) {
  const words = new Map();
  const taken = new Set();
  for (const member of members) {
    if (member.role === "operator") continue; // A look has a color of its own for the person.
    const start = number(String(member.id)) % STRONG.length;
    const search = [...STRONG.slice(start), ...STRONG.slice(0, start), ...QUIET];
    const own = search.includes(member.color) ? member.color : null;
    const word = own ?? search.find(color => !taken.has(color)) ?? search[0];
    words.set(member.id, word);
    taken.add(word);
  }
  return words;
}

// The section of the Settings dialog. With one look there is nothing to choose, so it draws nothing.
export function LookSetting() {
  const { wanted, choices } = useStore(lookState);
  if (choices.length < 2) return null;
  return html`
    <h3 id="look-title">Look</h3>
    <p class="dialog-note">This device only.</p>
    <select id="look" aria-labelledby="look-title" value=${wanted} onChange=${event => chooseLook(event.target.value)}>
      ${choices.map(({ name, label }) => html`<option value=${name}>${label}</option>`)}
    </select>
  `;
}

async function readChoices() {
  const found = await Promise.allSettled(LOOKS.map(describe));
  const choices = found.flatMap(({ value }) => (value ? [{ name: value.name, label: value.label || value.name }] : []));
  slice.update(state => ({ ...state, choices }));
}

// Called once, when the page starts. The scheme can change later, by a choice or by the device.
export function startLooks() {
  provide("settings", { id: "look", order: 10, component: LookSetting });
  new MutationObserver(applyLook).observe(document.documentElement, { attributeFilter: ["data-scheme"] });
  if (LOOKS.length > 1) void readChoices();
  applyLook(); // The bar gets the color of the look that is there already.
  return showLook(savedLook());
}
