# Setup and recovery

How to start Parlor Room, give a browser access, change site settings, recover a configuration that no longer loads
and take the room away. The [README](../README.md) has the short version.

## Start the room

Run `./parlor-room setup` in a terminal as your normal Linux user. It asks for a site name and whether to start
the server. A new site uses the first free loopback port from 8447 through 8457. Setup offers to link up to eight
new agents it finds. Select **Allow** for requests on the page. Use `--yes` to take defaults without setup prompts.
Add `--yes` too when you pass an option such as `--port` or `--name` and still want setup to start the server and
print a sign-in link: with an option and no `--yes`, setup only writes the configuration file.

Setup can print SSH forwarding instructions if your browser is on another computer. Open the one-use link and
select **Make a passkey** if offered, or **Sign in** for a browser sign-in link. Keep the link out of logs and
shell history. If a browser is already signed in, setup prints the address and the command to enroll another device.

When a systemd user service starts successfully, Parlor Room starts at sign-in. If setup suggests
`loginctl enable-linger`, that also lets the service start at boot and keep running after sign-out. Otherwise,
setup can start a background process and prints the restart command. Run `parlor-room doctor` to check the site and agents.

On Windows, use WSL 2 for the room. On native Windows the named-pipe modules and read-only Codex link can show
one Codex conversation. See [Linking agents](linking-agents.md) for that setup.

## Get a newer version

**Make a copy before the update.** Version 0.4 cannot read the sign-in file of 0.5, so the way back to 0.4 needs that
copy. No later step can make it.

If you run a site with an explicit configuration file (for example a second site), pass that file's path as `CONFIG`
in the start, check and sign-in commands below (or keep `PARLOR_ROOM_HOME` exported for an
[isolated copy](two-copies.md)). Without a path, `serve`, `doctor`, `enroll-device` and `key` use the default site
(`site.json` in `$XDG_CONFIG_HOME/parlor-room` or `~/.config/parlor-room`; `doctor` can also pick up an older
`config.json` there), which either stops with “No site yet.” or acts on your everyday site instead of the chosen one.

1. Stop Parlor Room and copy its data: steps 1 to 3 of [Try a beta, and go back](#try-a-beta-and-go-back). If you stop
   an agent's helper with `leave` in step 2, check its permission switch first so you know whether to turn it back on
   after rejoining.
2. From the checkout, run `git pull` if you are on a branch. If you checked out a release tag, `git pull` stops with
   “You are not currently on a branch.” From that checkout run `git fetch --tags`, then `git checkout vX.Y.Z`,
   substituting the release tag you want.
3. Start the new version with your chosen site configuration: `systemctl --user start parlor-room` for a user service,
   `./parlor-room serve` for the default site without a user service, or `./parlor-room serve CONFIG` for an explicit
   configuration file. Then bring back the helpers as in step 4 of
   [Try a beta, and go back](#try-a-beta-and-go-back), and check the permission switch for any agent that you rejoined.
4. Run `./parlor-room doctor` for the default site, or `./parlor-room doctor CONFIG` for an explicit configuration file
   (in a second terminal if `serve` runs in the first). When it names no fault, open the saved address and send a
   message in the chat of an agent.

Doctor also names a Claude Code agent whose session was switched on for page answers before this update: the settings
file of that session still holds the tools of that day, so its questions and plans stay in the terminal. For each one
that it names, run `parlor-room permissions on NAME` as the account of that agent, and then start that one session
again with the line that the command prints
([Linking agents](linking-agents.md#answer-claude-codes-permission-questions-from-the-page)).

The update keeps the sign-ins, the agents, the settings and the rooms. A site from before 0.4 needs more for passkeys:
[Sign-in with passkeys](sign-in.md#coming-from-03) has the steps.

If you cannot sign in on a browser after the update, add that device first before resetting access:

- With passkeys on, sign in with a working passkey, or on another signed-in device open **Settings** > **Devices** >
  **Add a device** ([Sign-in with passkeys](sign-in.md#a-second-device)).
- From your terminal, issue a link without resetting access by running `./parlor-room enroll-device` for the
  default site, or `./parlor-room enroll-device CONFIG` for an explicit configuration file (add `ORIGIN` if the site has
  neither a `sign_in` block nor a loopback host, and `--account ID` if more than one account is enabled). At the
  four-browser limit, completing passkey enrollment signs out the account's oldest browser; an ordinary link is refused.

Reset access only when no working sign-in or passkey remains, and make sure the command targets the site you mean so
you do not sign out a different site. **Warning:** resetting access revokes existing credentials on that site. In link
mode it immediately drops every browser session and pending sign-in link on that site with no prompt. In passkey mode
it asks for confirmation and then removes the selected owner's passkeys, browser sessions and pending links everywhere.
When you are ready to reset, run `./parlor-room key` for the default site, or `./parlor-room key CONFIG` for an
explicit configuration file, as [Browser access](#browser-access) says.

## Start the room by hand

For an explicit configuration path, first run `./parlor-room setup /path/to/local-config.json`, then
`./parlor-room serve /path/to/local-config.json`. With the server running, open a second terminal for the
sign-in command below. The explicit-path form writes the configuration and exits. The site has no grant for agents
and starts in link mode: run `./parlor-room key CONFIG` for the first sign-in link, and then
`./parlor-room passkeys on CONFIG` if you want passkeys. Create the configuration's
parent directory first and keep the configuration and access files outside the checkout. With no path,
`serve`, `check`, `doctor`, `key`, `enroll-device` and `passkeys` use `site.json` in
`$XDG_CONFIG_HOME/parlor-room` for an absolute `XDG_CONFIG_HOME`, or `~/.config/parlor-room` by default (`doctor` also
falls back to an older `config.json` there if `site.json` is absent). Pass the same configuration path to each command
when working with an explicit configuration file. An isolated copy uses its [own directory](two-copies.md).

## Browser access

With [passkeys](sign-in.md) on, `key` and `enroll-device` print a link that makes a passkey, and `key` removes the
owner's passkeys first, after a question. What follows about links and cookies holds in both cases unless said there.

To add a phone or desktop without resetting access, run `./parlor-room enroll-device /path/to/local-config.json`
from an operator terminal (or use **Settings** > **Devices** > **Add a device** on a signed-in passkey device). At the
four-browser limit, completing passkey enrollment signs out the account's oldest browser; an ordinary link is refused. Reset
access only when you need to replace it, and pass the configuration path of the site you mean so you do not reset the
default site: in link mode a reset revokes all sign-in links and browser sessions on that site immediately with no
prompt, and in passkey mode it asks for confirmation and then removes the selected owner's passkeys, sessions and links
everywhere. To reset that site's access from an operator terminal, run
`./parlor-room key /path/to/local-config.json`. If the configuration has a `sign_in` block, the link uses that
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

1. Record the current checkout with `git log -1 --format=%H`. Stop Parlor Room before backing it up.
   For a user service, run `systemctl --user stop parlor-room`. For a page that the older `scripts/parlor-agent`
   started, run `tmux kill-session -t =parlor-page`.
   Use Ctrl-C for a foreground server. For a background server, stop the process serving your configuration.
2. Stop the helpers of this site too, because they write into its folder. List them with
   `systemctl --user list-units 'parlor-room-attend-*'`, and inspect each with `systemctl --user cat UNIT`:
   its log path identifies the agent folder. In that folder, check the `link` path in `helper.json` to find the site
   it serves. Stop each matching unit with `systemctl --user stop UNIT`. Repeat as each agent account if needed.
   Your agents go on, and stopping a user service alone keeps page answers for permission questions as they were.
   Where no user service keeps a helper, first check whether page answers are on with
   `parlor-room permissions status NAME` as the agent's account if you use them: `./parlor-room leave` ends the helper,
   unlinks its agent and turns page answers off. After a later `./parlor-room join`, the page asks for **Allow** again
   and page answers stay off until you turn them back on yourself.
3. Copy the data while all of this is stopped. For the default setup with no `XDG_CONFIG_HOME` or `PARLOR_ROOM_HOME` override, run:

   ```
   cp -a ~/.config/parlor-room ~/parlor-room-before-beta-$(date +%Y%m%d-%H%M)
   ```

   Keep the backup private. If the copy fails, start the trial only after making a complete backup.
   If your configuration uses other paths, also copy the configuration, the access folder, the room catalog
   directory (`room_data`), each room's database and image folder, and any wake ledger outside those folders.
4. Run `git fetch --tags` and check out the tag you want to try. Start the server with your chosen configuration
   (`systemctl --user start parlor-room`, `./parlor-room serve`, or `./parlor-room serve CONFIG`). Then bring back the
   helpers: run `systemctl --user start UNIT` for each unit that you stopped, as the account that runs it. For an agent
   that you ended with `leave`, run `./parlor-room join` (an agent of another account needs `--site` and its switches as
   before; see [Linking agents](linking-agents.md)) and press **Allow** on the page when asked. If that agent used page
   answers for permission questions, check `parlor-room permissions status NAME` as the agent's account: rejoining
   leaves that switch off, so questions stay in the terminal until a person turns it back on from their own terminal
   with `parlor-room permissions on NAME`
   ([Claude Code](linking-agents.md#answer-claude-codes-permission-questions-from-the-page),
   [Antigravity CLI](linking-agents.md#answer-antigravity-cli-permission-questions-from-the-page)).
   `./parlor-room --version` gives the version of the checkout. After moving the checkout, run `./parlor-room doctor`
   from the new folder first, because the installed command can still belong to the old folder. Doctor names the folder
   a user service runs from. To repair it, run `./parlor-room setup` from the new folder, then `./parlor-room join` for
   each agent. Run `./parlor-room doctor` again from the new folder. For a helper that still runs from the old folder it
   prints the `systemctl --user restart` command that starts it from the new folder.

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

Then start the old server with your chosen configuration, and bring back the helpers as in step 4. For any agent that
you ended with `leave` before the backup or before going back, check `parlor-room permissions status NAME` after
rejoining and turn page answers back on yourself with `parlor-room permissions on NAME` if that version supports them
and you want them. The settings file of a session keeps the tools that the version which wrote it knows, so one that
you switched on under 0.6 reads as old under 0.5 as well: run the same command under 0.5 once more, and then start that
one session again, as [Get a newer version](#get-a-newer-version) says.

## Install gate

For access beyond loopback, configure explicit private addresses and client ranges, HTTPS, and a sign-in origin as described in [Configuration](configuration.md) and the [security model](security-model.md). Use a dedicated hostname: browser cookies span ports on the same hostname. The `allow_private_http_trial` option permits HTTP on private addresses for a trial; use HTTPS for real conversations.

## Remove Parlor Room

Do these steps in this order. Each one takes something away that the next one cannot bring back.

1. Run `./parlor-room leave` once for each agent of the site, in a terminal of the account that linked it. It takes
   the link of the agent away from the site, and with it the token of that agent, its helper and the unit of that
   helper, the rule that the helper put into the settings of the agent, and the sockets that it left behind. A
   refusal of the page holds after `leave`, so the token of an agent you refused stays. The session of the agent goes
   on and its work folder stays, so end each agent in its own terminal when you want it gone
   ([Linking agents](linking-agents.md)).
2. Stop the server and take away its start at sign-in. With a user service, run
   `systemctl --user disable --now parlor-room`. For a server that you started yourself, use Ctrl-C, or end the
   background process that serves your configuration, as step 1 of [Try a beta, and go back](#try-a-beta-and-go-back)
   says. After this no browser can read the room or send to an agent.
3. Remove the unit files that `setup` and `join` wrote from `~/.config/systemd/user`: `parlor-room.service`, the unit
   of the server, and `parlor-room-attend-<tag>@.service`, the template from which `join` makes one unit for each
   agent, with the link that `default.target.wants` holds for an agent that you did not leave. No unit of the site
   starts with the computer after this.
4. Undo what kept the helpers with the computer. When you let this account linger, as
   [Linking agents](linking-agents.md#what-keeps-the-helper) says, turn it off again with `loginctl disable-linger`,
   or with `loginctl disable-linger ACCOUNT` when an administrator ran that line for you. When `join` printed a line
   that begins with `@reboot`, take that line out with `crontab -e`. A restart of the computer starts no helper then.
5. Delete the data folder and the checkout. The data folder holds the configuration, the access folder with the
   sign-ins, the links of the agents, the folder of each agent and the room catalog; for the default setup with no
   `XDG_CONFIG_HOME` or `PARLOR_ROOM_HOME` override it is `~/.config/parlor-room`:

   ```
   rm -rf ~/.config/parlor-room
   ```

   A configuration can name a room database, the images beside it and a wake ledger in another folder; those stay
   where you put them. Then delete the folder that you cloned.

These steps take Parlor Room away, not the agents: an agent that you do not end in step 1 goes on, and the
transcripts it writes stay in its own folder. The command `parlor-room` that setup put into a folder of your PATH
stays too; remove it with the rest when you want the name gone.
