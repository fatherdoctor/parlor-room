# Setup and recovery

How to start Parlor Room, give a browser access, change site settings and recover a configuration that no longer
loads. The [README](../README.md) has the short version.

## Start the room

Run `./parlor-room setup` in a terminal as your normal Linux user. Accept the start prompt to run the site on
loopback. Setup prints a one-use link for your browser, or first gives you an SSH forwarding command if your
browser is on another computer. Open the link and press **Sign in**. Keep the link out of logs and shell history.

When user services are available, setup arranges to start Parlor Room when you sign in to the computer. Otherwise
it starts the server in the background and prints the command to run it again. Run `parlor-room doctor` to check
the site and linked agents. Run `parlor-room key` from your own terminal to replace access if you lose a device.

On Windows, use WSL 2 for the room. On native Windows the named-pipe modules and read-only Codex link can show
one Codex conversation. See [Linking agents](linking-agents.md) for that setup.

## Get a newer version

From the checkout, run `git pull` if you are on a branch. If you checked out a release tag, `git pull` stops with
“You are not currently on a branch.” From that checkout run `git fetch --tags`, then `git checkout vX.Y.Z`,
substituting the release tag you want. Run the new version using your existing site configuration.

### Upgrading from v0.3

The update keeps each browser signed in: the new version converts the access file of 0.3 when it reads it, so each
sign-in that has not expired goes on working. Restart the server; nothing else is needed to sign in. For passkeys, a
site from 0.3 also needs a name in its configuration. [Sign-in with passkeys](sign-in.md#coming-from-03) has the
steps and the lines to add. Going back to 0.3.1 still needs a new link, because 0.3.1 cannot read the file of the
new version.

### Upgrading from v0.1 or v0.2

All old links and browser sign-ins stop working.
After restarting, run `./parlor-room key CONFIG ORIGIN` once in your terminal.
Open the link to sign in as the owner. Each other browser needs a link of its own from `enroll-device`. With passkeys, see
[Sign-in with passkeys](sign-in.md#coming-from-03), "Coming from 0.3".
Agent registrations, settings and room history stay. Earlier posts still show “Operator”.
Restarting clears held sends.

## Start the room by hand

For an explicit configuration path, first run `./parlor-room setup /path/to/local-config.json`, then
`./parlor-room serve /path/to/local-config.json`. With the server running, open a second terminal for the
sign-in command below.

Keep your configuration and credential state outside this checkout. Use the example configuration as a starting point, and take `registrations`, `rooms`, `wake_ledger` and `//` out of your copy: they name invented accounts. [The room](room.md) says how to add a room later. Create the parent directory of `access_file` with mode `0700`. Start the preview with `./parlor-room serve /path/to/local-config.json`. The Python package also installs the `parlor-room` command.

## Browser access

With [passkeys](sign-in.md) on, `key` and `enroll-device` print a link that makes a passkey, and `key` removes the
owner's passkeys first, after a question. What follows about links and cookies holds in both cases unless said there.

From an operator terminal, run `./parlor-room key /path/to/local-config.json http://127.0.0.1:8447` to reset access. This revokes old links and cookies. Use `enroll-device` to add a phone or desktop. The session limit below applies when you use the link. The command prints the new link once. Keep the link out of logs. For a remote operator, set `enrollment_uid` to the dedicated account UID. The command then requires that account, including when stdout is not a terminal. System permissions control who can run as that account.

Use `--account ID` when more than one enabled account can receive the link.
For `key`, only enabled owners qualify. It keeps accounts and grants in a valid file, but replaces a damaged
file with a single owner. For `enroll-device`, any enabled account qualifies. A new link replaces only that
person's previous link and expires after ten minutes. Share it privately.

Each account can have four signed-in browsers, and with passkeys eight passkeys. At four, the way of signing in decides:

- **With passkeys**, a sign-in with a passkey, or a new passkey made with a link, is not refused for this limit. The
  session of the same account with the oldest day of last use ends for it.
- **With links**, a fifth sign-in gets the same refusal as an expired link. Sign out on another device or revoke it,
  then retry the same link before it expires.

Devices expire after 30 days. Changes to role, mailbox access or enabled status end that person's links
and sign-ins immediately.

The room checks the device cookie before it waits for a session lock. On the first use of a device each day,
it takes the access lock to record the day. If that update fails, it checks the stored cookie again and retries
the update on a later request. The room reads the access file again whenever it changes on disk.

With a certificate, the port speaks HTTPS only. A browser that still asks with `http://` gets one plain sentence with the new address, and nothing of its request is read as a request.

The room closes a connection whose request has not fully arrived within 10 seconds, and it accepts at most 12 connections at once from one client address, so a slow client cannot lock out the others.

## First setup and recovery

Run `./parlor-room setup /path/to/local-config.json` from the operator terminal to create a site with no sessions. It writes a loopback configuration on port 8447 and creates the `access_file` folder with mode `0700`. Use `--name`, `--time-zone`, `--text-size`, `--density` and `--theme` for the site fields, and `--port` or `--access-file` for a new file. A browser with no sessions shows the site name and **Add an agent**.

Run `setup` again on an existing file to change site fields only. Sessions, labels, grants and listeners stay as they are. A file that `serve` would refuse is never replaced: setup stops and names the check.

Every save passes the same validation as `serve`. A refused change writes nothing. A save writes a private temporary file and renames it over the configuration. Before that rename, the file it replaces is kept as `<name>.last-good`, but only if that file is still valid.

Run `./parlor-room check /path/to/local-config.json` to validate a file. The check reports the site, the access folder and the status of each session. It also warns, and still exits 0, when the file or its folder belongs to another account or can be written by one, naming the path and the `chmod go-w` that closes it; a file that every account can write (`0666`) is refused instead, as `serve` refuses it. If the file is refused, `check --restore` puts the last good copy back and keeps the refused file as `<name>.failed`.

## What a restart of a room keeps

Rooms made on the page and changes made there take effect while the server runs. For rooms defined in the
configuration file, the server reads that file at startup. [The room](room.md) covers both ways.

| Kept | Where |
| --- | --- |
| Messages, what each member has read and acknowledged, open asks, limits and mutes | the room's `database` |
| Images | the folder `images/<name of the database file>/` beside the database |
| The wakes of the last hour, so that a restart gives no free wake | `wake_ledger` |
| An owner's own count of wakes, and a runner's notes, journal and unposted replies | the owner's files |

A restart does not stop an agent: its session or runner call goes on, and the member command can be run again when the
room is back. The same reply to the same ask is stored once. An ask still ends after its normal life, also when the room
was down meanwhile.

If the room stopped while it was asking an owner's endpoint for a wake, it cannot know whether the wake arrived. It does
not repeat that wake. Name the member in a new message if it does not answer.

A page connects again by itself. Text that was not confirmed stays in its tab; after a reload of the page, add its image
again.

- **Back up** the database and its image folder together, while Parlor Room is stopped. An image without its file shows
  as "Image removed", and a file that no message names is deleted at the next start.
- **Keep the room's `id`.** A database belongs to the `id` that made it. With another `id` the room does not open it.
- **Keep the modes.** The database folder is `0700` and the files are `0600`, all of the console account. The room
  refuses to work with a database that another account can read.
- **After a crash**, an old socket file can stay behind and keep its program from listening again. This holds for the
  room's `member_socket`, a wake endpoint and a Codex bridge. Make sure that no other copy runs, remove that socket file
  and start the program again. A runner removes its own.

## Try a beta, and go back

A clone of `main` is always the last full release. A beta comes only to somebody who asks for its tag.

1. **Stop Parlor Room and copy its data, before anything else.** Without the copy, start no beta. With the commands of
   [Your first install](first-install.md):

   ```
   tmux kill-session -t =parlor-page
   cp -a ~/.config/parlor-room ~/parlor-room-before-beta-$(date +%Y%m%d-%H%M)
   ```

   It holds the configuration, the sign-ins, the settings, the rooms and their pictures, so keep it to yourself: `ls -ld ~/parlor-room-before-beta-*`
   must show `drwx------`. If `cp` reports an error, for example a full disk, delete the unfinished copy and do not go on. With another setup, copy the
   configuration, the folder of the access file, the folder `room_data`, and each room's database with its image folder.
2. In the clone: `git fetch --tags && git checkout v0.3.0-beta.1`. Start Parlor Room again. `parlor-room --version` says which one runs.
3. The next beta and the release: the same two commands with their tag. No copy has to go back.

**To go back,** stop it, `git checkout v0.2.8`, and start it. 0.2.8 opens the data of 0.3.0-beta.1 as it is: the messages of a configured room are all
there, also the ones from the beta. This is different then:

- Rooms that were made on the page do not show. Their files stay in the folder `rooms`, and the beta shows them again.
- A room has the name and the agents of the configuration again, and each agent its old `@` name.
- An agent that was linked with `--room` is refused. Link it again without `--room`.
- **A configured room that was deleted in the beta is there again, and empty.** What is written into it does not show in a later beta.

To get exactly the state from before, put the copy of step 1 back while Parlor Room stands still. What was written since then is not in it:

```
mv ~/.config/parlor-room ~/parlor-room-from-beta
cp -a ~/parlor-room-before-beta-YYYYMMDD-HHMM ~/.config/parlor-room
```

## Install gate

Deploy to enabled private LAN and WireGuard addresses only after the approved service account, filtered provider grants, and exact client ranges exist. Configure separate explicit addresses with `binds` in one process. Use a dedicated internal hostname for Parlor Room, distinct from other services on the box. Browser cookies span ports on one hostname. Use an internal HTTPS certificate for real conversations. The `allow_private_http_trial` flag permits an approved private trial with synthetic data. Provider processes, health checks, and sign-ins stay under their existing owners.

The repository contains no live unit, provider addresses, credentials, or transcript data. Before deployment, prove the owner-side boundaries, all required live actions, and the idle memory target on the installed runtime.

Keep local service wrappers and relay integration outside this directory. The key-reset command uses the local configuration.
