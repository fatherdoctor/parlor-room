# Passkey signature test vectors

The normal tests generate keys and signatures with the system OpenSSL.
To run the optional corpus test, set `PARLOR_WYCHEPROOF_DIR` to a local folder with the four files below.
Run `python3 -m unittest discover -s tests -p test_passkey_verify.py` from the repository root.
The test skips if the variable is unset.

## Wycheproof

Source: [C2SP/Wycheproof](https://github.com/C2SP/wycheproof/tree/cb2308fa39a7)
at commit `cb2308fa39a7`, in `testvectors_v1`.
License: Apache-2.0.

- `ecdsa_secp256r1_sha256_test.json` — sha256: 182db4f3e230f6f9fa9f800d2a614dede30284b8e8438bbfe1171905402e9332
- `rsa_signature_2048_sha256_test.json` — sha256: 94a917b01ff50fb874cfc05bf29b4af44868d944a6558201cf18380da93fb393
- `rsa_signature_3072_sha256_test.json` — sha256: 0f5f18cabfaad3e2792e82f7e9882f8999049b456714de924b8a5e202f61ca43
- `rsa_signature_4096_sha256_test.json` — sha256: 957aca128e30bd02c8982f8ca482d6521d16683f4bbc3f193cdfd4c8f04bc667

On 2026-12-24, OpenSSL 3.5.10 matched all 1,257 cases labeled valid or invalid.
The test skips the three cases labeled acceptable, which permit either response.

## NIST CAVP

Source: [NIST CAVP digital signatures](https://csrc.nist.gov/projects/cryptographic-algorithm-validation-program/digital-signatures).
The source archives are `186-4ecdsatestvectors.zip` (`SigVer.rsp`, 2011-05-09) and
`186-3rsatestvectors.zip` (`SigVer15_186-3.rsp`, 2011-03-16).
See the [NIST data terms](https://www.nist.gov/copyrights-disclaimers).

On 2026-12-24, a local check matched all 51 in-scope cases from these archives.
This includes 15 P-256 cases and 36 RSA PKCS #1 v1.5 cases, all with SHA-256.
The RSA archive has 2048-bit and 3072-bit cases for these settings.
The repository guard flags the data export, so the repository omits it.
