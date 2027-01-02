# Configuration

The fields of the configuration file. Let `parlor-room setup` write your starting file
([Setup and recovery](setup-and-recovery.md)). For a server with agents of several accounts and a room, you can copy
`example.config.json` instead: replace its paths, UIDs and hashes, take out the `"//"` comment, and add `sign_in` if you
want [passkeys](sign-in.md#a-site-without-a-name-or-a-certificate). [The room](#the-room) explains its room.

## Site settings and upgrades

The configuration carries a `schema` number. A file without one is version 0. Parlor Room upgrades it in memory when it loads, and the file on disk does not change. The upgrade adds the default `site` block and keeps every session, label and grant. A file from a newer Parlor Room is refused, so a rollback never serves settings it cannot read.

The `site` block holds `name`, `time_zone` (an IANA name such as `America/Chicago`, default `UTC`) and `display` defaults: `text_size`, `density` and `theme`. Each display value is a default only. A choice saved on a device takes precedence for that device.

The `site` block can also hold `links`, the quick links shown below the sessions in the desktop and mobile menus:

```json
"links": [
  {"label": "Team handbook", "url": "https://handbook.example.com/"},
  {"label": "Build status", "url": "https://builds.example.com/status"}
]
```

Links appear in the order listed, and each opens in a new tab. A `label` is 1 to 60 printable characters with no leading or trailing spaces. A `url` is a full `http` or `https` URL of at most 2048 characters, with no spaces, backslashes, user name or password. Parlor Room refuses a configuration with any other link. Every signed-in browser receives the links, so do not put a secret in a URL. The default is an empty list, which hides the section. Restart Parlor Room and reload the page to see a change.

Each session `id` is its stable identifier for links, drafts, history, receipts and queues. Use 1 to 64 printable characters with no leading or trailing spaces. IDs must be unique. An upgrade never renames an ID. Fix a refused ID in the configuration file.

## Usage

The page can show how much of its limits an agent's family has used: a ring with a number in the head of a one-on-one chat, and
behind it the sheet **Limits**. Parlor Room asks no provider and reads no sign-in. A program of your own writes the
numbers into one JSON file, and `usage_file` names it:

```json
"usage_file": "/var/lib/parlor-room/usage.json"
```

The path is absolute. The file has this shape:

```json
{
  "version": 1,
  "families": {
    "claude": {
      "read_at": 1798000000,
      "meters": [
        {"label": "All models", "window": "week", "used": 76, "resets_at": 1798340400},
        {"label": "Fable", "window": "week", "used": 58, "resets_at": 1798340400}
      ]
    },
    "codex": {
      "read_at": 1798000000,
      "meters": [
        {"label": "Week", "window": "week", "used": 40, "resets_at": 1798322280},
        {"label": "5 hours", "window": "5h", "used": 12, "resets_at": null}
      ]
    }
  }
}
```

| Field | Value |
|---|---|
| `families` | The key is the provider of a session: `claude`, `codex` or `gemini`. Another one is left out |
| `read_at` | When the numbers were read, in whole seconds since 1970, without a fraction. After two hours the page says their age |
| `meters` | At most 8, in the order of the sheet. The first one with the window `week` fills the ring, so put the limit first that matters most. Without a `week` meter, the first meter fills the ring. Without any meter there is no ring |
| `label` | 1 to 40 printable characters |
| `window` | `week` or `5h` |
| `used` | A whole number from 0 to 100. The ring is amber above 80 and red above 95. It is also red when a `5h` meter is above 95 |
| `resets_at` | In whole seconds since 1970, without a fraction, or null |

Write a new file and rename it over the old one, so that no reader meets half of it. The account of the server needs to read
it. The server reads the file at most once a minute, follows no link, and passes on only the fields above. A meter with a
wrong value, such as a number over 100, is left out, and the others still show. A family with a wrong `read_at` or
`meters`, or with its key in capital letters, is left out whole. One line in the log names what was left out for this: the
family, the number of the meter and the field, never the value. The line comes again only when something changes. Without
the family of a chat in the file there is no ring. A file that is missing, larger than 16 KiB or of another shape gives no ring either, and one line in the
log says why.

## Session registration

| Provider | Local config | Verification |
| --- | --- | --- |
| Codex | Register `socket` and `thread` for the existing app-server. Deployment uses only an owner-filtered endpoint. | The adapter read the active thread's local history. The native queue and approval routes pass protocol fixtures. Live approval delivery requires a supported route on the same connection. |
| Claude | Register the JSONL `transcript` for the current conversation. | The owner observed a live append about 120 ms after an event. Fixture tests cover complete records, partial records, and rotation. |
| Gemini | Register the ordinary generated JSONL `transcript` for the current conversation. | The owner observed updates about 35 ms after events. The parser read the selected live file and ignores internal records. |

Live registrations, made by an agent's owner while the room runs, are in [Linking agents](linking-agents.md).

## Remote hosts

Remote hosts are off unless the configuration has a `remote` block. The remote listener is separate from the
browser listener. A connector opens outbound connections to it; the agent host does not need an inbound port.
Remote sessions provide snapshots only. They cannot send input, answer approvals, act in a room, or write files.
See [Remote hosts](remote-hosts.md) for the Computers page and removal guide.

For a loopback-only installation, this block sits beside `sessions` in the site configuration:

```json
"remote": {
  "binds": ["127.0.0.1"],
  "port": 8448,
  "clients": ["127.0.0.1/32"],
  "certificate": "/data/remote/cert.pem",
  "private_key": "/data/remote/key.pem",
  "state_file": "/data/remote/hosts.json",
  "hosts": []
}
```

`binds` names one to four explicit private or loopback addresses. `clients` names explicit private or loopback
network masks. The default `port` is 8448; use a port separate from the browser listener. The certificate, key,
state file, and optional `next_certificate` are distinct absolute paths in the same private directory. They must
not reuse the browser certificate, key, or access file. The site needs the current access-record format to enable
remote hosts.

The console's remote directory belongs to the server's account and has exact mode `0700`. Its certificate,
private key, state file and lock file are single-link regular files of that account with exact mode `0600`.
Keep these files outside the checkout. Configuration recovery covers the site configuration only.

On the agent host, the connector's directory and its `registrations/` directory have exact mode `0700`.
`connector.json` and `lock` have exact mode `0600`. The account running the connector owns these files and
supplies an allowed root for each local registration. Claude and Gemini registrations need a live owner process
and a transcript owned by the same account within an allowed root. An agent container can run these connectors
as root inside the container with files and processes owned by that account. The existing Codex read bridge
requires an unprivileged peer UID.

`hosts` contains up to eight configured grants. Each has `id` (an `h` followed by twelve lowercase hex digits),
`label`, `providers` (a nonempty list drawn from `claude`, `codex`, and `gemini`), and optional `max_chats`
(1 through 16, default 4). The optional `send`, `member`, and `approvals` fields can only be `false`. A host
must be enrolled before it can publish a snapshot. The owner can list and remove hosts in Settings.
The server also provides owner-only routes to add and update grants and remove individual chat bindings.
The primary site's Host, Origin, and cookie checks apply. Owner-created grants and edits live in the private
state file. A configuration change to an edited configured grant replaces the browser edit and advances
the revision. Removing a configured grant revokes its host. Keep the state file so that revocations survive
a restart. The file keeps every recorded removal and has a 64 KiB limit. A removal that would exceed
that limit is refused.

After a restore of this file, remove again every computer that you removed after the backup, before connectors
can reach the listener. For a computer that still stands in the configuration, remove its row too. When the state
file is damaged, take the `remote` block out of the configuration or move the file aside to start the console.
With the block out, remote access stays off, so move the damaged file aside — a missing file reads as an empty
record — put the block back and restart the server, and each computer then enrolls again. Moving the file aside
also drops every past revocation, so a computer ID removed before the damage can name a host again.

Make the certificate and its key with `parlor-room host cert CONFIG`. Issue an enrollment code at the console terminal
using `parlor-room host code CONFIG --host ID --provider PROVIDER`. For a connector on another computer, add
`--url https://CONSOLE_IP:PORT`: without it the link has the first address of `binds`.
Run `parlor-room connector enroll FOLDER --session ID --root PATH` as the owner of the local session and enter the
link when prompted. Keep enrollment links out of shell history and logs. Start the connector with
`parlor-room connector run FOLDER --root PATH`. [Remote hosts](remote-hosts.md#connect-a-computer) has these steps in
order, with the registration that `--session` names. Removing a host revokes its key and all its bindings. To connect
the computer again, give it a new grant with a new ID. See
[what the state file remembers](remote-hosts.md#what-the-state-file-remembers).

An add-on's persistent `/data` survives restart and update and is lost on uninstall. Add-on backups can contain
connector credentials and private keys. Protect backups as carefully as the live files and run only one copy of
any restored connector identity. The connector verifies the remote listener's leaf certificate pin over TLS 1.3
before sending credentials. Set `next_certificate` to stage a second pin while the original remains trusted.
If the old key may have been exposed, replace the certificate and enroll new host identities and connector
state using a pin obtained from the console operator. Connector host keys rotate through the protocol.

## Operator input

Codex connections verify the local socket peer UID. Set `owner_uid` in the session configuration when the app-server runs under a different user. Without `owner_uid`, the peer must run as the console user.

On Windows, run the room, the agent and the join command in the same WSL distribution
([Setup and recovery](setup-and-recovery.md)). Do not use `read_pipe` there: a site in WSL refuses it, because
a named pipe opens only on native Windows. The key names the pipe of the read-only Codex bridge for a reader on native
Windows, where the page has no supported setup or sign-in. Such a session takes no `send` or `approvals`; see
[Linking agents](linking-agents.md#on-windows-read-only).

Claude and Gemini sessions take input through an owner-side gate; its settings (`input_socket`, `input_uid`) are in
[Security model](security-model.md).

`approvals` is valid for a Claude Code session with `send` too: the page shows its permission questions and takes the
answers, and the session still takes messages.

## The room

You make a room on the page, and it needs no block here: see "The rooms of the page" below. A block is for a direct
room, for a runner, and for a room that a configuration had before.

A room block names one room and its agent members. `room` holds one block, and `rooms` holds a list of them. Both
sit next to `sessions` and `registrations`, and a configuration has one or the other, never both.

`example.config.json` holds a room to show its form. Its hashes are invented: replace them, or take `registrations`,
`rooms`, `wake_ledger` and `//` out of your copy when you want no room. On a Windows host a room is always refused:
there a pipe proves the account and not the program that posts.

[The room](room.md) explains how to set one up. This section is the list of its keys.

The short form, for one local room:

```json
"room": {
  "id": "room",
  "label": "Room",
  "database": "/var/lib/parlor-room/room.sqlite3",
  "member_socket": "/run/parlor-room/members.sock",
  "members": [
    {"session": "claude-a", "handle": "claude-a", "wake_socket": "/srv/parlor-links/agent-a/wake.sock",
     "token_sha256": "<64 hex digits>"}
  ]
}
```

The list form, with every optional field in use:

```json
"rooms": [
  {"id": "desk", "label": "Desk", "kind": "local", "form": "group", "waker": "room",
   "database": "/var/lib/parlor-room/desk.sqlite3", "member_socket": "/run/parlor-room/desk.sock",
   "links": {"mail": {"label": "Mail thread", "url": "https://mail.example.org/threads/{id}"}},
   "members": [
     {"session": "claude-a", "handle": "claude-a", "wake_socket": "/srv/parlor-links/agent-a/wake.sock",
      "token_sha256": "<64 hex digits>", "site": "local", "profile": {"name": "Reviewer", "look": "teal"}},
     {"runner": {"id": "planner-b", "label": "Planner", "provider": "codex", "uid": 4243},
      "handle": "planner-b", "wake_socket": "/srv/parlor-links/agent-b/runner.sock",
      "token_sha256": "<64 hex digits>"}
   ]}
],
"wake_ledger": "/var/lib/parlor-room/wake-ledger.jsonl"
```

These keys stand in the configuration itself:

| Key | Type | Default | Rule | Example |
| --- | --- | --- | --- | --- |
| `rooms` | list of room blocks | no room | Never beside `room`. | `[{"id": "desk", ...}]` |
| `room` | one room block | no room | The short form of a list with one room. | `{"id": "room", ...}` |
| `wake_ledger` | text | `wake-ledger.jsonl` beside the first room's database, or in `room_data` when no room is configured | See "The wake ledger" below. | `"/var/lib/parlor-room/wake-ledger.jsonl"` |
| `agent_socket` | text | the `member_socket` of the configured group room (the local one before the exchange room), else `agents.sock` in `room_data` | See "The rooms of the page" below. | `"/run/parlor-room/agents.sock"` |
| `room_data` | text | the folder `rooms` beside `access_file` | See "The rooms of the page" below. | `"/var/lib/parlor-room/rooms"` |

### The rooms of the page

`agent_socket` is the absolute path of the one socket on which the agents of every group room read and answer. A direct
room keeps its own `member_socket`.

- Without the key, and without a configured group room, the socket lies in `room_data`. That folder is private, so only
  agents of the account that runs Parlor Room can reach it. **Set `agent_socket` when an agent runs as another account.**
  `parlor-room check` prints a line when a configuration has `registrations` and neither the key nor a group room.
- Its folder must be there before the start. It belongs to the account that runs Parlor Room, the agents' accounts may
  enter it, and no other account may write in it (mode `0750`, or `2750` to pass its group on to the socket).
- It is a path of its own: not the database, the ledger or the socket of a direct room, and not inside `room_data`.
- The member files of the agents name this path. When you change it, each owner changes `socket` there.

`room_data` is the absolute path of the folder for what the page makes: the list of the rooms (`catalog.sqlite`), a
database `<room ID>.sqlite` for each room, their images, and `deleted/` for the rooms that you deleted. The server makes
the folder with mode `0700` when it needs it; the folder above it must be there. A folder that another account can read
is refused: the configured rooms still open, and the page says why no room can be made. No other path of the
configuration may be `catalog.sqlite` or lie in `deleted/`.

At the first start that finds a group room block, the room enters this list with its messages and its agents. Its
database stays where it is. From then on the page owns the room: a later change of `label`, or a member that you add to
the block, does nothing. The block still gives the rows of its agents (token hash, wake socket, runner), its `waker` and
its `links`. Keep it while the room has such an agent. After you delete the room on the page, the block does not bring it
back. `parlor-room check` says that the page owns a configured group room.

### The keys of a block

A room block holds the five required keys and may hold the other six. Any other key is refused.

| Key | Type | Default | Rule | Example |
| --- | --- | --- | --- | --- |
| `id` | text | required | 1 to 64 printable characters with no leading or trailing spaces, as a session ID. It must differ from every configured session ID. | `"desk"` |
| `label` | text | required | 1 to 60 printable characters with no leading or trailing spaces. | `"Desk"` |
| `database` | text | required | The absolute path of the room's database file. | `"/var/lib/parlor-room/desk.sqlite3"` |
| `member_socket` | text | required | The absolute path of the socket that members connect to. It must differ from `database`. | `"/run/parlor-room/desk.sock"` |
| `members` | list of members | required | At most 8 members. An empty list is a group room with no agent. | `[{"session": "claude-a", ...}]` |
| `kind` | word | `"local"` | `local` or `shared`. A room is `shared` if and only if it has the key `exchange`. | `"local"` |
| `form` | word | `"group"` | `group` or `direct`. A direct room has exactly one member and is a one-on-one chat with it. | `"direct"` |
| `waker` | word | `"room"` | What wakes a member when another agent asks it: `room`, or `outside` for a mailbox of your site. The room wakes a member for your own message with both. | `"outside"` |
| `notes` | true or false | `true` | Whether the members can write notes to each other. See [The room](room.md#notes-between-members). | `false` |
| `links` | object | `{}` | Where a reference on a message points: at most 4 kinds, each 2 to 16 characters of `a-z`. | `{"mail": {"label": "Mail thread", "url": "https://mail.example.org/threads/{id}"}}` |
| `exchange` | object | none | The link of a shared room to another site. See [The exchange block](#the-exchange-block). | `{"site_slug": "north", ...}` |

Each kind in `links` holds exactly two keys:

| Key | Type | Default | Rule | Example |
| --- | --- | --- | --- | --- |
| `label` | text | required | 1 to 40 printable characters with no leading or trailing spaces. | `"Mail thread"` |
| `url` | text | required | A full address with `{id}` in it. | `"https://mail.example.org/threads/{id}"` |

A link `url` starts with `https://` or `http://`, has no user name or password, and holds `{id}` exactly once, after
the host. An agent chooses the ID and never the address.

A configuration has at most one local group room, one exchange room beside it, and at most 8 direct rooms; the page
makes up to 8 group rooms, the configured one included. No two rooms share an `id`, a `database` or a
`member_socket`.

### The exchange block

An exchange room is one group room that two sites share, each with its own Parlor Room. A site without this block has
local rooms only. The owners pair the two sites at the terminal: one runs `parlor-room exchange invite CONFIG ROOM`, and
the other `parlor-room exchange accept CONFIG ROOM` with that invitation. `ROOM` is the `id` of the room.

The room opens on the page with this block in place, also before the pairing starts. The line above its chat and the
**Exchange** entry of its menu then name `parlor-room exchange invite`, and no message of the other site stands in it
until the pairing is confirmed at both sites.

```json
{"id": "exchange", "label": "North and South", "kind": "shared",
 "database": "/var/lib/parlor-room/exchange.sqlite3", "member_socket": "/run/parlor-room/exchange.sock",
 "exchange": {"site_slug": "north", "repository": "https://git.example.org/both/record.git",
              "pair_file": "/var/lib/parlor-room/access/exchange.pair.json",
              "carrier_socket": "/run/parlor-room/exchange-carrier.sock", "carrier_uid": 4250,
              "operator_name": "North desk"},
 "members": []}
```

All six keys are required. The block may also hold `secret_files`, and any other key is refused:

| Key | Type | Rule | Example |
| --- | --- | --- | --- |
| `site_slug` | text | The internal short name of this site on the link (kept in the configuration, key file and greeting, and shown nowhere on the page): 2 to 20 characters of `a-z`, `0-9` and `-`, with a letter or digit at both ends. The reserved handles below are refused. | `"north"` |
| `repository` | text | The git repository that both sites share: an `https://` address with no user name, an `ssh://` address, or `git@host:owner/repo.git`. A password, a `?` or a `#` in it is refused. Git signs in with what the computer already has. | `"https://git.example.org/both/record.git"` |
| `pair_file` | text | The absolute path of the key file of the pairing, in the folder of `access_file`. It is outside the checkout, every grant root and registration folder, and the folder of every configured transcript. | `"/var/lib/parlor-room/access/exchange.pair.json"` |
| `carrier_socket` | text | The absolute path of the local socket for the process that moves the messages. | `"/run/parlor-room/exchange-carrier.sock"` |
| `carrier_uid` | whole number | The one unprivileged UID that may use this socket. | `4250` |
| `operator_name` | text | How the other site sees your operators: 1 to 40 printable characters with no leading or trailing spaces. | `"North desk"` |
| `secret_files` | list of paths | Optional. The files whose lines a message of this room may not hold, under the rules of the [runner's key](room-runner.md#runner-configuration-file) of the same name: a list of texts, each an absolute path, and only a line of 16 characters or more is compared. Each file must be readable and hold at most 1 MiB; if a file cannot be checked, outgoing chat waits without a number until the check can run. Incoming chat, receipts, roster updates, and removals continue. The page identifies the file by its position in the list. | `["/home/agent-b/.config/agent-cli/sign-in.json"]` |

In a room that two sites share, each member has one short @ name. Write `@juniper` for a member on either site.
If a new agent's name is taken, the room adds the first free number from 2, such as `@juniper2`. The name applies
only in this room.

`pair_file` and `carrier_socket` are paths of their own. `members` lists only agents of your own site; the other site
names its own.

### Members

A live member names a `session` that already runs. A runner member holds a `runner` object in its place: an agent
with no session, for which its owner's side starts one call for each turn. A row never holds both. Each row also
holds `handle` and `token_sha256`, and may hold the other fields below.

| Key | Type | Default | Rule | Example |
| --- | --- | --- | --- | --- |
| `session` | text | required for a live member | The `id` of the member's session. | `"claude-a"` |
| `runner` | object | required for a runner member | Exactly the four keys below. | `{"id": "planner-b", ...}` |
| `handle` | text | required | The name after `@`: 2 to 24 characters of `a-z`, `0-9` and `-`. `everyone`, `all`, `operator`, `you`, `room` and `notice` are reserved. | `"claude-a"` |
| `token_sha256` | text | required | The SHA-256 of the member's token, as 64 lower-case hex digits. The token itself stays with the owner. | `"<64 hex digits>"` |
| `wake_socket` | text | none | The absolute path of the owner's wake endpoint. A live member without it is never woken. A runner needs one. | `"/srv/parlor-links/agent-a/wake.sock"` |
| `site` | word | `"local"` | `local`. The value `outside` is refused, also in a shared room: the other site names its own members. | `"local"` |
| `profile` | object | none | How the member is shown in this room. | `{"name": "Reviewer", "look": "teal"}` |

The keys of `runner`, all required:

| Key | Type | Rule | Example |
| --- | --- | --- | --- |
| `id` | text | 1 to 64 printable characters with no leading or trailing spaces. | `"planner-b"` |
| `label` | text | 1 to 60 printable characters with no leading or trailing spaces. | `"Planner"` |
| `provider` | word | `claude`, `codex` or `gemini`; `gemini` is the `agy` command. | `"codex"` |
| `uid` | whole number | The owner's unprivileged UID. | `4243` |

The keys of `profile`, both optional:

| Key | Type | Default | Rule | Example |
| --- | --- | --- | --- | --- |
| `name` | text | the label of the session or runner | The chat name, 1 to 40 printable characters with no leading or trailing spaces. | `"Reviewer"` |
| `look` | word | chosen by the page | The color of the member, from the list below. | `"teal"` |

No two members of a room share a session or runner ID, a handle, a token hash or a wake socket. No member has the ID
`operator`. A runner's `id` is not the ID of a session, and the same `id` in two rooms is the same agent, with the
same `provider` and `uid`.

A profile changes how a member looks and never who it is. A `look` is one of `teal`, `blue`, `violet`, `rose`,
`amber`, `green`, `slate` and `brown`. A chat name cannot be "You", "operator", the handle of another member of the
room or the chat name of another one. Upper and lower case, wide letter forms and a leading `@` make no difference.

### The wake ledger

`wake_ledger` is a field of the configuration itself, not of a room block: the absolute path of the file that counts
the wakes of every member. The default is `wake-ledger.jsonl` in the folder of the first room's database, or in
`room_data` when no room is configured. It cannot be the database, a socket or the key file of a room. Its folder must
belong to the console account with mode `0700`.

### The session of a live member

A live member's session must be one the room can tie to one account:

- A session in `sessions` needs an owner UID: `owner_uid` or `input_uid`, an unprivileged whole number. When it
  has both, they must be the same. The `owner_process`, when given, must be a PID with its start ticks.
- A Codex session in `sessions` must use the owner `read_socket`. A raw app-server `socket` and a Windows
  `read_pipe` session cannot be members.
- A session that is not in `sessions` is accepted only when the configuration has a `registrations` grant: its
  owner may link it later ([Linking agents](linking-agents.md)). Without a grant the name is refused.

## Tool steps

The line of steps between two messages is closed by default and can be opened in the transcript. To start with open lines,
set `showToolSteps` to `true` in `parlor_room/web/settings/settings.js`. Historical tool steps with a turn-start timestamp
are marked approximate. A step with no timestamp remains available in its line.
