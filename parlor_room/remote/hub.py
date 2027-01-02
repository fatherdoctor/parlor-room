"""The snapshot-only hub of the enrolled remote family: one epoch and one contact per host revision, and one
bounded latest projected snapshot per exact binding. Nothing here is persistent, queued or polled: a binding
holds only its newest accepted projection; a browser read asks for the artifacts prepared once with
`prepared`, and `newest` still gives the projection itself.

`hello` moves one host revision to one epoch. A new epoch clears the earlier views of that revision; the same
epoch is a periodic heartbeat and never becomes a contested connector. More than six distinct epoch starts of
one host inside the hello window make the host contested: every hello is then refused fail-closed, and only
`drop` clears the contest. `put_state` accepts a snapshot only for the current epoch, only while `n`
increases, and at most one update per second per binding; a stale repeat answers with the held `n` and never
replaces the snapshot, and never counts as fresh state either.

Freshness of contact is measured on a monotonic clock: a contact is fresh for `PRESENCE_SECONDS`, and the wall
time of a hello is only displayed. A wall clock that differs from the local one by over two minutes is shown
as `clock_differs`, a signed number of seconds, and nothing else is trusted from it. Every record is bounded,
snapshots are copied in and out so no alias escapes, and one lock guards the whole hub.

A snapshot whose binding is no longer current is dropped before the count of held chats is read: `drop_stale`
takes the exact bindings the store holds now and clears every held snapshot that is not among them, so a host
removed at the command line never holds a chat count. While the site serves, `watching` also clears what is held of
a host that was removed at the command line, when no connector and no browser asks for anything.

A snapshot's text is cleaned once, when it is accepted: `prepare` makes the browser artifacts of one snapshot
- the projected row, the summary row and the serialized bytes - and the accepted record keeps them beside the
row. A read asks for them with `prepared` and never prepares again, and no lock is held for that work.
"""

import contextlib
import json
import math
import threading
import time

from ..sessions import replies, seconds
from . import protocol
from .hosts import HostsError
from .interfaces import Contact


CONNECTED = "connected"
STALE = "stale"
NEVER = "never_connected"
CLOCK_DRIFT_SECONDS = 120  # a wall clock further off than this is shown as a difference, never trusted
WATCH_SECONDS = 1  # between two looks of `watching` at the state file


class Hub:
    """The live snapshot and contact of the enrolled hosts, in memory only."""

    def __init__(self, *, mono=time.monotonic, wall=time.time):
        self._mono = mono
        self._wall = wall
        self._lock = threading.Lock()
        self._views = {}      # (host, revision) -> {"epoch": str, "contact": _StoredContact}
        self._snapshots = {}  # Binding -> {"n": int, "snapshot": dict, "owner_alive": bool, "at": float,
                              #             plus the prepared artifacts: "result", "summary", "bytes"}
        self._starts = {}     # host -> the monotonic moments of its distinct epoch starts in the window
        self._incompatible = {}  # host -> (revision, release)
        self._contested = set()  # hosts whose distinct starts crossed the bound: fail closed until `drop`

    def hello(self, auth, epoch, now, release):
        """One hello of one host revision: the epoch it speaks, its bounded wall `now` and its release. A new
        epoch clears the earlier views of that revision; the same epoch is a heartbeat. Returns the contact as
        it stands after the hello. A contested host or a bad shape is a `Refused`."""
        _shape(epoch, now, release)
        with self._lock:
            host = auth.host
            if host in self._contested:
                # Contested: one host cannot have more than the window holds of distinct starts. Fail closed:
                # every hello is refused, and the window aging out never lets a contested host back in -
                # only `drop` clears the contest.
                raise protocol.Refused("remote_auth_refused")
            self._incompatible.pop(host, None)
            key = (host, auth.revision)
            view = self._views.get(key)
            if view is not None and view["epoch"] == epoch:
                # A heartbeat of the same epoch: it refreshes the contact and never counts as a new start, so
                # a periodic connector is never contested by its own heartbeats.
                view["contact"] = _contact(self._mono(), now, self._wall, release)
                return self._contact_of(view)
            self._clear_views(host, auth.revision)
            moment = self._mono()
            self._views[key] = {"epoch": epoch, "contact": _contact(moment, now, self._wall, release)}
            starts = [start for start in self._starts.get(host, ())
                      if start + protocol.HELLO_WINDOW_SECONDS > moment]
            starts.append(moment)
            self._starts[host] = starts
            if len(starts) > protocol.HELLOS_PER_HOST:
                # The start that crosses the window is itself the contest: fail closed at once, and only
                # `drop` clears it.
                self._contested.add(host)
                self._clear_views(host)
                raise protocol.Refused("remote_auth_refused")
            return self._contact_of(self._views[key])

    def put_state(self, binding, epoch, n, snapshot, owner_alive, prepared=None):
        """One projected snapshot of one exact binding: accepted only for the current epoch of its host
        revision and only while `n` increases, and at most one update per second per binding. Returns the `n`
        the hub holds for the binding: the new one when it was accepted, the held one for a stale repeat. A
        wrong epoch is `stale_epoch`, a second update inside the second is `rate_limited`, and a hub over its
        bounded chat count is `chat_limit`.

        The browser artifacts are made once, when the snapshot is accepted, and never again for it: `prepared`
        is the record the listener made outside its store lock, and one made here is made outside the hub
        lock. A stale repeat answers with the held `n` and drops the work it did not keep."""
        if type(n) is not int or not 0 <= n <= protocol.MAX_N:
            raise protocol.Refused("invalid_request")
        if not isinstance(snapshot, dict) or type(owner_alive) is not bool:
            raise protocol.Refused("invalid_request")
        if prepared is None:
            prepared = prepare(snapshot)  # once per attempt, outside the hub lock
        with self._lock:
            view = self._views.get((binding.host, binding.revision))
            if view is None or view["epoch"] != epoch:
                raise protocol.Refused("stale_epoch")
            held = self._snapshots.get(binding)
            if held is not None and n <= held["n"]:
                return held["n"]  # a stale repeat: the held `n` is the answer, and the snapshot stays
            moment = self._mono()
            if held is not None and moment - held["at"] < protocol.SNAPSHOT_SECONDS:
                raise protocol.Refused("rate_limited", _wait(moment - held["at"], protocol.SNAPSHOT_SECONDS))
            if held is None and len(self._snapshots) >= protocol.MAX_SITE_CHATS:
                raise protocol.Refused("chat_limit")
            self._snapshots[binding] = {"n": n, "owner_alive": owner_alive, "at": moment, **prepared}
            return n

    def newest(self, binding):
        """The latest accepted projection of one exact binding, as a fresh copy, or None: after a new epoch,
        after a drop, or when nothing was accepted yet."""
        with self._lock:
            held = self._snapshots.get(binding)
            return None if held is None or not held["owner_alive"] else _copy(held["snapshot"])

    def prepared(self, binding):
        """The browser artifacts of one exact binding exactly as `prepare` made them when its snapshot was
        accepted, or None: after a new epoch, after a drop, or when nothing was accepted yet. The record is
        the hub's own and read-only for the caller: a read answers from it and never prepares it again."""
        with self._lock:
            held = self._snapshots.get(binding)
            return None if held is None or not held["owner_alive"] else held

    def has_snapshot(self, binding):
        with self._lock:
            held = self._snapshots.get(binding)
            return held is not None and held["owner_alive"]

    def contact(self, host, revision):
        """The contact of one host revision: `connected` while the monotonic last hello is inside the presence
        window, `stale` after it, `never_connected` before any hello. The wall time and the clock difference
        are displayed only."""
        with self._lock:
            view = self._views.get((host, revision))
            return Contact(NEVER) if view is None else self._contact_of(view)

    def incompatible(self, auth, release):
        """Withhold an authenticated host's views when its protocol cannot be read."""
        with self._lock:
            self._clear_views(auth.host, auth.revision)
            self._incompatible[auth.host] = (auth.revision, release)

    def owner_contact(self, host, revision):
        with self._lock:
            if host in self._contested:
                return Contact("contested")
            incompatible = self._incompatible.get(host)
            if incompatible is not None and incompatible[0] == revision:
                return Contact("needs_update", release=incompatible[1])
            view = self._views.get((host, revision))
            return Contact(NEVER) if view is None else self._contact_of(view)

    def drop(self, host):
        """Drop every revision of one host: its epoch, its contact, its views, its hello starts and the
        contest. A removed host ends here, and a contested host is cleared only here."""
        with self._lock:
            self._forget(host)

    def drop_removed(self, hosts, bindings):
        """Drop everything of each host that is not one of `hosts`, the IDs with a current grant, and every
        snapshot that is not one of `bindings`. A contested host that still has its grant stays contested."""
        with self._lock:
            known = {key[0] for key in self._views} | {item.host for item in self._snapshots}
            for host in (known | self._starts.keys() | self._incompatible.keys() | self._contested) - set(hosts):
                self._forget(host)
        self.drop_stale(bindings)

    def drop_chat(self, binding):
        """Drop the snapshot and the rate record of one exact binding, and leave the host epoch and contact
        alone: this is what a removed chat does to its hub record."""
        with self._lock:
            self._snapshots.pop(binding, None)

    def drop_stale(self, current):
        """Drop every held snapshot whose binding is not one of `current`, the exact bindings the store
        holds now: a host removed at the command line or a revision that moved leaves its snapshots
        countable no more, and they go before the count of held chats is read. The epoch and the contact
        of a host stand; only the snapshot and its rate record leave."""
        with self._lock:
            for binding in [item for item in self._snapshots if item not in current]:
                del self._snapshots[binding]

    # The parts, all under the one lock.

    def _contact_of(self, view):
        contact = view["contact"]
        state = CONNECTED if self._mono() - contact.mono <= protocol.PRESENCE_SECONDS else STALE
        return Contact(state, contact.last, contact.release, contact.differs)

    def _forget(self, host):
        self._clear_views(host)
        self._starts.pop(host, None)
        self._contested.discard(host)
        self._incompatible.pop(host, None)

    def _clear_views(self, host, revision=None):
        """Clear the views of one host revision, or of every revision of the host when `revision` is None:
        the epoch records, the snapshots and their rate records."""
        for key in [key for key in self._views
                    if key[0] == host and (revision is None or key[1] == revision)]:
            del self._views[key]
        for binding in [item for item in self._snapshots
                        if item.host == host and (revision is None or item.revision == revision)]:
            del self._snapshots[binding]


@contextlib.contextmanager
def watching(service):
    """Clear what the hub holds of a host or a chat that another process removed, such as `host remove` in a
    terminal. That process cannot reach this memory, so a thread looks at the state file each second and reads
    the store only when the file is another one."""
    stop = threading.Event()

    def look():
        seen = None
        while True:
            try:
                stamp = service.hosts.stamp()
                if stamp != seen:
                    # One transaction, so that no hello or state of a new grant comes between the read and the drop.
                    with service.hosts.transaction():
                        service.hub.drop_removed(service.hosts.owner_hosts(), service.hosts.bindings())
                    seen = stamp
            except (HostsError, OSError):
                pass  # a store that cannot be read shows nothing to a browser; the next look tries again
            if stop.wait(WATCH_SECONDS):
                return

    thread = threading.Thread(target=look, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(2)


def prepare(snapshot, *, projected=False):
    """Copy the stored snapshot and build the browser row, summary and bytes before taking either lock.

    The listener supplies the projection already checked by the state validator. Direct hub calls project
    their own copy before preparing the browser artifacts.
    """
    stored = _copy(snapshot)
    result = dict(stored) if projected else protocol.project_snapshot(stored)
    result.pop("delivery", None)  # the remote row never carries a delivery of its own
    # The family's rule for a chat served to a remote host, the one `local_chats` applies too: a picture row
    # never crosses - not in the bytes, the activity, the last reply or the new-reply count.
    result["events"] = [event for event in result["events"] if event.get("kind") != "picture"]
    events = result["events"]
    activity = max(map(seconds, (event.get("timestamp") for event in events)), default=0)
    result["last_activity"] = activity or None
    messages = replies(events)
    result["last_reply"] = ({"id": messages[-1].get("id"), "at": seconds(messages[-1].get("timestamp"))}
                            if messages else None)
    summary = {"status": result["status"], "working": result["phase"] == "busy", "pending": 0,
               "lastActivity": result["last_activity"], "lastReply": result["last_reply"]}
    data = json.dumps(result, ensure_ascii=True, separators=(",", ":")).encode()
    return {"snapshot": stored, "result": result, "summary": summary, "bytes": data}


def _contact(moment, now, wall, release):
    """One stored contact: the displayed wall time, the monotonic moment of freshness, and the clock
    difference over the limit, as a signed number of seconds or None."""
    return _StoredContact(release, now, moment, _drift(now, wall))


class _StoredContact:
    __slots__ = ("release", "last", "mono", "differs")

    def __init__(self, release, last, mono, differs):
        self.release = release
        self.last = last
        self.mono = mono
        self.differs = differs


def _drift(now, wall):
    """The signed difference between the host wall clock and the local one, shown only over the limit. The
    monotonic moment keeps the freshness measure off the wall clock entirely."""
    difference = now - wall()
    return int(difference) if abs(difference) > CLOCK_DRIFT_SECONDS else None


def _copy(snapshot):
    """A deep copy through JSON: the projected snapshot is plain data, and no alias of it ever escapes."""
    return json.loads(json.dumps(snapshot))


def _wait(elapsed, limit):
    """The whole seconds to wait until the next update may land, at least one."""
    return max(1, math.ceil(limit - elapsed))


def _shape(epoch, now, release):
    """The shape a hello carries: the 32-hex-digit epoch, the bounded integer wall time, the bounded
    printable release. A bad shape is the generic refusal, and never a value of the hello."""
    if not isinstance(epoch, str) or not protocol.EPOCH32.fullmatch(epoch):
        raise protocol.Refused("invalid_request")
    if type(now) is not int or not 0 <= now <= protocol.MAX_UNIX:
        raise protocol.Refused("invalid_request")
    if not isinstance(release, str) or not 0 < len(release) <= protocol.MAX_RELEASE or not release.isprintable():
        raise protocol.Refused("invalid_request")
