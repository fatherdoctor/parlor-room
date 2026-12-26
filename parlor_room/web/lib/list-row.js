// What stands in the chat list for the button of a row: the button itself, or the frame that holds it with the trophies of
// the agent beside its name (trophies/shelf.js). A button cannot hold other buttons.
export const rowFrame = button => button.closest(".session-row") ?? button;
