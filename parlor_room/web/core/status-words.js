// The words of the page for the status strings of the server. The strings themselves stay as they are, because several
// programs and tests compare them: code compares `state.status`, and only what a person reads comes from here.

// An open question that has no card on this page. `stop` says whether a Stop that can be pressed is offered.
export function waitWords({ label }, stop = false) {
  return `${label} waits for an answer that this page cannot show.${stop ? " Stop says no and ends the turn." : ""}`;
}

const slowWords = ({ label }) => `Waiting for ${label}…`;

// The start of each status that has other words on the page. Some go on with a detail for the terminal.
const STATUS_WORDS = Object.entries({
  "A question is open in the terminal.": waitWords,
  // Codex has no terminal gate. Its adapter says this for a request without a card, such as one of a helper agent or of
  // a connector tool (codex_approvals.py). From a gate it is a dialog of the program itself.
  "Respond to the dialog in the terminal.": (session, stop) => session.provider === "codex" ? waitWords(session, stop)
    : `The program of ${session.label} shows a dialog of its own, such as a sign-in, a trust question or an update.`,
  "Terminal state is unknown.": ({ label }) => `The screen of ${label} cannot be read now. Nothing was sent.`,
  "Terminal status is slow.": slowWords,
  "Provider is slow.": slowWords,
  "Provider unavailable": ({ label }) => `${label} is unreachable.`,
  "View only.": () => "View only.",
  "Session moved.": ({ label }) => `${label} is not connected.`,
  "A picture is still in the box of the terminal.": () => "There is a picture in the agent's box.",
});

// The start of each status that the page shows in the server's own words.
const SERVER_WORDS = [
  "Connected", "Working", "The session is busy.", "Reconnecting", "Claude has a question open.", "Claude has a plan open.",
  "Terminal attached.", "Terminal unavailable.", "Browser input is off.", "The terminal has a draft.",
  "Codex unavailable", "Session unavailable", "Local session unavailable", "This Codex version is not supported yet.",
  "Remote host disconnected", "Waiting for remote session",
];

// What the page says for `status`. `session` has the `label` and the `provider` of the chat.
export function statusWords(status, session, stop = false) {
  // The sentence for a session that stays away starts with its name, and a name can hold any word.
  if (status?.includes("did not come back")) return status;
  const known = STATUS_WORDS.find(([start]) => status?.startsWith(start));
  if (known) return known[1](session, stop);
  if (SERVER_WORDS.some(start => status?.startsWith(start))) return status;
  return `The agent state is unknown.${status ? ` The server says: ${status}` : ""}`;
}
