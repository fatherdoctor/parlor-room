# Configuration

The fields of the configuration file. Start from `example.config.json`, or let `parlor-room setup` write one
([Setup and recovery](setup-and-recovery.md)).

## Site settings and upgrades

The configuration carries a `schema` number. A file without one is version 0. Parlor Room upgrades it in memory when it loads, and the file on disk does not change. The upgrade adds the default `site` block and keeps every session, label and grant. A file from a newer Parlor Room is refused, so a rollback never serves settings it cannot read.

The `site` block holds `name`, `time_zone` (an IANA name such as `America/Chicago`, default `UTC`), `display` defaults (`text_size`, `density` and `theme`) and `links`. Each display value is a default only. A choice saved on a device takes precedence for that device.

`links` is an optional list of quick links, shown in the given order below the sessions in the desktop and mobile menus:

```json
"links": [{"label": "Example link", "url": "https://example.com/"}]
```

Each link has exactly a `label` (1 to 60 printable characters with no leading or trailing spaces) and a `url`. The URL must be a full `http` or `https` address of at most 2048 characters, with no spaces, backslashes, user name or password. A list holds at most 20 links. Parlor Room refuses a configuration with an invalid link. Each link opens in a new tab and sends no referrer. With an empty or missing list, the menus show no links section. Every signed-in browser receives the links, so do not put a secret in a URL. Restart the server after you change the list, then reload the page.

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

## Tool steps

Tool groups are collapsed by default and can be opened from the transcript. To start tool groups expanded,
set `showToolSteps` to `true` in `parlor_room/web/settings.js`. Historical tool steps with a turn-start timestamp
are marked approximate. A step with no timestamp remains available in its group.
