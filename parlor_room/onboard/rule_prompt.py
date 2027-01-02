"""The question of `join` about the project instructions, and the way back.

`join` shows the preview of `agent_rules.py` and asks; `leave` takes back what was added; `doctor` says what is missing.
Two files in the private folder of the agent belong to this:

| File | What it is |
|---|---|
| `rules-answer.json` | The answer of the person for this link. `leave` takes it away, so a new link asks again |
| `rules-added.json` | What `rule_files.py` added for this agent. It stays until those lines are gone |

Each step can run again. The answer is written after the lines, so a `join` that broke off in between asks once more.
"""

import os
from pathlib import Path

from . import agent_rules, member_files, permission_rule, rule_files
from .words import say, short


ANSWER, ADDED = "rules-answer.json", "rules-added.json"
YES, NO = "yes", "no"
WORDS = {"y": YES, "yes": YES, "n": NO, "no": NO}
# The words of `rule_files` for a file that stayed as it was and that the person should look at.
ATTENTION = ("occupied", "changed", permission_rule.LINK, permission_rule.DAMAGED, permission_rule.FAILED)


def said_yes(record):
    return record.read(ANSWER).get("answer") == YES


def review(record, again=False):
    """Show the preview to the person at the terminal and do what they answer. The caller made sure that it is a person.
    An answer that is there is not asked for again, except with `again`."""
    if record.read(ANSWER).get("answer") and not again:
        return
    try:
        found = agent_rules.preview(record.program, record.work)
    except ValueError as error:
        if again:
            print(error)
        return
    print(found.text)
    answer = ask(found.question)
    if answer is None:
        return
    with member_files.locked():
        tell(save(record, answer))


def save(record, answer):
    """Apply the choice from join or Settings under the caller's member lock. Keep the answer last."""
    if answer not in (YES, NO):
        raise ValueError("Unknown answer")
    results = add(record) if answer == YES else remove(record)
    state = {"answer": answer}
    if answer == YES and results:
        # Keep a partial yes so another agent leaving the folder cannot undo the files that worked.
        if len(results) == len(destinations(record)):
            state["answer"] = None
        state["attention"] = dict(results)
    member_files.put(record.path(ANSWER), state)
    return results


def saved_attention(record, state):
    # Only return current catalog paths and known refusal codes from the private file.
    codes = state.get("attention")
    if not isinstance(codes, dict):
        return []
    return attention((path, codes.get(path)) for path in destinations(record))


def preview_attention(record, state):
    saved = {item["path"]: item["code"] for item in saved_attention(record, state)}
    if state.get("answer") != YES and not saved:
        return []
    return [{"path": path, "code": saved.get(path, "missing")} for path in missing(record)]


def attention(results):
    return [{"path": path, "code": word} for path, word in results if word in ATTENTION]


def ask(question):
    """YES or NO, or None for an empty answer and for the end of the input."""
    while True:
        try:
            typed = input(say("rules_prompt", question=question)).strip().casefold()
        except EOFError:
            print()
            return None
        if not typed:
            return None
        if typed in WORDS:
            return WORDS[typed]


def add(record):
    results = rule_files.add(record.program, record.work, record.path(ADDED))
    absent = missing(record)
    # A file that already holds the lines needs no look, whatever kept it from a change.
    return [(path, word if word in ATTENTION else permission_rule.FAILED)
            for path, word in zip(destinations(record), results) if path in absent]


def remove(record):
    """Take the lines away, unless another linked agent of the same program in the same folder said yes too. The agent
    that added them can have left before, so the notes of all agents of this program and folder count."""
    fellows = [other for other in member_files.records()
               if (other.program, other.work) == (record.program, record.work)]
    if any(other.id != record.id and other.link is not None and said_yes(other) for other in fellows):
        return []
    results = []
    for owner in fellows:
        note = owner.path(ADDED)
        if os.path.lexists(note):
            results.extend(zip(destinations(record), rule_files.remove(record.program, record.work, note)))
    return results


def take_back(record):
    """For `leave`: the lines first, then the answer."""
    tell(remove(record))
    record.path(ANSWER).unlink(missing_ok=True)


def tell(results):
    for path, word in results:
        if word in ATTENTION:
            print(say(f"rules_{word}", path=path))


def destinations(record):
    return [os.path.join(record.work, path) for path, _, _ in agent_rules.CATALOG[record.program]]


def missing(record):
    """The full paths of the destinations that do not hold their lines. It only looks."""
    return [os.path.join(record.work, path) for path, text, under in agent_rules.CATALOG[record.program]
            if not (agent_rules.rule_exists(record.work) if under else holds(record.work, path, text))]


def holds(folder, path, text):
    """Whether this file of the project has the text, with any line ending."""
    *parts, name = Path(path).parts
    try:
        place = permission_rule.open_folder(folder, make=False, parts=parts)
        try:
            found, _, _ = permission_rule.read_text(place, name)
        finally:
            os.close(place)
    except (OSError, permission_rule.Stays):
        return False
    return text in found.replace("\r\n", "\n").replace("\r", "\n")


def faults(record):
    """For `doctor`: one sentence for each destination without its lines after a yes, also when every file was refused.
    It changes nothing."""
    if record.link is None or not (said_yes(record) or saved_attention(record, record.read(ANSWER))):
        return []
    return [say("rules_lost", name=record.name, path=path, short=short(record.name)) for path in missing(record)]
