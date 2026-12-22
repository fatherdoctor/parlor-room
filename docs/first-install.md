# Your first install

This page takes you from nothing to a team chat with two agents:

1. You write to an agent from your browser, and it answers (steps 1 to 5).
2. You do the same from your phone (step 6).
3. You make a team chat, give it a name, and both agents answer in it (steps 7 and 8).

Copy each block as it is and run it, from top to bottom. After each block you read what the screen shows, and what to do
if it does not. The page uses Claude Code. It calls the two agents `anna` and `ben`; you can use other names.

## Before you start

You need one Linux computer, called "the box" here. It must stay on. **Work as your normal user, never as root**, and
use the same user for every step.

```sh
id -u; python3 --version; /usr/bin/tmux -V; git --version; openssl version; claude --version
```

**You see** a number that is not `0`, then Python 3.11 or newer, tmux 3.2 or newer, and a version of each other program.

**If not:** install what is missing with your package manager (`sudo apt install python3 tmux git openssl`). Ubuntu 22.04
has a Python that is too old; Ubuntu 24.04 and Debian 12 are fine. Claude Code has
[its own install page](https://code.claude.com/docs/en/setup). Run `claude` once by itself and sign in.

What this page cannot do:

- **Windows and macOS.** The room needs Linux. On Windows, do everything inside WSL 2. A phone does not reach WSL
  without more network setup, which this page does not cover.
- **A phone with no preparation.** Any device other than the box needs HTTPS and a certificate that the device trusts.
  Step 6 makes one for your home or office network.
- **The internet and Tailscale addresses.** Parlor Room listens only on the box itself and on private addresses
  (`10.…`, `172.16.…` to `172.31.…`, `192.168.…`).
- **A conversation that already runs, Codex and Antigravity.** This page starts a new Claude Code conversation for each
  agent. For the others, read [Linking agents](linking-agents.md) after this page.
- **Start by itself after a reboot.** You run a few commands again: see [After a restart](#after-a-restart).

## 1. Get Parlor Room

```sh
git clone --branch v0.2.1 https://github.com/fatherdoctor/parlor-room.git ~/parlor-room
mkdir -p ~/.local/bin
printf '#!/bin/sh\nexec ~/parlor-room/parlor-room "$@"\n' > ~/.local/bin/parlor-room
chmod +x ~/.local/bin/parlor-room
export PATH="$HOME/.local/bin:$PATH"
parlor-room --help | head -n 1
```

**You see** a long note from git about a "detached HEAD", which is fine, and at the end a line that starts with
`usage: parlor-room`.

**If not:** if git says that the folder exists, you have a copy already: move it away and run the block again.

In a new terminal, `parlor-room: command not found` means that you need the `export PATH` line again.

## 2. Make the helper

An agent that you can write to needs several small files and two small programs beside it. This helper makes them for
you. It is one block: copy all of it, down to the last line.

```sh
cat > ~/.local/bin/parlor-agent <<'END_OF_HELPER'
#!/usr/bin/env python3
"""parlor-agent page | start NAME FOLDER | connect NAME | team "CHAT NAME" NAME NAME... | phone ADDRESS"""
import hashlib, ipaddress, json, os, re, secrets, shlex, socket, subprocess, sys, time, uuid
from pathlib import Path

HOME = Path.home()
REPO, BASE = HOME / "parlor-room", HOME / ".config/parlor-room"
CONFIG, LINKS, RUN = BASE / "config.json", BASE / "links", BASE / "run"
CHATS = HOME / ".claude/projects"
sys.path.insert(0, str(REPO))
from parlor_room.config_store import read_config, save_config
from parlor_room.sessions import Settings
from parlor_room.terminal_owner import command_matches, pane_descendants, process_command, process_identity

UID = os.getuid()
os.umask(0o077)


def tmux(*words, check=True):
    done = subprocess.run(["/usr/bin/tmux", *words], capture_output=True, text=True)
    if check and done.returncode:
        sys.exit(f"tmux: {done.stderr.strip()}")
    return done.stdout.strip()


def write(path, value):
    path.write_text(value if isinstance(value, str) else json.dumps(value, indent=2) + "\n")
    path.chmod(0o600)


def answers(address):
    kind = socket.AF_UNIX if isinstance(address, str) else socket.AF_INET
    with socket.socket(kind) as probe:
        return probe.connect_ex(address) == 0


def background(name, address, *words):
    """Run a program in a tmux session of its own, in place of an older one, and wait until it listens."""
    log = RUN / f"{name}.log"
    tmux("kill-session", "-t", f"={name}", check=False)
    time.sleep(1)
    if isinstance(address, tuple) and answers(address):
        sys.exit(f"Another program uses port {address[1]}")
    log.write_text("")
    tmux("new-session", "-d", "-s", name, f"PYTHONPATH={shlex.quote(str(REPO))} exec python3 -m {shlex.join(words)} "
                                          f"2>>{shlex.quote(str(log))}")
    for _ in range(50):
        time.sleep(0.2)
        if answers(address):
            return
    sys.exit(f"{name} did not start. Its last words:\n{log.read_text()[-800:]}")


def folder(name):
    if not re.fullmatch(r"[a-z][a-z0-9-]{1,23}", name):
        sys.exit("An agent's name is 2 to 24 small letters, digits and hyphens, and starts with a letter")
    return BASE / "agents" / name


def page():
    """Let this user link its agents, then start or restart the page."""
    for path in (LINKS, RUN):
        path.mkdir(exist_ok=True)
    CHATS.mkdir(parents=True, exist_ok=True)
    config = read_config(CONFIG)
    if not config.get("registrations"):
        config["registrations"] = [{"uid": UID, "dir": str(LINKS), "providers": ["claude"],
                                    "roots": [str(CHATS), str(BASE)], "max_sessions": 8, "send": True}]
        save_config(CONFIG, config, Settings)
    background("parlor-page", (config["binds"][0], config["port"]), "parlor_room", "serve", str(CONFIG))
    print("The page runs.")


def start(name, work):
    """Start Claude Code in tmux, with a fixed conversation and the right to use the room."""
    own, work = folder(name), Path(work).expanduser().absolute()
    own.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    if not (own / "conversation").exists():
        write(own / "conversation", str(uuid.uuid4()))
    chat = (own / "conversation").read_text()
    known = any(CHATS.glob(f"*/{chat}.jsonl"))
    tmux("new-session", "-d", "-s", name, "-x", "120", "-y", "40", "-c", str(work),
         "-e", f"PARLOR_ROOM_MEMBER={own / 'member.json'}", "-e", f"PATH={HOME / '.local/bin'}:{os.environ['PATH']}",
         shlex.join(["claude", "--allowedTools", "Bash(parlor-room member *)",
                     "--resume" if known else "--session-id", chat]))
    print(f"{name} runs. Look at it: tmux attach -t {name}")


def connect(name):
    """Register the running agent, start its two endpoints and link it to the page."""
    own = folder(name)
    if not (own / "conversation").exists():
        sys.exit(f"Start it first: parlor-agent start {name} FOLDER")
    chat = next(CHATS.glob(f"*/{(own / 'conversation').read_text()}.jsonl"), None)
    if chat is None:
        sys.exit(f"{name} has no conversation yet. Run tmux attach -t {name}, write hello, and wait for the answer.")
    pane, pane_pid, server = tmux("list-panes", "-t", f"={name}:", "-F",
                                  "#{pane_id} #{pane_pid} #{socket_path}").splitlines()[0].split(" ", 2)
    pid = next((pid for pid, _, _ in pane_descendants(int(pane_pid), UID)
                if command_matches(*(process_command(pid, UID) or ("", [])), ("claude",))), None)
    if pid is None:
        sys.exit(f"Claude Code does not run in the tmux session {name}")
    # The tag belongs to the whole tmux server, so all agents in it share one.
    tag = tmux("show-options", "-s", "-q", "-v", "@parlor_room_owner") or secrets.token_hex(16)
    tmux("set-option", "-s", "@parlor_room_owner", tag)
    if not (own / "token").exists():
        write(own / "token", secrets.token_hex(32) + "\n")
    for switch in ("send.enabled", "wake.enabled"):
        write(own / switch, "enabled\n")
    write(own / "member.json", {"id": name, "room": "team", "kind": "local", "socket": str(RUN / "team.sock"),
                                "console_uid": UID, "token_file": str(own / "token")})
    write(own / "session.json", {
        "provider": "claude", "owner_tag": tag, "session_name": name, "tmux_socket": server, "pane": pane,
        "owner_process": {"pid": pid, "start_ticks": process_identity(pid, UID)[1]},
        "gate_socket": str(own / "send.sock"), "transcript": str(chat), "input_lock": str(own / "input.lock"),
        "caller_uid": UID, "automatic": {
            "pane_pid": int(pane_pid), "pane_start_ticks": process_identity(int(pane_pid), UID)[1],
            "enable_file": str(own / "send.enabled")}})
    write(own / "wake.json", {
        "registration": str(own / "session.json"), "wake_socket": str(own / "wake.sock"), "caller_uid": UID,
        "enable_file": str(own / "wake.enabled"), "stamp_file": str(own / "wake.stamp"),
        "member_file": str(own / "member.json")})
    background(f"parlor-{name}-send", str(own / "send.sock"), "parlor_room.terminal_owner", str(own / "session.json"))
    background(f"parlor-{name}-wake", str(own / "wake.sock"), "parlor_room.room.wake_owner", str(own / "wake.json"))
    subprocess.run([str(REPO / "parlor-room"), "link", str(LINKS), "--provider", "claude", "--id", name,
                    "--label", name.capitalize(), "--transcript", str(chat), "--pid", str(pid),
                    "--send", "--input-socket", str(own / "send.sock")], check=True)


def team(label, *names):
    """Make the team chat, or change its name and its agents, and restart the page."""
    if not names:
        raise TypeError
    members = []
    for name in names:
        if not (folder(name) / "token").exists():
            sys.exit(f"Connect it first: parlor-agent connect {name}")
        token = (folder(name) / "token").read_text().strip()
        members.append({"session": name, "handle": name, "wake_socket": str(folder(name) / "wake.sock"),
                        "token_sha256": hashlib.sha256(token.encode()).hexdigest()})
    (BASE / "data").mkdir(exist_ok=True)
    config = read_config(CONFIG)
    config["rooms"] = [{"id": "team", "label": label, "database": str(BASE / "data/team.sqlite3"),
                        "member_socket": str(RUN / "team.sock"), "members": members}]
    save_config(CONFIG, config, Settings)
    page()


def phone(address):
    """Make a certificate for this private address and serve the page there with HTTPS."""
    address = str(ipaddress.IPv4Address(address))
    with socket.socket() as probe:
        probe.bind((address, 0))  # Refused when this computer does not have the address.
    keys = BASE / "https"
    keys.mkdir(exist_ok=True)
    write(keys / "names", f"subjectAltName=IP:{address},IP:127.0.0.1\nextendedKeyUsage=serverAuth\n"
                          "basicConstraints=CA:FALSE\nkeyUsage=digitalSignature,keyEncipherment\n"
                          "authorityKeyIdentifier=keyid\n")
    new = ["-newkey", "rsa:2048", "-nodes"]
    for words in (["req", "-x509", *new, "-days", "800", "-subj", "/CN=Parlor Room", "-addext",
                   "keyUsage=critical,keyCertSign,cRLSign", "-keyout", "ca.key", "-out", "parlor-ca.crt"],
                  ["req", *new, "-subj", f"/CN={address}", "-keyout", "page.key", "-out", "page.csr"],
                  ["x509", "-req", "-in", "page.csr", "-CA", "parlor-ca.crt", "-CAkey", "ca.key", "-CAcreateserial",
                   "-days", "800", "-extfile", "names", "-out", "page.crt"]):
        subprocess.run(["openssl", *words], cwd=keys, check=True, capture_output=True)
    (keys / "ca.key").unlink()  # Nobody can make another certificate that your phone would trust.
    config = read_config(CONFIG)
    config.update(binds=["127.0.0.1", address], hosts=[f"{host}:{config['port']}" for host in ("127.0.0.1", address)],
                  clients=["127.0.0.1/32", str(ipaddress.ip_network(f"{address}/24", strict=False))],
                  certificate=str(keys / "page.crt"), private_key=str(keys / "page.key"))
    save_config(CONFIG, config, Settings)
    page()
    print(f"Its address is now https://{address}:{config['port']}\nPut this file on your phone: {keys / 'parlor-ca.crt'}")


verbs = {"page": page, "start": start, "connect": connect, "team": team, "phone": phone}
try:
    verbs[sys.argv[1]](*sys.argv[2:])
except (IndexError, KeyError, TypeError):
    sys.exit(f"Use: {__doc__}")
except (OSError, ValueError, subprocess.CalledProcessError) as error:
    sys.exit(f"parlor-agent: {error}")
END_OF_HELPER
chmod +x ~/.local/bin/parlor-agent
parlor-agent
```

**You see** a line that starts with `Use: parlor-agent page | start NAME FOLDER`.

**If not:** the block was not copied whole. Copy it again, from `cat` to the last `parlor-agent`.

The helper changes only `~/.config/parlor-room`, its own tmux sessions and one tmux option.
[What the helper made](#what-the-helper-made) is at the end of this page.

## 3. Open the page

```sh
mkdir -p ~/.config/parlor-room
parlor-room setup ~/.config/parlor-room/config.json
parlor-agent page
parlor-room key ~/.config/parlor-room/config.json http://127.0.0.1:8447
```

**You see** `Saved: site "Parlor Room", 0 session(s)` and two more lines, then `The page runs.`, one line for the log, and
a link that starts with `http://127.0.0.1:8447/#key=`.

**If not:** `Another program uses port 8447` means what it says. Run `rm ~/.config/parlor-room/config.json`, add
`--port 8450` to the end of the `setup` line, and write 8450 for 8447 on the rest of this page.

Open the link in a browser **on the box**. It works once, for 10 minutes. For a new one, run the last line again.

Does the box have no screen? Run this on your laptop, leave it open, and open the link in the laptop's browser:

```sh
ssh -N -L 8447:127.0.0.1:8447 YOUR_USER@YOUR_BOX
```

**You see** the name "Parlor Room", the words "No agents yet" and a button **Add an agent**. You do not need the button.

## 4. Start your first agent

```sh
parlor-agent start anna ~/anna
tmux attach -t anna
```

`~/anna` is the folder where the agent works. You can name a project folder of yours in its place.

**You see** Claude Code. If it asks whether you trust the folder, answer yes. Then write `hello` and wait for the answer.

**If not:** if tmux says that it cannot find the session, Claude Code has stopped. Run `claude` by itself to see why.
If tmux says "sessions should be nested with care", you are in tmux already: use `tmux switch-client -t anna`.

Leave the agent, but let it run: press **Ctrl-b**, let go, then press **d**.

## 5. Write to it from the browser

```sh
parlor-agent connect anna
```

**You see** `Linked anna. Parlor Room verifies it and adds it on its next read.`

**If not:** the message says what is missing. The usual one is "has no conversation yet": write `hello` to the agent first.

Go to the browser. After at most 10 seconds the chat **Anna** is there, with your `hello` in it. If it is not open, select
**Chats** (the three bars) and then **Anna**. Write `What is 2 plus 3?` and send it.

**You see** your message, and then the answer. The same words stand in the agent's terminal.

**If not:** look at the terminal with `tmux attach -t anna`. An open question there waits for you: answer it there, because
the page cannot.

**This works now: you write in a browser and your agent answers.**

## 6. Write to it from your phone

You can do steps 7 and 8 first and come back here.

The phone and the box must be in the same private network, for example the same Wi-Fi. Find the box's address:

```sh
hostname -I
```

**You see** one or more addresses. Take the one that starts with `192.168.`, `10.` or `172.`, usually the first. Write it
in place of `YOUR_ADDRESS` in every line from here on:

```sh
parlor-agent phone YOUR_ADDRESS
```

**You see** `The page runs.`, the new address, and the path of a file `parlor-ca.crt`.

**If not:** "Cannot assign requested address" means that the box does not have this address. Take another one.

Put the file `parlor-ca.crt` on your phone, for example by email to yourself. It is not a secret. Then let the phone
trust it:

- **iPhone:** open the file. In **Settings > General > VPN & Device Management**, install the profile. Then in
  **Settings > General > About > Certificate Trust Settings**, turn on "Parlor Room".
- **Android:** in **Settings**, search for "CA certificate", select it, and choose the file.

Now make a link for the phone:

```sh
parlor-room enroll-device ~/.config/parlor-room/config.json https://YOUR_ADDRESS:8447
```

**You see** one line for the log and a link that starts with `https://YOUR_ADDRESS:8447/#key=`. Open it on the phone within 10 minutes. It works
once. Then select **Chats**, select **Anna**, and write to her.

**If not:**

- The phone warns about the certificate: it does not trust the file yet. Do the step above again.
- The phone finds nothing: a firewall on the box may block the port. With `ufw`:
  `sudo ufw allow 8447/tcp`. A guest Wi-Fi often blocks this too.

On the box and through `ssh`, the page is now at `https://127.0.0.1:8447`, with `https`. That browser warns until it trusts
the same file.

## 7. Make the team chat

Start a second agent, as you did with the first:

```sh
parlor-agent start ben ~/ben
tmux attach -t ben
```

Trust the folder, write `hello`, wait for the answer, and press **Ctrl-b**, then **d**. Then connect it and make the chat.
"Garden team" is the name of the chat: write your own name there.

```sh
parlor-agent connect ben
parlor-agent team "Garden team" anna ben
```

**You see** `Linked ben. ...` and `The page runs.`

**If not:** the message names the agent to connect first.

In the browser or on the phone, reload the page and select **Chats**. Your chat stands under **Rooms**. Open it. It asks
you to give the agents names: select **Skip** for now. Send this:

```
@everyone please say hello
```

**You see** your message, and then one answer from each agent. In each terminal stands the line
`Run "parlor-room member read" now and answer in the room.` That is how the chat wakes an agent.

**If not:**

- An agent answers only when you name it: `@anna`, `@ben` or `@everyone`.
- Look at its terminal. If Claude Code asks whether it may run `parlor-room member`, allow it and do not let it ask again.
- The chat waits while an agent works, while text stands in its input field, and while its window is narrower than 62
  columns.

To give the chat another name later, or to add a third agent, run the `team` line again with the new name or with all the
agents. The messages stay.

## 8. Rename an agent, take it out, bring it back

All of this is in the page, in your team chat. On a phone, select the faces at the top first; they open the list of members.

1. **Rename.** Select the face of Ben, then **Rename**. Write `Benny` under **Name** and select **Save**. The chat now
   shows Benny. You still write `@ben` to ask him.
2. **Take out.** Select the face of Benny, then **Remove from room**, then **Remove**. His face is gone. His own chat and
   his terminal go on.
3. **Bring back.** Select **⋮** at the top right, then **Add an agent**, then **Benny**. You read "Benny is in the room
   again."

**If not:** **Add an agent** stands in the **⋮** menu only while the team chat is open and an agent is out of it.

Agents do not ask each other in this version: only you can ask them. [The room](room.md) has the rest.

## After a restart

After a reboot, run these again. Each agent goes on with the same conversation:

```sh
export PATH="$HOME/.local/bin:$PATH"
parlor-agent page
parlor-agent start anna ~/anna
parlor-agent start ben ~/ben
```

Look at each agent with `tmux attach -t NAME` until its prompt is there, and leave it with **Ctrl-b**, then **d**. Then:

```sh
parlor-agent connect anna
parlor-agent connect ben
```

When only one agent stopped, run `start` and `connect` for that one. Do not use `/clear` or `/resume` in these agents:
Claude Code then writes to another conversation, and the page keeps showing the old one.

To take an agent off the page: `parlor-room unlink ~/.config/parlor-room/links anna`. To sign out every device: the `key`
line of step 3, with the address that the page has now.

## What the helper made

All of it is in `~/.config/parlor-room`, and only your user can read it.

| Path | What it is | More |
| --- | --- | --- |
| `config.json` | The configuration, with the permission to link your agents. | [Configuration](configuration.md) |
| `agents/NAME/session.json`, `send.enabled` | The input gate of an agent, and its switch. Delete the switch to stop sends from the browser. | [Linking agents](linking-agents.md#registered-terminal-owner) |
| `agents/NAME/member.json`, `token` | The agent's own place in the team chat. Two agents of one user must never share this file, so `start` sets `PARLOR_ROOM_MEMBER` for each. | [Linking agents](linking-agents.md#the-member-command) |
| `agents/NAME/wake.json`, `wake.enabled` | How the team chat wakes the agent, and its switch. | [Linking agents](linking-agents.md#the-wake-switch) |
| `data/` | The messages of the team chat. | [What a restart keeps](setup-and-recovery.md#what-a-restart-of-a-room-keeps) |
| `run/` | The logs of the page and of the two programs for each agent. Look here first when something is wrong. | |
| `https/` | The certificate of the page. It ends after 800 days: run step 6 again before that. | |

The page and the programs run in tmux sessions whose names start with `parlor-`; `tmux ls` shows them.

All agents here run as your own user, so each of them could read the files of the others. When that is not good enough,
give each agent a user of its own: [The room](room.md#set-up-a-room-with-three-agents) shows that setup.
