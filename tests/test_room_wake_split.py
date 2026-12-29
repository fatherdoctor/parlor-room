"""The split of room/wake.py: `Pass` lives in wake_more.py, and a name replaced on wake.py still reaches its methods.

The setup and the stand-ins are those of `test_room_wake.py`. All members, rooms and messages are invented.
"""

import subprocess
import sys
import unittest
from unittest.mock import patch

from parlor_room.room import store, wake, wake_more

try:
    from . import test_room_wake as base
except ImportError:
    import test_room_wake as base


class Reached(Exception):
    """The code under test used the replacement."""


class Probe:
    """Stands for a module, a class or a number; every use of it raises `Reached`."""

    def used(self, *args, **fields):
        raise Reached

    __getattr__ = __call__ = __index__ = used
    __eq__ = __lt__ = __le__ = __gt__ = __ge__ = used
    __add__ = __radd__ = __sub__ = __rsub__ = used


def trigger(source="mention", number=1):
    return {"trigger_id": f"{number:032x}", "member_id": "claude-a", "trigger_seq": 1, "source": source}


def row(state):
    return {"state": state, "at": base.NOW, "attempt_id": "f0" * 16, "borrowed": 0, "woken": 1, "repeating": 0,
            "reason": None, "earliest": None, "cause": "auto"}


def asleep(room):
    room.waiting = lambda: {"claude-a": [(trigger(), row("deferred"))]}
    return room.asleep()


# Each name of wake.py that the moved methods use, and a call that uses it.
USES = {
    "in_order": lambda room: room.clear(),
    "OPERATOR_SOURCE": lambda room: room.waiting(),
    "EXTERNAL_SOURCE": lambda room: room.covered(room.roster["claude-a"], [(trigger(), None)], "operator"),
    "RUNNER_ASKS": lambda room: room.covered(room.roster["runner-7"], [(trigger(), None)], "auto"),
    "Plan": lambda room: room.wakeable(room.roster["claude-a"], [(trigger(), None)]),
    "Rows": lambda room: room.missed("runner-7", [(trigger(), None)]),
    "Tables": lambda room: room.missed("runner-7", [(trigger(), None)]),
    "Controller": asleep,
    "Message": lambda room: room.notice(room.roster["claude-a"]),
    "Principal": lambda room: room.notice(room.roster["claude-a"]),
    "secrets": lambda room: room.notice(room.roster["claude-a"]),
    "REPEAT_AFTER": lambda room: room.ends(room.roster["runner-7"], [(trigger(), row("sent"))]),
    "STOP_AFTER": lambda room: room.ends(room.roster["claude-a"], [(trigger(), row("repeated"))]),
    "OPEN_SECONDS": lambda room: room.open_wake("claude-a", [(trigger(), row("sent"))]),
    "DEFAULT_LOOK": lambda room: room.plan("claude-a", [(trigger("handoff"), None),
                                                        (trigger("handoff", 2), row("stopped"))]),
    "WakeContext": lambda room: room.plan("claude-a", [(trigger(), None)]),
}


class WakeSplit(base.WakeCase):
    def test_a_name_replaced_on_the_old_module_reaches_the_moved_methods(self):
        # In this room the waker is a mailbox, so `waiting` compares the source of a trigger with the operator's.
        self.ask(room="mail")
        for name, use in USES.items():
            with self.subTest(name=name), store.transaction("mail") as tx:
                room = wake.Pass(self.gates, tx)
                with patch.object(wake, name, Probe()), self.assertRaises(Reached):
                    use(room)

    def test_the_moved_class_is_the_same_from_both_modules_and_each_can_be_imported_first(self):
        self.assertIs(wake.Pass, wake_more.Pass)
        for module in (wake, wake_more):
            with self.subTest(module=module.__name__):
                # A new interpreter for each: here both are imported already, which hides a cycle.
                done = subprocess.run([sys.executable, "-B", "-c", f"from {module.__name__} import Pass"],
                                      cwd=base.ROOT, capture_output=True, text=True, timeout=60)
                self.assertEqual(done.returncode, 0, done.stderr)


if __name__ == "__main__":
    unittest.main()
