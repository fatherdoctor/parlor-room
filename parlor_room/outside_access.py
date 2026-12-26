"""Who may share with another site, and whether this site is fit for the workers that do it.

A session from a link proves only that somebody once had the link. That is enough on this site and not for anything that
leaves it, so sharing needs a session that a passkey made, on a site that signs in with passkeys now.

Both checks judge one record, read under the lock of the access file. The answer holds while the lock does: a caller
that writes or sends because of it holds `access.locked()` around the check and that step. Neither check writes, and
neither stands in the way of the terminal: `parlor-room key` and `parlor-room passkeys off` work as before.
"""

from .access import Access, _find, _principal, digest


UNAVAILABLE = "unavailable"  # The access file is missing, damaged, not private or not readable.
SIGNED_OUT = "signed_out"  # No live session: unknown, expired, or ended with its account or its passkey.
PASSKEYS_OFF = "passkeys_off"  # The site signs in with links, also while its first passkey is not proved yet.
SIGN_IN_AGAIN = "sign_in_again"  # A live session from a link, on a site that has passkeys now.
NAME_NEEDED = "name_needed"  # The configuration has no name that a passkey can use.
OWNER_PASSKEY_NEEDED = "owner_passkey_needed"  # No enabled owner has a passkey, as after `parlor-room key`.


def share_session(access, token):
    """The `Principal` behind this cookie and None, or None and the word that says why it may not share.

    The mode, the account, the session and its passkey are judged together. The role is in the answer: which role an act
    needs is for the route of that act to say."""
    record = access.read_locked()
    if record is None:
        return None, UNAVAILABLE
    # A live session has an enabled account at the same revision and, when a passkey made it, that passkey still.
    device = _find(Access.valid_sessions(record), digest(token)) if Access.well_formed(token) else None
    if device is None:
        return None, SIGNED_OUT
    if record["sign_in"]["mode"] != "passkey":
        return None, PASSKEYS_OFF
    if device["passkey"] is None:
        return None, SIGN_IN_AGAIN
    return _principal(record, device), None


def site_missing(access, site):
    """None when a worker may do outside work for this site now, else the word for what is missing.

    A worker has no cookie, so it asks this before each piece of work and never keeps the answer. It starts no program,
    so it can be asked under the lock; whether OpenSSL is fit is for `passkeys on` and `doctor` to say."""
    sign_in = site.sign_in
    if sign_in is None or not (sign_in.is_local or sign_in.origin.startswith("https://")):
        return NAME_NEEDED
    record = access.read_locked()
    if record is None:
        return UNAVAILABLE
    if record["sign_in"]["mode"] != "passkey":
        return PASSKEYS_OFF
    owners = {row["id"] for row in record["accounts"] if row["enabled"] and row["role"] == "owner"}
    return None if any(row["account"] in owners for row in record["passkeys"]) else OWNER_PASSKEY_NEEDED
