"""Shared limits for operator input and untrusted provider text."""

import re
import unicodedata

MAX_MESSAGE = 8_000
MAX_TEXT = 16_384
MAX_JSON = 12 * MAX_MESSAGE + 1024
COMMAND_PREFIXES = ("/", "!", "#", "@")
JOINERS = ("\u200c", "\u200d")


# What a terminal program takes as text only inside a bracketed paste. As a key, a line break sends and a tab
# completes a word.
PASTE_ONLY = "\n\t"


class MessageError(ValueError):
    """An input error safe to show directly to the operator."""


def typed_text(message):
    """The text that a terminal gate types for a message of the page: CR LF is one line feed, and the line feeds
    before and after the text are gone. A CR that stands alone stays, and `validate_message` refuses it. Anything
    that is no text comes back as it is."""
    if not isinstance(message, str):
        return message
    return message.replace("\r\n", "\n").strip("\n")


def needs_paste(message):
    """True for a text that a terminal program must get as one bracketed paste."""
    return any(char in message for char in PASTE_ONLY)


def line_form(text):
    """What stays the same when a program records a text of several lines: the lines in their order, also the blank
    ones in the middle. A run of blanks is one space, and the blanks at the end of a line and the line breaks
    around the text do not count. A program can write a tab as spaces and can cut the end of a line."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return "\n".join(re.sub(r"[ \t]+", " ", line).rstrip(" ") for line in lines).strip("\n")


def validate_message(message, *, multiline):
    if not isinstance(message, str) or not message.strip() or len(message) > MAX_MESSAGE:
        raise MessageError(f"Enter a plain text message of at most {MAX_MESSAGE:,} characters.")
    if not multiline and any(char in message for char in "\r\n"):
        raise MessageError("This provider accepts one line. Send multiple lines from the terminal.")
    # Escape and the C1 controls are among the refused ones, so the end mark of a bracketed paste (ESC [ 201 ~, or
    # U+009B 201 ~) can never stand in a text: the rest of that text would be keys.
    if not all(char.isprintable() or (multiline and char in PASTE_ONLY) for char in message):
        raise MessageError("Remove control characters from the message.")
    if message.lstrip().startswith(COMMAND_PREFIXES):
        raise MessageError("Send provider commands from the terminal.")


def display_text(value, limit=MAX_TEXT):
    """Drop unsafe characters from text that is only shown; the limit counts input characters.

    Every Unicode space becomes a plain space. A joiner stays only directly between two kept characters
    that are not spaces, where it shapes a word or an emoji.
    """
    # Only for display. validate_message must keep refusing these characters, because a send must match the
    # transcript byte for byte, and approval_field must keep showing each one as a visible label.
    shown = [_display_char(char) for char in value[:limit]]
    return "".join(
        char for index, char in enumerate(shown)
        if char not in JOINERS or (0 < index < len(shown) - 1
                                   and _joinable(shown[index - 1]) and _joinable(shown[index + 1])))


def _display_char(char):
    """Return the character to show, or an empty string for a dropped one."""
    if unicodedata.category(char) == "Zs":
        return " "
    return char if char.isprintable() or char in "\n\t" or char in JOINERS else ""


def _joinable(char):
    return char != "" and not char.isspace() and char not in JOINERS


def approval_field(value, limit):
    """Keep a field on one line and show each embedded control visibly."""
    if not isinstance(value, str) or not value:
        return None
    labels = {"\n": "[LF]", "\r": "[CR]", "\t": "[TAB]"}
    field = "".join(char if char.isprintable() else labels.get(char, f"[U+{ord(char):04X}]")
                    for char in value[:limit])
    return field if len(field) <= limit and len(value) <= limit else None
