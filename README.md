# Parlor Room

**New here? Start with [Your first install](docs/first-install.md):** from nothing to an agent that answers on your phone,
and a team chat with two agents.

Follow and talk to the coding agents you already have running (Claude Code, Codex and Gemini CLI) from one
page in your browser, on your phone or at your desk.

You start an agent in a terminal, step away, and it finishes a turn or stops to wait for you. Parlor Room lets you
read along and reply from wherever you are. It doesn't start a second agent or hand your terminal to a web page:
the session stays exactly where you started it. Parlor Room watches the conversation and, only if the session's
owner turns it on, passes your messages in.

**Status:** early (v0.2). It runs on one machine, and loopback is the setup we support today.

## Quick start

You need Python 3.11 or newer. There is nothing else to install.

```sh
mkdir -p ~/.config/parlor-room
./parlor-room setup ~/.config/parlor-room/config.json
./parlor-room serve ~/.config/parlor-room/config.json
```

`setup` writes a starter configuration that listens on `127.0.0.1:8447`. Leave `serve` running, and in a
second terminal ask for a sign-in link:

```sh
./parlor-room key ~/.config/parlor-room/config.json http://127.0.0.1:8447
```

Open the link it prints. It works once, so keep it out of chat logs and shell history. The page shows your site
name and **Add an agent**, because no sessions are registered yet.

Keep the configuration outside this folder: it points at your access file, and later at your transcripts.

### On Windows

The room itself needs Linux or WSL: its access and gate modules use file locks that only Unix systems have. On Windows
itself, the named-pipe modules and the read-only Codex link run. The link shows one Codex conversation and cannot
write to it; [Linking agents](docs/linking-agents.md) says how to start it.

## What you get

- Every registered session in one list, updated live, on a phone or a desktop.
- Messages rendered as Markdown, with copy that keeps the original text.
- Replies that wait for a receipt, so you know whether the agent actually got your message.
- Send at any time, also while an agent works: the message goes to it at once, and nothing waits in a queue of ours.
- A one-time link per device instead of a password, and one command to revoke them all.
- Light and dark themes and a text size, remembered per device.
- One Python process with no outside packages, no outside assets and no calls to any outside service.

## Add an agent

Parlor Room never starts an agent; you start it the way you always do. Then tell the room about it, in one of two
ways:

1. **In the configuration file.** Add a row to `sessions` (a Claude or Gemini session names its transcript file;
   a Codex session names its app-server), run `./parlor-room check` on the file, and restart `serve`.
2. **Live, from the agent's own account.** Give that account a grant in the configuration once. After that it runs
   `parlor-room link ...` whenever it starts a session, and the room picks it up with no restart.

A new session shows up read-only. Sending from the browser stays off until the session's owner sets up an input
gate and turns it on. [Linking agents](docs/linking-agents.md) has both ways in full.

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

Each browser gets in with its own one-time link. Resetting access cancels every link and cookie at once.

## Documentation

- [Your first install](docs/first-install.md): every command from the clone to a team chat, with what you see after each.
- [A second copy, to build on](docs/two-copies.md): your own version beside the everyday one, on one computer.
- [Setup and recovery](docs/setup-and-recovery.md): starting the room, browser access, fixing a configuration
  that won't load, and what to check before you serve beyond loopback.
- [Configuration](docs/configuration.md): site settings, session rows and upgrades.
- [Linking agents](docs/linking-agents.md): live registration, the Codex endpoint and the terminal gate.
- [Using the page](docs/using-the-page.md): sending, themes, text size and message display.
- [Security model](docs/security-model.md): what the room checks before it reads or sends anything.

## Roadmap

[ROADMAP.md](ROADMAP.md) lists each planned version and what it adds.

## Contributing

Issues and pull requests are welcome. [CONTRIBUTING.md](CONTRIBUTING.md) explains how work is planned and how to
propose a change.

## License

Parlor Room is under the [MIT License](LICENSE). A contribution is under the same license. It borrows patterns from
an MIT-licensed project; [NOTICE](NOTICE) has that license and its copyright lines.
