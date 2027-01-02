"""One touch of a passkey for one act (docs/designs/sign-in.md, section 8)."""

from dataclasses import replace
import hashlib
import json

from . import passkey
from .access import digest, public_id
from .challenges import Full
from .passkey_api import BUSY, _asks, _bytes, _challenge, _verifier, challenges_of
from .passkey_verify import verification_slot
from .routes import FAILURES, PERMISSIONS, ROLES, Device, Response, failure, permission_role, permitted


HEADER = "Parlor-Touch"
MAX_HEADER = 32 * 1024
TOUCH_NEEDED = "touch_needed"
PASSKEY_NEEDED = "passkey_needed"
REFUSED = {"error": "Touch was refused"}
UNAUTHORIZED = {"error": "Open a one-time Parlor Room link"}
NOT_ALLOWED = {"error": "not_allowed"}


def _refused(code, ident=None):
    fields = {"code": code, **({"passkey": public_id(ident)} if ident else {})}
    return Response(401, REFUSED, audit=fields)


def _recheck(now, actor, path):
    if now is None or now.device_id != actor.device_id:
        return Response(401, UNAUTHORIZED)
    if (now.account_id, now.role, now.revision) != (actor.account_id, actor.role, actor.revision):
        return Response(403, NOT_ALLOWED, audit={"code": "not_allowed"})
    minimum = permission_role(PERMISSIONS.get(("POST", path))) or ROLES[-1]
    if not permitted(now.role, minimum):
        return Response(403, NOT_ALLOWED, audit={"code": "not_allowed"})
    return None


def _run_under_lock(request, route, access, token):
    return route.handler(replace(request, device=Device(access, token)))


def _request_touch(request, route, path, raw, *, actor, token, peer):
    access = request.settings.access
    with access.locked():
        now = access.principal(token)
        refusal = _recheck(now, actor, path)
        if refusal:
            return refusal
        if now.mode == "link":
            return _run_under_lock(request, route, access, token)
        checked_request = replace(request, device=Device(access, token))
        if route.touch is not None:
            needed = route.touch(checked_request)
            if isinstance(needed, Response):
                return needed
            if not needed:
                return route.handler(checked_request)
        session_passkey = access.session_passkey(token)
        if session_passkey is None:
            return Response(403, {"error": PASSKEY_NEEDED}, audit={"code": PASSKEY_NEEDED})
        sign_in = getattr(getattr(request.settings, "site", None), "sign_in", None)
        if sign_in is None:
            return Response(409, {"error": "name_needed"}, audit={"code": "name"})
        allowed = access.account_passkeys(now.account_id)
        if not allowed:
            return Response(401, UNAUTHORIZED)
        act = (path, request.query, hashlib.sha256(raw).digest())
        try:
            challenge = challenges_of(access).for_act(
                peer, session=digest(token), passkey=session_passkey,
                account=now.account_id, revision=now.revision, act=act,
            )
        except Full:
            return Response(429, BUSY, audit={"code": "challenges"})
        return Response(401, {"error": TOUCH_NEEDED, "publicKey": _asks(challenge, sign_in, allowed)},
                        audit={"code": TOUCH_NEEDED})


def authorize(request, route, path, raw, *, actor, token, proofs, peer, enroll_limit):
    """Enforce a passkey touch for a `touch` route in passkey mode.

    In link mode no touch is asked. On a first request without `Parlor-Touch`, returns `401 touch_needed` (unless an
    exemption function on `route` decides no touch is needed, in which case the handler runs under the access lock).
    With `Parlor-Touch`, takes the challenge out, judges the assertion with no lock held, then rechecks the actor,
    exemption and act under the access lock before rotating the session and running the handler.
    """
    if not proofs:
        return _request_touch(request, route, path, raw, actor=actor, token=token, peer=peer)

    access = request.settings.access
    with access.locked():
        now = access.principal(token)
        refusal = _recheck(now, actor, path)
        if refusal:
            return refusal
        if now.mode == "link":
            return _run_under_lock(request, route, access, token)
        if access.session_passkey(token) is None:
            return Response(403, {"error": PASSKEY_NEEDED}, audit={"code": PASSKEY_NEEDED})

    wait = enroll_limit.reserve(peer)
    if wait:
        return Response(429, {"error": "Too many sign-in attempts", "retry_after": wait},
                        audit={"code": "throttled"}, retry_after=wait)

    if len(proofs) != 1 or len(proofs[0]) > MAX_HEADER:
        return _refused("form")
    try:
        credential = json.loads(_bytes(proofs[0]).decode("utf-8"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        return _refused("form")
    if not isinstance(credential, dict):
        return _refused("form")

    sign_in = getattr(getattr(request.settings, "site", None), "sign_in", None)
    if sign_in is None:
        return _refused("name")

    act = (path, request.query, hashlib.sha256(raw).digest())
    with verification_slot() as free:
        if not free:
            enroll_limit.give_back(peer)
            return Response(429, BUSY, audit={"code": "capacity"})
        challenge = challenges_of(access).take(_challenge(credential), "authorize")
        if challenge is None or (challenge.account, challenge.session, challenge.revision, challenge.act) != (
                actor.account_id, digest(token), actor.revision, act):
            return _refused("challenge")
        ident = credential.get("id")
        stored = access.passkey(ident) if isinstance(ident, str) else None
        if stored is None or stored["account"] != actor.account_id:
            return _refused("passkey")
        try:
            result = passkey.assertion(
                credential, challenge=challenge.value, origin=sign_in.origin, rp_id=sign_in.name,
                passkey=stored, purpose="authorize", verify=_verifier(sign_in.openssl),
                account=actor.account_id,
            )
        except passkey.Refused as refused:
            return _refused(refused.reason, ident=stored["id"])

    with access.locked():
        now = access.principal(token)
        refusal = _recheck(now, actor, path)
        if refusal:
            enroll_limit.give_back(peer)
            return refusal
        checked_request = replace(request, device=Device(access, token))
        if now.mode == "link":
            enroll_limit.give_back(peer)
            return route.handler(checked_request)
        if route.touch is not None:
            needed = route.touch(checked_request)
            if isinstance(needed, Response):
                enroll_limit.give_back(peer)
                return needed
            if not needed:
                enroll_limit.give_back(peer)
                return route.handler(checked_request)
        rotated = access.store_touch(token, stored, result)
        if rotated is None:
            return _refused("commit", ident=stored["id"])
        new_token, max_age = rotated
        enroll_limit.give_back(peer)
        try:
            response = route.handler(replace(request, device=Device(access, new_token, touched=stored["id"])))
        except FAILURES as exc:
            # The old cookie is dead already: an act that fails must still hand over the new one.
            response = failure(exc)
        except Exception:
            # Any other failure too. Its text can hold a private path, so the answer does not repeat it.
            response = Response(500, {"error": "Unexpected failure; the result is unconfirmed"})
        if isinstance(response, Response) and response.token is None:
            return replace(response, token=new_token, max_age=max_age)
        return response
