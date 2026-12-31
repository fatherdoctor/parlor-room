// How much of its limits an agent's family has used (docs/configuration.md, "Usage"). The server gives the numbers of one
// file. Without a file, or without the family of the open chat in it, nothing is drawn, and the page has no ring.
import { anchorDialog } from "../lib/anchored-dialog.js";
import { request } from "../core/api.js";
import { createSlice, useStore } from "../core/store.js";
import { html, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";

const OLD_MS = 2 * 60 * 60 * 1000;
const DAY_MS = 24 * 60 * 60 * 1000;

const slice = createSlice("ui.usage", { families: {} });

export async function loadUsage() {
  try {
    const { families } = await request("/api/usage");
    slice.update(() => ({ families: families && typeof families === "object" ? families : {} }));
  } catch {
    // The numbers that are here stay, and they say their age.
  }
}

// The family of the open one-on-one chat, or null. The numbers are those of this computer's accounts, so a chat from
// another computer has none.
function openFamily({ sessions = [], activeId, "ui.usage": { families } }) {
  const entry = sessions.find(({ id }) => id === activeId);
  if (!entry || entry.host || entry.kind === "room" || !Object.hasOwn(families, entry.provider ?? "")) return null;
  return families[entry.provider];
}

export const levelOf = used => used > 95 ? "full" : used > 80 ? "high" : "calm";

const clock = new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" });
const weekday = new Intl.DateTimeFormat(undefined, { weekday: "long" });
const monthDay = new Intl.DateTimeFormat(undefined, { month: "long", day: "numeric" });

// "Resets Saturday 9:00 PM". A time that is over says that the number is from before it.
export function resetWords(resetsAt, now = Date.now()) {
  if (!Number.isFinite(resetsAt)) return "";
  const at = new Date(resetsAt * 1000);
  if (at <= now) return "Started again since this number was read";
  const today = new Date(now).toDateString() === at.toDateString();
  // A week from now has the same name as today.
  const day = today ? "today" : at - now < 6 * DAY_MS ? weekday.format(at) : monthDay.format(at);
  return `Resets ${day} ${clock.format(at)}`;
}

export function ageWords(readAt, now = Date.now()) {
  const age = now - readAt * 1000;
  if (!(age > OLD_MS)) return "";
  const hours = Math.floor(age / (OLD_MS / 2));
  return hours < 48 ? `Read ${hours} hours ago` : `Read ${Math.floor(hours / 24)} days ago`;
}

function Meter({ meter }) {
  const words = `${meter.used}% used`;
  return html`
    <li class="usage-meter" data-level=${levelOf(meter.used)}>
      <span class="usage-label">${meter.label}</span>
      <span class="usage-used">${words}</span>
      <span class="usage-bar" role="meter" aria-label=${meter.label} aria-valuemin="0" aria-valuemax="100"
        aria-valuenow=${meter.used} aria-valuetext=${words} style=${{ "--used": meter.used }}></span>
      <span class="usage-reset">${resetWords(meter.resets_at)}</span>
    </li>
  `;
}

function UsageSheet({ family, opener, onClose }) {
  const dialog = useRef(null);
  useLayoutEffect(() => {
    dialog.current.showModal();
    const cleanup = anchorDialog(dialog.current, opener, { phoneBackdrop: true });
    void loadUsage();
    return cleanup;
  }, []);
  const age = ageWords(family.read_at);
  return html`
    <dialog class="usage-sheet desktop-panel" ref=${dialog} aria-labelledby="usage-title" onClose=${onClose}>
      <div class="usage-body">
        <h2 id="usage-title">Limits</h2>
        <ul>${family.meters.map(meter => html`<${Meter} key=${`${meter.window} ${meter.label}`} meter=${meter} />`)}</ul>
        ${age && html`<p class="usage-age">${age}</p>`}
        <button type="button" class="secondary" onClick=${() => dialog.current.close()}>Close</button>
      </div>
    </dialog>
  `;
}

export function UsageRing() {
  const family = useStore(openFamily);
  const [open, setOpen] = useState(false);
  const opener = useRef(null);
  // The file has the limit of the week that matters most first. Without one, the first meter fills the ring. Beside the
  // meter in the ring, the short window colors it only when it is nearly full.
  const main = family?.meters.find(({ window }) => window === "week") ?? family?.meters[0];
  useLayoutEffect(() => { if (!main) setOpen(false); }, [Boolean(main)]);
  if (!main) return null;
  const full = family.meters.find(({ window, used }) => window === "5h" && levelOf(used) === "full");
  const short = full === main ? undefined : full;
  const age = ageWords(family.read_at);
  const mainWords = main.window === "week" ? `${main.used}% of the week used` : `${main.label}: ${main.used}% used`;
  const words = `Limits: ${mainWords}${short ? `. ${short.label}: ${short.used}% used` : ""}${age ? `. ${age}` : ""}`;
  return html`
    <button type="button" class="usage-ring" aria-haspopup="dialog" aria-label=${words} title=${words}
      data-level=${short ? "full" : levelOf(main.used)} data-old=${age ? "true" : undefined} style=${{ "--used": main.used }}
      onClick=${event => {
        // Not every browser gives a pressed button the focus, and the dialog gives it back at the end.
        opener.current = event.currentTarget;
        event.currentTarget.focus();
        setOpen(true);
      }}><span class="usage-number">${main.used}</span></button>
    ${open && html`<${UsageSheet} family=${family} opener=${opener.current} onClose=${() => setOpen(false)} />`}
  `;
}
