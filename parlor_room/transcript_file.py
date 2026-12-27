"""The pieces that the search over a transcript and its pages of history share: how far back the history goes, the
opening of the file for reading with its checks, and the ID that the page has for one row."""

import os
import stat


# How far back a page of history goes. A record older than this is on no page, so no walk looks for it either.
HISTORY_SECONDS = 7 * 86400


def open_transcript(path, owner_uid):
    """The transcript opened for reading, and its `stat`. ValueError when it is no regular file of `owner_uid`
    any more."""
    source = os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb")
    try:
        info = os.fstat(source.fileno())
        if (not stat.S_ISREG(info.st_mode) or not info.st_nlink
                or (owner_uid is not None and info.st_uid != owner_uid)):
            raise ValueError("The transcript changed")
    except BaseException:
        source.close()
        raise
    return source, info


def event_id(info, step, index=0):
    """The ID that the page has for one row of a record."""
    return f"{info.st_ino}:{step}:{index}"
