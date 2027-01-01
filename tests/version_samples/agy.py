"""Unversioned Antigravity steps from the cases in test_gemini_steps."""
import json


def records(story, turns):
    index = 0
    for turn in turns:
        at = turn.at
        if turn == turns[-20]:
            yield dict(step_index=index, created_at=story.stamp(at - 1), type="CHECKPOINT",
                       source="MODEL", status="DONE", content="Hidden shelf notes")
            index += 1
        yield dict(step_index=index, created_at=story.stamp(at), source="USER_EXPLICIT",
                   type="USER_INPUT", status="DONE", content=turn.prompt)
        call = dict(name="run_command", args=dict(CommandLine=json.dumps(turn.command)))
        calls = [call]
        if turn.number == 0:
            calls.append(dict(name="read_file", args=dict(Path=json.dumps("plan.txt"))))
        yield dict(step_index=index + 1, created_at=story.stamp(at + 1), source="MODEL",
                   type="PLANNER_RESPONSE", status="DONE", content="Checking the plan" if turn.number == 0 else "",
                   thinking="Hidden plan", tool_calls=calls)
        times = f"Created At: {story.stamp(at + 1)}\nCompleted At: {story.stamp(at + 2)}\n"
        result = dict(status="DONE", content=times + turn.result, exit_code=127 if turn.failed else 0)
        if turn.number == 1:
            result = dict(status="ERROR", content=times, error="No ruler", truncated_fields=["error"])
        elif turn.number == 2:
            result = dict(status="CANCELED", content="Stopped")
        yield dict(step_index=index + 2, created_at=story.stamp(at + 2), source="MODEL",
                   type="GENERIC", **result)
        if turn.number == 0:
            index += 1
            yield dict(step_index=index + 2, created_at=story.stamp(at + 3), source="MODEL",
                       type="GENERIC", status="DONE", content="Spare shelf")
        yield dict(step_index=index + 3, created_at=story.stamp(at + 4), source="MODEL",
                   type="PLANNER_RESPONSE", status="DONE", content=turn.answer)
        index += 4


def expected(story, turns):
    from .catalog import message, tool

    for turn in turns:
        at = story.start + turn.at
        # The checkpoint takes a step number but has no visible row.
        offset = int(turn.number > 0) + int(turn.number >= len(turns) - 20)
        call = f"step-{4 * turn.number + 2 + offset}"
        yield message("user", turn.prompt, at)
        if turn.number == 0:
            yield message("assistant", "Checking the plan", at + 1)
        yield tool(turn.command, at + 1, "run_command", call)
        if turn.number == 0:
            yield tool('{\n  "Path": "plan.txt"\n}', at + 1, "read_file", "step-3")
        if turn.number == 1:
            yield tool("No ruler\n[shortened]", at + 2, "Tool failed", call, result=True, failed=True)
        elif turn.number == 2:
            yield tool("Stopped", at + 2, "Tool canceled", call, result=True)
        else:
            label = "Tool failed, exit code 127" if turn.failed else "Tool result"
            yield tool(turn.result, at + 2, label, call, True, turn.failed)
        if turn.number == 0:
            yield tool("Spare shelf", at + 3, "Tool result", "step-3", result=True)
        yield message("assistant", turn.answer, at + 4)


def boundaries(rows, story, version):
    times = []
    previous = -1
    for row in rows:
        step = row["step_index"]
        if type(step) is not int or step <= previous or not row["created_at"]:
            raise ValueError("Invalid step")
        previous = step
        if row["type"] == "CHECKPOINT" and row.get("content"):
            times.append(row["created_at"])
    return times
