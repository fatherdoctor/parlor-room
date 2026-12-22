// The members of a room and how every part of the view shows one: the name, the face, the color and the states.
import { useStore } from "../core/store.js";
import { colorWords, currentLook, faceWords } from "../looks.js";
import { html } from "../vendor/preact-htm.js";

export const text = value => typeof value === "string" && value.trim() ? value : null;
// A color or a face is a word for the look. Anything else never reaches the markup.
const word = value => typeof value === "string" && /^[a-z]{2,16}$/.test(value) ? value : undefined;

export function roster(snapshot) {
  return Array.isArray(snapshot?.members) ? snapshot.members.filter(member => typeof member?.id === "string") : [];
}

export function memberName(member) {
  return text(member.profile?.name) ?? text(member.label) ?? text(member.handle) ?? member.id;
}

// The roster with the `face` and the `color` of each member as words for the look. Every place that shows a member takes
// both from here, so that they agree.
export function useMembers(snapshot) {
  const look = useStore(currentLook);
  const members = roster(snapshot);
  const faces = faceWords(members.map(({ id, role, profile }) => ({ id, role, face: word(profile?.face) })), look);
  const colors = colorWords(members.map(({ id, role, profile }) => ({ id, role, color: word(profile?.look) })));
  return members.map(member => ({ ...member, face: faces.get(member.id), color: colors.get(member.id) }));
}

export function providerName(member) {
  const name = text(member.provider);
  return name && name[0].toUpperCase() + name.slice(1);
}

export function providerWords(member) {
  const name = providerName(member);
  return name ? `${name} agent` : "Agent";
}

// The person who runs the room is not in the roster.
export function peopleWords(count) {
  return `1 person · ${count} ${count === 1 ? "agent" : "agents"}`;
}

export function Face({ member }) {
  return html`<span class="face" data-face=${member?.face ?? "blank"} data-color=${member?.color} aria-hidden="true"></span>`;
}

// The members that work now: a runner whose call runs, and the member whose step of a whole-room turn is asking. A step
// that still waits for its wake is not work.
export function workingMembers(snapshot, feed) {
  const working = new Set(roster(snapshot).filter(member => member.running === true).map(member => member.id));
  const { turn } = snapshot;
  if (turn?.state === "running" && Array.isArray(turn.steps)) {
    const asked = feed?.messages.find(item => item.seq === turn.seq);
    for (const step of turn.steps) {
      const waits = feed?.receipts[asked?.id]?.[step.member]?.word === "waiting";
      if (step.state === "working" || (step.state === "asking" && !waits)) working.add(step.member);
    }
  }
  return working;
}

const STATES = {
  offline: ["○", "Offline"], paused: ["‖", "Paused"], muted: ["⊘", "Muted"], working: ["…", "Working"],
  active: ["●", "Active"], still_working: ["⊘", "Muted, still working"],
};

// Each state is an attribute for the look and, always, a sign and a word in the text.
export function memberStates(member, working) {
  const states = ["offline", "paused", "muted", "working"].filter(state => ({
    offline: member.state === "offline", paused: member.paused === true, muted: member.muted === true, working,
  })[state]);
  // A mute stops the next wake and not the work that runs, so the two are one state in words.
  if (working && member.muted === true) states.splice(-2, 2, "still_working");
  return states.length ? states : ["active"];
}

export function StateWords({ states }) {
  return states.map(state => html`<span class="state" data-state=${state} key=${state}>
    <span class="sign" aria-hidden="true">${STATES[state][0]}</span> <span class="word">${STATES[state][1]}</span>
  </span>`);
}

export function MemberCard({ member, working }) {
  const facts = [
    ["Handle", text(member.handle) ? `@${member.handle}` : "None"],
    ["Provider", providerName(member) ?? "Not reported"],
    ["Model", text(member.model) ?? "Not reported"],
    ["Kind", member.kind === "runner" ? "Per-turn runner" : "Live session"],
    ["Label", text(member.label) ?? "None"],
  ];
  return html`
    <div class="member-card" data-color=${member.color}>
      <${Face} member=${member} />
      <dl class="facts">
        ${facts.map(([name, value]) => html`<dt>${name}</dt><dd>${value}</dd>`)}
        <dt>State</dt><dd><${StateWords} states=${memberStates(member, working)} /></dd>
      </dl>
    </div>
  `;
}
