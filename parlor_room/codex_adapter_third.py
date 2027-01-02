"""The parts of the Codex adapter kept in their own file so that each file stays under 600 working lines:
reading the setting lists, controlling the running turn, keeping the bytes of one file, and changing one queued send."""

import base64
import json
import math
import os
import secrets
import stat
import time
from collections import OrderedDict
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from copy import copy
from pathlib import Path
import uuid

from . import files, pictures, transcript
from .codex_adapter_more import LIST_RETRY, SETTINGS, is_wider
from .codex_adapter_parts import CodexRejected
from .messages import validate_message
from .transcript_parts import codex_made, codex_makes

MAX_HANDLES = 64  # The queued sends that stay editable. The oldest one goes first.
INVALID_REQUEST = -32600
# The key of a row whose newest record has no usable picture. It crosses the owner's bridge with the row, and the server
# then clears the picture of an earlier record. A receipt that is only missing proves nothing: a folder can be full.
NO_PICTURE = "no_picture"


def put_file(self, generation, record, data):
    """Keep the bytes of one file where Codex can read them, and return the path."""
    with self._lock:
        if not self.files or not self.allow_send or not generation or generation != self._generation:
            raise ValueError("This session takes no file")
    return files.OwnFiles().keep(record["id"], record["name"], data)


def control(self, action, token, generation, message=None):
    """Stop the turn that the last snapshot offered. Every other action, and a text, is refused."""
    if action != "stop" or message is not None:
        raise ValueError("Codex has no such control")
    with self._lock:
        if not self.allow_controls or generation != self._generation:
            raise ValueError("The Codex control is no longer current")
        expected = self._targets.get(action)
        if not expected or token != expected[1]:
            raise ValueError("The Codex control is no longer current")
        if self._status() != "active":
            raise ValueError("The Codex control is no longer current")
        target = self._current_turn()
        if (target != expected[0] or generation != self._generation or not self.allow_send
                or expected != self._targets.get(action)):
            raise ValueError("The Codex control is no longer current")
        self._targets.pop(action, None)
        try:
            self._call("turn/interrupt", {"threadId": self.thread_id, "turnId": target})
        except CodexRejected as exc:
            raise ValueError("Codex declined this control") from exc
        self._stopped = target


def _steer(self, turn_id, text):
    """Give the running turn `turn_id` a text: "taken", "refused" or "no answer".

    "refused" alone means that Codex certainly has nothing. After "no answer" the text may have arrived, so the
    caller must not send it again. The caller holds the lock and has checked its own switch, the thread and the
    text; this method does not look at `allow_send`.
    """
    try:
        result = self._call("turn/steer", {
            "threadId": self.thread_id,
            "expectedTurnId": turn_id,
            "clientUserMessageId": str(uuid.uuid4()),
            "input": [{"type": "text", "text": text, "text_elements": []}],
        })
    except CodexRejected:
        return "refused"
    except RuntimeError:
        return "no answer"
    return "taken" if result.get("turnId") == turn_id else "no answer"


def _queue_add(self, text, status, reference):
    """Add one text to the native queue and return the word of `send`. The caller holds the lock and made its checks.
    A text that waits keeps the ID that Codex gave it, under `reference`; without a usable ID only that is missing."""
    # After an answer that failed for good the queue takes the message, and Codex starts the turn from there.
    start = self._saved and status == "idle" and not self._answer_failed
    result = self._call("turn/start" if start else "thread/queue/add", {
        "threadId": self.thread_id,
        "clientUserMessageId": str(uuid.uuid4()),
        "input": [{"type": "text", "text": text, "text_elements": []}],
    })
    if status == "idle":
        return "turn"  # In an idle thread the queue starts a turn at once, so nothing waits there.
    queued = result.get("queuedSubmission")
    target = queued.get("id") if isinstance(queued, dict) else None
    if isinstance(reference, str) and reference and isinstance(target, str) and 0 < len(target) <= 256:
        self._queued[reference, self._generation] = target
        while len(self._queued) > MAX_HANDLES:
            self._queued.popitem(last=False)
    return "queue"


# The locked change of one row, found by its ID, in `queued_handle`, `edit_queued`, `remove_queued` and
# `_change_queued` is adapted from `edit_queued_message` and `delete_queued_message`.
# Source: https://github.com/fatherdoctor/ha_codex, codex-cli-worker/server.py
# Revision: c2d381147c03
# License: MIT, its full text is in NOTICE.
# Copyright (c) 2026 Yoav Mor
# Copyright (c) 2026 The Backshop
# Changed: the row is in the native queue of Codex and not in a list with a file. The two requests and the checks of
# their replies are those that Parlor Room had at 2fa2dff34d50, before 35065b954ec6 removed them.

def _handle(self, reference, generation):
    """The ID of the queued send, or None. The caller holds the lock."""
    if not generation or generation != self._generation or not isinstance(reference, str):
        return None
    return self._queued.get((reference, generation))


def queued_handle(self, reference, generation):
    """True while the send with this reference has an ID to change it by. Codex can have taken it since."""
    with self._lock:
        return self._handle(reference, generation) is not None


def edit_queued(self, reference, generation, text):
    """Give a queued send another text: "edited", or a word of `_change_queued`. A text that no send takes is a
    MessageError."""
    validate_message(text, multiline=self.multiline)
    return self._change_queued("thread/queue/update", reference, generation,
                               input=[{"type": "text", "text": text, "text_elements": []}])


def remove_queued(self, reference, generation):
    """Take a queued send out of the queue: "removed", or a word of `_change_queued`."""
    return self._change_queued("thread/queue/delete", reference, generation)


def _change_queued(self, method, reference, generation, **change):
    """Change one queued send once. Besides the word for done:

    "gone": the send has left the queue, or this reference has no ID (any more). "refused": nothing was asked of the
    queue, because writing is off or the thread cannot be read. "uncertain": Codex may have made the change. Nothing
    here asks a second time."""
    with self._lock:
        if not self.allow_send:
            return "refused"
        if self._handle(reference, generation) is None:
            return "gone"
        try:
            status = self._status()
        except RuntimeError:
            return "refused"
        # The read can open a new connection, and with it a new generation.
        target = self._handle(reference, generation)
        if target is None:
            return "gone"
        if not self.allow_send or status not in ("active", "idle"):
            return "refused"
        try:
            result = self._call(method, {"threadId": self.thread_id, "queuedSubmissionId": target, **change})
        except CodexRejected as exc:
            # Only the exact words for this ID prove that it is absent.
            if not _says_absent(getattr(exc, "error", None), target):
                return "uncertain"
        except RuntimeError:
            return "uncertain"
        else:
            if method == "thread/queue/update":
                edited = result.get("queuedSubmission")
                return "edited" if isinstance(edited, dict) and edited.get("id") == target else "uncertain"
            if not isinstance(result.get("deleted"), bool):
                return "uncertain"
            if result["deleted"]:
                self._queued.pop((reference, generation), None)
                return "removed"
        self._queued.pop((reference, generation), None)
        return "gone"


def _says_absent(error, target):
    return (isinstance(error, dict) and error.get("code") == INVALID_REQUEST
            and error.get("message") == f"queued submission not found: {target}")


def _read_choices(self, status):
    """Ask for each list once for each connection, and only while the agent is idle: a list that does not come takes
    seconds. Returns the status, read again: a turn can begin during the list."""
    asked = False
    for field in SETTINGS:
        if field in self._listed or time.monotonic() < self._listed_after.get(field, 0):
            continue
        asked = True
        try:
            self._listed[field] = self._choices(field)
        except CodexRejected:  # An older server can still show the conversation.
            self._listed_after[field] = time.monotonic() + LIST_RETRY
        except RuntimeError:
            self._listed_after[field] = time.monotonic() + LIST_RETRY
            break  # One slow list for each look.
    return self._status() if asked else status


def _offer(self, field):
    # The value of now is a part: an offer from before a change in the terminal must not undo that change.
    choices = self._listed.get(field)
    if field == "permission_mode":
        now = self._permissions
        choices = [{**row, "wider": is_wider(row["id"], now)} for row in choices or []]
    else:
        now = self._context.get("model")
        choices = choices if now else None
    token = self._token(field, (now, choices) if choices else None)
    return {"id": token, "choices": choices} if token else None


def change_setting(self, field, offer, choice, deadline=math.inf, confirmed=False):
    """Change the model or the permissions once: "sent", "busy", "gone" (the offer is old), "refused" or "uncertain".
    After `deadline`, of the monotonic clock, nothing is sent: the page gave up on the answer. Each change of the
    permissions needs `confirmed`."""
    with self._lock:
        if field not in SETTINGS or not self.supports_settings or not self.allow_send:
            return "refused"
        saved = self._targets.get(field)
        if not saved or saved[1] != offer:
            return "gone"
        if time.monotonic() > deadline:
            return "refused"
        asks = self._asks
        try:
            # Before the list too: a press while the agent works gets its answer at once.
            if self._status() == "active" or self._turn_id or self._pending:
                return "busy"
            # Codex accepts even a model that it does not list. A turn can begin during the list, so the looks at the
            # turn are the last thing before the change.
            try:
                self._listed[field] = self._choices(field)
            except RuntimeError:
                self._listed_after[field] = time.monotonic() + LIST_RETRY
                raise
            status = self._status()
            turns = [] if self._saved else self._turn_rows(1)
            if (status not in ("active", "idle") or not isinstance(turns, list)
                    or not all(isinstance(row, dict) and isinstance(row.get("status"), str) for row in turns)):
                return "refused"
            # A turn that began during these calls is in `_turn_id`.
            if (status == "active" or self._turn_id or self._pending or self._asks != asks
                    or any(row["status"] == "inProgress" for row in turns)):
                return "busy"
            current = self._offer(field)
            if not current or current["id"] != offer:
                return "gone"
            row = next((row for row in current["choices"] if row["id"] == choice), None)
            if row is None or time.monotonic() > deadline:
                return "refused"
            # For a narrower one too: another client can have changed the permissions in a report that is not read yet,
            # so `wider` is for the page to show and decides nothing here.
            if field == "permission_mode" and confirmed is not True:
                return "refused"
        except (ValueError, RuntimeError):
            return "refused"

        # A second press with this offer must not send the change again.
        self._targets.pop(field, None)
        try:
            self._call("thread/settings/update", {"threadId": self.thread_id, SETTINGS[field][1]: choice})
        except CodexRejected:
            return "refused"
        except RuntimeError:
            return "uncertain"
        finally:
            if field == "permission_mode":
                # Whatever the answer is, only a later report tells what holds now. One that came during the call
                # can be from before the change.
                self._permissions = None
        return "sent"


class WriteDenied(ValueError):
    """No bytes were sent."""


# The helper asks the switch of this request again after the live status calls.
# A wake has its own authority and never sets this context.
input_gate = ContextVar("codex_input_gate", default=None)


def check_write(adapter, method, params, generation):
    if method not in {"turn/start", "turn/steer", "turn/interrupt", "thread/queue/add",
                      "thread/queue/update", "thread/queue/delete", "thread/settings/update"}:
        return
    gate = input_gate.get()
    if gate and (gate[0] != generation or gate[1]() is not True):
        raise WriteDenied()
    if (not generation or adapter._generation != generation or adapter.thread_id != adapter._registered
            or params["threadId"] != adapter.thread_id):
        raise WriteDenied()
    adapter._revision += 1


class Superseded(ValueError):
    """A command or a newer connection won the race with a read."""


def _init_history(self, root, legacy):
    self._registered = self.thread_id
    self._ended = None  # The last turn that ended. It stays through a reconnect: this turn never runs again.
    self._revision = 0
    self._legacy = legacy or os.name != "posix"
    self._saved = False
    self.read_unlocked = nullcontext
    self._file_owner = self.owner_uid if self.owner_uid is not None else getattr(os, "geteuid", lambda: None)()
    if not self._legacy and root is None:
        if self._file_owner == os.geteuid():
            home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        else:
            import pwd
            try:
                home = Path(pwd.getpwuid(self._file_owner).pw_dir) / ".codex"
            except KeyError:
                home = None
        root = home / "sessions" if home else None
    self._root = Path(root) if root else None
    self._reset_history()


def _reset_history(self):
    self._revision += 1
    self._rollout = None
    self._live_status = None
    self._answer_failed = False  # The last `_status` read `systemError`, which it gives as `idle`.
    self._stopped = None
    self._positions = OrderedDict()
    self._placed = set()  # The names whose position is a place beside a live-only row, not one of the file.
    self._found_positions = {}  # Saved copies found by paging while a snapshot still uses their live positions.
    self._thread_path = None
    self._made_places = {}  # By the ID of an item: the place of the newest record whose picture was judged.
    self._made_empty = set()  # The items whose newest judged record has no usable picture.
    if self._saved:
        self.picture_evidence.clear()
        self.generated.clear()


def _select_history(self, thread):
    path = thread.get("path")
    if self._legacy or ("path" not in thread and not self._saved):
        self._thread_path = path if isinstance(path, str) and path else None
        return
    self._saved = True
    if path is not None and (not isinstance(path, str) or not path):
        self._disconnect()
        raise RuntimeError("Invalid Codex history path")
    if self._thread_path != path and (self._thread_path or self._events or self._too_long):
        self._reset_history()
        self._events.clear()
        self._live.clear()
        self._received.clear()
        self._diffs.clear()
        self._pending.clear()
        self._turn_times.clear()
        self._turn_id = None
        self._targets.clear()
        self._queued.clear()
        self._generation = secrets.token_hex(16)
    self._too_long = self._kept = None
    self._thread_path = path


@contextmanager
def open_rollout(root, path, owner):
    """Every lookup is relative to a held directory, including the walk to the trusted root."""
    target = Path(path)
    if not root or not root.is_absolute() or ".." in target.parts or target == root or not target.is_relative_to(root):
        raise ValueError("Outside the Codex session directory")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    folder = os.open("/", flags | os.O_DIRECTORY)
    try:
        for component in target.parts[1:-1]:
            child = os.open(component, flags | os.O_DIRECTORY, dir_fd=folder)
            os.close(folder)
            folder = child
        fd = os.open(target.name, flags, dir_fd=folder)
    finally:
        os.close(folder)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != owner or info.st_nlink != 1:
            raise ValueError("Invalid Codex history file")
        with os.fdopen(fd, "rb", closefd=False) as source:
            yield source, info
    finally:
        os.close(fd)


class Rollout(transcript.TranscriptAdapter):
    """Use the shared scan and keep provider IDs alongside its byte positions."""

    def __init__(self, path, thread):
        super().__init__(path, provider="codex")
        self.thread = thread
        self.identities = {}
        self.evidence = {}
        self.made = set()  # The places of the pictures that Codex made.
        self.images = {}
        self.judged = {}  # The place of the record behind each entry of `images`.

    def parsed(self, line, offset, info=None):
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            return transcript.UNSUPPORTED
        if not isinstance(row, dict):
            return transcript.UNSUPPORTED
        # Only the first record names the thread, and `read` checks it. A forked thread holds its parent's record too.
        found = self.format.record(row, self.thread)
        if found is transcript.UNSUPPORTED:
            return found
        stamp, entries, context = found
        if isinstance(entries, tuple) or not entries:
            step = transcript.TURN_DURATION if isinstance(entries, tuple) else offset
            return stamp, step, entries, context, None
        first = entries[0]
        _, item, _, thread, turn = first.copy
        if thread and thread != self.thread:
            return None
        if entries[-1].kind == "notice" and entries[-1].text == transcript.PICTURE_NOTICE:
            text = first.text if len(entries) > 1 else ""
            entries = [first._replace(role="user", kind="message",
                                      text=(text + "\n" if text else "") + transcript.PICTURE_NOTICE)]
            if item:
                payload = row["payload"]
                parts = payload.get("item", payload).get("content", [])
                names = pictures.names([part.get("path") for part in parts if isinstance(part, dict)
                                        and "image" in str(part.get("type")).lower()])
                if names:
                    self.evidence[item] = dict(names=names, hash=pictures.digest(text), time=stamp, turn=turn)
        elif item and first.role == "user" and (found := files.attached(first.text)) and len(found[1]) <= pictures.MAX_PICTURES:
            # The record has no picture marker: the message names the pictures of the helper in its own text, and the
            # words before the first of those lines are the message that the send hashed.
            self.evidence[item] = dict(names=found[1], hash=pictures.digest(found[0]), time=stamp, turn=turn)
        made = row["payload"].get("item")
        if item and isinstance(made, dict) and codex_makes(made):
            self.made.add(offset)
        self.identities[offset] = (item, turn)
        return stamp, offset, entries, context, None

    def read(self, root, owner, previous, cursor, known=(), judged=None):
        """`known` are the items whose picture is kept, and `judged` the places that earlier reads took pictures from."""
        judged = judged or {}
        with open_rollout(root, self.path, owner) as (source, info):
            head = source.readline(transcript.MAX_TAIL + 1)
            if not head.endswith(b"\n"):
                raise ValueError("Missing Codex session record")
            row = json.loads(head)
            if (not isinstance(row, dict) or row.get("type") != "session_meta"
                    or not isinstance(row.get("payload"), dict) or row["payload"].get("id") != self.thread):
                raise ValueError("Wrong Codex session")
            key = info.st_dev, info.st_ino
            old = previous.before if previous else None
            if old and (old.key != key or info.st_size < old.size
                        or old.end_of(source, old.size) != old.mark):
                raise ValueError("Codex history changed")
            if old:
                # Stage the scan privately. A late read must never change the published caches.
                self.before = copy(old)
                self.before.head = None
                self.before.blocks = old.blocks.copy()
                self.before.loose = old.loose.copy()
                self.identities = previous.identities.copy()
                self.evidence = previous.evidence.copy()
                self.made = previous.made.copy()
            if type(cursor) is int:
                # The other copy of the row at this place can be older. It is no second message.
                source.seek(cursor)
                row = self.parsed(transcript.without_pictures(source.readline(transcript.MAX_RECORD + 1)), cursor)
                if isinstance(row, tuple) and isinstance(row[2], list):
                    self.before.loose.setdefault((cursor, None), [(entry, None) for entry in row[2]])
            end, index = transcript.cursor_place(cursor)[:2] if cursor is not None else (info.st_size, None)
            found = self.history(source, info, end, paging=cursor is not None, before=index)
            # Only the last record of an item counts, also when it has no picture and an earlier one does.
            newest = {ids[0]: place for place, ids in sorted(self.identities.items())}
            for event in found[0]:
                offset = int(event["id"].split(":")[1])
                name = self.identities[offset][0]
                if not name or newest[name] != offset or not (offset in self.made or name in known):
                    continue
                # An older page can hold an earlier record of the item, after the later one left the newest window.
                last = judged.get(name, -1)
                if offset > last or (offset == last and name not in known):
                    # The scan drops the bytes of a picture, so its record is read again.
                    source.seek(offset)
                    made = json.loads(source.readline(transcript.MAX_RECORD + 1))
                    item = made["payload"].get("item")
                    self.images[name] = codex_made(item) if isinstance(item, dict) else None
                    self.judged[name] = offset
            # A replacement during the scan can leave the first descriptor readable.
            with open_rollout(root, self.path, owner) as (check, now):
                if ((now.st_dev, now.st_ino) != key or now.st_size < info.st_size
                        or check.readline(len(head)) != head
                        or self.before.end_of(check, info.st_size) != self.before.mark):
                    raise ValueError("Codex history changed")
        if isinstance(found, transcript.Unsupported):
            return None
        events, earlier = found
        positions = {}
        rows = OrderedDict()
        for original in events:
            event = original.copy()
            offset = int(event["id"].split(":")[1])
            item, turn = self.identities[offset]
            if item and len(item) <= 256:
                event["id"] = item
            if turn:
                event["turn_id"] = turn
            event.pop("call_id", None)
            positions[event["id"]] = offset
            rows[event["id"]] = event
        retained = {place for place, _ in self.before.records}
        if self.before.view:
            retained.update(int(row["id"].split(":")[1]) for row in self.before.view[0])
        self.identities = {place: ids for place, ids in self.identities.items() if place in retained}
        self.evidence = {item: self.evidence[item] for item in rows if item in self.evidence}
        if earlier is not None:
            name = next(iter(rows), None) or secrets.token_hex(16)
            positions[name] = earlier
            earlier = name
        return rows, earlier, positions


def _remove_receipt(owner, receipt):
    """The receipt goes last: a picture without one would be open to every caller of `get`."""
    for extension in (*pictures.images.EXTENSIONS.values(), "txt", "json"):
        if not owner.place.delete(f"{receipt}.{extension}"):
            break


def _keep_made(self, images, thread):
    """Keep pictures that Codex made for the owner-checked preview. The bytes alone say the type of each. An item
    without a usable picture loses the one of its earlier record."""
    kept = {}
    for name, encoded in images.items():
        try:
            clean = pictures.cleaned(base64.b64decode(encoded, validate=True), pictures.SHOW_BYTES)[1]
            self._made_empty.discard(name)
        except (TypeError, ValueError, pictures.Refusal):
            clean = None
            self._made_empty.add(name)
        try:
            if self.save_generated is not None:
                self.save_generated(name, clean)
                if clean is not None:
                    kept[name] = None
            elif clean is not None:
                owner = pictures.Owner()
                receipt = owner.issue(clean, "", thread, name, reuse=True)
                if owner.redeem(receipt, thread, name)[0] != clean:
                    _remove_receipt(owner, receipt)
                    receipt = owner.issue(clean, "", thread, name)
                kept[name] = receipt
            else:
                owner = pictures.Owner()
                with owner.locked() as folder:
                    receipt = owner.find_receipt(folder, thread, name)
                if receipt is not None:
                    _remove_receipt(owner, receipt)
        except (OSError, ValueError, pictures.Refusal):
            continue
    return kept


def _mark_empty(self, rows):
    """The same rows, with the mark on each item whose newest record has no usable picture."""
    return {name: {**row, NO_PICTURE: True} if name in self._made_empty else row for name, row in rows.items()}


def _shown_rows(self):
    """Saved rows in file order. A live-only row stands before the next live row that is also saved."""
    if not self._saved:
        return {**self._events, **self._live}
    rows = {}
    waiting = [name for name in self._live
               if name in self._events or name in self._placed or name not in self._positions]
    for name, row in self._events.items():
        if name in waiting:
            place = waiting.index(name)
            rows.update((key, self._live[key]) for key in waiting[:place] if key not in self._events)
            del waiting[:place + 1]
        rows[name] = self._live.get(name, row)
    rows.update((key, self._live[key]) for key in waiting if key not in self._events)
    return _mark_empty(self, rows)


def _place_live(self, shown):
    """The cursor of a live-only row is the place of the first saved row after it, or else the end of the file."""
    if self._rollout is None:
        return
    place = self._rollout.before.size
    for name in reversed(shown):
        # A saved row that left the newest window is still saved: it keeps its own position.
        if name in self._events or (name in self._positions and name not in self._placed):
            place = self._positions.get(name, place)
        else:
            self._positions[name] = place
            self._positions.move_to_end(name)
            self._placed.add(name)


def _with_live(self, rows, before):
    """The saved rows of a page with the live-only rows that stand before the live-only row `before`, in the merged
    order: the cursor of such a row skips the saved rows after it, so its place in the page must be the right one."""
    following, waiting = {}, {}
    shown = self._shown_rows()
    overlay = shown.keys() - self._events.keys()
    if before not in self._placed and before not in self._events:
        return {name: row for name, row in rows.items() if name not in overlay}
    for name, event in shown.items():
        if name == before:
            break
        if name not in self._events:
            overlay.discard(name)
            if name not in rows:
                waiting[name] = event
        elif waiting:
            following[name], waiting = waiting, {}
    # The rows whose next saved row is older than this page stand first.
    page = {key: event for name, group in following.items() if name not in rows for key, event in group.items()}
    for name, row in rows.items():
        page.update(following.get(name, {}))
        if name not in overlay:
            page[name] = row
    page.update(waiting)
    return page


def _saved_page(self, status, before=None):
    if status == "systemError":  # `_join_turn` gives the word of Codex itself when the answer fails during the join.
        status = "idle"
    if status not in ("idle", "active"):
        self._disconnect()
        raise RuntimeError("The registered Codex thread is not loaded")
    if before is not None and before not in self._positions:
        raise ValueError("Invalid history position")
    if self._thread_path is None:
        return None, False, status
    # A page publishes no control and no newest row, so it does not discard a refresh, and a refresh not a page.
    if before is None:
        self._revision += 1

    def identity():
        return self._revision, self._generation, self.thread_id, self._thread_path, self._ws

    captured = identity()
    reader = Rollout(self._thread_path, self.thread_id)
    previous, cursor, known = self._rollout, self._positions.get(before), set(self.generated)
    judged = self._made_places.copy()
    self._lock.release()
    try:
        with self.read_unlocked():
            try:
                result = reader.read(self._root, self._file_owner, previous, cursor, known, judged)
            except (OSError, ValueError, RecursionError, TypeError, KeyError):
                result = False
    finally:
        self._lock.acquire()
    checked = slice(0 if before is None else 1, None)  # A page leaves the revision out.
    if captured[checked] != identity()[checked]:
        raise Superseded()
    if result is False:
        self._disconnect()
        raise RuntimeError("Codex history unavailable")
    status = self._status()
    # Notifications processed by this final call are current. A connection or path change is not.
    if captured[1:] != identity()[1:] or status not in ("idle", "active"):
        raise Superseded()
    if result is None:
        if before is not None:
            raise ValueError("Unsupported Codex history")
        return None, True, status
    rows, earlier, positions = result
    page_rows = self._with_live(rows, before) if before is not None else None
    if (earlier is not None and page_rows is not None and earlier in rows
            and (earlier not in page_rows or earlier in self._placed)):
        # The scan can advance even when a row already shown in the live view is its oldest result.
        position = positions[earlier]
        earlier = secrets.token_hex(16)
        positions[earlier] = position
    if before is None or self._rollout is previous:  # A late page never replaces what a newer refresh read.
        self._rollout = reader
    if before is None or self._rollout is reader:
        made = self._keep_made(reader.images, reader.thread)
        for name in reader.images.keys() - made.keys():
            self.generated.pop(name, None)
        self.generated.update(made)
        self._made_places.update(reader.judged)
    for name, position in positions.items():
        if before is not None and name in self._placed:
            self._found_positions[name] = position
            continue
        self._positions[name] = position
        self._positions.move_to_end(name)
        self._placed.discard(name)
    if before is None:
        for name, position in self._found_positions.items():
            if name in self._placed:
                self._positions[name] = position
                self._placed.remove(name)
        self._found_positions.clear()
    while len(self._positions) > 8192:
        self._placed.discard(self._positions.popitem(last=False)[0])
    for name, row in rows.items():
        if name in reader.evidence:
            self.picture_evidence[name] = reader.evidence[name]
        if name in self._received:
            row.update(timestamp=self._received[name], time_source="received")
        transcript_diff = self._diffs.get((row.get("turn_id"), name))
        if transcript_diff:
            row.update(transcript_diff)
    if before is not None:
        from .codex_adapter_parts import display_events
        return {"events": display_events(_mark_empty(self, page_rows), self._turn_times), "earlier": earlier}
    self._events = rows
    return earlier, False, status


@contextmanager
def unlocked(lock):
    """A direct adapter call can also run without the surrounding Session lock."""
    depth = getattr(lock.holds, "depth", 0)
    for _ in range(depth):
        lock.release()
    try:
        yield
    finally:
        for _ in range(depth):
            lock.acquire()
