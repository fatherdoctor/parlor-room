"""A fake authenticator: it makes the answers of a passkey in the JSON form, with a switch for each fault.

For the tests of parlor_room/passkey.py and of the later passkey modules. It holds no private key: the caller gives
`sign(data)` and the COSE key that belongs to it. Every account, ID and key is invented.

The switches are keywords of `registration` and `assertion`:
`client` (members to set in the client data), `hashed_rp` (the RP ID that is hashed in the place of the true one),
`flags` (all of them, as one number), `count`, `ident` (the ID outside), `raw_id` (text), `inner_id` (the ID in the
attested data), `key` (the bytes of the COSE key), `statement` (members to set in the attestation object), `after`
(bytes after the attestation object), `tail` (bytes after the authenticator data), `handle` (bytes, or None for no
user handle) and `signature`.
"""

import base64
import hashlib
import json


UP, UV, BE, BS, AT, ED = 0x01, 0x04, 0x08, 0x10, 0x40, 0x80
ACCOUNT = "a3f09c1d2b7e"
# The public base point of the curve P-256 (NIST SP 800-186, 3.2.1.3), as an ES256 point in COSE form. It is a true
# point of the curve and nothing private belongs to it. In words of 32 bits, as the standard prints it.
X = bytes.fromhex("6b17d1f2 e12c4247 f8bce6e5 63a440f2 77037d81 2deb33a0 f4a13945 d898c296")
Y = bytes.fromhex("4fe342e2 fe1a7f9b 8ee7eb4a 7c0f9e16 2bce3357 6b315ece cbb64068 37bf51f5")
ES256_KEY = {1: 2, 3: -7, -1: 1, -2: X, -3: Y}


def text(raw):
    """Base64url with no padding."""
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def cbor(value):
    """Write an integer, bytes, text or a map as CBOR, in the shortest form."""
    def head(major, number):
        if number < 24:
            return bytes([major << 5 | number])
        step = next(step for step in range(4) if number < 1 << (8 << step))
        return bytes([major << 5 | 24 + step]) + number.to_bytes(1 << step, "big")
    if isinstance(value, int):
        return head(0, value) if value >= 0 else head(1, -1 - value)
    if isinstance(value, bytes):
        return head(2, len(value)) + value
    if isinstance(value, str):
        return head(3, len(value.encode())) + value.encode()
    return head(5, len(value)) + b"".join(cbor(key) + cbor(item) for key, item in value.items())


class Authenticator:
    """One passkey of one account. A synced one sets BE and BS and its counter stays 0; else each use counts up."""

    def __init__(self, sign, *, account=ACCOUNT, ident=bytes(range(1, 17)), key=None, synced=False, count=0):
        self.sign, self.account, self.ident, self.synced, self.count = sign, account, ident, synced, count
        self.key = ES256_KEY if key is None else key
        self.flags = UP | UV | (BE | BS if synced else 0)

    def registration(self, challenge, origin, rp_id, **change):
        """The answer of `navigator.credentials.create()`, as `toJSON()` gives it."""
        ident = change.get("inner_id", self.ident)
        attested = bytes(16) + len(ident).to_bytes(2, "big") + ident + change.get("key", cbor(self.key))
        data = self._data(rp_id, change, AT, attested)
        statement = cbor({"fmt": "none", "attStmt": {}, "authData": data, **change.get("statement", {})})
        client = self._client("webauthn.create", challenge, origin, change)
        return self._answer(change, {"clientDataJSON": text(client),
                                     "attestationObject": text(statement + change.get("after", b""))})

    def assertion(self, challenge, origin, rp_id, **change):
        """The answer of `navigator.credentials.get()`, as `toJSON()` gives it. The signature is over what is sent."""
        if not self.synced:
            self.count += 1
        client = self._client("webauthn.get", challenge, origin, change)
        data = self._data(rp_id, change, 0)
        signature = change.get("signature") or self.sign(data + hashlib.sha256(client).digest())
        response = {"clientDataJSON": text(client), "authenticatorData": text(data), "signature": text(signature)}
        handle = change.get("handle", self.account.encode())
        if handle is not None:
            response["userHandle"] = text(handle)
        return self._answer(change, response)

    def _client(self, kind, challenge, origin, change):
        data = {"type": kind, "challenge": text(challenge), "origin": origin, "crossOrigin": False}
        data.update(change.get("client", {}))
        return json.dumps(data).encode()

    def _data(self, rp_id, change, more, attested=b""):
        head = hashlib.sha256(change.get("hashed_rp", rp_id).encode()).digest()
        flags, count = change.get("flags", self.flags | more), change.get("count", self.count)
        return head + bytes([flags]) + count.to_bytes(4, "big") + attested + change.get("tail", b"")

    def _answer(self, change, response):
        ident = text(change.get("ident", self.ident))
        return {"id": ident, "rawId": change.get("raw_id", ident), "type": "public-key", "response": response,
                "authenticatorAttachment": "platform", "clientExtensionResults": {}}
