# Remote hosts

Remote hosts let the console show read-only chats from connectors on other machines. A connector runs on the
machine that owns the agent session and connects out to the console. Each host grant and connector identity
is separate. A host can have more than one chat binding. Other hosts keep their connections and bindings when one host is removed.

Remote access is off unless the console configuration includes a `remote` block. For setup, enrollment,
connector commands, file protection, and recovery, see [Configuration](configuration.md#remote-hosts) and
[Setup and recovery](setup-and-recovery.md). Set up each machine and connector separately. Remote chats cannot
send input, answer approvals, join rooms, or write files.

## Read a remote chat

Select a remote chat in the chat list. Its row shows the host label. Open **More** for host context, including
the connection status and the read-only notice. When available, it also shows last contact, a clock warning,
and other visible chats on that host. A disconnected host can leave a chat unavailable.

A viewer sees the host label and connection state in the chat list and More. The state shown in More also
reflects the current chat connection.

## Manage hosts

With remote access enabled, an owner can open **Settings** and find **Hosts**. The list shows each host's
status and, when available, last contact, release, clock difference, and bound chats. A removed host is shown
by its ID. Status can be Connected, Not connected, Never connected, Removed, Contested, or Needs update.
A bound chat is Connected when its host is connected and a snapshot is available. Otherwise it is Unavailable.
Reopen Settings to refresh the list if it could not load.

To remove a host, choose **Remove** and review the preview before choosing **Confirm removal**. The preview
lists affected chats and counts chats, room members, open triggers, and open commands. Remote hosts have no
room members, triggers, or commands in this release, so those counts are zero. Removal revokes that host's
key and all its chat bindings and disconnects it. The source conversations stay on the agent machine.
A removed host ID cannot be reused.

The preview uses the current host revision. If the host changes before confirmation, the server rejects a stale
revision. Reopen Settings and request a fresh preview. If confirmation cannot be verified, the removal may have
succeeded even though the page did not receive a valid answer. Cancel and reopen Settings to check the current
state before requesting another preview. Closing Settings or changing accounts dismisses the current preview.

## Recover or turn remote access off

Check the connector process and the console configuration if a host is not connected. Check clock warnings
and use the recovery and certificate guidance in [Configuration](configuration.md#remote-hosts). Preserve the
private state file and protect backups. The state file holds host grants and revocations. Connector identity
files also need protection.

To turn remote access off, remove the `remote` block from the console configuration and restart the server.
The remote listener and host management routes are then unavailable. Keep the private state for a later
restart with remote access enabled. See [Setup and recovery](setup-and-recovery.md) for site recovery.
