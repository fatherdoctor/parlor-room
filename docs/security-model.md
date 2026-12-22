# Security model

Parlor Room reads conversations that belong to other accounts and, when their owners allow it, passes text into
them. Each section below is one boundary: what the room checks, and what stays with the owner.

## Registration grants

An owner links a session through a grant folder ([Linking agents](linking-agents.md)). The grant is the limit. The room refuses a registration, and writes one `register_agent` audit record, unless:

- the folder is a real directory of the owner or root that no group or other account can change;
- the file is a regular file of the owner (not a link), not group- or world-writable, and at most 16 KiB;
- the file holds only `id`, `label`, `provider`, `transcript`, `owner_process`, `input_socket`, `read_socket`
  and `send`; the provider is one the grant names; the session count stays within `max_sessions`;
- the transcript, and any socket, resolves inside a grant root and belongs to the owner; the room stores the
  resolved path and checks it again on every read;
- the `owner_process`, when given, is a live process of the owner with those start ticks;
- `send` is on only when the grant allows it, with a live `input_socket` of the owner. The room sets the gate's
  owner UID from the grant, never from the file;
- a Codex registration names only an owner `read_socket`; a raw app-server socket and approvals are never linked;
- the ID is new: a configured session, or an earlier file in sorted order, keeps an ID that repeats.

## Input gates

Sends and approvals default to off. Claude and Gemini accept browser input only through a verified owner-side gate on a dedicated Unix socket. Configure its owner UID as `input_uid`. The gate must serialize all relevant native input, verify the session and prompt or draft state, and refuse stale sends. It accepts one bounded JSON line with `type`, `id`, `transcript`, and `text`. It replies with the same `id` and `accepted: true` only when that one submission reached the intended live session. No automatic retry follows a missing receipt. For Claude, a line typed during a turn counts as received when Claude Code records it as mid-turn input (a `queued_command` attachment). The page shows "Sent. Receipt pending." until a receipt or a timeout. After a timeout, the room keeps looking for the text for two minutes: a late match shows "Delivered.", and the warning ends after the two minutes in any case. Browser approvals stay in the terminal for these two adapters.

Parlor Room connects to a Codex owner endpoint through the existing app-server protocol. It never resumes a thread to obtain a subscription. Enable Codex writes only after a controlled proof, with an owner-filtered endpoint that restricts methods and the thread ID. Enable browser approvals only after that connection proves that provider requests and resolutions reach the second client.

## Windows named pipe

`parlor_room/windows_pipe.py` is the Windows counterpart of a Unix socket with `SO_PEERCRED`. No session uses it yet. Both ends must run as the same Windows account:

- **The pipe itself is the proof.** That account owns the pipe, and its access list admits no other. Windows checks the list whenever a program opens either end. Both ends read the owner and the list from the open pipe (`GetSecurityInfo`) and stop unless they are exactly these. The pipe refuses network clients, and its name cannot be taken or shared while the server runs.
- **The process ID only adds a reason to refuse.** Windows also names the process that opened the other end (`GetNamedPipeClientProcessId`, `GetNamedPipeServerProcessId`), and that process's token must name the same account.
- **No answer means no.** If Windows does not answer any of these lookups, the peer is refused. The server disconnects it without reading or answering, writes a `pipe_request` audit record with `peer_refused`, and waits for the next peer. The client sends nothing before its own checks pass.
- The server cannot act as the client.

What this does not prove:

- **Which process is at the other end.** Windows can give the ID of an ended process to a new one, and a process can hand its open pipe to another. So the reported process ID and start time can describe a different process of the same account. A gate must not use them to decide which program may send.
- **Which program of the account it is.** Every program of the same account passes, as it does with `SO_PEERCRED`.
- **Anything against an administrator.** A program with the restore privilege can make a pipe in another account's name.

The tests run as one account. They show that it cannot name another account as the owner of a pipe. That Windows also turns a second signed-in account away is taken from Microsoft's documentation, not from a test.

## Windows Codex read link

`parlor_room/windows_codex.py` shows one Codex conversation and cannot write to Codex. Its transport passes on five app-server calls, all of them reads, and refuses the rest before a byte leaves. The bridge answers a snapshot and a history page, and closes the connection on any other request. The room refuses a Windows Codex session that asks for `send` or `approvals`.

- **The account is proved, on both connections.** The room and the bridge meet on a Windows named pipe, as above. The bridge opens Codex's Unix socket only in a folder that its own account owns and no other account may open. It holds that folder while it connects, so nobody can replace it. It also refuses when the server's process belongs to another account. Nothing is sent before these checks pass.
- **The path stays on this computer.** The bridge opens the folders to the socket one by one, follows no link, and holds each one. It refuses a network drive by what its letter stands for, before opening anything. A cloud drive that presents itself to Windows as a fixed disk is not recognized there, but its folders must still pass the access check.
- **The program is not proved.** Any program of the same account can read the conversation from the pipe. That gives it nothing new: it can open the Codex socket and the saved conversation itself. A program of the same account could also take the pipe name while the bridge is not running and show the room invented text. So a Windows Codex session is something to read, not proof of what Codex said or did.

## Audit records

The room writes one JSON line to standard error with `action`, UTC `time`, and `result` for sends, decisions, enrollments, and access resets. The only optional fields are `room_id`, `member_id`, `correlation_id`, `code`, `duration_ms`, and `count`.

The service drops any other fields. Tests can enable strict field checking, which raises before writing a record if a caller supplies an unlisted field such as `body`. Callers must keep keys, message text, and approval details out of audit values.

## Isolated input probe

The `owner_gate` module is a test-only gate that ships with the source tree. It accepts only a tagged scratch tmux server with one session, window, and pane. Set the scratch server's `@parlor_room_probe` option to a new 32-character lowercase hex tag. Put the same value in the `probe_tag` test setting.

Use a scratch conversation and a private scratch directory. Configure absolute paths for `tmux_socket`, `gate_socket`, `transcript`, `input_lock`, and `ticket`. Set `provider` to `claude` or `gemini`. Set `pane` to the native pane ID and `caller_uid` to the probe client's Linux UID. Set `prompt_row` and `prompt_line` to the exact idle prompt row observed by the owner. Rows start at zero. Keep all paths and transcript contents out of source control.

From the owner account, run `python3 -m probes.owner_gate /path/to/probe.json` to wait on the test socket. After you confirm that the scratch pane is idle, run the same command with `--arm`. It arms one printable, single-line test message for 30 seconds. The gate requires printable text and refuses messages that start with `/`, `!`, `#`, or `@` after whitespace. Use `--disarm` to clear a ticket. The gate consumes its ticket, rejects a changed pane, and waits for the exact user record in the scratch transcript before it reports receipt. A peer relay fixture takes the same file lock to verify that the gate refuses overlapping input.

The one-shot probe refuses sends with an attached terminal client. An alternative test mode accepts an attached client. Replace the ticket and prompt settings with an `automatic` object containing an absolute `enable_file`, the current `pane_pid`, a `phase_offset` in rows from the cursor, and `profiles`. Each profile maps the exact status line at that offset to its `phase` and `composer` rules. Set `queues_while_busy` to false until a scratch conversation confirms the provider can queue typed input.

Write `enabled` and a newline in a regular owner-owned file with mode `0600` to enable the automatic probe. Use a bare composer line, with no placeholder that could also be a draft. Tmux screen checks are snapshots. The probe does not establish that terminal or relay input is coordinated with a browser send. Use both modes only with scratch conversations.

## Network exposure

Browser access, enrollment and the conditions for serving beyond loopback are in
[Setup and recovery](setup-and-recovery.md) ("Browser access" and "Install gate").

A signed-in browser can end its own session with `POST /api/logout`, which passes the same Host, Origin and cookie checks as every write, can never name another device, leaves a `sign_out` audit record, and ends the open streams of that session.
