"""Project instructions in Settings. The browser chooses an agent and answers the catalog question."""

import os
from dataclasses import asdict
from pathlib import Path

from ..room.api import refusing
from ..room.pipeline import Refusal
from ..routes import Response, Route
from . import agent_rules, allow_api, join, member_files, powers, rule_prompt


def local_agent(settings, agent):
    """Match the site's registration to the private record made by join. The displayed folder is never a path input."""
    look = settings.powers.look()
    allow_api.need(look)
    tap = look.taps.get(agent)
    if tap is None or tap.asks is None:
        raise Refusal(404, "unknown_agent")
    if tap.owner_uid != powers.own_account():
        raise Refusal(403, "owner_says_no")

    record = next((item for item in member_files.records() if item.id == agent), None)
    if record is None or record.program != tap.asks["program"] or join.shown_folder(record.work) != tap.asks["folder"]:
        raise Refusal(409, "agent_changed")
    path = record.link
    if path is None or not any(grant.uid == tap.owner_uid and path.parent == Path(grant.dir)
                               for grant in settings.registry.grants):
        raise Refusal(409, "agent_changed")
    # The registry can still show the last scan after a link has been replaced.
    link = join.read_link(path)
    if (link.get("id") != agent or link.get("asks") != tap.asks
            or link.get("provider") != join.PROVIDERS.get(record.program)
            or link.get("token_sha256") != tap.token_sha256 or join.digest_of(record) != tap.token_sha256):
        raise Refusal(409, "agent_changed")
    return record


def review(request, agent, choice=None):
    if os.name != "posix":
        raise Refusal(503, "agents_off")
    with request.settings.access.locked():
        if not request.device.still_owner():
            raise Refusal(403, "not_allowed")
        # In link mode the dispatcher runs even a touch route without a proof.
        if choice == rule_prompt.YES and request.device.maker() is None:
            raise Refusal(403, "passkey_needed")
        try:
            # A join can wait for the server while holding this lock. Let the page try again.
            if not member_files.agents_folder().exists():
                raise Refusal(404, "unknown_agent")
            with member_files.locked(wait=False):
                record = local_agent(request.settings, agent)
                found = agent_rules.preview(record.program, record.work)
                if choice is None:
                    state = record.read(rule_prompt.ANSWER)
                    kept = state.get("answer")
                    if kept not in (rule_prompt.YES, rule_prompt.NO):
                        kept = None
                    return Response(200, {"agent": agent, **asdict(found), "answer": kept,
                                          "attention": rule_prompt.preview_attention(record, state)})
                if request.body["version"] != found.version:
                    raise Refusal(409, "preview_changed")
                results = rule_prompt.save(record, choice)
                kept = record.read(rule_prompt.ANSWER).get("answer")
        except (ValueError, RecursionError):
            raise Refusal(409, "agent_changed") from None
        except OSError:
            raise Refusal(503, "rules_unavailable") from None
    return Response(200, {"agent": agent, "answer": kept, "attention": rule_prompt.attention(results)},
                    audit={"member_id": agent, "code": choice})


@refusing
def preview(request):
    if set(request.query) != {"agent"} or len(request.query["agent"]) != 1:
        return Response(422, {"error": "invalid_setting"})
    return review(request, request.query["agent"][0])


def needs_touch(request):
    body = request.body
    if (request.query or set(body) != {"agent", "version", "answer"} or not isinstance(body["agent"], str)
            or type(body["version"]) is not int or body["answer"] not in (rule_prompt.YES, rule_prompt.NO)):
        return Response(422, {"error": "invalid_setting"}, audit={"code": "invalid_setting"})
    return body["answer"] == rule_prompt.YES


@refusing
def answer(request):
    needed = needs_touch(request)
    if isinstance(needed, Response):
        return needed
    return review(request, request.body["agent"], request.body["answer"])


ROUTES = {
    ("GET", "/api/agents/rules"): Route(handler=preview),
    ("POST", "/api/agents/rules"): Route(handler=answer, action="agent_rules", touch=needs_touch),
}
