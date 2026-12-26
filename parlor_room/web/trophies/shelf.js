// The trophies beside a name: up to three pictures and "+N", each a button. In the chat list they are neighbors of the button
// of the row and are put at the end of its name; in the head of a chat they follow the title.
import { useStore } from "../core/store.js";
import { html, useLayoutEffect, useRef } from "../vendor/preact-htm.js";
import { Picture, TROPHIES } from "./art.js";
import { known, openTrophies, openTrophy } from "./window.js";

const SHOWN = 3;

export function Shelf({ entry }) {
  const now = known(entry);
  if (!now.length) return null;
  return html`<span class="shelf">
    ${now.slice(0, SHOWN).map(one => html`<button type="button" key=${one.id} title=${TROPHIES[one.kind].name} aria-haspopup="dialog"
      aria-label=${`${TROPHIES[one.kind].name}, trophy of ${entry.label}`}
      onClick=${event => openTrophy(entry.id, one, event.currentTarget)}><${Picture} kind=${one.kind} /></button>`)}
    ${now.length > SHOWN && html`<button type="button" key="more" aria-haspopup="dialog"
      aria-label=${`All ${now.length} trophies of ${entry.label}`}
      onClick=${event => openTrophies(entry.id, "list", event.currentTarget)}>+${now.length - SHOWN}</button>`}
  </span>`;
}

// The line right after the button of a row, without a height of its own. The name keeps the space that the trophies leave,
// and they stand where it ends. The button stays as it is when the line comes or goes, and so does the focus on it.
export function RowShelf({ entry }) {
  const line = useRef(null);
  const has = known(entry).length > 0;
  useLayoutEffect(() => {
    if (!has) return undefined;
    const row = line.current.previousElementSibling;
    const shelf = line.current.firstElementChild;
    const name = row.querySelector(".session-name strong");
    const place = () => {
      row.style.setProperty("--shelf", `${shelf.offsetWidth}px`);
      const [outer, box] = [line.current.getBoundingClientRect(), name.getBoundingClientRect()];
      shelf.style.left = `${box.right - outer.left}px`;
      shelf.style.top = `${(box.top + box.bottom) / 2 - outer.top}px`;
    };
    place();
    // Also when the drawer opens, and when the name, the text size or the number of trophies changes.
    const observer = new ResizeObserver(place);
    for (const node of [row, name, shelf]) observer.observe(node);
    return () => {
      observer.disconnect();
      row.style.removeProperty("--shelf");
    };
  }, [has]);
  return has ? html`<div class="shelf-line" ref=${line}><${Shelf} entry=${entry} /></div>` : null;
}

// The head of the open chat, and of a direct room in the slot `title:room`: a room of several agents has no trophies.
export function TitleShelf() {
  const entries = useStore(state => state.sessions) ?? [];
  const active = useStore(state => state.activeId);
  const entry = entries.find(({ id }) => id === active);
  return entry ? html`<${Shelf} entry=${entry} />` : null;
}
