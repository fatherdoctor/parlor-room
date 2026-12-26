"""Synthetic token-shape masking tests (all test values built at run time)."""

import secrets
import unittest

from parlor_room.masking import MASKED, mask_text


def _sample_shapes():
    tail40 = "x" * 40
    hex32 = secrets.token_hex(16)
    return [
        ("ghp", ("gh" + "p_") + tail40),
        ("gho", ("gh" + "o_") + hex32),
        ("ghu", ("gh" + "u_") + tail40),
        ("ghs", ("gh" + "s_") + hex32),
        ("ghr", ("gh" + "r_") + tail40),
        ("ghs_stateless", ("gh" + "s_") + "123456_" + ("ey" + "J" + "a" * 33) + "."
         + ("ey" + "J" + "b" * 200) + "." + "c" * 86),
        ("github_pat", ("github" + "_pat_") + tail40),
        ("glpat", ("gl" + "pat-") + hex32),
        ("slack", ("xo" + "xb-") + "1234567890-abcdef1234"),
        ("anthropic", ("sk-" + "ant-") + tail40),
        ("openai_proj", ("sk-" + "proj-") + hex32),
        ("openai_sk", ("s" + "k-") + tail40),
        ("google", ("AI" + "za") + tail40),
        ("aws_akia", ("AK" + "IA") + "A1B2C3D4E5F6G7H8"),
        ("aws_asia", ("AS" + "IA") + "Z9Y8X7W6V5U4T3S2"),
        ("stripe_sk", ("sk_" + "live_") + hex32),
        ("stripe_rk", ("rk_" + "live_") + tail40),
        ("npm", ("np" + "m_") + tail40),
        ("pypi", ("py" + "pi-") + tail40),
        ("hf", ("h" + "f_") + hex32),
        ("jwt", ("ey" + "J" + "a" * 10) + "." + ("ey" + "J" + "b" * 10) + "." + hex32),
    ]


class MaskingTests(unittest.TestCase):
    def test_each_shape_is_masked_in_sentence_header_and_url(self):
        for name, value in _sample_shapes():
            with self.subTest(shape=name):
                sentence = f"before {value} after"
                masked = mask_text(sentence)
                self.assertEqual(masked, f"before {MASKED} after")
                self.assertNotIn(value, masked)
                self.assertEqual(mask_text(masked), masked)

                header = f"Authorization: Bearer {value}"
                self.assertEqual(mask_text(header), f"Authorization: Bearer {MASKED}")

                url = f"https://example.test/api?k={value}&v=1"
                self.assertEqual(mask_text(url), f"https://example.test/api?k={MASKED}&v=1")

    def test_each_shape_is_masked_after_json_escapes_and_color_codes(self):
        edges = [r"\n", r"\t", r"\r", r"\b", r"\f", r"\u000a", r"\u001b", "[31m", "[01;31m", "[K"]
        for name, value in _sample_shapes():
            for edge in edges:
                with self.subTest(shape=name, edge=edge):
                    raw = f"prefix{edge}{value}[0m"
                    self.assertEqual(mask_text(raw), f"prefix{edge}{MASKED}[0m")

    def test_long_tokens_are_masked_in_full(self):
        prefix = "gh" + "p_"
        value = prefix + "x" * 255 + prefix + "x" * 40
        self.assertEqual(mask_text(value), MASKED)
        self.assertEqual(mask_text(mask_text(value)), MASKED)

        prefix = "ey" + "J"
        value = f"{prefix}{'a' * 35}.{prefix}{'b' * 600}.{'c' * 86}"
        self.assertEqual(mask_text(value), MASKED)

    def test_jwt_header_can_contain_another_prefix(self):
        prefix = "ey" + "J"
        for tail in ("b", "bbbb"):
            with self.subTest(tail=tail):
                value = f"{prefix}aaaa-{prefix}{tail}.{prefix}cccc.dddddddd"
                self.assertEqual(mask_text(f"before {value} after"), f"before {MASKED} after")

    def test_non_tokens_and_non_strings_come_back_unchanged(self):
        cases = [
            ("empty", ""),
            ("masked", MASKED),
            ("short_ghp", ("gh" + "p_") + "x" * 10),
            ("short_sk", ("s" + "k-") + "x" * 12),
            ("short_glpat", ("gl" + "pat-") + "x" * 10),
            ("short_aws", ("AK" + "IA") + "ABC123"),
            ("short_jwt", ("ey" + "Jaaa") + "." + ("ey" + "Jbbb") + ".ccc"),
            ("commit_sha", "a" * 40),
            ("uuid", "123e4567-e89b-12d3-a456-426614174000"),
            ("word_risk", "risk-" + "x" * 40),
            ("bracketed_word", "[a" + ("s" + "k-") + "x" * 40),
            ("plain_url_creds", "https://" + "alice" + ":" + "sample-" + "pass-12345" + "@" + "example.test/path"),
            ("path", "/home/user/project/file.py"),
            ("base64_blob", "QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVowMTIzNDU2Nzg5+/=="),
            ("none", None),
            ("int", 42),
        ]
        for name, sample in cases:
            with self.subTest(case=name):
                self.assertEqual(mask_text(sample), sample)

    def test_tokens_directly_after_a_word_character(self):
        tail40 = "x" * 40
        pat = "github" + "_pat_"
        glued = [
            *(("gh" + kind + "_", ("gh" + kind + "_") + "x1" * 18) for kind in "pour"),
            ("github_pat", pat + "x" * 22 + "_" + "x" * 59),
            ("ghp without a digit", ("gh" + "p_") + tail40),
            ("glpat", ("gl" + "pat-") + secrets.token_hex(9) + "Xy"),
            ("glpat in lower case", ("gl" + "pat-") + secrets.token_hex(16)),
        ]
        cases = [
            (f"{name} after {before}", f"{before}{value} after", f"{before}{MASKED} after")
            for name, value in glued
            for before in ("a", "Z", "7", "_", "my_", "é")
        ]
        stays = [
            # Ordinary words can make these two shapes, so they keep the word edge.
            ("word and hash", "highs_" + "a1b2" * 10),
            ("word and camelCase", "highs_" + "andLowsOfTheTemperatureOverTheLastSevenDays"),
            ("slug", "ta" + "sk-" + "ant-colony-optimization-for-routing"),
            ("snake_case highs", "daily_highs_and_lows_of_the_temperature_over_the_last_week"),
            ("snake_case ghp", "my_" + ("gh" + "p_") + "x1" * 20 + "_name"),
            ("test name ghp", "load_" + ("gh" + "p_") + "returnsNothingWhenTheTokenFileIsMissing"),
            ("test name ghp with a number", "load_" + ("gh" + "p_") + "returnsNothingWhenTheHTTPStatusIs404"
             + "OrTheFileIsMissing"),
            ("slug glpat", "rotate_" + ("gl" + "pat-") + "expiration-reminder-for-2026"),
            ("slug glpat with capitals", "rotate_" + ("gl" + "pat-") + "Expiration-Reminder-2026-For-All-Users"),
            ("slug glpat with camelCase", "rotate_" + ("gl" + "pat-") + "expirationReminderForTheNextYear-v2"),
            ("base64url ghp", "QUJD" + ("gh" + "p_") + "A1b2" * 10 + "-" + "A1b2" * 10),
            ("snake_case pat", "rotate_" + pat + "expiration_reminder_days"),
            ("test name pat", "load_" + pat + "returnsNothingWhenFileIsMissing"),
            ("base64 ghp", "QUJD" + "ghp" + "A1b2" * 20 + "+/=="),
            ("base64 glpat", "QUJD" + "glpat" + "+" + "A1b2" * 20 + "=="),
            ("other shape", "a" + ("np" + "m_") + tail40),
        ]
        cases.extend((name, text, text) for name, text in stays)
        # Long input: many prefixes in one run, as a token and as a near miss.
        count = 1024 * 1024 // 7
        cases.append(("long glpat run", "a" + ("gl" + "pat-" + "X") * count, "a" + MASKED))
        long_text = "a" + ("gl" + "pat_" + "gl" + "pat-" + "x_") * (count // 2)
        cases.append(("long glpat near misses", long_text, long_text))
        long_text = ("_" + pat + "x" * 22 + "_" + "x" * 58) * (count // 13)
        cases.append(("long pat near misses", long_text, long_text))
        long_text = "a" + ("gh" + "p_" + "xxx") * count
        cases.append(("long ghp near misses", long_text, long_text))
        for name, text, expected in cases:
            with self.subTest(case=name):
                self.assertTrue(mask_text(text) == expected)

    def test_one_mib_near_misses_come_back_unchanged(self):
        chunk = (
            ("gh" + "p_") + "x" * 12 + " "
            + ("ey" + "J" + "a" * 20) + "." + ("ey" + "J" + "b" * 20) + " "
            + "[31mrisk-" + "x" * 20 + r"\n" + ("s" + "k-") + "y" * 12 + " "
        )
        big = chunk * ((1024 * 1024 // len(chunk)) + 1)
        self.assertGreaterEqual(len(big), 1024 * 1024)
        self.assertEqual(mask_text(big), big)

        big = ("-ey" + "Jaaaa") * (1024 * 1024 // 8)
        self.assertEqual(mask_text(big), big)

    def test_a_long_color_code_is_an_edge(self):
        value = ("gh" + "p_") + "x" * 40
        for code in ("[38;2;255;255;255;48;2;0;0;0m", "[" + "0;" * 32 + "31m"):
            with self.subTest(code=code):
                self.assertEqual(mask_text(code + value), code + MASKED)


if __name__ == "__main__":
    unittest.main()
