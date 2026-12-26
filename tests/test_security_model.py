"""The route tables of docs/security-model.md hold the policy of `routes.PERMISSIONS`: each route once, with its role
and whether it can ask for a touch."""

import re
import unittest
from pathlib import Path

from parlor_room import routes


PAGE = Path(__file__).resolve().parents[1] / "docs" / "security-model.md"
ROW = re.compile(r"^\| `(GET|POST) (/api/[^` ]+)` \| ([^|]+) \| ([^|]+) \| [^|]+ \|$", re.MULTILINE)


class SecurityModelTests(unittest.TestCase):
    def test_page_lists_every_route_with_its_role(self):
        routes.load_table()  # A module can add rows of its own to PERMISSIONS when it is loaded.
        rows = ROW.findall(PAGE.read_text(encoding="utf-8"))
        listed = {(method, path): (role, touch != "No") for method, path, role, touch in rows}
        self.assertEqual(len(rows), len(listed), "a route is listed twice")
        self.assertEqual(listed, {key: (routes.permission_role(row) or "none", routes.permission_touch(row))
                                  for key, row in routes.PERMISSIONS.items()})


if __name__ == "__main__":
    unittest.main()
