// A whole-room turn in the page (room design, section 6.6). Nothing is drawn yet.

// The entries for the menu button below the text. menu.js says what an entry holds.
export const entries = [];

// TurnStrip({ turn, members, roomId }), under the message that started the turn. It draws `ol.turn` with one
// `li[data-state]` for each step.
export function TurnStrip() {
  return null;
}

// TurnTitle({ turn, members, roomId }), in `.room-strip`: the title of a running turn.
export function TurnTitle() {
  return null;
}

// StopTurn({ turn, member, roomId }), at the end of `.activity-bar`: the button `.stop`. While a whole-room turn runs it
// says "Stop turn"; with no turn (`turn` is null) it says "Stop" and stops `member`, the one that works.
export function StopTurn() {
  return null;
}
