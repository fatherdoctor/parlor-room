"""Turn-scoped Codex subscriptions and one-time approval replies."""

import time
import uuid
from copy import deepcopy
from typing import NamedTuple

from .masking import mask_text
from .messages import MAX_TEXT, approval_field
from .snapshot import Approval, DecisionRefused
from .transcript_more import MAX_ANSWERED_LINES, MAX_ANSWERED_TEXT, MAX_SHORT, PERMISSION_CHOICES


class Request(NamedTuple):
    request: int | str
    item: str
    turn: str
    card: Approval | None  # Additional permissions wait in the terminal.


def _unsubscribe(self, deadline=None):
    if self._joined is None:
        return
    thread, self._joined = self._joined[0], None
    try:
        self._call("thread/unsubscribe", {"threadId": thread}, deadline=deadline)
    except RuntimeError:
        # Closing the peer also releases a subscription whose removal was refused.
        self._disconnect()
        raise


def _join_turn(self, status, deadline):
    turn = self._active_turn() if status == "active" and self.allow_approvals else None
    if not turn or self._joined is not None:
        return status
    self._joined = (self.thread_id, turn["id"])
    try:
        result = self._call("thread/resume", {"threadId": self.thread_id, "excludeTurns": True},
                            deadline=deadline)
        thread = result.get("thread", {})
        if not isinstance(thread, dict) or thread.get("id", self.thread_id) != self.thread_id:
            raise RuntimeError("Unexpected Codex conversation")
        state = thread.get("status")
        if isinstance(state, dict) and state.get("type") != "active":
            self._turn_id = None
            self._pending.clear()
            self._changes.clear()
            self._unsubscribe(deadline)
            return state.get("type")
        if self._turn_id != turn["id"]:
            self._unsubscribe(deadline)
            return self._live_status or "idle"
        # The owner could have left between the first read and the resume.
        return self._status(deadline=deadline)
    except RuntimeError:
        self._disconnect()
        raise


def _approval_card(self, method, params):
    if any(params.get(key) for key in ("grantRoot", "networkApprovalContext", "proposedNetworkPolicyAmendments")):
        return None
    if method == "item/commandExecution/requestApproval":
        allowed = params.get("availableDecisions")
        if allowed is not None and (not isinstance(allowed, list)
                                    or "accept" not in allowed or "decline" not in allowed):
            return None
        command = approval_field(params.get("command"), 2048)
        cwd = approval_field(params.get("cwd"), 512)
        if not command or not cwd:
            return None
        summary = "Codex wants to run a command."
        parts = [{"name": "Command", "text": mask_text(command)}, {"name": "Folder", "text": mask_text(cwd)}]
    else:
        detail = self._changes.get((params["turnId"], params["itemId"]))
        if not detail:
            return None
        summary = "Codex wants to change files."
        parts = [{"name": "Change", "text": mask_text(detail)}]
    if sum(len(part["text"]) for part in parts) > MAX_TEXT:
        return None
    return {"id": uuid.uuid4().hex, "summary": summary, "choices": PERMISSION_CHOICES, "parts": parts}


def _ask(self, message, params):
    self._asks += 1
    item, turn, request = params.get("itemId"), params.get("turnId"), message.get("id")
    if (not self.allow_approvals or not isinstance(item, str) or not item
            or not isinstance(turn, str) or not turn or turn == self._ended
            or self._turn_id not in (None, turn) or type(request) not in (int, str)
            or request in self._resolved or len(self._pending) >= 32
            or any(row.request == request for row in self._pending.values())):
        return
    # A request can precede the read reply that names its turn. Only that turn's cards are published.
    if params.get("additionalPermissions") is not None:
        self._pending[uuid.uuid4().hex] = Request(request, item, turn, None)
    elif card := _approval_card(self, message["method"], params):
        self._pending[card["id"]] = Request(request, item, turn, card)


def _answer(self, card, word, by=None):
    whole = card["parts"][0]["text"]
    short = whole.splitlines()[0]
    if short != whole or len(short) > MAX_SHORT:
        short = short[:MAX_SHORT - 1] + "…"
    line = {key: card[key] for key in ("id", "summary", "parts")}
    line.update(word=word, short=short, at=int(time.time()))
    if by is not None:
        line["by"] = by
    self._answered.append(line)
    while (len(self._answered) > MAX_ANSWERED_LINES
           or sum(len(part["text"]) for row in self._answered for part in row["parts"]) > MAX_ANSWERED_TEXT):
        self._answered.pop(0)


def _resolve(self, request):
    if type(request) not in (int, str):
        return
    self._resolved.append(request)
    for key, row in self._pending.items():
        if row.request == request:
            del self._pending[key]
            if row.card and key in self._offered:
                _answer(self, row.card, "terminal")
            break


def _approval_rows(self, result, turn):
    self._offered.intersection_update(self._pending)
    for key, row in self._pending.items():
        if turn and row.turn == turn["id"] and self._joined == (self.thread_id, row.turn):
            if row.card:
                self._offered.add(key)
                result["pending"].append(deepcopy(row.card))
            else:
                # The page knows these exact words (web/composer/ui-composer.js). Another text stays in a tooltip.
                result["status"] = "Respond to the dialog in the terminal."
    result["answered"] = deepcopy(self._answered)


def decide(self, approval_id, decision, values=None, by=None):
    if values or not isinstance(approval_id, str) or decision not in ("allow", "accept", "deny", "decline"):
        raise ValueError("Invalid decision")
    accept = decision in ("allow", "accept")
    with self._lock:
        if not self.allow_approvals or approval_id not in self._offered or approval_id not in self._pending:
            raise DecisionRefused("closed")
        try:
            status = self._status()
        except RuntimeError as exc:
            raise DecisionRefused("closed") from exc
        row = self._pending.get(approval_id)
        if (status != "active" or not row or not row.card or row.turn != self._current_turn()
                or self._joined != (self.thread_id, row.turn)):
            raise DecisionRefused("closed")
        del self._pending[approval_id]
        self._revision += 1
        self._resolved.append(row.request)
        try:
            self._ws.send({"id": row.request, "result": {"decision": "accept" if accept else "decline"}})
        except OSError as exc:
            _answer(self, row.card, "unsure", by)
            self._disconnect()
            raise DecisionRefused("unsure") from exc
        _answer(self, row.card, "allowed" if accept else "denied", by)


def _select_requests(self, turn):
    self._pending = {key: row for key, row in self._pending.items() if row.turn == turn}
    for key in list(self._changes):
        if key[0] != turn:
            del self._changes[key]
