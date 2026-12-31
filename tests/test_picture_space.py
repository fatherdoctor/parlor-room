"""Retention and admission in the agent account's picture folder."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room import pictures
from test_pictures import png


class PictureSpaceTests(unittest.TestCase):
    def test_owner_budget(self):
        for action in ("sweep", "admit", "refuse"):
            with self.subTest(action=action), tempfile.TemporaryDirectory() as root:
                folder = Path(root) / "pictures"
                owner = pictures.Owner(folder)
                data = png()
                ids = [owner.issue(data, "Shelf", "rivet", call) for call in ("call-1", "call-2", "call-3")]
                for picture_id, days in zip(ids, (3, 2, 0)):
                    stamp = time.time() - days * pictures.ROOM_SECONDS
                    for path in folder.glob(f"{picture_id}.*"):
                        os.utime(path, (stamp, stamp))
                size = sum(path.stat().st_size for path in folder.glob(f"{ids[0]}.*"))
                before = {path.name for path in folder.iterdir()}
                limits = {"sweep": 2 * size, "admit": 3 * size, "refuse": size}
                with patch.object(pictures, "TOTAL_BYTES", limits[action]):
                    if action == "refuse":
                        with self.assertRaises(pictures.Refusal) as caught:
                            owner.issue(data, "Shelf", "rivet", "call-4")
                        self.assertEqual(caught.exception.code, 507)
                        expected = {name for name in before if name.startswith(ids[2])}
                    else:
                        expected = {name for name in before if not name.startswith(ids[0])}
                        if action == "sweep":
                            owner.sweep()
                        else:
                            added = owner.issue(data, "Shelf", "rivet", "call-4")
                            expected.update(f"{added}.{ext}" for ext in ("png", "txt", "json"))
                self.assertEqual({path.name for path in folder.iterdir()}, expected)
                self.assertEqual(owner.redeem(ids[2], "rivet", "call-3"), (data, "Shelf"))
