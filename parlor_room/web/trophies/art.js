// The trophies: their names and what each one is for. trophies_api.py has the same kinds, and each has a picture here,
// KIND.png. A weekly one has one holder and moves on when it is given again.
import { html } from "../vendor/preact-htm.js";

export const TROPHIES = Object.freeze({
  turd: { name: "Golden Turd", about: "For a very bad mistake." },
  cup: { name: "Gold Cup", about: "For a job done very well." },
  bug: { name: "Bug Catcher", about: "For finding a fault that nobody else saw." },
  broom: { name: "Clean Sweep", about: "For leaving a place tidier than before." },
  owl: { name: "Night Owl", about: "For good work while everyone slept." },
  ring: { name: "Lifesaver", about: "For rescuing something that seemed lost." },
  star: { name: "Star of the Week", about: "For the best work of the week.", weekly: true },
  bolt: { name: "Fast Finisher", about: "For the quickest good work of the week.", weekly: true },
});

export const Picture = ({ kind }) => html`<img class="trophy" src=${`/trophies/${kind}.png`} alt="" draggable=${false} />`;
