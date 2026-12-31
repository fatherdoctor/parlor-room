import base64
import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import main
from parlor_room.remote import connector_cli
from parlor_room.remote.connector_file import Store


def args(action, folder, **kw):
    return SimpleNamespace(connector_action=action, folder=folder, **kw)


class ConnectorCLITest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)

    def test_invalid_registration_never_contacts(self):
        code = base64.urlsafe_b64encode(bytes(32)).decode().rstrip('=')
        value = 'https://127.0.0.1:8448/#h=h0123456789ab&pin=' + 'a' * 64 + '&code=' + code
        command = args('enroll', self.folder, code=value, root=[self.temp.name], session='missing')
        with patch.object(connector_cli.connector, 'post') as post, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(connector_cli.run(command), 1)
        post.assert_not_called()

    def test_enroll_stores_binding_after_validated_registration(self):
        code = base64.urlsafe_b64encode(bytes(32)).decode().rstrip('=')
        host = 'h0123456789ab'
        value = 'https://127.0.0.1:8448/#h=' + host + '&pin=' + 'a' * 64 + '&code=' + code
        command = args('enroll', self.folder, code=value, root=[self.temp.name], session='local')
        row = {'provider': 'codex', 'read_socket': '/unused', 'label': 'Local'}
        answer = {'host': host, 'protocol': 1, 'revision': 1, 'chat': 'chat'}
        enroll = connector_cli.connector.enroll
        with patch.object(connector_cli.LocalChats, 'registration', return_value=row), \
             patch.object(connector_cli.connector, 'check_endpoint'), \
             patch.object(connector_cli.connector, 'post', return_value=answer) as post, \
             patch.object(connector_cli.connector, 'enroll', side_effect=lambda *a: enroll(*a, request=post)), \
             contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(connector_cli.run(command), 0)
            post.assert_called_once()
        with Store(self.folder) as store:
            self.assertEqual(store.bindings()['chat']['local_id'], 'local')

    def test_failed_leave_preserves_binding(self):
        with Store(self.folder) as store:
            store.initialize('https://127.0.0.1:8448', ['a' * 64])
            state = store.read()
            state.update(host='h0123456789ab', revision=1, key='b' * 64,
                         chats={'chat': {'provider': 'codex', 'local_id': 'local'}})
            store.write(state)
        with patch.object(connector_cli.connector, 'post', return_value={'ok': False}), \
             contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(connector_cli.run(args('leave', self.folder, chat='chat')), 1)
        with Store(self.folder) as store:
            self.assertIn('chat', store.bindings())

    def test_status_and_leave_are_scoped(self):
        with Store(self.folder) as store:
            store.initialize('https://127.0.0.1:8448', ['a' * 64])
            state = store.read()
            state.update(host='h0123456789ab', revision=1, key='b' * 64,
                         chats={'chat': {'provider': 'codex', 'local_id': 'local'}})
            store.write(state)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(connector_cli.run(args('status', self.folder)), 0)
        self.assertNotIn('a' * 64, out.getvalue())
        self.assertNotIn('b' * 64, out.getvalue())
        with patch.object(connector_cli.connector, 'post', return_value={'ok': True}) as post:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(connector_cli.run(args('leave', self.folder, chat='chat')), 0)
            self.assertEqual(post.call_args.args[1], connector_cli.protocol.LEAVE)
            self.assertEqual(post.call_args.args[2], {'chat': 'chat'})
        with Store(self.folder) as store:
            self.assertEqual(store.bindings(), {})

    def test_leave_separates_an_unconfirmed_removal_from_a_missing_binding(self):
        row = {'provider': 'codex', 'local_id': 'local'}
        cases = (
            # (name, the local chats, the reply fault, the exit status, stderr, a request sent, the bindings after)
            ('lost reply keeps the record', {'chat': row}, connector_cli.connector.RemoteError('invalid_reply'),
             1, 'unconfirmed', True, {'chat': row}),
            ('missing binding sends nothing', {}, None, 1, 'No binding', False, {}),
            ('a confirmed removal drops the record', {'chat': row},
             connector_cli.connector.RemoteError('chat_not_bound'), 0, None, True, {}),
        )
        for name, chats, fault, status, shown, sent, kept in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as temp:
                folder = Path(temp)
                with Store(folder) as store:
                    store.initialize('https://127.0.0.1:8448', ['a' * 64])
                    state = store.read()
                    state.update(host='h0123456789ab', revision=1, key='b' * 64, chats=dict(chats))
                    store.write(state)
                err = io.StringIO()
                with patch.object(connector_cli.connector, 'post', side_effect=fault) as post, \
                     contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                    self.assertEqual(connector_cli.run(args('leave', folder, chat='chat')), status)
                self.assertEqual(post.called, sent)
                if shown is None:
                    self.assertNotIn('unconfirmed', err.getvalue())
                else:
                    self.assertIn(shown, err.getvalue())
                with Store(folder) as store:
                    self.assertEqual(store.bindings(), kept)

    def test_dispatch_and_private_argument_errors(self):
        with patch.object(connector_cli, 'run', return_value=0) as run:
            main.main(['connector', 'status', str(self.folder)])
            self.assertEqual(run.call_args.args[0].connector_action, 'status')
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
            main.main(['connector', 'unrecognized-private-value'])
        self.assertNotIn('unrecognized-private-value', err.getvalue())

    def test_fragment_rejects_extra_parameters(self):
        with self.assertRaises(ValueError):
            connector_cli._fragment('https://127.0.0.1:8448/#h=x&extra=x')


if __name__ == '__main__':
    unittest.main()
