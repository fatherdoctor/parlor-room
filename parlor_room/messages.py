"""Shared limits for operator input and untrusted provider text."""

MAX_MESSAGE = 8_000
MAX_TEXT = 16_384
MAX_JSON = 12 * MAX_MESSAGE + 1024
COMMAND_PREFIXES = ("/", "!", "#", "@")


class MessageError(ValueError):
    """An input error safe to show directly to the operator."""


def validate_message(message, *, multiline):
    if not isinstance(message, str) or not message.strip() or len(message) > MAX_MESSAGE:
        raise MessageError(f"Enter a plain text message of at most {MAX_MESSAGE:,} characters.")
    if not multiline and any(char in message for char in "\r\n"):
        raise MessageError("This provider accepts one line. Send multiple lines from the terminal.")
    if not all(char.isprintable() or (multiline and char in "\n\t") for char in message):
        raise MessageError("Remove control characters from the message.")
    if message.lstrip().startswith(COMMAND_PREFIXES):
        raise MessageError("Send provider commands from the terminal.")


def display_text(value, limit=MAX_TEXT):
    return "".join(char for char in value[:limit] if char.isprintable() or char in "\n\t")


def approval_field(value, limit):
    """Keep a field on one line and show each embedded control visibly."""
    if not isinstance(value, str) or not value:
        return None
    labels = {"\n": "[LF]", "\r": "[CR]", "\t": "[TAB]"}
    field = "".join(char if char.isprintable() else labels.get(char, f"[U+{ord(char):04X}]")
                    for char in value[:limit])
    return field if len(field) <= limit and len(value) <= limit else None
