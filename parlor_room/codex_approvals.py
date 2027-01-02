"""Turn-scoped Codex subscriptions, the cards of its requests, and one reply to each."""

import json
import re
import time
import uuid
from copy import deepcopy
from typing import NamedTuple
from urllib.parse import urlsplit

from .codex_adapter_parts import APPROVALS, ELICITATION, USER_INPUT
from .masking import mask_text
from .messages import MAX_TEXT, approval_field
from .questions import (ANSWER_CHOICES, DECLINE_CHOICES, MAX_NAME, QUESTION_CHOICES, _check_answer, _is_text,
                        entry_problem, question_text_clean)
from .snapshot import Approval, DecisionRefused
from .transcript_more import (MAX_ANSWERED_LINES, MAX_ANSWERED_TEXT, MAX_SHORT, PERMISSION_CHOICES, PERMISSION_WORDS,
                              QUESTION_WORDS)

MAX_CARDS = 32  # With this many requests open, a further one gets no card.
MAX_OPEN = 64  # The open requests that are remembered, with a card or without one.


class Request(NamedTuple):
    request: int | str
    item: str
    turn: str
    card: Approval | None  # None: the request waits in the terminal, and the page only says so.
    method: str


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
    if (not isinstance(params.get("itemId"), str) or not params["itemId"]
            or params.get("additionalPermissions") is not None
            or any(params.get(key) for key in ("grantRoot", "networkApprovalContext",
                                               "proposedNetworkPolicyAmendments"))):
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
    return {"summary": summary, "choices": PERMISSION_CHOICES, "parts": parts}


# The two patterns, `_is_tool_question` and `_looks_like_codex_form` are copied from approvals_parts.py.
# `_schema_options`, `_schema_field`, `_form_fields` and `_shown_link` are adapted from its `_question_options`,
# `_question_field`, `_question_fields` and `_question_link`. The conditions of `_elicitation_card` and `_whole` are
# adapted from `_hold_question` in approvals.py.
# Source: https://github.com/fatherdoctor/ha_codex, codex-cli-worker/approvals.py and approvals_parts.py
# Revision: branch release/0.8. The commits, the ranges and the changes: notices/questions.txt.
# License: MIT. Both copyright lines and the license text: notices/questions.txt.

_TOOL_QUESTION = re.compile(r'Allow the ([A-Za-z0-9_-]{1,64}) MCP server to run tool "([A-Za-z0-9_-]{1,64})"\?')
_APP_TOOL_QUESTION = re.compile(r'Allow .{1,64} to run tool "([A-Za-z0-9_.-]{1,128})"\?')


def _is_tool_question(params):
    """True when this is Codex's own form before a tool call, not a question that a tool server asks."""
    meta = params.get("_meta")
    return params.get("mode") == "form" and isinstance(meta, dict) and meta.get("codex_approval_kind") == "mcp_tool_call"


def _looks_like_codex_form(params):
    """True when Codex itself may have made this form: an accept could then allow something the card cannot name."""
    meta = params.get("_meta")
    if meta is not None and (not isinstance(meta, dict) or "codex_approval_kind" in meta or "tool_params" in meta):
        return True
    text = " ".join(str(params.get("message") or "").split())
    return bool(_TOOL_QUESTION.search(text) or _APP_TOOL_QUESTION.search(text))


def _schema_options(schema):
    """The options of a choice in one of its three forms, or None. `entry_problem` checks each text."""
    if "oneOf" in schema:
        rows = schema["oneOf"]
        if not isinstance(rows, list) or not all(
                isinstance(row, dict) and set(row) == {"const", "title"} for row in rows):
            return None
        return [{"value": row["const"], "label": row["title"]} for row in rows]
    values = schema["enum"]
    labels = values if schema.get("enumNames") is None else schema["enumNames"]
    if not isinstance(values, list) or not isinstance(labels, list) or len(values) != len(labels):
        return None
    return [{"value": value, "label": label} for value, label in zip(values, labels)]


def _schema_field(name, schema, required):
    """One field of a form, or None for a type or a limit that an answer is not checked against here."""
    kind = schema.get("type") if isinstance(schema, dict) else None
    known = ()
    if kind == "string" and ("enum" in schema or "oneOf" in schema):
        kind, known = "choice", ("oneOf",) if "oneOf" in schema else ("enum", "enumNames")
    elif kind == "string":
        kind = "text"
    elif kind in ("number", "integer"):
        known = ("minimum", "maximum")
    elif kind != "boolean":
        return None
    if set(schema) - {"type", "title", "description", "default", *known}:
        return None
    title = schema.get("title")
    field = {"name": name, "label": name if title in (None, "") else title, "type": kind, "required": required}
    for key, own in (("description", "description"), ("default", "default"), ("minimum", "low"), ("maximum", "high")):
        if schema.get(key) is not None:
            field[own] = schema[key]
    if kind == "choice":
        field["options"] = _schema_options(schema)
    return field


def _form_fields(schema):
    """The fields of a flat form, or None when any part of it is outside the shape that is known here."""
    if (not isinstance(schema, dict) or schema.get("type") != "object"
            or set(schema) - {"$schema", "type", "properties", "required"}):
        return None
    properties, required = schema.get("properties"), schema.get("required")
    required = [] if required is None else required
    if (not isinstance(properties, dict) or not isinstance(required, list)
            or not all(isinstance(name, str) and name in properties for name in required)):
        return None
    fields = [_schema_field(name, field, name in required) for name, field in properties.items()]
    return fields if all(fields) else None


def _shown_link(address):
    """The address with its host, or None when a browser could read another address than the one that is shown."""
    if not isinstance(address, str) or "\\" in address:
        return None
    try:
        parts = urlsplit(address)
        _ = parts.port  # A port that is no number raises ValueError.
    except ValueError:
        return None
    return None if "%" in parts.netloc else {"address": address, "host": parts.hostname}


def _elicitation_card(params):
    """The card of a tool server's question or of Codex's own question before a tool call, or None."""
    server, message, mode = params.get("serverName"), params.get("message"), params.get("mode")
    if not _is_text(server) or len(server) > MAX_NAME:
        return None
    if _is_tool_question(params):
        return _tool_card(params, server)
    if _looks_like_codex_form(params) or not isinstance(message, str) or not message.strip():
        return None
    card = {"summary": f"The tool server {server} asks a question.", "kind": "question",
            "parts": [{"name": "Message", "text": message}]}
    if mode == "form" and (fields := _form_fields(params.get("requestedSchema"))):
        return {**card, "choices": QUESTION_CHOICES, "fields": fields}
    if mode == "url" and (link := _shown_link(params.get("url"))):
        return {**card, "choices": DECLINE_CHOICES, "link": link}
    return None


def _texts(value):
    """Each text inside a card."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, (dict, list)):
        for item in value.values() if isinstance(value, dict) else value:
            yield from _texts(item)


def _whole(card):
    """True when the page can show every text of the card as it came: nothing hidden, invisible or left out."""
    if entry_problem(card) is not None:
        return False
    texts = list(_texts(card))
    if sum(map(len, texts)) > MAX_TEXT:
        return False
    if card.get("kind") == "question":
        return all(mask_text(text) == text and question_text_clean(text, multiline=True) for text in texts)
    return all(mask_text(text) == text and all(char.isprintable() or char in "\n\t" for char in text)
               for text in texts)


# From here on the code is written for this repository again.

def _tool_card(params, server):
    """The permission for one tool call: the tool and all its arguments, or None when one of them is missing."""
    meta, schema = params["_meta"], params.get("requestedSchema")
    tool, arguments = meta.get("tool_name"), meta.get("tool_params")
    # The reply has no values, so a form that asks for one is another question.
    if (not isinstance(schema, dict) or schema.get("properties") != {} or not _is_text(tool)
            or not isinstance(arguments, dict) or not all(map(_is_text, arguments))):
        return None
    parts = [{"name": "Tool", "text": tool}]
    parts += [{"name": name, "text": value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)}
              for name, value in arguments.items()]
    return {"summary": f"Codex wants to use a tool of {server}.", "choices": PERMISSION_CHOICES, "parts": parts}


def _input_card(params):
    """The card of `item/tool/requestUserInput`, or None. Its protocol has no refusal."""
    questions = params.get("questions")
    if not isinstance(questions, list):
        return None
    fields = []
    for question in questions:
        if (not isinstance(question, dict)
                or set(question) - {"id", "header", "question", "isOther", "isSecret", "options"}
                or question.get("isSecret", False) is not False or type(question.get("isOther", False)) is not bool):
            return None
        field = {"name": question.get("id"), "label": question.get("question"), "type": "text", "required": True}
        if question.get("header"):
            field["description"] = question["header"]
        if options := question.get("options"):
            if not isinstance(options, list) or not all(
                    isinstance(option, dict) and "label" in option and not set(option) - {"label", "description"}
                    for option in options):
                return None
            field.update(type="choice", options=[
                {"value": option["label"], "label": option["label"],
                 **({"description": option["description"]} if option.get("description") else {})}
                for option in options])
            if question.get("isOther"):
                field["other"] = True
        fields.append(field)
    return {"summary": "Codex asks a question.", "kind": "question", "choices": ANSWER_CHOICES, "fields": fields}


def _card(self, key, method, params):
    """The whole card of a request, or None when it stays in the terminal."""
    if method in APPROVALS:
        card = _approval_card(self, method, params)
        return card and {"id": key, **card}
    card = (_input_card(params) if method == USER_INPUT else
            _elicitation_card(params) if method == ELICITATION else None)
    if card is None:
        return None
    card = {"id": key, **card}
    return card if _whole(card) else None


def _ask(self, message, params):
    self._asks += 1
    method, item, turn, request = message["method"], params.get("itemId"), params.get("turnId"), message.get("id")
    # Codex cannot always name the turn of a tool server's question. Such a one gets no card, but the terminal waits.
    named = turn is not None
    turn = turn if named else self._turn_id
    if (not self.allow_approvals or not isinstance(turn, str) or not turn or turn == self._ended
            or self._turn_id not in (None, turn) or type(request) not in (int, str) or request in self._resolved):
        return
    # A request without a card can come again with all that its card needs.
    key = next((key for key, row in self._pending.items() if row.request == request), None)
    if self._pending[key].card if key else len(self._pending) >= MAX_OPEN:
        return
    key = key or uuid.uuid4().hex
    # A request can precede the read reply that names its turn. Only that turn's cards are published.
    card = _card(self, key, method, params) if named and len(self._pending) < MAX_CARDS else None
    self._pending[key] = Request(request, item if isinstance(item, str) else "", turn, card, method)


def _answered_parts(card, values):
    """What the line of an answered request shows: the parts of the card, its address, and the values that were sent."""
    parts = list(card.get("parts", ()))
    if "link" in card:
        parts.append({"name": "Address", "text": card["link"]["address"]})
    for field in card.get("fields", ()):
        value = (values or {}).get(field["name"])
        if value is not None:
            value = value["other"] if isinstance(value, dict) else value
            text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
            parts.append({"name": field["label"], "text": mask_text(text)})
        elif "parts" not in card:
            parts.append({"name": "Question", "text": field["label"]})
    return parts


def _answer(self, card, word, by=None, values=None):
    parts = _answered_parts(card, values)
    whole = parts[0]["text"].strip()
    short = whole.splitlines()[0]
    if short != whole or len(short) > MAX_SHORT:
        short = short[:MAX_SHORT - 1] + "…"
    line = {"id": card["id"], "summary": card["summary"], "parts": parts}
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


def _reply(method, choice, values):
    """The result that Codex reads for a request of this method."""
    if method in APPROVALS:
        return {"decision": "accept" if choice == "allow" else "decline"}
    if method == USER_INPUT:
        return {"answers": {name: {"answers": [value["other"] if isinstance(value, dict) else value]}
                            for name, value in values.items()}}
    return {"action": "decline"} if choice == "deny" else {"action": "accept", "content": values or {}}


def decide(self, approval_id, decision, values=None, by=None):
    choice = {"accept": "allow", "decline": "deny"}.get(decision, decision) if isinstance(decision, str) else None
    if (not isinstance(approval_id, str) or choice not in ("allow", "deny", "answer")
            or values and choice != "answer"):
        raise ValueError("Invalid decision")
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
        if choice not in [offered["id"] for offered in row.card["choices"]]:
            raise ValueError("This choice was not offered")
        if choice == "answer":
            _check_answer(row.card, values)  # A value that does not fit leaves the request open.
        del self._pending[approval_id]
        self._revision += 1
        self._resolved.append(row.request)
        try:
            self._ws.send({"id": row.request, "result": _reply(row.method, choice, values)})
        except OSError as exc:
            _answer(self, row.card, "unsure", by, values)
            self._disconnect()
            raise DecisionRefused("unsure") from exc
        _answer(self, row.card, (QUESTION_WORDS if "kind" in row.card else PERMISSION_WORDS)[choice], by, values)


def _select_requests(self, turn):
    self._pending = {key: row for key, row in self._pending.items() if row.turn == turn}
    for key in list(self._changes):
        if key[0] != turn:
            del self._changes[key]
