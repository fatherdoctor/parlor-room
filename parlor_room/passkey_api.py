"""The routes of the two passkey ceremonies: a link makes a passkey, and a passkey signs in (docs/designs/sign-in.md,
sections 2 and 7).

None of the three has a cookie. server.py reaches them as it reaches the enrollment: the Origin, the body and the two
throttles come first, and the place of a try stays taken after each answer 401. Each step takes its challenge out,
judges with no lock held, and lets the access file look again and commit. `publicKey` and `credential` are the JSON
forms of the specification: each binary field is base64url with no padding.
"""

import base64
import hmac
import json
import re
import threading
import time
from weakref import WeakKeyDictionary

from . import access_history, passkey
from .access import Access, digest, public_id
from .challenges import CHALLENGE_SECONDS, TERMINAL, Challenges, Full, link_ended, link_failed
from .passkey_verify import _finish, verification_slot
from .routes import PASSKEY_OPTIONS, PASSKEY_REGISTER, PASSKEY_SIGN_IN, Response, Route


MAX_BODY = 16 * 1024
# One body for every refusal of both ceremonies: a guess learns nothing. The audit record has the reason.
REFUSED = {"error": "Sign-in was refused"}
BUSY = {"error": "Too many tries"}

_waiting, _guard = WeakKeyDictionary(), threading.Lock()


def challenges_of(access):
    """The waiting challenges of this access file. All listeners of a site share them."""
    with _guard:
        if access not in _waiting:
            _waiting[access] = Challenges()
        return _waiting[access]


class _No(Exception):
    """A refusal. `code` is one word for the audit record; `ident` the credential ID when the site knows it; `link`
    the row of a living link, whose failed try is counted."""

    def __init__(self, code, ident=None, link=None):
        super().__init__(code)
        self.code, self.ident, self.link = code, ident, link


def _text(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _bytes(text):
    if not isinstance(text, str) or not re.fullmatch(r"[A-Za-z0-9_-]*", text):
        raise ValueError("Expected base64url text")
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _challenge(credential):
    """The challenge that the client data of an answer names, only to take it out. The judge reads the client data
    again, strictly. None for an answer that names none."""
    try:
        return _bytes(json.loads(_bytes(credential["response"]["clientDataJSON"]))["challenge"])
    except (TypeError, LookupError, ValueError, RecursionError):
        return None


def _verifier(openssl):
    """The signature check of `passkey_verify` with the configured program, for a key in the stored text form.

    `verify` is this same check with an audit record of its own. A refusal here leaves one record, that of the route,
    so the kind of failure goes there as the reason. The caller holds the slot of `verification_slot`."""
    def check(algorithm, key, data, signature):
        numbers = {name: _bytes(value) for name, value in key.items()}
        if algorithm == passkey.RS256:
            numbers = {name: int.from_bytes(value, "big") for name, value in numbers.items()}
        failure = _finish(algorithm, numbers, data, signature, openssl)
        if failure is not None:
            raise passkey.Refused(failure)
        return True
    return check


def _site(request):
    """The name and the one origin of the site. Without them no passkey belongs here."""
    site = request.settings.site.sign_in
    if site is None:
        raise _No("name")
    return site


def _link(access, key):
    """The living link with this key that makes a passkey, and the record that holds it. A look uses nothing."""
    record = access.read() if Access.well_formed(key) and access.private() else None
    if not record:
        raise _No("link")
    value = digest(key)
    row = next((row for row in record["invitations"] if hmac.compare_digest(row["digest"], value)), None)
    # A `session` link is the enrollment's: no purpose does the work of another.
    if row is None or row["purpose"] == "session" or link_ended(row, record, time.time()):
        raise _No("link")
    # Several links can wait for one free place in the history of their maker. Refused here, no passkey is made.
    if row["by"] != TERMINAL and not access_history.has_room(record, row["by"]["account"], time.time()):
        raise _No("history")
    return row, record


def _count(access, link):
    """Write one failed try of this link. The fifth ends it: `change` keeps only the links that live."""
    def edit(record):
        record["invitations"] = [link_failed(row) if row["digest"] == link["digest"] else row
                                 for row in record["invitations"]]
    try:
        access.change(edit)
    except (OSError, ValueError):
        pass  # The refusal stands without the count.


def _asks(challenge, site, allowed):
    """The options of an assertion for these credential IDs; none means any passkey of this site."""
    return {"challenge": _text(challenge.value), "rpId": site.name, "timeout": CHALLENGE_SECONDS * 1000,
            "userVerification": "required",
            "allowCredentials": [{"type": "public-key", "id": ident} for ident in allowed]}


def _offer(purpose, site, public, **fields):
    return Response(200, {"purpose": purpose, "canonical_origin": site.origin, "publicKey": public}, audit=fields)


def _step(work):
    """The handler of one step: each refusal is the one body, with its reason and its count."""
    def handler(request):
        try:
            return work(request, request.settings.access)
        except _No as no:
            if no.link:
                _count(request.settings.access, no.link)
            fields = {"code": no.code, **({"passkey": public_id(no.ident)} if no.ident else {})}
            return Response(401, REFUSED, audit=fields)
        except Full:
            return Response(429, BUSY, audit={"code": "challenges"})
    return handler


def options(request, access):
    """With the key of a link: the options that make a passkey for its account. With an empty object, in passkey
    mode: the options of a sign-in with any passkey of this site. Elsewhere the answer is 409 `link_mode`, the word
    the page reads to keep its words for a link."""
    body = request.body
    if "key" in body:
        site = _site(request)
        link, record = _link(access, body["key"])
        person = next(row for row in record["accounts"] if row["id"] == link["account"])
        challenge = challenges_of(access).for_link(request.peer, link)
        # `passkeys off` keeps the passkeys. Turning them on again needs a new one, also from a device that has one.
        kept = [] if link["purpose"] == "mode-change" else [
            row["id"] for row in record["passkeys"] if row["account"] == person["id"]]
        return _offer("register", site, {
            "challenge": _text(challenge.value), "rp": {"id": site.name, "name": request.settings.site.name},
            "user": {"id": _text(person["id"].encode()), "name": person["label"], "displayName": person["label"]},
            "pubKeyCredParams": [{"type": "public-key", "alg": algorithm}
                                 for algorithm in (passkey.ES256, passkey.RS256)],
            "timeout": CHALLENGE_SECONDS * 1000, "attestation": "none",
            "authenticatorSelection": {"residentKey": "required", "requireResidentKey": True,
                                       "userVerification": "required"},
            "excludeCredentials": [{"type": "public-key", "id": ident} for ident in kept]}, subject_id=person["id"])
    if body:
        raise ValueError("The options take a key or an empty object")
    mode = access.mode() if access.private() else None
    # No passkey is offered where the mode is not `passkey`: in link mode, and where the mode cannot be had, because
    # the file is not private or cannot be read. The page keeps the words of a link then, and never says that a
    # passkey is unknown; the record says `mode`, for the site has no mode to say.
    if mode is None:
        return Response(409, {"error": "link_mode"}, audit={"code": "mode"})
    if mode == "link":
        return Response(409, {"error": "link_mode"}, audit={"code": "link_mode"})
    site = _site(request)
    return _offer("sign-in", site, _asks(challenges_of(access).for_sign_in(request.peer), site, ()))


def register(request, access):
    """Judge a new passkey and keep it as pending, with the options of its proof. Nothing is written but the count
    of a failed try, and the link still lives."""
    site = _site(request)
    link, record = _link(access, request.body.get("key"))
    credential = request.body.get("credential")
    waiting = challenges_of(access)
    challenge = waiting.take(_challenge(credential), "register")
    if challenge is None or challenge.link != link["digest"]:
        raise _No("challenge", link=link)
    try:
        judged = passkey.registration(credential, challenge=challenge.value, origin=site.origin, rp_id=site.name,
                                      known={row["id"] for row in record["passkeys"]})
    except passkey.Refused as refused:
        raise _No(refused.reason, link=link) from None
    proof = waiting.for_proof(request.peer, link, judged["id"], judged)
    return _offer("prove", site, _asks(proof, site, [judged["id"]]),
                  passkey=public_id(judged["id"]), subject_id=link["account"])


def sign_in(request, access):
    """Judge an assertion and let the access file commit: with the key of a link it is the proof of the pending
    passkey, which is stored in that write; without one it is a sign-in with a stored passkey."""
    site = _site(request)
    credential = request.body.get("credential")
    link = _link(access, request.body["key"])[0] if "key" in request.body else None
    with verification_slot() as free:
        if not free:
            return Response(429, BUSY, audit={"code": "capacity"})
        challenge = challenges_of(access).take(_challenge(credential), "prove" if link else "sign-in")
        if challenge is None or (link and challenge.link != link["digest"]):
            raise _No("challenge", link=link)
        if link:
            stored = {**challenge.pending.key, "account": challenge.pending.account}
        else:
            ident = credential.get("id") if isinstance(credential, dict) else None
            stored = access.passkey(ident) if isinstance(ident, str) else None
            if stored is None:
                raise _No("passkey")
        try:
            result = passkey.assertion(credential, challenge=challenge.value, origin=site.origin, rp_id=site.name,
                                       passkey=stored, purpose=challenge.purpose, verify=_verifier(site.openssl))
        except passkey.Refused as refused:
            raise _No(refused.reason, ident=stored["id"], link=link) from None
    if link:
        proved = {**challenge.pending.key, "count": result["count"], "backed_up": result["backed_up"]}
        token = request.device.replaced_by(
            lambda previous: access.store_passkey(challenge.pending, proved, previous=previous))
    else:
        token = request.device.replaced_by(lambda previous: access.store_sign_in(stored, result, previous=previous))
    if not token:
        raise _No("commit", ident=stored["id"], link=link)
    return Response(200, {"ok": True}, token=token,
                    audit={"passkey": public_id(stored["id"]), "subject_id": stored["account"]})


ROUTES = {
    ("POST", PASSKEY_OPTIONS): Route(handler=_step(options), action="passkey_options", max_bytes=MAX_BODY),
    ("POST", PASSKEY_REGISTER): Route(handler=_step(register), action="passkey_register", max_bytes=MAX_BODY),
    ("POST", PASSKEY_SIGN_IN): Route(handler=_step(sign_in), action="passkey_sign_in", max_bytes=MAX_BODY),
}
