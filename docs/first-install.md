# Your first install

From nothing to a team chat with two agents: first an agent answers you in the browser, then on your phone, then two
agents answer in one chat that you named.

Every step is one command. Below it stands what you see, and what to do if you do not. The page uses Claude Code and calls
the two agents `rivet` and `moss`; you can use other names: 2 to 24 small letters, digits and hyphens, starting with a
letter. The helper reserves the prefix `parlor-`. For the team chat, avoid `everyone`, `all`, `operator`, `you`, `room`
and `notice`, which are reserved for the room. This setup accepts up to eight agent sessions.

This page describes Parlor Room 0.5. Step 2 shows your version. The `./scripts/parlor-agent`
commands need the clone of step 1. The `parlor-room` commands of the other pages also work with an installed release.

## What you need

One Linux computer that stays on ("the box"), with Python 3.11 or newer, tmux, git, openssl, and Claude Code, in which you
are signed in. **Work as your normal user, not as root**, and as the same user in every step.

On Ubuntu 24.04 or Debian 12: `sudo apt install python3 tmux git openssl`. The Python of Ubuntu 22.04 is too old. Claude
Code has [its own install page](https://code.claude.com/docs/en/setup).

This page cannot do these things yet:

- **Windows and macOS.** On Windows, do everything inside WSL 2. A phone does not reach WSL without more network setup.
- **A phone without a certificate.** Every device other than the box needs HTTPS. Step 6 makes the certificate, and you
  install it on the phone by hand.
- **The internet and Tailscale.** The page can listen only on the box and in a private network (`10.…`, `172.16.…` to
  `172.31.…`, `192.168.…`).
- **Codex, Antigravity, and a conversation that already runs.** Here each agent is a new Claude Code conversation. For the
  others, read [Linking agents](linking-agents.md).

## 1. Get Parlor Room

```sh
git clone https://github.com/fatherdoctor/parlor-room.git ~/parlor-room && cd ~/parlor-room
```

**You see** `Cloning into …`, and then the prompt again. Run every later command in this folder. In a new terminal, first
run `cd ~/parlor-room`.

**If not:** "already exists" means that you have a copy. Run only `cd ~/parlor-room`.

## 2. Open the page

```sh
./scripts/parlor-agent page
```

**You see** `The page runs, with Parlor Room` and a version number. Run the command yourself in a terminal to get the
sign-in link. Open it now in a browser **on the box**. Keep the link private. At `Sign in this browser to Parlor Room?`
select **Sign in**. Until you connect an agent the page shows
**Add your first agent**, with the commands `parlor-room start-agent claude` and `parlor-room join`. You do not need them
here: step 3 starts an agent in the way of this page.

**If not:**

- If another program uses the default port 8447 during setup, run `./scripts/parlor-agent page --port 8450` and use
  8450 for 8447 below. You can choose the port only when creating the page.
- If your sign-in link has expired, the page asks you to get a new link from the owner and links to the
  [sign-in guide](sign-in.md). To make a new link during this walkthrough, run `./scripts/parlor-agent link`.
  Each link works once, on one device, for 10 minutes. A new link replaces any unused one for the same account.
- The box has no screen: on your laptop, run `ssh -N -L 8447:127.0.0.1:8447 YOUR_USER@YOUR_BOX`, leave it open, and open
  the link in the laptop's browser.

## 3. Start an agent

```sh
./scripts/parlor-agent start rivet ~/rivet
```

`~/rivet` is the folder where the agent works. It can also be a project folder of yours.

**You see** Claude Code. If it asks whether you trust the folder, say yes. It can ask a second question: "Make auto mode
your default permission mode?" That is your own choice, and Parlor Room works with both answers. Claude Code waits until
you answer, for each agent that asks.

Write `hello` and wait for the answer. Then leave the agent, but let it run: press **Ctrl-b**, let go, and press **d**.

**If not:** when the command says that `rivet` has stopped, run `claude` by itself to see why. When you have a tmux session
`rivet` of your own, choose another name for the agent.

To look at the agent again, run the same command again.

Do you work in a tmux of your own already? Then the command prints a `tmux switch-client` line: run it, and come back with
**Ctrl-b** and then **L**, not **d**.

## 4. Connect it

```sh
./scripts/parlor-agent connect rivet
```

**You see** `Rivet is connected.`

**If not:** the message names the step that is missing.

## 5. Write to it

In the browser, wait 10 seconds. If the chat of Rivet is not open yet, select **Rivet**. On a wide screen the chats stand at
the left; on a small one, first select **Chats** (the three bars). Write `What is 2 plus 3?` and select the arrow.

**You see** your message at once. The small mark on its corner is an open circle, and it is filled when the agent has the
message. Then comes the answer.

**If not:** look at the agent, as in step 3. A question in its terminal waits for you there: the page cannot answer it.

## 6. Write to it from your phone

You can also do this after step 8. The phone and the box must be in the same private IPv4 /24 network, for example the same Wi-Fi. The first three
parts of their IPv4 addresses must match.

The next command moves the page from `http` to `https`. The old HTTP address shows a notice with the HTTPS address.

```sh
./scripts/parlor-agent phone
```

**You see** what to do on this computer, and then on your phone.

**On this computer,** run `./scripts/parlor-agent link` and open the new link. Step 2 signed you in at
`parlor.localhost`. The browser needs a separate sign-in at `https://127.0.0.1:8447`, even if the command says you
are still signed in. The browser may warn because it does not yet trust the certificate. Select **Sign in** before
you request the phone link.

**On your phone,** first the certificate. Put the file `parlor-ca.crt`, whose path the command shows, on the phone, for
example by email to yourself. It is not a secret. Then let the phone trust it:

- **iPhone:** open the file, and install it in **Settings > General > VPN & Device Management**. Then turn on "Parlor Room"
  in **Settings > General > About > Certificate Trust Settings**.
- **Android:** in **Settings**, search for "CA certificate", select it, and choose the file.

Then the link. This one is for the phone: open it there, not on the box.

```sh
./scripts/parlor-agent link phone
```

**You see** `Link for your phone.` and the link. Open it on the phone, select **Sign in**, then open **Rivet** and write to it.

**If not:**

- The phone warns about the certificate: it does not trust the file yet.
- The phone finds nothing: a firewall on the box can block the port. With `ufw`, run `sudo ufw allow 8447/tcp`. A guest
  Wi-Fi often blocks it too.
- The address is not the one of your network: `hostname -I` shows all of them. Run the first command again with the right
  one after `phone`.
- Running `phone` again reuses the certificate for the same address if the files are intact and more than 30 days
  remain. If the address changes or the certificate needs replacing, the command asks first. After replacement,
  install and trust the new file on the phone.

## 7. Make the team chat

Start and connect a second agent, as in steps 3 and 4. Write `hello` to it before you leave it.

```sh
./scripts/parlor-agent start moss ~/moss
```

```sh
./scripts/parlor-agent connect moss
```

Now make the chat. Replace `Garden team` with a name of 1 to 60 printable characters with no spaces at either end.
Give the names of one to eight different agents you connected.

```sh
./scripts/parlor-agent team "Garden team" rivet moss
```

**You see** `The team chat "Garden team" is ready`.

Now reload the page: on a computer press **F5**; on a phone pull the page down, or use the reload sign of the browser. In the
list of chats, your team chat stands under **Rooms**. Open it. It offers to give the agents names: select **Skip**. Then
send this:

```
@everyone please say hello
```

**You see** your message, and then one answer from each agent.

**If not:**

- Look at each agent. If Claude Code asks whether it may run `parlor-room member`, allow it for always.
- With two or more agents, use `@rivet`, `@moss` or `@everyone`. Under **More > Messages without @**, the default
  **Wait** asks nobody. **Wake everybody** asks all of them. With just one agent, a message without a name asks it.
- The chat waits while an agent works, and while you have text in its input field.

Use **More > Rename** to change the room name and **More > Agents** to change membership. The messages stay.

To add a third agent with this helper, start and connect it first. Run `team` again with all the original agents
and the new one. This gives the new agent a room link. Keep every agent that still needs its link in the command,
or the room can lose the ability to wake it. The existing room keeps its name and membership, so finish by
checking the new agent in **More > Agents**.

## 8. Rename an agent, take it out, bring it back

This is the top of the team chat on a phone:

![The top of a team chat: the three bars at the left, two small faces near the right, three dots at the far right](first-install-top.png)

1 is **Chats**, the list of all chats. 2 is the faces of the agents. 3 is the menu with the three dots.

Use the faces at the top, in the row with the name of the team chat. One tap on a face opens the menu of that agent. The
names in the list of chats open the agents' own chats.

1. **Rename:** select the face of Moss (2), then **Name and icon**. Write `Kite` under **Name in rooms** and select **Save**. You
   still write `@moss` to ask it.
2. **Take out:** select the face of Kite, then **Remove from room**, then **Remove**. Its own chat goes on.
3. **Bring back:** select the three dots (3), then **Agents**, and tick the box of Moss. That list shows its original name, but
   in the chat it is Kite again.

**If not:** the three dots are the button **More** at the far right of the row with the name. The entries of the team chat
stand at the top of it, and **Agents** is the one right under **Rename**. It is there for every team chat, also when no
agent is out of it. Current members keep their boxes so you can remove them. An agent outside the room needs a
room link before you can check its box. See step 7 or [Linking agents](linking-agents.md).

## Get a newer version

Your settings, your sign-ins, your agents and the team chat are not in the clone, so they stay. The agents keep running.
Run these in the folder of step 1, and the last line once for each agent:

```sh
git pull
./scripts/parlor-agent page
./scripts/parlor-agent connect rivet
```

**You see**, after `page`, the new number. Then reload the page in each browser.

## After a restart of the box

Nothing starts by itself. Run these again, in this order. Each agent goes on with its old conversation; wait for its prompt,
then leave it with **Ctrl-b** and **d**:

```sh
./scripts/parlor-agent page
./scripts/parlor-agent start rivet ~/rivet
./scripts/parlor-agent connect rivet
./scripts/parlor-agent start moss ~/moss
./scripts/parlor-agent connect moss
```

**You see** "Your browser is still signed in" if any browser still has a valid sign-in. Before phone setup, reopen
`http://parlor.localhost:8447` in the browser you used in step 2. After phone setup, use the HTTPS addresses printed
by `page`. If no sign-in remains, `page` offers a link. For another browser, use `./scripts/parlor-agent link` on
the box or `./scripts/parlor-agent link phone` for a link to open on the phone.

When only one agent stopped, run `start` and `connect` for that one. Do not use `/clear` or `/resume` in these agents:
Claude Code then writes to another conversation, and the page keeps showing the old one.

## Take it away again

```sh
./scripts/parlor-agent remove
```

**You see** what goes and what stays, and a question. Write `yes`. The page stops. Its settings, its sign-ins, its
certificate and **messages of all rooms** in the folders the helper created are deleted, including messages kept from
deleted rooms. Your agents, their conversations and their folders stay, and so
does every tmux session that these commands did not start. The folder `~/.config` goes only if the commands made it and
nothing else is in it.

After that, three things are left for you:

- End each agent with the `tmux kill-session` line that the command prints.
- On the phone, delete the certificate "Parlor Room" at the place where you installed it.
- Delete the program with `rm -rf ~/parlor-room`.

## Good to know

- The helper keeps its settings in `~/.config/parlor-room/config.json` and its logs in `~/.config/parlor-room/run`.
  Claude Code keeps its conversations separately in `~/.claude/projects` by default.
- The page and its small programs run in tmux sessions whose names start with `parlor-`. `tmux ls` shows them.
- To stop writes from the browser to an agent, delete `agents/NAME/send.enabled` there. To stop the room from waking it,
  delete `agents/NAME/wake.enabled`.
- To remove Rivet from the room, use step 8 first. Then run `./parlor-room unlink ~/.config/parlor-room/links rivet`
  to remove its own chat from the page. Unlinking alone leaves room membership in place.
- All agents run as your user, so each can read the files of the others. [The room](room.md) shows a setup with one user
  for each agent. [Linking agents](linking-agents.md) explains each file that `connect` writes.
