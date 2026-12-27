"""Local management of the private remote host store. The code and remove actions leave one audit record
each, with the host ID only."""

import base64
import ipaddress
import json
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

from ..audit import audit
from ..config_store import read_served_config, validated
from ..onboard.person import need_person
from ..sessions import Settings
from . import hosts, pins


def _runtime(settings):
    runtime = settings.remote_runtime
    if runtime is None:
        raise ValueError('Remote hosts are disabled')
    return runtime


def _destination(runtime, supplied):
    if not runtime.port:
        raise ValueError('A fixed remote port is required')
    address = runtime.binds[0]
    default = f'https://[{address}]:{runtime.port}' if address.version == 6 else f'https://{address}:{runtime.port}'
    url = supplied or default
    host, port = pins._destination(url)
    address = ipaddress.ip_address('127.0.0.1' if host == 'localhost' else host)
    if port != runtime.port or address not in runtime.binds:
        raise ValueError('The destination must match a configured remote listener')
    return url.rstrip('/')


def _certificate(runtime):
    folder = Path(runtime.certificate).parent
    try:
        folder.mkdir(mode=0o700)
    except FileExistsError:
        pass
    info = folder.stat(follow_symlinks=False)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError('The remote folder must be private')
    targets = [Path(runtime.certificate), Path(runtime.private_key)]
    if any(os.path.lexists(path) for path in targets):
        raise ValueError('The remote certificate or key already exists')
    with tempfile.TemporaryDirectory(dir=folder, prefix='.cert-') as tmp:
        cert, key = Path(tmp) / 'cert', Path(tmp) / 'key'
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:P-256',
                        '-nodes', '-keyout', str(key), '-out', str(cert), '-days', '3650',
                        '-subj', '/CN=Parlor Remote'], check=True, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
        os.chmod(cert, 0o600)
        os.chmod(key, 0o600)
        os.link(key, targets[1], follow_symlinks=False)
        try:
            os.link(cert, targets[0], follow_symlinks=False)
        except BaseException:
            os.unlink(targets[1])
            raise
        fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def run(args, settings):
    try:
        runtime = _runtime(settings)
        if args.host_action == 'cert':
            _certificate(runtime)
            print('Remote certificate created.')
            return 0
        store = hosts.Hosts(runtime.state_file, runtime.grants)
        if args.host_action == 'code':
            need_person(terminal=True)
            if settings.enrollment_uid is not None and settings.enrollment_uid != os.geteuid():
                raise ValueError('Use the configured enrollment account')
            url = _destination(runtime, args.url)
            for path in (runtime.certificate, runtime.private_key):
                fd = pins.checked_private(path)
                os.close(fd)
            pin = pins.pem_pin(runtime.certificate)
            # Reload the grant while holding the same store lock used for issuance.
            with store.transaction():
                current = _runtime(validated(read_served_config(args.config), Settings))
                if current != runtime:
                    raise ValueError('The remote configuration changed; try again')
                code = store.issue_code(args.host, args.provider, chat=args.id, label=args.label)
            audit("remote_code", "issued", host_id=args.host)
            encoded = base64.urlsafe_b64encode(bytes.fromhex(code)).decode().rstrip('=')
            print(f'{url}/#h={args.host}&pin={pin}&code={encoded}')
        elif args.host_action == 'list':
            with store.transaction():
                current = _runtime(validated(read_served_config(args.config), Settings))
                if current != runtime:
                    raise ValueError('The remote configuration changed; try again')
                description = store.check().describe()
            print(json.dumps(description, ensure_ascii=True))
        else:
            with store.transaction():
                current = _runtime(validated(read_served_config(args.config), Settings))
                if current != runtime:
                    raise ValueError('The remote configuration changed; try again')
                store.remove_host(args.id)
            audit("remote_host_remove", "removed", host_id=args.id)
            print('Host removed.')
        return 0
    except (OSError, ValueError, hosts.HostsError, pins.PinsError, subprocess.SubprocessError):
        print('parlor-room: Remote host command refused.', file=sys.stderr)
        return 1
