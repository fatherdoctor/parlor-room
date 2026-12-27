"""The one-to-one session model and the room settings."""

import contextlib
import ipaddress
import json
import os
import re
import threading
import time
from urllib.parse import urlsplit

from . import files, link_health, pictures, room
from .messages import MessageError, typed_text, validate_message
from .access import Access
from .codex_adapter import CodexAdapter
from .codex_read_bridge import CodexBridgeAdapter
from .onboard import powers
from .registry import Registry, parse_grants
from .site_config import load_site_config, parse_rooms, parse_wake_ledger
from .snapshot import Adapter, Snapshot
from .transcript import MAX_ASKED, TRANSCRIPT_FORMATS, TranscriptAdapter
from .windows_codex import PipeCodexAdapter


# A state that was read longer ago than this says nothing about now.
WORKING_SECONDS = 10
# The longest wait of a caller for a slow provider: for a snapshot, and for the lock of a send, stop, decision or page.
SNAPSHOT_WAIT_SECONDS = 2

_remote_views_lock = threading.RLock()


def remote_views(settings, blocked=()):
    """Current browser-only views; never add these to the local session registry."""
    service = getattr(settings, "remote_service", None)
    if service is None:
        return {}
    from .remote.adapter import views
    with _remote_views_lock:
        return views(service, set(blocked))


def listed_remote(settings, local, rooms):
    """The remote views that the chat list shows beside these sessions and rooms: an ID that is in use here is none."""
    if getattr(settings, "remote_service", None) is None:
        return {}
    return remote_views(settings, set(getattr(settings, "all_sessions", local)) | set(local)
                        | {room.id for room in rooms} | {room.id for room in getattr(settings, "rooms", ())})


PRIVATE_NETS = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fd00::/8")))


def seconds(value):
    """A time of a snapshot in seconds, or 0 when the value is none."""
    return value if type(value) is int and 0 < value <= 8_640_000_000_000 else 0


def replies(events):
    """The messages of the agent among the events, oldest first: what it says and the pictures that it shows. Steps,
    thinking, notices, peer messages and the person's messages are none."""
    return [event for event in events if isinstance(event, dict) and (
        event.get("kind") == "picture" or event.get("kind") == "message" and event.get("role") == "assistant")]


def new_replies(events, message_id, at):
    """The messages of the agent after the one that a device showed last: its `id` and its time `at`. When the events do
    not hold it (another conversation, or the list went on past it) the time tells, and a message without one is not
    counted."""
    messages = replies(events)
    for index, message in enumerate(messages):
        if message.get("id") == message_id:
            return len(messages) - index - 1
    return sum(seconds(message.get("timestamp")) > at for message in messages)


def codex_session(config):
    if "read_pipe" in config:
        if config.get("send") is True or config.get("approvals") is True:
            raise ValueError("The Windows Codex link only reads")
        return PipeCodexAdapter(config["read_pipe"])
    if "read_socket" in config:
        if config.get("approvals") is True:
            raise ValueError("A Codex owner socket cannot send approval decisions")
        return CodexBridgeAdapter(config["read_socket"], config["owner_uid"])
    return CodexAdapter(config["socket"], config["thread"], allow_send=config.get("send") is True,
                        allow_approvals=config.get("approvals") is True, owner_uid=config.get("owner_uid"))


def transcript_session(config):
    endpoint = config["input_socket"] if config.get("send") is True else None
    return TranscriptAdapter(config["transcript"], endpoint, provider=config["provider"],
                             input_uid=config.get("input_uid"), owner_process=config.get("owner_process"),
                             owner_uid=config.get("owner_uid"))


ADAPTERS = {"codex": codex_session, **dict.fromkeys(TRANSCRIPT_FORMATS, transcript_session)}


class AdapterLock:
    """A reentrant lock. `with` waits at most SNAPSHOT_WAIT_SECONDS for it and then raises RuntimeError."""

    def __init__(self):
        self._lock = threading.RLock()
        # Without a time limit, for the refresh thread.
        self.acquire = self._lock.acquire
        self.release = self._lock.release

    def __enter__(self):
        if not self._lock.acquire(timeout=SNAPSHOT_WAIT_SECONDS):
            raise RuntimeError("The provider is slow")
        return self

    def __exit__(self, *_):
        self._lock.release()


class Refresh:
    """One read of a provider on its own thread."""

    def __init__(self):
        self.started = time.monotonic()
        self.done = threading.Event()
        self.error = None


class AwaySession:
    """The away row: a link of `join` whose process ended or whose socket is gone, for which the page has no session
    (design relink-after-a-restart.md, section 9). It has the ID, the name and the program of the link and nothing
    else: it opens no transcript and no socket, and it sends nothing. The registry makes the full session as soon as
    the link passes every check."""

    away = True
    send_enabled = False
    approvals_enabled = False
    room_member_allowed = True

    def __init__(self, config, health=None):
        self.id = config["id"]
        self.label = config["label"]
        self.provider = config["provider"]
        self.health = health
        self.lock = AdapterLock()
        # Where a route asks the adapter for a page of history, it asks this row, which has none.
        self.adapter = self

    def description(self):
        return {"id": self.id, "label": self.label, "provider": self.provider, "send": False, "approvals": False,
                "multiline": False}

    def owner(self):
        """Nobody: with an account and no process a room would take the member as running. So it is `not_running`
        there, and no caller speaks as this agent."""
        return None, None

    def working_now(self):
        return False

    def read(self):
        status = self.health.status(self.id, self.label, away=True) if self.health is not None else None
        return {**Session.unavailable(), "status": status or link_health.RECONNECTING, "last_activity": None}

    def summary(self, seen=None):
        return {"status": self.read()["status"], "working": False, "pending": 0, "lastActivity": None}

    def snapshot(self):
        return json.dumps(self.read(), ensure_ascii=True, separators=(",", ":")).encode()

    def refuse(self, *_, **__):
        raise ValueError("The session is away")

    earlier_page = send = send_pictures = send_file = control = decide = refuse


class Session:
    away = False

    def __init__(self, config, picture_store=None, health=None, file_store=None):
        self.picture_store = picture_store
        self.file_store = file_store
        # The looks of the server at the helpers of the linked sessions (`link_health.Health`), or None.
        self.health = health
        self.failed_pictures = set()
        self.id = config["id"]
        self.label = config["label"]
        self.provider = config["provider"]
        self.send_enabled = config.get("send") is True
        # Kept for owner(): the account that runs the session, as the configuration or the grant names it.
        self._owner_uids = tuple(config[key] for key in ("owner_uid", "input_uid") if config.get(key) is not None)
        self._owner_process = config.get("owner_process")
        # A raw app-server socket and the Windows read link are not owner-filtered endpoints of the member's
        # account, so such a session can be shown and never joins the room.
        self.room_member_allowed = self.provider != "codex" or "read_socket" in config
        factory = ADAPTERS.get(self.provider)
        if factory is None:
            raise ValueError("Unknown provider")
        self.adapter: Adapter = factory(config)
        if isinstance(self.adapter, CodexAdapter) and picture_store is not None:
            self.adapter.save_generated = self.keep_generated
        self.approvals_enabled = self.adapter.supports_approvals and config.get("approvals") is True
        # Held for every adapter call, so they run one at a time.
        self.lock = AdapterLock()
        # Guards `refresh`, the read that runs now or None. Never held during an adapter call.
        self.refresh_guard = threading.Lock()
        self.refresh = None
        # The `id` of the last message that this session took from a page.
        self.sent_id = None
        self.cached = b""
        # The last snapshot that showed a conversation. `cached` can be a read after it that shows none: a session that
        # ended says "moved" for some seconds before the first look fails.
        self.shown = b""
        self.refreshed = 0
        self.last_activity = 0
        # The `working` word of the last read and the time of that read, always replaced as one pair.
        self.last_working = (False, 0)

    def description(self):
        return {"id": self.id, "label": self.label, "provider": self.provider,
                "send": self.send_enabled, "approvals": self.approvals_enabled,
                "multiline": self.adapter.multiline}

    def owner(self):
        """The account that owns this session and its pinned process: `(uid, owner_process or None)`.

        The UID is None when the session names no owner, or names one that cannot be relied on: two different
        UIDs, a UID that is not an unprivileged whole number, or an owner process that is not a PID with its
        start ticks. A session with no owner UID cannot be a room member. A malformed owner process never reads
        as "no owner process", because that would drop the ancestry check of a member's caller.
        """
        uids = self._owner_uids
        if not uids or any(type(uid) is not int or uid <= 0 or uid != uids[0] for uid in uids):
            return None, None
        uid = uids[0]
        # The transcript adapter adopts a new owner process from its gate, so its copy is the current one.
        process = getattr(self.adapter, "owner_process", self._owner_process)
        if process is None:
            return uid, None
        if (not isinstance(process, dict)
                or any(type(process.get(key)) is not int or process[key] <= 0 for key in ("pid", "start_ticks"))):
            return None, None
        return uid, {"pid": process["pid"], "start_ticks": process["start_ticks"]}

    @staticmethod
    def is_working(snapshot):
        return snapshot.get("phase") == "busy" or bool(snapshot.get("controls", {}).get("active"))

    def working_now(self):
        """The `working` word of `summary()` as the server read it last; false when that read is too old.

        It takes no lock and asks no provider: the room's snapshot must not wait for a slow read.
        """
        working, at = self.last_working
        return working and time.monotonic() - at <= WORKING_SECONDS

    def summary(self, seen=None):
        """The row of the chat list. `seen` is `(id, at)` of the newest message of the agent that the device showed."""
        snapshot = json.loads(self.snapshot())
        row = {"status": snapshot["status"],
               "working": self.is_working(snapshot),
               "pending": len(snapshot["pending"]),
               "lastActivity": snapshot["last_activity"]}
        if "last_reply" in snapshot:
            row["lastReply"] = snapshot["last_reply"]
            if seen is not None:
                row["newReplies"] = new_replies(snapshot["events"], *seen)
        return row

    @staticmethod
    def unavailable():
        return Snapshot(events=[], pending=[], status="Provider unavailable", send=False,
                        generation=None, delivery=None)

    def away_status(self):
        """The status of the row while a look at a helper of this session failed, or None."""
        return None if self.health is None else self.health.status(self.id, self.label)

    def stay(self, result, status):
        """The last read of a conversation with the status of the look, in place of a read that shows none: the session
        moved, or its provider does not answer. The events and the view stay, so the conversation does not vanish and
        the box keeps its text; send is off. What the read says of the messages of the page still counts."""
        last = json.loads(self.shown)
        for key in ("controls", "pictures", "files", "setting_offers", "phase", "turn_started_at", "taken_back", "sent_as",
                    "delivery_id"):
            last.pop(key, None)
        last.update(status=status, send=False, pending=[], delivery=result.get("delivery"),
                    **{key: result[key] for key in ("taken_back", "sent_as") if key in result})
        if last["delivery"]:
            last["delivery_id"] = self.sent_id
        return last

    def read(self):
        away = self.away_status()
        try:
            result = self.adapter.snapshot()
        except (OSError, RuntimeError, ValueError):
            result = self.unavailable()
        if away and result.get("generation") is None and self.shown:
            return self.stay(result, away)
        self.decorate(result)
        if not self.approvals_enabled:
            # A read of a session that shows no approvals carries no question and no line of one that was answered.
            result["pending"] = []
            result.pop("answered", None)
        if result.get("delivery"):
            result["delivery_id"] = self.sent_id
        if away:
            # From the first failed look: the conversation and the box stay, and nothing is sent.
            result.update(status=away, send=False)
        result["send"] = self.send_enabled and result.get("send", False)
        if not result["send"]:
            for key in ("controls", "pictures", "files", "setting_offers"):
                result.pop(key, None)
        elif "controls" in result:
            controls = result["controls"]
            result["controls"] = {key: controls[key] for key in ("active", "stop") if key in controls}
        return result

    def snapshot(self):
        """The snapshot in bytes: a read at most one second old, or the slow form when the provider takes too long.

        The provider is read on a thread of its own, at most one for each session. A caller waits until that read
        is SNAPSHOT_WAIT_SECONDS old, so a read that is already late delays no further caller.
        """
        with self.refresh_guard:
            refresh = self.refresh
            if refresh is None:
                if self.cached and time.monotonic() - self.refreshed < 1:
                    return self.cached
                refresh = Refresh()
                # The new thread needs `refresh_guard` to end, so it cannot end before it is recorded here.
                threading.Thread(target=self.run_refresh, args=(refresh,), daemon=True).start()
                self.refresh = refresh
        if not refresh.done.wait(max(0, refresh.started + SNAPSHOT_WAIT_SECONDS - time.monotonic())):
            return self.slow_snapshot()
        if refresh.error is not None:
            raise refresh.error
        return self.cached

    def run_refresh(self, refresh):
        # No time limit here: this thread may wait for a slow send, and its callers do not wait with it.
        self.lock.acquire()
        try:
            self.store(self.read())
        except BaseException as error:
            # For the callers that still wait. A traceback of this thread could print a private path.
            refresh.error = error
        finally:
            # Before the lock is free: a snapshot after a send must not join a read from before that send.
            with self.refresh_guard:
                self.refresh = None
            self.lock.release()
            refresh.done.set()

    def store(self, result):
        timestamps = [result.get("turn_started_at")]
        timestamps.extend(event.get("timestamp") for event in result["events"] if isinstance(event, dict))
        self.last_activity = max(self.last_activity, *map(seconds, timestamps))
        result["last_activity"] = self.last_activity or None
        # Only for a read that shows a conversation: one that shows none must not look like an empty one.
        if result.get("generation") is not None:
            messages = replies(result["events"])
            result["last_reply"] = ({"id": messages[-1].get("id"), "at": seconds(messages[-1].get("timestamp"))}
                                    if messages else None)
        self.cached = json.dumps(result, ensure_ascii=True, separators=(",", ":")).encode()
        if result.get("generation") is not None:
            self.shown = self.cached
        self.refreshed = time.monotonic()
        # Not `refreshed`: a send sets that to 0, and the word of the last read is still true then.
        self.last_working = (self.is_working(result), self.refreshed)

    def slow_snapshot(self):
        """The last snapshot, marked as slow and with no way to send, or the unavailable one when there is none."""
        cached = self.cached
        if cached:
            result = json.loads(cached)
            result.update(status="Provider is slow.", send=False)
            # As in read(): a snapshot that cannot send offers no stop.
            for key in ("controls", "pictures", "files", "setting_offers"):
                result.pop(key, None)
        else:
            result = {**self.unavailable(), "last_activity": None}
        return json.dumps(result, ensure_ascii=True, separators=(",", ":")).encode()

    def send_pictures(self, store, device, message, generation, submission, ids, again=None):
        """Only the caller that committed a new claim may cross the socket boundary."""
        if not self.send_enabled:
            raise ValueError("Send from the terminal")
        with self.lock:
            self.check_send_health()
            if self.provider == "claude":
                message = typed_text(message)
            validate_message(message, multiline=self.adapter.multiline, pictures=True)
            claim = store.begin(submission, self.id, device, ids, message, again)
            if not claim.started:
                return {"state": claim.state}
            return self.cross(store, device, message, generation, submission, claim)

    def cross(self, store, device, message, generation, submission, claim):
        answer = {"state": "unsent"}
        self.refreshed = 0
        self.picture_store = store
        try:
            if getattr(self.adapter, "pictures", False) is True:
                records = [store.open(self.id, value, device) for value in claim.pictures]
                # A look can fail while the picture records are being opened.
                self.check_send_health()
                answer = {"state": "unsure"}
                reply = self.adapter.send_pictures(message, generation, submission, records)
                if reply.get("state") in ("unsent", "unsure", "delivered"):
                    answer = {"state": reply["state"]}
                    if reply.get("reason") in ("picture_later", "draft", "attached", "busy", "off"):
                        answer["reason"] = reply["reason"]
                    if reply.get("aside") is True:
                        answer["aside"] = True
                    if answer["state"] == "delivered":
                        store.end(submission, "delivered", reply.get("message_id"))
                        return answer
        except (pictures.Refusal, OSError, RuntimeError, ValueError):
            if answer["state"] == "delivered":
                answer = {"state": "unsure"}
        store.end(submission, answer["state"])
        return answer

    def send_file(self, store, device, message, generation, submission, file_id, again=None):
        """Give the helper the file, then send one ordinary message whose last line names it. As with pictures, only the
        caller that committed a new claim sends; the message never goes without the file."""
        if not self.send_enabled or not self.adapter.multiline:
            raise ValueError("Send from the terminal")
        with self.lock:
            self.check_send_health()
            if self.provider in ("claude", "gemini"):
                message = typed_text(message)
            validate_message(message, multiline=True)
            if len(message) > files.MAX_QUESTION:
                raise MessageError(f"Enter at most {files.MAX_QUESTION:,} characters with a file.")
            claim = store.begin(submission, self.id, device, [file_id], message, again)
            if not claim.started:
                # "asked" is a send that did not end here: nobody knows yet whether it arrived.
                return {"state": "unsure" if claim.state == "asked" else claim.state}
            return self.cross_file(store, device, message, generation, submission, claim.pictures[0])

    def cross_file(self, store, device, message, generation, submission, file_id):
        # Until the adapter is asked to send, nothing can have reached the prompt of the agent.
        state = "unsent"
        self.refreshed = 0
        self.file_store = store
        try:
            if getattr(self.adapter, "files", False) is True:
                record, data = store.take(self.id, file_id, device)
                self.check_send_health()
                path = self.adapter.put_file(generation, record, data)
                # The path comes from the helper: it goes into the message only in the one form that reads back.
                if isinstance(path, str):
                    text = f"{message}\n\n{files.reference(path, self.provider)}"
                    if files.split(text) == (message, record["id"], record["name"]):
                        state = "unsure"
                        word = self.adapter.send(text, generation, message_id=submission)
                        self.sent_id = submission
                        # The row stays open until the transcript shows the line (`Files.seen`).
                        return {"state": "sent", **({"queued": True} if word == "queue" else {})}
        except ValueError:
            state = "unsent"
        except (pictures.Refusal, OSError, RuntimeError):
            pass
        store.end(submission, state)
        return {"state": state}

    def keep_generated(self, item, data):
        receipt = pictures.digest(json.dumps([self.id, item]))[:32]
        return self.picture_store.save_shown(self.id, item, receipt, data, "")

    def take_late(self, store, recent):
        """Ask the gate of Gemini about the uncertain sends: only its account can compare the pictures. True for news."""
        unsure = [row["id"] for row in recent if row["state"] == "unsure"][:MAX_ASKED]
        found = self.adapter.late_receipts(unsure) if unsure else {}
        for submission, message in found.items():
            with contextlib.suppress(pictures.Refusal):
                store.end(submission, "delivered", message)
        return bool(found)

    def decorate(self, result, history=False):
        """Attach only server records, keeping the adapter's receipt evidence off the page."""
        self.decorate_pictures(result, history)
        self.decorate_files(result, history)
        # The time only puts the rows of the two lists in one order.
        if rows := result.get("submissions"):
            rows.sort(key=lambda row: row.get("created_at", 0), reverse=True)
            for row in rows:
                row.pop("created_at", None)

    def decorate_files(self, result, history):
        """Show a message that names a file as its question and the file. The path never stands in that message, also when
        the list of the files cannot say what it was. (A tool step of the agent shows its own input, with the path.)"""
        named = {}
        for event in result.get("events", []):
            event.pop("file", None)
            # Only what the person wrote: a line of this form from a peer or an agent is text like any other.
            if event.get("role") == "user" and event.get("kind") == "message" and (found := files.shown(event["text"])):
                named[event["id"]] = found
        known, recent = {}, []
        if self.file_store is not None:
            with contextlib.suppress(pictures.Refusal):
                known = self.file_store.seen(self.id, named)
                recent = self.file_store.visible(self.id, ())[0]
        for event in result.get("events", []):
            if event.get("id") in named:
                question, _, name = named[event["id"]]
                event.update(text=question, message_id=event["id"], file=known.get(event["id"]) or {
                    "name": name, "kind": files.checked_name(name), "unknown": True})
        if recent and not history:
            for row in recent:
                if "picture_ids" in row:
                    row["file_ids"] = list(row.pop("picture_ids"))
            result["submissions"] = [*result.get("submissions", []), *recent]

    def decorate_pictures(self, result, history):
        store = self.picture_store
        if store is None:
            return
        events = result.get("events", [])
        native = getattr(self.adapter, "picture_messages", {})
        generated = getattr(self.adapter, "generated", {})
        calls = {}
        users = {}
        for event in events:
            event.pop("pictures", None)
            value = event.get("id")
            if self.provider == "codex":
                if event.get("role") == "user":
                    users[value] = value
                elif value in generated:
                    calls[value] = (value, generated[value])
            elif value in native:
                users[value] = native[value]
            elif self.provider == "claude" and event.get("tool_result") and pictures.is_name(event.get("call_id")):
                match = re.search(r"^Shown in the chat: ([a-f0-9]{32})(?: [^\n]*)?$", event["text"], re.M)
                if match:
                    calls[value] = (event["call_id"], match[1])
        try:
            store.reconcile(self.id, getattr(self.adapter, "picture_evidence", {}))
            messages = set(users.values()) | {call for call, _ in calls.values()}
            recent, attached = store.visible(self.id, messages)
            if self.provider == "gemini" and not history and self.take_late(store, recent):
                recent, attached = store.visible(self.id, messages)
        except pictures.Refusal:
            return
        if recent and not history:
            result["submissions"] = recent
        left = 2
        shown = []
        prompts = {users[e["id"]] for e in events if e.get("kind") == "message" and e.get("id") in users}
        for event in events:
            value = event.get("id")
            rows = []
            if value in users:
                rows = attached.get(("person", users[value]), [])
                if rows and event.get("kind") == "notice":
                    if users[value] in prompts:
                        continue
                    event.update(kind="message", role="user", text="")
                elif rows and event.get("role") == "user" and self.provider == "codex":
                    event["text"] = event["text"].removesuffix("Image not shown").removesuffix("\n")
                if rows:
                    event["message_id"] = users[value]
            elif value in calls:
                call, receipt = calls[value]
                rows = [row for row in attached.get(("agent", call), [])
                        if self.provider == "codex" or row["client_id"] == receipt]
                if not rows and receipt and left and (call, receipt) not in self.failed_pictures:
                    left -= 1
                    try:
                        data, caption = self.adapter.picture(receipt, call)
                        if self.provider == "codex":
                            rows = [self.keep_generated(call, data)]
                        else:
                            rows = [store.save_shown(self.id, call, receipt, data, caption)]
                    except (pictures.Refusal, ValueError):
                        # A no to the picture itself is final: the store refuses it (gone, full, or not this
                        # session's), and so does the gate, which answers `accepted: false` and which
                        # `pictures.read_reply` carries as a ValueError.
                        self.failed_pictures.add((call, receipt))
                    except (OSError, RuntimeError):
                        # A gate that is gone now, or a call that timed out, says nothing about the picture: the
                        # next snapshot asks again.
                        pass
                if rows:
                    event.update(kind="picture", text=rows[0]["caption"])
                    event.pop("summary", None)
            if rows:
                event["pictures"] = [{key: row[key] for key in ("id", "width", "height", "removed")} for row in rows]
            shown.append(event)
        result["events"] = shown

    def check_send_health(self):
        if self.away_status() is not None:
            raise ValueError("The session is away")

    def send(self, message, generation, message_id=None):
        """The adapter's word for the message: from Codex "turn" or "queue" (it waits for the next turn), from a terminal's
        gate "confirmed" or "pending" (its record does not show it yet). None says nothing."""
        if not self.send_enabled:
            raise ValueError("Send from the terminal")
        with self.lock:
            self.check_send_health()
            word = self.adapter.send(message, generation, **({"message_id": message_id} if message_id else {}))
            self.sent_id = message_id
            self.refreshed = 0
        return word

    def control(self, action, token, generation, message=None):
        if not self.send_enabled or action != "stop" or message is not None:
            raise ValueError("Use the terminal controls")
        with self.lock:
            self.adapter.control(action, token, generation)
            self.refreshed = 0

    def decide(self, request_id, decision):
        if not self.approvals_enabled:
            raise ValueError("Answer in the terminal")
        with self.lock:
            self.adapter.decide(request_id, decision)
            self.refreshed = 0


class Settings:
    def __init__(self, config):
        config, self.site = load_site_config(config)
        values = config.get("binds", [config.get("bind")])
        if not isinstance(values, list) or not 1 <= len(values) <= 4 or len(set(values)) != len(values):
            raise ValueError("Configure one to four explicit addresses")
        self.binds = tuple(map(ipaddress.ip_address, values))
        if any(not (address.is_loopback or any(address in network for network in PRIVATE_NETS)) for address in self.binds):
            raise ValueError("Bind to an explicit private or loopback address")
        self.port = config["port"]
        if type(self.port) is not int or not 0 <= self.port <= 65535:
            raise ValueError("The port is a whole number from 0 to 65535")
        self.clients = tuple(map(ipaddress.ip_network, config["clients"]))
        if not self.clients or any(not (net.is_loopback or any(
                net.version == allowed.version and net.subnet_of(allowed) for allowed in PRIVATE_NETS
        )) for net in self.clients):
            raise ValueError("Allow only explicit private or loopback client ranges")
        self.hosts = frozenset(config["hosts"])
        if not self.hosts or any(urlsplit(f"//{host}").netloc != host or "@" in host for host in self.hosts):
            raise ValueError("Configure exact allowed Host headers")
        self.certificate = config.get("certificate")
        self.private_key = config.get("private_key")
        if bool(self.certificate) != bool(self.private_key):
            raise ValueError("TLS requires both certificate and key")
        if not self.certificate and any(not address.is_loopback for address in self.binds) and config.get("allow_private_http_trial") is not True:
            raise ValueError("Private HTTP requires explicit trial configuration")
        self.scheme = "https" if self.certificate else "http"
        self.enrollment_uid = config.get("enrollment_uid")
        if self.enrollment_uid is not None and (type(self.enrollment_uid) is not int or self.enrollment_uid <= 0):
            raise ValueError("Configure an unprivileged enrollment UID")
        self.access = Access(config["access_file"])
        # The remote seam of the serve path. An absent block is inert: nothing of the family is imported,
        # read or started. An enabled block is parsed here. `serve` checks it against the access record of
        # this site before any listener; `key` must run without that record, because it makes it.
        self._remote = None
        if "remote" in config:
            from .remote.config import parse as parse_remote
            self._remote = parse_remote(config)
        # Read for each question of the page and never here, so a file that is not there yet stops no start.
        self.usage_file = config.get("usage_file")
        if self.usage_file is not None and not (isinstance(self.usage_file, str) and os.path.isabs(self.usage_file)
                                                and "\0" not in self.usage_file):
            raise ValueError("The usage file is an absolute path")
        picture_store, file_store = pictures.of(self.access), files.of(self.access)

        # The words of the looks at the helpers. The server starts the thread that looks (`link_health.start`).
        self.health = link_health.Health(self)

        def make_session(row):
            if row.get("away") is True:
                return AwaySession(row, self.health)
            return Session(row, picture_store, self.health, file_store)

        self.static_sessions = {}
        for row in config["sessions"]:
            session = make_session(row)
            self.static_sessions[session.id] = session
        self.registry = Registry(parse_grants(config.get("registrations")), self.static_sessions, make_session)
        # The answers of the person at the page for the agents that ask to join. No file is opened or made here.
        self.powers = powers.Store(self.site.room_data, self.registry)
        # Every room in the order of the file; `room` is the group room, or None. No room block: no room, and
        # nothing below runs.
        self.rooms = parse_rooms(config)
        self.room = next((item for item in self.rooms if item.form == "group"), None)
        self.wake_ledger = parse_wake_ledger(config, self.rooms)
        if self.rooms:
            self.check_rooms()
            # Last, so a configuration that is refused never reaches the store or the ledger.
            room.configure(self.rooms, self.wake_ledger)

    def check_remote_access(self):
        """The access record an enabled remote site needs: present, private and verified, with roles.
        `Access.read` upgrades a version-2 record to version 3 on the way, so an old file passes with its
        record. A missing, unsupported or broken record refuses before any listener starts. Nothing is
        written here: a refused start changes no credential."""
        if not self.access.private():
            raise ValueError("The remote site needs a private access folder")
        record = self.access.read()
        if record is None:
            raise ValueError("The remote site needs a verified access record: run parlor-room key")
        if not record:
            raise ValueError("The remote site needs an access record: run parlor-room key")
        if not any(row["role"] for row in record["accounts"]):
            raise ValueError("The remote site needs an access record with roles: run parlor-room key")

    def check_rooms(self):
        """The start check of a configuration that names a room. Any refusal here stops the start."""
        room.start_check()
        for member in (member for item in self.rooms for member in item.members):
            if member.kind == "runner":
                # It has no session: its row holds the owner UID, which `site_config` checked.
                continue
            session = self.static_sessions.get(member.session)
            if session is None:
                # An owner may link the session later; until then the member is offline. With no grant there
                # is no later, so the name is a mistake.
                if not self.registry.grants:
                    raise ValueError("A room member names a session that is not configured")
            elif not session.room_member_allowed:
                raise ValueError("A room member's Codex session must use the owner read socket")
            elif session.owner()[0] is None:
                raise ValueError("A room member's session needs one unprivileged owner UID")

    @property
    def remote_runtime(self):
        """The remote seam of the serve path: the checked `remote` block of this site, or None when it has
        none. The absent case is inert: no remote import, file or listener comes from it. The remote
        listener of a later piece starts from this record; the live hosts, hub and view belong to it."""
        return self._remote

    @property
    def sessions(self):
        """The configured sessions, then the ones owners linked at run time; read again at most once a second.

        An agent that asks to join is not among them until the person at the page allowed it. This is the one place
        that leaves it out, so every list, stream, page of history, send and room follows.
        """
        look = self.powers.look()
        return {**self.static_sessions,
                **{key: session for key, session in look.sessions.items() if look.shows(key)}}

    @property
    def all_sessions(self):
        """The same with the agents that wait for the tap, for the two readers that must know them: the page of the
        agents and the member socket, which answers `powers`."""
        return {**self.static_sessions, **self.powers.look().sessions}
