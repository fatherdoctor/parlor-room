"""The sentences that name a fault and the command that cures it (docs/designs/first-install.md, section 6).

Each one stands here once, for `doctor`, `setup`, `join` and the page, so a person reads the same words everywhere.
"""

import re
import shlex
import unicodedata


# `{site}` is empty for the default configuration, else a blank and the path that the person gave.
SENTENCES = {
    "no_site": "No site yet. Run: parlor-room setup{site}",
    # Not in the table: "No site yet" would be wrong for a file that is there, and setup refuses such a file.
    "bad_site": "The site's configuration is not valid. Run: parlor-room check{site}",
    "server_down": "Parlor Room does not run. Run: parlor-room serve{site}",
    "service_down": "Parlor Room does not run. Run: systemctl --user start parlor-room",
    "port_taken": "Port {port} belongs to another program. Run: parlor-room setup{site} --port {free}",
    "no_browser": "No browser is signed in. Run: parlor-room key{site}",
    "open_folder": "{folder} can be read by others. Run: chmod 700 {folder}",
    # Section 7, for a site that someone changed by hand.
    "open_site": "The site listens on {address} with no HTTPS in front. See docs/security-model.md",
    "restarted": "{name} was started again. Run: parlor-room join (in its terminal)",
    "plain_terminal": "{name} runs in a plain terminal, so the page can only read it. "
                      "Next time start it with: parlor-room start-agent {program}",
    "no_messages": "{name} gets no messages from the page. "
                   "To change it, run in a new terminal window: parlor-room join {short}",
    "full_path": "Your agents cannot find parlor-room, so we use its full path: {path}.",
    "strange_screen": "{name}'s screen is not recognized, so it cannot be woken. "
                      "Run: parlor-room doctor --screen {short}",
    "no_member": "{name} cannot read its rooms: {reason}. Run: parlor-room join",
    # The two answers of `doctor --screen`.
    "no_agent": "No agent with the name {name} runs in this account.",
    "screen_written": "The frame of {name}'s screen, with no text of the conversation, is in {path}",
}
SHORT_LENGTH = 20


def say(key, **values):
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
