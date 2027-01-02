"""No new text of the page and no new step of a guide sends a person to a terminal or to the host computer.

The rule stands in CONTRIBUTING.md. `EXCEPTIONS` is its list: under the file, each entry has the reason, the exact text
and, where the text stands more than once in that file, how often. A text with one of the words of `PLACE` that is not
in the list is red, and so is an entry whose text is gone or that gives no reason.

What is one text: in a script a literal or a template, cut at the tags that begin a new line, with `{}` for each value
that is put in; in a server file a string; in a guide a sentence, a heading, a cell of a table or a line of code. A
comment is none. An entry holds for its text alone, never for the section around it.
"""

import ast
import html
import re
import unittest
from collections import Counter
from pathlib import Path

from parlor_room.messages import MessageError, validate_message
from test_line_ceilings import js_pieces

ROOT = Path(__file__).resolve().parent.parent
COMMANDS = "(?:join|start-agent|permissions|key|leave|link)"
# "console" alone is the name of the server's account in the guides, so it counts only as a place to go to.
# The path of a file, such as `shell/app.css`, is no place.
PLACE = re.compile(rf"""
    (?<![\w./-])(?:terminal|shell)s?(?![\w-]|/[\w-]+\.)
    | \b(?:(?:at|from|in|into|on|open|use|via)\s+(?:[\w'’]+\s+){{0,2}}
      |(?:to|check|see|read|watch)\s+(?:the|a|your|its)\s+(?:\w+\s+)?)consoles?(?![\w'’-])
      (?!\s+(?:account|configuration|group|operator|session|UID)\b)
    | \bhost\s+(?:computer|machine)s?\b
    | \b(?:at|from|into|on|to)\s+(?:the|its|your)\s+host\b
    | \b(?:computer|machine|host)\s+(?:where|on\s+which|that|of|with|running|hosting)\s+
      (?:you\s+)?(?:runs?\s+|hosts?\s+)?Parlor\s+Room\b
    | parlor-room[`"'”]?\s+(?:connector\s+)?[`"'“]?{COMMANDS}(?![\w-])
    | \b(?:run|use|type|enter|try|call)\s+(?:[\w`]+\s+){{0,3}}[`"'“]{COMMANDS}(?![\w-])
""", re.X | re.I)
# What only makes a word bold or slanted in a guide. The search leaves it out; the text of an entry keeps it.
EMPHASIS = re.compile(r"\*|(?<!\w)_|_(?!\w)|</?(?:b|code|em|i|kbd|strong)>")

WEB, VENDOR = "parlor_room/web/", "parlor_room/web/vendor/"
# What these files print stands in the terminal where a person ran the command, and no answer of the server has it.
# `onboard/words.py` and `onboard/claude_permissions.py` are not here: the page shows some of their words.
COMMAND_FILES = {
    "parlor_room/main.py", "parlor_room/passkeys_command.py", "parlor_room/onboard/attend.py",
    "parlor_room/onboard/browser_place.py", "parlor_room/onboard/doctor.py", "parlor_room/onboard/join.py",
    "parlor_room/onboard/person.py", "parlor_room/onboard/start_agent.py", "parlor_room/onboard/units.py",
    "parlor_room/onboard/wizard.py", "parlor_room/remote/connector_cli.py", "parlor_room/room/cli.py",
    "parlor_room/room/cli_parts.py",
}
# Reference: these two describe how the program is built and what it checks, and have no steps of a guide.
REFERENCE = {"architecture.md", "security-model.md"}

SETUP = "It belongs to the first setup of the site, of an agent or of another computer, before the page can do it."
GUARD = "It protects the site: a person proves at the computer itself what the page must not decide alone."
CARE = "It keeps, updates, restores or removes the installation, which a page served by it cannot do."
OWNER = "The page cannot repair this agent, so its owner sets up the link once more, as at the first setup."
DIALOG = "Only the provider's own program shows all of this dialog, draft or plan."
COMPARED = "Only programs compare this text, and the page shows other words or none."
INNER = "This error never reaches a person: the server answers with a general word."
FACT = "It only says what is so, and asks nobody to go there."
FAULT = "It is a notice of a fault that the page cannot settle from what it knows."
PRINTED = "A command prints this sentence in the terminal where a person ran it."

EXCEPTIONS = {
    "parlor_room/access.py": (
        (INNER, "Run parlor-room key to replace the old or damaged access file"),
        (INNER, "This site has no owner yet: run parlor-room key first"),
        (INNER, "A link of the terminal does not live in the access file: run parlor-room key"),
        (INNER, "Only passkeys on, at the terminal, makes a link that changes the mode"),
    ),
    "parlor_room/approvals_api.py": ((INNER, "Answer in the terminal"),),
    "parlor_room/challenges.py": (
        (COMPARED, "terminal"),
        (INNER, "a link is made by the terminal or by a touch"),
    ),
    "parlor_room/codex_approvals.py": (
        (COMPARED, "terminal"),
        (COMPARED, "Respond to the dialog in the terminal."),
    ),
    "parlor_room/codex_read_bridge_more.py": (
        (COMPARED, "terminal"),
        (INNER, "Answer in the terminal"),
    ),
    "parlor_room/onboard/claude_permissions.py": (
        (PRINTED, "{name} is not linked to the page. Run: parlor-room join (in its terminal)"),
        (PRINTED, 'Permissions are on for {name}. To use them, end this one session and start it again in the same pane with: claude --continue --settings {path} Other sessions and your settings stay as they are. The page offers "Allow once" and "Deny" for a tool, "Send answer" and "Decline" for a question of the agent, and "Approve plan" and "Keep planning" for a plan. Everything else stays in the terminal.'),
        (PRINTED, "Permissions are off for {name}. Its terminal asks as before."),
        (PRINTED, "Questions and plans are not in the settings file of this session. Run parlor-room permissions on {name} once more, and then start the session again."),
    ),
    "parlor_room/onboard/words.py": (
        (PRINTED, "No browser is signed in. Run: parlor-room key{site}"),
        (PRINTED, "A change of the site's name ends every passkey. After one, run: parlor-room key{site} for each owner; an owner then makes a new link for everybody else."),
        (PRINTED, "No passkey yet. Run: parlor-room key{site}"),
        (PRINTED, "{name} was started again. Run: parlor-room join (in its terminal)"),
        (PRINTED, "{name} runs in a plain terminal, so the page can only read it. Next time start it with: parlor-room start-agent {program}"),
        (PRINTED, "{name} runs in a plain terminal, so the page can only read it. To read a running Gemini CLI session, use parlor-room join from a terminal in the same account, choose the session if prompted, and press Allow on the page. For a new writable chat, choose Claude Code, Codex or Antigravity under Add another agent. For example, in your work folder run: parlor-room start-agent claude"),
        (PRINTED, "{name} cannot read its rooms: {reason}. Run: parlor-room join"),
        (PRINTED, "No agent runs in this account. Start one with: parlor-room start-agent claude"),
        (PRINTED, "This agent cannot be found from here. Run this yourself, in a terminal of your own: parlor-room {command}"),
        (PRINTED, "The page runs as another account. Run: parlor-room join --site FOLDER (see docs/linking-agents.md)"),
        (PRINTED, "The conversation of {name} is not known: {reason}. Run this yourself, in a terminal of your own: parlor-room join {short}"),
        (PRINTED, "No conversation of {name} was seen to grow. Run again: parlor-room join {short}"),
        (PRINTED, "{name} has no conversation yet. Write one word to it, then run again: parlor-room join {short}"),
        (PRINTED, "The tmux server of {name} does not answer. Run again: parlor-room join {short}"),
        (PRINTED, "This account has no service manager of its own, so the helper of {name} runs in the background until the computer restarts. To keep it, an administrator runs this command, and then you run parlor-room join again: loginctl enable-linger {account} Or, without an administrator:"),
        (PRINTED, "The helper of {name} ended too often, so it is not started again. Run: parlor-room join"),
        (PRINTED, "Your tmux server got the option @parlor_room_owner, by which the helper knows it. parlor-room leave takes it back."),
        (PRINTED, "{name} is not linked any more. Its session goes on. To bring it back, run: parlor-room join"),
        (PRINTED, "The link of {name} was not taken away: {path} cannot be read ({reason}). Check that file and its folder, then run: parlor-room leave {short}"),
        (PRINTED, "{name}: stopped for {powers}. To end it, run in a terminal of your own: parlor-room stop {short} --off"),
        (PRINTED, "The Parlor instructions or allowance of {name} were not found in {path}. To review them again, run: parlor-room join {short} --review-rules"),
    ),
    "parlor_room/sessions.py": (
        (INNER, "Send from the terminal", 3),
        (INNER, "Use the terminal controls"),
        (INNER, "Answer in the terminal"),
        (INNER, "The remote site needs a verified access record: run parlor-room key"),
        (INNER, "The remote site needs an access record: run parlor-room key"),
        (INNER, "The remote site needs an access record with roles: run parlor-room key"),
    ),
    "parlor_room/terminal_gate_more.py": (
        (COMPARED, "A question is open in the terminal."),
        (FACT, "Terminal attached. Send from there or detach it."),
        (FACT, "The terminal has a draft."),
        (COMPARED, "Respond to the dialog in the terminal."),
        (COMPARED, "Terminal state is unknown. Send from the terminal."),
        (FAULT, "Terminal unavailable."),
    ),
    "parlor_room/transcript.py": (
        (DIALOG, "A picture is still in the box of the terminal. Remove it there."),
        (FACT, "Stopped. There is text in the terminal's box."),
        (FAULT, "Could not stop: a question or a menu is open in the terminal."),
        (FAULT, "Could not stop: there is text in the terminal's box."),
        (FAULT, "Could not stop: the terminal could not be checked."),
        (FAULT, "Could not stop: the terminal did not confirm the key."),
        (COMPARED, "View only. Send from the terminal."),
        (COMPARED, "Terminal status is slow."),
        (FAULT, "Terminal unavailable."),
        (INNER, "This session accepts input in the terminal"),
        (INNER, "Terminal unavailable", 2),
        (FACT, "The terminal has a draft."),
        (INNER, "Use the terminal controls"),
        (FAULT, "Could not stop: the terminal did not accept it."),
    ),
    "parlor_room/transcript_more.py": (
        (COMPARED, "A question is open in the terminal."),
        (COMPARED, "terminal", 4),
        (INNER, "Terminal unavailable", 2),
    ),
    WEB + "access/devices.js": ((GUARD, "Last passkey. Remove with parlor-room key command"),),
    WEB + "access/lost-device.js": (
        (GUARD, "Not removed: it is the last passkey of an account. Only parlor-room key removes that one."),
    ),
    WEB + "access/people.js": (
        (GUARD, "Make the sign-in link on the host computer (account ID: {}). How to make a sign-in link"),
        (GUARD, "You then need a new link from the terminal."),
        (GUARD, "Make the sign-in link on the computer that runs Parlor Room."),
    ),
    WEB + "access/sign-in.js": (
        (GUARD, "parlor-room key"),
        (GUARD, "on the computer where Parlor Room runs."),
    ),
    WEB + "approvals/answered.js": (
        (FACT, "Answered in the terminal"),
        (FAULT, "Look in the terminal."),
    ),
    WEB + "approvals/ui-approvals.js": (
        (DIALOG, "Not all of it can be shown here, so it cannot be allowed here. Read it in the terminal."),
        (FAULT, "Decision could not be confirmed. Check the terminal."),
    ),
    WEB + "composer/ui-composer.js": (
        (FAULT, "Send from the terminal."),
        (FAULT, "Send from the terminal"),
        (COMPARED, "A question is open in the terminal.", 3),
        (COMPARED, "Respond to the dialog in the terminal.", 3),
        (COMPARED, "in the terminal"),
    ),
    WEB + "core/status-words.js": (
        (COMPARED, "A question is open in the terminal."),
        (COMPARED, "Respond to the dialog in the terminal."),
        (COMPARED, "Terminal state is unknown."),
        (COMPARED, "Terminal status is slow."),
        (COMPARED, "A picture is still in the box of the terminal."),
        (COMPARED, "Terminal attached."),
        (COMPARED, "Terminal unavailable."),
        (COMPARED, "The terminal has a draft."),
    ),
    WEB + "exchange/people.js": (
        (SETUP, "The pairing of this room is not started yet. Run {} at the terminal, then look again here."),
    ),
    WEB + "exchange/status.js": (
        (SETUP, "This room is not paired yet. Run {} at the terminal, then come back here."),
    ),
    WEB + "messages/transcript-view.js": ((COMPARED, "Terminal status is slow."),),
    WEB + "messages/ui-messages.js": ((COMPARED, "Terminal status is slow."),),
    WEB + "messages/ui-outbox.js": (
        (DIALOG, "A picture is still in the box of the terminal. Remove it there."),
        (DIALOG, "Your terminal draft was saved. Restore it in the terminal."),
        (COMPARED, "Send provider commands from the terminal."),
        (DIALOG, "Send {} commands from the terminal."),
        (FACT, "The terminal has a draft."),
        (FAULT, "The clear was not confirmed. The agent's box may still hold it: look at the terminal."),
        (DIALOG, "A question or a menu is open in the terminal. Answer it there first."),
        (FAULT, "The agent's box cannot be read whole now. Look at the terminal."),
        (DIALOG, "Another draft is put aside in the terminal already. Restore it there first."),
        (FAULT, "The terminal is too narrow to check this. Do it in the terminal."),
        (FAULT, "Not confirmed. Look at the terminal."),
        (FACT, "Checking the terminal…"),
    ),
    WEB + "onboard/first-agent.js": (
        (SETUP, "parlor-room start-agent {}"),
        (SETUP, "To read a running Gemini CLI session, use parlor-room join from a terminal in the same account, choose the session if prompted, and press Allow on the page. For a new writable chat, choose Claude Code, Codex or Antigravity under Add another agent. For example, in your work folder run"),
        (SETUP, "Open a new terminal window on the computer where Parlor Room runs, in the folder of your work."),
        (SETUP, "It runs already? parlor-room join, in any terminal of that computer."),
    ),
    WEB + "onboard/join-card.js": ((FACT, "It runs in a plain terminal."),),
    WEB + "onboard/rule-choice.js": (
        (GUARD, "Ask the agent’s owner to review project instructions in a terminal on its host computer."),
        (FAULT, "The note was not added to these files. Check them on the host computer and try again."),
    ),
    WEB + "onboard/say-hello.js": ((FACT, "This is the same session as in your terminal."),),
    WEB + "room-feed/row.js": ((FACT, "Your messages here count as typed in each agent's terminal."),),
    "README.md": (
        (FACT, "You start an agent in a terminal, step away, and it finishes a turn or stops to wait for you."),
        (FACT, "The room never types into a terminal itself."),
        (GUARD, "`parlor-room key` is the way back from the terminal."),
        (FACT, "[Linking agents]: live registration, the Codex endpoint and the terminal gate."),
    ),
    "docs/configuration.md": (
        (SETUP, "Issue an enrollment code at the console terminal using `parlor-room host code CONFIG --host ID --provider PROVIDER`."),
        (GUARD, "Keep enrollment links out of shell history and logs."),
        (SETUP, "The owners pair the two sites at the terminal: one runs `parlor-room exchange invite CONFIG ROOM`, and the other `parlor-room exchange accept CONFIG ROOM` with that invitation."),
    ),
    "docs/screen-check.md": (
        (FACT, "When `parlor-room permissions on` is set for the agent, the page shows the menu that was read, and the gate presses the number of the chosen row once."),
        (FACT, "A list that is not found means no buttons: the question stays in the terminal."),
    ),
    "docs/first-ten-minutes.md": (
        (SETUP, "Start Claude Code in a plain terminal in a work folder named Rivet."),
        (FACT, "Both switches are dim because Rivet runs in a plain terminal."),
        (SETUP, "The read-only composer offers `parlor-room start-agent claude` and a copy button."),
        (SETUP, "Open a new terminal in Moss's work folder."),
        (SETUP, "If setup said that a new terminal does not find `parlor-room`, use the full path that it printed."),
        (FACT, "The terminal explains tmux and shows Claude Code."),
        (FACT, "The greeting and Moss's answer appear in the chat and in the terminal."),
    ),
    "docs/linking-agents.md": (
        (SETUP, "Run `parlor-room join` to link a running agent."),
        (SETUP, "For a new writable session, open a terminal in the work folder and run `parlor-room start-agent claude`."),
        (FACT, "An agent in a plain terminal is read-only."),
        (SETUP, "Choose a program and copy its start command into the terminal; Antigravity uses `agy` in that command."),
        (SETUP, "`parlor-room join` starts a helper for an agent: a small program that brings the messages and wakes of the page to it."),
        (FACT, "An agent that can only be read, such as Claude Code in a plain terminal, has none."),
        (SETUP, "A small program in the background, until your account lingers and you run `join` again."),
        (OWNER, "For every other agent, `parlor-room join` does."),
        (SETUP, "Run `parlor-room join` once more as that account: it ends the helper in the background and sets up the service of your account."),
        (OWNER, "For an agent that the page cannot repair, run `parlor-room join` after each restart."),
        (CARE, "After a restart of Windows, open a terminal of the same distribution, leave it open, and run `parlor-room doctor`."),
        (OWNER, "For an agent that the page cannot repair, `parlor-room join` brings the helper back."),
        (GUARD, "If you ended a helper with `parlor-room leave`, check `parlor-room permissions status NAME` after rejoining and turn page answers back on yourself with `parlor-room permissions on NAME` if you use them."),
        (FACT, "Claude Code asks in the terminal before it uses some tools."),
        (SETUP, "an agent that was linked with `parlor-room join --site FOLDER --write`, so that the page of the other account may send to it;"),
        (GUARD, "In a terminal of your own, as the account of the agent, run:"),
        (GUARD, "parlor-room permissions on NAME"),
        (GUARD, "The shell of an agent is refused: an agent cannot turn this on for itself."),
        (GUARD, "If you started it inside a shell of your own, run that line in the same pane."),
        (GUARD, "If `parlor-room start-agent` started it, its pane closes with it, so start it again in the same work folder:"),
        (GUARD, "parlor-room start-agent claude -- --continue --settings PATH"),
        (FACT, "Use `--settings PATH` at each later start of this session too: a session that was started without it asks only in its terminal."),
        (GUARD, "`parlor-room permissions status NAME` says whether it is on."),
        (GUARD, "`parlor-room permissions off NAME` turns it off at once, with no restart."),
        (GUARD, "`parlor-room leave` turns it off too (stopping and starting a helper's user service alone keeps it on)."),
        (GUARD, "Rejoining with `parlor-room join` and pressing **Allow** on the page leave this switch off, so permission questions stay in the terminal until you turn it back on."),
        (GUARD, "Check `parlor-room permissions status NAME` before `parlor-room leave` and after `parlor-room join`; turning it back on stays a person's act with `parlor-room permissions on NAME` in your own terminal as the agent's account (and make sure the session runs with the `--settings PATH` that the command prints)."),
        (GUARD, "For a writable `agy` link, run `parlor-room permissions on NAME` in your own terminal as the agent's account."),
        (GUARD, "Use `parlor-room permissions status NAME` to check the setting and `parlor-room permissions off NAME` to turn it off."),
        (GUARD, "`parlor-room leave` turns it off too, while stopping a helper's user service alone keeps it on."),
        (GUARD, "Rejoining with `parlor-room join` and pressing **Allow** on the page leave it off, so check `parlor-room permissions status NAME` before `parlor-room leave` and after `parlor-room join`, and run `parlor-room permissions on NAME` yourself in your own terminal as the agent's account if you want page answers back."),
        (SETUP, 'parlor-room link /srv/parlor-links/agent-a --provider claude --transcript /home/agent-a/.claude/projects/p/s.jsonl --pid "$PROVIDER_PID" --label "Night desk"'),
        (SETUP, 'parlor-room link /srv/parlor-links/agent-a --provider claude --id claude-a --transcript /home/agent-a/.claude/projects/p/s.jsonl --pid "$PROVIDER_PID" --room --handle claude-a --socket /run/parlor-room/agents.sock --console-uid 4200'),
        (SETUP, 'parlor-room link /srv/parlor-links/agent-a --provider claude --id claude-a --transcript /home/agent-a/.claude/projects/p/s.jsonl --pid "$PROVIDER_PID" --room'),
        (FACT, "The link makes no wake switch when the folder already holds any `.json` file, such as the registration of a terminal: the command then says that wakes are off, and how to turn them on."),
        (FACT, "In another terminal of the account the answer is `403 member_auth_refused`."),
        (SETUP, "**To use Parlor Room on Windows, do not start here.** Run Codex in the same WSL distribution as the room, with `parlor-room start-agent codex`."),
        (FACT, "Registered terminal owner"),
        (FACT, "Codex has no typed terminal."),
        (FACT, "Stop on the page presses Escape once in the registered terminal, for the turn that the page showed."),
        (FACT, "When an interpreter or a script stands in front of the terminal, the registered process decides which program it is."),
        (FACT, "They are the same when the pane starts the agent directly, and differ when it starts a shell."),
        (FACT, "A script that starts the agent, waits for it and starts it again is fine: the pane then shows the script's shell, and the endpoint checks that the registered agent is alive in front of the terminal."),
        (FACT, "`kind` is your own agreement: only with `local` here and in the room does the operator's message count as text typed in your terminal."),
        (FACT, "The command takes `--member FILE`, else the file that `PARLOR_ROOM_MEMBER` names, else the file that `parlor-room join` made for the agent that runs the command, else `~/.config/parlor-room/member.json`."),
        (GUARD, "Run them in the agent's session, not in another terminal."),
        (FACT, 'The wake endpoint needs the session\'s registration from "Registered terminal owner" above.'),
        (FACT, "The thread must be loaded in the app-server, as it is while its terminal is open."),
    ),
    "docs/remote-hosts.md": (
        (FACT, "A connector runs on the machine that owns the agent session and connects out to the console."),
        (FACT, "`parlor-room connector leave FOLDER CHAT` drops one chat binding and asks the console to drop it too."),
        (FACT, "The loop posts each chat to the console; a chat the console confirms is gone leaves the local record, and every other chat stays."),
        (SETUP, "parlor-room link FOLDER/registrations --provider claude --transcript PATH --pid PID --id ID"),
        (OWNER, "After a restart of the agent, run `link` again with the same `ID` and the new `PID`."),
        (SETUP, "Get a link at the console with `parlor-room host code CONFIG --host ID --provider PROVIDER --url https://CONSOLE_IP:PORT`."),
        (SETUP, "Look at `parlor-room connector status FOLDER` on the agent's computer and at `parlor-room host list CONFIG` at the console:"),
        (CARE, "If the chat is still listed, run `leave` again."),
        (FACT, "At the console terminal, `parlor-room host remove CONFIG ID` does the same."),
    ),
    "docs/room-runner.md": (
        (FACT, "A per-turn runner connects a stateless CLI agent (Claude Code, Codex CLI or Antigravity) to a room without a long-lived terminal session."),
        (SETUP, "If the shell does not find `parlor-room`, run `./parlor-room` in the checkout."),
        (SETUP, "On the console, run `parlor-room check CONFIG` and restart `parlor-room serve CONFIG`."),
        (CARE, "To end a running call from the host, stop the runner process."),
        (SETUP, "A service often has a shorter `PATH` than your shell, so set it where you start the runner."),
    ),
    "docs/room.md": (
        (SETUP, 'Its owner then runs `parlor-room link` with `--room`: see ["Link an agent for the rooms"].'),
        (FACT, "Your message counts as text typed in the agent's terminal."),
        (SETUP, "The two sites are paired at the terminal, and the **Exchange** entry of the room shows the pairing, the people of both sites and the cut."),
        (SETUP, 'parlor-room link /srv/parlor-links/agent-a --provider claude --id claude-a --transcript /home/agent-a/.claude/projects/p/s.jsonl --pid "$PROVIDER_PID"'),
        (SETUP, "parlor-room link /srv/parlor-links/agent-c --provider codex --id codex-c --read-socket /srv/parlor-links/agent-c/read.sock"),
        (SETUP, 'The owner runs the endpoint of ["Registered terminal owner"] and creates the enable file of that gate, which is another file than the one for wakes.'),
        (FACT, "The fixed line shows in the agent's terminal, and the reply comes back into the room."),
        (SETUP, "If nothing happens, look at these first: the enable file, the wake endpoint, and an empty prompt in the terminal."),
        (SETUP, "An agent gets its first one from the configuration or from `parlor-room link … --room --handle NAME`."),
        (FACT, "A Codex member is woken only while its thread is loaded, as it is while its terminal is open."),
    ),
    "docs/setup-and-recovery.md": (
        (SETUP, "Run `./parlor-room setup` in a terminal as your normal Linux user."),
        (GUARD, "Keep the link out of logs and shell history."),
        (CARE, "Run `./parlor-room doctor` for the default site, or `./parlor-room doctor CONFIG` for an explicit configuration file (in a second terminal if `serve` runs in the first)."),
        (FACT, "Doctor also names a Claude Code agent whose session was switched on for page answers before this update: the settings file of that session still holds the tools of that day, so its questions and plans stay in the terminal."),
        (GUARD, "For each one that it names, run `parlor-room permissions on NAME` as the account of that agent, and then start that one session again with the line that the command prints ([Linking agents])."),
        (GUARD, "From your terminal, issue a link without resetting access by running `./parlor-room enroll-device` for the default site, or `./parlor-room enroll-device CONFIG` for an explicit configuration file (add `ORIGIN` if the site has neither a `sign_in` block nor a loopback host, and `--account ID` if more than one account is enabled)."),
        (GUARD, "When you are ready to reset, run `./parlor-room key` for the default site, or `./parlor-room key CONFIG` for an explicit configuration file, as [Browser access] says."),
        (SETUP, "With the server running, open a second terminal for the sign-in command below."),
        (SETUP, "The site has no grant for agents and starts in link mode: run `./parlor-room key CONFIG` for the first sign-in link, and then `./parlor-room passkeys on CONFIG` if you want passkeys."),
        (GUARD, "To add a phone or desktop without resetting access, run `./parlor-room enroll-device /path/to/local-config.json` from an operator terminal (or use **Settings** > **Devices** > **Add a device** on a signed-in passkey device)."),
        (GUARD, "To reset that site's access from an operator terminal, run `./parlor-room key /path/to/local-config.json`."),
        (GUARD, "It can issue links without a terminal in link mode."),
        (GUARD, "Passkey reset still requires terminal confirmation."),
        (CARE, "Where no user service keeps a helper, first check whether page answers are on with `parlor-room permissions status NAME` as the agent's account if you use them: `./parlor-room leave` ends the helper, unlinks its agent and turns page answers off."),
        (CARE, "After a later `./parlor-room join`, the page asks for **Allow** again and page answers stay off until you turn them back on yourself."),
        (CARE, "For an agent that you ended with `leave`, run `./parlor-room join` (an agent of another account needs `--site` and its switches as before; see [Linking agents]) and press **Allow** on the page when asked."),
        (GUARD, "If that agent used page answers for permission questions, check `parlor-room permissions status NAME` as the agent's account: rejoining leaves that switch off, so questions stay in the terminal until a person turns it back on from their own terminal with `parlor-room permissions on NAME` ([Claude Code], [Antigravity CLI])."),
        (CARE, "To repair it, run `./parlor-room setup` from the new folder, then `./parlor-room join` for each agent."),
        (GUARD, "For any agent that you ended with `leave` before the backup or before going back, check `parlor-room permissions status NAME` after rejoining and turn page answers back on yourself with `parlor-room permissions on NAME` if that version supports them and you want them."),
        (CARE, "Run `./parlor-room leave` once for each agent of the site, in a terminal of the account that linked it."),
        (CARE, "The session of the agent goes on and its work folder stays, so end each agent in its own terminal when you want it gone ([Linking agents])."),
    ),
    "docs/sign-in.md": (
        (GUARD, "Parlor Room knows two ways to sign in, and one counts at a time: **passkeys**, or **links** as before (`parlor-room passkeys on` and `off` at the terminal of the computer of Parlor Room)."),
        (SETUP, "Run `parlor-room setup` in your own terminal."),
        (SETUP, "If setup cannot issue a link, follow its terminal instructions."),
        (SETUP, "In another terminal, if the site has no owner yet, run `parlor-room key CONFIG` once to create one."),
        (GUARD, "Use the same configuration path with the other terminal commands on this page."),
        (GUARD, "With passkeys off, the terminal is the only way, so the row gives the account ID and says to make the link on the host computer, where you run"),
        (GUARD, "At the host terminal, `parlor-room key` in link mode ends all sign-ins and replaces all outstanding links on the site."),
        (GUARD, "**No other passkey is available.** An owner can run `parlor-room key` at the host terminal, adding `--account ID` if multiple owners are enabled."),
        (GUARD, "To recover with ordinary links instead, confirm `parlor-room passkeys off`, then run `parlor-room key`."),
        (GUARD, "If every enabled owner is at the passkey limit and you need link sign-in now, confirm `parlor-room passkeys off --emergency` before running `parlor-room key`."),
        (GUARD, "An owner: `parlor-room key`."),
        (GUARD, "An owner can use `parlor-room key` to replace their own."),
        (GUARD, "For another account, an owner can make a link in **People**, or use `parlor-room enroll-device --account ID` at the terminal to add a passkey; then remove the old one"),
        (GUARD, "Configure the matching entry in `hosts`, then run `parlor-room key` for each owner and make new links for other accounts"),
        (GUARD, "Nobody can reach the terminal"),
        (GUARD, "If nobody can sign in or make a link, recovery needs the terminal"),
        (GUARD, "A browser that was signed out needs a link: run `parlor-room enroll-device` at the computer of Parlor Room and open the link it prints there."),
        (GUARD, "`parlor-room key` prints a link too, but it ends every sign-in, so use it when no browser is signed in."),
        (GUARD, "To do that, run `parlor-room passkeys on` at the terminal while the server runs."),
        (GUARD, "If the site is already in link mode and every enabled owner is full, run `parlor-room passkeys on --reset-passkeys` at the host terminal."),
        (GUARD, "An owner who ran `parlor-room key`"),
        (GUARD, "The way back at the terminal needs no sharing and stays as it is: `parlor-room key` and `parlor-room passkeys off`."),
        (SETUP, "Use the address setup prints, on the computer of Parlor Room or through `ssh -L` with the same port on both ends."),
        (FACT, "From now on `parlor-room key` prints links with this name."),
    ),
    "docs/two-copies.md": (
        (SETUP, "Run it in every terminal that you use for the second copy:**"),
        (SETUP, "**Use the path of the second copy.** In a new terminal `parlor-room` is the everyday program, also in the commands that the page shows."),
        (SETUP, "To start an agent, run `~/parlor-next/parlor-room start-agent claude` in its work folder."),
        (GUARD, "**Run `setup` and `key` yourself.** A sign-in link goes to a person at a terminal, never to an agent."),
        (CARE, "In a terminal with the setting, run `./parlor-room leave` once for each agent of the second copy, and end those agents."),
    ),
    "docs/using-the-page.md": (
        (FACT, "For Claude and Gemini the gate types also when the terminal shows an open question or a draft, so look at the chat first when the agent waits for an answer."),
        (FACT, '"Stopped." means that the terminal got the key, or Codex the request, and that the turn is no longer at work.'),
        (FACT, "There is text in the terminal's box.\" means that the turn got its key and a text stands in the agent's box."),
        (FACT, 'In a Claude session Stop also stays on the button while Claude Code asks a question in the terminal: "Do you want to proceed?" for a command or a tool, the question for a new file or a web page, or a question of the agent itself.'),
        (FACT, "The terminal's menu stays usable, and the first answer wins."),
        (FACT, "**A comment that somebody is typing at the terminal menu in that moment is lost when the page answers.**"),
        (DIALOG, "Multi-select, free text and cut menus of Gemini stay in the terminal, and so does every question while page answers are off."),
        (DIALOG, "The tools of connectors, the questions of helper agents (subagents) and of every other tool stay in the terminal."),
        (FACT, "A question that was answered in the terminal leaves no line, and a viewer sees neither questions nor lines."),
        (FACT, "The box below it has the text with the line breaks of the terminal, and a long line wraps to the width of the page."),
        (FACT, "The chat keeps a closed row when the page confirms an answer or sees that the terminal answered first."),
        (FACT, "A reconnect, a terminal that drops out for a moment, or a new conversation can give the live view a new generation."),
        (SETUP, "When adding the first agent, choose its program and copy the start command into a terminal on the host computer."),
        (FACT, '"The terminal has a draft."'),
        (SETUP, 'Run parlor-room exchange invite at the terminal, then come back here.", and the **Exchange** entry of the room\'s menu names the same command in its own words: "The pairing of this room is not started yet.'),
        (SETUP, 'Run parlor-room exchange invite at the terminal, then look again here." An owner also reads there which repository the room will use.'),
        (FACT, "An Antigravity CLI session gives its mode, model and, in newer versions, effort as the last row of its terminal shows them, but no branch, and a row that is cut or covered by a menu gives none of them."),
        (FACT, "It has not been shown that a terminal that is already open displays the change."),
    ),
}

TAG = re.compile(r"""<(/?)([A-Za-z!/{][^\s>/]*)((?:"[^"]*"|'[^']*'|[^"'>])*)>""")
ATTRIBUTE = re.compile(r"""=\s*(?:"([^"]*)"|'([^']*)')""")
INLINE = {"a", "b", "code", "em", "i", "kbd", "samp", "small", "span", "strong"}
CUT = "\0"


def squash(text):
    return " ".join(text.split())


def markup_texts(source):
    """The texts between the tags that begin a new line, and the values of the attributes."""
    values = []

    def tag(match):
        values.extend(one or two for one, two in ATTRIBUTE.findall(match[3]))
        return "" if match[2].lower() in INLINE else CUT

    body = TAG.sub(tag, re.sub(r"<!--.*?-->", CUT, source, flags=re.S))
    return [html.unescape(text) for text in (*body.split(CUT), *values)]


def unescape(value):
    value = re.sub(r"\\u([0-9a-fA-F]{4})", lambda match: chr(int(match[1], 16)), value)
    return re.sub(r"\\(.)", r"\1", re.sub(r"\\[nrt]", " ", value), flags=re.S)


def script_texts(source):
    """Each literal and template. Literals with only `+` between them are one text."""
    texts, templates = [], []
    last, plus = None, False  # the place of the text just before this piece, and whether a `+` follows it
    for start, end in js_pieces(source):
        word = source[start:end]
        if word == "+":
            plus = last is not None
            continue
        joined = last if plus else None
        last, plus = None, False
        if word[0] == "`" or word[0] == "}" and len(word) > 1:
            if word[0] == "`":
                templates.append([joined, ""])
            else:
                templates[-1][1] += "{}"
            goes_on = word.endswith("${")
            templates[-1][1] += word[1:-2 if goes_on else -1]
            if goes_on:
                continue
            joined, value = templates.pop()
        elif word[0] in "\"'":
            value = word[1:-1]
        else:
            continue
        if joined is None:
            last = len(texts)
            texts.append(value)
        else:
            last = joined
            texts[joined] += value
    return [part for text in texts for part in markup_texts(unescape(text))]


def folded(node):
    """`(text, the other nodes in it)` of a string, or None for any other node."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value, []
    if isinstance(node, ast.Constant) and isinstance(node.value, bytes):
        return node.value.decode("utf-8", "replace"), []
    if isinstance(node, ast.JoinedStr):
        return ("".join(part.value if isinstance(part, ast.Constant) else "{}" for part in node.values),
                [part.value for part in node.values if isinstance(part, ast.FormattedValue)])
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        sides = folded(node.left), folded(node.right)
        if any(sides):
            pairs = [side or ("{}", [child]) for side, child in zip(sides, (node.left, node.right))]
            return pairs[0][0] + pairs[1][0], pairs[0][1] + pairs[1][1]
    return None


def server_texts(source):
    texts, waiting = [], [ast.parse(source)]
    while waiting:
        node = waiting.pop()
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue  # a docstring
        found = folded(node)
        if found:
            texts.append(found[0])
        waiting.extend(found[1] if found else ast.iter_child_nodes(node))
    return texts


def guide_texts(source):
    """Each sentence, heading and cell, and each line of code. The address of a link is no text."""
    texts, block, fence = [], [], False

    def flush(*more):
        for part in (" ".join(block), *more):
            texts.extend(re.split(r"(?<=[.!?])\s+", squash(re.sub(r"\]\([^)\s]*\)", "]", part))))
        block.clear()

    # A command that goes on behind a backslash is one line, and the lines of a quote are one text.
    for line in re.sub(r"<!--.*?-->|\\\n", " ", source, flags=re.S).splitlines():
        text = re.sub(r"^(?:>\s*)+", "", line.strip())
        if text.startswith(("```", "~~~")):
            flush()
            fence = not fence
        elif fence or line.startswith("    ") and not block:
            texts.append(text)
        elif not text:
            flush()
        elif text.startswith("|"):
            flush(*re.split(r"(?<!\\)\|", text))
        elif text.startswith("#"):
            flush(text.lstrip("# "))
        else:
            item = re.match(r"(?:[-*+]|\d+[.)])\s+", text)
            if item:
                flush()
            block.append(text[item.end():] if item else text)
    flush()
    return texts


READERS = {".js": script_texts, ".html": markup_texts, ".py": server_texts, ".md": guide_texts}


def directions(name, source):
    """How often each text of this file that names a terminal, the host computer or one of the commands stands there."""
    kind = Path(name).suffix
    return Counter(text for text in map(squash, READERS[kind](source))
                   if PLACE.search(text) or kind == ".md" and PLACE.search(EMPHASIS.sub("", text)))


def sources():
    """`{name: text}` of the files that hold texts of the page or steps of a guide."""
    files = [*(ROOT / WEB).rglob("*.js"), *(ROOT / WEB).rglob("*.html"), *(ROOT / "parlor_room").rglob("*.py"),
             ROOT / "README.md", *(path for path in (ROOT / "docs").glob("*.md") if path.name not in REFERENCE)]
    names = {path.relative_to(ROOT).as_posix(): path for path in files}
    return {name: path.read_text(encoding="utf-8") for name, path in names.items()
            if name not in COMMAND_FILES and not name.startswith(VENDOR)}


def problems(found, exceptions):
    """One line for each text that is on no list, and for each entry that is stale or has no reason."""
    lines = []
    for name in sorted(found.keys() | exceptions.keys()):
        listed = Counter()
        for reason, text, *count in exceptions.get(name, ()):
            listed[text] += count[0] if count else 1
            if not reason.strip():
                lines.append(f"{name}: this entry has no reason: {text}")
        here = found.get(name, Counter())
        for text in sorted(here.keys() | listed.keys()):
            if here[text] > listed[text]:
                lines.append(f"{name}: this text stands {here[text]} times and is listed {listed[text]} times. "
                             f"Let the page do it, or list it with its reason: {text}")
            elif here[text] < listed[text]:
                lines.append(f"{name}: this entry is listed {listed[text]} times and its text stands {here[text]} times. "
                             f"Correct the list: {text}")
    return lines


class TerminalWordTests(unittest.TestCase):
    def test_the_tree_has_only_the_listed_texts(self):
        found = problems({name: directions(name, text) for name, text in sources().items()}, EXCEPTIONS)
        self.assertFalse(found, "\n" + "\n".join(found))

    def test_a_new_direction_is_found_and_a_comment_is_not(self):
        step = "Look in the terminal now."
        for what, name, source, expected in (
            ("a literal", "a.js", f'say("{step}");', [step]),
            ("a comment of a line", "a.js", f"say(1); // {step}", []),
            ("a comment of a block", "a.js", f"/* {step} */ say(1);", []),
            ("a joined literal", "a.js", 'say("Look in the " +\n  "terminal now.");', [step]),
            ("a template over two lines", "a.js", "say(html`<p>Look in\n  the <b>terminal</b> now.</p><p>Done</p>`);", [step]),
            ("a template in a template", "a.js", f"say(`One ${{two ? `{step}` : three}} four`);", [step]),
            ("a value in a template", "a.js", "say(`Run ${words} on the host computer`);", ["Run {} on the host computer"]),
            ("an attribute", "a.js", f'say(html`<p title="{step}">Done</p>`);', [step]),
            ("the name of a class and a path", "a.js", 'say("terminal-question", "../shell/phone.js");', []),
            ("markup", "a.html", f"<p>{step}</p>", [step]),
            ("a comment in markup", "a.html", f"<!-- {step} --><p>Done</p>", []),
            ("a string of the server", "a.py", 'WORD = ("Look in the "\n        "terminal now.")', [step]),
            ("a formatted string", "a.py", 'say(f"{name} waits at a shell" + end)', ["{} waits at a shell{}"]),
            ("a docstring and a comment", "a.py", f'"""{step}"""\n# {step}\n', []),
            ("a command in quotes", "a.md", 'First run "parlor-room\n  join" there.', ['First run "parlor-room join" there.']),
            ("the bare name of a command", "a.md", "Then run `join` again.", ["Then run `join` again."]),
            ("the bare name after another verb", "a.md", "Then use `leave`.", ["Then use `leave`."]),
            ("a command of a group", "a.md", "`parlor-room connector leave` ends it.", ["`parlor-room connector leave` ends it."]),
            ("a command over two lines", "a.md", "```\nparlor-room \\\n  join\n```", ["parlor-room join"]),
            ("a quote over two lines", "a.md", "> Go to the host\n> computer.", ["Go to the host computer."]),
            ("bold words", "a.md", "Use the host **computer**.", ["Use the host **computer**."]),
            ("the path of a file", "a.md", "Set it in `shell/app.css`.", []),
            ("bytes of the server", "a.py", f'WORD = b"{step}"', [step]),
            ("a console", "a.md", "Open your console.", ["Open your console."]),
            ("a console to look at", "a.md", "Check the console.", ["Check the console."]),
            ("another computer", "a.md", "Go to the machine where Parlor Room runs.",
             ["Go to the machine where Parlor Room runs."]),
            ("a cell", "a.md", f"| Gone | {step} |", [step]),
            ("the address of a link", "a.md", "See [the owner](a.md#the-terminal).", []),
        ):
            with self.subTest(what):
                self.assertEqual(list(directions(name, source).elements()), expected)

    def test_a_new_step_in_a_guide_is_red_wherever_it_stands(self):
        name, step = "docs/linking-agents.md", "To see more, run `parlor-room join --again`."
        guide = (ROOT / name).read_text(encoding="utf-8")
        setup = "## Link an agent in your account\n"
        self.assertIn(setup, guide)
        for what, text in (("inside a setup section", guide.replace(setup, f"{setup}\n{step}\n")),
                           ("outside of it", f"{guide}\n{step}\n")):
            with self.subTest(what):
                found = problems({name: directions(name, text)}, {name: EXCEPTIONS[name]})
                self.assertEqual(len(found), 1, found)
                self.assertIn(name, found[0])
                self.assertIn(step, found[0])

    def test_an_entry_needs_its_text_its_count_and_a_reason(self):
        text = "Look in the terminal."
        for what, here, entry, red in (
            ("listed", 1, (FACT, text), False),
            ("listed with its count", 2, (FACT, text, 2), False),
            ("once more than listed", 2, (FACT, text), True),
            ("once less than listed", 1, (FACT, text, 2), True),
            ("gone", 0, (FACT, text), True),
            ("no reason", 1, (" ", text), True),
        ):
            with self.subTest(what):
                found = problems({"a.js": Counter({text: here})}, {"a.js": (entry,)})
                self.assertEqual(len(found), int(red), found)
                for line in found:
                    self.assertIn("a.js", line)
                    self.assertIn(text, line)


class SendRuleRefusalTests(unittest.TestCase):
    """The refusal of a provider command names no terminal, and the send rules stay in force."""

    def test_a_second_line_in_a_one_line_provider_is_refused_by_its_own_sentence(self):
        # The one-line refusal stands before the control-character check, so its sentence is the one a person sees.
        for text in ("one\ntwo", "one\rtwo"):
            with self.subTest(ascii(text)), self.assertRaises(MessageError) as caught:
                validate_message(text, multiline=False)
            self.assertEqual(str(caught.exception), "This provider accepts one line.")

    def test_a_command_at_the_start_is_refused_by_its_own_sentence(self):
        for text in ("  /model", "#note", "!x", "@y"):
            with self.subTest(ascii(text)), self.assertRaises(MessageError) as caught:
                validate_message(text, multiline=True)
            self.assertEqual(str(caught.exception), "The message box cannot send provider commands.")


if __name__ == "__main__":
    unittest.main()
