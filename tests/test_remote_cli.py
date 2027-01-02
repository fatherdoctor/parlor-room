import contextlib
import io
import ipaddress
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import main
from parlor_room.remote import cli


class HostCLITest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.runtime = SimpleNamespace(port=8448, binds=(ipaddress.ip_address('127.0.0.1'),),
                                       state_file=str(Path(self.temp.name) / 'state'),
                                       grants=(), certificate=str(Path(self.temp.name) / 'cert'),
                                       private_key=str(Path(self.temp.name) / 'key'))
        self.settings = SimpleNamespace(remote_runtime=self.runtime, enrollment_uid=None)
        self.args = SimpleNamespace(host_action='code', host='sample', provider='codex', id=None,
                                    label=None, url=None, config=Path(self.temp.name) / 'config')

    def test_nonterminal_and_wrong_account_issue_nothing(self):
        with patch.object(cli.hosts, 'Hosts') as store, patch.object(cli, 'need_person', side_effect=ValueError):
            with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(cli.run(self.args, self.settings), 1)
            store.return_value.issue_code.assert_not_called()
            self.assertEqual(out.getvalue(), '')
        self.settings.enrollment_uid = os.geteuid() + 1
        with patch.object(cli.hosts, 'Hosts') as store, patch.object(cli, 'need_person'):
            with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(cli.run(self.args, self.settings), 1)
            store.return_value.issue_code.assert_not_called()
            self.assertEqual(out.getvalue(), '')

    def test_destination_requires_fixed_bound_address(self):
        self.assertEqual(cli._destination(self.runtime, 'https://localhost:8448'), 'https://localhost:8448')
        for value in ('https://127.0.0.2:8448', 'https://localhost:443', 'https://example.com:8448'):
            with self.assertRaises(ValueError if value != 'https://example.com:8448' else cli.pins.PinsError):
                cli._destination(self.runtime, value)
        self.runtime.port = 0
        with self.assertRaises(ValueError):
            cli._destination(self.runtime, None)

    def test_code_issues_once_after_checks(self):
        with patch.object(cli, 'need_person'), patch.object(cli.pins, 'checked_private', side_effect=lambda path: os.open(os.devnull, os.O_RDONLY)), \
             patch.object(cli.pins, 'pem_pin', return_value='a' * 64), \
             patch.object(cli, 'read_served_config', return_value={}), \
             patch.object(cli, 'validated', return_value=self.settings), \
             patch.object(cli.hosts, 'Hosts') as factory:
            factory.return_value.issue_code.return_value = 'b' * 64
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(cli.run(self.args, self.settings), 0)
            factory.return_value.issue_code.assert_called_once()
            self.assertEqual(len(output.getvalue().splitlines()), 1)
            self.assertIn('/#h=', output.getvalue())

    def test_certificate_is_private_and_never_overwritten(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.run(SimpleNamespace(host_action='cert'), self.settings), 0)
        for path in (self.runtime.certificate, self.runtime.private_key):
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli.run(SimpleNamespace(host_action='cert'), self.settings), 1)

    def test_main_host_dispatch_when_disabled(self):
        self.settings.remote_runtime = None
        with patch.object(main, 'read_served_config', return_value={}), \
             patch.object(main, 'validated', return_value=self.settings), \
             patch.object(cli, 'run', return_value=0) as dispatch:
            main.main(['host', 'list', 'config'])
        self.assertEqual(dispatch.call_args.args[0].host_action, 'list')

    def test_disabled_refuses(self):
        self.settings.remote_runtime = None
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli.run(self.args, self.settings), 1)

    def test_the_code_and_remove_actions_leave_one_audit_line_with_the_host_id(self):
        captured = io.StringIO()
        args = SimpleNamespace(host_action='code', host='h000000000001', provider='codex', id=None,
                               label=None, url=None, config=Path(self.temp.name) / 'config')
        removed = SimpleNamespace(host_action='remove', host=None, provider=None, id='h000000000002',
                                  label=None, url=None, config=Path(self.temp.name) / 'config')
        with patch.object(cli, 'need_person'), \
             patch.object(cli.pins, 'checked_private', side_effect=lambda path: os.open(os.devnull, os.O_RDONLY)), \
             patch.object(cli.pins, 'pem_pin', return_value='a' * 64), \
             patch.object(cli, 'read_served_config', return_value={}), \
             patch.object(cli, 'validated', return_value=self.settings), \
             patch.object(cli.hosts, 'Hosts') as factory, \
             contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(captured):
            factory.return_value.issue_code.return_value = 'b' * 64
            self.assertEqual(cli.run(args, self.settings), 0)
            self.assertEqual(cli.run(removed, self.settings), 0)
        records = [json.loads(line) for line in captured.getvalue().splitlines() if line.strip()]
        self.assertEqual([(record['action'], record['result'], record['host_id']) for record in records],
                         [('remote_code', 'issued', 'h000000000001'),
                          ('remote_host_remove', 'removed', 'h000000000002')])
        for record in records:
            self.assertEqual(set(record), {'time', 'action', 'result', 'host_id'})

    def test_a_refused_command_leaves_no_audit_line(self):
        captured = io.StringIO()
        with patch.object(cli, 'need_person', side_effect=ValueError), \
             contextlib.redirect_stderr(captured):
            self.assertEqual(cli.run(self.args, self.settings), 1)
        # The refusal word goes to the terminal; no audit record is written.
        self.assertEqual([line for line in captured.getvalue().splitlines() if line.startswith('{')], [])


if __name__ == '__main__':
    unittest.main()
