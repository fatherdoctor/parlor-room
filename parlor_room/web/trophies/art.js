// The trophies: their names, what each one is for, and their pictures, drawn in a square of 24 by 24. trophies_api.py
// has the same kinds. A weekly one has one holder and moves on when it is given again.
import { html } from "../vendor/preact-htm.js";

export const TROPHIES = Object.freeze({
  turd: {
    name: "Golden Turd",
    about: "For a very bad mistake.",
    art: html`<path d="M5 21a3.5 3.5 0 0 1-.6-6.9 3.4 3.4 0 0 1 2-5.3A3 3 0 0 1 9 5.2C11 5 12 4 11.6 2c3 .6 4.6 2.8 3.9 4.6a2.9 2.9 0 0 1 1.9 4.2 3.3 3.3 0 0 1 2 3.4A3.5 3.5 0 0 1 19 21z" fill="#f0bd35" stroke="#8f620c"/>
      <path d="M7.4 9.4c3 1.2 6.3.8 8.4-.9M5.4 14.7c4 1.4 9.8 1 13-1.5" fill="none" stroke="#8f620c" stroke-width="1.3" stroke-linecap="round"/>
      <path d="M5.7 18c.1-.9.7-1.4 1.6-1.5" fill="none" stroke="#fff6d0" stroke-width="1.4" stroke-linecap="round"/>`,
  },
  cup: {
    name: "Gold Cup",
    about: "For a job done very well.",
    art: html`<path d="M7 5H3.5c0 4 1.5 6 4.5 6.5M17 5h3.5c0 4-1.5 6-4.5 6.5" fill="none" stroke="#c48a14" stroke-width="1.8"/>
      <path d="M6.5 3h11v5.5a5.5 5.5 0 0 1-11 0z" fill="#f5c542" stroke="#8f620c"/>
      <path d="M12 14v4" stroke="#c48a14" stroke-width="2.4"/>
      <path d="M7.5 18h9v3h-9z" fill="#8a5a33" stroke="#5f3b1e"/>`,
  },
  bug: {
    name: "Bug Catcher",
    about: "For finding a fault that nobody else saw.",
    art: html`<path d="M4 9l3 2M3 14h4M4.5 20l3-2.5M20 9l-3 2M21 14h-4M19.5 20l-3-2.5M10 5L8.5 2.5M14 5l1.5-2.5" stroke="#7d8794" stroke-width="1.5" stroke-linecap="round"/>
      <circle cx="12" cy="7" r="3.2" fill="#4a5361"/>
      <ellipse cx="12" cy="14.5" rx="6" ry="7" fill="#e2503f" stroke="#7f2018"/>
      <path d="M12 7.5v14" stroke="#7f2018"/><g fill="#3a1512"><circle cx="9" cy="12.5" r="1.3"/>
      <circle cx="15" cy="12.5" r="1.3"/><circle cx="9.2" cy="17" r="1.3"/><circle cx="14.8" cy="17" r="1.3"/></g>`,
  },
  broom: {
    name: "Clean Sweep",
    about: "For leaving a place tidier than before.",
    art: html`<path d="M20.5 2.5L12 11" stroke="#b07a45" stroke-width="2.2" stroke-linecap="round"/>
      <path d="M9.5 9l5.5 5.5c-1 4-4 6.5-8 7L2.5 17c.5-4 3-7 7-8z" fill="#f0c65a" stroke="#8f620c"/>
      <path d="M5 19.5l4-4.5M8.5 21l3.5-4M3.5 16.5L8 12.5" stroke="#8f620c"/>
      <path d="M9 8.5l6.5 6.5" stroke="#3f8f83" stroke-width="2.4"/>`,
  },
  owl: {
    name: "Night Owl",
    about: "For good work while everyone slept.",
    art: html`<path d="M5 3l3.5 2h7L19 3v11a7 7 0 0 1-14 0z" fill="#8b74c9" stroke="#4d3d80"/>
      <path d="M8.5 15a3.5 4.5 0 0 1 7 0v5.5h-7z" fill="#c9bdec"/>
      <circle cx="8.8" cy="9.5" r="2.9" fill="#fff" stroke="#4d3d80"/>
      <circle cx="15.2" cy="9.5" r="2.9" fill="#fff" stroke="#4d3d80"/><circle cx="9" cy="9.5" r="1.3" fill="#222"/>
      <circle cx="15" cy="9.5" r="1.3" fill="#222"/><path d="M11 11.5h2l-1 2.3z" fill="#f0a52e"/>`,
  },
  ring: {
    name: "Lifesaver",
    about: "For rescuing something that seemed lost.",
    art: html`<circle cx="12" cy="12" r="7" fill="none" stroke="#7d8794" stroke-width="6.5"/>
      <circle cx="12" cy="12" r="7" fill="none" stroke="#fff" stroke-width="5"/>
      <circle cx="12" cy="12" r="7" fill="none" stroke="#e2503f" stroke-width="5" stroke-dasharray="5.498 5.498"/>`,
  },
  star: {
    name: "Star of the Week",
    about: "For the best work of the week.",
    weekly: true,
    art: html`<path d="M7 1.5h4l2 6H9zM17 1.5h-4l-2 6h4z" fill="#3f7fd0"/>
      <circle cx="12" cy="14.5" r="7.5" fill="#f5c542" stroke="#8f620c"/>
      <path d="M12 9.5l1.5 3.2 3.5.4-2.6 2.4.7 3.5-3.1-1.7L8.9 19l.7-3.5L7 13.1l3.5-.4z" fill="#fffbe6" stroke="#8f620c" stroke-width=".6"/>`,
  },
  bolt: {
    name: "Fast Finisher",
    about: "For the quickest good work of the week.",
    weekly: true,
    art: html`<circle cx="12" cy="12" r="10" fill="#2f9aa8" stroke="#17565f"/>
      <path d="M13.5 3.5L6.5 13.5h4.5l-1 7 7.5-10.5h-4.7z" fill="#ffe066" stroke="#17565f" stroke-width=".7"/>`,
  },
});

export const Picture = ({ kind }) => html`<svg class="trophy" viewBox="0 0 24 24" aria-hidden="true">${TROPHIES[kind].art}</svg>`;
