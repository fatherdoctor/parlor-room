"""Turn a permission request into a card and a short description."""

import re

from .questions import entry_problem
from .transcript_parts import _at


# The permission requests that the page can show, by tool: the sentence of the card and the name of its main part.
PERMISSION_TOOLS = {
    "Bash": ("Claude wants to run a command", "Command"),
    "Write": ("Claude wants to write a file", "File"),
    "Edit": ("Claude wants to change a file", "File"),
    "WebFetch": ("Claude wants to read a web page", "Address"),
    "WebSearch": ("Claude wants to search the web", "Search for"),
    "agy Command": ("Gemini wants to run a command", "Command"),
    "agy Create file": ("Gemini wants to create a file", "File"),
    "agy Pending edit": ("Gemini wants to change a file", "File"),
    "agy File access": ("Gemini wants to access a file", "File"),
}
PERMISSION_CHOICES = [{"id": "allow", "label": "Allow once"}, {"id": "deny", "label": "Deny"}]
GEMINI_PERMISSION_CHOICES = [PERMISSION_CHOICES[0], {**PERMISSION_CHOICES[1],
                                                     "scope": "Gemini stops what it was doing."}]
PERMISSION_WORDS = {"allow": "allowed", "deny": "denied"}
QUESTION_TOOLS = {"AskUserQuestion": ("question", "Claude asks a question"),
                  "ExitPlanMode": ("plan", "Claude wants to exit plan mode")}
QUESTION_WORDS = {"answer": "answered", "allow": "approved", "deny": "declined"}
MAX_SHORT = 120


def permission_card(entry, provider="claude"):
    """`(pending entry, short line)` for one entry of `permission_list`, or None. An entry is taken as a whole or not at
    all: a card with a part or a choice less would be another question."""
    if not isinstance(entry, dict) or set(entry) - {"cut", "kind", "fields"} != {"id", "context", "choices"}:
        return None
    identifier, context, cut = entry["id"], entry["context"], entry.get("cut", False)
    if (not isinstance(identifier, str) or not re.fullmatch("[0-9a-f]{32}", identifier)
            or "cut" in entry and cut is not True or not isinstance(context, dict) or next(iter(context), None) != "Tool"
            or not all(isinstance(value, str) for value in context.values())):
        return None
    tool = context["Tool"]
    card = {**{key: value for key, value in entry.items() if key != "context"},
            "parts": [{"name": name, "text": value} for name, value in context.items() if name != "Tool"]}
    if provider == "claude" and tool in QUESTION_TOOLS:
        kind, card["summary"] = QUESTION_TOOLS[tool]
        if card.get("kind") != kind or ("fields" in card) != (kind == "question") or entry_problem(card):
            return None
        whole = (context.get("Plan", "").strip() if kind == "plan"
                 else next((part["text"].strip() for part in card["parts"] if part["text"].strip()), ""))
    else:
        gemini = provider == "gemini"
        if (tool not in PERMISSION_TOOLS or {"kind", "fields"} & card.keys()
                or gemini != tool.startswith("agy ") or gemini and cut):
            return None
        card["summary"], main = PERMISSION_TOOLS[tool]
        choices = GEMINI_PERMISSION_CHOICES if gemini else PERMISSION_CHOICES[1:] if cut else PERMISSION_CHOICES
        if card["choices"] != choices:
            return None
        whole = context.get(main, "").strip()
    if not whole:
        return None
    short = whole.splitlines()[0].rstrip()
    max_short = _at("MAX_SHORT", MAX_SHORT)
    if short != whole or len(short) > max_short:
        short = short[:max_short - 1] + "\u2026"
    return card, short
