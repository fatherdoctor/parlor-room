"""The routes of the pictures of a one-to-one chat: `POST` and `GET /api/picture`.

An upload waits in the list of `pictures.py` until a submission takes it. A fetch is checked again each time: the
sign-in by `server.py`, before and after the read, and here whose picture it is and the session, which is looked up once
more just before the bytes go. That one was served before counts for nothing.
"""

from . import pictures
from .room.api import refusal_response, refusing
from .room.api_images import HEADERS
from .room.images import EXTENSIONS
from .room.pipeline import Refusal
from .routes import Blob, Response, Route
from .sessions_api import named_session


@refusing
def upload(request):
    """Keep one picture. A repeat with the same `client_id` and bytes gets the first record again."""
    session = named_session(request)
    if session is None:
        raise Refusal(404, "unknown_session")
    # The device can be revoked while the request waits, and nothing is stored then.
    with request.settings.access.locked():
        if not request.device.allowed():
            return Response(401, {"error": "Open a one-time Parlor Room link"})
        # The owner of a waiting upload is the public ID of the device: a touch turns the cookie, and the digest of the
        # cookie would leave the upload with no owner. A request with no principal has none, and keeps that digest.
        record = pictures.of(request.settings.access).save(
            session.id, request.device.device_id or request.device.id,
            request.query.get("client_id", [""])[0], request.raw, request.content_type)
    return Response(200, record, audit={"correlation_id": record["id"]})


@refusing
def fetch(request):
    """The bytes of one picture, with the type of its row and never one that the request names."""
    session = named_session(request)
    if session is None:
        raise pictures.no_picture()
    record, data = pictures.of(request.settings.access).open(session.id, request.query.get("id", [""])[0],
                                                             request.device.device_id or request.device.id)
    name = f"picture.{EXTENSIONS[record['type']]}"

    def gone():
        # The read takes time. A session that was removed meanwhile, or has a new one under its name, gives nothing.
        return None if named_session(request) is session else refusal_response(pictures.no_picture())
    return Blob(200, data, record["type"], (*HEADERS, ("Content-Disposition", f'inline; filename="{name}"')), gone)


ROUTES = {
    ("POST", "/api/picture"): Route(handler=upload, action="picture", body="bytes", max_bytes=pictures.PAGE_BYTES,
                                    types=tuple(EXTENSIONS)),
    ("GET", "/api/picture"): Route(handler=fetch),
}
