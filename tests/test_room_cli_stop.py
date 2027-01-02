"""The member command says to stop when the room ends the work of the member."""

import contextlib
import io
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room.room import cli


class MemberStopTests(unittest.TestCase):
    def refused(self, code, error):
        """Run one command whose answer is this refusal; return its status and its standard error."""
        def stop(_args):
            raise cli.Refused(code, error)
        with (patch.object(cli.socket, "SO_PEERCRED", 0, create=True),
              contextlib.redirect_stderr(said := io.StringIO())):
            status = cli.run(SimpleNamespace(verb="post", action=stop))
        return status, said.getvalue()

    def test_a_refusal_that_ends_the_work_says_to_stop(self):
        # (what the room answers, whether the line says to stop)
        table = (((403, "muted"), True), ((403, "member_not_active"), True), ((409, "trigger_cancelled"), True),
                 ((409, "trigger_consumed"), False), ((429, "reply_rate_limited"), False))
        for (code, error), says in table:
            with self.subTest(error=error):
                status, said = self.refused(code, error)
                self.assertEqual((status, f"{code} {error}" in said), (1, True))
                self.assertEqual("stop" in said, says)


if __name__ == "__main__":
    unittest.main()
