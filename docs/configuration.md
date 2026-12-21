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

The `room` block names the one shared room and its agent members. It sits next to `sessions` and `registrations`.
A configuration without it runs exactly as before.

**The room is not built yet in this version.** Parlor Room refuses to start, to `check` and to save a configuration
that has a `room` block, and says which parts are unfinished. Leave the block out until a later version says the
room is ready. On a Windows host a `room` block is always refused: there a pipe proves the account and not the
program that posts.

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

The block holds exactly these five fields:

| Field | Rule |
| --- | --- |
| `id` | 1 to 64 printable characters with no leading or trailing spaces, as a session ID. It must differ from every configured session ID. |
| `label` | 1 to 60 printable characters with no leading or trailing spaces. |
| `database` | The absolute path of the room's database file. |
| `member_socket` | The absolute path of the socket that members connect to. It must differ from `database`. |
| `members` | A list of at most 8 members. An empty list is a room with no agent. |

Each member holds `session`, `handle` and `token_sha256`, and may hold `wake_socket`. Any other field is refused.

| Field | Rule |
| --- | --- |
| `session` | The `id` of the member's session. |
| `handle` | 2 to 24 characters of `a-z`, `0-9` and `-`. |
| `token_sha256` | The SHA-256 of the member's token, as 64 lower-case hex digits. The token itself stays with the owner. |
| `wake_socket` | Optional. The absolute path of the owner's wake endpoint. A member without it is never woken. |

No two members share a session, a handle, a token hash or a wake socket.

A member's session must be one the room can tie to one account:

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
