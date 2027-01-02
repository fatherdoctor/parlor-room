"""`parlor-room permissions`: answer permission questions from the page, and run the Claude Code hook.

For Codex and Antigravity CLI, `on` writes the consent mark. For Claude Code, it also writes a settings file with one
`PermissionRequest` hook for the session that a user starts with it. The hook is this file, run as a script.
Claude Code keeps its menu usable while the hook runs. The hook shows the call to the
permission relay of the agent's helper, and prints a decision only for an answer that came from there. Every other way
out prints nothing, so the terminal goes on asking: nothing is allowed by a time limit or a fault.

The page answers a tool with "Allow once" or "Deny", a question of the agent with an answer to each of its questions
or "Decline", and a plan with "Approve plan" or "Keep planning". A question is shown whole or not at all. An allow of
a plan leaves the plan mode and grants nothing more, and Claude asks before each change afterwards.
"""

import os
import sys

if __name__ == "__main__":
    # A fault of the hook must neither print nor fail loudly, from the first import on.
    sys.excepthook = lambda *fault: os._exit(0)
    # The hook runs with `-I`, which keeps the agent's working folder out of the search path: a `json.py` there could
    # print an "allow". So the package is found from this file.
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import itertools
import json
import secrets
import select
import shlex
import socket
import time

from parlor_room.local_socket import peer_uid
from parlor_room.masking import mask_text
from parlor_room.onboard.member_files import locked, make_once, put, read_private
from parlor_room.onboard.person import NoPerson, need_person
from parlor_room.permission_relay import MAX_FORM, MAX_LINE, MAX_NAME, read_content, separated
from parlor_room.questions import PLAN_CHOICES, QUESTION_CHOICES, _shows
from parlor_room.transcript_file import open_transcript


WORDS = {
    "program": "{name} needs Claude Code, Codex or Antigravity CLI to answer permission questions from the page.",
    "not_linked": "{name} is not linked to the page. Run: parlor-room join (in its terminal)",
    "same_account": "The page and the agent need two accounts, else a command of the agent could give the answer.",
    "path_too_long": "{path} is too long for a Unix socket, which takes at most {limit} bytes. "
                     "Choose a shorter folder for the sockets of the helper, and link the agent again",
    "no_room": "Page answers cannot be turned on for {name}. The rest of its link stays as it is.\n{reason}",
    "on": "Permissions are on for {name}. To use them, end this one session and start it again in the same pane with:\n"
          "  claude --continue --settings {path}\n"
          "Other sessions and your settings stay as they are.\n"
          'The page offers "Allow once" and "Deny" for a tool, "Send answer" and "Decline" for a question of the\n'
          'agent, and "Approve plan" and "Keep planning" for a plan. Everything else stays in the terminal.',
    "on_agy": "Permissions are on for {name}. The page offers Allow once and Deny for supported menus.",
    "off": "Permissions are off for {name}. Its terminal asks as before.",
    "status_on": "Permissions are on for {name}.",
    "status_off": "Permissions are off for {name}.",
    "status_old": "Questions and plans are not in the settings file of this session. Run\n"
                  "  parlor-room permissions on {name}\nonce more, and then start the session again.",
}

SETTINGS = "permissions.json"
MARK = "permissions.on"

# Each tool that the page can show: its known fields in the order to show, with the words of the page. The two that are
# not a tool permission take their entry from `questions_of` and from the plan of `context_of`, and a field that they
# do not list gives no entry at all.
TOOLS = {
    "Bash": {"command": "Command", "description": "Description", "timeout": "Time limit in milliseconds",
             "run_in_background": "In the background"},
    "Write": {"file_path": "File", "content": "New content"},
    "Edit": {"file_path": "File", "old_string": "Replace this", "new_string": "With this",
             "replace_all": "In all places"},
    "WebFetch": {"url": "Address", "prompt": "Question about the page"},
    "WebSearch": {"query": "Search for", "mode": "Mode", "allowed_domains": "Only these sites",
                  "blocked_domains": "Not these sites"},
    "AskUserQuestion": {"questions": "Question"},
    "ExitPlanMode": {"plan": "Plan", "planFilePath": "Plan file"},
}
# The strings that must be there and may be empty. The first field of each tool must be there and say something.
TEXTS = {"Write": ("content",), "Edit": ("old_string", "new_string")}
CHOICES = [{"id": "allow", "label": "Allow once"}, {"id": "deny", "label": "Deny"}]
DECISIONS = {"allow": {"behavior": "allow"},
             "deny": {"behavior": "deny", "message": "A user denied this on the page of Parlor Room."}}
# The buttons of the two tools that are not a tool permission. The relay, the page and this hook take them from the one
# place, so an entry cannot offer a choice that the page does not know. A plan that is cut keeps its last button alone.
ASKING, PLANNING = QUESTION_CHOICES, PLAN_CHOICES
# An allow of a plan gives the session the mode that asks before each change, and adds no rule: nothing beyond leaving
# the plan is granted. The card says so beside the plan, in the words of `AFTER_PLAN`.
PLAN_MODE = {"type": "setMode", "mode": "default", "destination": "session"}
AFTER_PLAN = "Claude asks before each change."
DECLINED = {"behavior": "deny", "message": "A user declined to answer this question on the page of Parlor Room."}
KEEPING = {"behavior": "deny", "message": "A user chose to keep planning on the page of Parlor Room. Go on planning."}
# The fields of an `AskUserQuestion`, and of one of its options, as https://code.claude.com/docs/en/hooks lists them. A
# question that holds another field gets no entry: nobody knows what the tool would do with it, and a card must be the
# whole question. A field that is left out has a safe default: no `multiSelect` is one choice, and no `header` or
# description is none. Claude Code sends the `header`, a short name of the question, with an ordinary question.
QUESTION_KEYS = frozenset(("question", "header", "options", "multiSelect"))
OPTION_KEYS = frozenset(("label", "description"))
# What a row of the transcript may hold although the hook input does not, and still be this call: the answer that the
# terminal gave, which the input of a question gains, and a field with a safe default that the row filled in.
NEW_KEY = "answers"
SAFE = {"multiSelect": False}

MAX_INPUT = 4 * 1024 * 1024
MAX_ROW = 16 * 1024 * 1024
HISTORY = 256 * 1024  # how far before its start the hook looks for its own call
TIMEOUT = 600  # of the hook, for Claude Code
LIFETIME = 590  # below it, so that the hook ends by itself
EARLY = 1  # the request ends first, so that its end is called `expired` and not a hook that went away
AFTER_SECONDS = 20  # the look for what became of an answer
TRANSCRIPT_WAIT = 15  # after `/clear` the helper names the new transcript some seconds late
SOCKET_WAIT = 5
RETRY = 0.5
TICK = 0.1


# The transcript.

class Watch:
    """What the transcript says about one call, from the start of the hook on. The hook input has no ID of the call,
    so it is found by its tool and input."""

    def __init__(self, path, name, tool_input):
        self.name, self.input = name, tool_input
        self.source, info = open_transcript(path, os.geteuid())
        self.held, self.skip, self.old = bytearray(), False, True
        self.calls, self.done = set(), set()  # IDs of equal calls; IDs that ran or ended before the start
        self.began = False  # an equal call started after the hook did
        self.results, self.decisions = {}, {}  # ID -> who decided; ID -> what a hook decided
        self.size = info.st_size
        if self.size > HISTORY:
            self.source.seek(self.size - HISTORY - 1)
            self.skip = True  # up to the first whole line
        self.feed(self.source.read(min(self.size, HISTORY + 1)))
        self.old = False

    def look(self):
        """Read what is new. ValueError: the file shrank, and nobody can say what happened."""
        size = os.fstat(self.source.fileno()).st_size
        if size < self.size:
            raise ValueError("The transcript changed")
        self.size = size
        while chunk := self.source.read(1024 * 1024):
            self.feed(chunk)

    def feed(self, chunk):
        pieces = chunk.split(b"\n")
        for number, piece in enumerate(pieces, 1):
            if not self.skip:
                self.held += piece
                if len(self.held) > MAX_ROW:
                    self.held.clear()
                    self.skip = True
            if number < len(pieces):  # A line ended here.
                if not self.skip:
                    self.row(bytes(self.held))
                self.held.clear()
                self.skip = False

    def same(self, name, given):
        """A row may lack a field with a default value, and may hold none that the hook input lacks, unless it is the
        answer that the terminal gave to this question."""
        return (name == self.name and isinstance(given, dict)
                and all(key in self.input and self.alike(self.input[key], value) or key == NEW_KEY
                        for key, value in given.items()))

    def alike(self, mine, given):
        """True when one side of an input stands for the other. Every key of `given` is in `mine` with a value that
        stands for its own, or holds the safe default of a field that `mine` left out; and `mine` may hold a key that
        `given` does not."""
        if isinstance(mine, dict) and isinstance(given, dict):
            return all((key in mine and self.alike(mine[key], value)) or (key not in mine and SAFE.get(key) == value)
                       for key, value in given.items())
        if isinstance(mine, list) and isinstance(given, list):
            return len(mine) == len(given) and all(self.alike(one, two) for one, two in zip(mine, given))
        return mine == given

    def row(self, line):
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            return
        if not isinstance(row, dict) or row.get("isSidechain") is True:
            return
        kind = row.get("type")
        if kind == "call-started":
            identifier = row.get("toolUseId")
            if isinstance(identifier, str) and self.same(row.get("name"), row.get("input")):
                if self.old:
                    self.done.add(identifier)
                else:
                    self.began = True
                    self.calls.add(identifier)
        elif kind == "attachment":
            found = row.get("attachment")
            if (not self.old and isinstance(found, dict) and found.get("type") == "hook_permission_decision"
                    and found.get("hookEvent") == "PermissionRequest" and isinstance(found.get("toolUseID"), str)):
                self.decisions[found["toolUseID"]] = found.get("decision")
        elif kind in ("assistant", "user"):
            message = row.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            for block in content if isinstance(content, list) else ():
                if not isinstance(block, dict):
                    continue
                if kind == "assistant" and block.get("type") == "tool_use":
                    # A question has no `call-started` row, so this row is what names the call. It is written before the
                    # hook starts and still counts; the result row that comes after says who decided.
                    if isinstance(block.get("id"), str) and self.same(block.get("name"), block.get("input")):
                        self.calls.add(block["id"])
                elif (kind == "user" and block.get("type") == "tool_result"
                        and isinstance(block.get("tool_use_id"), str)):
                    if self.old:
                        self.done.add(block["tool_use_id"])
                    else:
                        decision = row.get("permissionDecision")
                        self.results[block["tool_use_id"]] = (
                            decision.get("source") if isinstance(decision, dict) else None)

    def ids(self):
        return self.calls - self.done

    def happened(self):
        """The call started or has its result: the terminal was first. An ID that ran or ended before the start is not
        this call, so a result for it does not count."""
        self.look()
        return self.began or bool(self.ids() & self.results.keys())

    def outcome(self, choice):
        """The word on our answer, or None while the transcript does not say."""
        self.look()
        ids = self.ids()
        decided = {self.decisions[identifier] for identifier in ids & self.decisions.keys()}
        if decided - {choice}:
            return "gone"
        if choice in decided:
            return "applied"
        if (any(self.results[identifier] != "hook" for identifier in ids & self.results.keys())
                or choice == "deny" and self.began):
            return "gone"
        return None


# What the page shows.

def escaped(character):
    code = ord(character)
    if character in "\n\t" or character.isprintable():
        return character
    return f"\\x{code:02x}" if code < 0x100 else f"\\u{code:04x}" if code < 0x10000 else f"\\U{code:08x}"


def visible(text):
    """The text with tokens masked and nothing left that a person cannot read: the characters that
    `parlor_room.questions` allows stand as they came, and every other one that is not printable goes to `escaped`."""
    masked = mask_text(text)
    # A text that a person can see as it came stays as it came, joiner and no-break space beside the rest; else the card
    # says that what it shows is not what will run.
    return masked if _shows(masked, also="\n\t") else "".join(escaped(character) for character in masked)


def questions_of(tool_input, word):
    """The parts and the fields of an `AskUserQuestion` input, or None when it holds no entry. One field is built for
    each question, named by its place, and the value of an option is its place in the list, so that the labels that the
    page shows can stand for the ones that came. Two questions with one text, an option without a label, and a field
    that the trials do not list give no entry. `word` names the part of the first question, and the rest are numbered
    after it."""
    questions = tool_input.get("questions")
    if not isinstance(questions, list):
        return None
    parts, fields, asked = {}, [], set()
    for place, question in enumerate(questions):
        text = question.get("question") if isinstance(question, dict) else None
        if (not isinstance(question, dict) or set(question) - QUESTION_KEYS or not isinstance(text, str)
                or not text.strip() or text in asked):
            return None
        asked.add(text)
        options = question.get("options")
        if (not isinstance(options, list) or not options
                or any(not isinstance(option, dict) or set(option) - OPTION_KEYS
                       or not isinstance(option.get("label"), str) or not option["label"].strip()
                       or "description" in option and not isinstance(option["description"], str)
                       for option in options)):
            return None
        many, header = question.get("multiSelect", False), question.get("header", "")
        if type(many) is not bool or not isinstance(header, str):
            return None
        # The fields go to the page beside the context, so `opening` does not mask them: a text that would have to be
        # masked or escaped gives no entry.
        if any(visible(shown) != shown for shown in (
                text, header, *(option.get(key, "") for option in options for key in OPTION_KEYS))):
            return None
        parts[word if not parts else f"{word} {len(parts) + 1}"] = text
        # Every question is required: Claude Code takes a half answer and goes on with the question it did not get.
        fields.append({"name": str(place), "label": text, "type": "choices" if many else "choice", "required": True,
                       "options": [{"value": str(one), "label": option["label"],
                                    **({"description": option["description"]} if "description" in option else {})}
                                   for one, option in enumerate(options)],
                       **({"description": header} if header.strip() else {}),
                       **({"other": True} if not many else {})})
    return parts, fields


def context_of(name, tool_input, folder):
    """The parts of the context as `{name of the part: raw text}` in the order to show, and the keys of the entry
    beside them: `cut` when a field of a tool is one that nobody knows, and `kind` with `fields` for a question or a
    plan. None when there is no entry: a field that the tool needs is not there, or a question or a plan holds a field
    that the trials do not list."""
    if not isinstance(folder, str):
        return None
    if name == "AskUserQuestion":
        if set(tool_input) - {"questions"}:
            return None
        found = questions_of(tool_input, TOOLS[name]["questions"])
        if found is None:
            return None
        return {"Tool": name, **found[0], "Folder": folder}, {"kind": "question", "fields": found[1]}
    if name == "ExitPlanMode":
        plan = tool_input.get("plan") if set(tool_input) <= set(TOOLS[name]) else None
        path = tool_input.get("planFilePath", "")
        if not isinstance(plan, str) or not plan.strip() or not isinstance(path, str):
            return None
        file = {TOOLS[name]["planFilePath"]: path} if path else {}
        # The hook sees no mode before the plan, so it cannot say what the session was in; the card says what it is
        # left in. It is a part, for the page draws the parts of the entry and nothing else of the hook.
        return ({"Tool": name, TOOLS[name]["plan"]: plan, **file, "Afterwards": AFTER_PLAN, "Folder": folder},
                {"kind": "plan"})
    known, texts = TOOLS[name], TEXTS.get(name, ())
    first = tool_input.get(next(iter(known)))
    if (not isinstance(first, str) or not first.strip()
            or not all(isinstance(tool_input.get(key), str) for key in texts)):
        return None
    unknown = [key for key in tool_input if key not in known]
    parts = {"Tool": name}
    for key in [key for key in known if key in tool_input] + unknown:
        value = tool_input[key]
        if value is False and key in known:
            continue
        label = known.get(key, key)
        while label in parts or label == "Folder":  # An unknown field never takes the place of another part.
            label += " (field)"
        if not isinstance(value, str):
            value = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        parts[label] = value or "(empty)"
    parts["Folder"] = folder
    return parts, {"cut": True} if unknown else {}


def opening(request, parts, cut, lifetime, fields=(), kind=None):
    """The `open` message of the relay, or None when no entry can hold the call. `cut`: the context is not exactly
    what will run, and then only the refusal stays. A question is never shortened: one that does not fit gives no entry
    at all. `kind` is the kind of the entry, "question" or "plan", and the message names it: the relay knows the fields
    of a question and the buttons of both tools by it, so the buttons are those of the tool."""
    buttons = {"question": ASKING, "plan": PLANNING}.get(kind, CHOICES)
    context, raw = {}, {}
    for label, text in parts.items():
        shown, value = visible(label), visible(text)
        if not shown.strip() or len(shown) > MAX_NAME:
            shown, cut = shown.strip()[:MAX_NAME] or "(blank)", True
        base, number = shown, 1
        while shown in context:  # Two names can look alike once they are shown.
            number, cut = number + 1, True
            shown = f"{base[:MAX_NAME - 12]} ({number})"
        cut = cut or shown != label or value != text
        context[shown], raw[shown] = value, text

    def message():
        return {"type": "open", "request": request, "context": context, "lifetime": lifetime,
                "choices": buttons[1:] if cut else buttons, **({"cut": True} if cut else {}),
                **({"kind": kind} if kind else {}),
                **({"fields": list(fields)} if kind == "question" else {})}

    if read_content(message()) is not None:
        return message()
    if kind == "question":
        return None  # A question is shown as it came, or not at all.
    cut = True
    full = dict(context)
    # An approval keeps the limit of one line of a producer; the smaller bound is for questions and plans alone.
    limit = MAX_FORM if kind else MAX_LINE
    keep = {label: min(len(value), limit) for label, value in full.items()}
    while read_content(message()) is None:
        label = max((label for label in keep if keep[label]), key=lambda label: len(json.dumps(context[label])),
                    default=None)
        if label is None:
            return None
        keep[label] = keep[label] * 9 // 10
        lines = raw[label].removesuffix("\n").count("\n") + 1
        size = f"{lines} line{'s' * (lines > 1)}, {len(raw[label])} characters"
        shorter = f"{full[label][:keep[label]]}\n[shortened: {size} in all]"
        if len(shorter) < len(full[label]):
            context[label] = shorter
    return message()


def answered_text(field, given):
    """The answer of one question as one text: the label of the option, the labels of the ticks in the order of the
    options joined, or the text that the user typed. None when the answer is no option of this question."""
    options = {one["value"]: one["label"] for one in field["options"]}
    if isinstance(given, dict):  # "Something else", with the text that the page sent.
        typed = given.get("other")
        return typed.strip() or None if set(given) == {"other"} and isinstance(typed, str) else None
    wanted = given if isinstance(given, list) else [given]
    if not wanted or any(not isinstance(one, str) or one not in options for one in wanted):
        return None
    chosen = set(wanted)
    return ", ".join(label for value, label in options.items() if value in chosen)


def decision_of(name, choice, tool_input, values=None, fields=()):
    """The decision for an answer, or None for an answer that this tool cannot take. A question answers every one of
    its questions, keyed by the whole question text, with the label that the page showed or with the text that the user
    typed, and the `questions` go back as they came. A plan is left with the mode of the session that asks before each
    change, and no rule is added: nothing beyond leaving the plan is granted."""
    if name == "AskUserQuestion":
        if choice == "deny":
            return dict(DECLINED)
        if choice != "answer" or not isinstance(values, dict) or not isinstance(fields, list):
            return None
        answers = {}
        for field in fields:
            found = answered_text(field, values.get(field["name"]))
            if found is None:
                return None  # A question without an answer closes the menu with none.
            answers[field["label"]] = found
        return {"behavior": "allow", "updatedInput": {**tool_input, "answers": answers}}
    if name == "ExitPlanMode":
        if choice == "allow":
            return {"behavior": "allow", "updatedInput": dict(tool_input), "updatedPermissions": [PLAN_MODE]}
        if choice == "deny":
            return dict(KEEPING)
        return None
    return DECISIONS.get(choice)


# The relay.

class Relay:
    """The hook's side of the producer socket."""

    def __init__(self, path):
        self.channel = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.held = b""
        try:
            self.channel.settimeout(SOCKET_WAIT)
            self.channel.connect(path)
        except BaseException:
            self.channel.close()
            raise

    def say(self, **message):
        self.channel.sendall(json.dumps(message).encode() + b"\n")

    def hear(self):
        """The next message, or None when none came within a tick. OSError or ValueError: the connection ended."""
        if b"\n" not in self.held:
            if not select.select([self.channel], [], [], TICK)[0]:
                return None
            chunk = self.channel.recv(MAX_LINE)
            if not chunk or len(self.held) > MAX_LINE:
                raise OSError("The relay ended")
            self.held += chunk
            if b"\n" not in self.held:
                return None
        line, _, self.held = self.held.partition(b"\n")
        message = json.loads(line)
        if not isinstance(message, dict):
            raise ValueError("No message")
        return message


def attach(path, watch, mark, deadline):
    """A registered connection, or None. The relay takes one hook at a time, so this one waits for its turn."""
    missing = None
    while time.monotonic() < deadline and os.path.lexists(mark) and not watch.happened():
        try:
            relay = Relay(path)
        except OSError:
            missing = missing or time.monotonic()
            if time.monotonic() - missing >= SOCKET_WAIT:
                return None
        else:
            missing = None
            if peer_uid(relay.channel) != os.geteuid():
                return None
            try:
                relay.say(type="register")
                until = time.monotonic() + SOCKET_WAIT
                while (heard := relay.hear()) is None and time.monotonic() < until:
                    pass
                if heard == {"type": "registered"}:
                    return relay
            except (OSError, ValueError):
                pass
            relay.channel.close()
        time.sleep(RETRY)
    return None


def answer_of(relay, request, offered, watch, mark, deadline):
    """The page's answer as `(answer, choice, values)` while nothing else happened to the call, or None. `values` are
    the fields of a question, and nothing for the other tools."""
    while time.monotonic() < deadline:
        heard = relay.hear()
        resolve = heard is not None and heard.get("type") == "resolve" and heard.get("request") == request
        if resolve:
            answer, choice = heard.get("answer"), heard.get("choice")
            if not isinstance(answer, str) or choice not in offered:
                return None
        if watch.happened() or not os.path.lexists(mark):
            if resolve:
                relay.say(type="result", request=request, answer=answer, outcome="gone")
            else:
                relay.say(type="close", request=request)
            return None
        if resolve:
            return answer, choice, heard.get("values")
        if heard is not None and heard.get("type") in ("closed", "rejected"):
            return None
    return None


def detach():
    """Let Claude Code go on: it acts when the hook process ends. The parent ends at once, and the child, away from
    the group and the pipes of the hook, looks on."""
    if os.fork():
        os._exit(0)
    os.setsid()
    null = os.open(os.devnull, os.O_RDWR)
    for descriptor in (0, 1, 2):
        os.dup2(null, descriptor)


def decide(folder, source, out):
    start = time.monotonic()
    deadline = start + LIFETIME
    text = source.read(MAX_INPUT + 1)
    if len(text) > MAX_INPUT:
        return
    data = json.loads(text)
    if (not isinstance(data, dict) or data.get("hook_event_name") != "PermissionRequest" or "agent_id" in data
            or data.get("tool_name") not in tuple(TOOLS) or not isinstance(data.get("tool_input"), dict)):
        return  # A helper agent (`agent_id`) writes to another transcript.
    name = data["tool_name"]
    mark = os.path.join(folder, MARK)
    path = data.get("transcript_path")
    found = context_of(name, data["tool_input"], data.get("cwd"))
    if found is None or not isinstance(path, str) or not os.path.lexists(mark):
        return
    parts, entry = found
    watch = Watch(path, name, data["tool_input"])
    until = start + TRANSCRIPT_WAIT
    while True:
        session = read_private(os.path.join(folder, "session.json"))
        if session is None:
            return
        if os.path.realpath(session["transcript"]) == os.path.realpath(path):
            break
        if time.monotonic() >= until or watch.happened():
            return
        time.sleep(RETRY)
    relay = attach(session["gate_socket"] + "-permission", watch, mark, deadline)
    if relay is None:
        return
    with relay.channel:
        request, left = secrets.token_hex(16), deadline - time.monotonic() - EARLY
        message = (opening(request, parts, entry.get("cut", False), left, entry.get("fields", ()),
                           entry.get("kind")) if left > 0 else None)
        if message is None:
            return
        relay.say(**message)
        offered = [choice["id"] for choice in message["choices"]]
        answered = answer_of(relay, request, offered, watch, mark, deadline)
        if answered is None:
            return
        answer, choice, values = answered
        decision = decision_of(name, choice, data["tool_input"], values, entry.get("fields", ()))
        if decision is None:
            return  # An answer that this tool cannot take: the terminal goes on asking.
        out.write(json.dumps({"hookSpecificOutput": {"hookEventName": "PermissionRequest",
                                                     "decision": decision}}) + "\n")
        out.flush()
        detach()
        end = time.monotonic() + AFTER_SECONDS
        while time.monotonic() < end:
            word = watch.outcome(decision["behavior"])  # What Claude Code records is the behavior, not the button.
            if word is not None:
                relay.say(type="result", request=request, answer=answer, outcome=word)
                return
            time.sleep(TICK)


def hook(folder, source, out):
    """One `PermissionRequest` of the agent whose folder this is. It writes one decision or nothing."""
    try:
        decide(folder, source, out)
    except BaseException:  # Also a signal that Python turns into an exception: the terminal goes on asking.
        pass


# The command.

def add_arguments(commands):
    parser = commands.add_parser("permissions", help="answer permission questions of one linked agent on the page")
    parser.add_argument("action", choices=("on", "off", "status"))
    parser.add_argument("name", metavar="NAME", nargs="?", help="which agent, when more than one is linked")


def hook_command(folder):
    words = (sys.executable, "-I", os.path.abspath(__file__), "--hook", str(folder))
    return " ".join(map(shlex.quote, words))


def too_long(path):
    """The sentence for a producer socket whose path does not fit a Unix socket, or None when it fits."""
    from parlor_room.onboard.join import MAX_SOCKET  # It loads much, and the hook does not need it.
    if len(os.fsencode(path)) <= MAX_SOCKET:
        return None
    return WORDS["path_too_long"].format(path=path, limit=MAX_SOCKET)


def turn_on(record):
    if record.program not in ("claude", "agy", "codex"):
        raise ValueError(WORDS["program"].format(name=record.name))
    session = record.read("session.json")
    if not session or not record.read("helper.json"):
        raise ValueError(WORDS["not_linked"].format(name=record.name))
    if not separated(session.get("caller_uid"), os.geteuid()):
        raise ValueError(WORDS["same_account"])
    if record.program in ("agy", "codex"):
        make_once(record.path(MARK), "on\n")
        return status_of(record) if record.program == "codex" else WORDS["on_agy"].format(name=record.name)
    gate_socket = session.get("gate_socket")
    # The hook reaches the helper at the producer socket beside the send socket, and that path must fit a Unix socket.
    # `join` accepts a `--site` folder that holds only the send socket, so this is where the person hears of it.
    if isinstance(gate_socket, str) and (words := too_long(gate_socket + "-permission")):
        raise ValueError(WORDS["no_room"].format(name=record.name, reason=words))
    path = record.path(SETTINGS)
    put(path, {"hooks": {"PermissionRequest": [{"matcher": "|".join(TOOLS), "hooks": [
        {"type": "command", "command": hook_command(record.folder), "timeout": TIMEOUT}]}]}})
    make_once(record.path(MARK), "on\n")
    return WORDS["on"].format(name=record.name, path=shlex.quote(str(path)))


def named_tools(record):
    """The tools that the settings file of this agent lets the hook see, or None when it has no such hook. A session
    that was switched on before keeps the file it was given, with the tools of that day."""
    hooks = record.read(SETTINGS).get("hooks")
    groups = hooks.get("PermissionRequest") if isinstance(hooks, dict) else None
    if not isinstance(groups, list):
        return None
    matchers = [group.get("matcher") for group in groups if isinstance(group, dict)]
    if not matchers or not all(isinstance(matcher, str) for matcher in matchers):
        return None
    return set(itertools.chain.from_iterable(matcher.split("|") for matcher in matchers))


def status_of(record):
    """What `permissions status` says. For Claude Code the mark is not enough: the settings file of a session that was
    switched on before still holds the old tools, and then questions and plans need `on` once more."""
    state = "on" if os.path.lexists(record.path(MARK)) else "off"
    old = state == "on" and record.program == "claude" and named_tools(record) != set(TOOLS)
    name = f"{record.name} (Codex)" if record.program == "codex" else record.name
    return WORDS["status_old" if old else f"status_{state}"].format(name=name)


def run(args):
    from parlor_room.onboard import join  # The hook does not need it, and it loads much.

    try:
        if args.action == "on":
            need_person()  # An agent may not give itself this.
        record = join.choose_record(args.name, f"permissions {args.action}", own_only=False)
        if args.action == "on":
            # Join revokes consent under this lock before replacing the site files: no consent comes in between.
            with locked():
                print(turn_on(record))
        elif args.action == "off":  # It waits for no lock: the owner can always take the consent back.
            record.path(MARK).unlink(missing_ok=True)  # A session that names the settings must still start.
            print(WORDS["off"].format(name=record.name))
        else:
            print(status_of(record))
        return 0
    except (join.Stop, NoPerson, ValueError, OSError) as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--hook":
        hook(sys.argv[2], sys.stdin.buffer, sys.stdout)
    os._exit(0)  # Also the child of `detach`; no late fault of the interpreter gets a say.
