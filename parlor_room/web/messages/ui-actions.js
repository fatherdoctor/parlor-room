// What the button of a code block does: copy the code.
export function copyReply(button, text, target) {
  const done = () => {
    button.dataset.done = "true";
    setTimeout(() => delete button.dataset.done, 1500);
  };
  const selectInstead = () => {
    // Select only the requested text when clipboard access is unavailable or refused.
    const range = document.createRange();
    range.selectNodeContents(target);
    getSelection().removeAllRanges();
    getSelection().addRange(range);
  };
  if (!navigator.clipboard) return selectInstead();
  navigator.clipboard.writeText(text).then(done, selectInstead);
}
