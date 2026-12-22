"""The sentences of a fault and the command that cures it, each one once (docs/designs/first-install.md, section 6).

`doctor`, `setup`, `join` and the page all take them from here, so one fault has one sentence everywhere.
"""

import re
import shlex
from dataclasses import dataclass


@dataclass(frozen=True)
class Line:
    key: str
    text: str
    status: int  # What this line gives to the exit status: 0 for a good check or a note, 1 for a fault.


# key: (the check in a few words, the sentence when it fails, its exit status)
SENTENCES = {
    "site": ("the configuration is valid", "No site yet. Run: parlor-room setup", 1),
    "server": ("the server answers", "Parlor Room does not run. Run: {start}", 1),
    "port": ("the port is ours",
             "Port {port} belongs to another program. Run: parlor-room setup --port {free}", 1),
    "open": ("the site is not open to the network",
             "The site listens on {address} with no HTTPS in front. See docs/security-model.md", 1),
    "device": ("a browser is signed in", "No browser is signed in. Run: parlor-room key", 1),
    "folder": ("the folders are private", "{folder} can be read by others. Run: chmod 700 {quoted}", 1),
    "helper": ("{name}: its helper runs", "{name} was started again. Run: parlor-room join", 1),
    "write": ("{name}: the page can write to it",
              "{name} runs in a plain terminal, so the page can only read it. "
              "Next time start it with: parlor-room start-agent {program}", 1),
    "powers": ("{name}: it gets messages from the page",
               "{name} gets no messages from the page. "
               "To change it, run in a new terminal window: parlor-room join {handle}", 1),
    "command": ("your agents find parlor-room",
                "Your agents cannot find parlor-room, so we use its full path: {path}.", 0),
    "screen": ("{name}: its screen is known",
               "{name}'s screen is not recognized, so it cannot be woken. "
               "Run: parlor-room doctor --screen {handle}", 1),
    "member": ("{name}: it can read its rooms", "{name} cannot read its rooms: {reason}. Run: parlor-room join", 1),
}

START_SERVER = "parlor-room serve"
START_SERVICE = "systemctl --user start parlor-room"


def handle(name):
    """The short form of an agent's name that a person types in a command: "Shop 2" is shop-2."""
    return re.sub(r"[^\w-]+", "-", name.casefold()).strip("-") or "agent"


def _filled(text, values):
    if "name" in values:
        values = {"handle": shlex.quote(handle(values["name"])), **values}
    if "folder" in values:
        values = {"quoted": shlex.quote(str(values["folder"])), **values}
    return text.format(**values)


def good(key, **values):
    """The line of a check that found nothing wrong."""
    return Line(key, "ok: " + _filled(SENTENCES[key][0], values), 0)


def say(key, **values):
    """The sentence of a failed check."""
    _, sentence, status = SENTENCES[key]
    return Line(key, _filled(sentence, values), status)
