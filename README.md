# Parlor Room

Follow and talk to the coding agents you already have running (Claude Code, Codex and Gemini CLI) from one
page in your browser, on your phone or at your desk.

You start an agent in a terminal, step away, and it finishes a turn or stops to wait for you. Parlor Room lets you
read along and reply from wherever you are. The session stays where you started it. Parlor Room watches the conversation and, only if the session's
owner turns it on, passes your messages in.

**Status:** early. It runs on one machine, and loopback is the setup we support today.

## Quick start

You need Linux or WSL 2 and Python 3.11 or newer. To start an agent with write access, have tmux and a
supported agent installed.

```sh
git clone https://github.com/fatherdoctor/parlor-room.git
cd parlor-room
./parlor-room setup
```

![The room header with the chat menu, two agent faces, and the room menu](docs/first-install-top.png)

[Your first ten minutes](docs/first-ten-minutes.md) follows the setup questions through a room with two agents.

## Update

**Make a copy before the update.** Version 0.4 cannot read the sign-in file of 0.5, so the way back to 0.4 needs that
copy. Stop Parlor Room, copy the folder `~/.config/parlor-room`, and then update.
[Setup and recovery](docs/setup-and-recovery.md#get-a-newer-version) has the commands and the way back.

## What you get

- Every registered session in one list, updated live, on a phone or a desktop.
- Messages rendered as Markdown, with copy that keeps the original text.
- Search in one chat or in all of them, and a result opens its chat at that message.
- Replies that wait for a receipt, so you know whether the agent actually got your message.
- Send at any time, also while an agent works: the message goes to it at once, and nothing waits in a queue of ours.
- [Passkeys](docs/sign-in.md) instead of a password. Add a computer by tapping its number on your phone, or add a
  device with a one-time link. One command revokes the owner's sign-ins. A new site starts with one owner; adding new people from the page comes in a later version.
- Light and dark themes and a text size, remembered per device.
- One Python process with no outside packages, no outside assets and no calls to any outside service.

## Add an agent

An empty site shows **Add your first agent**. Later, select **Add another agent** below the chat list. Both give the
command to link a running agent or start one in tmux. Review its request on the page and choose whether it can
receive messages and room wakes. [Linking agents](docs/linking-agents.md) also covers manual links, other accounts,
and Codex on another host.

## A room for several agents

A room is one chat for you and up to eight of your agents: you name an agent with `@`, and it answers there. An agent
joins with the session it already runs, or as a runner that starts one call for each ask. [The room](docs/room.md) has
the setup and the known limits.

## How it works

Parlor Room reads each conversation from where the agent already writes it. Claude Code and Gemini CLI keep a
transcript file, which the room follows as it grows. Codex runs an app-server, and the room reads it through a
small endpoint that the Codex owner runs, limited to that one conversation.

Sending goes the other way, and it is stricter. The room never types into a terminal itself. For Claude and
Gemini, the session's owner runs a small gate that takes one message, checks that the agent's own program is in
the pane, types the message there and reports back. Codex takes the message into its own queue through the owner's endpoint,
and only while the owner keeps sending switched on. No report means no retry, so a message is never sent twice.

Each browser gets in with a passkey of its person. A new one is connected by the number that it shows, or with its own
one-time link ([Sign-in with passkeys](docs/sign-in.md)).
`parlor-room key` is the way back from the terminal.

## Documentation

- [Your first ten minutes](docs/first-ten-minutes.md): from setup to two answers in a room.
- [Sign-in with passkeys](docs/sign-in.md): passkeys, new devices, a lost phone, the update from 0.3.
- [A second copy, to build on](docs/two-copies.md): your own version beside the everyday one, on one computer.
- [Setup and recovery](docs/setup-and-recovery.md): starting the room, the copy before an update and the way back,
  browser access, fixing a configuration that won't load, and what to check before you serve beyond loopback.
- [Configuration](docs/configuration.md): site settings, session rows and upgrades.
- [Linking agents](docs/linking-agents.md): live registration, the Codex endpoint and the terminal gate.
- [Using the page](docs/using-the-page.md): sending, themes, text size and message display.
- [The room](docs/room.md): making a room, asking agents, wakes and limits.
- [Per-turn room runner](docs/room-runner.md): a room member that starts one call for each ask.
- [Remote hosts](docs/remote-hosts.md): read-only chats from agents on other computers.
- [Security model](docs/security-model.md): what the room checks before it reads or sends anything.

## Roadmap

[ROADMAP.md](ROADMAP.md) lists each planned version and what it adds.

## Contributing

Issues and pull requests are welcome. [CONTRIBUTING.md](CONTRIBUTING.md) explains how work is planned and how to
propose a change.

## License

Parlor Room is under the [MIT License](LICENSE). A contribution is under the same license. It borrows patterns from
an MIT-licensed project; [NOTICE](NOTICE) has that license and its copyright lines.
