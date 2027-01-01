"""Browser-only views of current remote bindings.

A view reads the host row under the store lock and answers from the artifacts the hub prepared once, when
the snapshot was accepted: the row, the summary and the bytes. A read cleans no text and prepares nothing.
"""

import json

from ..audit import audit
from .hosts import HostsError
from ..sessions import new_replies


# The two forms of a snapshot that was never accepted: the same empty row with the one status word, made once
# here so a read answers with bytes it already has instead of preparing a snapshot of its own. The row holds
# the same keys as an accepted one.
def _empty(status):
    return json.dumps({"status": status, "phase": None, "send": False, "pending": [],
                       "events": [], "last_activity": None, "last_reply": None},
                      ensure_ascii=True, separators=(",", ":")).encode()


WAITING = _empty("Waiting for remote session")
DISCONNECTED = _empty("Remote host disconnected")


class View:
    def __init__(self, service, binding):
        self.service = service
        self.binding = binding
        self.id = binding.id

    def _read(self):
        """The host row, the contact state and the prepared artifacts of one read. The store lock covers only
        the checks and the two small hub reads; the snapshot text was prepared once, when the snapshot was
        accepted, and a read never prepares it again."""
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
                prepared = hub.prepared(binding) if contact.state == "connected" else None
                host = {"id": binding.host, "label": grant.label, "state": contact.state,
                        "last_contact": contact.last_contact,
                        "release": contact.release, "clock_differs": contact.clock_differs}
        except (HostsError, OSError) as error:
            raise ValueError("Remote binding unavailable") from error
        return host, prepared, contact.state

    def description(self):
        host, _, _ = self._read()
        return {"id": self.id, "label": self.binding.label, "provider": self.binding.provider,
                "send": False, "approvals": False, "multiline": False, "host": host}

    def snapshot(self):
        _, prepared, state = self._read()
        if prepared is not None:
            return prepared["bytes"]
        return WAITING if state == "connected" else DISCONNECTED

    def summary(self, seen=None):
        _, prepared, state = self._read()
        if prepared is None:
            # The chat answers no snapshot: none was accepted yet, the held one went (a new epoch, a drop, its
            # owner gone), or the host is not connected. The row says nothing about its last reply, so the field
            # is left out, not null: the page reads a null as a chat the host confirmed empty and would set an
            # empty mark of it, counting the history of the first snapshot as unread. An absent field sets none.
            row = {"status": "Waiting for remote session" if state == "connected"
                   else "Remote host disconnected",
                   "working": False, "pending": 0, "lastActivity": None}
            events = []
        else:
            row = dict(prepared["summary"])  # the held row is never changed by a read
            if row.get("lastReply") is not None:
                row["lastReply"] = dict(row["lastReply"])  # the row a caller gets shares no object with the hub
            events = prepared["result"]["events"]  # read-only here: `new_replies` reads it and returns none
        if seen is not None:
            row["newReplies"] = new_replies(events, *seen)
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
