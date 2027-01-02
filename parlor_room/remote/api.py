"""Owner-only browser management of read-only remote grants."""

import secrets
from functools import wraps

from ..routes import Response, Route
from . import config, protocol
from .hosts import Conflict, HostsError


def error(code, word):
    return Response(code, {"error": word}, audit={"code": word})


def read(handler):
    @wraps(handler)
    def manage(request):
        if request.device.role != "owner":
            return error(403, "not_allowed")
        service = request.settings.remote_service
        try:
            with service.hosts.transaction():
                return handler(request, service)
        except (HostsError, OSError):
            return error(503, "remote_unavailable")
    return manage


def write(handler):
    @wraps(handler)
    def manage(request):
        if request.device.role != "owner":
            return error(403, "not_allowed")
        service = request.settings.remote_service
        # No grant change can outlast a revocation or demotion of the owner that made it.
        try:
            with request.settings.access.locked(), service.hosts.transaction():
                if not request.device.still_owner():
                    return error(403, "not_allowed")
                return handler(request, service)
        except Conflict:
            return error(409, "host_conflict")
        except (HostsError, OSError):
            return error(503, "remote_unavailable")
        except ValueError:
            return error(400, "invalid_request")
    return manage


def identity(host):
    if not isinstance(host, str) or not protocol.HOST_ID.fullmatch(host):
        raise ValueError("Invalid host ID")
    return host


def lookup(service, body):
    host = identity(body.get("id"))
    revision = body.get("revision")
    if type(revision) is not int or not 1 <= revision <= protocol.MAX_N:
        raise ValueError("Invalid host revision")
    row = service.hosts.owner_hosts().get(host)
    if row is None:
        return error(404, "unknown_host")
    return row if row["revision"] == revision else error(409, "stale_revision")


def fields(body, allowed):
    if not isinstance(body, dict) or body.keys() - allowed:
        raise ValueError("Unsupported host fields")
    return body


def chat_state(service, binding, contact):
    ready = contact.state == "connected" and service.hub.has_snapshot(binding)
    return {"id": binding.id, "label": binding.label, "provider": binding.provider,
            "state": "connected" if ready else "unavailable"}


@read
def list_hosts(request, service):
    shown = []
    for row in service.hosts.owner_hosts().values():
        contact = service.hub.owner_contact(row["id"], row["revision"])
        chats = [chat_state(service, binding, contact) for binding in row["chats"]]
        grant = {"providers": row["providers"], "max_chats": row["max_chats"],
                 "send": False, "member": False, "approvals": False}
        shown.append({"id": row["id"], "label": row["label"], "revision": row["revision"], "grant": grant,
                      "trust": "not_connected" if contact.state == "stale" else contact.state,
                      "last_contact": contact.last_contact, "release": contact.release,
                      "clock_differs": contact.clock_differs, "chats": chats})
    shown.extend({"id": host, "trust": "removed", "chats": []}
                 for host in service.hosts.describe()["removed_hosts"])
    return Response(200, {"hosts": shown})


GRANT_FIELDS = {"label", "providers", "max_chats"}


@write
def add_host(request, service):
    body = fields(request.body, GRANT_FIELDS)
    host = "h" + secrets.token_hex(6)
    grant = config._grant({**body, "id": host})
    revision = service.hosts.save_grant(grant)
    command = f"parlor-room host code CONFIG --host {host} --provider {grant.providers[0]}"
    return Response(201, {"id": host, "revision": revision, "command": command}, audit={"host_id": host})


@write
def update_host(request, service):
    body = fields(request.body, GRANT_FIELDS | {"id", "revision"})
    row = lookup(service, body)
    if isinstance(row, Response):
        return row
    host = row["id"]
    data = {key: body.get(key, row[key]) for key in GRANT_FIELDS}
    revision = service.hosts.save_grant(config._grant({"id": host, **data}), row["revision"])
    service.hub.drop(host)
    return Response(200, {"id": host, "revision": revision}, audit={"host_id": host})


@read
def preview(request, service):
    ids = request.query.get("id", [])
    if set(request.query) != {"id"} or len(ids) != 1 or not protocol.HOST_ID.fullmatch(ids[0]):
        return error(400, "invalid_request")
    row = service.hosts.owner_hosts().get(ids[0])
    if row is None:
        return error(404, "unknown_host")
    chats = [{"id": binding.id, "label": binding.label} for binding in row["chats"]]
    return Response(200, {"id": row["id"], "revision": row["revision"], "label": row["label"], "chats": chats,
                          "counts": {"chats": len(chats), "room_members": 0, "open_triggers": 0, "open_commands": 0}})


@write
def remove_host(request, service):
    row = lookup(service, fields(request.body, {"id", "revision"}))
    if isinstance(row, Response):
        return row
    host = row["id"]
    service.hosts.remove_host(host, row["revision"])
    service.hub.drop(host)
    return Response(200, {"ok": True}, audit={"host_id": host})


@write
def remove_chat(request, service):
    body = fields(request.body, {"id", "revision", "chat"})
    chat = body.get("chat")
    if not isinstance(chat, str) or not protocol.LINK_ID.fullmatch(chat):
        raise ValueError("Invalid chat ID")
    row = lookup(service, body)
    if isinstance(row, Response):
        return row
    binding = next((binding for binding in row["chats"] if binding.id == chat), None)
    if binding is None:
        return error(404, "unknown_chat")
    service.hosts.remove_chat(chat, binding.host, binding.revision)
    service.hub.drop_chat(binding)
    return Response(200, {"ok": True}, audit={"host_id": binding.host, "session_id": chat})


ROUTES = {
    ("GET", "/api/hosts"): Route(list_hosts),
    ("POST", "/api/hosts"): Route(add_host, "remote_host_add"),
    ("POST", "/api/hosts/update"): Route(update_host, "remote_host_update"),
    ("GET", "/api/hosts/preview"): Route(preview),
    ("POST", "/api/hosts/remove"): Route(remove_host, "remote_host_remove"),
    ("POST", "/api/hosts/chat/remove"): Route(remove_chat, "remote_chat_remove"),
}
