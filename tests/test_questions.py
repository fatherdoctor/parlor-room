"""The shape of an entry and the values of an answer, over the examples of `tests/fixtures/questions.json`.

Every name, label, address and text here is invented. The entries come from that file, so both ends keep one shape;
the values are made here, one that fits and one that does not for each type and for each limit.
"""

import contextlib
import json
import unittest
from pathlib import Path

import test_codex_approvals as codex_tests
from parlor_room.codex_adapter import CodexAdapter
from parlor_room.messages import MessageError
from parlor_room.onboard import claude_permissions
from parlor_room.questions import (MAX_ADDRESS, MAX_FIELDS, MAX_LABEL, MAX_NAME, MAX_OPTIONS, MAX_TEXT, MAX_VALUES,
                                   TYPES, _check_answer, _question_link, entry_problem)
from test_codex_adapter import MOCK_SOCKET, THREAD

CASES = json.loads((Path(__file__).resolve().parent / "fixtures" / "questions.json").read_text(encoding="utf-8"))
FORM = CASES["form-each-type"]["entry"]
LINK = CASES["link"]["entry"]["link"]


def field(name):
    """One field of the form that holds every type, by its name."""
    return next(item for item in FORM["fields"] if item["name"] == name)


def form(**replaced):
    """That form, with one or more of its fields replaced."""
    fields = [replaced.get(item["name"], item) for item in FORM["fields"]]
    return {**FORM, "fields": fields}


def many_fields(count):
    """A form of `count` fields, each with a name of its own."""
    return [*FORM["fields"], *[{"name": f"more-{index}", "label": "More", "type": "text", "required": False}
                               for index in range(count - len(FORM["fields"]))]]


class ShapeTests(unittest.TestCase):
    def test_the_examples_of_the_fixture_have_this_shape(self):
        for name, case in CASES.items():
            with self.subTest(name):
                self.assertIsNone(entry_problem(case["entry"]))

    def test_the_entry_check_over_one_table(self):
        good = FORM
        table = (
            ("a permission as today", {"id": "ask-today", "summary": "Claude wants to run a command"}, True),
            ("a plan of the fixture", CASES["plan"]["entry"], True),
            ("a cut plan of the fixture", CASES["cut-plan"]["entry"], True),
            ("an unknown type", form(words={**field("words"), "type": "colour"}), False),
            ("a double name", {**good, "fields": [*good["fields"], field("words")]}, False),
            ("13 fields", {**good, "fields": many_fields(MAX_FIELDS + 1)}, False),
            ("12 fields", {**good, "fields": many_fields(MAX_FIELDS)}, True),
            ("51 options", form(note={**field("note"), "options": options(MAX_OPTIONS + 1)}), False),
            ("50 options", form(note={**field("note"), "options": options(MAX_OPTIONS)}), True),
            ("fields and a link at once", {**good, "link": LINK}, False),
            ("a question that is cut", {**good, "cut": True}, False),
            ("a cut that is false", {**good, "cut": False}, False),
            ("the choices of a plan", {**good, "choices": CASES["plan"]["entry"]["choices"]}, False),
            ("fields with the answer alone", {**good, "choices": good["choices"][:1]}, True),
            ("fields with the refusal alone", {**good, "choices": good["choices"][1:]}, False),
            ("a link with the refusal alone", {**CASES["link"]["entry"], "choices": good["choices"][1:]}, True),
            ("a link with the answer alone", {**CASES["link"]["entry"], "choices": good["choices"][:1]}, False),
            ("a cut plan with an allow", {**CASES["cut-plan"]["entry"], "choices": CASES["plan"]["entry"]["choices"]},
             False),
            ("a field that is no object", {**good, "fields": ["words"]}, False),
            ("a field with no `required`", form(words=without(field("words"), "required")), False),
            ("an option with no label", form(note={**field("note"), "options": [{"value": "shed"}]}), False),
            ("an id over its limit", {**good, "id": "i" * (MAX_NAME + 1)}, False),
            ("a name over its limit", form(words={**field("words"), "name": "n" * (MAX_NAME + 1)}), False),
            ("a default that does not fit", form(count={**field("count"), "default": "one"}), False),
            ("a low over its high", form(lines={**field("lines"), "low": 10, "high": 1}), False),
            ("a low on a text", form(words={**field("words"), "low": 1}), False),
            ("an `other` that is no true or false", form(note={**field("note"), "other": "yes"}), False),
            ("an entry that is no object", "text", False),
            ("a key that this shape does not know", {**good, "scope": "all"}, False),
            ("a summary that is blank", {**good, "summary": "   "}, False),
        )
        for name, entry, fits in table:
            with self.subTest(name):
                self.assertEqual(entry_problem(entry) is None, fits)
                if not fits:
                    self.assertTrue(entry_problem(entry))

    def test_the_link_check_over_one_table(self):
        table = (
            ("an https address on its host", LINK, True),
            ("http", {**LINK, "address": "http://notes.example.test/ask-link"}, False),
            ("a user part", {**LINK, "address": "https://moss@notes.example.test/ask-link"}, False),
            ("a space", {**LINK, "address": "https://notes.example.test/a b"}, False),
            ("another host", {**LINK, "address": "https://elsewhere.example.test/ask-link"}, False),
            ("an address over its limit", {**LINK, "address": "https://notes.example.test/" + "a" * MAX_ADDRESS},
             False),
            ("no host", {"address": LINK["address"]}, False),
            ("a third key", {**LINK, "scope": "all"}, False),
            ("a host with a scheme", {**LINK, "host": "https://notes.example.test"}, False),
            ("an empty address", {**LINK, "address": ""}, False),
        )
        for name, link, fits in table:
            with self.subTest(name):
                self.assertEqual(_question_link(link) is None, fits)


class ValueTests(unittest.TestCase):
    def test_unicode_in_question_labels_options_and_answers(self):
        table = (
            ("joined emoji", "👩\u200d🔧", True),
            ("subdivision flag emoji", "🏴\U000e0067\U000e0062\U000e0073\U000e0063\U000e0074\U000e007f", True),
            ("unterminated emoji tags", "🏴\U000e0067", False),
            ("tags outside an emoji", "a\U000e0067\U000e007fb", False),
            ("hidden tag text after a flag", "🏴" + "".join(chr(0xe0000 + ord(c)) for c in "hidden") + "\U000e007f",
             False),
            ("no-break space", "Prêt\u00a0?", True),
            ("narrow no-break space", "Prêt\u202f?", True),
            ("ideographic space", "確認\u3000完了", True),
            ("ASCII control", "a\nb", False),
            ("C1 control", "a\u0085b", False),
            ("bidi override", "one\u202etwo", False),
            ("one joiner in a Persian word", "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645", True),
            ("two joiners in a row", "\u0645\u06cc\u200c\u200c\u062e\u0648\u0627\u0647\u0645", False),
            ("lone joiner", "\u200d", False),
            ("blank", "\u00a0\u3000", False),
        )
        for name, value, fits in table:
            with self.subTest(name, use="question"):
                asked = form(
                    words={**field("words"), "label": value},
                    note={**field("note"), "options": [{"label": value, "value": value}]},
                )
                self.assertEqual(entry_problem(asked) is None, fits)
            with self.subTest(name, use="answer"):
                if fits:
                    _check_answer(form(), {"words": value})
                else:
                    with self.assertRaises(MessageError):
                        _check_answer(form(), {"words": value})
            with self.subTest(name, use="claude"):
                tool_input = {"questions": [{"question": value, "header": value,
                                             "options": [{"label": value, "description": value}]}]}
                found = claude_permissions.context_of("AskUserQuestion", tool_input, "/srv/workshop")
                opened = (claude_permissions.opening("req-1", found[0], found[1].get("cut", False), 60,
                                                     found[1].get("fields", ()), found[1].get("kind"))
                          if found else None)
                self.assertEqual(opened is not None, fits)
                if fits:
                    self.assertNotIn("cut", opened)
                    self.assertEqual(opened["context"]["Question"], value)
                    decision = claude_permissions.decision_of(
                        "AskUserQuestion", "answer", tool_input, {"0": {"other": value}}, opened["fields"])
                    self.assertEqual(decision["updatedInput"]["answers"], {value: value})
            for kind, event, reply in (
                ("codex-input",
                 codex_tests.asked(question=value, header=value, isOther=True,
                                   options=[{"label": value, "description": value}]),
                 {"question-1": {"other": value}}),
                ("codex-form",
                 codex_tests.form({"words": {"type": "string", "title": value, "description": value}},
                                  ["words"], message=value),
                 {"words": value}),
            ):
                with self.subTest(name, use=kind):
                    wire = codex_tests.running()
                    wire.resume_events = [event]
                    with contextlib.closing(CodexAdapter(MOCK_SOCKET, THREAD, allow_approvals=True)) as adapter:
                        adapter._open = iter((wire,)).__next__
                        view = adapter.snapshot()
                        self.assertEqual(bool(view["pending"]), fits)
                        if fits:
                            card, = view["pending"]
                            adapter.decide(card["id"], "answer", reply)
                            self.assertEqual(len(codex_tests.replies(wire)), 1)

    def test_agent_question_cards_keep_masking_and_size_limits(self):
        value = "gh" + "p_" + "x" * 40
        masked_claude = {"questions": [{"question": f"use {value}", "options": [{"label": "Yes"}]}]}
        self.assertIsNone(claude_permissions.context_of("AskUserQuestion", masked_claude, "/srv/workshop"))
        cases = (
            ("codex masked input", codex_tests.asked(question=f"use {value}")),
            ("codex masked form", codex_tests.form({"words": {"type": "string"}}, message=f"use {value}")),
            ("codex oversize form", codex_tests.form({"words": {"type": "string"}}, message="Prêt\u00a0" * 4000)),
        )
        for name, event in cases:
            with self.subTest(name):
                wire = codex_tests.running()
                wire.resume_events = [event]
                with contextlib.closing(CodexAdapter(MOCK_SOCKET, THREAD, allow_approvals=True)) as adapter:
                    adapter._open = iter((wire,)).__next__
                    self.assertFalse(adapter.snapshot()["pending"])

    def test_one_value_of_each_type_fits_and_another_does_not(self):
        # One row per type of the form: the field of that type, one value that fits and one that does not.
        table = (
            ("note", "gate", "pond"),  # one of the options of the question, and no other
            ("notes", ["gate", "shed"], "gate"),  # a list of them, and not one value
            ("words", "x" * MAX_TEXT, "x" * (MAX_TEXT + 1)),  # 4000 characters, and one more
            ("lines", 2.5, "two"),
            ("count", 4, 4.5),  # a whole number alone
            ("again", False, "false"),
        )
        for name, good, bad in table:
            with self.subTest(name):
                _check_answer(form(), {name: good})
                with self.assertRaises(MessageError):
                    _check_answer(form(), {name: bad})
        # One row for each type of this module and no other, so a type added later has no row and turns this red.
        self.assertEqual(sorted(field(name)["type"] for name, _, _ in table), sorted(TYPES))

    def test_the_size_of_an_answer_is_measured_as_json_writes_it(self):
        # The last line on the way is 20 KiB and a letter outside ASCII takes six bytes in the text that `json.dumps`
        # writes, so the values of one answer are held to 16 KiB of it.
        self.assertLessEqual(len(json.dumps({"words": "x" * MAX_TEXT})), MAX_VALUES)
        self.assertGreater(len(json.dumps({"words": "\u00e9" * MAX_TEXT})), MAX_VALUES)

    def test_4000_letters_outside_ascii_are_one_text_and_no_answer(self):
        # The text is at its own limit of 4000 characters, so it is the size of the answer that refuses it.
        values = {"words": "\u00e9" * MAX_TEXT}
        self.assertEqual(len(values["words"]), MAX_TEXT)
        with self.assertRaises(MessageError) as raised:
            _check_answer(form(), values)
        self.assertIn(f"{MAX_VALUES:,}", str(raised.exception))

    def test_a_typed_text_in_place_of_an_option(self):
        _check_answer(form(), {"note": {"other": "my own words"}})
        for name, value in (("note", {"other": "x" * (MAX_TEXT + 1)}), ("notes", {"other": "my own words"}),
                            ("words", {"other": "my own words"})):
            with self.subTest(name):
                with self.assertRaises(MessageError):
                    _check_answer(form(), {name: value})

    def test_choices_takes_a_list_even_when_the_field_has_an_other(self):
        # `other` says that a typed text is allowed beside the options. A field that takes one option takes
        # `{"other": TEXT}` in place of an option; a field of several ticks takes a list, whatever `other` says.
        asked = form(notes={**field("notes"), "other": True})
        self.assertIsNone(entry_problem(asked))
        _check_answer(asked, {"notes": ["gate"]})
        for value in ({"other": "my own words"}, "gate", []):
            with self.subTest(value):
                with self.assertRaises(MessageError):
                    _check_answer(asked, {"notes": value})

    def test_a_field_that_is_required_and_a_name_that_is_not_offered(self):
        asked = CASES["question-one-choice"]["entry"]
        _check_answer(asked, {"note": "shed"})
        for values in ({}, {"note": None}, {"other": "my own words"}):
            with self.subTest(values):
                with self.assertRaises(MessageError):
                    _check_answer(asked, values)

    def test_a_link_takes_no_values(self):
        asked = CASES["link"]["entry"]
        _check_answer(asked, None)
        with self.assertRaises(MessageError):
            _check_answer(asked, {"words": "my own words"})

    def test_a_sentence_names_the_field_by_its_label_and_says_nothing_of_the_value(self):
        asked = form(words={**field("words"), "label": "L" * (MAX_LABEL + 40), "required": True})
        with self.assertRaises(MessageError) as raised:
            _check_answer(asked, {})
        first = str(raised.exception).split(" ", 1)[0]
        self.assertEqual((len(first), first.endswith("\u2026")), (MAX_LABEL, True))
        with self.assertRaises(MessageError) as raised:
            _check_answer(form(), {"again": "a word of the answer"})
        self.assertNotIn("a word of the answer", str(raised.exception))

    def test_every_example_of_the_fixture_takes_its_values(self):
        # The examples that hold a form take the values of the file; the link holds none, and a plan and its cut hold
        # no answer at all, so they are decided with `allow`, or with the `deny` alone of a cut plan.
        for name, case in CASES.items():
            entry, values = case["entry"], case["values"]
            if entry["kind"] == "plan":
                with self.subTest(name):
                    self.assertIsNone(values)
                    self.assertNotIn("fields", entry)
                    self.assertEqual([choice["id"] for choice in entry["choices"]],
                                     ["deny"] if entry.get("cut") else ["allow", "deny"])
                continue
            with self.subTest(name):
                self.assertIn("link" if values is None else "fields", entry)
                _check_answer(entry, values)


def options(count):
    """`count` options, each with a value and a label of its own."""
    return [{"value": f"option-{index}", "label": f"Option {index}"} for index in range(count)]


def without(row, key):
    """`row` without `key`."""
    return {name: value for name, value in row.items() if name != key}


if __name__ == "__main__":
    unittest.main()
