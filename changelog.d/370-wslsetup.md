# Setup says what must run for the page to be there after a restart, also on WSL

- **#1012** `parlor-room setup` and `parlor-room join` say what a restart needs. The `@reboot` line works only when
  cron is installed and starts with the Linux system, and a page with no user service needs its terminal open. On WSL
  both commands add that Windows does not start the distribution: open a terminal of the same one, and run
  `parlor-room doctor`.
- **#909** The Windows parts of `docs/linking-agents.md` and `docs/configuration.md` point to WSL for the room and the
  agents. They no longer tell you to set `read_pipe` in a site on WSL, which refuses a Windows named pipe.
- **#910** The Windows Codex bridge refuses a socket path that is too long when it starts, and says how many bytes fit.
  When Windows does not create its pipe, it says what to do, also when another copy may hold the name.
