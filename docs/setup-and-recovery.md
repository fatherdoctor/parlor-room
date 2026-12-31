# Setup and recovery

How to start Parlor Room, give a browser access, change site settings and recover a configuration that no longer
loads. The [README](../README.md) has the short version.

## Start the room

Run `./parlor-room setup` in a terminal as your normal Linux user. It asks for a site name and whether to start
the server. A new site uses the first free loopback port from 8447 through 8457. Setup offers to link up to eight
new agents it finds. Select **Allow** for requests on the page. Use `--yes` to take defaults without setup prompts.
Add `--yes` too when you pass an option such as `--port` or `--name` and still want setup to start the server and
print a sign-in link: with an option and no `--yes`, setup only writes the configuration file.

Setup can print SSH forwarding instructions if your browser is on another computer. Open the one-use link and
select **Make a passkey** if offered, or **Sign in** for a browser sign-in link. Keep the link out of logs and
shell history. If a browser is already signed in, setup prints the address and the command to enroll another device.

An enabled systemd user service starts with the first Linux session of your account. Without linger, it stops when
the last Linux session ends. With `loginctl enable-linger`, systemd starts the user service at Linux boot and keeps
it running after Linux sign-out. If setup started a background process, run the foreground command that setup printed
after Linux restarts. Run `parlor-room doctor` to check the site and agents. For WSL, see
[After a restart of Windows or WSL](#after-a-restart-of-windows-or-wsl).

### On Windows

Use WSL 2, and keep the room, the agent and the join command in **the same WSL distribution, under the same Linux
account**. Only the browser runs on Windows. An agent that runs on Windows itself, or in another distribution, is not
found by these steps.

1. Open a terminal of the distribution as your normal Linux user. It needs Python 3.11 or newer, Git, and the agent
   program installed and signed in there. An agent that the page can write to also needs tmux.
2. In your Linux home folder, run the three commands of the [README](../README.md#quick-start). Accept the start of
   the server. If setup prints an SSH command although your browser is on this same Windows computer, you do not need
   that command: press Enter in setup to get the link.
3. Open the link in your Windows browser, and select **Make a passkey** or **Sign in**.
4. Open a second terminal of the same distribution, go to your work folder and run `parlor-room start-agent claude`.
   Press Enter to open the agent, and answer its first questions. If Claude Code already runs in this distribution and
   has answered you once, run `parlor-room join` in the second terminal instead; in a plain terminal the page can only
   read it. If setup said that a new terminal does not find `parlor-room`, use the full path that it printed.
5. On the page, press **Allow** for the agent. Its chat appears in the list. Send a message there, or type one in the
   agent's terminal if the page can only read it, and see the message and the answer in the chat.

There is no supported setup on native Windows: the interactive `setup` stops there, and `key` and `enroll-device`
cannot give a sign-in link. The Windows Codex bridge does not change that, and a room in WSL cannot read its pipe
([Linking agents](linking-agents.md#on-windows-read-only)).

### After a restart of Windows or WSL

Start your WSL distribution before opening the saved address. Windows sign-in and Linux startup are separate steps.
User services and linger take effect inside the running distribution. A helper's `@reboot` entry also needs cron to
start inside that distribution. See [Microsoft’s guidance on systemd and WSL lifetime](https://devblogs.microsoft.com/commandline/systemd-support-is-now-available-in-wsl/).

1. Open a terminal of the same distribution, under the same Linux account, and leave it open. In PowerShell,
   `wsl --list --verbose` shows the distributions and which of them run.
2. Run `parlor-room doctor` to check the page and helpers. If the page is down and setup enabled the user service,
   run `systemctl --user start parlor-room`. If setup started the page in the background, run the foreground
   command it printed, usually `parlor-room serve`, and leave that terminal open too.
3. If the distribution stopped, start each agent again in its work folder. The page gives the command for a
   Claude Code or Antigravity agent that you allowed. `parlor-room start-agent claude` opens a new conversation.
4. Run `parlor-room doctor` again, now that the agents run. If it says that an agent was started again, run
   `parlor-room join` as it says.
5. Open the saved address in your Windows browser. Send a message to an agent that the page can write to, and see the
   answer in the chat. For a read-only agent, type in its terminal and check that its answer appears in the chat.

The cold-start and update steps have not been tested on a Windows computer running WSL.

## Get a newer version

**Make a copy before the update.** Version 0.4 cannot read the sign-in file of 0.5, so the way back to 0.4 needs that
copy. No later step can make it.

On Windows, open a terminal in the same WSL distribution and use the same Linux account as setup. Leave the terminal
open throughout the update.

1. Stop Parlor Room and copy its data by following steps 1 to 3 of [Try a beta, and go back](#try-a-beta-and-go-back).
2. From the checkout, run `git pull` if you are on a branch. If you checked out a release tag, `git pull` stops with
   “You are not currently on a branch.” From that checkout run `git fetch --tags`, then `git checkout vX.Y.Z`,
   substituting the release tag you want.
3. Start the new version with your existing site configuration. Use `systemctl --user start parlor-room` for a user
   service. Otherwise, run the foreground command for your site, usually `./parlor-room serve`, in a terminal you
   leave open. Then bring back the helpers as in step 4 of [Try a beta, and go back](#try-a-beta-and-go-back).
4. Run `./parlor-room doctor` to check the page and the helper of each running agent. Then open the saved address and
   confirm that the linked chat opens and shows a new answer. Send a message from the page if it can write to the
   agent, or type in the agent's terminal for a read-only chat.

If Windows or WSL restarted during the update, follow [After a restart of Windows or WSL](#after-a-restart-of-windows-or-wsl).

The update keeps the sign-ins, the agents, the settings and the rooms. A site from before 0.4 needs more for passkeys:
[Sign-in with passkeys](sign-in.md#coming-from-03) has the steps. If you cannot sign in after the update, run
`./parlor-room key` in your terminal: it resets the access, as [Browser access](#browser-access) says.

## Start the room by hand

For an explicit configuration path, first run `./parlor-room setup /path/to/local-config.json`, then
`./parlor-room serve /path/to/local-config.json`. With the server running, open a second terminal for the
sign-in command below. The explicit-path form writes the configuration and exits. The site has no grant for agents
and starts in link mode: run `./parlor-room key CONFIG` for the first sign-in link, and then
`./parlor-room passkeys on CONFIG` if you want passkeys. Create the configuration's
parent directory first and keep the configuration and access files outside the checkout. With no path,
`serve` and `check` use `site.json` in `$XDG_CONFIG_HOME/parlor-room` for an absolute `XDG_CONFIG_HOME`, or
`~/.config/parlor-room` by default. An isolated copy uses its [own directory](two-copies.md).

## Browser access

With [passkeys](sign-in.md) on, `key` and `enroll-device` print a link that makes a passkey, and `key` removes the
owner's passkeys first, after a question. What follows about links and cookies holds in both cases unless said there.

From an operator terminal, run `./parlor-room key /path/to/local-config.json` to reset access. In link mode
this revokes all sign-in links and browser sessions. In passkey mode it resets the selected owner's access.
Use `enroll-device` to add a phone or desktop. If the configuration has a `sign_in` block, the link uses that
origin. Otherwise the command defaults to the first configured loopback host. For a site without either, give
a configured origin after the configuration path. With `enrollment_uid`, that account must run the command.
It can issue links without a terminal in link mode. Passkey reset still requires terminal confirmation.

Use `--account ID` when more than one account qualifies. Enabled owners qualify for `key`, and any enabled
account qualifies for `enroll-device`. A damaged access file is reset to one owner. Each new enrollment link
replaces that person's previous link and expires after ten minutes. Share it privately.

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

The normal request read deadline is 10 seconds, including TLS. Upload bodies get a separate 60 seconds after
header validation. The web listeners share 16 connection slots, with at most 12 per client address.

## First setup and recovery

Explicit-path setup creates a site with no sessions on loopback port 8447 by default. The access record defaults
to `access/access.json` beside the configuration, and setup creates a missing access folder with mode `0700`.
Use `--port` and `--access-file` only when creating a site. To change the site fields of an existing file, run
setup with the configuration path and `--name`, `--time-zone`, `--text-size`, `--density` or `--theme`.
Defaults are Parlor Room, UTC, standard text, comfortable spacing and the system theme. A signed-in empty page
shows **Add your first agent** when browser onboarding is available and **How to link an agent** otherwise.
Use the displayed command or see [Linking agents](linking-agents.md).

Setup refuses invalid JSON or settings. It preserves valid previous contents as `<name>.last-good` before
atomically replacing the configuration.

Run `./parlor-room check /path/to/local-config.json` to see the site, access folder readiness and session status.
On Linux it also warns about unexpected ownership or write permissions on the file or its parent directories.
Warnings alone exit successfully. Both `check` and `serve` refuse a world-writable file. Run `chmod o-w` on it.
To recover a missing or invalid configuration, run
`./parlor-room check /path/to/local-config.json --restore`. It requires a valid `<name>.last-good` copy and
saves the previous file as `<name>.failed` if it exists. Restart the server after restoring.

## What a restart of a room keeps

Rooms made on the page and changes made there take effect while the server runs. For rooms defined in the
configuration file, the server reads that file at startup. [The room](room.md) covers both ways.

| Kept | Where |
| --- | --- |
| Messages, what each member has read and acknowledged, open asks, limits and mutes | the room's `database` |
| Images | the folder `images/<name of the database file>/` beside the database |
| The wakes of the last hour, so that a restart gives no free wake | `wake_ledger` |
| An owner's own count of wakes, and a runner's notes, journal and unposted replies | the owner's files |

When only the Parlor Room server restarts, the agent session or runner call goes on. You can run the member command
again when the room is back. The same reply to the same ask is stored once. An ask still ends after its normal life, also when the room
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

1. Record the current checkout with `git log -1 --format=%H`. Stop Parlor Room before backing it up.
   For a user service, run `systemctl --user stop parlor-room`. For a page that the older `scripts/parlor-agent`
   started, run `tmux kill-session -t =parlor-page`.
   Use Ctrl-C for a foreground server. For a background server, stop the process serving your configuration.
2. Stop the helpers of this site too, because they write into its folder. List them with
   `systemctl --user list-units 'parlor-room-attend-*'`, and inspect each with `systemctl --user cat UNIT`:
   its log path identifies the agent folder. In that folder, check the `link` path in `helper.json` to find the site
   it serves. Stop each matching unit with `systemctl --user stop UNIT`. Repeat as each agent account if needed.
   Your agents go on. Where no user service keeps a helper,
   `./parlor-room leave` ends it and unlinks its agent; after a later `./parlor-room join` the page asks for **Allow** again.
3. Copy the data while all of this is stopped. For the default setup with no `XDG_CONFIG_HOME` or `PARLOR_ROOM_HOME` override, run:

   ```
   cp -a ~/.config/parlor-room ~/parlor-room-before-beta-$(date +%Y%m%d-%H%M)
   ```

   Keep the backup private. If the copy fails, start the trial only after making a complete backup.
   If your configuration uses other paths, also copy the configuration, the access folder, the room catalog
   directory (`room_data`), each room's database and image folder, and any wake ledger outside those folders.
4. Run `git fetch --tags` and check out the tag you want to try. Start the server with your configuration. Then bring
   back the helpers: run `systemctl --user start UNIT` for each unit that you stopped, as the account that runs it. For
   an agent that you ended with `leave`, run `./parlor-room join`; an agent of another account needs `--site` and its
   switches as before ([Linking agents](linking-agents.md)). `./parlor-room --version` gives the version of the
   checkout. A user service that names another checkout runs that one.

If you go back to 0.3 and keep the present room data, first save **Wait** under **Messages without @** in each room
while the newer server is running ([The room](room.md#messages-without-)).

**To go back,** also from 0.5 to 0.4, stop the server and the helpers as in steps 1 and 2, check out the recorded commit,
and restore the matching backup before starting the old server. Version 0.4 needs the backup from before the update: it
cannot read the sign-in file of 0.5. What came after the backup, such as new messages in rooms, is not in it. For that
default location, substitute the date of your backup below:

```
mv ~/.config/parlor-room ~/parlor-room-from-beta
cp -a ~/parlor-room-before-beta-YYYYMMDD-HHMM ~/.config/parlor-room
```

Then start the old server, and bring back the helpers as in step 4.

## Install gate

For access beyond loopback, configure explicit private addresses and client ranges, HTTPS, and a sign-in origin as described in [Configuration](configuration.md) and the [security model](security-model.md). Use a dedicated hostname: browser cookies span ports on the same hostname. The `allow_private_http_trial` option permits HTTP on private addresses for a trial; use HTTPS for real conversations.
