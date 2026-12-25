"""The owner-side wake endpoint, run by each member's owner as its own process (design section 4.4).

    python3 -m parlor_room.room.wake_owner WAKE_CONFIG

It answers two requests and nothing else: the wake, `{"type": "wake", "id": "<32 hex>", "cause": "operator" or "auto"}`,
and the question `{"type": "status", "id": "<32 hex>"}`, which only looks (`WakeGate.wake_status`). A
request holds no text: the one line a wake types is `wake_paste.WAKE_LINE`, with a random number behind it when it is
the first message of a session. The endpoint has its own handler, so it never passes a `send` with its text to a
gate, and the gate subclasses refuse `send` whoever calls it.

**A session at work** (room design "rooms from the page", section 6). The answer `busy` of a Claude session holds
`"turn": true` when the cause is the operator's, the owner's member file pins a local room, and the screen shows a
composer that is open while the turn runs. The room may then ask a second time, in the same attempt, with the key
`"turn": true` in the request; no other request has a fourth key. The endpoint takes the key only with the cause
`operator` and only when `honors_operator()` is true; else the request is a plain wake, which types into an idle
session only. A Gemini or Antigravity session never offers the turn and never takes the key. A room from before
ignores the key of the answer, and an endpoint from before is never sent the key of the request.

This file keeps the request, the peer check, the wake switch, the pinned transcript, `wake()` under `input_lock`
and the answers. The limits are `wake_stamp`, the idle check and the 5-step paste are `wake_paste`, and the watch
that sends the `idle` note is `wake_watch`; each is used through its calls of design section 4.7.
"""

import argparse
import json
import math
import os
import re
import socketserver
import stat
import sys
import threading
import time
from pathlib import Path

from .. import private
from ..audit import audit
from ..claude_terminal import ClaudeGate
from ..gemini_terminal import GeminiGate
from ..local_socket import clear_socket, peer_uid, unix_server
from ..messages import MAX_JSON, MessageError, validate_message
from ..site_config import session_id
from ..terminal_owner import NONE, read_registration
from ..transcript import new_place
from . import cli, wake_first, wake_paste, wake_stamp, wake_watch
from .wake_paste import WAKE_LINE


CLOCK = time.time

CAUSES = ("operator", "auto")
# The one key more that a request can hold, and only with the value true.
TURN_FIELD = "turn"
# The keys of the question `status`, which can hold no other.
STATUS_KEYS = {"type", "id"}
# The refusals after which nothing was typed. `unconfirmed` is the one other word of an answer.
CLEAN = ("off", "busy", "unknown", "unavailable", "floor")
# The words of the screen check that mean "not now": design section 4.4, the idle check and step 3 of the paste.
BUSY_WORDS = ("stale", "draft", "dialog")
# The wait of a `floor` answer whose stamp named none: the shortest rule of the stamp file.
FLOOR_SECONDS = 10
# The pin after another process was found and its file was gone again: no file has this identity.
NO_FILE = (-1, -1)


class Held:
    """What `lock()` gives the thread that already holds `input_lock` inside `wake()`. It releases nothing."""

    def __enter__(self):
        return self

    def __exit__(self, *error):
        return False

    def close(self):
        pass


class WakeGate:
    """What the two provider subclasses share. It stands before the provider gate in each of them."""

    # Whether the fixed line may go into a running turn. Only a provider whose screens were tried says yes.
    turn_wakes = False
    # The switch as the question `status` reads it: a function that only looks and gives True or False. A helper whose
    # switch is a function sets it. With None the enable file is read, and a switch function is not called.
    look_switch = None

    def __init__(self, config, wake):
        super().__init__(config)
        try:
            validate_message(WAKE_LINE, multiline=False)
        except MessageError as error:
            raise ValueError("The wake line must be one plain line") from error
        if len(WAKE_LINE) > 60:
            raise ValueError("The wake line must be at most 60 characters")
        # The wake switch as a function, or None for the enable file. Only the helper of an agent gives one.
        self.switch = getattr(wake, "switch", None)
        if self.switch is not None and not callable(self.switch):
            raise ValueError("The wake switch is a function or the enable file")
        self.stamp_file = wake.stamp_file
        self.member_file = wake.member_file
        self.member = wake.member
        self.limits = wake.limits
        self.holder = None
        self.offer = False  # the last attempt found a composer that is open in a turn, and may say so
        self.turn_open = False  # what `wake_paste.paste` noted of its last look
        self.watch = None
        self.watch_fd = None
        self.first = None  # the note of the first wake; only a Claude session has one
        self.told = False
        self.transcript_identity = self.pin()
        if self.provider == "claude":
            self.first = wake_first.FirstNote(wake.registration, self.stamp_file, self.transcript)
            self.transcript_identity = self.proven_at_start()
        elif self.transcript_identity is None:
            raise ValueError("The registered transcript must be a regular file of the owner")

    # The switch

    def enabled(self):
        """The wake switch: the enable file, or the function of the helper. The function is asked at each call, at
        the start of an attempt and at each look of the paste, and only the answer True means yes."""
        if self.switch is None:
            return super().enabled()
        return self.switch() is True

    def look_enabled(self):
        """The wake switch without a side effect: True, False, or None when nobody can say."""
        if self.look_switch is not None:
            try:
                answer = self.look_switch()
            except Exception:  # Whatever failed, the question still gets its answer.
                return None
            return answer if answer is True or answer is False else None
        # The switch function of a helper can write a rule and a record, so a question never calls it.
        return super().enabled() if self.switch is None else None

    # The question

    def wake_status(self):
        """The answer to `status`, without its `id`: whether a wake could be tried now, and else one word. It only
        looks: no lock, no stamp, no search, no key and no record."""
        enabled = self.look_enabled()
        if self.away is not None:
            reason = self.away
        elif enabled is False:
            reason = "off"
        elif enabled is None or not self.owner_current() or not self.transcript_fits():
            reason = "unavailable"
        else:
            reason = None
        return {"up": True, "available": reason is None, "reason": reason}

    # No arbitrary text

    def send(self, request, uid):
        """A wake endpoint types the fixed line only. No request and no caller reaches the text path."""
        return False

    def inspect_for_wake(self):
        return wake_paste.inspect_for_wake(self)

    def paste(self, take_stamp, give_back_stamp):
        """The 5-step paste of the fixed line. It replaces `Gate.paste`, which takes any text."""
        return wake_paste.paste(self, take_stamp, give_back_stamp)

    def paste_turn(self, take_stamp, give_back_stamp):
        """The same 5 steps for a session at work. It types the same fixed line and takes no text either."""
        return wake_paste.paste_turn(self, take_stamp, give_back_stamp)

    # The transcript

    def transcript_file(self):
        """An open descriptor of the registered transcript and its `(st_dev, st_ino)`, or `(None, None)`."""
        try:
            fd = os.open(self.transcript, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            return None, None
        try:
            info = os.fstat(fd)
            if stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and info.st_nlink > 0:
                return fd, (info.st_dev, info.st_ino)
        except OSError:
            pass
        os.close(fd)
        return None, None

    def pin(self):
        fd, identity = self.transcript_file()
        if fd is not None:
            os.close(fd)
        return identity

    def open_pinned(self):
        """A descriptor of the transcript while it is still the pinned file, else None."""
        fd, identity = self.transcript_file()
        if fd is None:
            return None
        if self.transcript_identity is None or identity != self.transcript_identity:
            os.close(fd)
            return None
        return fd

    def proven_at_start(self):
        """The pin at the start of a Claude endpoint. A registration that had no file yet gets none for a file that no
        wake of the endpoint made (`wake_first`): every wake is then `unavailable`, and the log says what to do."""
        fd, identity = self.transcript_file()
        if fd is None:
            self.transcript_identity = None
            if not self.no_file_yet():
                raise ValueError("The registered transcript must be a regular file of the owner")
            note = self.first.read()
            if note is not None and note["state"] == "proven":
                return NO_FILE  # It was there and is gone, so this is no new conversation.
            self.first.write("open")
            return None
        try:
            return self.first.pin(fd, identity, self.transcript.stem)
        finally:
            os.close(fd)

    def tell_unproven(self):
        """Say once in the log why the wakes are refused and what the person can do."""
        if not self.told:
            self.told = True
            print(f"parlor-room: {wake_first.UNPROVEN}", file=sys.stderr, flush=True)

    def no_file_yet(self):
        """True for a Claude session that has said nothing yet: Claude Code makes the file with the first message.

        `transcript_identity` is None only while no file was proven, so a pinned file that is gone is not a new one. With
        no file, whose terminal it is rests on the process alone: `owner_current` finds the registered process,
        with its start time, in front of the registered pane, and `ClaudeGate.rediscover` takes no other one.
        """
        return (self.provider == "claude" and self.transcript_identity is None
                and not os.path.lexists(self.transcript) and new_place(self.transcript, os.geteuid()))

    def open_first(self):
        """The file that came where there was none, open at its first byte and not pinned: `wake_paste.FirstFile`
        looks in it for the row of its own attempt. None when there is no file, when it is no plain file of the owner
        or when a part of its path is a link."""
        if self.provider != "claude" or self.transcript_identity is not None:
            return None
        fd, _ = self.transcript_file()
        if fd is not None and not new_place(self.transcript, os.geteuid()):
            os.close(fd)
            return None
        return fd

    def pin_first(self, fd, number):
        """Pin the first file, in which the row of this attempt was found, and keep the proof on disk. False when
        another file is at the path by now, when the registered process is no longer in front of the pane, or when the
        proof cannot be written."""
        info = os.fstat(fd)
        identity = self.pin()
        if (self.transcript_identity is not None or identity != (info.st_dev, info.st_ino)
                or not self.owner_current()):
            return False
        self.first.about["transcript"] = str(self.transcript)  # `follow` may have moved the gate.
        self.first.write("proven", number=number, session=self.transcript.stem, file=list(identity))
        self.transcript_identity = identity
        return True

    def transcript_fits(self):
        """True while the transcript is the pinned file, or while the first message has yet to make it."""
        fd = self.open_pinned()
        if fd is None:
            return self.no_file_yet()
        os.close(fd)
        return True

    def transcript_ready(self):
        """`transcript_fits` for a wake, which says in the log why it is refused. A first file that no wake of this
        endpoint made is not proven: it waits for `follow` or for a new registration."""
        if self.transcript_fits():
            return True
        if self.transcript_identity is None and os.path.lexists(self.transcript):
            self.tell_unproven()
        return False

    def rediscover(self):
        if self.transcript_identity is None:
            # No file is proven, so nothing says that another process goes on with this conversation.
            return False
        found = super().rediscover()
        if found:
            # `search` did this already for the process that it took. A second time changes nothing.
            self.pin_again()
        return found

    def search_guard(self):
        """The rule of `rediscover` on the path of `search`, for a helper that asks for the word."""
        # No file is proven, so nothing says that another process goes on with this conversation.
        return super().search_guard() or (NONE if self.transcript_identity is None else None)

    def relinked(self):
        super().relinked()
        self.pin_again()

    def pin_again(self):
        if not (self.first is not None and self.first.read() is not None):
            # A file with a note stays the one of the note, whatever process goes on with it. Beside the first file and
            # `follow`, this is the only place where the pin changes after the start.
            self.transcript_identity = self.pin() or NO_FILE

    # The lock

    def lock(self):
        if self.holder is not None and self.holder == threading.get_ident():
            return Held()
        return super().lock()

    # The wake

    def honors_operator(self):
        """`operator` counts only when the owner's member file pins a local room."""
        if self.member_file is None:
            return False
        try:
            member = read_registration(self.member_file)
        except (OSError, ValueError, RecursionError):
            return False
        return isinstance(member, dict) and member.get("kind") == "local"

    def wake(self, cause, turn=False):
        """One wake attempt. The answer without its `id`; one `gate_wake` record with the word and no text.

        `turn` is the key of the request: the line may go into a running turn. The answer `busy` of a plain
        attempt holds `"turn": true` when such a second request could be taken now.
        """
        self.offer = False
        try:
            reason, retry_after = self.attempt(cause, turn)
        except Exception:  # Whatever failed, the terminal may hold the line: never a clean "no".
            reason, retry_after = "unconfirmed", None
        audit("gate_wake", reason)
        if reason == "accepted":
            self.end_watch()
            return {"accepted": True}
        if reason == "busy":
            self.begin_watch()
        reply = {"accepted": False, "reason": reason}
        if reason == "floor":
            reply["retry_after"] = retry_after
        if reason == "busy" and self.offer is True:
            reply["turn"] = True
        return reply

    def attempt(self, cause, turn=False):
        if not self.enabled():
            return "off", None
        try:
            held = super().lock()
        except BlockingIOError:
            # A browser send or another wake holds `input_lock`: the loser is refused, not queued.
            return "busy", None
        except OSError:
            return "unavailable", None
        with held:
            self.holder = threading.get_ident()
            try:
                return self.attempt_locked(cause, turn)
            finally:
                self.holder = None

    def attempt_locked(self, cause, turn=False):
        if not self.owner_current() and not self.rediscover():
            return "unavailable", None
        # A relink on trial: the record of the process is asked again, and a no takes the relink back.
        if not self.proven():
            return "unavailable", None
        if not self.transcript_ready():
            return "unavailable", None
        cause = "operator" if cause == "operator" and self.honors_operator() else "auto"
        # The running turn is for the operator's own message alone. With any other cause the key of the request
        # counts for nothing, and the wake is the plain one: it types into an idle session only. So does the one
        # input of a trial: a line in the queue of a turn has no record yet.
        on_trial = self.trial.word is not None
        may_turn = cause == "operator" and self.turn_wakes is True and not on_trial
        in_turn = turn is True and may_turn
        taken = []

        def take_stamp():
            try:
                found = wake_stamp.take(self.stamp_file, cause, "live", self.limits, CLOCK())
            except (OSError, RuntimeError, ValueError):
                found = None
            if not isinstance(found, wake_stamp.Taken):
                found = wake_stamp.Taken(False, "unavailable")
            taken.append(found)
            if found.allowed is True:
                # The paste is the next step.
                self.before_paste()
            return found

        def give_back_stamp(line):
            try:
                wake_stamp.give_back(self.stamp_file, line)
            except (OSError, RuntimeError, ValueError):
                # The place stays used: one wake fewer, never one more.
                audit("wake_stamp", "give_back_failed")

        self.turn_open = False
        try:
            pasted = (self.paste_turn if in_turn else self.paste)(take_stamp, give_back_stamp)
        except Exception:  # The paste may have typed before it failed.
            self.trial_over(False)
            return "unconfirmed", None
        if isinstance(pasted, wake_paste.Pasted) and pasted.result == "refused":
            self.nothing_pasted()
        self.trial_over(isinstance(pasted, wake_paste.Pasted) and pasted.result == "accepted")
        reason, wait = self.answer(pasted, taken[-1] if taken else None)
        # Only a plain attempt offers the turn, and only when its own look found the open composer.
        self.offer = reason == "busy" and may_turn and not in_turn and not taken and self.turn_open is True
        return reason, wait

    @staticmethod
    def answer(pasted, taken):
        """The word of one paste result, and the wait of a `floor`."""
        if not isinstance(pasted, wake_paste.Pasted):
            return "unconfirmed", None
        if pasted.result == "accepted":
            return "accepted", None
        if pasted.result != "refused":
            return "unconfirmed", None
        reason = pasted.reason
        wait = None
        if taken is not None and not taken.allowed:
            # The stamp said no, so nothing was typed: its own word stands.
            reason = taken.reason if taken.reason in ("floor", "unavailable") else "unavailable"
            wait = taken.retry_after
        elif reason in BUSY_WORDS:
            reason = "busy"
        elif reason not in CLEAN:
            reason = "unknown"
        if reason != "floor":
            return reason, None
        if type(wait) not in (int, float) or not math.isfinite(wait) or wait < 0:
            wait = FLOOR_SECONDS
        return "floor", wait

    # The idle note

    def begin_watch(self):
        """After a `busy` answer: watch until the session is idle, then send one `idle` note."""
        self.end_watch()
        if self.member_file is None:
            return
        fd = self.open_pinned()
        if fd is None:
            return
        try:
            watch = wake_watch.Watch(fd, self.idle_now, self.signal_idle)
            watch.start()
        except (OSError, RuntimeError, ValueError):
            os.close(fd)
            audit("wake_watch", "failed")
            return
        self.watch, self.watch_fd = watch, fd

    def end_watch(self):
        watch, fd = self.watch, self.watch_fd
        self.watch = self.watch_fd = None
        if watch is not None:
            try:
                watch.stop()
            except (OSError, RuntimeError, ValueError):
                audit("wake_watch", "failed")
        if fd is not None:
            os.close(fd)

    def idle_now(self):
        """The watch's question. It types nothing, and it gives way to a send or a wake that holds the lock."""
        try:
            held = self.lock()
        except OSError:
            return False
        with held:
            try:
                found = self.inspect_for_wake()
            except Exception:  # A look that failed is "not idle"; the room's own looks are the fallback.
                return False
        return isinstance(found, tuple)

    def signal_idle(self):
        """One `idle` note on the member socket. It holds no text, and a note that fails is not repeated. The endpoint is no
        child of the session, so with a member file that several agents share it has to say whose session this is."""
        try:
            file = cli.load_member(self.member_file, shared=True)
            member = self.member or file.id
            cli.call(file, "idle", **({} if member is None else {"member": member}))
        except Exception:  # A refusal or no answer.
            audit("wake_idle", "failed")
            return
        audit("wake_idle", "sent")

    # The socket

    def serve(self):
        clear_socket(self.endpoint)
        with unix_server(self.endpoint, WakeHandler) as server:
            server.gate = self
            try:
                server.serve_forever()
            finally:
                self.end_watch()
                self.endpoint.unlink(missing_ok=True)


class ClaudeWakeGate(WakeGate, ClaudeGate):
    """The wake endpoint of one registered Claude session."""

    # Tried with Claude Code 2.1.355: docs/designs/send-during-a-turn.md, the result of try T3.
    turn_wakes = True


class GeminiWakeGate(WakeGate, GeminiGate):
    """The wake endpoint of one registered Gemini or Antigravity session. It wakes an idle session only: for
    Antigravity the paste went into the box during a turn, but Enter and the receipt were not tried."""


class WakeHandler(socketserver.BaseRequestHandler):
    """One request, one answer. Only the exact wake request and the exact question `status` reach the gate."""

    KEYS = {"type", "id", "cause"}

    def handle(self):
        self.request.settimeout(0.5)
        gate = self.server.gate
        try:
            uid = peer_uid(self.request)
        except OSError:
            uid = None
        if uid is None or uid != gate.caller_uid:
            audit("gate_request", "peer_refused")
            return
        request = self.read()
        if request is None:
            audit("gate_request", "invalid")
            reply = {"id": None, "accepted": False}
        elif request["type"] == "status":
            reply = {"id": request["id"], **gate.wake_status()}
        elif TURN_FIELD in request:
            reply = {"id": request["id"], **gate.wake(request["cause"], turn=True)}
        else:
            reply = {"id": request["id"], **gate.wake(request["cause"])}
        try:
            self.request.sendall(json.dumps(reply).encode() + b"\n")
        except OSError:
            pass

    def read(self):
        """The request when it is exactly a wake request or exactly a question `status`, else None."""
        try:
            with self.request.makefile("rb") as stream:
                line = stream.readline(MAX_JSON + 1)
            if len(line) > MAX_JSON or not line.endswith(b"\n"):
                return None
            request = json.loads(line)
        except (OSError, ValueError, RecursionError):
            return None
        if not isinstance(request, dict):
            return None
        question = set(request) == STATUS_KEYS
        if not question and set(request) - {TURN_FIELD} != self.KEYS:
            return None
        if TURN_FIELD in request and request[TURN_FIELD] is not True:
            return None
        kind, request_id = request["type"], request["id"]
        if not isinstance(kind, str) or kind != ("status" if question else "wake"):
            return None
        if not isinstance(request_id, str) or not re.fullmatch(r"[a-f0-9]{32}", request_id):
            return None
        if question:
            return request
        cause = request["cause"]
        if not isinstance(cause, str) or cause not in CAUSES:
            return None
        return request


class WakeConfig:
    """The endpoint's own file (`WAKE_CONFIG`, design section 4.7)."""

    NEEDED = ("registration", "wake_socket", "caller_uid", "enable_file", "stamp_file")
    OPTIONAL = {"member_file": None, "operator_wakes_per_hour": 120, "member": None}
    GATES = {"claude": ClaudeWakeGate, "gemini": GeminiWakeGate}

    def __init__(self, raw):
        if (not isinstance(raw, dict) or any(key not in raw for key in self.NEEDED)
                or set(raw) - set(self.NEEDED) - set(self.OPTIONAL)):
            raise ValueError("The wake file holds its own keys and no other")
        values = {**self.OPTIONAL, **raw}
        paths = [values[key] for key in ("registration", "wake_socket", "enable_file", "stamp_file")]
        if values["member_file"] is not None:
            paths.append(values["member_file"])
        if any(not isinstance(path, str) or not Path(path).is_absolute() for path in paths):
            raise ValueError("Each path of the wake file must be absolute")
        if len(set(paths)) != len(paths):
            raise ValueError("Each path of the wake file names its own file")
        hourly = values["operator_wakes_per_hour"]
        if type(values["caller_uid"]) is not int or values["caller_uid"] <= 0:
            raise ValueError("The caller of the wake endpoint must be an unprivileged account")
        if type(hourly) is not int or not 1 <= hourly <= 336:
            raise ValueError("The operator wakes of an hour must be 1 to 336")
        if values["member"] is not None:
            session_id(values["member"])
        self.registration = values["registration"]
        self.wake_socket = values["wake_socket"]
        self.caller_uid = values["caller_uid"]
        self.enable_file = values["enable_file"]
        self.stamp_file = values["stamp_file"]
        self.member_file = values["member_file"]
        self.member = values["member"]
        self.limits = wake_stamp.Limits(operator_per_hour=hourly)
        self.switch = None  # no key of the file: `gate` takes it from the helper

    @classmethod
    def read(cls, path):
        return cls(read_registration(path))

    @staticmethod
    def same(first, second):
        if not isinstance(first, str) or not isinstance(second, str):
            return False
        if os.path.abspath(first) == os.path.abspath(second):
            return True
        try:
            return os.path.samefile(first, second)
        except OSError:
            return False

    def gate(self, switch=None):
        """The gate of the session's own registration, with the wake socket and the wake switch in place of the
        send socket and the send switch. It keeps the session's `input_lock`. With `switch`, a function with no
        argument, the gate asks that function and never reads the enable file."""
        if switch is not None and not callable(switch):
            raise ValueError("The wake switch is a function or the enable file")
        self.switch = switch
        registration = read_registration(self.registration)
        if not isinstance(registration, dict) or not isinstance(registration.get("automatic"), dict):
            raise ValueError("The wake file must name the owner registration of one session")
        kind = self.GATES.get(registration.get("provider"))
        if kind is None:
            raise ValueError("A wake endpoint serves one Claude or Gemini session")
        if self.same(registration["automatic"].get("enable_file"), self.enable_file):
            raise ValueError("The wake switch must be its own file, not the send switch of the session")
        if self.same(registration.get("gate_socket"), self.wake_socket):
            raise ValueError("The wake socket must be its own socket, not the send socket of the session")
        if not private.folder(os.lstat(Path(self.stamp_file).parent)):
            raise ValueError("The stamp file must lie in an owner-only folder")
        config = {**registration, "gate_socket": self.wake_socket, "caller_uid": self.caller_uid,
                  "automatic": {**registration["automatic"], "enable_file": self.enable_file}}
        return kind(config, self)


def main(argv=None):
    """Start the endpoint of one session from its `WAKE_CONFIG`."""
    parser = argparse.ArgumentParser(prog="python3 -m parlor_room.room.wake_owner",
                                     description="The owner-side wake endpoint of one room member.")
    parser.add_argument("wake_config", metavar="WAKE_CONFIG", type=Path)
    args = parser.parse_args(argv)
    try:
        gate = WakeConfig.read(args.wake_config).gate()
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise SystemExit(f"parlor-room: the wake endpoint does not start: {error}") from error
    if not gate.owner_current() and not gate.rediscover():
        raise SystemExit("The registered owner session moved")
    if gate.transcript_identity is None and not gate.no_file_yet():
        gate.tell_unproven()
    gate.serve()


if __name__ == "__main__":
    main()
