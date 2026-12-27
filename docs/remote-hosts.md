# Remote hosts

Remote hosts let the console show read-only chats from connectors on other machines. A connector runs on the
machine that owns the agent session and connects out to the console. Each host grant and connector identity
is separate. A host can have more than one chat binding. Other hosts keep their connections and bindings when one host is removed.

Remote access is off unless the console configuration includes a `remote` block. For setup, enrollment,
connector commands, file protection, and recovery, see [Configuration](configuration.md#remote-hosts) and
[Setup and recovery](setup-and-recovery.md). Set up each machine and connector separately. Remote chats cannot
send input, answer approvals, join rooms, or write files.

## Read a remote chat

Select a remote chat in the chat list. Its row shows which computer it is on. Open **More** for the computer label,
the connection status and the read-only notice. When available, it also shows last contact, a clock warning,
and other visible chats on that host. A disconnected host can leave a chat unavailable.

A viewer sees the host label and connection state in the chat list and More. The state shown in More also
reflects the current chat connection.

## Manage computers

With remote access enabled, an owner can open **Settings** and find **Computers**. The list shows each computer's
status and, when available, last contact, version, clock difference, and bound chats. A removed computer is shown
by its ID. Status can be Connected, Not connected, Never connected, Removed, Contested, or Needs update.
A bound chat is Connected when its host is connected and a snapshot is available. Otherwise it is Unavailable.
Reopen Settings to refresh the list if it could not load.

To remove a computer, choose **Remove** and review the preview before choosing **Confirm removal**. The preview
names affected chats and shows counts when they are nonzero. Removal revokes that computer's
key and all its chat bindings and disconnects it. The source conversations stay on the agent machine.
A removed host ID cannot be reused. To connect the computer again, enroll it with a new code.

The preview uses the current host revision. If the host changes before confirmation, the server rejects a stale
revision. Reopen Settings and request a fresh preview. If confirmation cannot be verified, the removal may have
succeeded even though the page did not receive a valid answer. Cancel and reopen Settings to check the current
state before requesting another preview. Closing Settings or changing accounts dismisses the current preview.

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
