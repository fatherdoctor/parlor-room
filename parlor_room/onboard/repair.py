"""Reconnect an allowed local registration. Only its process pin may change."""

import hashlib
import json
import os
import re
import secrets
import shutil
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path

from .. import registry
from ..config_store import write_atomic
from ..link_health import REPAIRED, SENTENCES
from ..room.pipeline import Refusal
from ..room.wake_first import FirstNote
from ..routes import Response
from . import find, join, member_files, powers, start_agent, units


SCOPE = ("systemd-run", "--user", "--scope", "--quiet", "--collect")
CHOICE_SECONDS = 90
ID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
FAULTS = (*start_agent.FAULTS, TypeError, KeyError, RecursionError, Refusal)


@dataclass(frozen=True)
class Link:
    answer: powers.Row
    record: member_files.Record
    place: join.Place
    data: dict
    fingerprint: str

    @property
    def path(self):
        return self.place.links / f"{self.record.id}.json"

    @property
    def sockets(self):
        folder = Path(self.data["wake_socket"]).parent
        return {power: str(folder / f"{self.record.id}-{power}") for power in member_files.POWERS}

    @property
    def transcript(self):
        return self.data["transcript"]

    def options(self):
        path = Path(self.transcript)
        if self.record.program == "claude" and path.suffix == ".jsonl" and ID.fullmatch(path.stem):
            return ["--resume", path.stem]
        if self.record.program == "agy" and path.name == "transcript.jsonl" and ID.fullmatch(path.parent.name):
            return ["--conversation", path.parent.name]
        return None

    def opens(self):
        return (os.path.exists("/proc/self/stat") and self.options() and Path(self.transcript).is_file() and Path(self.record.work).is_dir()
                and start_agent.executable(self.record.program) and shutil.which("tmux"))


def require(ok, word="agent_changed"):
    if not ok:
        raise Refusal(409, word)


def verified(settings, name):
    """Under the powers lock. Check the actual file too, even within the registry's scan interval."""
    held = settings.powers
    held.fresh()
    table = settings.registry
    table.snapshot()
    row = table.checked.get(name)
    require(row and row.get("asks"), "unknown_agent")
    uid = powers.own_account()
    require(row["owner_uid"] == uid, "not_here")
    answer = held.rows.get(name)
    require(not held.line() and answer and answer.state == "allowed" and answer.owner_uid == uid
            and answer.token_sha256 == row.get("token_sha256") and name in table.links)
    program = row["asks"]["program"]
    require(program in REPAIRED and row["provider"] == join.PROVIDERS[program]
            and row.get("owner_process") and row.get("wake_socket") and row["asks"]["wake"], "not_here")
    # Resolve the registration through the registry. No member file chooses a file for the server to replace.
    source = next((key for key, (_, identifier, _) in table.fingerprints.items() if identifier == name), None)
    require(source and source[1] == f"{name}.json")
    index, filename = source
    grant = table.grants[index]
    require(grant.uid == uid, "not_here")
    path = Path(grant.dir) / filename
    require(registry.safe_folder(grant))
    raw = registry.read_file(grant, path)
    require(raw)
    fingerprint = hashlib.sha256(raw).hexdigest()
    require(table.fingerprints.get((index, path.name)) == (fingerprint, name, row))
    data = json.loads(raw)
    checked = registry.verify(grant, data, away=True)
    require(checked == {k: v for k, v in row.items() if k != "away"}
            and data["transcript"] == checked["transcript"])
    record = next((item for item in member_files.records() if item.id == name), None)
    require(record and record.program == program and join.digest_of(record) == answer.token_sha256)
    # Only a lossless working folder from the registration can be used. No expansion of another user's home.
    shown = checked["asks"]["folder"]
    folder = str(Path.home()) + shown[1:] if shown == "~" or shown.startswith("~/") else shown
    require(os.path.isabs(folder) and not shown.endswith(("…", ";")) and os.path.realpath(folder) == folder
            and folder == record.work and join.shown_folder(folder) == shown)
    member = record.read("member.json")
    helper = record.read("helper.json")
    session = record.read("session.json")
    require(member.get("id") == name and member.get("console_uid") == uid
            and member.get("socket") == settings.site.agent_socket
            and member.get("token_file") == str(record.path("token"))
            and helper.get("id") == name and helper.get("link") == str(path)
            and helper.get("page_decides") is True and helper.get("registration") == str(record.path("session.json"))
            and session.get("provider") == checked["provider"] and session.get("transcript") == checked["transcript"])
    place = join.Place(path.parent, settings.site.agent_socket, uid, grant, write=checked["send"])
    # last_seen is bookkeeping, not a new owner decision.
    link = Link(replace(answer, last_seen=0), replace(record, work=folder), place, data, fingerprint)
    sockets = link.sockets
    require(sockets["wake"] == checked["wake_socket"] == data["wake_socket"]
            and grant.inside(sockets["write"])
            and (not place.write or sockets["write"] == checked["input_socket"] == data["input_socket"]))
    return link


def names_conversation(argv, identifier):
    """An Antigravity resume option and its ID prove the conversation only when the option occurs once."""
    flags = ("--conversation", "--resume", "-r")
    at = [place for place, word in enumerate(argv) if word.partition("=")[0] in flags]
    return (len(at) == 1 and argv[at[0]] in flags
            and list(argv[at[0] + 1:at[0] + 2]) == [identifier])


def matches(link, found):
    """An unknown conversation cannot prove that opening another copy is safe."""
    fits, uncertain = [], False
    for agent in found:
        if agent.program != link.record.program:
            continue
        path = agent.conversation
        if not path and agent.program == "agy":
            # find has no session record for agy. Accept the original pin or a proven resume argument.
            process = find.read_process(Path("/proc") / str(agent.pid), agent.pid)
            if process and process.start_ticks == agent.start_ticks and process.uid == link.answer.owner_uid:
                if (member_files.process_of(agent) == link.data["owner_process"]
                        or link.options() and names_conversation(process.argv, link.options()[1])):
                    path = link.transcript
        if not path:
            uncertain = True
        elif os.path.realpath(path) == link.transcript:
            fits.append(replace(agent, conversation=link.transcript))
    return fits, uncertain


def usable(agent):
    return agent.pane and agent.tmux_socket and agent.folder


def started(agent):
    boot = time.time() - time.clock_gettime(time.CLOCK_BOOTTIME)
    return int(boot + agent.start_ticks / os.sysconf("SC_CLK_TCK"))


@dataclass
class State:
    link: Link
    status: str | None = None
    reason: str | None = None
    choices: dict | None = None
    until: float = 0
    canceled: bool = False
    seen: object = None  # the health look from before the end of a repair that worked


def same_owner(request):
    """Under the access lock. Whether the session that began the repair is still one of the same owner. It is known by
    its device: each later touch gives that session a new cookie, and ends nothing."""
    device, now = request.device, request.settings.access.accounts()
    person = (device.account_id, device.revision)
    return (any(row["id"] == device.device_id and (row["account"], row["revision"]) == person for row in now["devices"])
            and any((row["id"], row["revision"]) == person and row["role"] == "owner" for row in now["accounts"]))


def states(held):
    # The powers store lives for one server, and its lock covers reservations and choices.
    return vars(held).setdefault("repairs", {})


def cancel(held, name):
    state = states(held).get(name)
    if state:
        state.canceled = True
        state.choices = None


def describe(request, rows):
    settings = request.settings
    held = settings.powers
    found = None
    for row in rows:
        if row["state"] != "allowed":
            continue
        name = row["id"]
        seen = settings.health.seen.get(name)
        word = seen.word if seen else None
        if word:
            row["fault"] = SENTENCES[word]
        elif not row["running"]:
            row["fault"] = SENTENCES["none"]
        if request.device.mode != "passkey" or not settings.health.repairs(name):
            continue
        try:
            with held.lock:
                state = states(held).get(name)
                if not (state or word or not row["running"] or settings.registry.rows[name].get("away")):
                    continue
                link = verified(settings, name)
                if state and state.status == "running":
                    if state.link == link and not state.canceled:
                        row["repair_status"] = "running"
                    continue
                if not state or state.link != link or state.canceled:
                    state = states(held)[name] = State(link)
                if state.status:
                    row.update(repair_status=state.status, repair_error=state.reason)
                if (state.status == "done" and seen is state.seen and row["running"]
                        and not settings.registry.rows[name].get("away")):
                    # Nobody looked since the repair, so the word is of the time before it.
                    row.pop("fault", None)
                    continue
            if not (word or not row["running"] or settings.registry.rows[name].get("away")):
                continue
            if found is None:
                found = find.agents()
            fits, uncertain = matches(link, found)
            if len(fits) <= 1:
                with held.lock:
                    state.choices = None
            if len(fits) > 1:
                with held.lock:
                    now = time.monotonic()
                    if not state.choices or now >= state.until or list(state.choices.values()) != fits:
                        state.choices = {secrets.token_urlsafe(24): agent for agent in fits}
                        state.until = now + CHOICE_SECONDS
                    row["choices"] = [{"pick": value, "folder": join.shown_folder(agent.folder), "started": started(agent)}
                                      for value, agent in state.choices.items() if usable(agent)]
                if row["choices"]:
                    row.update(can_repair=True, repair="pick")
            elif fits and usable(fits[0]):
                row.update(can_repair=True, repair="connect")
            elif not fits and not uncertain and link.opens():
                row.update(can_repair=True, repair="open")
        except FAULTS:
            continue


def begin(request):
    body = request.body
    name, action = body.get("agent"), body.get("repair")
    keys = {"agent", "repair", "pick"} if action == "pick" else {"agent", "repair"}
    if (set(body) != keys or not isinstance(name, str) or action not in ("connect", "open", "pick")
            or action == "pick" and not isinstance(body["pick"], str)):
        raise Refusal(422, "invalid_setting")
    settings, held = request.settings, request.settings.powers
    with settings.access.locked(), held.lock:
        if not request.device.still_owner():
            raise Refusal(403, "not_allowed")
        if request.device.mode != "passkey" or request.device.maker() is None:
            raise Refusal(403, "passkey_needed")
        previous = states(held).get(name)
        require(not previous or previous.status != "running", "busy")
        try:
            held.checked = None
            link = verified(settings, name)
        except Refusal:
            raise
        except FAULTS:
            raise Refusal(409, "agent_changed") from None
        choice = None
        if action == "pick":
            require(previous and not previous.canceled and previous.link == link and previous.choices
                    and time.monotonic() < previous.until, "expired")
            choice = previous.choices.get(body["pick"])
            require(choice, "expired")
        state = states(held)[name] = State(link, "running")
        worker = threading.Thread(target=run, args=(request, state, action, choice), daemon=True)
        try:
            worker.start()
        except RuntimeError:
            state.status, state.reason = "refused", "unavailable"
            raise Refusal(503, "unavailable") from None
    return Response(200, {"repair_status": "running"}, audit={"member_id": name, "code": action})


def run(request, state, action, choice):
    settings, held = request.settings, request.settings.powers
    link = state.link
    name = link.record.id

    def check(data=None):
        with settings.access.locked(), held.lock:
            require(states(held).get(name) is state and not state.canceled and same_owner(request))
            held.checked = None
            require(verified(settings, name) == link)
            if data is not None:
                registry.verify(link.place.grant, data)
                text = member_files.as_text(data)
                write_atomic(link.path, text, mode=0o640)
                state.link = replace(link, data=data, fingerprint=hashlib.sha256(text.encode()).hexdigest())
                settings.registry.scanned = None

    reason = "open_failed" if action == "open" else "connect_failed"
    try:
        with member_files.locked():
            check()
            if action == "open":
                agent = launch(link, check)
            else:
                fits, _ = matches(link, find.agents())
                if action == "pick":
                    require(choice in fits, "expired")
                    agent = choice
                else:
                    require(len(fits) == 1, "no_match")
                    agent = fits[0]
            require(usable(agent))
            check()
            reconnect(link, agent, check)
        state.seen = settings.health.seen.get(name)
        reason = None
    except Refusal as error:
        reason = error.error
    except FAULTS:
        pass
    finally:
        with held.lock:
            state.status, state.reason = ("refused" if reason else "done"), reason


def launch(link, check):
    prefix = SCOPE if units.kind(link.record.id) == units.USER else ()
    require(link.opens(), "not_here")
    # The join lock serializes starts even across two links for the same transcript.
    fits, uncertain = matches(link, find.agents())
    require(not fits and not uncertain, "already_open")
    check()
    pane = start_agent.open_pane(link.record.program, link.record.work, link.options(), prefix)
    end = time.monotonic() + start_agent.START_SECONDS
    while time.monotonic() < end:
        require(start_agent.is_alive(pane), "open_failed")
        time.sleep(0.2)
    fits, _ = matches(link, find.agents())
    require(start_agent.is_alive(pane), "open_failed")
    require(len(fits) == 1 and fits[0].pane == pane.id and fits[0].tmux_socket
            and start_agent.same_path(fits[0].tmux_socket, pane.socket), "waiting")
    return fits[0]


def first_note(link):
    return FirstNote(link.record.path("session.json"), link.record.path("wake.stamp"), link.transcript)


def first_proof(link):
    """What the registration of now proves of its transcript (`room/wake_first.py`), without the names of the two, or
    None when there is nothing to keep. The helper has ended, so nobody else writes the note."""
    first = first_note(link)
    note = first.read()
    if note is None:
        # A helper that ended between its note and its registration left the note from before in the new one.
        before = (member_files.read_private(first.path) or {}).get("before")
        if isinstance(before, dict) and all(before.get(key) == value for key, value in first.about.items()):
            note = before
    if note is not None:
        return {key: value for key, value in note.items() if key not in (*first.about, "before")}
    if link.record.program != "claude":
        return None
    try:
        fd = os.open(link.transcript, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {"state": "open"}
    try:
        info = os.fstat(fd)
        identity, session = (info.st_dev, info.st_ino), Path(link.transcript).stem
        if first.pin(fd, identity, session) is None:
            return {"state": "open"}
        return {"state": "proven", "session": session, "file": list(identity)}
    finally:
        os.close(fd)


def put_session(link, value, proof):
    """Write `session.json` and let the note of the first wake name the new file. Else the repair would make a
    transcript proven only because the registration is newer now."""
    def ready(info):
        first = first_note(link)
        before = first.read()
        first.about["registration"] = [info.st_dev, info.st_ino, info.st_mtime_ns]
        if before is not None:
            before.pop("before", None)
        first.write(**proof, **({} if before is None else {"before": before}))

    member_files.put(link.record.path("session.json"), value, None if proof is None else ready)


def reconnect(link, agent, check):
    """Use Join's terminal registration and keeper, never its enrollment or grant paths."""
    task = join.Join(agent, [agent], link.place)
    task.record = record = link.record
    task.sockets = link.sockets
    process = member_files.process_of(agent)
    session = task.terminal()
    before = {name: record.read(name) for name in ("member.json", "session.json", "helper.json")}
    check()
    proof, replaced = None, False
    try:
        if before["session.json"] != session:
            join.end_helper(record.id)
            proof = first_proof(link)
            replaced = True
            put_session(link, session, proof)
        task.write("member.json", {**before["member.json"], "owner_process": process})
        task.mark()
        check()
        task.start()
        fits, _ = matches(link, find.agents())
        require(agent in fits, "expired")
        check({**link.data, "owner_process": process})
    except Exception:
        # A keeper left running with a provisional pin could write it later on its own.
        join.end_helper(record.id)
        if replaced:
            put_session(link, before["session.json"], proof)
        for name in ("member.json", "helper.json"):
            member_files.put(record.path(name), before[name])
        raise
