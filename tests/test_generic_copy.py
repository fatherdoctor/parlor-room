import re
import unittest
from pathlib import Path


class GenericCopyTests(unittest.TestCase):
    def test_product_has_no_deployment_vocabulary(self):
        product = Path(__file__).resolve().parents[1]
        vocabulary = product.parent / "tools" / "parlor_room_copy_terms.txt"
        if not vocabulary.is_file():
            self.skipTest("Repository vocabulary is available only in the source checkout")
        terms = [line.strip() for line in vocabulary.read_text().splitlines() if line.strip()]
        self.assertTrue(terms)
        pattern = re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, terms)) + r")(?!\w)", re.IGNORECASE)
        matches = []
        for path in sorted(product.rglob("*")):
            if path.is_symlink() or not path.is_file():
                continue
            try:
                contents = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            for number, line in enumerate(contents.splitlines(), 1):
                if pattern.search(line):
                    matches.append(f"{path.relative_to(product)}:{number}")
        self.assertEqual(matches, [])
