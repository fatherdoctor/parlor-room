// How the person who runs the rooms is shown there: the name, the color and the face. The server keeps the choice for the
// person, so every device shows the same one. Null is the standard: "You", with the color and the face of the look.
import { request } from "../core/api.js";
import { createSlice, useStore } from "../core/store.js";
import { currentLook } from "../looks.js";

const STANDARD = Object.freeze({ name: null, look: null, face: null });
const slice = createSlice("ui.person", STANDARD);
const personState = state => state["ui.person"];

let savedAt = -Infinity; // An answer that was asked for before the last save is old.

function keep(found) {
  const next = Object.fromEntries(Object.keys(STANDARD).map(key => [key, typeof found?.[key] === "string" ? found[key] : null]));
  slice.update(now => Object.keys(next).every(key => next[key] === now[key]) ? now : next);
}

// The site block of an answer of /api/sessions that was asked for at `askedAt`.
export function applySitePerson(site, askedAt = performance.now()) {
  if (askedAt >= savedAt) keep(site?.person);
}

// Fails with the error of the server, which names the field.
export async function savePerson(values) {
  const { person } = await request("/api/room/person", values);
  savedAt = performance.now();
  keep(person);
}

// The person as a member for Face and the dialog. `face` and `color` are the words to draw, `profile` is the choice.
export function usePerson() {
  const profile = useStore(personState);
  const look = useStore(currentLook);
  return { role: "operator", profile, name: profile.name ?? "You", face: profile.face ?? look?.person,
    color: profile.look ?? undefined };
}
