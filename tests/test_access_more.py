"""A name that is replaced on `parlor_room.access` still reaches the code that uses it, also code in another file."""

import re
import unittest
from unittest.mock import patch

from parlor_room import access

ANDROID = "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0"
IPAD = "Mozilla/5.0 (iPad; CPU OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148"
NOTHING = re.compile(r"(?!)")
LINK = {"invitations": [{"account": "a"}]}


class ReplacedNameTests(unittest.TestCase):
    def test_a_name_replaced_on_access_reaches_its_users(self):
        phone = ANDROID + " Mobile Safari/537.36"
        for name, value, call, before, after in (
                ("MAX_BROWSER_TEXT", 10, lambda: access.seen_from(phone), "android-phone", None),
                ("_PLATFORM", NOTHING, lambda: access.seen_from(phone), "android-phone", None),
                ("_PRODUCTS", NOTHING, lambda: access.seen_from(phone), "android-phone", None),
                ("_BROWSER", NOTHING, lambda: access.seen_from(phone), "android-phone", None),
                ("_MOBILE", NOTHING, lambda: access.seen_from(phone), "android-phone", "android-tablet"),
                ("_HOME_SCREEN", NOTHING, lambda: access.seen_from(IPAD), "ipad", None),
                ("HOME_SCREEN_DEVICES", (), lambda: access.seen_from(IPAD), "ipad", None),
                ("SEEN", {}, lambda: access._named({"seen": "ipad"}), ("iPad", "tablet"), (None, None)),
                ("digest", lambda text: "b" * 64, lambda: access.public_id("a"), access.digest("a")[:12], "b" * 12)):
            with self.subTest(name):
                self.assertEqual(call(), before)
                with patch.object(access, name, value):
                    self.assertEqual(call(), after)

    def test_a_replaced_rule_of_links_reaches_the_rows_that_count(self):
        for ended, count in ((None, 1), ("gone", 0)):
            with self.subTest(ended=ended), patch.object(access, "link_ended", return_value=ended):
                self.assertEqual(len(access._active(LINK, "invitations", 0)), count)


if __name__ == "__main__":
    unittest.main()
