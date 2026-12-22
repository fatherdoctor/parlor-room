# Configuration

The fields of the configuration file. Start from `example.config.json`, or let `parlor-room setup` write one
([Setup and recovery](setup-and-recovery.md)).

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

## Session registration

| Provider | Local config | Verification |
| --- | --- | --- |
| Codex | Register `socket` and `thread` for the existing app-server. Deployment uses only an owner-filtered endpoint. | The adapter read the active thread's local history. The native queue and approval routes pass protocol fixtures. Live approval delivery requires a supported route on the same connection. |
| Claude | Register the JSONL `transcript` for the current conversation. | The owner observed a live append about 120 ms after an event. Fixture tests cover complete records, partial records, and rotation. |
| Gemini | Register the ordinary generated JSONL `transcript` for the current conversation. | The owner observed updates about 35 ms after events. The parser read the selected live file and ignores internal records. |

Live registrations, made by an agent's owner while the room runs, are in [Linking agents](linking-agents.md).

## Operator input

Codex connections verify the local socket peer UID. Set `owner_uid` in the session configuration when the app-server runs under a different user. Without `owner_uid`, the peer must run as the console user.

On Windows, set `read_pipe` to the name of the read-only bridge's pipe instead. Such a session takes no `send` or
`approvals`; see [Linking agents](linking-agents.md).

Claude and Gemini sessions take input through an owner-side gate; its settings (`input_socket`, `input_uid`) are in
[Security model](security-model.md).

## The room

A room block names one room and its agent members. `room` holds one block, and `rooms` holds a list of them. Both
sit next to `sessions` and `registrations`, and a configuration has one or the other, never both. A configuration
without either runs exactly as before.

**The room is not built yet in this version.** Parlor Room refuses to start, to `check` and to save a configuration
that has a room block, and says which parts are unfinished. Leave the block out until a later version says the
room is ready. On a Windows host a room block is always refused: there a pipe proves the account and not the
program that posts.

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

A room block holds the first five fields and may hold the other four. Any other field is refused.

| Field | Rule |
| --- | --- |
| `id` | 1 to 64 printable characters with no leading or trailing spaces, as a session ID. It must differ from every configured session ID. |
| `label` | 1 to 60 printable characters with no leading or trailing spaces. |
| `database` | The absolute path of the room's database file. |
| `member_socket` | The absolute path of the socket that members connect to. It must differ from `database`. |
| `members` | A list of at most 8 members. An empty list is a group room with no agent. |
| `kind` | `local` (the default) or `shared`. v0.2 opens local rooms only and refuses `shared`. |
| `form` | `group` (the default) or `direct`. A direct room has exactly one member and is a one-on-one chat with it. |
| `waker` | What wakes a member when another agent asks it: `room` (the default), or `outside` for a mailbox of your site. The room wakes a member for your own message with both. |
| `links` | Where a reference on a message points: at most 4 kinds, each 2 to 16 characters of `a-z`, with a `label` of 1 to 40 printable characters and a `url`. |

A link `url` starts with `https://` or `http://`, has no user name or password, and holds `{id}` exactly once, after
the host. An agent chooses the ID and never the address.

A configuration has at most one group room and at most 8 direct rooms. No two rooms share an `id`, a `database` or a
`member_socket`.

### Members

A live member names a `session` that already runs. A runner member holds a `runner` object in its place: an agent
with no session, for which its owner's side starts one call for each turn. A row never holds both. Each row also
holds `handle` and `token_sha256`, and may hold the other fields below.

| Field | Rule |
| --- | --- |
| `session` | The `id` of the member's session. |
| `runner` | Exactly `id` (1 to 64 printable characters), `label` (1 to 60 printable characters), `provider` (`claude`, `codex` or `gemini`; `gemini` is the `agy` command) and `uid` (the owner's unprivileged UID). |
| `handle` | 2 to 24 characters of `a-z`, `0-9` and `-`. `everyone`, `all`, `operator`, `you`, `room` and `notice` are reserved. |
| `token_sha256` | The SHA-256 of the member's token, as 64 lower-case hex digits. The token itself stays with the owner. |
| `wake_socket` | The absolute path of the owner's wake endpoint. Optional for a live member, which is never woken without it. A runner needs one. |
| `site` | `local` (the default) or `outside`. v0.2 opens local rooms only and refuses `outside`. |
| `profile` | How the member is shown in this room: `name` (1 to 40 printable characters) and `look`, both optional. |

No two members of a room share a session or runner ID, a handle, a token hash or a wake socket. No member has the ID
`operator`. A runner's `id` is not the ID of a session, and the same `id` in two rooms is the same agent, with the
same `provider` and `uid`.

A profile changes how a member looks and never who it is. A `look` is one of `teal`, `blue`, `violet`, `rose`,
`amber`, `green`, `slate` and `brown`. A chat name cannot be "You", "operator", the handle of another member of the
room or the chat name of another one. Upper and lower case, wide letter forms and a leading `@` make no difference.

### The wake ledger

`wake_ledger` is a field of the configuration itself, not of a room block: the absolute path of the file that counts
the wakes of every member. The default is `wake-ledger.jsonl` in the folder of the first room's database. It cannot
be the database or the member socket of a room.

### The session of a live member

A live member's session must be one the room can tie to one account:

- A session in `sessions` needs an owner UID: `owner_uid` or `input_uid`, an unprivileged whole number. When it
  has both, they must be the same. The `owner_process`, when given, must be a PID with its start ticks.
- A Codex session in `sessions` must use the owner `read_socket`. A raw app-server `socket` and a Windows
  `read_pipe` session cannot be members.
- A session that is not in `sessions` is accepted only when the configuration has a `registrations` grant: its
  owner may link it later ([Linking agents](linking-agents.md)). Without a grant the name is refused.

## Tool steps

Tool groups are collapsed by default and can be opened from the transcript. To start tool groups expanded,
set `showToolSteps` to `true` in `parlor_room/web/settings.js`. Historical tool steps with a turn-start timestamp
are marked approximate. A step with no timestamp remains available in its group.
