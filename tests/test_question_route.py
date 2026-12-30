"""The route that takes the answer to a question: the values and the name of the person, over the real HTTP handler."""

import json
import unittest
from pathlib import Path

from parlor_room.messages import MessageError
from test_permission_prompt_api import PromptCase

# The examples shared with tests/test_questions.py so that both ends keep one shape.
QUESTIONS = json.loads((Path(__file__).resolve().parent / "fixtures" / "questions.json").read_text(encoding="utf-8"))


class FakeAdapter:
    """A stand-in for an adapter that answers nothing: it holds the entries it offered and the calls it took."""

    multiline = True
    supports_approvals = True

    def snapshot(self):
        return {"events": [], "pending": list(self.offered), "status": "Connected", "send": True,
                "generation": "a" * 32, "delivery": None}


class NamedFake(FakeAdapter):
    """A stand-in that has `names_answer`: it takes the label of the person and the values of a form. It records what
    it was called with, and an `answer` is the error that it raises, as an adapter that finds a value which does not
    fit raises `MessageError`."""

    names_answer = True

    def __init__(self, answer=None):
        self.offered, self.calls, self.answer = [], [], answer

    def decide(self, request_id, decision, **extra):
        self.calls.append((request_id, decision, extra))
        if self.answer is not None:
            raise self.answer


class PlainFake(FakeAdapter):
    """A stand-in without `names_answer`: it is called `decide(id, decision)`, as it always was, and it takes no other
    argument, so a value or a name given to it is an error. The third element of a call is None: it was called with
    neither."""

    def __init__(self):
        self.offered, self.calls = [], []

    def decide(self, request_id, decision):
        self.calls.append((request_id, decision, None))


class QuestionRouteTests(PromptCase):
    """The way of the values and of the name at the route. A `codex` session answers through `Session.decide`, which
    hands the values on only when there are some, and the name only to a stand-in that has `names_answer`."""

    provider = "codex"

    def stand_in(self, fake):
        """Put a stand-in in the session in place of the one that `setUp` made, with one entry offered."""
        self.session.adapter = self.adapter = fake
        fake.offered = [QUESTIONS["question-one-choice"]["entry"]]
        return self.adapter

    def test_the_values_and_the_name_reach_a_stand_in_that_takes_them(self):
        self.stand_in(NamedFake())
        self.access.change(lambda record: record["accounts"][0].update(label="Moss"))
        for name in ("question-one-choice", "question-two-choice", "question-several-ticks", "form-each-type"):
            with self.subTest(name):
                entry_row, values = QUESTIONS[name]["entry"], QUESTIONS[name]["values"]
                self.adapter.offered = [entry_row]
                self.assertEqual(self.decide(entry_row["id"], "answer", values=values), (200, {"ok": True}))
                self.assertEqual(self.adapter.calls[-1], (entry_row["id"], "answer", {"by": "Moss", "values": values}))

    def test_values_belong_to_an_answer_alone(self):
        self.stand_in(NamedFake())
        for decision in ("allow", "deny", "accept", "decline"):
            with self.subTest(decision):
                self.assertEqual(self.decide(self.adapter.offered[0]["id"], decision, values={"note": "shed"})[0], 409)
        self.assertEqual(self.adapter.calls, [])

    def test_values_are_one_object_and_nothing_else(self):
        # A list, a string, a number or a true are not an object of field names, so the route refuses them and the
        # sentence of questions.py never has to see one. A value that is no text inside an object is another case, and
        # holds its own test below.
        self.stand_in(NamedFake())
        for values in (["shed"], "shed", 4, True):
            with self.subTest(values):
                self.assertEqual(self.decide(self.adapter.offered[0]["id"], "answer", values=values)[0], 409)
        self.assertEqual(self.adapter.calls, [])

    def test_a_bad_value_gives_422_and_the_entry_is_still_there(self):
        # The sentence is the one that the adapter of a form gives when a value does not fit; the route answers it and
        # leaves the entry open. No value and no question text reaches the record of the request.
        self.stand_in(NamedFake(MessageError("Which note takes text that is not blank.")))
        self.assertEqual(self.decide(self.adapter.offered[0]["id"], "answer", values={"note": ""}),
                         (422, {"error": "Which note takes text that is not blank."}))
        self.assertEqual([card["id"] for card in self.shown()["pending"]], [self.adapter.offered[0]["id"]])
        written = self.log.getvalue()
        self.assertIn("invalid_input", written)
        self.assertNotIn("shed", written)
        self.assertNotIn("Which note", written)

    def test_a_viewer_is_refused_and_the_values_never_leave(self):
        self.stand_in(NamedFake())
        viewer = {"id": "moss", "label": "Moss", "role": "viewer", "enabled": True, "mail": [], "revision": 1}
        self.access.change(lambda record: record["accounts"].append(viewer))
        cookie = "parlor_room_operator=" + self.access.redeem(self.access.issue(account="moss"))
        self.assertEqual(self.decide(self.adapter.offered[0]["id"], "answer", cookie=cookie,
                                    values={"note": "shed"})[0], 403)
        self.assertEqual(self.adapter.calls, [])

    def test_an_adapter_without_values_is_called_as_today(self):
        # `PlainFake` takes two arguments and no more, so a stand-in that has no `names_answer` is called
        # `decide(id, decision)` and cannot be given a name or a value. `NamedFake` records every keyword, so an
        # answer with no value sends the name alone and no `values`.
        cases = (("a stand-in without names_answer", PlainFake(), None),
                 ("a stand-in that names an answer", NamedFake(), {"by": "Moss"}))
        for name, fake, taken in cases:
            with self.subTest(name):
                self.stand_in(fake)
                self.access.change(lambda record: record["accounts"][0].update(label="Moss"))
                self.assertEqual(self.decide(self.adapter.offered[0]["id"], "answer"), (200, {"ok": True}))
                self.assertEqual(self.adapter.calls[-1], (self.adapter.offered[0]["id"], "answer", taken))
                self.assertNotIn("values", taken or {})

    def test_values_never_reach_a_stand_in_that_has_no_names_answer(self):
        # `PlainFake` takes `decide(id, decision)` alone, so a request with values must not give it a third one: the
        # values are dropped and the decision is taken as today. An adapter that takes values has `names_answer`.
        self.stand_in(PlainFake())
        self.access.change(lambda record: record["accounts"][0].update(label="Moss"))
        self.assertEqual(self.decide(self.adapter.offered[0]["id"], "answer", values={"note": "shed"}),
                         (200, {"ok": True}))
        self.assertEqual(self.adapter.calls[-1], (self.adapter.offered[0]["id"], "answer", None))


if __name__ == "__main__":
    unittest.main()
