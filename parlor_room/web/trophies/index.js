// The trophies of the agents: beside the title of a chat and in the three-dot menu. The chat list draws its own
// (sessions/chat-list.js).
import { provide } from "../core/slots.js";
import { html, render } from "../vendor/preact-htm.js";
import { TitleShelf } from "./shelf.js";
import { TrophyEntry } from "./window.js";

export function init() {
  provide("menu:session", { id: "trophies", order: 4, component: TrophyEntry });
  provide("menu:room", { id: "trophies", order: 4, component: TrophyEntry });
  provide("title:room", { id: "trophies", component: TitleShelf });
  render(html`<${TitleShelf} />`, document.getElementById("title-trophies"));
}
