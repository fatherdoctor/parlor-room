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

// The formal name of a member: the one of the chat list, else the label of the configuration, else its ID. The name in a
// room is another one (`memberName`), and a member that has no row of the chat list has no `list_name`.
export function formalName(member) {
  return text(member?.list_name) ?? text(member?.label) ?? member?.id ?? "";
}

// A room of the chat list, and one that stands for its one agent.
const isRoom = entry => entry?.kind === "room";
const isDirect = entry => isRoom(entry) && entry.form === "direct";
// The members of one room as the list draws them: the open room speaks from its stream, which is newer than the list.
const listed = (entry, live) => (live?.id === entry.id ? live.members : entry.members) ?? [];

// The face and the color of every agent of the chat list, by the ID of the agent: { id, label, profile: { name, look,
// face }, face, color }. Every unique agent is collected once (group rooms first, then direct rooms, then other sessions)
// and faces/colors are worked out in a single pass so menu and rooms always agree and no two members of one room get the
// same standard face. `live` is { id, members } of the open room, and `person` the face that the person chose.
export function agentLooks(entries, look, live = null, person = null) {
  const seen = new Map();
  const collect = (id, row) => {
    if (typeof id === "string" && !seen.has(id)) seen.set(id, { id, role: "agent", ...row });
  };
  for (const room of entries.filter(isRoom).sort((first, next) => isDirect(first) - isDirect(next))) {
    for (const { id, name, look: color, face } of listed(room, live)) {
      collect(id, { name, color: word(color), face: word(face) });
    }
  }
  for (const entry of entries) {
    if (!isRoom(entry)) collect(entry.id, { name: null, color: word(entry.given?.look), face: word(entry.given?.face) });
  }
  const everybody = [...seen.values()];
  const words = faceWords(everybody, look, person);
  const colors = colorWords(everybody);
  const found = new Map();
  for (const { id, name, color, face } of everybody) {
    found.set(id, { id, label: id, profile: { name: text(name), look: color ?? null, face: face ?? null },
      face: words.get(id), color: colors.get(id) });
  }
  return { found };
}

// The roster with the `face` and the `color` of each member as words for the look. Every place that shows a member takes
// both from here, so that they agree.
export function useMembers(snapshot) {
  const look = useStore(currentLook);
  const { profile: own } = usePerson();
  const entries = useStore(state => state.sessions) ?? [];
  const members = roster(snapshot);
  const mutes = Array.isArray(snapshot?.mute?.members) ? snapshot.mute.members : [];
  // One agent has one face in every room and in the chat list, so every member takes what the list works out for it. The
  // open room names its row of the list in `snapshot.room.id`, and speaks for it with the members of this snapshot.
  const open = snapshot?.room?.id ?? null;
  const live = open && entries.some(entry => entry.id === open)
    ? { id: open, members: members.map(({ id, profile }) => ({ id, role: "agent", name: profile?.name, look: profile?.look, face: profile?.face })) }
    : null;
  const found = live ? agentLooks(entries, look, live, own.face).found : new Map();
  const faces = faceWords(members.map(({ id, role, profile }) => ({ id, role, face: word(profile?.face) })), look, own.face);
  const colors = colorWords(members.map(({ id, role, profile }) => ({ id, role, color: word(profile?.look) })));
  // An older server, and the snapshot of a viewer, say nothing of it.
  const sleepers = Array.isArray(snapshot?.automation?.asleep) ? snapshot.automation.asleep : [];
  return members.map(member => {
    // The list has the word for an agent that it knows; the room's own rule is the fallback for the others.
    const agent = found.get(member.id);
    const muted = member.muted === true || mutes.includes(member.id);
    return {
      ...member, face: agent?.face ?? faces.get(member.id), color: agent?.color ?? colors.get(member.id), muted,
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
