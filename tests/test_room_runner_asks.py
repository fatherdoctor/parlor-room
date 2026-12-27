"""More asks than one call of a runner answers, with the real controller and the real runner.

The room is that of `test_room_whole.py`. All names and messages are invented.
"""

import os
import unittest

try:
    from . import test_room_whole as whole
except ImportError:
    import test_room_whole as whole


class ManyAsksTests(whole.RoomCase):
    def test_a_busy_runner_answers_every_one_of_nine_asks(self):
        # The runner works on a long call, so it puts off each ask that comes meanwhile.
        held = self.room.runner.take_lock()
        try:
            for number in range(9):
                self.now += whole.MINUTE / 4  # A device has five messages a minute.
                self.room.say(f"@planner question {number}")
            self.room.look()
        finally:
            os.close(held)

        def answered():
            self.later(1)
            return len(self.room.replies()) == 9

        whole.until(answered, "the runner left an ask unanswered", seconds=40)
        self.assertEqual(self.room.rows("SELECT trigger_id FROM reply_triggers WHERE state = 'open'"), [])


if __name__ == "__main__":
    unittest.main()
