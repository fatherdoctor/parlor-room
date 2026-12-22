"""The mention parser: whom a message names, and every text that names nobody. All names are invented."""

import unittest

from parlor_room.room import mentions
from parlor_room.site_config import RoomMember

from room_fakes import FakeRoom


def member(handle, session=None):
    return RoomMember(session or handle, handle, "ab" * 32)


CLAUDE, GEMINI, CODEX = member("claude-a"), member("gemini-b"), member("codex-c", "session-7")
ROSTER = (CLAUDE, GEMINI, CODEX)


class MentionTests(unittest.TestCase):
    def named(self, body, expected, roster=ROSTER):
        self.assertEqual(mentions.parse(body, roster), expected)

    def only_the_control(self, text, roster=ROSTER):
        """`text` names nobody. The mention in a paragraph before it proves that the parser ran."""
        with self.subTest(text=text):
            self.named("@gemini-b first.\n\n" + text, ["gemini-b"], roster)

    def test_a_message_names_members_by_id_in_the_order_of_the_text(self):
        self.named("@claude-a please review the plan", ["claude-a"])
        self.named("Ask @codex-c, then @claude-a.", ["session-7", "claude-a"])

    def test_a_member_named_twice_is_listed_once(self):
        self.named("@claude-a and @gemini-b, then @claude-a again", ["claude-a", "gemini-b"])

    def test_the_text_around_a_mention(self):
        for text in ("(@claude-a)", "@claude-a's plan", "Thanks @claude-a!", "**@claude-a**", "cc:@claude-a",
                     "Is it done, @claude-a?", "\"@claude-a\"", "one\n@claude-a", "- @claude-a", "# For @claude-a",
                     "one\r\n@claude-a\r\ntwo"):
            with self.subTest(text=text):
                self.named(text, ["claude-a"])
        self.named("@claude-a,@gemini-b", ["claude-a", "gemini-b"])

    def test_mixed_case(self):
        self.named("@Claude-A and @GEMINI-B", ["claude-a", "gemini-b"])
        self.named("@claude-a", ["claude-a"], (member("Claude-A", "claude-a"),))
        # U+212A looks like a K and becomes "k" in lower case, but it is not in a-z.
        self.only_the_control("@\u212Ailo", ROSTER + (member("kilo"),))

    def test_code_names_nobody(self):
        for text in ("`@claude-a`", "`ask @claude-a now`", "``a ` @claude-a ``", "`one\n@claude-a two`",
                     "`` ask @claude-a `",
                     "```\n@claude-a\n```", "```text\n@claude-a\n```", "~~~\n@claude-a\n```\n@claude-a\n~~~",
                     "````\n```\n@claude-a\n````", "```\n@claude-a never closed\n\n@claude-a"):
            self.only_the_control(text)

    def test_text_after_code_names_again(self):
        # In the third text the backslash is inside the code, so it does not escape the closing backtick.
        for text in ("`code` @claude-a", "```\ncode\n```\n@claude-a", "`a\\` @claude-a",
                     "a stray ` and @claude-a", "a stray `\n\n@claude-a, not `this`", "- a stray `\n- @claude-a `"):
            with self.subTest(text=text):
                self.named(text, ["claude-a"])

    def test_a_quote_names_nobody(self):
        for text in ("> @claude-a please review", ">@claude-a", "  > @claude-a", "> > @claude-a", "- > @claude-a",
                     "> ```\n> @claude-a"):
            self.only_the_control(text)
        self.named("> @gemini-b wrote this\n@claude-a do you agree?", ["claude-a"])

    def test_an_escaped_name_names_nobody(self):
        for text in ("\\@claude-a", "Write \\@claude-a to name it", "\\\\@claude-a", "@\\claude-a"):
            self.only_the_control(text)
        # An escaped backtick opens no code.
        self.named("\\` @claude-a \\`", ["claude-a"])

    def test_the_senders_own_handle_names_nobody(self):
        # The caller passes the roster without the sender.
        others = tuple(entry for entry in ROSTER if entry is not CLAUDE)
        self.only_the_control("I am @claude-a", others)

    def test_a_name_that_is_not_on_the_roster_is_text(self):
        for text in ("@nobody-z", "@everyone", "@all", "@operator", "@session-7", "@", "@ claude-a"):
            self.only_the_control(text)
        self.named("@claude-a", [], ())
        self.named("@nobody-z and @claude-a", ["claude-a"])

    def test_a_part_of_a_longer_text_is_not_a_mention(self):
        for text in ("mail@claude-a", "@claude-a.example", "@claude-a@example.test", "@claude-a/tool", "@@claude-a",
                     "https://example.test/@claude-a", "@claude-a1", "@claude-a_1", "@claude-a-", "@claude-a\u00e9"):
            self.only_the_control(text)

    def test_the_length_of_a_handle(self):
        shortest, longest = member("ab"), member("a" * 24)
        self.named(f"@ab @{'a' * 24}", ["ab", "a" * 24], (shortest, longest))
        # Neither rule is bent for a record that did not come from the configuration.
        roster = (GEMINI, member("a"), member("a" * 25), longest)
        self.only_the_control("@a", roster)
        self.only_the_control("@" + "a" * 25, roster)

    def test_an_offline_member_is_named(self):
        # Whether a trigger opens is not the parser's question: fanout.stage asks members.active.
        fakes = FakeRoom()
        fakes.members.active_ids = {"claude-a"}
        with fakes.store.transaction() as tx:
            self.assertFalse(fakes.members.active(tx, "gemini-b"))
        self.named("@gemini-b when you are back", ["gemini-b"])

    def test_more_than_eight_names(self):
        roster = [member(f"agent-{number}") for number in range(10)]
        body = "@nobody-z @agent-0 " + " ".join(f"@agent-{number}" for number in range(10))
        # A repeat and an unknown name use no place.
        self.named(body, [f"agent-{number}" for number in range(8)], roster)

    def test_a_runner_member_is_named_by_its_handle_and_returned_by_its_id(self):
        runner = RoomMember(None, "grok-d", "ab" * 32, member_id="runner-4", kind="runner")
        self.named("@claude-a, then @Grok-D", ["claude-a", "runner-4"], ROSTER + (runner,))
        self.only_the_control("@runner-4", ROSTER + (runner,))

    def test_an_old_handle_names_its_member_until_it_is_the_present_one_of_another(self):
        rivet = RoomMember("rivet", "juniper", "ab" * 32, former=("helper", "gemini-b"))
        for roster in ((rivet, GEMINI), (GEMINI, rivet)):
            self.named("@Helper, then @gemini-b and @juniper",["rivet", "gemini-b"], roster)

    def test_a_record_without_an_id_names_nobody(self):
        self.only_the_control("@grok-d", ROSTER + (RoomMember(None, "grok-d", "ab" * 32),))

    def test_a_whole_room_word_is_never_a_member(self):
        # The configuration refuses both handles. A record that did not come from it does not catch the word.
        roster = ROSTER + (member("everyone"), member("All", "session-8"))
        for text in ("@everyone", "@all", "@Everyone and @ALL"):
            self.only_the_control(text, roster)
        self.named("@everyone and @claude-a", ["claude-a"], roster)

    def test_the_input_is_not_changed(self):
        roster = [CLAUDE, GEMINI]
        self.named("@claude-a", ["claude-a"], roster)
        self.assertEqual(roster, [CLAUDE, GEMINI])


class WholeRoomTests(unittest.TestCase):
    """`{}` stands for the word: each text is read with `@everyone` and with `@all`."""

    def asks(self, expected, *texts):
        for text in texts:
            for word in ("@everyone", "@all"):
                body = text.replace("{}", word)
                with self.subTest(body=body):
                    self.assertIs(mentions.whole_room(body), expected)

    def test_the_module_is_built(self):
        self.assertIs(mentions.BUILT, True)

    def test_each_word_in_a_paragraph_asks_the_room(self):
        self.asks(True, "{}", "{} please answer", "What do you think, {}?", "one\n{}\ntwo", "one\r\n\r\n{}", "({})",
                  "**{}**", "- {}", "# For {}", "@claude-a and {}", "@nobody-z, {}")

    def test_the_case_of_the_word_does_not_matter(self):
        for body in ("@Everyone", "@EVERYONE please", "@All", "@ALL"):
            with self.subTest(body=body):
                self.assertIs(mentions.whole_room(body), True)

    def test_a_text_without_the_word_asks_nobody(self):
        self.asks(False, "", "everyone and all", "@claude-a please review the plan", "@ everyone", "@room")

    def test_the_word_in_code_asks_nobody(self):
        self.asks(False, "`{}`", "`write {} here`", "``a ` {} ``", "`one\n{} two`", "```\n{}\n```",
                  "~~~\n{}\n~~~", "```\n{} never closed\n\n{}")

    def test_the_word_in_a_quote_asks_nobody(self):
        self.asks(False, "> {} please answer", ">{}", "> > {}", "- > {}", "> {}\nI do not agree.")

    def test_an_escaped_word_asks_nobody(self):
        self.asks(False, "\\{}", "Write \\{} to ask the room")

    def test_the_word_after_code_a_quote_or_an_escape_asks_the_room(self):
        self.asks(True, "`{}` {}", "```\n{}\n```\n{}", "> {}\n{}", "\\{} {}", "a stray `\n\n{}, not `this`")

    def test_a_longer_name_is_not_the_word(self):
        self.asks(False, "{}s", "{}-else", "{}-", "{}_1", "{}1", "{}.example", "{}/tool", "{}@example.test",
                  "mail{}", "@{}", "{}\u00e9")
        for body in ("@allan", "@everyones", "@everyone-else", "@al", "@every"):
            with self.subTest(body=body):
                self.assertIs(mentions.whole_room(body), False)

    def test_the_word_counts_after_more_than_eight_names(self):
        names = " ".join(f"@agent-{number}" for number in range(mentions.MAX_MENTIONS + 1))
        self.asks(True, names + " {}")


if __name__ == "__main__":
    unittest.main()
