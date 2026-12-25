// The members of a room and how every part of the view shows one: the name, the face, the color and the states.
import { useStore } from "../core/store.js";
import { colorWords, currentLook, faceWords } from "../looks.js";
import { usePerson } from "../settings/person.js";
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
  const { profile: own } = usePerson();
  const members = roster(snapshot);
  const mutes = Array.isArray(snapshot?.mute?.members) ? snapshot.mute.members : [];
  const faces = faceWords(members.map(({ id, role, profile }) => ({ id, role, face: word(profile?.face) })), look, own.face);
  const colors = colorWords(members.map(({ id, role, profile }) => ({ id, role, color: word(profile?.look) })));
  // An older server, and the snapshot of a viewer, say nothing of it.
  const sleepers = Array.isArray(snapshot?.automation?.asleep) ? snapshot.automation.asleep : [];
  return members.map(member => {
    const muted = member.muted === true || mutes.includes(member.id);
    return {
      ...member, face: faces.get(member.id), color: colors.get(member.id), muted,
      // Offline and muted say enough: each keeps its word alone.
      asleep: sleepers.includes(member.id) && !muted && member.state !== "offline",
    };
  });
}

// The member as the list of the members and the menu of a face show it: there, and not at a message, `providerWords` also
// says what an agent that sleeps needs.
export const withSleepLine = member => member.asleep
  ? { ...member, sleepLine: "asleep: its owner has to turn its wake on" } : member;

export function providerWords(member) {
  const name = text(member.provider);
  const words = name ? `${name[0].toUpperCase()}${name.slice(1)} agent` : "Agent";
  return member.sleepLine ? `${words} · ${member.sleepLine}` : words;
}

// The list says only the agents. People are named when there are more than one (the server does not count them yet).
export const agentsWords = count => `${count} ${count === 1 ? "agent" : "agents"}`;

// The person who runs the room is not in the roster.
export function peopleWords(count) {
  return `1 person · ${count} ${count === 1 ? "agent" : "agents"}`;
}

const isAway = member => member.state === "offline" || member.paused === true || member.muted === true
  || member.asleep === true;

// The state of a member in words, for a screen reader. `running` says that the session of the member works now.
export const stateWords = member => [member.state === "offline" && "offline", member.paused === true && "paused",
  member.muted === true && "muted", member.asleep === true && "asleep", member.running === true && "busy"].filter(Boolean).map(word => `, ${word}`).join("");

// The name is the button. The face beside it is a larger place to press it, and a face that shows a sign can lie above the
// row, so it passes the press on itself.
export function pressName(event) {
  event.currentTarget.parentNode.querySelector("button.name").click();
}

// `state` draws the state of the member too: `data-busy` and `data-away` are for the look. The words stand beside the face.
export function Face({ member, state = false, onClick }) {
  return html`<span class="face" data-face=${member?.face ?? "blank"} data-color=${member?.color}
    data-busy=${state && member.running === true ? "true" : undefined}
    data-away=${state && isAway(member) ? "true" : undefined} aria-hidden="true" onClick=${onClick}></span>`;
}
