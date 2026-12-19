# Configuration

The fields of the configuration file. Start from `example.config.json`, or let `parlor-room setup` write one
([Setup and recovery](setup-and-recovery.md)).

## Site settings and upgrades

The configuration carries a `schema` number. A file without one is version 0. Parlor Room upgrades it in memory when it loads, and the file on disk does not change. The upgrade adds the default `site` block and keeps every session, label and grant. A file from a newer Parlor Room is refused, so a rollback never serves settings it cannot read.

The `site` block holds `name`, `time_zone` (an IANA name such as `America/Chicago`, default `UTC`) and `display` defaults: `text_size`, `density` and `theme`. Each display value is a default only. A choice saved on a device takes precedence for that device.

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

Tool groups default to hidden. To enable complete steps, change `showToolSteps` to `true` in
`parlor_room/web/settings.js`. The page still hides a step without a specific title, content, or an exact time.
Codex live steps use the bridge receive time. History-only steps use an approximate turn-start time and stay hidden.
