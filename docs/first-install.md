# Your first install

From nothing to a team chat with two agents: first an agent answers you in the browser, then on your phone, then two
agents answer in one chat that you named.

Every step is one command. Below it stands what you see, and what to do if you do not. The page uses Claude Code and calls
the two agents `anna` and `ben`; you can use other names.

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

**You see** `The page runs.` and a link. Open the link in a browser **on the box**. The browser shows "No agents yet" and
the button **Add an agent**. You do not need the button.

**If not:**

- "Another program uses port 8447": run `./scripts/parlor-agent page --port 8450`, and write 8450 for 8447 below.
- The link works once, for 10 minutes. For a new one, run `./scripts/parlor-agent link`.
- The box has no screen: on your laptop, run `ssh -N -L 8447:127.0.0.1:8447 YOUR_USER@YOUR_BOX`, leave it open, and open
  the link in the laptop's browser.

## 3. Start an agent

```sh
./scripts/parlor-agent start anna ~/anna
```

`~/anna` is the folder where the agent works. It can also be a project folder of yours.

**You see** Claude Code. If it asks whether you trust the folder, say yes. Write `hello` and wait for the answer. Then
leave the agent, but let it run: press **Ctrl-b**, let go, and press **d**.

**If not:** when the command says that `anna` has stopped, run `claude` by itself to see why.

To look at the agent again, run the same command again.

## 4. Connect it

```sh
./scripts/parlor-agent connect anna
```

**You see** `Anna is connected.`

**If not:** the message names the step that is missing.

## 5. Write to it

In the browser, wait 10 seconds. If the chat of Anna is not open yet, select **Anna**. On a wide screen the chats stand at
the left; on a small one, first select **Chats** (the three bars). Write `What is 2 plus 3?` and send it.

**You see** your message, and then the answer.

**If not:** look at the agent, as in step 3. A question in its terminal waits for you there: the page cannot answer it.

## 6. Write to it from your phone

You can also do this after step 8. The phone and the box must be in the same private network, for example the same Wi-Fi.

```sh
./scripts/parlor-agent phone
```

**You see** the new address of the page, and the path of a file `parlor-ca.crt`. Put that file on your phone, for example
by email to yourself. It is not a secret. Then let the phone trust it:

- **iPhone:** open the file, and install it in **Settings > General > VPN & Device Management**. Then turn on "Parlor Room"
  in **Settings > General > About > Certificate Trust Settings**.
- **Android:** in **Settings**, search for "CA certificate", select it, and choose the file.

Now make a link for the phone, and open it there:

```sh
./scripts/parlor-agent link
```

**You see** the page on the phone. Select **Chats**, then **Anna**, and write to her.

**If not:**

- The phone warns about the certificate: it does not trust the file yet.
- The phone finds nothing: a firewall on the box can block the port. With `ufw`, run `sudo ufw allow 8447/tcp`. A guest
  Wi-Fi often blocks it too.
- The address is not the one of your network: `hostname -I` shows all of them. Run the first command again with the right
  one after `phone`.

On the box, the page is now at `https://127.0.0.1:8447`, with `https`. That browser warns too, until it trusts the file.

## 7. Make the team chat

Start and connect a second agent, as in steps 3 and 4. Write `hello` to it before you leave it.

```sh
./scripts/parlor-agent start ben ~/ben
```

```sh
./scripts/parlor-agent connect ben
```

Now make the chat. `Garden team` is its name: write your own.

```sh
./scripts/parlor-agent team "Garden team" anna ben
```

**You see** `The team chat "Garden team" is ready`. Reload the page in the browser. In the list of chats, your team
chat stands under **Rooms**. Open it. It offers to give the agents names: select **Skip**. Then send this:

```
@everyone please say hello
```

**You see** your message, and then one answer from each agent.

**If not:**

- Look at each agent. If Claude Code asks whether it may run `parlor-room member`, allow it for always.
- An agent answers only when you name it: `@anna`, `@ben` or `@everyone`.
- The chat waits while an agent works, and while you have text in its input field.

For another name, or for a third agent, run the `team` command again with the new name and all the agents. The messages
stay.

## 8. Rename an agent, take it out, bring it back

In the team chat, select a face at the top. On a phone, the faces open a list first: select the agent there.

1. **Rename:** select Ben, then **Rename**. Write `Benny` under **Name** and select **Save**. You still write `@ben` to ask
   him.
2. **Take out:** select Benny, then **Remove from room**, then **Remove**. His own chat goes on.
3. **Bring back:** on a phone, first select **Close** on the list. Select **⋮** at the top right, then **Add an agent**,
   then **Ben**: this list shows the first name. You read "Ben is in the room again." Close the list.

**If not:** **Add an agent** is in that menu only while the team chat is open and an agent is out of it.

## After a restart of the box

Nothing starts by itself. Run these again, in this order. Each agent goes on with its old conversation; wait for its prompt,
then leave it with **Ctrl-b** and **d**:

```sh
./scripts/parlor-agent page
./scripts/parlor-agent start anna ~/anna
./scripts/parlor-agent connect anna
./scripts/parlor-agent start ben ~/ben
./scripts/parlor-agent connect ben
```

When only one agent stopped, run `start` and `connect` for that one. Do not use `/clear` or `/resume` in these agents:
Claude Code then writes to another conversation, and the page keeps showing the old one.

## Good to know

- Everything is in `~/.config/parlor-room`, and only your user can read it. The logs are in its folder `run`: look there
  first when something is wrong.
- The page and its small programs run in tmux sessions whose names start with `parlor-`. `tmux ls` shows them.
- To stop writes from the browser to an agent, delete `agents/NAME/send.enabled` there.
- To take an agent off the page, run `./parlor-room unlink ~/.config/parlor-room/links anna`.
- All agents run as your user, so each can read the files of the others. [The room](room.md) shows a setup with one user
  for each agent. [Linking agents](linking-agents.md) explains each file that `connect` writes.
