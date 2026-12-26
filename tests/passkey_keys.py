"""Generate disposable test keys. Keep their private parts in memory.

`openssl_of_root` lets the system `openssl` pass as a program of root. `openssl_in_a_sandbox` does so where its files
show another owner, as in some sandboxes.
"""

import os
import subprocess
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import passkey_verify
from parlor_room.passkey_verify import DEFAULT_OPENSSL, ES256

_PROGRAM_AND_FOLDERS = frozenset(map(str, (Path(DEFAULT_OPENSSL), *Path(DEFAULT_OPENSSL).parents)))


class _RootOwned(type(Path())):
    """A path that names root as the owner of the system `openssl` and its folders. The rest of the look is real."""

    def lstat(self):
        status = super().lstat()
        if str(self) not in _PROGRAM_AND_FOLDERS:
            return status
        return SimpleNamespace(st_mode=status.st_mode, st_uid=0)


def openssl_of_root():
    """For a test that needs a working `openssl`: in some sandboxes the files of root show another owner.

    Use it as a context manager or a decorator. Only the look of `passkey_verify` changes, and only while it is on.
    """
    return patch.object(passkey_verify, "Path", _RootOwned)


def openssl_of_another_owner():
    """Let the system `openssl` and its folders show the owner 65534 to every look of this process."""
    def shown(look):
        def changed(path, *args, **options):
            info = look(path, *args, **options)
            if str(path) not in _PROGRAM_AND_FOLDERS:
                return info
            return os.stat_result((*info[:4], 65534, *info[5:]))
        return changed

    return patch.multiple(os, stat=shown(os.stat), lstat=shown(os.lstat))


@contextmanager
def openssl_in_a_sandbox():
    """The files of root show another owner, and `openssl_of_root` is on. A test, or a program that a test starts, runs in
    it on every computer. So a process that misses the helper fails everywhere, and not only in such a sandbox."""
    with openssl_of_another_owner(), openssl_of_root():
        yield


def _openssl(*args, data=b"", inherited=()):
    return subprocess.run([DEFAULT_OPENSSL, *args], input=data, pass_fds=inherited,
                          capture_output=True, check=True).stdout


def _item(data, offset):
    size = data[offset + 1]
    offset += 2
    if size & 128:
        width = size & 127
        size = int.from_bytes(data[offset:offset + width], "big")
        offset += width
    return data[offset:offset + size], offset + size


def generate_key(algorithm):
    args = ("-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256") if algorithm == ES256 else (
        "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048")
    private = _openssl("genpkey", *args)
    if algorithm == ES256:
        raw = _openssl("pkey", "-pubout", "-outform", "DER", data=private)
        public = {"x": raw[-64:-32], "y": raw[-32:]}
    else:
        raw = _openssl("rsa", "-RSAPublicKey_out", "-outform", "DER", data=private)
        values, _ = _item(raw, 0)
        modulus, offset = _item(values, 0)
        exponent, _ = _item(values, offset)
        public = {"n": int.from_bytes(modulus, "big"), "e": int.from_bytes(exponent, "big")}
    return private, public


def sign(private, message):
    from parlor_room.passkey_verify import _input_pipe

    with _input_pipe(private) as descriptor:
        return _openssl("dgst", "-sha256", "-sign", f"/dev/fd/{descriptor}",
                        data=message, inherited=(descriptor,))
