"""Contrast of every color pair the page uses, in the Dark and the Light scheme.

The colors live as tokens in two blocks of app.css, the first stylesheet the page links. Each pair below names the tokens of one surface: text on its
background, or a control or outline against what is next to it. Normal text needs 4.5:1. A graphic that carries
meaning (a status dot, a focus outline, the send button) needs 3:1.
"""
import json
import re
import unittest
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "parlor_room" / "web"
# Every stylesheet index.html links, in page order: a rule moved to a new file stays checked.
STYLESHEETS = re.findall(r'<link rel="stylesheet" href="/([^"]+)">', (WEB / "index.html").read_text())
CSS = "\n".join((WEB / name).read_text() for name in STYLESHEETS)
COLOR = re.compile(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(")
TEXT, GRAPHIC = 4.5, 3.0

# (foreground, background, minimum, where the page uses it)
PAIRS = (
    *(("text", surface, TEXT, "messages, titles and buttons") for surface in
      ("page", "panel", "raised", "current", "bubble", "approval")),
    *(("muted", surface, TEXT, "labels, times, placeholders and code copy") for surface in
      ("page", "panel", "raised", "current", "bubble")),
    *(("hover-muted", surface, TEXT, "transcript disclosure hover and focus") for surface in ("page", "bubble")),
    *(("accent", surface, TEXT, "links and activity text") for surface in ("page", "panel", "raised", "bubble")),
    ("accent", "mark", TEXT, "the wordmark"),
    ("on-accent", "accent", TEXT, "primary buttons"),
    ("on-send", "send", TEXT, "the send arrow"),
    *(("amber", surface, TEXT, "working status") for surface in ("page", "panel", "approval")),
    *(("error", surface, TEXT, "errors and failed steps") for surface in ("page", "panel", "bubble")),
    ("ok", "raised", GRAPHIC, "the copy check mark"),
    *(("accent", surface, GRAPHIC, "focus outlines") for surface in ("page", "panel", "raised")),
    *((dot, "panel", GRAPHIC, "the status dot") for dot in ("ok", "amber", "error", "muted")),
    ("send", "panel", GRAPHIC, "the send button"),
)


def block(selector):
    match = re.search(re.escape(selector) + r"\s*\{(.*?)\n\}", CSS, re.S)
    if not match:
        raise AssertionError(f"app.css has no {selector} block")
    return match.group(0), dict(re.findall(r"--([a-z-]+):\s*([^;]+);", match.group(1)))


DARK_BLOCK, DARK = block(":root")
LIGHT_BLOCK, LIGHT_CHANGES = block(':root[data-scheme="light"]')
SCHEMES = {"dark": DARK, "light": {**DARK, **LIGHT_CHANGES}}


def luminance(hex_color):
    digits = hex_color.lstrip("#")
    if len(digits) != 6:
        raise ValueError(f"Use six-digit hex for a contrast token: {hex_color}")
    channels = [int(digits[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(first, second):
    high, low = sorted((luminance(first), luminance(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


class ThemeContrastTest(unittest.TestCase):
    def test_formula_matches_known_values(self):
        self.assertAlmostEqual(contrast("#000000", "#ffffff"), 21.0, places=2)
        self.assertAlmostEqual(contrast("#777777", "#ffffff"), 4.48, places=2)
        self.assertEqual(contrast("#123456", "#123456"), 1.0)

    def test_every_pair_meets_its_minimum_in_both_schemes(self):
        for scheme, tokens in SCHEMES.items():
            for foreground, background, minimum, where in PAIRS:
                with self.subTest(scheme=scheme, pair=f"{foreground} on {background}"):
                    ratio = contrast(tokens[foreground], tokens[background])
                    self.assertGreaterEqual(ratio, minimum, f"{where}: {ratio:.2f}:1 in {scheme}")

    def test_light_scheme_sets_every_token(self):
        # A token the light block forgot would show its dark value on a light page.
        self.assertEqual(set(LIGHT_CHANGES), set(DARK))
        self.assertIn("color-scheme: light;", LIGHT_BLOCK)

    def test_colors_live_only_in_the_token_blocks(self):
        rest = CSS.replace(DARK_BLOCK, "").replace(LIGHT_BLOCK, "")
        self.assertEqual(COLOR.findall(rest), [], "use a token from the :root blocks")
        scripts = ("app.js", "markdown.js", "transcript-view.js", "device-prefs.js", "settings.js", "session-details.js")
        for name in (*scripts, *sorted(path.name for path in WEB.glob("ui-*.js"))):
            with self.subTest(file=name):
                self.assertEqual(COLOR.findall((WEB / name).read_text()), [])

    def test_browser_bar_matches_the_header(self):
        theme = (WEB / "theme.js").read_text()
        for scheme, tokens in SCHEMES.items():
            with self.subTest(scheme=scheme):
                self.assertIn(f'{scheme}: "{tokens["panel"]}"', theme)
        html = (WEB / "index.html").read_text()
        self.assertIn(f'<meta name="theme-color" content="{DARK["panel"]}">', html)
        self.assertIn('<meta name="color-scheme" content="dark light">', html)
        manifest = json.loads((WEB / "app.webmanifest").read_text())
        self.assertEqual((manifest["theme_color"], manifest["background_color"]), (DARK["panel"], DARK["page"]))


if __name__ == "__main__":
    unittest.main()
