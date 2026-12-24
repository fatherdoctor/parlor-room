"""Generate disposable test keys. Keep their private parts in memory."""

import subprocess

from parlor_room.passkey_verify import DEFAULT_OPENSSL, ES256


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
