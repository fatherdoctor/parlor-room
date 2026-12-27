"""Verify the two supported passkey signature types with the system OpenSSL."""

import fcntl
import os
import re
import stat
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from .audit import audit

ES256 = -7
RS256 = -257
DEFAULT_OPENSSL = "/usr/bin/openssl"
TIME_LIMIT = 5
# SEC 2 section 2.4.2, the order of the P-256 generator.
_P256_ORDER = 115792089210356248762697446949407573529996955224135760342422259061068512044369  # guard: allow the public order of the curve P-256
_EC_OIDS = bytes.fromhex("06072a8648ce3d0201 06082a8648ce3d030107")
_RSA_OID = bytes.fromhex("06092a864886f70d010101 0500")
_slots = threading.BoundedSemaphore(4)
_local = threading.local()


class _Rejected(Exception):
    """A local check failed. Its argument is an audit code, never request data."""


@contextmanager
def verification_slot():
    """Reserve capacity for this thread. A route can return 429 if this yields false."""
    if getattr(_local, "reserved", False) or not _slots.acquire(blocking=False):
        yield False
        return
    _local.reserved = True
    try:
        yield True
    finally:
        _local.reserved = False
        _slots.release()


def _tlv(tag, value):
    length = len(value)
    encoded = length.to_bytes((length.bit_length() + 7) // 8, "big")
    size = bytes([length]) if length < 128 else bytes([128 + len(encoded)]) + encoded
    return bytes([tag]) + size + value


def _integer(number):
    size = (number.bit_length() + 8) // 8
    return _tlv(2, number.to_bytes(size, "big"))


def _public_der(algorithm, key):
    if type(key) is not dict:
        raise _Rejected("key")
    if algorithm == ES256 and key.keys() == {"x", "y"}:
        x, y = key["x"], key["y"]
        if type(x) is bytes and type(y) is bytes and len(x) == len(y) == 32:
            algorithm_id, encoded = _EC_OIDS, b"\x04" + x + y
        else:
            raise _Rejected("key")
    elif algorithm == RS256 and key.keys() == {"n", "e"}:
        n, e = key["n"], key["e"]
        if (type(n) is not int or type(e) is not int or n <= 0
                or not 2048 <= n.bit_length() <= 4096 or n % 2 == 0
                or not 3 <= e < n or e % 2 == 0):
            raise _Rejected("key")
        algorithm_id, encoded = _RSA_OID, _tlv(48, _integer(n) + _integer(e))
    else:
        raise _Rejected("key")
    return _tlv(48, _tlv(48, algorithm_id) + _tlv(3, b"\0" + encoded))


def _strict_ecdsa(signature):
    # At most 33 bytes per signed INTEGER, so all three lengths use short form.
    if not 8 <= len(signature) <= 72 or signature[:2] != bytes((48, len(signature) - 2)):
        return False
    offset = 2
    for _ in range(2):
        if offset + 2 > len(signature) or signature[offset] != 2:
            return False
        size = signature[offset + 1]
        start = offset + 2
        offset = start + size
        if not 1 <= size <= 33 or offset > len(signature):
            return False
        value = signature[start:offset]
        if size > 1 and value[0] == 0 and value[1] < 128:
            return False
        if not 0 < int.from_bytes(value, "big", signed=True) < _P256_ORDER:
            return False
    return offset == len(signature)


def _trusted_program(program):
    if not isinstance(program, str) or not program.startswith("/") or ".." in Path(program).parts:
        raise _Rejected("program_path")
    path = Path(program)
    for entry in (*reversed(path.parents), path):
        status = entry.lstat()
        expected = stat.S_ISREG if entry == path else stat.S_ISDIR
        if not expected(status.st_mode) or status.st_uid != 0 or status.st_mode & 0o022:
            raise _Rejected("program_permissions")
    return str(path)


def _run(args, deadline, **options):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise _Rejected("timeout")
    result = subprocess.run(args, cwd="/", env={}, capture_output=True, timeout=remaining, **options)
    if time.monotonic() >= deadline:
        raise _Rejected("timeout")
    return result


def _check_version(program, deadline):
    result = _run([program, "version"], deadline, stdin=subprocess.DEVNULL)
    match = re.fullmatch(rb"OpenSSL (\d+)\.(\d+)\.(\d+)[a-z]*(?: [^\r\n]*)?\n", result.stdout)
    if result.returncode or result.stderr or not match or tuple(map(int, match.groups())) < (1, 1, 1):
        raise _Rejected("program_version")


@contextmanager
def _input_pipe(value):
    first_fd, write_fd = os.pipe()
    try:
        if os.write(write_fd, value) != len(value):
            raise _Rejected("pipe")
        # The child's own standard streams replace 0 to 2: a key at 0 would be read from the data.
        read_fd = fcntl.fcntl(first_fd, fcntl.F_DUPFD_CLOEXEC, 3)
    finally:
        os.close(write_fd)
        os.close(first_fd)
    try:
        yield read_fd
    finally:
        os.close(read_fd)


def _check(algorithm, public_key, data, signature, program):
    if type(algorithm) is not int or algorithm not in (ES256, RS256):
        raise _Rejected("algorithm")
    if type(data) is not bytes or len(data) > 6144 or type(signature) is not bytes or len(signature) > 600:
        raise _Rejected("input")
    if algorithm == ES256 and not _strict_ecdsa(signature):
        raise _Rejected("signature_format")
    key = _public_der(algorithm, public_key)
    # `openssl dgst` reads no more than the size of the key and ignores what follows.
    if algorithm == RS256 and len(signature) != (public_key["n"].bit_length() + 7) // 8:
        raise _Rejected("signature_format")
    program = _trusted_program(program)
    deadline = time.monotonic() + TIME_LIMIT
    _check_version(program, deadline)
    with _input_pipe(key) as key_fd, _input_pipe(signature) as signature_fd:
        args = [program, "dgst", "-sha256", "-keyform", "DER", "-verify", f"/dev/fd/{key_fd}",
                "-signature", f"/dev/fd/{signature_fd}"]
        result = _run(args, deadline, input=data, pass_fds=(key_fd, signature_fd))
    if result.returncode < 0:
        raise _Rejected("signal")
    if result.returncode or result.stderr or result.stdout != b"Verified OK\n":
        raise _Rejected("verification")


def _finish(algorithm, public_key, data, signature, openssl):
    try:
        _check(algorithm, public_key, data, signature, openssl)
    except _Rejected as exc:
        return exc.args[0]
    except FileNotFoundError:
        return "program_missing"
    except subprocess.TimeoutExpired:
        return "timeout"
    except Exception:
        return "error"
    return None


def verify(algorithm, public_key, data, signature, *, openssl=DEFAULT_OPENSSL):
    """Check bytes against a stored COSE algorithm and a decoded public key.

    ES256 takes two 32-byte coordinates x and y. RS256 takes integers n and e.
    A route that needs to distinguish capacity from refusal takes a slot first.
    """
    if getattr(_local, "reserved", False):
        code = _finish(algorithm, public_key, data, signature, openssl)
    else:
        with verification_slot() as acquired:
            code = _finish(algorithm, public_key, data, signature, openssl) if acquired else "capacity"
    if code is None:
        return True
    try:
        audit("passkey_signature", "refused", code=code)
    except Exception:
        pass
    return False
