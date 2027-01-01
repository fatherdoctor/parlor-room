"""Unversioned rollout exercise from test_codex_rollout and test_transcript_codex."""


def records(story, turns):
    def record(at, kind, **payload):
        return dict(timestamp=story.stamp(at), type=kind, payload=payload)

    # A syntactically valid fixture value only. No release is attested here.
    yield record(-1, "session_meta", id=story.thread, cli_version="0.0.0",
                 cwd=str(story.project), timestamp=story.stamp(-1))
    for turn in turns:
        at = turn.at

        def event(offset, word, **fields):
            return record(at + offset, "event_msg", type=word, thread_id=story.thread, turn_id=turn.call, **fields)

        def item(offset, kind, **fields):
            return event(offset, "item_completed", item=dict(type=kind, id=turn.call + kind, **fields))

        # The final turn has no command. The 26 before it have three rows each.
        if turn == turns[-27]:
            hidden = dict(type="message", role="user", content=[dict(type="input_text", text="Hidden shelf notes")])
            yield record(at - 1, "compacted", message="Hidden summary", replacement_history=[hidden])
            yield item(-1, "ContextCompaction")
        yield event(0, "task_started", started_at=story.start + at)
        yield item(0, "UserMessage", content=[dict(type="text", text=turn.prompt)])
        if turn != turns[-1]:
            yield item(1, "CommandExecution", command=turn.command.split(), status="completed",
                       exit_code=1 if turn.failed else 0)
            yield record(at + 2, "response_item", type="function_call_output",
                         call_id=turn.call + "CommandExecution", output="Hidden output")
        yield item(4, "AgentMessage", content=[dict(type="Text", text=turn.answer)])
        elapsed = 8 if turn.number == 0 else 5
        yield event(elapsed, "task_complete", started_at=story.start + at, completed_at=story.start + at + elapsed)


def expected(story, turns):
    for turn in turns:
        at = story.start + turn.at
        common = dict(turn_id=turn.call)
        if turn == turns[-27]:
            yield dict(common, id=turn.call + "ContextCompaction", kind="notice", role="system",
                       text="Context compacted", timestamp=at - 1)
        yield dict(common, id=turn.call + "UserMessage", kind="message", role="user", text=turn.prompt, timestamp=at)
        if turn != turns[-1]:
            # The saved step shows status and exit code. Its output is model context.
            step = dict(common, id=turn.call + "CommandExecution", kind="tool", role="system",
                        text=turn.command, summary="Command", timestamp=at + 1)
            if turn.failed:
                step.update(failed=True, summary="Command, exit code 1")
            yield step
        yield dict(common, id=turn.call + "AgentMessage", kind="message", role="assistant",
                   text=turn.answer, timestamp=at + 4, duration_seconds=8 if turn.number == 0 else 5)


def boundaries(rows, story, version):
    meta = rows[0]["payload"]
    if (rows[0]["type"] != "session_meta" or meta["id"] != story.thread
            or meta["cwd"] != str(story.project) or meta["cli_version"] != (version or "0.0.0")):
        raise ValueError("Wrong rollout")
    times = []
    command_result = False
    for row in rows[1:]:
        payload = row["payload"]
        if row["type"] == "compacted":
            replacement = payload["replacement_history"]
            if not isinstance(replacement, list) or not any(
                    item.get("type") == "message" and item.get("content") for item in replacement):
                raise ValueError("Missing replacement history")
            times.append(row["timestamp"])
        if row["type"] == "event_msg" and payload["type"] == "item_completed":
            item = payload["item"]
            if item["type"] == "CommandExecution" and type(item.get("exit_code")) is int:
                command_result = True
    if not command_result:
        raise ValueError("Missing command result")
    return times
