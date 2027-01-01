"""Unversioned Claude JSONL exercise based on the cases in transcript_parts."""
from uuid import uuid4


def records(story, turns):
    def row(at, role, content, **extra):
        return dict(type=role, uuid=str(uuid4()), timestamp=story.stamp(at), sessionId=story.thread,
                    cwd=str(story.project), message=dict(role=role, content=content), **extra)

    for turn in turns:
        at = turn.at
        if turn == turns[-20]:
            # An interrupted prompt closes this page without a timing record.
            yield row(at - 3, "user", "Check the spare shelf")
            yield row(at - 2, "user", "[Request interrupted by user]")
            yield row(at - 1, "user", "Hidden shelf notes", isCompactSummary=True)
        yield row(at, "user", turn.prompt)
        yield row(at + 1, "assistant", [dict(type="tool_use", id=turn.call, name="Bash",
                                             input=dict(command=turn.command))])
        yield row(at + 2, "user", [dict(type="tool_result", tool_use_id=turn.call,
                                        content=turn.result, is_error=turn.failed)])
        yield row(at + 4, "assistant", [dict(type="text", text=turn.answer)])
        yield dict(type="system", subtype="turn_duration", durationMs=6250 if turn.number == 0 else 4500,
                   timestamp=story.stamp(at + (7 if turn.number == 0 else 5)))


def expected(story, turns):
    from .catalog import message, tool

    for turn in turns:
        at = story.start + turn.at
        if turn == turns[-20]:
            yield dict(message("user", "Check the spare shelf", at - 3), turn_boundary=True)
            yield dict(kind="notice", role="system", text="[Request interrupted by user]", timestamp=at - 2)
        yield dict(message("user", turn.prompt, at), turn_boundary=True)
        yield tool(turn.command, at + 1, "Bash", turn.call)
        label = "Tool failed" if turn.failed else "Tool result"
        yield tool(turn.result, at + 2, label, turn.call, True, turn.failed)
        yield message("assistant", turn.answer, at + 4, 6.25 if turn.number == 0 else 4.5)


def boundaries(rows, story, version):
    times = []
    for row in rows:
        if row.get("sessionId", story.thread) != story.thread or row.get("cwd", str(story.project)) != str(story.project):
            raise ValueError("Wrong conversation")
        if row.get("isCompactSummary") and row["message"]["content"]:
            times.append(row["timestamp"])
    return times
