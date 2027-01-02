# A late picture stays out of the Claude box, and a single show call is not refused

- **#896** A picture for Claude Code goes with the words of the message, by the name of its file. It is no longer put into the
  input box, so a picture that the terminal draws late cannot go out with the next message.
- **#903** `parlor-room show` in a Claude session looks for its own call for up to two seconds, because Claude Code can
  write that record a moment after the command starts. One call alone no longer gets "Run it alone" for it. When the
  record does not come, the answer says that the call is not in the chat yet.
