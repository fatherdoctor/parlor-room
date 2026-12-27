"""Judge the two answers of a passkey: the registration and the sign-in (docs/designs/sign-in.md, section 7).

Plain functions: no file, no lock, no network. The caller takes the challenge out before the call and looks again
after it. An answer comes in the JSON form of the specification (`toJSON()` of a credential): each binary field is
base64url with no padding. Every doubt is a `Refused`; no other exception leaves the two judges.
"""

import base64
import functools
import hashlib
import hmac
import json
import re


ES256, RS256 = -7, -257
PURPOSES = ("sign-in", "prove", "authorize")
UP, UV, BE, BS, AT, ED = 0x01, 0x04, 0x08, 0x10, 0x40, 0x80  # The flags of the authenticator data.
# The curve P-256 (NIST SP 800-186, 3.2.1.3): y*y = x*x*x - 3*x + B, modulo P. B in words of 32 bits, as printed.
_P = 2**256 - 2**224 + 2**192 + 2**96 - 1
_B = int.from_bytes(bytes.fromhex("5ac635d8 aa3a93e7 b3ebbd55 769886bc 651d06b0 cc53b0f6 3bce3c3e 27d2604b"), "big")
_DEPTH = 4  # An attestation object holds a map in a map; nothing that we read is deeper.


class Refused(Exception):
    """The answer is not accepted. `reason` is one word for the audit record, never for the browser."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def cbor(data):
    """Read one CBOR item that fills `data` to its last byte.

    Only what an attestation object and a COSE key need: integers, byte strings, text and maps with integer or text
    keys. Lengths are definite and in their shortest form, and no key comes twice. All else is refused.
    """
    if not isinstance(data, (bytes, bytearray)):
        raise Refused("cbor")
    try:
        value, end = _item(bytes(data), 0, 0)
    except UnicodeDecodeError:
        raise Refused("cbor") from None
    if end != len(data):
        raise Refused("cbor")
    return value


def _item(data, at, depth):
    if at >= len(data) or depth > _DEPTH:
        raise Refused("cbor")
    major, number = data[at] >> 5, data[at] & 31
    at += 1
    if number >= 28:  # An indefinite length, or a reserved value.
        raise Refused("cbor")
    if number >= 24:
        size = 1 << (number - 24)
        if size > len(data) - at:
            raise Refused("cbor")
        number = int.from_bytes(data[at:at + size], "big")
        at += size
        if number < (24 if size == 1 else 1 << 4 * size):  # A shorter form holds this number.
            raise Refused("cbor")
    if major == 0:
        return number, at
    if major == 1:
        return -1 - number, at
    # No array, tag, float or simple value, and no length that passes the end.
    if major not in (2, 3, 5) or number > len(data) - at:
        raise Refused("cbor")
    if major != 5:
        raw = data[at:at + number]
        return (raw if major == 2 else raw.decode("utf-8")), at + number
    pairs = {}
    for _ in range(number):
        key, at = _item(data, at, depth + 1)
        if not isinstance(key, (int, str)) or key in pairs:
            raise Refused("cbor")
        pairs[key], at = _item(data, at, depth + 1)
    return pairs, at


def _judge(judge):
    """Turn every fault of a judge into a refusal: a missing field, a wrong type, a verifier that raises."""
    @functools.wraps(judge)
    def strict(*args, **kwargs):
        try:
            return judge(*args, **kwargs)
        except Refused:
            raise
        except Exception:
            raise Refused("form") from None
    return strict


@_judge
def registration(answer, *, challenge, origin, rp_id, known=()):
    """Judge the answer to a `register` challenge and return the record of the new passkey.

    `known` holds the credential IDs that the site has, in the text form. The record has the names of the access
    file: `id`, `algorithm`, `key` (its numbers as base64url text), `count`, `backup_eligible` and `backed_up`.
    """
    response = answer["response"]
    _client_data(response, "webauthn.create", challenge, origin)
    ident = _ident(answer)
    statement = cbor(_raw(response["attestationObject"]))
    data = statement["authData"]
    if set(statement) != {"fmt", "attStmt", "authData"} or statement["fmt"] != "none" or statement["attStmt"] != {}:
        raise Refused("attestation")
    flags, count = _authenticator_data(data, rp_id)
    size = int.from_bytes(data[53:55], "big")  # After 16 bytes of AAGUID. The key fills the rest: there is no ED.
    if flags & (AT | ED) != AT or len(data) < 55 + size or data[55:55 + size] != _raw(ident):
        raise Refused("attested")
    if ident in known:
        raise Refused("known")
    algorithm, key = _key(cbor(data[55 + size:]))
    return {"id": ident, "algorithm": algorithm, "key": key, "count": count,
            "backup_eligible": bool(flags & BE), "backed_up": bool(flags & BS)}


@_judge
def assertion(answer, *, challenge, origin, rp_id, passkey, purpose, verify, account=None):
    """Judge the answer to a `sign-in`, `prove` or `authorize` challenge.

    `passkey` is the stored record, or the pending one for a proof: `id`, `account`, `algorithm`, `key`, `count` and
    `backup_eligible`. `verify(algorithm, key, data, signature)` is the signature check; only True passes. `account`
    is the session's own account, needed for `authorize`; when given for another purpose it must match as well. A
    user handle is the account's ID in UTF-8. Returns the new `count`, `backed_up` and `user_handle` (None when none
    came). The caller writes the count only if the stored one is still `passkey["count"]`.
    """
    if purpose not in PURPOSES:
        raise Refused("purpose")
    response = answer["response"]
    client = _client_data(response, "webauthn.get", challenge, origin)
    owner, stored = passkey["account"], passkey["count"]
    if _ident(answer) != passkey["id"] or passkey["algorithm"] not in (ES256, RS256):
        raise Refused("passkey")
    if not isinstance(owner, str) or not owner or type(stored) is not int:
        raise Refused("passkey")
    data = _raw(response["authenticatorData"])
    flags, count = _authenticator_data(data, rp_id)
    if len(data) != 37 or flags & (AT | ED):
        raise Refused("attested")
    if bool(flags & BE) is not passkey["backup_eligible"]:
        raise Refused("backup")
    handle = response.get("userHandle")
    handle = None if handle is None else _raw(handle)  # Absent or null is "none came"; all else must be the text.
    if (handle is None and purpose != "authorize") or (handle is not None and handle != owner.encode("utf-8")):
        raise Refused("who")
    if (purpose == "authorize" or account is not None) and account != owner:
        raise Refused("who")
    signed = data + hashlib.sha256(client).digest()
    if verify(passkey["algorithm"], passkey["key"], signed, _raw(response["signature"])) is not True:
        raise Refused("signature")
    if (stored or count) and count <= stored:  # After the signature: this refusal says that a true key ran back.
        raise Refused("counter")
    return {"count": count, "backed_up": bool(flags & BS), "user_handle": None if handle is None else owner}


def _text(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _raw(text):
    """The bytes of base64url text, in its one form: no padding, no other character, no spare bits."""
    if not isinstance(text, str) or not re.fullmatch(r"[A-Za-z0-9_-]*", text):
        raise Refused("base64url")
    raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    if _text(raw) != text:
        raise Refused("base64url")
    return raw


def _ident(answer):
    ident = answer["id"]
    if answer["rawId"] != ident or answer.get("type") != "public-key" or not 1 <= len(_raw(ident)) <= 1023:
        raise Refused("id")
    return ident


def _no_key_twice(pairs):
    members = dict(pairs)
    if len(members) != len(pairs):
        raise Refused("client data")
    return members


def _client_data(response, kind, challenge, origin):
    """Check the client data and return the bytes that came; the signature is over their hash."""
    raw = _raw(response["clientDataJSON"])
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_key_twice)
    if type(data) is not dict or data.get("type") != kind:
        raise Refused("type")
    sent, wanted = data.get("challenge"), _text(challenge)
    if len(challenge) < 16 or type(sent) is not str or not hmac.compare_digest(sent.encode(), wanted.encode()):
        raise Refused("challenge")
    if not isinstance(origin, str) or not origin or data.get("origin") != origin:
        raise Refused("origin")
    if data.get("crossOrigin", False) is not False or "topOrigin" in data:
        raise Refused("framing")
    return raw


def _authenticator_data(data, rp_id):
    """Check the RP ID hash and the flags that both ceremonies share; return the flags and the counter."""
    if type(data) is not bytes or len(data) < 37 or not isinstance(rp_id, str) or not rp_id:
        raise Refused("authenticator data")
    if not hmac.compare_digest(data[:32], hashlib.sha256(rp_id.encode("utf-8")).digest()):
        raise Refused("rp")
    flags = data[32]
    if flags & (UP | UV) != UP | UV or flags & (BE | BS) == BS:
        raise Refused("flags")
    return flags, int.from_bytes(data[33:37], "big")


def _key(cose):
    """The algorithm and the numbers of a COSE key that is one of the two kinds and well formed."""
    kind = (cose.get(1), cose.get(3), set(cose))
    if kind == (2, ES256, {1, 3, -1, -2, -3}) and cose[-1] == 1:  # EC2 on P-256, a point in full and on the curve.
        if type(cose[-2]) is type(cose[-3]) is bytes and len(cose[-2]) == len(cose[-3]) == 32:
            x, y = int.from_bytes(cose[-2], "big"), int.from_bytes(cose[-3], "big")
            if x < _P and y < _P and (y * y - x * x * x + 3 * x - _B) % _P == 0:
                return ES256, {"x": _text(cose[-2]), "y": _text(cose[-3])}
    if kind == (3, RS256, {1, 3, -1, -2}):
        n, e = _number(cose[-1]), _number(cose[-2])
        if 2048 <= n.bit_length() <= 4096 and n & 1 and e & 1 and e > 1:
            return RS256, {"n": _text(cose[-1]), "e": _text(cose[-2])}
    raise Refused("key")


def _number(raw):
    """A number of an RSA key: bytes with no zero in front."""
    if type(raw) is not bytes or not raw[:1] > b"\x00":
        raise Refused("key")
    return int.from_bytes(raw, "big")
