"""The route of a file that a person sends in a one-to-one chat: `POST /api/file`.

An upload waits in the list of `files.py` until a submission takes it. There is no `GET`: no route gives the bytes of a
file back to a page.

The body is one line with the name, percent-encoded, and then the bytes of the file. The name is not in the address: a
proxy in front of the server can log that.
"""

from urllib.parse import unquote

from . import files
from .onboard.powers import under_tap
from .room.api import refusing
from .room.pipeline import Refusal
from .routes import Response, Route
from .sessions_api import named_session


FIELDS = {"session", "client_id"}
# Of the line with the name and its end. Each byte of a name takes at most three characters.
MAX_LINE = 3 * files.MAX_NAME_BYTES + 1


def parts(raw):
    """The name and the bytes of one body."""
    end = raw.find(b"\n", 0, MAX_LINE)
    try:
        if end < 0:
            raise ValueError
        return unquote(raw[:end].decode("ascii"), errors="strict"), raw[end + 1:]
    except ValueError:
        # Also for a name that is no UTF-8. The error itself would carry it.
        raise Refusal(422, "file_name") from None


@refusing
def upload(request):
    """Keep one file. A repeat with the same `client_id`, name and bytes gets the first record again."""
    if set(request.query) != FIELDS or any(len(values) != 1 for values in request.query.values()):
        raise Refusal(422, "invalid_message")
    session = named_session(request)
    if session is None:
        raise Refusal(404, "unknown_session")
    name, data = parts(request.raw)
    # Before the lock: every sign-in waits on that, and a big file takes a while to check.
    found = files.checked(name, data)
    # The device can be revoked while the request waits, and nothing is stored then.
    with request.settings.access.locked():
        if not request.device.allowed():
            return Response(401, {"error": "Open a one-time Parlor Room link"})
        # A file that can never be sent is not kept.
        tap = under_tap(request.settings, session.id)
        if not session.send_enabled or (tap is not None and not tap.write):
            raise Refusal(409, "write_off")
        # The owner of a waiting upload is the public ID of the device: a touch turns the cookie, and the digest of the
        # cookie would leave the upload with no owner. Fall back to that digest only when `device_id` is None.
        device_id = getattr(request.device, "device_id", None)
        owner = request.device.id if device_id is None else device_id
        record = files.of(request.settings.access).save(
            session.id, owner, request.query["client_id"][0], name, data, found)
    answer = {key: record[key] for key in ("id", "name", "kind", "size", "lines", "cut")}
    # The ID only: a name or a preview is content.
    return Response(200, answer, audit={"correlation_id": record["id"]})


ROUTES = {
    ("POST", "/api/file"): Route(handler=upload, action="file", body="bytes", max_bytes=files.MAX_BYTES,
                                 max_line=MAX_LINE, types=("application/octet-stream",)),
}
