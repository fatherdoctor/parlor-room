import json
import os
import stat
import subprocess
import sys
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from passkey_keys import generate_key, openssl_of_root, sign
from parlor_room import passkey_verify as verifier
from parlor_room.passkey_verify import ES256, RS256, verify, verification_slot

_DER = bytes.fromhex("3006020101020101")
_PUBLIC = {"x": bytes(32), "y": bytes(32)}
_VERSION = subprocess.CompletedProcess([], 0, b"OpenSSL 3.5.0 1 Jan 2025\n", b"")
_OK = subprocess.CompletedProcess([], 0, b"Verified OK\n", b"")
_SOURCE_FILES = {
    "ecdsa_secp256r1_sha256_test.json": ES256,
    "rsa_signature_2048_sha256_test.json": RS256,
    "rsa_signature_3072_sha256_test.json": RS256,
    "rsa_signature_4096_sha256_test.json": RS256,
}


class VerifyInput(unittest.TestCase):
    def test_rejects_before_spawn(self):
        for algorithm, key, data, signature, code in (
            (999, _PUBLIC, b"", _DER, "algorithm"),
            (ES256, _PUBLIC, bytes(6145), _DER, "input"),
            (RS256, {"n": 3, "e": 3}, b"", bytes(601), "input"),
            (ES256, {"x": bytes(33), "y": bytes(32)}, b"", _DER, "key"),
            (ES256, bytes(33), b"", _DER, "key"),
            (RS256, {"n": (1 << 2047) + 1, "e": 4}, b"", b"x", "key"),
            (RS256, {"n": (1 << 4096) + 1, "e": 3}, b"", b"x", "key"),
            (RS256, {"n": 29, "e": 3}, b"", b"x", "key"),
            (RS256, {"n": (1 << 2047) + 1, "e": 3}, b"", bytes(255), "signature_format"),
            (RS256, {"n": (1 << 2047) + 1, "e": 3}, b"", bytes(257), "signature_format"),
            (ES256, _PUBLIC, b"", _DER + b"\0", "signature_format"),
            (ES256, _PUBLIC, b"", bytes.fromhex("3006020180020101"), "signature_format"),
            (ES256, _PUBLIC, b"", bytes.fromhex("3006020100020101"), "signature_format"),
            (ES256, _PUBLIC, b"", bytes.fromhex("300702020001020101"), "signature_format"),
            (ES256, _PUBLIC, b"", verifier._tlv(48, verifier._integer(verifier._P256_ORDER)
                                                + verifier._integer(1)), "signature_format"),
        ):
            with self.subTest(code=code), patch.object(verifier, "audit") as audit, (
                patch.object(verifier.subprocess, "run")
            ) as run:
                self.assertFalse(verify(algorithm, key, data, signature))
                run.assert_not_called()
                audit.assert_called_once_with("passkey_signature", "refused", code=code)

    def test_a_program_that_root_does_not_own_is_refused(self):
        """The look at the owner itself, so without `openssl_of_root`. The files are invented; one has another owner."""
        program = verifier.DEFAULT_OPENSSL
        for foreign, code in ((None, None), (program, "program_permissions"),
                              (str(Path(program).parent), "program_permissions"), ("/", "program_permissions")):
            def lstat(entry):
                kind = stat.S_IFREG if str(entry) == program else stat.S_IFDIR
                return SimpleNamespace(st_mode=kind | 0o755, st_uid=65534 if str(entry) == foreign else 0)

            with self.subTest(foreign=foreign), patch.object(Path, "lstat", lstat), (
                patch.object(verifier.subprocess, "run", side_effect=[_VERSION, _OK])
            ) as run, patch.object(verifier, "audit") as audit:
                self.assertIs(verify(ES256, _PUBLIC, b"message", _DER), code is None)
                if code is None:
                    audit.assert_not_called()
                else:
                    run.assert_not_called()
                    audit.assert_called_once_with("passkey_signature", "refused", code=code)

    @openssl_of_root()
    def test_untrusted_and_missing_path(self):
        for program, code in (("openssl", "program_path"), ("/tmp/openssl", "program_permissions"),
                              ("/usr/bin/no-openssl-here", "program_missing")):
            with self.subTest(program=program), patch.object(verifier, "audit") as audit:
                self.assertFalse(verify(ES256, _PUBLIC, b"message", _DER, openssl=program))
                audit.assert_called_once_with("passkey_signature", "refused", code=code)

    @openssl_of_root()
    def test_process_contract(self):
        data = b"unique test input"

        def fake_run(args, **options):
            self.assertEqual(options["cwd"], "/")
            self.assertEqual(options["env"], {})
            self.assertLessEqual(options["timeout"], 5)
            if args[1] == "version":
                self.assertEqual(options["stdin"], subprocess.DEVNULL)
                return _VERSION
            self.assertEqual(args[1:6], ["dgst", "-sha256", "-keyform", "DER", "-verify"])
            self.assertEqual(args[7], "-signature")
            self.assertEqual(options["input"], data)
            key_fd, sig_fd = options["pass_fds"]
            self.assertEqual(args[6], f"/dev/fd/{key_fd}")
            self.assertEqual(args[8], f"/dev/fd/{sig_fd}")
            self.assertEqual(os.read(key_fd, 4096), verifier._public_der(ES256, _PUBLIC))
            self.assertEqual(os.read(sig_fd, 4096), _DER)
            return _OK

        with patch.object(verifier.subprocess, "run", side_effect=fake_run) as run:
            self.assertTrue(verify(ES256, _PUBLIC, data, _DER))
            self.assertEqual(run.call_count, 2)

    @openssl_of_root()
    def test_refuses_program_failures(self):
        for result, code in (
            (subprocess.CompletedProcess([], 0, b"Verified OK\nextra", b""), "verification"),
            (subprocess.CompletedProcess([], 0, b"", b"Verified OK\n"), "verification"),
            (subprocess.CompletedProcess([], 0, b"Verified OK\n", b"extra"), "verification"),
            (subprocess.CompletedProcess([], 1, b"Verified OK\n", b""), "verification"),
            (subprocess.CompletedProcess([], -9, b"", b""), "signal"),
            (subprocess.TimeoutExpired("openssl", 5), "timeout"),
        ):
            with self.subTest(code=code), patch.object(verifier, "audit") as audit, (
                patch.object(verifier.subprocess, "run", side_effect=[_VERSION, result])
            ):
                self.assertFalse(verify(ES256, _PUBLIC, b"message", _DER))
                audit.assert_called_once_with("passkey_signature", "refused", code=code)
        old = subprocess.CompletedProcess([], 0, b"OpenSSL 1.1.0  25 Aug 2016\n", b"")
        with patch.object(verifier.subprocess, "run", return_value=old) as run:
            self.assertFalse(verify(ES256, _PUBLIC, b"message", _DER))
            run.assert_called_once()

    @openssl_of_root()
    def test_expired_budget_cannot_start_verification(self):
        with patch.object(verifier.time, "monotonic", side_effect=[0, 1, 2, 5.1]), (
            patch.object(verifier.subprocess, "run", return_value=_VERSION)
        ) as run, patch.object(verifier, "audit") as audit:
            self.assertFalse(verify(ES256, _PUBLIC, b"message", _DER))
            run.assert_called_once()
            audit.assert_called_once_with("passkey_signature", "refused", code="timeout")

    @openssl_of_root()
    def test_late_success_result_is_refused(self):
        with patch.object(verifier.time, "monotonic", side_effect=[0, 0, 0, 0, 5.1]), (
            patch.object(verifier.subprocess, "run", side_effect=[_VERSION, _OK])
        ), patch.object(verifier, "audit") as audit:
            self.assertFalse(verify(ES256, _PUBLIC, b"message", _DER))
            audit.assert_called_once_with("passkey_signature", "refused", code="timeout")

    @unittest.skipUnless(os.name == "posix", "inherited descriptors require POSIX")
    def test_real_substitute_process_failures(self):
        run = subprocess.run
        for script, code in (
            ("print('Verified OK', file=sys.stderr)", "verification"),
            ("print('Verified OK'); sys.exit(1)", "verification"),
            ("print('Verified OK'); print('more')", "verification"),
            ("time.sleep(60); print('Verified OK')", "timeout"),
            ("print('Verified OK', flush=True); time.sleep(60)", "timeout"),
            ("time.sleep(60)", "timeout"),
        ):
            def substitute(args, **options):
                if args[1] == "version":
                    return _VERSION
                return run([sys.executable, "-I", "-c", "import sys, time; " + script], **options)

            with self.subTest(script=script), patch.object(verifier, "TIME_LIMIT", 1), (
                patch.object(verifier, "_trusted_program", return_value=verifier.DEFAULT_OPENSSL)
            ), patch.object(verifier.subprocess, "run", side_effect=substitute), (
                patch.object(verifier, "audit")
            ) as audit:
                self.assertFalse(verify(ES256, _PUBLIC, b"message", _DER))
                audit.assert_called_once_with("passkey_signature", "refused", code=code)

    def test_input_pipe_never_takes_a_standard_stream(self):
        script = ("import os, sys; from parlor_room.passkey_verify import _input_pipe\n"
                  "os.close(0)\n"
                  "with _input_pipe(b'key') as fd:\n"
                  "    sys.exit(0 if fd > 2 and os.read(fd, 9) == b'key' else 3)\n")
        done = subprocess.run([sys.executable, "-c", script], cwd=Path(__file__).resolve().parents[1],
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_four_checks_share_capacity_with_route_reservations(self):
        ready = threading.Barrier(5, timeout=10)
        release = threading.Event()

        def check(*_arguments):
            ready.wait()
            if not release.wait(10):
                raise RuntimeError("timed out")

        def request():
            with verification_slot() as acquired:
                return acquired and verify(ES256, _PUBLIC, b"message", _DER)

        with patch.object(verifier, "_check", side_effect=check), ThreadPoolExecutor(4) as pool:
            active = [pool.submit(request) for _ in range(4)]
            try:
                ready.wait()
                with verification_slot() as acquired:
                    self.assertFalse(acquired)
                with patch.object(verifier, "audit") as audit:
                    self.assertFalse(verify(ES256, _PUBLIC, b"message", _DER))
                    audit.assert_called_once_with("passkey_signature", "refused", code="capacity")
            finally:
                release.set()
            self.assertTrue(all(task.result() for task in active))
        with verification_slot() as acquired:
            self.assertTrue(acquired)


@unittest.skipUnless(Path(verifier.DEFAULT_OPENSSL).is_file() and os.path.isdir("/dev/fd"),
                     "system OpenSSL and inherited descriptors required")
@openssl_of_root()
class VerifyWithOpenSSL(unittest.TestCase):
    def test_generated_keys(self):
        for algorithm in (ES256, RS256):
            with self.subTest(algorithm=algorithm):
                private, public = generate_key(algorithm)
                data = b"test message"
                signature = sign(private, data)
                self.assertTrue(verify(algorithm, public, data, signature))
                self.assertFalse(verify(algorithm, public, data + b"x", signature))
                self.assertFalse(verify(algorithm, public, data, signature + b"\0"))

    def test_wycheproof(self):
        folder = os.environ.get("PARLOR_WYCHEPROOF_DIR")
        if not folder:
            self.skipTest("PARLOR_WYCHEPROOF_DIR is unset")
        with patch.object(verifier, "audit"):
            for filename, algorithm in _SOURCE_FILES.items():
                vectors = json.loads((Path(folder) / filename).read_bytes())
                for group in vectors["testGroups"]:
                    raw = group["publicKey"]
                    if algorithm == ES256:
                        key = {name: int(raw[field], 16).to_bytes(32, "big")
                               for name, field in (("x", "wx"), ("y", "wy"))}
                    else:
                        key = {"n": int(raw["modulus"], 16), "e": int(raw["publicExponent"], 16)}
                    for case in group["tests"]:
                        if case["result"] == "acceptable":
                            continue
                        with self.subTest(file=filename, case=case["tcId"]):
                            self.assertEqual(
                                verify(algorithm, key, bytes.fromhex(case["msg"]), bytes.fromhex(case["sig"])),
                                case["result"] == "valid",
                            )
