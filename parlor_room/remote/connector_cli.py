"""Private command line for outbound remote connectors."""

import base64
import getpass
import json
import os
import re
import stat
import sys
import warnings
from urllib.parse import urlsplit

from . import connector, pins, protocol
from .connector_file import Store
from .local_chats import LocalChats


def _fragment(value):
    if not isinstance(value, str):
        raise ValueError('Invalid enrollment')
    parts = urlsplit(value)
    match = re.fullmatch(r'h=([a-zA-Z0-9_-]+)&pin=([0-9a-f]{64})&code=([A-Za-z0-9_-]{43})', parts.fragment)
    if not match or parts.path != '/' or parts.query:
        raise ValueError('Invalid enrollment')
    host, pin, encoded = match.groups()
    if not protocol.HOST_ID.fullmatch(host):
        raise ValueError('Invalid enrollment')
    raw = base64.b64decode(encoded + '=', altchars=b'-_', validate=True)
    if len(raw) != 32 or base64.urlsafe_b64encode(raw).decode().rstrip('=') != encoded:
        raise ValueError('Invalid enrollment')
    url = f'{parts.scheme}://{parts.netloc}'
    pins._destination(url)
    pins.pins_of([pin])
    return url, pin, host, raw.hex()


def _folder(folder):
    try:
        os.mkdir(folder, 0o700)
    except FileExistsError:
        pass
    info = os.stat(folder, follow_symlinks=False)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError('Unsafe connector folder')


def run(args):
    try:
        if args.connector_action == 'enroll':
            value = args.code
            if value is None:
                if not (sys.stdin.isatty() and sys.stderr.isatty()):
                    raise ValueError('A terminal is required')
                with warnings.catch_warnings():
                    warnings.simplefilter('error', getpass.GetPassWarning)
                    value = getpass.getpass('Enrollment URL: ')
            url, pin, host, code = _fragment(value)
            _folder(args.folder)
            local = LocalChats(args.folder, args.root)
            with Store(args.folder) as store:
                connector.enroll(store, url, pin, host, code, local, args.session)
            print('Connector enrolled.')
        elif args.connector_action == 'run':
            connector.run(args.folder, args.root)
        else:
            with Store(args.folder) as store:
                state = store.read()
                if args.connector_action == 'status':
                    print(json.dumps({'enrolled': state['host'] is not None, 'host': state['host'],
                                      'chats': sorted(state['chats'])}))
                else:
                    if args.chat not in state['chats'] or state['host'] is None or state['rekey'] is not None:
                        raise ValueError('Binding unavailable')
                    answer = connector.post(state, protocol.LEAVE, {'chat': args.chat}, key=state['key'])
                    if answer != {'ok': True}:
                        raise ValueError('Leave refused')
                    store.remove_binding(args.chat)
                    print('Binding removed.')
        return 0
    except (OSError, ValueError, RuntimeError, pins.PinsError, EOFError, getpass.GetPassWarning, KeyboardInterrupt):
        print('parlor-room: Connector command refused.', file=sys.stderr)
        return 1
