import json
import os
import secrets
import tempfile
import unittest
from pathlib import Path

from parlor_room.remote.connector_file import Store
from parlor_room.remote.private_files import PrivateError


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.pin = secrets.token_hex(32)
        self.url = 'https://localhost:1234'

    def initialize(self):
        with Store(self.folder) as store:
            store.initialize(self.url, [self.pin])

    def test_roundtrip_and_binding(self):
        self.initialize()
        with Store(self.folder) as store:
            state = store.read()
            state.update(host='h' + secrets.token_hex(6), revision=1, key=secrets.token_hex(32))
            state['chats']['remote'] = {'provider': 'claude', 'local_id': 'local'}
            store.write(state)
            self.assertEqual(store.bindings()['remote']['local_id'], 'local')
            store.remove_binding('remote')
            self.assertEqual(store.bindings(), {})
        self.assertEqual((self.folder / 'connector.json').stat().st_mode & 0o7777, 0o600)

    def test_lock_is_exclusive(self):
        with Store(self.folder):
            with self.assertRaises(BlockingIOError):
                with Store(self.folder):
                    pass

    def test_invalid_state_is_not_replaced(self):
        self.initialize()
        path = self.folder / 'connector.json'
        path.write_text(json.dumps({'version': 2}))
        with Store(self.folder) as store:
            with self.assertRaises(PrivateError):
                store.write({})
        self.assertEqual(json.loads(path.read_text()), {'version': 2})

    def test_modes_links_and_oversize_are_refused(self):
        self.initialize()
        path = self.folder / 'connector.json'
        os.chmod(path, 0o640)
        with Store(self.folder) as store:
            with self.assertRaises(PrivateError):
                store.read()
        os.chmod(path, 0o600)
        link = self.folder / 'other'
        os.link(path, link)
        with Store(self.folder) as store:
            with self.assertRaises(PrivateError):
                store.read()
        link.unlink()
        path.write_bytes(b' ' * (128 * 1024 + 1))
        with Store(self.folder) as store:
            with self.assertRaises(PrivateError):
                store.read()

    def test_symlinks_and_lock_replacement_are_refused(self):
        self.initialize()
        path = self.folder / 'connector.json'
        moved = self.folder / 'moved'
        path.rename(moved)
        path.symlink_to(moved)
        with Store(self.folder) as store:
            with self.assertRaises(OSError):
                store.read()
        path.unlink()
        moved.rename(path)
        with Store(self.folder) as store:
            (self.folder / 'lock').unlink()
            (self.folder / 'lock').touch(mode=0o600)
            with self.assertRaises(PrivateError):
                store.read()

    def test_pending_identity_roundtrip(self):
        self.initialize()
        with Store(self.folder) as store:
            state = store.read()
            state['enrollment_key'] = secrets.token_hex(32)
            store.write(state)
            self.assertEqual(store.read(), state)
            state.update(host='h' + secrets.token_hex(6), revision=1,
                         key=state['enrollment_key'], enrollment_key=None,
                         rekey={'key': secrets.token_hex(32), 'ack': False})
            store.write(state)
            self.assertEqual(store.read(), state)
            state['rekey']['ack'] = True
            store.write(state)
            self.assertTrue(store.read()['rekey']['ack'])

    def test_directory_mode_is_rechecked(self):
        self.initialize()
        with Store(self.folder) as store:
            os.chmod(self.folder, 0o750)
            with self.assertRaises(PrivateError):
                store.read()
            os.chmod(self.folder, 0o700)


if __name__ == '__main__':
    unittest.main()
