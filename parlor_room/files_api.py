"""The route of a file that a person sends in a one-to-one chat: `POST /api/file`.

An upload waits in the list of `files.py` until a submission takes it. There is no `GET`: no route gives the bytes of a
file back to a page.
"""

from . import files
from .onboard.powers import under_tap
from .room.api import refusing
from .room.pipeline import Refusal
from .routes import Response, Route
from .sessions_api import named_session


FIELDS = {"session", "client_id", "name"}


@refusing
def upload(request):
    """Keep one file. A repeat with the same `client_id`, name and bytes gets the first record again."""
    if set(request.query) != FIELDS or any(len(values) != 1 for values in request.query.values()):
        raise Refusal(422, "invalid_message")
    session = named_session(request)
    if session is None:
        raise Refusal(404, "unknown_session")
    name = request.query["name"][0]
    # Before the lock: every sign-in waits on that, and a big file takes a while to check.
    found = files.checked(name, request.raw)
    # The device can be revoked while the request waits, and nothing is stored then.
    with request.settings.access.locked():
        if not request.device.allowed():
            return Response(401, {"error": "Open a one-time Parlor Room link"})
        # A file that can never be sent is not kept.
        tap = under_tap(request.settings, session.id)
        if not session.send_enabled or (tap is not None and not tap.write):
            raise Refusal(409, "write_off")
        record = files.of(request.settings.access).save(
            session.id, request.device.id, request.query["client_id"][0], name, request.raw, found)
    answer = {key: record[key] for key in ("id", "name", "kind", "size", "lines", "cut")}
    # The ID only: a name or a preview is content.
    return Response(200, answer, audit={"correlation_id": record["id"]})


ROUTES = {
    ("POST", "/api/file"): Route(handler=upload, action="file", body="bytes", max_bytes=files.MAX_BYTES,
                                 types=("application/octet-stream",)),
}
