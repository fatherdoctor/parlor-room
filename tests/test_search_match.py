"""The match of a query in a text, its limits, and the one-line preview. All text is invented."""

import json
import unittest

from parlor_room.messages import MessageError
from parlor_room.search.match import BEFORE, AFTER, Hit, MAX_HITS, MAX_QUERY, MIN_QUERY, Preview, Query


# (query, text) pairs for the quick look, with invented text only: the text matches the query.
PAIRS = [
    ("a.c stands", "see a.c stands here"),      # special characters stand for themselves
    ("café time", "CAFÉ  TIME"),                # case outside ASCII
    ("Élan early", "éLAN early"),
    ("book list", "boo\u212a list"),            # the Kelvin sign stands in for k in the text
    ("ask well", "a\u017fk well"),              # the long s stands in for s
    ("fish bowl", "f\u0131sh bowl"),            # U+0131 stands in for i
    ('note "two"', 'a note "two" here'),        # quotes
]

ABSENT = [
    ("a.c stands", "see a c today"),            # the line holds none of the query's run
    ("harbor lights", "a quiet bay"),
]

# (text, expected before, expected after) for the cut marks around the match "needle".
CUTS = [
    ("x" * BEFORE + "needle", "x" * BEFORE, ""),                    # exactly BEFORE before: no mark
    ("x" * (BEFORE + 1) + "needle", "…" + "x" * BEFORE, ""),        # one over: the mark at the cut end
    ("needle" + "y" * AFTER, "", "y" * AFTER),                      # exactly AFTER after: no mark
    ("needle" + "y" * (AFTER + 1), "", "y" * AFTER + "…"),          # one over: the mark at the cut end
    ("x" * BEFORE + "needle" + "y" * AFTER, "x" * BEFORE, "y" * AFTER),
    ("x" * BEFORE + "needle" + "y" * (AFTER + 1), "x" * BEFORE, "y" * AFTER + "…"),
]


class QueryLengthTests(unittest.TestCase):
    def test_a_query_of_two_to_one_hundred_characters_is_searchable(self):
        Query("ab")
        Query("x" * 100)
        Query("x" * 50 + "\n" + "y" * 49)  # tidies to 100 characters

    def test_a_query_outside_the_length_is_refused_with_one_sentence(self):
        for bad in ("", " ", "   \t\n ", "a", "x" * 101, "x" * 50 + " " + "y" * 51):
            with self.subTest(text=bad), self.assertRaises(MessageError) as raised:
                Query(bad)
            self.assertEqual(str(raised.exception), f"Search for {MIN_QUERY} to {MAX_QUERY} characters.")

    def test_a_query_that_is_not_text_is_refused(self):
        for bad in (None, 5, b"bytes", ["ab"]):
            with self.subTest(text=bad), self.assertRaises(MessageError):
                Query(bad)

    def test_a_query_is_tidied_and_its_ends_are_stripped_before_the_length_is_measured(self):
        query = Query("  north   pier\t")
        self.assertIsNotNone(query.find("a north\n pier day"))
        self.assertIsNotNone(Query("  hi   there \n").find("hi\tthere"))

    def test_the_limits_are_the_ones_the_page_uses(self):
        self.assertEqual((MIN_QUERY, MAX_QUERY, MAX_HITS, BEFORE, AFTER), (2, 100, 50, 40, 120))


class QueryMatchTests(unittest.TestCase):
    def test_every_character_of_the_query_stands_for_itself(self):
        query = Query("a.c [x] 1+1")
        self.assertIsNotNone(query.find("note a.c [x] 1+1=2"))
        for text in ("note abc [x] and 1112", "a.c[x]1+1", "any pattern at all"):
            with self.subTest(text=text):
                self.assertIsNone(query.find(text))

    def test_upper_and_lower_case_are_the_same_outside_ascii_too(self):
        self.assertEqual(Query("café").find("the CAFÉ is warm").match, "CAFÉ")
        self.assertIsNotNone(Query("Élan").find("élan day"))
        self.assertIsNone(Query("cafe").find("café day"))

    def test_one_space_in_the_query_matches_a_run_of_whitespace_in_the_text(self):
        query = Query("north pier")
        self.assertEqual(query.find("the north\n\tpier is quiet").match, "north pier")
        self.assertIsNone(query.find("northpield"))

    def test_find_gives_the_first_match_only(self):
        found = Query("tide").find("high tide then low tide")
        self.assertEqual(found, Preview("high ", "tide", " then low tide"))

    def test_a_preview_is_one_line_and_the_space_between_its_parts_stays(self):
        found = Query("beta").find("  alpha  \n beta\t gamma  ")
        self.assertEqual(found, Preview("alpha ", "beta", " gamma"))

    def test_a_match_at_the_start_or_at_the_end_has_no_side_to_cut(self):
        self.assertEqual(Query("start").find("start of the day"), Preview("", "start", " of the day"))
        self.assertEqual(Query("end").find("the end"), Preview("the ", "end", ""))

    def test_a_match_early_in_a_long_text_keeps_the_text_before_it(self):
        # The slice of `before` starts at 0, not at a negative index from the end of a long text.
        found = Query("alpha").find("the alpha " + "z" * 300 + " tail")
        self.assertEqual(found.before, "the ")

    def test_a_side_is_cut_at_its_limit_and_gets_an_ellipsis_only_when_cut(self):
        for text, before, after in CUTS:
            with self.subTest(text=text):
                self.assertEqual(Query("needle").find(text), Preview(before, "needle", after))

    def test_a_hit_is_frozen_and_its_sender_defaults_to_none(self):
        hit = Hit("m-7", None, "assistant", Preview("a ", "b", " c"), 1790000000)
        self.assertEqual(hit.sender, None)
        self.assertEqual(hit.preview.after, " c")
        with self.assertRaises(AttributeError):
            hit.role = "user"


class MayMatchTests(unittest.TestCase):
    def test_may_match_never_refuses_a_line_that_can_match(self):
        for query_text, text in PAIRS:
            with self.subTest(query=query_text, text=text):
                query = Query(query_text)
                self.assertIsNotNone(query.find(text))
                plain = json.dumps({"t": text}).encode()
                raw = json.dumps({"t": text}, ensure_ascii=False).encode()
                self.assertTrue(query.may_match(plain))
                self.assertTrue(query.may_match(raw))

    def test_may_match_lets_a_line_with_an_escaped_letter_or_digit_through(self):
        """(the query, the JSON line). The run is not in the bytes, and the decoded text holds it."""
        cases = (("needle", rb'{"t": "the n\u0065edle"}'),
                 ("needle", rb'{"t": "the \u004eEEDLE"}'),
                 ("jump", rb'{"t": "a \u006A\u0075\u006D\u0070"}'),
                 ("2048", rb'{"t": "about 2\u003048"}'))
        for query_text, line in cases:
            with self.subTest(line=line):
                query = Query(query_text)
                self.assertIsNotNone(query.find(json.loads(line)["t"]))
                self.assertTrue(query.may_match(line))

    def test_may_match_says_false_for_a_line_without_the_run(self):
        for query_text, text in ABSENT:
            with self.subTest(query=query_text, text=text):
                self.assertFalse(Query(query_text).may_match(json.dumps({"t": text}).encode()))
        query = Query("ba ab")  # equal runs: the first one is the needle
        self.assertFalse(query.may_match(json.dumps({"t": "ab only"}).encode()))
        self.assertTrue(query.may_match(json.dumps({"t": "ba is here"}).encode()))

    def test_may_match_cannot_refuse_when_the_query_has_no_plain_run_left(self):
        for query_text in ("...", "is si"):  # every run dissolves at k, s or i
            with self.subTest(query=query_text):
                self.assertTrue(Query(query_text).may_match(b'{"t": "anything"}'))


if __name__ == "__main__":
    unittest.main()
