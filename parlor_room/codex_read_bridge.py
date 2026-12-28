"""Share one registered Codex conversation through an owner socket.

The bridge also answers the room's wake (room design, section 4.4, "The Codex wake in the bridge"): one request
`{"type": "wake", "id": "<32 hex>", "cause": "operator" or "auto"}` that holds no text. The bridge itself supplies
the one fixed line and adds it to the thread's native queue. A wake has its own owner switch (`wake_enable_file`)
and its own adapter flag (`allow_wake`); neither turns on `allow_send` or Stop, and the send switch
does not turn on a wake. The owner's limits by cause are those of `room/wake_stamp.py`, in the same stamp file
form as the wake endpoint of a terminal session.

**A turn that runs** (room design "rooms from the page", section 6). The form is that of the terminal endpoint: a
plain wake of the operator that finds a running turn is answered `busy` with `"turn": true`, and nothing is written.
The room may then ask a second time, in the same attempt, with the key `"turn": true`; the bridge steers the running
turn with the fixed line (`turn/steer` with that turn's ID). A refusal of Codex falls back to one `thread/queue/add`
as before; no answer is `unconfirmed`, and no second line follows. The cause `auto`, and `operator` without a member
file that pins a local room, go to the queue as before, with or without the key.

A room from before sends no key and does not read the answer's key: it would see `busy` for as long as the turn
runs. So the bridge offers the turn once. A plain wake of the operator that comes within `OFFER_SECONDS` after an
offer that nobody took goes to the queue as before: such a room loses one look (5 seconds) and nothing else. A
bridge from before never gets the key, because it never offers.

**The reason of `health`** (docs/designs/relink-after-a-restart.md, section 8). `old_server`: the process of the note
`app_server.json` answers at the app-server socket. The note lies beside the member file, and `onboard/attend.py`
writes it. `not_open`: Codex answers, and the thread is not loaded in it. The bridge never loads one. Else None.
"""

import argparse
import json
import math
import os
import re
import stat
import time
import socket
import socketserver
import uuid
from bisect import bisect_right
from pathlib import Path

from . import files, pictures
from .audit import audit
from .codex_adapter import TOO_LARGE_ID, CodexAdapter, CodexRejected
from .local_socket import clear_socket, peer_identity, peer_uid, unix_server
from .masking import mask_text
from .messages import MAX_JSON, validate_message
from .onboard import member_files
from .snapshot import SHORTENED, Snapshot, session_context

try:
    # The only room file an adapter uses; it imports the standard library only.
    from .room import wake_stamp
except ImportError:
    # `wake_stamp` needs `fcntl`. The Windows read link imports this module for its read helpers and never
    # wakes; without the stamp every wake is refused with `unavailable`.
    wake_stamp = None


REQUEST = b"snapshot\n"
HEALTH_REQUEST = b"health\n"
MAX_SNAPSHOT = 8 * 1024 * 1024
SIZE_NOTICE = {"id": "history-size-limit", "kind": "notice", "role": "system",
               "text": "Older turns trimmed (size limit)"}
CUT_MARK = f"\n{SHORTENED}"

CLOCK = time.time

# The private note in the folder of an agent that names the old app-server which did not end.
SERVER_NOTE = "app_server.json"
# The reasons of a `health` answer, beside None.
OLD_SERVER = "old_server"
NOT_OPEN = "not_open"

# The only text a wake ever adds to the queue. It is the constant of `room/wake_paste.py` (design section 4.7),
# written again here because an adapter imports no room file but `wake_stamp`; a test holds the two equal.
WAKE_LINE = 'Run "parlor-room member read" now and answer in the room.'
WAKE_KEYS = {"type", "id", "cause"}
# The one key more that a wake request can hold, and only with the value true: the line may go into a running turn.
TURN_FIELD = "turn"
# For this long after an offer of the turn that nobody took, the next plain wake of the operator goes to the queue.
# A room from before looks again 5 to 30 seconds after `busy`.
OFFER_SECONDS = 60
WAKE_CAUSES = ("operator", "auto")
# Every word of a wake answer. `unconfirmed` alone means that the line may be in the queue.
WAKE_REASONS = ("off", "busy", "unavailable", "floor", "unconfirmed")
# The wait of a `floor` answer whose stamp named none: the shortest rule of the stamp file.
FLOOR_SECONDS = 10
# A line that is added to the queue of a loaded, idle thread starts one turn by itself; during a turn it runs in the
# next one. Seen on a scratch thread with app-server 0.179.0. In a thread that is not loaded it would only wait, so such
# a thread is `unavailable`. The wake never calls `thread/queue/start`: the server has taken the line by then.


def wire_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def stamped_since(event, cutoff):
    stamp = event.get("timestamp")
    return isinstance(stamp, (float, int)) and stamp >= cutoff


def stamped_before(event, cutoff):
    """True when the row has a usable time and it is before `cutoff`. A row with no usable time is not before it:
    Codex sends such rows when it does not know the turn's start, and the adapter pages from them by their ID."""
    stamp = event.get("timestamp")
    return isinstance(stamp, (float, int)) and stamp < cutoff


def recent_rows(events, sizes, budget, now):
    """The items of the last two hours, or their newest whole turns; `(notice, indexes)`.

    A row without a usable time is no recent one, so the selection can leave a hole between two kept turns.
    `snapshot_bytes` takes the contiguous tail then."""
    recent = [i for i, event in enumerate(events) if stamped_since(event, now - 7200)]
    if sum(sizes[i] for i in recent) <= budget:
        return [], recent
    budget -= len(wire_json(SIZE_NOTICE)) + 1
    # Notifications can interleave. Charge the entire turn before keeping any item.
    turns = {}
    for i in recent:
        key = events[i].get("turn_id") or i
        turns[key] = turns.get(key, 0) + sizes[i]
    selected = set()
    for key, size in reversed(turns.items()):
        if size > budget:
            break
        selected.add(key)
        budget -= size
    return [SIZE_NOTICE], [i for i in recent if (events[i].get("turn_id") or i) in selected]


def cut_text(event, room):
    """The event with its text cut so that its JSON takes at most `room` bytes, or None if no cut is enough."""
    text = event.get("text")
    if not isinstance(text, str):
        return None

    def shortened(length):
        return dict(event, text=text[:length] + CUT_MARK)

    # A character takes one byte or more, so no longer cut can fit. Escapes and UTF-8 make the size of a cut
    # differ from its length, but a longer cut is never smaller.
    lengths = range(min(len(text), max(room, 0)) + 1)
    fitting = bisect_right(lengths, room, key=lambda length: len(wire_json(shortened(length))))
    return shortened(fitting - 1) if fitting else None


def snapshot_bytes(data, limit, page=False):
    """The line of a snapshot or a history page, in at most `limit` bytes when the envelope itself fits.

    A snapshot over the limit keeps its recent whole turns when the newest item is one of them and no row
    between two of them is left out. Otherwise, and always for a page, the newest items that fit stay without
    a gap: a page cursor can reach only items that are older than the oldest kept one.
    """
    events = data["events"]
    envelope_size = len(wire_json(dict(data, events=[]))) + 1
    # Charge each row one separator. The first row has no leading comma.
    budget = limit - envelope_size + 1
    sizes = [len(wire_json(event)) + 1 for event in events]
    if not events or sum(sizes) <= budget:
        return wire_json(data) + b"\n"

    # A truncated snapshot pages from its oldest visible item. Reserve room for its ID.
    cursor_sizes = [len(wire_json({"earlier": event["id"]})) for event in events
                    if isinstance(event.get("id"), str)]
    budget -= max(cursor_sizes, default=0)
    now = time.time()
    newest = len(events) - 1
    notice, rows = ([], []) if page else recent_rows(events, sizes, budget, now)
    kept = [events[i] for i in rows]
    # The recent selection can leave a hole: a row without a time drops out between two kept turns. A cursor
    # reaches only items older than the oldest kept one, so a hole is no place the page can fill. Then take the
    # contiguous tail, which keeps the rows in between when they fit.
    if newest not in rows or rows != list(range(rows[0], newest + 1)):
        notice = [SIZE_NOTICE]
        budget -= len(wire_json(SIZE_NOTICE)) + 1
        room, start = budget, len(events)
        while start and sizes[start - 1] <= room:
            start -= 1
            room -= sizes[start]
        rows, kept = range(start, len(events)), events[start:]
        if not kept:
            short = cut_text(events[newest], budget - 1)
            if short is not None:
                rows, kept = [newest], [short]
            elif budget < 0:
                notice = []
    trimmed = dict(data, events=notice + kept)
    # With no older item dropped, the adapter's own cursor is still the right one. The line of an item whose ID is not
    # known is no position the adapter can page from, so the cursor is then the oldest kept item that is one. A row
    # with no time of its own is still a position to page from. The adapter walks from the newest row and stops at
    # the first one older than a week, so with such a row among the kept ones it does not reach the cursor.
    if rows and rows[0] > 0:
        first = next((events[i] for i in rows if not str(events[i].get("id")).startswith(TOO_LARGE_ID)), None)
        reachable = page or not any(stamped_before(events[i], now - 7 * 86400) for i in rows)
        if first is not None and isinstance(first.get("id"), str) and reachable:
            trimmed["earlier"] = first["id"]
    return wire_json(trimmed) + b"\n"


def check_endpoint(path, uid):
    if not Path(path).is_absolute() or type(uid) is not int or uid <= 0:
        raise ValueError("Configure an absolute endpoint and an unprivileged peer UID")


def server_at(path):
    """`(whether something answers at this socket path, its process)`. The process is None when it is not known."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
        probe.settimeout(1)
        try:
            probe.connect(path)
            pid, _ = peer_identity(probe)
        except (BlockingIOError, TimeoutError):
            return True, None  # It listens, and its queue of callers is full.
        except (OSError, ValueError):
            return False, None
    seen = member_files.read_stat(pid)
    return True, None if seen is None else {"pid": pid, "start_ticks": seen[1]}


class HealthCodexAdapter(CodexAdapter):
    supports_settings = False

    def __init__(self, socket_path, thread_id, *args, allow_wake=False, **kwargs):
        super().__init__(socket_path, thread_id, *args, **kwargs)
        # Its own flag: `allow_send` and `allow_controls` neither set it nor follow it.
        self.allow_wake = allow_wake is True
        self.health_reason = None  # the word of the last `health_available`

    def health_available(self):
        """Use the existing metadata read without fetching turns or a snapshot."""
        with self._lock:
            self.health_reason = None
            try:
                status = self._status()
                if status == "notLoaded":
                    self.health_reason = NOT_OPEN
                return status in {"active", "idle"}
            except (OSError, RuntimeError, ValueError, RecursionError):
                self._disconnect()
                return False

    def wake(self, fixed_line, take_stamp, give_back_stamp, turn=None):
        """Add the one wake line to the thread's native queue; `(word, retry_after)`.

        The word is `accepted` or a reason of the wake contract. `take_stamp()` gives a `wake_stamp.Taken` and
        is called once, after the thread state is known and before the line is written; `give_back_stamp(line)`
        is called only when the app-server itself refused the line. This method takes no other text and does
        not look at `allow_send`.

        `turn` says what to do when a turn runs. None: the queue, as always. "offer": write nothing and answer
        the word `offer`. "steer": give the running turn the line with its ID; when Codex refuses that, the
        queue gets the line once; when no answer comes, the word is `unconfirmed` and nothing more is written.
        Without a running turn all three add the line to the queue.
        """
        if fixed_line != WAKE_LINE:
            raise ValueError("A wake adds the fixed line only")
        if turn not in (None, "offer", "steer"):
            raise ValueError("A wake knows the turn words offer and steer")
        if self.allow_wake is not True:
            return "off", None
        with self._lock:
            try:
                status = self._status()
            except RuntimeError:
                # No connection, a refused read or another thread: nothing was written.
                return "unavailable", None
            except Exception:
                self._disconnect()
                return "unavailable", None
            if status not in ("active", "idle"):
                return "unavailable", None
            turn_id = None
            if turn is not None and status == "active":
                try:
                    turn_id = self._current_turn()
                except CodexRejected:
                    turn_id = None  # Only the read was refused: the queue takes the line as before.
                except RuntimeError:
                    return "unavailable", None  # The connection was lost at a read: nothing was written.
                except Exception:
                    self._disconnect()
                    return "unavailable", None
            if turn == "offer" and turn_id:
                return "offer", None
            try:
                taken = take_stamp()
            except Exception:  # The stamp could not be taken, so no line goes out.
                return "unavailable", None
            if getattr(taken, "allowed", None) is not True or not isinstance(getattr(taken, "line", None), str):
                if getattr(taken, "reason", None) == "floor":
                    return "floor", getattr(taken, "retry_after", None)
                if getattr(taken, "reason", None) == "off":
                    # A switch that is a function said no at its second question: nothing was written.
                    return "off", None
                return "unavailable", None
            # From here the stamp line is written and synced: a crash or a restart gives no free wake.
            if turn == "steer" and turn_id:
                word = self._steer(turn_id, WAKE_LINE)
                if word == "taken":
                    return "accepted", None
                if word != "refused":
                    # The turn may have the line: never a second one.
                    return "unconfirmed", None
                # Codex certainly has nothing: the turn ended, or it is a review or a compaction.
            try:
                self._call("thread/queue/add", {
                    "threadId": self.thread_id,
                    "clientUserMessageId": str(uuid.uuid4()),
                    "input": [{"type": "text", "text": WAKE_LINE, "text_elements": []}],
                })
            except CodexRejected:
                # The app-server answered this request with an error: the line is not in the queue.
                try:
                    give_back_stamp(taken.line)
                except Exception:  # The place stays used: one wake fewer, never one more.
                    audit("wake_stamp", "give_back_failed")
                return "unavailable", None
            except Exception:
                # A lost connection, a timeout or a bad answer: the line may be in the queue. The stamp stays.
                return "unconfirmed", None
            return "accepted", None


class CodexWake:
    """The owner's wake settings of one bridge: the wake switch, the stamp file and the member file."""

    KEYS = ("wake_enable_file", "stamp_file", "member_file", "operator_wakes_per_hour")

    def __init__(self, enable_file, stamp_file, member_file=None, operator_wakes_per_hour=120,
                 send_enable_file=None, switch=None):
        if switch is not None and not callable(switch):
            raise ValueError("The wake switch is a function or the enable file")
        # The wake switch as a function with no argument, or None for the enable file. Only the helper of an agent
        # (`onboard/attend.py`) gives one; the function is then asked and the file is never read.
        self.switch = switch
        paths = [enable_file, stamp_file] + ([] if member_file is None else [member_file])
        if any(not isinstance(path, str) or not Path(path).is_absolute() for path in paths):
            raise ValueError("Each path of the wake settings must be absolute")
        others = paths if send_enable_file is None else [*paths, send_enable_file]
        if any(self.same(first, second) for index, first in enumerate(others) for second in others[index + 1:]):
            raise ValueError("The wake switch, the stamp file, the member file and the send switch are four files")
        if type(operator_wakes_per_hour) is not int:
            raise ValueError("The operator wakes of an hour must be 1 to 336")
        if wake_stamp is None:
            raise ValueError("This host has no wake stamp, so the bridge cannot wake")
        folder = os.lstat(Path(stamp_file).parent)
        if (not stat.S_ISDIR(folder.st_mode) or folder.st_uid != os.geteuid()
                or stat.S_IMODE(folder.st_mode) & 0o077):
            raise ValueError("The stamp file must lie in an owner-only folder")
        self.enable_file = enable_file
        self.stamp_file = stamp_file
        self.member_file = member_file
        self.limits = wake_stamp.Limits(operator_per_hour=operator_wakes_per_hour)
        self.offered = None  # the time of an offer of the turn that nobody took yet; in memory only

    @classmethod
    def from_config(cls, config, send_enable_file=None, switch=None):
        """The settings of a bridge file, or None for a bridge whose owner named no wake switch. `switch` is a
        function in the place of that switch."""
        if config.get("wake_enable_file") is None:
            if any(config.get(key) is not None for key in cls.KEYS):
                raise ValueError("The wake keys need wake_enable_file")
            return None
        if config.get("stamp_file") is None:
            raise ValueError("A wake switch needs stamp_file")
        return cls(config["wake_enable_file"], config["stamp_file"], config.get("member_file"),
                   config.get("operator_wakes_per_hour", 120), send_enable_file, switch)

    def on(self):
        """The wake switch now: the enable file, or the answer of the function, where only True means yes."""
        if self.switch is None:
            return input_enabled(self.enable_file)
        return self.switch() is True

    @staticmethod
    def same(first, second):
        if os.path.abspath(first) == os.path.abspath(second):
            return True
        try:
            return os.path.samefile(first, second)
        except OSError:
            return False

    def honors_operator(self):
        """`operator` counts only when the owner's own member file pins a local room; else the wake is `auto`."""
        if self.member_file is None:
            return False
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        try:
            with os.fdopen(os.open(self.member_file, flags), "rb") as source:
                info = os.fstat(source.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                        or stat.S_IMODE(info.st_mode) != 0o600):
                    return False
                raw = source.read(MAX_JSON + 1)
            member = json.loads(raw) if len(raw) <= MAX_JSON else None
        except (OSError, ValueError, RecursionError):
            return False
        return isinstance(member, dict) and member.get("kind") == "local"

    def attempt(self, adapter, cause, turn=False):
        """One wake attempt; `(word, retry_after)`. The switch comes first, so a wake that is off reads nothing.

        `turn` is the key of the request. The word `offer` means: a turn runs, nothing was written, and a second
        request with the key would steer it. Only a cause `operator` that the owner honors offers or steers.
        """
        if not self.on() or getattr(adapter, "allow_wake", None) is not True:
            return "off", None
        if wake_stamp is None:
            return "unavailable", None
        cause = "operator" if cause == "operator" and self.honors_operator() else "auto"

        def take_stamp():
            # The adapter calls this right before it writes the line. A function is asked again here: its first
            # answer is not kept. An enable file is read once, as before.
            if self.switch is not None and not self.on():
                return wake_stamp.Taken(False, "off")
            return wake_stamp.take(self.stamp_file, cause, "live", self.limits, CLOCK())

        def give_back_stamp(line):
            wake_stamp.give_back(self.stamp_file, line)

        if cause != "operator":
            # An agent's message, a handoff and a repeat never reach a running turn.
            return adapter.wake(WAKE_LINE, take_stamp, give_back_stamp)
        offered, self.offered = self.offered, None
        if turn is True:
            way = "steer"
        elif offered is not None and 0 <= CLOCK() - offered < OFFER_SECONDS:
            # The last offer got no second request: the room is one from before, or it did not want the turn.
            way = None
        else:
            way = "offer"
        word, retry_after = adapter.wake(WAKE_LINE, take_stamp, give_back_stamp, way)
        if word == "offer":
            self.offered = CLOCK()
        return word, retry_after


def wake_request(request):
    """True for exactly `{"type": "wake", "id": "<32 hex>", "cause": "operator" or "auto"}`, and for the same
    request with the one key more `"turn": true`."""
    if not isinstance(request, dict) or set(request) - {TURN_FIELD} != WAKE_KEYS:
        return False
    if TURN_FIELD in request and request[TURN_FIELD] is not True:
        return False
    kind, request_id, cause = request["type"], request["id"], request["cause"]
    return (isinstance(kind, str) and kind == "wake"
            and isinstance(request_id, str) and re.fullmatch(r"[a-f0-9]{32}", request_id) is not None
            and isinstance(cause, str) and cause in WAKE_CAUSES)


def checked_events(events):
    """The entries that are objects with a text `id`, `kind`, `role` and `text`; every other entry is left out. The text
    of each tool step is masked, because a bridge from before does not mask."""
    return [dict(event, text=mask_text(event["text"])) if event["kind"] == "tool" else event
            for event in events
            if isinstance(event, dict)
            and all(isinstance(event.get(key), str) for key in ("id", "kind", "role", "text"))]


# The longest answer to `put_file`, which holds a path.
MAX_FILE_REPLY = 16 * 1024


class CodexBridgeAdapter:
    multiline = True
    queued_input = True
    supports_approvals = False
    # Whether this link can carry pictures and files to the owner's account.
    carries_files = True
    supports_settings = False

    def __init__(self, path, owner_uid):
        check_endpoint(path, owner_uid)
        self.path = str(path)
        self.owner_uid = owner_uid
        self.pictures = self.files = False
        self.picture_evidence = {}
        self.generated = {}

    def round_trip(self, request, limit):
        """Send one request and return at most `limit` bytes of the reply line."""
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
            channel.settimeout(10)
            channel.connect(self.path)
            if peer_uid(channel) != self.owner_uid:
                raise RuntimeError("The Codex snapshot socket belongs to a different user")
            channel.sendall(request)
            with channel.makefile("rb") as stream:
                return stream.readline(limit)

    def exchange(self, request, limit):
        raw = self.round_trip(request, limit + 1)
        if len(raw) > limit or not raw.endswith(b"\n"):
            raise RuntimeError("The Codex connection did not confirm its response")
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError) as exc:
            raise RuntimeError("The Codex connection returned an invalid response") from exc
        if not isinstance(data, dict):
            raise RuntimeError("The Codex connection returned an invalid response")
        return data

    def snapshot(self) -> Snapshot:
        self.pictures = self.files = False
        data = self.exchange(REQUEST, MAX_SNAPSHOT)
        if (not isinstance(data.get("events"), list)
                or not isinstance(data.get("status"), str)
                or (data.get("generation") is not None and not isinstance(data["generation"], str))):
            raise ValueError("The Codex snapshot is invalid")
        result = Snapshot(events=checked_events(data["events"]), pending=[], status=data["status"],
                          send=data.get("send") is True, generation=data.get("generation"), delivery=None)
        self.pictures = data.get("pictures") is True and result["send"] and self.carries_files
        if self.pictures:
            result["pictures"] = True
        # A bridge from before sends no `files`.
        self.files = data.get("files") is True and result["send"] and self.carries_files
        if self.files:
            result["files"] = files.capability("codex")
        self.read_pictures(data)
        if isinstance(data.get("earlier"), str):
            result["earlier"] = data["earlier"]
        if type(data.get("turn_started_at")) is int and data["turn_started_at"] > 0:
            result["turn_started_at"] = data["turn_started_at"]
        if isinstance(data.get("controls"), dict):
            result["controls"] = data["controls"]
        # A bridge from before sends none.
        if context := session_context(data.get("context")):
            result["context"] = context
        return result

    def earlier_page(self, generation, before):
        request = {"type": "history", "generation": generation, "before": before}
        page = self.exchange(wire_json(request) + b"\n", MAX_SNAPSHOT)
        if not isinstance(page.get("events"), list):
            raise ValueError("History unavailable")
        page["events"] = checked_events(page["events"])
        self.read_pictures(page)
        return page

    def read_pictures(self, data):
        self.picture_evidence = data.pop("picture_evidence", {})
        self.generated = data.pop("generated", {})
        if not isinstance(self.picture_evidence, dict) or not isinstance(self.generated, dict):
            raise ValueError
        self.generated = {k: v for k, v in self.generated.items() if pictures.is_id(v)}

    def picture(self, receipt, call):
        value = uuid.uuid4().hex
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
            channel.settimeout(3)
            channel.connect(self.path)
            if peer_uid(channel) != self.owner_uid:
                raise ValueError
            channel.sendall(wire_json({"type": "picture", "id": value, "picture": receipt, "call": call}) + b"\n")
            reply = pictures.read_reply(channel, value)
            return reply["data"], reply["caption"]

    def send_pictures(self, message, generation, submission, records):
        if not self.pictures:
            return {"state": "unsent"}
        headers, body = pictures.packet(records)
        request = {"type": "send_pictures", "generation": generation, "text": message,
                   "submission": submission, "pictures": headers}
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
            channel.settimeout(10)
            try:
                channel.connect(self.path)
                if peer_uid(channel) != self.owner_uid:
                    return {"state": "unsent"}
            except OSError:
                return {"state": "unsent"}
            channel.sendall(wire_json(request) + b"\n" + body)
            channel.shutdown(socket.SHUT_WR)
            with channel.makefile("rb") as stream:
                reply = json.loads(stream.readline(1024))
            return reply if isinstance(reply, dict) else {"state": "unsure"}

    def put_file(self, generation, record, data):
        """Give the bridge the bytes of one file, and return the path that it kept them at."""
        if not self.files:
            raise ValueError("This session takes no file")
        request = {"type": "put_file", "generation": generation, "file": files.packet(record)}
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
            channel.settimeout(10)
            channel.connect(self.path)
            if peer_uid(channel) != self.owner_uid:
                raise RuntimeError("The Codex snapshot socket belongs to a different user")
            channel.sendall(wire_json(request) + b"\n" + data)
            channel.shutdown(socket.SHUT_WR)
            with channel.makefile("rb") as stream:
                reply = json.loads(stream.readline(MAX_FILE_REPLY))
        if not isinstance(reply, dict) or reply.get("accepted") is not True or not isinstance(reply.get("path"), str):
            raise ValueError("The file was not kept")
        return reply["path"]

    def send(self, message, generation, message_id=None):
        """The word of `CodexAdapter.send`. An older bridge does not say that a message waits, so its word is "turn"."""
        validate_message(message, multiline=self.multiline)
        data = self.submit({"type": "send", "text": message, "generation": generation})
        return "queue" if data.get("queued") is True else "turn"

    def control(self, action, token, generation, message=None):
        if action != "stop" or message is not None:
            raise ValueError("Codex has no such control")
        self.submit({"type": action, "token": token, "generation": generation})

    def submit(self, request):
        data = self.exchange(json.dumps(request).encode() + b"\n", 1024)
        if data.get("unconfirmed") is True:
            raise RuntimeError("Codex delivery is unconfirmed")
        if data.get("accepted") is not True:
            raise ValueError("Codex did not accept this message")
        return data

    def decide(self, approval_id, decision):
        raise ValueError("Answer in the terminal")


def input_enabled(path):
    if path is None:
        return False
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        with os.fdopen(os.open(path, flags), "rb") as switch:
            info = os.fstat(switch.fileno())
            return (stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                    and stat.S_IMODE(info.st_mode) == 0o600 and switch.read(9) == b"enabled\n")
    except OSError:
        return False


class SnapshotRequest(socketserver.BaseRequestHandler):
    def handle(self):
        with self.request.makefile("rb") as stream:
            self.respond(stream)

    def respond(self, stream):
        self.request.settimeout(1)
        page = False
        try:
            caller = peer_uid(self.request)
            if caller not in {0, self.server.caller_uid}:
                return
            request = stream.readline(MAX_JSON + 1 if caller == self.server.caller_uid else len(HEALTH_REQUEST) + 1)
            if request == HEALTH_REQUEST:
                data = self.health_state()
            elif caller != self.server.caller_uid:
                return
            elif request == REQUEST:
                state = self.snapshot_state()
                data = {key: state[key] for key in ("events", "status", "generation")}
                if "earlier" in state:
                    data["earlier"] = state["earlier"]
                if "turn_started_at" in state:
                    data["turn_started_at"] = state["turn_started_at"]
                if "context" in state:
                    data["context"] = state["context"]
                data["send"] = state["send"] is True and self.send_on()
                if data["send"] and state.get("pictures") is True:
                    data["pictures"] = True
                if data["send"] and state.get("files"):
                    data["files"] = True
                if data["send"] and "controls" in state:
                    data["controls"] = state["controls"]
            elif len(request) <= MAX_JSON and request.endswith(b"\n"):
                payload = json.loads(request)
                if isinstance(payload, dict) and payload.get("type") == "history" and set(payload) == {"type", "generation", "before"}:
                    data = self.server.adapter.earlier_page(payload["generation"], payload["before"])
                    page = True
                elif isinstance(payload, dict) and payload.get("type") == "send_pictures":
                    records = pictures.receive(stream, payload.get("pictures"))
                    data = {"state": "unsent"}
                    if self.send_on() and pictures.is_id(payload.get("generation")):
                        data = self.server.adapter.send_pictures(payload.get("text"), payload["generation"],
                                                                 payload.get("submission"), records, self.send_on)
                elif isinstance(payload, dict) and payload.get("type") == "put_file":
                    data = self.put_file(payload, files.receive(stream, payload.get("file")))
                elif isinstance(payload, dict) and payload.get("type") == "picture":
                    adapter = self.server.adapter
                    value, call = payload.get("picture"), payload.get("call")
                    if not pictures.is_id(value) or not pictures.is_name(call) or adapter.generated.get(call) != value:
                        return
                    body, caption = pictures.redeem(value, adapter.thread_id, call)
                    head = {"id": payload.get("id"), "accepted": True, "caption": caption, "size": len(body)}
                    self.request.sendall(wire_json(head) + b"\n" + body)
                    return
                elif isinstance(payload, dict) and payload.get("type") == "wake":
                    # Never `submit`: that path takes a text, and it follows the send switch.
                    data = self.wake(payload)
                else:
                    data = self.submit(payload)
            else:
                return
            if page or request == REQUEST:
                for field in ("picture_evidence", "generated"):
                    known = getattr(self.server.adapter, field, None)
                    if isinstance(known, dict) and known:
                        data[field] = {row["id"]: known[row["id"]] for row in data["events"] if row.get("id") in known}
                raw = snapshot_bytes(data, MAX_SNAPSHOT, page)
            else:
                raw = wire_json(data) + b"\n"
            self.request.sendall(raw)
        except (OSError, RuntimeError, ValueError, RecursionError, pictures.Refusal):
            return

    def health_state(self):
        available = self.server.adapter.health_available()
        if not available:
            self.count_snapshot_error()
        return {"up": True, "codex_available": available,
                "last_event_time": getattr(self.server, "last_event_time", None),
                "error_count": getattr(self.server, "snapshot_errors", 0),
                "reason": OLD_SERVER if self.old_server() else self.server.adapter.health_reason}

    def old_server(self):
        """True only while exactly the process of the note answers at the app-server socket."""
        member_file = getattr(getattr(self.server, "wake", None), "member_file", None)
        if member_file is None:
            return False
        noted = member_files.checked_process(member_files.read_private(Path(member_file).with_name(SERVER_NOTE)))
        return member_files.is_alive(noted) and server_at(self.server.adapter.socket_path)[1] == noted

    def snapshot_state(self):
        try:
            state = self.server.adapter.snapshot()
            if state["status"] == "Codex unavailable":
                self.count_snapshot_error()
            times = (event.get("timestamp") for event in state["events"])
            latest = max((stamp for stamp in times if type(stamp) is int and stamp > 0), default=0)
            previous = getattr(self.server, "last_event_time", 0) or 0
            self.server.last_event_time = max(previous, latest) or None
            return state
        except (OSError, RuntimeError, ValueError, RecursionError):
            self.count_snapshot_error()
            raise

    def count_snapshot_error(self):
        self.server.snapshot_errors = getattr(self.server, "snapshot_errors", 0) + 1

    def wake(self, request):
        """The answer to one wake request, with its `id`; one `gate_wake` record with the word and no text."""
        if not wake_request(request):
            audit("gate_request", "invalid")
            return {"id": None, "accepted": False}
        settings = getattr(self.server, "wake", None)
        offer = False
        try:
            if isinstance(settings, CodexWake):
                reason, retry_after = settings.attempt(self.server.adapter, request["cause"],
                                                       request.get(TURN_FIELD) is True)
            else:
                reason, retry_after = "off", None
        except Exception:  # Whatever failed, the queue may hold the line: never a clean "no".
            reason, retry_after = "unconfirmed", None
        if reason == "offer":
            # A turn runs and nothing was written. A room from before reads the plain `busy`.
            reason, offer = "busy", True
        if reason != "accepted" and reason not in WAKE_REASONS:
            reason = "unconfirmed"
        audit("gate_wake", reason)
        if reason == "accepted":
            return {"id": request["id"], "accepted": True}
        reply = {"id": request["id"], "accepted": False, "reason": reason}
        if offer:
            reply[TURN_FIELD] = True
        if reason == "floor":
            if type(retry_after) not in (int, float) or not math.isfinite(retry_after) or retry_after < 0:
                retry_after = FLOOR_SECONDS
            reply["retry_after"] = retry_after
        return reply

    def send_on(self):
        """The send switch now: the enable file, or the answer of the server's function, where only True means yes.
        It also stands before Stop."""
        switch = getattr(self.server, "send_switch", None)
        if switch is None:
            return input_enabled(self.server.enable_file)
        return switch() is True

    def still_on(self):
        """Right before the adapter is told to write: a function is asked again, and its first answer is not kept. An
        enable file was read at the start of the request, as before."""
        return getattr(self.server, "send_switch", None) is None or self.send_on()

    def put_file(self, request, body):
        """Keep one file while input is on. It adds nothing to the thread."""
        reply, outcome = {"accepted": False}, "refused"
        try:
            if self.send_on() and pictures.is_id(request.get("generation")):
                header = request["file"]
                reply = {"accepted": True, "path": self.server.adapter.put_file(request["generation"], header, body)}
                outcome = "accepted"
        except (OSError, ValueError, pictures.Refusal):
            outcome = "error"
        audit("gate_file", outcome)
        return reply

    def submit(self, request):
        if not isinstance(request, dict) or not self.send_on():
            return {"accepted": False}
        action, generation = request.get("type"), request.get("generation")
        if not isinstance(generation, str) or not re.fullmatch(r"[a-f0-9]{32}", generation):
            return {"accepted": False}
        try:
            if action == "send" and set(request) == {"type", "text", "generation"}:
                validate_message(request["text"], multiline=True)
                if not self.still_on():
                    return {"accepted": False}
                if self.server.adapter.send(request["text"], generation) == "queue":
                    return {"accepted": True, "queued": True}
            elif action == "stop" and set(request) == {"type", "token", "generation"}:
                token = request["token"]
                if not isinstance(token, str) or not re.fullmatch(r"[a-f0-9]{32}", token):
                    return {"accepted": False}
                if not self.still_on():
                    return {"accepted": False}
                self.server.adapter.control(action, token, generation)
            else:
                return {"accepted": False}
        except (ValueError, CodexRejected):
            return {"accepted": False}
        except RuntimeError:
            return {"accepted": False, "unconfirmed": True}
        return {"accepted": True}


def bridge_adapter(config, enable_file, wake, send_switch=None):
    """The owner's adapter. Sends and Stop follow the send switch only, and wakes the wake switch only. A
    send switch is the enable file or a function."""
    sends = enable_file is not None or send_switch is not None
    return HealthCodexAdapter(config["app_socket"], config["thread"], allow_send=sends,
                              allow_controls=sends, allow_wake=wake is not None)


def open_bridge(config, send_switch=None, wake_switch=None):
    """The bound server of one bridge file, which does not serve yet. A ValueError says why the file is refused.

    `send_switch` and `wake_switch` are functions with no argument in the place of the two enable files: the helper
    of an agent gives them. Without them the bridge reads the files, as before. The caller serves, and at the end
    closes `server.adapter` and removes the socket.
    """
    endpoint = Path(config["read_socket"])
    caller = config["caller_uid"]
    check_endpoint(endpoint, caller)
    if os.geteuid() == 0:
        raise ValueError("Run the bridge under the registered Codex owner")
    if any(switch is not None and not callable(switch) for switch in (send_switch, wake_switch)):
        raise ValueError("A switch is a function or the enable file")
    enable_file = config.get("send_enable_file")
    if enable_file is not None and not Path(enable_file).is_absolute():
        raise ValueError("Configure an absolute owner switch path")
    try:
        wake = CodexWake.from_config(config, enable_file, wake_switch)
    except (OSError, ValueError) as error:
        raise ValueError(f"The wake settings are refused: {error}") from error
    adapter = bridge_adapter(config, enable_file, wake, send_switch)
    clear_socket(endpoint)
    server = unix_server(endpoint, SnapshotRequest)
    server.caller_uid = caller
    server.enable_file = enable_file
    server.send_switch = send_switch
    server.wake = wake
    server.adapter = adapter
    # The bridge writes pictures and files for Codex as this account, and no gate has to run beside it.
    server.service_actions = pictures.owner_sweeps()
    return server


def main():
    # Here and not at the top: `terminal_owner` needs `fcntl`, and the Windows read link imports this module.
    from .terminal_owner import read_registration

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    args = parser.parse_args()
    try:
        config = read_registration(args.config)
    except (OSError, ValueError) as error:
        parser.error(f"The bridge file is refused: {error}")
    try:
        server = open_bridge(config)
    except ValueError as error:
        parser.error(str(error))
    with server:
        try:
            server.serve_forever()
        finally:
            server.adapter.close()
            Path(config["read_socket"]).unlink(missing_ok=True)


if __name__ == "__main__":
    main()
