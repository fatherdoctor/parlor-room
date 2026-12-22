from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock

from parlor_room.windows_claude_observer import Binding, Observer

KEY = Binding(42, 13, "fixture", "first", "alpha", "sample")
ROW = b'{"sessionId":"sample","type":"user","message":{"role":"user","content":"hello"}}\n'


class WindowsClaudeObserverTests(TestCase):
    def setUp(self):
        self.o = Observer()
        self.read = Mock(return_value=ROW)
        self.events = []

    def check(self, expected="unavailable", **changes):
        args = dict(
            registrations=[KEY],
            peer="verified",
            safe_path=True,
            prompt="empty_idle",
            snapshot=self.read,
            audit=self.events.append,
        )
        self.assertEqual(self.o.sample(**(args | changes)), expected)

    def test_preparse(self):
        for peer in ("remote", "occupied", "wrong_sid", "broad_acl", "unknown"):
            self.check(peer=peer)
        self.assertEqual(self.events, ["peer_refused"] * 5)
        self.read.assert_not_called()

    def test_binding(self):
        for registrations in ([], [KEY, KEY]):
            self.o = Observer()
            self.check(registrations=registrations)
        for path in ("symlink", "reparse", None):
            self.o = Observer()
            self.check(safe_path=path)
        self.read.assert_not_called()

    def test_blank_lines_prove_no_session(self):
        self.read.return_value = b"\n\r\n\n"
        self.check()
        self.read.return_value = b"\n\r\n\n" + ROW
        self.check("ready")

    def test_a_sample_of_a_wrong_type_ends_the_observer(self):
        for changes in (dict(registrations=None), dict(snapshot=None), dict(snapshot=lambda _limit: None),
                        dict(snapshot=lambda _limit: "text")):
            with self.subTest(changes=list(changes)):
                self.o = Observer()
                self.check(**changes)
                self.check()  # the next good sample does not bring it back

    def test_change(self):
        for field in vars(KEY):
            self.o = Observer()
            self.check("ready")
            self.check(registrations=[replace(KEY, **{field: None})])
            self.check()
            self.o = Observer()
            self.check("ready")
            self.check(registrations=[replace(KEY, **{field: 99 if field in ("pid", "started") else "other"})])
            self.check()

    def test_prompt(self):
        self.check("ready")
        for state in ("modal", "busy", "draft", "queued", "unknown", None):
            self.check(prompt=state)
        self.check("ready")
        self.assertEqual(self.o.count, 1)
        self.check(prompt="exited")
        self.check()

    def test_partial(self):
        self.read.return_value = ROW + ROW[:-1]
        self.check()
        self.read.return_value += b"\n"
        self.check("ready")
        self.assertEqual(self.o.count, 2)
        self.read.return_value = ROW
        self.check()

    def test_bad_data(self):
        for data in (b"", b"bad\n", ROW.replace(b"sample", b"other"), ROW * 1000):
            self.o = Observer()
            self.read.return_value = data
            self.check()

    def test_commands(self):
        for action in ("send", "approve", "wake", "retry"):
            self.check(action=action)
        self.read.assert_not_called()

    def test_embedded_cr_and_unicode_line_separators_stay_in_single_jsonl_record(self):
        # JSONL must split strictly on LF, never on embedded CR or U+2028/U+2029.
        row = (
            '{"sessionId":"sample","type":"user","message":{"role":"user","content":"a\\rb\u2028c\u2029d"}}\n'
        ).encode("utf8")
        self.read.return_value = row
        self.check("ready")
        self.assertEqual(self.o.count, 1)
