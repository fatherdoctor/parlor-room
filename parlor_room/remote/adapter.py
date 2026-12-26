"""Browser-only views of current remote bindings."""

import json

from ..audit import audit
from . import protocol
from .hosts import HostsError
from ..sessions import new_replies, replies, seconds


class View:
    def __init__(self, service, binding):
        self.service = service
        self.binding = binding
        self.id = binding.id

    def _read(self):
        hosts, hub, binding = self.service.hosts, self.service.hub, self.binding
        try:
            with hosts.transaction():
                if (hosts.binding(binding.id) != binding or
                        sum(item.id == binding.id for item in hosts.bindings()) != 1):
                    raise ValueError("Remote binding unavailable")
                grant = hosts.grant(binding.host)
                if grant is None or binding.provider not in grant.providers:
                    raise ValueError("Remote binding unavailable")
                contact = hub.contact(binding.host, binding.revision)
                snapshot = hub.newest(binding) if contact.state == "connected" else None
                host = {"id": binding.host, "label": grant.label, "state": contact.state,
                        "last_contact": contact.last_contact,
                        "release": contact.release, "clock_differs": contact.clock_differs}
                if snapshot is None:
                    snapshot = {"events": [], "status": "Waiting for remote session" if contact.state == "connected"
                                else "Remote host disconnected"}
                result = protocol.project_snapshot(snapshot)
                result["events"] = [event for event in result["events"] if event["kind"] != "picture"]
                activity = max((seconds(event.get("timestamp")) for event in result["events"]), default=0)
                result["last_activity"] = activity or None
                messages = replies(result["events"])
                result["last_reply"] = ({"id": messages[-1]["id"],
                                         "at": seconds(messages[-1].get("timestamp"))} if messages else None)
                return host, result
        except (HostsError, OSError) as error:
            raise ValueError("Remote binding unavailable") from error

    def description(self):
        host, _ = self._read()
        return {"id": self.id, "label": self.binding.label, "provider": self.binding.provider,
                "send": False, "approvals": False, "multiline": False, "host": host}

    def snapshot(self):
        _, result = self._read()
        return json.dumps(result, ensure_ascii=True, separators=(",", ":")).encode()

    def summary(self, seen=None):
        _, result = self._read()
        row = {"status": result["status"], "working": result["phase"] == "busy", "pending": 0,
               "lastActivity": result["last_activity"], "lastReply": result["last_reply"]}
        if seen is not None:
            row["newReplies"] = new_replies(result["events"], *seen)
        return row


def views(service, blocked):
    """Keep identity only while an exact, unambiguous binding remains current."""
    try:
        with service.hosts.transaction():
            bindings = service.hosts.bindings()
            counts = {}
            for binding in bindings:
                counts[binding.id] = counts.get(binding.id, 0) + 1
            collisions = {binding for binding in bindings if binding.id in blocked}
            previous = getattr(service, "_browser_collisions", set())
            service._browser_collisions = collisions
            current = [binding for binding in bindings if binding.id not in blocked and counts[binding.id] == 1
                       and service.hosts.binding(binding.id) == binding]
            old = getattr(service, "_browser_views", {})
            cache = {binding: old.get(binding) or View(service, binding) for binding in current}
            service._browser_views = cache
        for binding in collisions - previous:
            audit("remote_chat", "id_in_use", host_id=binding.host, session_id=binding.id)
        return {binding.id: cache[binding] for binding in current}
    except (HostsError, OSError, ValueError):
        service._browser_views = {}
        return {}
