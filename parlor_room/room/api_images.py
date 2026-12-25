"""The operator's image routes of the room: `POST` and `GET /api/room/image`.

The upload is the first of two steps (design, section 3.4): it stores one image and answers with its record, and
`/api/room/send` then names the `image_id`. `server.py` has checked the length and the declared type before the
read; `images.py` owns every rule about the bytes, the files and the rows.
"""

import os
from contextlib import ExitStack
from dataclasses import replace

from ..routes import Blob, Response, Route
from ..site_config import OPERATOR_ID
from . import images, pipeline
from .api import HEX_ID, queried_room, refusal_response, refusing
from .pipeline import Refusal


# One upload, in bytes.
MAX_BYTES = 10 * 1024 * 1024
# Uploads: 10 per 600 seconds per account. `server.py` holds the number of uploads at once.
UPLOAD_LIMIT, UPLOAD_WINDOW = 10, 600

# `server.py` adds no protection to a Blob. With these an image can never run as a page or a script.
HEADERS = (("X-Content-Type-Options", "nosniff"),
           ("Content-Security-Policy", "default-src 'none'; sandbox"),
           ("Cross-Origin-Resource-Policy", "same-origin"),
           ("Cache-Control", "no-store"))


class AccountImages:
    """Check ownership in the post transaction, after the duplicate check."""

    def __init__(self, images):
        self.images = images

    def attach(self, tx, image_id, stored, sender):
        # Two accounts can have a post charge for the same client_msg_id. The charge alone cannot prove ownership.
        if tx.execute("SELECT 1 FROM images WHERE image_id = ? AND uploader <> ?",
                      (image_id, sender.member_id)).fetchone():
            raise Refusal(422, "invalid_image")
        return self.images.attach(tx, image_id, stored, sender)


def save(gates, room_id, uploader, client_msg_id, image, data):
    """Charge and store one checked upload in one transaction, so a refused upload costs nothing."""
    bucket = f"human_image:{uploader}"
    with gates.store.transaction(room_id) as tx:
        if gates.rate.charge(tx, bucket, client_msg_id, UPLOAD_LIMIT, UPLOAD_WINDOW) is not True:
            raise Refusal(429, "rate_limited", gates.rate.retry_after(tx, bucket, UPLOAD_LIMIT, UPLOAD_WINDOW))
        return gates.images.save(tx, uploader, client_msg_id, image, data)


@refusing
def upload(request):
    """Store one image. A repeat with the same `client_msg_id` and bytes gets the first record again."""
    room = queried_room(request)
    # Only now: the name of an unknown room is free text, and the audit record holds none.
    audit = {"room_id": room.id, "member_id": OPERATOR_ID}
    try:
        client_msg_id = request.query.get("client_msg_id", [""])[0]
        if not HEX_ID.fullmatch(client_msg_id):
            raise Refusal(422, "invalid_message")
        # Before the lock and the transaction, so a large image holds no post.
        image, data = images.Upload.checked(request.raw, request.content_type)
        # As for a send: the device can be revoked while the request waits, and nothing is stored then.
        with request.settings.access.locked():
            if not request.device.allowed():
                return Response(401, {"error": "Open a one-time Parlor Room link"}, audit=audit)
            record = save(pipeline.real_gates(), room.id, request.device.account_id, client_msg_id, image, data)
    except Refusal as refusal:
        response = refusal_response(refusal)
        return replace(response, audit={**audit, **response.audit})
    return Response(200, record, audit={**audit, "correlation_id": record["image_id"]})


def open_file(path):
    return os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb")


@refusing
def fetch(request):
    """The stored bytes of one image, with the type of its row."""
    room = queried_room(request)
    image_id = request.query.get("id", [""])[0]
    try:
        with ExitStack() as opened:
            # A file is deleted only in a transaction, so it is opened in one. The read follows outside: it holds no
            # post, and an open file can be read to its end after a delete.
            with pipeline.real_gates().store.transaction(room.id) as tx:
                record, path = images.Row.open_id(tx, image_id)
                source = opened.enter_context(open_file(path))
            data = source.read()
    except FileNotFoundError as error:
        raise Refusal(410, "image_gone") from error
    except OSError as error:
        raise Refusal(503, "policy_unavailable") from error
    name = f"image.{images.EXTENSIONS[record['type']]}"
    return Blob(200, data, record["type"], (*HEADERS, ("Content-Disposition", f'inline; filename="{name}"')))


ROUTES = {
    ("POST", "/api/room/image"): Route(handler=upload, action="room_image", body="bytes", max_bytes=MAX_BYTES,
                                       types=tuple(images.EXTENSIONS)),
    ("GET", "/api/room/image"): Route(handler=fetch),
}
