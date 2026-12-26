"""Durable connector identity and bindings, for use while holding LockedFolder.

CLI integration: construct Store(folder), enter it, then initialize or read/write.
The caller owns the enrollment and rekey protocol; this module performs no I/O
on the network and never creates a registration or contacts an agent.
"""

import json

from ..registry import LINK_ID, PROVIDERS
from . import pins, protocol
from .private_files import LockedFolder, PrivateError

NAME = 'connector.json'
LIMIT = 128 * 1024


def _key(value):
    return isinstance(value, str) and protocol.KEY64.fullmatch(value) is not None


def validate(value):
    """Reject unknown fields and inconsistent identity or binding records."""
    try:
        if not isinstance(value, dict) or set(value) != {'version', 'url', 'pins', 'host', 'revision',
                                                        'key', 'enrollment_key', 'rekey', 'chats'}:
            raise ValueError
        if type(value['version']) is not int or value['version'] != 1:
            raise ValueError
        pins._destination(value['url'])
        pins.pins_of(value['pins'])
        host, revision, key = value['host'], value['revision'], value['key']
        if host is None:
            if revision is not None or key is not None:
                raise ValueError
        elif (not isinstance(host, str) or not protocol.HOST_ID.fullmatch(host) or
              type(revision) is not int or not 1 <= revision <= protocol.MAX_N or not _key(key)):
            raise ValueError
        if value['enrollment_key'] is not None and (host is not None or not _key(value['enrollment_key'])):
            raise ValueError
        rekey = value['rekey']
        if rekey is not None and (host is None or not isinstance(rekey, dict) or set(rekey) != {'key', 'ack'}
                                  or not _key(rekey['key']) or type(rekey['ack']) is not bool
                                  or rekey['key'] == key):
            raise ValueError
        chats = value['chats']
        if not isinstance(chats, dict) or len(chats) > protocol.MAX_CHATS_PER_GRANT or (host is None and chats):
            raise ValueError
        seen = set()
        for remote, row in chats.items():
            if (not isinstance(remote, str) or not LINK_ID.fullmatch(remote) or not isinstance(row, dict)
                    or set(row) != {'provider', 'local_id'} or row['provider'] not in PROVIDERS
                    or not isinstance(row['local_id'], str) or not LINK_ID.fullmatch(row['local_id'])):
                raise ValueError
            identity = (row['provider'], row['local_id'])
            if identity in seen:
                raise ValueError
            seen.add(identity)
    except (ValueError, TypeError, KeyError, pins.PinsError):
        raise PrivateError('Invalid connector state') from None
    return value


class Store:
    """Exclusive storage API: initialize, read, write, bindings and remove_binding."""

    def __init__(self, folder):
        self.folder = LockedFolder(folder)

    def __enter__(self):
        self.folder.__enter__()
        return self

    def __exit__(self, *args):
        return self.folder.__exit__(*args)

    def initialize(self, url, certificate_pins):
        state = {'version': 1, 'url': url, 'pins': list(certificate_pins), 'host': None,
                 'revision': None, 'key': None, 'enrollment_key': None, 'rekey': None, 'chats': {}}
        self._save(state, initial=True)

    def read(self):
        try:
            return validate(protocol.parse_body(self.folder.read(NAME, LIMIT), LIMIT))
        except (protocol.Refused, RecursionError):
            raise PrivateError('Invalid connector state') from None

    def _save(self, value, *, initial=False):
        validate(value)
        data = json.dumps(value, ensure_ascii=True, separators=(',', ':'), allow_nan=False).encode()
        if len(data) > LIMIT:
            raise PrivateError('Connector state is too large')
        self.folder.replace(NAME, data, initial=initial)

    def write(self, value):
        self.read()  # Malformed or unknown on-disk schema must never be replaced.
        self._save(value)

    def bindings(self):
        return self.read()['chats']

    def remove_binding(self, remote_id):
        state = self.read()
        if remote_id not in state['chats']:
            raise KeyError('Unknown remote binding')
        del state['chats'][remote_id]
        self.write(state)
