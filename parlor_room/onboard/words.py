"""The sentences that name a fault and the command that cures it (docs/designs/first-install.md, section 6).

Each one stands here once, for `doctor`, `setup`, `join` and the page, so a person reads the same words everywhere.
"""

import re
import shlex
import unicodedata


# `{site}` is empty when a command finds the configuration by default, else a blank and its quoted path.
SENTENCES = {
    "no_site": "No site yet. Run: parlor-room setup{site}",
    # The file is gone and its last good copy is there: setup would write a new site, and `check` names --restore.
    "lost_site": "The site's configuration is missing, but a saved copy exists. Run: parlor-room check{site}",
    # Not in the table: "No site yet" would be wrong for a file that is there, and setup refuses such a file.
    "bad_site": "The site's configuration is not valid. Run: parlor-room check{site}",
    "server_down": "Parlor Room does not run. Run: parlor-room serve{site}",
    "service_down": "Parlor Room does not run. Run: systemctl --user start parlor-room",
    "port_taken": "Port {port} belongs to another program. Stop that program, or edit {path} to change "
                  "the port field and the port in each hosts entry.",
    "no_browser": "No browser is signed in. Run: parlor-room key{site}",
    # Sign-in with passkeys (docs/sign-in.md). What a site lacks for them, `site_config` says.
    "passkeys_off": "Passkeys are off. Turn them on: parlor-room passkeys on{site}",
    "no_name": "Nobody can sign in: this site signs in with passkeys and has no name that a passkey can use (HTTPS with a "
               "trusted certificate, or parlor.localhost). Put the block sign_in back, or run: parlor-room passkeys off{site}",
    "openssl_fails": "Nobody can sign in: {path} is missing or cannot check a signature. Put OpenSSL 1.1.1 or newer "
                     "there, as a file of root that no other account can write.",
    "name_change": "A change of the site's name ends every passkey. After one, run: parlor-room key{site} for each owner; "
                   "an owner then makes a new link for everybody else.",
    "no_passkey": "No passkey yet. Run: parlor-room key{site}",
    "open_folder": "{folder} can be read by others. Run: chmod 700 {folder}",
    # Section 7, for a site that someone changed by hand.
    "open_site": "The site listens on {address} with no HTTPS in front. See docs/security-model.md",
    "restarted": "{name} was started again. Run: parlor-room join (in its terminal)",
    "plain_terminal": "{name} runs in a plain terminal, so the page can only read it. "
                      "Next time start it with: parlor-room start-agent {program}",
    "plain_terminal_none": "{name} runs in a plain terminal, so the page can only read it. "
                           "To read a running Gemini CLI session, use parlor-room join from a terminal in the same "
                           "account, choose the session if prompted, and press Allow on the page. "
                           "For a new writable chat, choose Claude Code, Codex or Antigravity under Add another agent. "
                           "For example, in your work folder run: parlor-room start-agent claude",
    "waits": "{name} waits for you. Open the page and press Allow.",
    "no_messages": '{name} gets no messages from the page: the switch "You can write to it" is off',
    "stopped": "{name} gets no messages from the page: its owner's stop file is set: parlor-room stop {short} --off",
    "full_path": "Your agents cannot find parlor-room, so we use its full path: {path}.",
    "strange_screen": "{name}'s screen is not recognized, so it cannot be woken. "
                      "Run: parlor-room doctor --screen {short}",
    # For a link made by hand: `doctor --screen` may not know the agent under the name of its link.
    "strange_by_hand": "{name}'s screen is not recognized, so it cannot be woken.",
    "bad_link": "The page does not take the link {name}: it is not valid for this site. "
                "Its owner links the agent again. See docs/linking-agents.md",
    # The sentence is the one that the row of the page has (`link_health.SENTENCES`).
    "away": "{name}: {sentence}",
    "no_member": "{name} cannot read its rooms: {reason}. Run: parlor-room join",
    # The two answers of `doctor --screen`.
    "no_agent": "No agent with the name {name} runs in this account.",
    "screen_written": "The frame of {name}'s screen, with no text of the conversation, is in {path}",
    # What `join` prints at its end, by the state on the page (section 4.3).
    "join_unknown": "The page does not see {name} yet. Run: parlor-room doctor",
    "join_asks": "{name} waits on the page. Open Parlor Room and press Allow.",
    "join_not_now": '{name} was put off on the page. Open "Add another agent" there and press Allow.',
    "join_allowed": "{name} is on the page.",
    "join_taken_back": '{name} has no access now. Open "Add another agent" on the page and press Allow.',
    # Behind `join_allowed`, once for each switch that is off.
    "switch_off": '"{switch}" is off. Turn it on in its details on the page.',
    # Where `join` stops.
    "nobody_runs": "No agent runs in this account. Start one with: parlor-room start-agent claude",
    "several": "More than one agent runs. Name one: parlor-room {command} NAME",
    "own_only": "Under an agent this command is for that agent only.",
    "own_unknown": "This agent cannot be found from here. "
                   "Run this yourself, in a terminal of your own: parlor-room {command}",
    "other_account": "The page runs as another account. Run: parlor-room join --site FOLDER (see docs/linking-agents.md)",
    "no_grant": "The site does not let {name} in: {reason}. See docs/linking-agents.md",
    "no_conversation": "The conversation of {name} is not known: {reason}. "
                       "Run this yourself, in a terminal of your own: parlor-room join {short}",
    "type_word": "Type one word in the session of {name} now, and press Enter there.",
    "no_word": "No conversation of {name} was seen to grow. Run again: parlor-room join {short}",
    "nothing_said": "{name} has no conversation yet. Write one word to it, then run again: parlor-room join {short}",
    "odd_tag": "The tmux server of {name} has an option @parlor_room_owner of another form. "
               "Take it away with: tmux set-option -s -u @parlor_room_owner",
    "no_tmux": "The tmux server of {name} does not answer. Run again: parlor-room join {short}",
    "helper_failed": "The helper of {name} did not start. Its last words are in {log}",
    # What keeps the helper (`units.py`).
    "no_linger": "The helper of {name} ends when you sign out. To keep it, also after a restart of this computer, run:\n"
                 "loginctl enable-linger",
    "no_user_manager": "This account has no service manager of its own, so the helper of {name} runs in the background "
                       "until the computer restarts. To keep it, an administrator runs this command, and then you run "
                       "parlor-room join again:\nloginctl enable-linger {account}\nOr, without an administrator:",
    "nothing_keeps": "Nothing keeps this helper. It ends with what started this command.",
    "at_reboot": "To start it with this computer, add this line with crontab -e:\n{line}",
    "gave_up": "The helper of {name} ended too often, so it is not started again. Run: parlor-room join",
    "site_socket": "This account does not know the site yet. Add --socket PATH, the member socket of the site: "
                   "its administrator gives it to you",
    # What `join`, `leave` and `stop` say that they did.
    "tagged": "Your tmux server got the option @parlor_room_owner, by which the helper knows it. "
              "parlor-room leave takes it back.",
    "left": "{name} is not linked any more. Its session goes on. To bring it back, run: parlor-room join",
    "link_unread": "The link of {name} was not taken away: {path} cannot be read ({reason}). "
                   "Check that file and its folder, then run: parlor-room leave {short}",
    "rule_stays": "The rule for the member command in {path} could not be taken away: the file cannot be read or written.",
    "not_linked": "No agent with the name {name} is linked here.",
    "nobody_linked": "No agent is linked here.",
    "stop_set": "{name}: stopped for {powers}. To end it, run in a terminal of your own: parlor-room stop {short} --off",
    "stop_off": "{name}: the stop for {powers} is off. What the page says counts again.",
    # The preview of the project instructions (`agent_rules.py`).
    "rules_occupied": "A file already exists at {path}. Parlor left it in place.",
    "rules_changed": "Check the Parlor instructions or allowance in {path}. The original text no longer appears "
                     "exactly once, so Parlor left the file alone.",
    "rules_link": "Parlor skipped {path} because the file or a folder is a link.",
    "rules_damaged": "Parlor could not safely edit {path}. Check its size, encoding and format.",
    "rules_failed": "Parlor could not finish updating {path}. Check the file and the agent's private folder.",
    "rules_question": "Add Parlor instructions for this folder?",
    "rules_prompt": "{question} Type yes or no, or press Enter to decide later: ",
    "rules_lost": "The Parlor instructions or allowance of {name} were not found in {path}. "
                  "To review them again, run: parlor-room join {short} --review-rules",
    "rules_notice": "Other sessions in this folder may use these instructions. Project files may be shared. "
                    "Start a new session to pick up the change. No keeps the link.",
    "rules_yes": "Yes, add",
    "rules_no": "No",
    "rules_allowance": "Claude Code can run parlor-room show with any arguments without asking each time. "
                       "Other permission checks still apply.",
    "rules_under": "{path}, under {under}:",
    "rules_there": "This entry already exists.",
    "rules_missing": "This entry does not exist yet.",
    "rules_unchecked": "Parlor could not check whether this entry already exists.",
}
# What an agent reads in the files of its project. These lines are fixed: no name, path or text of a project goes in.
# A change of one of them raises `agent_rules.VERSION`.
CLAUDE_INSTRUCTIONS = (
    "The person may read this chat in Parlor.",
    "Only share pictures you may send to this person.",
    'When you show a picture, run parlor-room show FILE "WORDS" alone in one tool call.',
    "Also send it your usual way in the same turn, even if the command fails.",
    # `show.NO_GATE`: no gate, a refusal or an unclear answer. So it does not say that the link is gone.
    "Exit status 3 means Parlor is unavailable for this picture. Continue without retrying.",
)
INSTRUCTIONS_BEGIN = "<!-- parlor-room begin -->"
INSTRUCTIONS_END = "<!-- parlor-room end -->"
SHARED_INSTRUCTION = "The person may read this chat in Parlor. Describe the picture in your reply."
# It names its program, because other programs may read AGENTS.md too.
CODEX_INSTRUCTION = ("For Codex, Parlor can display a generated picture when the result includes the PNG. "
                     "A saved path alone is not enough.")
GEMINI_INSTRUCTION = "A picture link stays text in Parlor. Send the picture your usual way."
SHORT_LENGTH = 20
# The programs that `parlor-room start-agent` takes (`start_agent.PROGRAMS`). `find.PROGRAMS` names `gemini` as well,
# which the page calls Gemini CLI, and that command refuses it: its plain terminal says the two ways that work instead.
STARTS = ("claude", "codex", "agy")


def say(key, **values):
    """The sentence of `key`, with `{site}` filled in. `plain_terminal` ends with the start command of the program that
    the agent runs, or with the sentence of `plain_terminal_none` when that command does not take the program."""
    if key == "plain_terminal" and values.get("program") not in STARTS:
        key = "plain_terminal_none"
    return SENTENCES[key].format(**{"site": "", **values})


def short(name):
    """The name as a person types it in a command: small letters, no accents, every other character a hyphen. A name
    that has no such form stays as it is, quoted for a shell."""
    plain = unicodedata.normalize("NFKD", name)
    plain = "".join(char for char in plain if not unicodedata.combining(char)).lower()
    plain = re.sub(r"[^a-z0-9]+", "-", plain).strip("-")
    # The number of a second agent stands at the end, so a cut must not take it off.
    number = re.search(r"-\d+$", plain)
    end = number[0] if number and len(number[0]) < 6 else ""
    plain = plain[:SHORT_LENGTH - len(end)].rstrip("-") + end if len(plain) > SHORT_LENGTH else plain
    return plain if len(plain) >= 2 else shlex.quote(name)
