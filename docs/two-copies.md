# A second copy, to build on

Your everyday Parlor Room runs on, and beside it, for the same user on the same Linux computer, a copy that you change. One
setting keeps them apart. The commands are those of [Your first ten minutes](first-ten-minutes.md).

Fork the repository on GitHub, clone your fork into a folder of its own, and branch from the version that you build on:
```sh
git clone -b release/v0.5 https://github.com/YOUR_NAME/parlor-room.git ~/parlor-next && cd ~/parlor-next
git switch -c my-change && git config core.hooksPath hooks
```

**The one setting is the first line here. Run it in every terminal that you use for the second copy:**

```sh
export PARLOR_ROOM_HOME=~/.config/parlor-next
./parlor-room setup
```

Keep the everyday copy running meanwhile: setup takes the first free port from 8447 through 8457, so the second copy gets
one of its own. Answer `n` for each agent that belongs to the everyday copy.

- **Without the line, the commands work on your everyday copy.**
- **Use the path of the second copy.** In a new terminal `parlor-room` is the everyday program, also in the commands that
  the page shows. To start an agent, run `~/parlor-next/parlor-room start-agent claude` in its work folder.
- **Run `setup` and `key` yourself.** A sign-in link goes to a person at a terminal, never to an agent.
- **The second copy has no user service.** After a restart of the computer, run `./parlor-room serve`.

## What to know about the two

- **The browser.** Ports of one host name share the sign-in, and both copies use `parlor.localhost`. Open the second copy in
  a private window or in another browser: otherwise each sign-in ends the one of the other copy in that browser.
- **One agent belongs to one copy.** A wake says only "read the room", and the agent reads the room of the copy that started
  it. Start new agents for the second copy, in folders where no agent of the everyday copy runs.
- **Commands by hand follow the setting,** also `link --room` and `member`. The configuration is
  `$PARLOR_ROOM_HOME/site.json`, so `./parlor-room check` needs no path. Only a copy that the older `./scripts/parlor-agent`
  made has `config.json` in its place: give `check` and `serve` that path.

## Run the tests

```sh
PARLOR_NO_TERMS=1 python3 -m unittest discover -s tests
for t in tests/test_*.js; do node "$t" >/dev/null || echo "FAILED $t"; done
```

The first ends with `OK`; the second prints nothing. The browser tests among them need Playwright. Both kinds ran beside an
everyday copy in the same home folder, and its files, agents and page stayed as they were. Chromium makes
`~/.local/share/pki` there. [AGENTS.md](../AGENTS.md#commands) has all checks, [CONTRIBUTING.md](../CONTRIBUTING.md) the rules.

## Throw it away

Push what you want to keep. In a terminal with the setting, run `./parlor-room leave` once for each agent of the second copy,
and end those agents. Then stop its server and delete its two folders. The first line ends a server that `setup` started; use
Ctrl-C for one that you started with `serve`:

```sh
pkill -f "parlor_room serve $PARLOR_ROOM_HOME/site.json"
cd ~ && rm -rf ~/parlor-next ~/.config/parlor-next
```
