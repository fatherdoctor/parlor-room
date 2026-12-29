import unittest
from unittest.mock import MagicMock, Mock, patch

from parlor_room import sessions


class SessionPartsCompatibilityTest(unittest.TestCase):
    def test_replacements_on_original_module_reach_moved_functions(self):
        cases = [
            ("PipeCodexAdapter", sessions.codex_session, {"read_pipe": "pipe"}),
            ("CodexBridgeAdapter", sessions.codex_session, {"read_socket": "socket", "owner_uid": 1}),
            ("CodexAdapter", sessions.codex_session, {"socket": "socket", "thread": "thread"}),
            ("TranscriptAdapter", sessions.transcript_session, {"transcript": "path", "provider": "test"}),
        ]
        for name, function, config in cases:
            with self.subTest(name=name), patch.object(sessions, name) as replacement:
                self.assertIs(function(config), replacement.return_value)
                replacement.assert_called_once()

        with patch.object(sessions, "remote_views", return_value={"item": 1}) as replacement:
            settings = Mock(remote_service=object(), all_sessions={}, rooms=[])
            self.assertEqual(sessions.listed_remote(settings, {}, []), {"item": 1})
            replacement.assert_called_once()

        with patch.object(sessions, "replies", return_value=[{"timestamp": 4}]) as replacement:
            with patch.object(sessions, "seconds", return_value=5) as clock:
                self.assertEqual(sessions.new_replies([], "missing", 4), 1)
                replacement.assert_called_once()
                clock.assert_called_once()

        lock = MagicMock()
        lock.__enter__ = Mock()
        lock.__exit__ = Mock(return_value=False)
        with patch.object(sessions, "_remote_views_lock", lock):
            with patch("parlor_room.remote.adapter.views", return_value={}) as views:
                self.assertEqual(sessions.remote_views(Mock(remote_service=object())), {})
                lock.__enter__.assert_called_once()
                views.assert_called_once()


if __name__ == "__main__":
    unittest.main()
