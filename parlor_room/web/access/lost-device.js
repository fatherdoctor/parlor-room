// Lost-device clean-up in Settings, "Devices": what a removed lost passkey allowed, and one press that takes it back
// (docs/designs/sign-in.md, sections 4 and 11). The words of a day and of a refusal of a passkey act are here too.
//
// `/api/me` gives the person's reports as `lost`: [{ passkey, label, at }], the way back to a list.
// POST /api/passkeys/lost {passkey} and POST /api/passkeys/lost/clean {report, remove} give `entries`:
// [{ id, kind: "passkey" | "account", account, label, at, removable, this, name, change: { role, enabled, mail } }].
import { answered, request } from "../core/api.js";
import { me, refreshMe } from "../core/me.js";
import { useStore } from "../core/store.js";
import { touchRefusal } from "../core/touch.js";
import { html, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";
import { ANSWER_MS } from "./link-once.js";
import { reloadPeople, roleName } from "./people.js";

// The year is there only when it is not this one. A stored day has no time zone, so it is read and written in UTC.
export function dayWords(date, timeZone) {
  const year = date.getFullYear() === new Date().getFullYear() ? undefined : "numeric";
  return new Intl.DateTimeFormat(undefined, { day: "numeric", month: "long", year, timeZone }).format(date);
}

const WORDS = {
  link_mode: "Passkeys are off on this site now. Nothing was changed.",
  last_passkey: "Not removed: it is the last passkey of an account. Only parlor-room key removes that one.",
  last_owner: "Nothing was changed: the site needs an owner.",
  stale: "The list has changed. Load it again.",
  unknown_report: "The list is too old. Load it again.",
  invalid_label: "That name cannot be used.",
};

export function refusal({ status, error, message }) {
  // core/touch.js has the words for these.
  if (["touch_cancelled", "touch_failed", "passkey_needed"].includes(error)) return message;
  if (WORDS[error] || touchRefusal(error)) return WORDS[error] ?? touchRefusal(error);
  if (status === 401) return "Not done: this device has no access now.";
  if (status === 403) return "Not done: you may not do this.";
  if (status === 429) return "Too many tries. Wait a little, then try again.";
  return status === undefined ? "No answer came. Try again." : "Could not do it. Try again.";
}

const RANK = { viewer: 0, operator: 1, owner: 2 };
// A role that went down gave nothing, so the clean-up has nothing to take back, and it raises no role.
const wentDown = ({ change }) => Boolean(change?.role) && RANK[change.role[1]] < RANK[change.role[0]];
const goneWords = entry => (wentDown(entry)
  ? "a lower role is not raised from this list. An owner can change it in People." : "already gone");

function entryWords({ kind, name, label, at, change }, mail) {
  const who = label || "No name";
  const what = kind === "passkey" ? `${typeof name === "string" ? `A passkey "${name}"` : "A passkey"} of ${who}` : `${who}: ${[
    change.role && `role from ${roleName(change.role[0])} to ${roleName(change.role[1])}`,
    change.mail && `mailbox ${change.mail.map(id => mail.get(id) ?? id).join(", ")}`,
    change.enabled && "access turned on",
  ].filter(Boolean).join(", ")}`;
  return `${what}, on ${dayWords(new Date(at * 1000))}`;
}

// `found` is the answer of the report: { report, entries }. `mail` maps the ID of a mailbox to its name.
export function LostList({ passkey, name, found, mail, onFound, onClose }) {
  const [picks, setPicks] = useState({});
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const [stale, setStale] = useState(false);
  const [cleaned, setCleaned] = useState(false);
  const sent = useRef(false);
  const { entries } = found;
  const own = useStore(state => me(state).account);
  // The passkey that is in use here is not ticked: to remove it signs this device out. Nor is the one that a person
  // keeps, without which all the ticks together would be refused.
  const ticked = entry => picks[entry.id] ?? !(entry.this || entry.only);
  const removable = entries.filter(entry => entry.removable);
  const stop = entry => entry.account === own ? "" : " To stop it, turn access off in People.";
  const chosen = removable.filter(ticked).map(entry => entry.id);

  async function send(event, path, body, words, done) {
    // The second press of a double click answers no question.
    if (event.detail > 1 || sent.current) return;
    sent.current = true;
    setBusy(true);
    setNote("");
    try {
      const answer = await answered(request(path, body, words), ANSWER_MS);
      setStale(false);
      done(answer);
    } catch (error) {
      setStale(["stale", "unknown_report"].includes(error.error));
      // Here the last passkey is what the ticks together would leave a person without.
      setNote(error.error === "last_passkey" && path.endsWith("/clean")
        ? "Nothing was removed: a person would have no passkey left. Keep one, or turn access off in People."
        : refusal(error));
      if (error.status === 401) void refreshMe();
    }
    sent.current = false;
    setBusy(false);
  }

  const clean = event => {
    if (!chosen.length) return setNote("Nothing is ticked.");
    const things = chosen.length === 1 ? "1 thing" : `${chosen.length} things`;
    return send(event, "/api/passkeys/lost/clean", { report: found.report, remove: chosen },
      `remove ${things} that "${name}" allowed`, answer => {
        // What was not ticked stays so.
        setPicks(Object.fromEntries(answer.entries.map(entry => [entry.id, false])));
        setCleaned(true);
        onFound({ report: found.report, entries: answer.entries });
        void refreshMe();
        reloadPeople();
      });
  };
  // The server gives the same report again, with its entries as they are now.
  const reload = event => send(event, "/api/passkeys/lost", { passkey }, `report "${name}" as lost`, onFound);
  const off = busy ? "true" : undefined;

  return html`
    <div class="lost">
      <p>${name} is signed out everywhere. ${entries.length ? "In its last 30 days it allowed this:"
        : "It allowed nothing else in its last 30 days."}</p>
      ${entries.length ? html`
        <ul role="list">
          ${entries.map(entry => html`
            <li key=${entry.id}>
              ${entry.removable ? html`
                <label class="lost-entry">
                  <input type="checkbox" checked=${ticked(entry)} disabled=${busy}
                         onChange=${event => setPicks({ ...picks, [entry.id]: event.currentTarget.checked })} />
                  <span>Remove: ${entryWords(entry, mail)}${entry.this ? " (this device)" : ""}${entry.only && !ticked(entry)
                    ? `: kept as the only passkey of this person.${stop(entry)}` : ""}</span>
                </label>
              ` : html`<p class="lost-entry">${entryWords(entry, mail)}: ${!entry.only ? goneWords(entry)
                : `the only passkey of this person.${stop(entry)}`}</p>`}
            </li>
          `)}
        </ul>
      ` : null}
      <div class="act">
        <button type="button" class="bt" data-first aria-disabled=${off}
                onClick=${() => sent.current || onClose()}>${cleaned || !removable.length ? "Done" : "Keep all"}</button>
        ${stale ? html`<button type="button" class="bt" aria-disabled=${off} onClick=${reload}>Load the list again</button>`
          : removable.length ? html`
            <button type="button" class="bt fullred" aria-disabled=${off} onClick=${clean}>Remove what is ticked</button>
          ` : null}
      </div>
      <p class="dv-note" role="status">${note}</p>
    </div>
  `;
}

// A passkey that was reported before: the line stays while the report lives, and opens the same list again.
export function LostReport({ report, mail }) {
  const [found, setFound] = useState(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const sent = useRef(false);
  const drawn = useRef(false);
  const row = useRef(null);
  const name = report.label || "Passkey";

  // The button gives way to the list and comes back, and the focus goes with it unless the person is somewhere else.
  useLayoutEffect(() => {
    const at = document.activeElement;
    if (drawn.current && (!at || row.current.contains(at) || at.contains(row.current))) {
      row.current.querySelector("button")?.focus();
    }
    drawn.current = true;
  }, [Boolean(found)]);

  async function see(event) {
    if (event.detail > 1 || sent.current) return;
    sent.current = true;
    setBusy(true);
    setNote("");
    try {
      // The server gives the report that it has, and writes nothing.
      setFound(await answered(request("/api/passkeys/lost", { passkey: report.passkey }, `see what "${name}" allowed`),
        ANSWER_MS));
    } catch (error) {
      setNote(refusal(error));
      if (error.status === 401 || error.error === "unknown_passkey") void refreshMe();
    }
    sent.current = false;
    setBusy(false);
  }

  return html`
    <li class="dv off dv-report" ref=${row}>
      ${found ? html`
        <div class="ask">
          <${LostList} passkey=${report.passkey} name=${name} found=${found} mail=${mail} onFound=${setFound}
                       onClose=${() => setFound(null)} />
        </div>
      ` : html`
        <p class="dv-report-text">"${name}" was reported as lost on ${dayWords(new Date(report.at * 1000))}.</p>
        <div class="act">
          <button type="button" class="bt" aria-disabled=${busy ? "true" : undefined} onClick=${see}>See what it allowed</button>
        </div>
      `}
      <p class="dv-note" role="status">${note}</p>
    </li>
  `;
}
