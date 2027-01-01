"""How long the folder of a `--site` link can be: the messages need the send socket alone, and only the page answers need
the longer path of the producer socket. Every name is invented."""

import os
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room.onboard import claude_permissions, find, join, member_files


@unittest.skipUnless(hasattr(socket, "SO_PEERCRED") and os.geteuid(), "requires an unprivileged account")
class LongSiteFolderTests(unittest.TestCase):
    def joined(self, root, program, size):
        """A join to the page of another account, in a folder where the path of the send socket has `size` bytes."""
        identifier = f"{program}-rivet"
        ending = f"/{identifier}-{'read' if program == 'codex' else 'write'}"
        links = root / ("f" * (size - len(ending) - len(str(root)) - 1))
        links.mkdir(mode=0o700)
        agent = find.Agent(program, os.getpid(), 1, str(root), "Rivet", str(root / "c.jsonl"), None, None, "%1", None, True)
        step = join.Join(agent, [], join.Place(links, str(root / "member"), os.geteuid() + 1, page_decides=False))
        folder = root / "agent"
        folder.mkdir(mode=0o700)
        step.record = member_files.Record(folder, identifier, program, "Rivet", str(root))
        # The registration without a real pane: what `permissions on` reads of it.
        step.terminal = lambda: {"caller_uid": step.place.uid, "gate_socket": step.sockets["write"]}
        return step

    def test_a_long_folder_keeps_the_messages_and_refuses_only_the_page_answers(self):
        cases = (
            # the program, the bytes of the send path, the answers are on before, join takes it, answers can be turned on
            ("claude", 96, False, True, True),
            ("claude", 97, False, True, False),
            ("claude", 107, False, True, False),
            ("claude", 108, False, False, False),
            ("claude", 96, True, True, True),
            ("claude", 97, True, False, False),
            ("codex", 107, False, True, False),
            ("codex", 108, False, False, False),
        )
        for program, size, before, accepted, answers in cases:
            with (self.subTest(program=program, size=size, before=before),
                  tempfile.TemporaryDirectory(prefix="site-", dir="/tmp") as root, patch.object(join, "end_helper")):
                step = self.joined(Path(root).resolve(), program, size)
                record, mark = step.record, step.record.path(claude_permissions.MARK)
                if before:
                    mark.touch()
                if not accepted:
                    with self.assertRaisesRegex(join.Stop, "too long.*shorter") as stopped:
                        step.register()
                    self.assertEqual("permissions off rivet" in str(stopped.exception), before)
                    self.assertFalse(record.path("session.json").exists())
                    continue
                step.register()
                self.assertTrue(record.path("session.json").exists())
                self.assertEqual(len(os.fsencode(step.sockets["write"])), size)
                for path in set(step.sockets.values()):
                    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
                        channel.bind(path)
                if program != "claude":
                    continue
                member_files.put(record.path("helper.json"), {"link": str(step.place.links / f"{record.id}.json")})
                if answers:
                    claude_permissions.turn_on(record)
                else:
                    with self.assertRaisesRegex(ValueError, "(?s)cannot be turned on for Rivet.*too long.*shorter"):
                        claude_permissions.turn_on(record)
                self.assertEqual(mark.exists(), answers)


if __name__ == "__main__":
    unittest.main()
