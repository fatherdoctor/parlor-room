"""The shape of an entry and the values of an answer, over the examples of `tests/fixtures/questions.json`.

Every name, label and address here is invented, and the table of the characters that a person can see holds one
invented Persian word and joined emoji. The entries come from that file, so both ends keep one shape; the values are
made here, one that fits and one that does not for each type and for each limit. The last class takes the same table
to the two paths that build a card from what an agent sent, and to the limit that shortens a card that is too long.
"""

import json
import unittest
from pathlib import Path

from parlor_room.codex_approvals import _elicitation_card, _whole
from parlor_room.messages import MessageError
from parlor_room.onboard.claude_permissions import opening, questions_of
from parlor_room.permission_relay import MAX_FORM, MAX_LINE
from parlor_room.questions import (MAX_ADDRESS, MAX_FIELDS, MAX_LABEL, MAX_NAME, MAX_OPTIONS, MAX_TEXT, MAX_VALUES,
                                   TYPES, _check_answer, _question_link, entry_problem)

CASES = json.loads((Path(__file__).resolve().parent / "fixtures" / "questions.json").read_text(encoding="utf-8"))
FORM = CASES["form-each-type"]["entry"]
LINK = CASES["link"]["entry"]["link"]
# The texts of one table. Each joiner stands between two visible characters, as the invented Persian word does in
# `tests/test_messages.py`, and never at an end or beside a space.
PERSIAN = "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645"
FLAME = "\u2764\ufe0f\u200d\U0001f525"
FAMILY = "\U0001f468\u200d\U0001f469\u200d\U0001f467"


def tags(letters):
    """`letters` as invisible tag characters, with the cancel tag that ends a flag."""
    return "".join(chr(0xE0000 + ord(letter)) for letter in letters) + "\U000e007f"


# One row for each character that decides the boundary. `str.isprintable()` alone refuses the joiner of a Persian
# word, the no-break space of a phone keyboard and the ideographic space of East Asian text, and a person must see all
# of what is asked, so nothing else invisible passes beside them.
SEEN = (
    ("a plain word", "shelf notes", True),
    ("a no-break space", "shelf\u00a0notes", True),
    ("a narrow no-break space", "shelf\u202fnotes", True),
    ("an ideographic space", "shelf\u3000notes", True),
    ("a Persian word with one joiner", PERSIAN, True),
    ("a flame over a heart", FLAME, True),
    ("a family of emoji", FAMILY, True),
    ("the flag of England", "\U0001f3f4" + tags("gbeng"), True),
    ("the flag of Scotland", "\U0001f3f4" + tags("gbsct"), True),
    ("the flag of Wales", "\U0001f3f4" + tags("gbwls"), True),
    ("hidden tag text after a black flag", "\U0001f3f4" + tags("hidden"), False),
    ("tags left after a flag", "\U0001f3f4" + tags("gbeng") + tags("gbsct"), False),
    ("a control character", "shelf\x00notes", False),
    ("a zero width space", "shelf\u200bnotes", False),
    ("a bidi override", "shelf\u202enotes", False),
    ("a tag character", "shelf\U000e0041notes", False),
    ("two joiners in a row", "shelf\u200d\u200dnotes", False),
    ("a joiner at the start", "\u200cshelf", False),
    ("a joiner at the end", "shelf\u200d", False),
    ("a joiner beside a space", "shelf\u200c notes", False),
)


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

    def test_the_characters_that_a_person_can_see(self):
        # One row of `SEEN` for each of these characters, as the label of a question and as a typed answer.
        for name, text, fits in SEEN:
            with self.subTest(name):
                asked = form(words={**field("words"), "label": text})
                self.assertEqual(entry_problem(asked) is None, fits)
                if fits:
                    _check_answer(asked, {"words": text})
                else:
                    with self.assertRaises(MessageError):
                        _check_answer(form(), {"words": text})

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


class CardTests(unittest.TestCase):
    """The one table of characters on the two paths that build a card from what an agent sent: the hook of Claude Code
    and the request of Codex. Each of the two holds the text as it came or the request gets no entry at all and stays
    in the terminal, so an allowed character must reach the card and a refused one must keep it out."""

    def test_the_question_of_claude_reaches_its_card(self):
        for name, text, fits in SEEN:
            with self.subTest(name):
                asked = questions_of({"questions": [{"question": text,
                                                     "options": [{"label": "The one about the shed"}]}]}, "Question")
                self.assertEqual(asked is not None, fits)
                if fits:
                    # The hook shows the parts and the fields of the entry it built, and the relay takes the message
                    # only when the entry has this shape.
                    self.assertEqual(asked[1][0]["label"], text)
                    said = opening("ask-shelf", {"Tool": "AskUserQuestion", **asked[0], "Folder": "/srv/workshop"},
                                   False, 60, fields=asked[1], kind="question")
                    self.assertIsNotNone(said)
                    self.assertEqual((said["context"]["Question"], "cut" in said), (text, False))

    def test_the_question_of_codex_reaches_its_card(self):
        schema = {"type": "object", "properties": {"words": {"type": "string", "title": "The words"}}, "required": []}
        for name, text, fits in SEEN:
            with self.subTest(name):
                card = _elicitation_card({"serverName": "shelf", "message": text, "mode": "form",
                                          "requestedSchema": schema})
                self.assertEqual(card is not None and _whole({"id": "ask-shelf", **card}), fits)

    def test_an_approval_keeps_the_limit_of_one_line_of_a_producer(self):
        # `opening` shortens the biggest part by a tenth until the relay takes the message, and it counts from the
        # smaller of the text and the bound of its kind: `MAX_LINE`, one line of a producer, for an approval, and
        # `MAX_FORM` for a plan. The text is over both, so each of the two is cut once and then fits and only the
        # refusal stays; an approval keeps nine tenths of `MAX_LINE`, which binds here, and a plan nine tenths of
        # `MAX_FORM`.
        text = "touch " + "x" * MAX_LINE
        for name, kind, limit in (("an approval", None, MAX_LINE), ("a plan", "plan", MAX_FORM)):
            with self.subTest(name):
                label = "Command" if kind is None else "Plan"
                said = opening("ask-shelf", {"Tool": "Bash" if kind is None else "ExitPlanMode", label: text,
                                             "Folder": "/srv/workshop"}, False, 60, kind=kind)
                self.assertIsNotNone(said)
                self.assertEqual((said["cut"], [choice["id"] for choice in said["choices"]]), (True, ["deny"]))
                self.assertEqual(said["context"][label],
                                 text[:min(len(text), limit) * 9 // 10]
                                 + f"\n[shortened: 1 line, {len(text)} characters in all]")


def options(count):
    """`count` options, each with a value and a label of its own."""
    return [{"value": f"option-{index}", "label": f"Option {index}"} for index in range(count)]


def without(row, key):
    """`row` without `key`."""
    return {name: value for name, value in row.items() if name != key}


if __name__ == "__main__":
    unittest.main()
