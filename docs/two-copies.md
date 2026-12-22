# A second copy, to build on

Your everyday Parlor Room runs on, and beside it you run a copy that you change. Both can run for the same user on one
Linux computer. One setting keeps them apart. The commands are those of [Your first install](first-install.md).

## Make it

Fork the repository on GitHub. Clone your fork into a folder of its own, and branch from the version that you build on:

```sh
git clone -b release/v0.3 https://github.com/YOUR_NAME/parlor-room.git ~/parlor-next && cd ~/parlor-next
git switch -c my-change && git config core.hooksPath hooks
```

**Now the one setting. Run this line in every terminal that you use for the second copy:**

```sh
export PARLOR_ROOM_HOME=~/.config/parlor-next
./scripts/parlor-agent page --port 8455
```

From here, steps 3 to 8 of the first install work as they stand, with your port. The folder holds all of this copy: settings,
sign-ins, messages and a tmux server. Look at an agent with `./scripts/parlor-agent start NAME FOLDER`; plain `tmux ls` shows
only the everyday ones. Inside a tmux of yours, leave an agent with **Ctrl-b** two times and then **d**.

Run `page` and `link` yourself: version 0.3 gives a sign-in link to a person at a terminal, never to an agent.

If you forget the line, version 0.3 refuses to touch the folder of another clone, and prints the line. **Version 0.2 does
not refuse:** never run its `parlor-agent` from a second clone without the line.

## What the two still share

- **The browser.** Ports of one host name share the sign-in. So the second copy is at `http://localhost:8455`, and the
  everyday one stays at `http://127.0.0.1:8447`. On a phone, open the second one in a private tab or in another browser:
  otherwise each link signs you out of the other copy.
- **Agents: one agent belongs to one copy.** A wake says only "read the room", and the agent then reads the room of the copy
  that started it. Start new agents for the second copy. They can have the same names.
- **Your account.** The agents of both copies run as you, with one Claude Code sign-in and its limits.
- **Commands by hand.** `./parlor-room` does not read the setting. Give it the path of the configuration, and do not use
  `link --room` for the second copy: it uses the folder of the everyday one.

## Run the tests

```sh
PARLOR_NO_TERMS=1 python3 -m unittest discover -s tests
for t in tests/test_*.js; do node "$t" >/dev/null || echo "FAILED $t"; done
```

The first ends with `OK`; the second prints nothing. The tests use folders, ports and tmux servers of their own. Some need
Playwright. [AGENTS.md](../AGENTS.md#commands) has all checks, [CONTRIBUTING.md](../CONTRIBUTING.md) the rules.

## Throw it away

```sh
./scripts/parlor-agent remove && cd ~ && rm -rf ~/parlor-next
```

`remove` asks first, and ends only the page and the agents of the second copy. Push what you want to keep before that.
