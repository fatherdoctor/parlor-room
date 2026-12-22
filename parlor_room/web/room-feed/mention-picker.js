// The mention picker and the line that says what a message will do (room design, section 9.3). They draw nothing yet.

// MentionPicker({ viewId, text, field }), in the slot `composer-extra:room`. ComposerBox gives the props: the ID of the
// room, the draft, and a ref to the text field. It draws `ul.picker`.
export function MentionPicker() {
  return null;
}

// SendPreview({ text, snapshot }), inside `.send-line` while Send has nothing else to say. It draws text only.
export function SendPreview() {
  return null;
}
