"""The image files of a room: one image for each message, the total limit, and which member took an image.

A stub until step R1: no file is written or read, and every upload is refused.
"""

from .pipeline import Refusal


BUILT = False


def ensure_schema(tx):
    """Create this module's tables. The stub has none."""


def healthy(tx):
    """The module can read its state. True for a stub with no table."""
    return True


def save(tx, uploader, client_msg_id, image, data):
    """Store one checked and cleaned upload; return its record as a dict. The stub refuses."""
    raise Refusal(503, "policy_unavailable")


def attach(tx, image_id, stored, sender):
    """Bind one stored image to one message. The stub refuses."""
    raise Refusal(503, "policy_unavailable")


def describe(tx, seqs):
    """The image records of these messages, by message. The stub holds none."""
    return {}


def open_for_member(tx, member_id, seq):
    """The record and the path of the image of a message that the member has. The stub holds no image."""
    raise Refusal(404, "no_image")


def sweep(tx):
    """Delete the uploads that no message took in time. The stub holds none."""


def prune(tx, below_seq):
    """Delete the images of the messages below `below_seq`; `store.prune` calls this. The stub holds none."""


def summary(tx):
    return None
