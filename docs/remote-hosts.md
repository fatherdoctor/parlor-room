# Remote hosts

Remote hosts let the console show read-only chats from connectors on other machines. A connector runs on the
machine that owns the agent session and connects out to the console. Each host grant and connector identity
is separate. A host can have more than one chat binding. Other hosts keep their connections and bindings when one host is removed.

Remote access is off unless the console configuration includes a `remote` block. For setup, enrollment,
connector commands, file protection, and recovery, see [Configuration](configuration.md#remote-hosts) and
[Setup and recovery](setup-and-recovery.md). Set up each machine and connector separately. Remote chats cannot
send input, answer approvals, join rooms, or write files.

## Connect a computer

### Make the certificate

Put the `remote` block in the console configuration first. Then run this once, as the account of the server:

```sh
parlor-room host cert CONFIG
```

It needs `openssl`. It makes the certificate and its private key, valid for ten years, at the two paths of the block.
It makes the last folder of these paths with mode `0700` when that folder is missing; the folder above it must exist.
It refuses when one of the two files is there, so it never replaces a certificate that connectors trust. Restart the
server after it.

### Register the chat on the agent's computer

The connector reads only chats that have an entry in the `registrations/` folder inside its own folder. Make both
folders and the entry as the account that runs the agent:

```sh
mkdir -m 700 FOLDER FOLDER/registrations
parlor-room link FOLDER/registrations --provider claude --transcript PATH --pid PID --id ID
```

Use absolute paths. `PID` is the running process of the agent. For Gemini, change the provider. For Codex, give
`--read-socket PATH` in place of `--transcript` and `--pid`. Do not use `--send` or `--room`: the connector refuses
an entry that can send or join a room.

`link` writes `FOLDER/registrations/ID.json`. Use that `ID` for `--session` when you enroll. The folder that you give with `--root` must contain the transcript
or the socket. After a restart of the agent, run `link` again with the same `ID` and the new `PID`. The connector
reads the new entry without a restart.

### Enroll and start the connector

Get a link at the console with
`parlor-room host code CONFIG --host ID --provider PROVIDER --url https://CONSOLE_IP:PORT`. Here `ID` is the ID of the
computer, and the address is one of `binds` in the `remote` block that the computer can reach. Without `--url` the link
has the first address of `binds`, and another computer cannot connect to `127.0.0.1`. The link is valid for ten minutes and for one chat. On the agent's computer, run the commands below as the account that owns the chat. Enter the link at the enrollment prompt.

```sh
parlor-room connector enroll FOLDER --session ID --root PATH
parlor-room connector run FOLDER --root PATH
```

**Stop the connector before `status`, `leave` and `enroll`.** One process at a time can use the folder, so these
commands are refused while `connector run` works. This also counts for the second chat of a computer: stop the
connector, enroll the chat, and start the connector again.

### When the first enrollment failed

`FOLDER/connector.json` keeps the address, the certificate pin and the first key of the computer, so the same computer
can try again. Stop the connector if it is running. Look at `parlor-room connector status FOLDER` on the agent's computer and at `parlor-room host list CONFIG`
at the console:

| What you see | What to do |
|---|---|
| `status` says `Connector command refused.`, and there is no `FOLDER/connector.json` | The enrollment ended before it wrote the file. Run `enroll` again with a fresh link. |
| The link is less than ten minutes old | Run the same `enroll` command again with the same link. |
| The link expired, and the console shows `key_enrolled: false` | Get a new link for the same computer and use the same folder. |
| The link expired, the console shows `key_enrolled: true`, and `status` shows `enrolled: false` | Remove the computer. Make a new grant, which has a new ID, and enroll with its link. |
| The address or the certificate of the console changed, and `status` shows `enrolled: false` | Delete only `FOLDER/connector.json` and enroll again with a new link. |

Do not delete `connector.json` of a computer that is enrolled: it holds the only copy of its key.

### When a leave is unconfirmed

`parlor-room connector leave FOLDER CHAT` drops one chat binding and asks the console to drop it too. When
the console answers that it no longer holds the chat, the removal is confirmed: the command drops the
local record too and reports it removed. A missing binding is a different case: `status` no longer lists
the chat, the command says there is nothing to leave, and the record stays as it is. An unconfirmed
removal is when the command receives no confirmation: the reply may have been lost, or the console may
have refused the request before it dropped the chat. The chat may still be bound, or may already be gone
by another way; the command keeps the local record and says the leave is unconfirmed.

To settle an unconfirmed leave, with the connector stopped:

1. Run `parlor-room connector run FOLDER --root PATH` for a short while. The loop posts each chat to the
   console; a chat the console confirms is gone leaves the local record, and every other chat stays.
2. Stop the connector, then run `parlor-room connector status FOLDER`.
3. If the chat is still listed, run `leave` again. If `status` no longer lists it, the removal is done.

### When a computer is Contested

More than six starts of one connector in ten minutes lock its computer, because two copies of one identity look the
same. The console then refuses it and shows **Contested**. The lock does not end with time. To open it:

1. Stop the connector, and also the service that starts it again. Look for a second copy of its folder.
2. Save the grant of the computer again as an owner: `POST /api/hosts/update` with its `id` and its current `revision`
   from `GET /api/hosts`. The page has no button for this. A restart of the server opens the lock too, for the lock is
   only in its memory.
3. Start the connector once.

## Read a remote chat

Select a remote chat in the chat list. Its row shows which computer it is on. Open **More** for the computer label,
the connection status and the read-only notice. When available, it also shows last contact, a clock warning,
and other visible chats on that host. A disconnected host can leave a chat unavailable.

A viewer sees the host label and connection state in the chat list and More. The state shown in More also
reflects the current chat connection. The selected chat shows **Connecting…** in both places while its stream opens.

When the computer is connected but the console has no usable snapshot of the chat, the chat shows **Waiting for
remote session**. This can be before the first snapshot or after the console lost the session. The chat list shows
it for every such chat, selected or not; for the selected chat, the conversation and More show it too. It changes to
the state of the chat when a usable snapshot arrives. When the computer itself is not connected, the chat list and
More show **Not connected** instead, and More shows **Never connected** for a computer that has not connected yet.

## Manage computers

With remote access enabled, an owner can open **Settings** and find **Computers**. The list shows each computer's
status and, when available, last contact, version, clock difference, and bound chats. A removed computer is shown
by its ID. Status can be Connected, Not connected, Never connected, Removed, Contested, or Needs update.
A bound chat is Connected when its host is connected and a snapshot is available. Otherwise it is Unavailable.
When the list could not load, the section says so; reopen Settings to try again. The section is absent only while
remote access is off.

Moving, hiding, and renaming through chat settings are available for local chats, subject to the usual room
permissions.

To remove a computer, choose **Remove** and review the preview before choosing **Confirm removal**. The preview
names affected chats and shows counts when they are nonzero. Removal revokes that computer's
key and all its chat bindings and disconnects it. The source conversations stay on the agent machine.
To connect the computer again, follow the steps in [Connect the computer again](#connect-the-computer-again).

The preview uses the current host revision. If the host changes before confirmation, the server rejects a stale
revision. Reopen Settings and request a fresh preview. If confirmation cannot be verified, the removal may have
succeeded even though the page did not receive a valid answer. Cancel and reopen Settings to check the current
state before requesting another preview. Closing Settings or changing accounts dismisses the current preview. After a successful removal, focus returns
to the **Computers** heading when the removal is still in view.

At the console terminal, `parlor-room host remove CONFIG ID` does the same. The running server drops what it
holds of that computer within about a second; no restart is necessary. The audit log has a record of each enrollment,
each `host code` and each `host remove`.

### Connect the computer again

A removed computer comes back with a new grant, which has a new ID: a removed host ID and the IDs of its chats
stay removed, so `host code --id` refuses an old chat ID. A grant is a row in `hosts` of the `remote`
block, or an owner adds one with `POST /api/hosts`. Then, on the agent's computer, in this order:

1. Stop the old connector, and also any service that starts it again. Keep the old folder: its `connector.json`
   holds the identity of the removed computer, so an enrollment there is refused. Do not delete the folder
   either; it stays as the record of the removed computer.
2. Make a fresh private folder for the computer, with its `registrations` folder, as the account that runs
   the agent:

   ```sh
   mkdir -m 700 FOLDER FOLDER/registrations
   ```

3. Register each chat in the fresh folder, as in
   [Register the chat on the agent's computer](#register-the-chat-on-the-agents-computer).
4. Get a link for the new ID, as in [Enroll and start the connector](#enroll-and-start-the-connector), then
   enroll and start the connector with the fresh folder:

   ```sh
   parlor-room connector enroll FOLDER --session ID --root PATH
   parlor-room connector run FOLDER --root PATH
   ```

Keeping the old folder separate keeps the removed computer's record as it is: the old folder still answers
`parlor-room connector status FOLDER` with the removed ID, while the new folder holds only the new identity.

### What the state file remembers

The state file keeps every recorded removal of a computer or chat. A removed ID cannot be used again. The file
is limited to 64 KiB. If a removal would exceed that limit, the command is refused and the state file stays as it was.

## Recover or turn remote access off

Check the connector process and the console configuration if a host is not connected. Check clock warnings
and use the recovery and certificate guidance in [Configuration](configuration.md#remote-hosts). Preserve the
private state file and protect backups. The state file holds host grants and revocations. Connector identity
files also need protection.

After a restore of the state file, remove again every computer that you removed after the backup, before
connectors can reach the listener. For a computer that still stands in the configuration, remove its row too.
When the state file is damaged, take the `remote` block out of the console configuration or move the file aside
to start the console. With the block out, remote access stays off, so move the damaged file aside — a missing
file reads as an empty record — put the block back and restart the server, and each computer then enrolls again.
Moving the file aside also drops every past revocation, so a computer ID removed before the damage can name a
host again.

To turn remote access off, remove the `remote` block from the console configuration and restart the server.
The remote listener and host management routes are then unavailable. Keep the private state for a later
restart with remote access enabled. See [Setup and recovery](setup-and-recovery.md) for site recovery.
