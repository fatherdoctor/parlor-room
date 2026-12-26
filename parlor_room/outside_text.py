"""Check text that goes to another site or comes from one, before it is stored.

Both calls take the complete text after its JSON was decoded. In the raw JSON, an escape can hide the shape of an
access token, and in a part of a text a token can be cut in two. So bytes are refused, and a text over the limit is
refused and never cut.

A refusal is a `MessageError` with fixed words. It never repeats the input, so it is safe to show and to log.
Only the shapes that `masking.py` knows are found; this is no proof that a text holds no secret.
"""

from .masking import mask_text
from .messages import MAX_MESSAGE, MessageError


def check_outgoing(text):
    """Return the text unchanged, or refuse it when it holds a known token shape."""
    _check_form(text)
    # Refused and not masked: a user must learn that the text held a token, and nothing else may leave in its place.
    if mask_text(text) != text:
        raise MessageError("This text looks like it holds an access token. Remove it before you send the text.")
    return text


def mask_incoming(text):
    """Return the text with each known token shape masked. Only this result may be stored."""
    _check_form(text)
    return mask_text(text)


def _check_form(text):
    """The limits that the room store has for a message."""
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_MESSAGE:
        raise MessageError(f"The text must be plain text of at most {MAX_MESSAGE:,} characters.")
    # A character that shows as nothing could split a token, so that the mask misses it and a reader does not.
    if not all(char.isprintable() or char in "\n\t" for char in text):
        raise MessageError("The text must not hold control characters or hidden characters.")
