# A late picture leaves the Claude box, and a single show call is not refused

- **#896** A picture that Claude Code draws in the input box after its send gave up no longer goes out with the next
  message. The send looks for it until its time limit and clears it. A picture that comes even later is cleared by the
  next send, with text or with pictures. A box that holds anything else stays as it is, and a draft that was put aside
  waits until the box is free.
- **#903** `parlor-room show` in a Claude session looks for its own call for up to two seconds, because Claude Code can
  write that record a moment after the command starts. One call alone no longer gets "Run it alone" for it. When the
  record does not come, the answer says that the call is not in the chat yet.
