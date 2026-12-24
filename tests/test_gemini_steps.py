"""The tool steps of an Antigravity transcript. The records have the shape of a real log; all words are invented."""

import json
import tempfile
import unittest
from pathlib import Path

from parlor_room.masking import MASKED
from parlor_room.transcript import TranscriptAdapter, gemini_user_text


def model(step, kind="GENERIC", status="DONE", **fields):
    return {"step_index": step, "source": "MODEL", "type": kind, "status": status, "created_at": "2099-01-01T10:00:00Z", **fields}


def call(name, **args):
    return {"name": name, "args": {key: json.dumps(value) for key, value in args.items()}}


def answer(body):
    return f"Created At: 2099-01-01T10:00:00-06:00\nCompleted At: 2099-01-01T10:00:01-06:00\n{body}"


class GeminiStepTests(unittest.TestCase):
    def events(self, *rows):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "transcript.jsonl"
            path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
            return TranscriptAdapter(path, provider="gemini").snapshot()["events"]

    def test_a_turn_shows_each_tool_with_its_input_and_its_output(self):
        events = self.events(
            {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE", "content": "Is the shelf wide enough?"},
            model(1, "PLANNER_RESPONSE", content="I look at the plan.", thinking="a private thought", tool_calls=[
                call("run_command", CommandLine="cat plan.txt", Cwd="/work/shelf"), call("read_file", Path="/work/shelf/wall.txt")]),
            model(2, content=answer("board 80 cm\nwall 90 cm"), exit_code=0),
            model(3, content=answer("wall 90 cm")),
            model(4, "PLANNER_RESPONSE", content="", tool_calls=[call("run_command", CommandLine="measure --all")]),
            model(5, content=answer("measure: not found"), exit_code=127),
            model(6, "PLANNER_RESPONSE", content="Yes, it fits."))
        self.assertEqual([(event["kind"], event.get("summary"), event["text"], event.get("call_id"), event.get("failed", False))
                          for event in events], [
            ("message", None, "Is the shelf wide enough?", None, False),
            ("message", None, "I look at the plan.", None, False),
            ("tool", "run_command", 'cat plan.txt\n{\n  "Cwd": "/work/shelf"\n}', "step-2", False),
            ("tool", "read_file", '{\n  "Path": "/work/shelf/wall.txt"\n}', "step-3", False),
            ("tool", "Tool result", "board 80 cm\nwall 90 cm", "step-2", False),
            ("tool", "Tool result", "wall 90 cm", "step-3", False),
            ("tool", "run_command", "measure --all", "step-5", False),
            ("tool", "Tool failed, exit code 127", "measure: not found", "step-5", True),
            ("message", None, "Yes, it fits.", None, False)])
        self.assertNotIn("private", json.dumps(events))
        self.assertEqual([bool(event.get("tool_result")) for event in events[2:8]], [False, False, True, True, False, True])

    def test_each_kind_of_answer(self):
        picture = [{"mime_type": "image/png", "uri": "file:///work/a.png"}]
        for row, shown in (
                (model(2), ("Tool result", "", False)),
                (model(2, status="ERROR", content="It broke."), ("It broke.", "Tool failed", True)),
                (model(2, status="ERROR", content="Rivet broke.", error="Moss broke."), ("Rivet broke.", "Tool failed", True)),
                (model(2, status="ERROR", content=" \n", error="Moss broke."), ("Moss broke.", "Tool failed", True)),
                (model(2, status="ERROR", content=answer(""), error="Moss broke."), ("Moss broke.", "Tool failed", True)),
                (model(2, status="ERROR", error="Moss", truncated_fields=["error"]), ("Moss\n[shortened]", "Tool failed", True)),
                (model(2, status="ERROR", content="", error=""), ("Tool failed", "", True)),
                (model(2, status="CANCELED", content="Stopped."), ("Stopped.", "Tool canceled", False)),
                (model(2, status="RUNNING", content="half"), ("half", "Tool output so far", False)),
                (model(2, status="RUNNING"), None),
                (model(2, status="PENDING", content="x"), None),
                (model(2, "RUN_COMMAND", content="ok"), ("ok", "Tool result", False)),
                (model(2, "CHECKPOINT", content="its own note"), None),
                (model(2, content="long", truncated_fields=["content"]), ("long\n[shortened]", "Tool result", False)),
                (model(2, content="long", truncated_fields=["thinking"]), ("long", "Tool result", False)),
                (model(2, content=answer("Showing binary file of type image/png"), media=picture), ("Image not shown", "Tool result", False)),
                (model(2, content="a\x1b[31mb\u202e"), ("a[31mb", "Tool result", False)),
                (model(2, content=7, exit_code="1", truncated_fields=3, media="x"), ("Tool result", "", False))):
            with self.subTest(row=row):
                events = [(event["text"], event.get("summary", ""), event.get("failed", False)) for event in self.events(row)]
                self.assertEqual(events, [shown] if shown else [])

    def test_a_canceled_reply_has_the_notice_of_an_interrupted_turn(self):
        notice = ("notice", "system", "[Request interrupted by user]")
        for status, content, shown in (
                ("CANCELED", "Kite is half", [("message", "assistant", "Kite is half"), notice]),
                ("CANCELED", "", [notice]),
                ("DONE", "Kite is whole", [("message", "assistant", "Kite is whole")])):
            with self.subTest(status=status, content=content):
                events = self.events(model(1, "PLANNER_RESPONSE", status, content=content))
                self.assertEqual([(event["kind"], event["role"], event["text"]) for event in events], shown)

    def test_calls_of_another_form_and_messages_that_the_log_cut(self):
        for fields, shown in (
                ({"tool_calls": "x"}, []), ({"tool_calls": [None, {"name": 3}, {"name": "wait"}]}, [("wait", "step-4")]),
                ({"tool_calls": [{"name": "wait", "args": {"Text": "{broken"}}]}, [('{\n  "Text": "{broken"\n}', "step-2")]),
                ({"tool_calls": [{"name": "wait"}], "truncated_fields": ["tool_calls[0].args"]}, [("[shortened]", "step-2")]),
                ({"content": "A long answer", "truncated_fields": ["content"]}, [("A long answer\n\n[shortened]", None)])):
            with self.subTest(fields=fields):
                events = self.events(model(1, "PLANNER_RESPONSE", **fields))
                self.assertEqual([(event["text"], event.get("call_id")) for event in events], shown)

    def test_a_prompt_with_a_picture_says_so(self):
        row = {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "Which color?",
               "media": [{"mime_type": "image/png", "uri": "/work/a.png"}]}
        self.assertEqual([event["text"] for event in self.events(row)], ["Which color?", "Image not shown"])

    def test_a_prompt_that_the_log_cut_is_shown_and_proves_no_receipt(self):
        row = {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "truncated_fields": ["content"],
               "content": "<USER_REQUEST>\nA long text <truncated 900 bytes>"}
        self.assertEqual([event["text"] for event in self.events(row)], ["A long text <truncated 900 bytes>\n\n[shortened]"])
        self.assertIsNone(gemini_user_text(row))
        row.pop("truncated_fields")
        self.assertEqual(self.events(row), [])

    def test_gemini_tool_steps_mask_token_shapes_and_keep_user_messages(self):
        value = ("sk-" + "proj-") + "x" * 40
        events = self.events(
            {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
             "content": f"User said {value}"},
            model(1, "PLANNER_RESPONSE", content="", tool_calls=[
                call("run_command", CommandLine=f"echo {value}")]),
            model(2, status="DONE", content=answer(f"done {value}"), exit_code=0),
            model(3, status="RUNNING", content=f"partial {value}"))
        self.assertEqual([(e["kind"], e.get("summary"), e["text"]) for e in events], [
            ("message", None, f"User said {value}"),
            ("tool", "run_command", f"echo {MASKED}"),
            ("tool", "Tool result", f"done {MASKED}"),
            ("tool", "Tool output so far", f"partial {MASKED}"),
        ])
