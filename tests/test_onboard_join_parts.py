"""`SocketFolderTests` of `test_onboard_join.py`, split so that each file stays under 600 counted lines. Every name is
invented."""

import os
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room import registry
from parlor_room.onboard import claude_permissions, find, join, member_files
from parlor_room.onboard.claude_permissions import MARK as PERMISSIONS_MARK


@unittest.skipUnless(hasattr(socket, "SO_PEERCRED") and os.geteuid(), "requires an unprivileged account")
class SocketFolderTests(unittest.TestCase):
    """The folder of the sockets that `join` chooses, for a Claude link that can offer page permissions: the room
    for the producer socket of the hook, the longest path of the link, must fit. A folder of the grant that cannot
    hold it gives way to a shorter one that the grant covers; the folder of a `--site` link is the one the person
    named, so there `join` stops, but only while the page answers are on. Each failure names the too-long path and
    the cure."""

    LONG, SHORT = 85, 40  # the lengths of the folders below; the producer name adds eleven more bytes

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="socket-", dir="/tmp"))).resolve()

    def folder(self, length):
        """A folder of exactly `length` characters, owned by this account and no one else."""
        path = self.root / ("f" * (length - len(str(self.root)) - 1))
        path.mkdir(mode=0o700, exist_ok=True)
        return path

    def choose(self, program, offset, first, roots, identifier):
        """The folder that `Join.sockets_folder` chooses: the default socket folder and the links lie in the folder
        of `first` characters, and each of `roots` is a further folder of the grant."""
        first, roots = self.folder(first), [self.folder(length) for length in roots]
        uid = os.geteuid() + offset
        grant = registry.Grant({"uid": uid, "dir": str(first), "providers": ["claude", "gemini"],
                                "roots": [str(folder) for folder in [first, *roots]], "max_sessions": 4, "send": True})
        agent = find.Agent(program, os.getpid(), 1, str(self.root), "Rivet", str(self.root / "c.jsonl"),
                           None, None, "%1", None, True)
        joined = join.Join(agent, [], join.Place(first, str(first / "member"), uid, grant))
        joined.record = member_files.Record(first, identifier, program, "Rivet", str(self.root))
        with patch.object(join, "socket_folder", return_value=first):
            return joined.sockets_folder()

    def test_the_folder_holds_the_whole_producer_path(self):
        cases = (
            # the name, the program, the account of the page, the first folder, further roots, the ID, what fits
            ("the producer path fits", "claude", 1, self.SHORT, [], "claude-rivet", self.SHORT),
            ("a shorter eligible folder comes after a long one", "claude", 1, self.LONG, [self.SHORT],
             "claude-rivet", self.SHORT),
            ("no folder fits the producer path", "claude", 1, self.LONG, [], "claude-rivet", None),
            ("a non-Claude link at the same base path length", "gemini", 1, self.LONG, [], "gemini-rivet", self.LONG),
            ("a Claude link of the same account", "claude", 0, self.LONG, [], "claude-rivet", self.LONG),
        )
        for name, program, offset, first, roots, identifier, wanted in cases:
            with self.subTest(name):
                if wanted is None:
                    with self.assertRaises(join.Stop) as stopped:
                        self.choose(program, offset, first, roots, identifier)
                    text = str(stopped.exception)
                    self.assertIn(str(self.folder(self.LONG) / "claude-rivet-write-permission"), text)
                    self.assertIn("shorter", text)
                else:
                    self.assertEqual(self.choose(program, offset, first, roots, identifier), self.folder(wanted))

    def test_the_site_folder_holds_the_producer_path_while_page_answers_are_on(self):
        """The `--site` link of a Claude agent whose page is another account is the one that really binds the
        producer socket, and its folder is the one the person named: no grant gives a shorter one to fall back on.
        When the producer path does not fit and the page answers are on, `join` stops and names the path and the
        cure. With the answers off, and for a link that cannot offer them, the folder stays as it is."""
        cases = (
            # the name, the program, the account of the page, the answers are on, the folder length, what happens
            ("the producer path fits", "claude", 1, True, self.SHORT, self.SHORT),
            ("the folder is too long for the producer path", "claude", 1, True, self.LONG, None),
            ("the same folder with the answers off", "claude", 1, False, self.LONG, self.LONG),
            ("a non-Claude link at the same base path length", "gemini", 1, True, self.LONG, self.LONG),
            ("a Claude link of the same account", "claude", 0, True, self.LONG, self.LONG),
        )
        for name, program, offset, answers, length, wanted in cases:
            with self.subTest(name):
                folder = self.folder(length)
                (folder / PERMISSIONS_MARK).unlink(missing_ok=True)
                if answers:
                    (folder / PERMISSIONS_MARK).touch()
                agent = find.Agent(program, os.getpid(), 1, str(self.root), "Rivet", str(self.root / "c.jsonl"),
                                   None, None, "%1", None, True)
                joined = join.Join(agent, [], join.Place(folder, str(self.root / "member"), os.geteuid() + offset,
                                                         page_decides=False))
                joined.record = member_files.Record(folder, f"{program}-rivet", program, "Rivet", str(self.root))
                if wanted is None:
                    with self.assertRaises(join.Stop) as stopped:
                        joined.sockets_folder()
                    text = str(stopped.exception)
                    self.assertIn(str(self.folder(self.LONG) / "claude-rivet-write-permission"), text)
                    self.assertIn("shorter", text)
                else:
                    self.assertEqual(joined.sockets_folder(), folder)

    def test_permissions_on_names_a_producer_path_that_is_too_long(self):
        """The same limit for a link already on disk: `permissions on` refuses, names the path and the shorter
        folder, and writes nothing."""
        record = member_files.Record(self.root / "agent", "claude-rivet", "claude", "Rivet", str(self.root))
        record.folder.mkdir(mode=0o700)
        member_files.put(record.path("session.json"), {"caller_uid": os.geteuid() + 1,
                                                       "gate_socket": str(self.folder(self.LONG) / "claude-rivet-write")})
        member_files.put(record.path("helper.json"), {"link": str(self.root / "claude-rivet.json")})
        with self.assertRaises(ValueError) as refused:
            claude_permissions.turn_on(record)
        text = str(refused.exception)
        self.assertIn(str(self.folder(self.LONG) / "claude-rivet-write-permission"), text)
        self.assertIn("shorter", text)
        self.assertFalse(record.path(PERMISSIONS_MARK).exists())
        self.assertFalse(record.path(claude_permissions.SETTINGS).exists())


if __name__ == "__main__":
    unittest.main()
