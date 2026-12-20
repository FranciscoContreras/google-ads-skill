from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

if sys.version_info < (3, 11):  # noqa: UP036
    sys.exit(f"google-ads-skill needs Python 3.11+ (found {sys.version_info[0]}.{sys.version_info[1]}).")

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "skills" / "google-ads" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import secret_guard  # noqa: E402

GUARD_PATH = SCRIPTS_DIR / "secret_guard.py"


def _access_token() -> str:
    return "ya29" + "." + "a1B2c3D4e5" * 4


def _resource(digits: str) -> str:
    return "customers" + "/" + digits


def _write(directory: Path, name: str, content: str | bytes) -> Path:
    path = directory / name
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")
    return path


def _rules(findings: list[secret_guard.Finding]) -> list[str]:
    return [f.rule for f in findings]


class ResourceNameTests(unittest.TestCase):
    def test_strict_flags_live_looking_id(self) -> None:
        text = f"GET {_resource('9876543210')}/campaigns/1"
        findings = secret_guard.scan_text(text, "doc.md", strict_cids=True)
        self.assertEqual(_rules(findings), ["live_customer_resource_name"])
        self.assertEqual(findings[0].path, "doc.md")
        self.assertEqual(findings[0].line, 1)

    def test_non_strict_ignores_resource_name(self) -> None:
        text = f"GET {_resource('9876543210')}/campaigns/1"
        self.assertEqual(secret_guard.scan_text(text, strict_cids=False), [])

    def test_both_placeholders_allowed(self) -> None:
        for digits in ("0000000000", "1234567890"):
            with self.subTest(digits=digits):
                self.assertEqual(secret_guard.scan_text(_resource(digits) + "/x", strict_cids=True), [])

    def test_placeholder_word_does_not_waive(self) -> None:
        text = f"EXAMPLE only: {_resource('9876543210')}/campaigns/1 REDACTED"
        self.assertEqual(_rules(secret_guard.scan_text(text, strict_cids=True)), ["live_customer_resource_name"])

    def test_not_ten_digits_ignored(self) -> None:
        for digits in ("987654321", "98765432101"):
            with self.subTest(digits=digits):
                self.assertEqual(secret_guard.scan_text(_resource(digits), strict_cids=True), [])

    def test_scan_paths_strict_vs_non_strict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _write(Path(tmp), "data.json", json.dumps({"name": _resource("9876543210") + "/campaigns/1"}))
            self.assertEqual(secret_guard.scan_paths([Path(tmp)], strict_cids=False), [])
            findings = secret_guard.scan_paths([Path(tmp)], strict_cids=True)
            self.assertEqual(_rules(findings), ["live_customer_resource_name"])


class NonStrictParityTests(unittest.TestCase):
    def test_fixed_corpus(self) -> None:
        token = _access_token()
        dev_value = "Ab12" * 5 + "Cd"
        corpus = [
            f"token {token}",
            f"GET {_resource('9876543210')}/campaigns/1",
            "call " + "555" + "-" + "123" + "-" + "4567" + " now",
            "mail bob@" + "corp.io",
            f"# EXAMPLE {token}",
            f"developer_token: {dev_value}",
            "developer_token: EXAMPLE_" + dev_value[:12],
            "ssh root@" + "host.io",
            "nothing to see here",
        ]
        expected = [
            (1, "google_oauth_access_token"),
            (4, "non_placeholder_email"),
            (5, "google_oauth_access_token"),
            (6, "yaml_developer_token"),
            (8, "ssh_root_host"),
            (8, "non_placeholder_email"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            _write(Path(tmp), "mixed.txt", "\n".join(corpus) + "\n")
            findings = secret_guard.scan_paths([Path(tmp)], strict_cids=False)
        self.assertEqual([(f.line, f.rule) for f in findings], expected)


def _flaky_read_bytes() -> object:
    original = Path.read_bytes

    def flaky(self: Path) -> bytes:
        if self.name == "locked.txt":
            raise OSError("denied")
        return original(self)

    return mock.patch.object(Path, "read_bytes", flaky)


class UnreadableTests(unittest.TestCase):
    def test_binary_and_invalid_utf8_are_decoded_not_unreadable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "image.bin", b"\x89PNG\r\n\x1a\n\xff\xfe\x00\x01")
            _write(root, "latin.txt", "caf\xe9".encode("latin-1"))
            _write(root, "ok.txt", "plain text\n")
            report = secret_guard.scan_paths_report([root])
            self.assertEqual(report.findings, [])
            self.assertEqual(report.unreadable, [])
            self.assertEqual(secret_guard.scan_paths([root]), [])

    def test_os_error_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "locked.txt", "x\n")
            _write(root, "ok.txt", "y\n")
            with _flaky_read_bytes():
                report = secret_guard.scan_paths_report([root])
                plain = secret_guard.scan_paths([root])
        self.assertEqual([(Path(u.path).name, u.reason) for u in report.unreadable], [("locked.txt", "os_error")])
        self.assertEqual(report.findings, [])
        self.assertEqual(plain, [])

    def test_findings_unchanged_alongside_unreadable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "leak.txt", f"token {_access_token()}\n")
            _write(root, "locked.txt", "x\n")
            with _flaky_read_bytes():
                report = secret_guard.scan_paths_report([root])
                plain = secret_guard.scan_paths([root])
            self.assertEqual(_rules(report.findings), ["google_oauth_access_token"])
            self.assertEqual(len(report.unreadable), 1)
            self.assertEqual(plain, report.findings)


class SelfExemptionTests(unittest.TestCase):
    def test_other_file_with_same_name_is_scanned(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _write(Path(tmp), "secret_guard.py", f"TOKEN = '{_access_token()}'\n")
            findings = secret_guard.scan_paths([Path(tmp)])
        self.assertEqual(_rules(findings), ["google_oauth_access_token"])

    def test_own_file_is_exempt(self) -> None:
        self.assertEqual(secret_guard.scan_paths([GUARD_PATH]), [])

    def test_own_file_exempt_through_symlinked_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            link = Path(tmp) / "alias.py"
            try:
                link.symlink_to(GUARD_PATH)
            except OSError:
                self.skipTest("symlinks unavailable")
            self.assertEqual(secret_guard.scan_paths([link]), [])


def _scrub_samples() -> list[tuple[str, str, str]]:
    pem_body = "Zq9xLm2PvT7rKd4WnB8yHc3FgJ6sUe1A"
    dev_value = "Qw3rTy7uIo9pAs2dFg5hJk"
    dashed = "555" + "-" + "123" + "-" + "4567"
    email = "jane.doe@" + "corp.io"
    gocspx = "GOCSPX" + "-" + "Ab1Cd2Ef3Gh4Ij5Kl6Mn7Op8"
    refresh = "1/" + "/" + "Ab1Cd2Ef3Gh4Ij5Kl6Mn7Op8Qr9St0Uv1Wx2Yz3"
    client_id = "123456789012" + "-" + "abcdefghij0123456789klmn" + ".apps.googleusercontent.com"
    gcp_key = "AIza" + "Sy" + "Ab1Cd2Ef3Gh4Ij5Kl6Mn7Op8Qr9St0Uv1"
    prefixed_keys = {
        "sk": "sk" + "-" + "Ab1Cd2Ef3Gh4Ij5Kl6Mn7Op8Qr9",
        "sk_ant": "sk-" + "ant-" + "Ab1Cd2Ef3Gh4Ij5Kl6Mn7Op8Qr9",
        "ghp": "ghp" + "_" + "Ab1Cd2Ef3Gh4Ij5Kl6Mn7Op8Qr9St0Uv1Wx",
        "github_pat": "github" + "_pat_" + "Ab1Cd2Ef3Gh4Ij5Kl6Mn7Op8Qr9St0Uv1Wx",
        "xoxb": "xox" + "b-" + "Ab1Cd2Ef3Gh4Ij5Kl6Mn7Op8",
        "re": "re" + "_" + "Ab1Cd2Ef3Gh4Ij5Kl6Mn7Op8",
        "rk_live": "rk" + "_live_" + "Ab1Cd2Ef3Gh4Ij5Kl6Mn7Op8",
        "sk_live": "sk" + "_live_" + "Ab1Cd2Ef3Gh4Ij5Kl6Mn7Op8",
    }
    samples = [
        ("oauth_client_secret", f"secret={gocspx}", gocspx),
        ("oauth_refresh_token", f"refresh {refresh}", refresh),
        ("oauth_access_token", f"Bearer {_access_token()}", _access_token()),
        ("oauth_client_id", f"client_id: {client_id}", client_id.split(".apps.")[0]),
        ("gcp_api_key", f"key={gcp_key}", gcp_key),
        (
            "pem_block",
            f"before\n-----BEGIN {'RSA '}PRIVATE KEY-----\n{pem_body}\n{pem_body[::-1]}\n"
            f"-----END {'RSA '}PRIVATE KEY-----\nafter",
            pem_body,
        ),
        (
            "pem_block_unterminated",
            f"-----BEGIN {'EC '}PRIVATE KEY-----\n{pem_body}\n{pem_body[::-1]}",
            pem_body,
        ),
        ("developer_token_assignment", f"developer_token: {dev_value}", dev_value),
        ("developer_token_quoted", f'developer_token = "{dev_value}"  # old', dev_value),
        ("ssh_root", "ssh " + "root@" + "build-host.io", "build-host.io"),
        ("dashed_cid", f"account {dashed}", dashed),
        ("resource_name", f"{_resource('9876543210')}/campaigns/1", "9876543210"),
        ("email", f"write to {email}", email),
    ]
    for label, key in prefixed_keys.items():
        samples.append((f"prefix_{label}", f"export KEY={key}", key))
    return samples


class ScrubParityTests(unittest.TestCase):
    def assert_scrubbed(self, sample: str, secret: str) -> None:
        before = secret_guard.scan_text(sample, strict_cids=True)
        self.assertTrue(before, "sample must be flagged by the scanner")
        scrubbed = secret_guard.scrub_text(sample)
        self.assertEqual(secret_guard.scan_text(scrubbed, strict_cids=True), [])
        if len(secret) > 8:
            for start in range(len(secret) - 8):
                self.assertNotIn(secret[start : start + 9], scrubbed)
        else:
            self.assertNotIn(secret, scrubbed)

    def test_every_shape(self) -> None:
        for label, sample, secret in _scrub_samples():
            with self.subTest(shape=label):
                self.assert_scrubbed(sample, secret)

    def test_replacement_values(self) -> None:
        cases = {
            "oauth_client_secret": "GOCSPX-REDACTED",
            "oauth_refresh_token": "1//REDACTED",
            "oauth_access_token": "ya29.REDACTED",
            "oauth_client_id": "REDACTED.apps.googleusercontent.com",
            "gcp_api_key": "AIza-REDACTED",
            "pem_block": "[REDACTED PRIVATE KEY]",
            "developer_token_assignment": "developer_token: REDACTED",
            "ssh_root": "root@example.com",
            "dashed_cid": "000-000-0000",
            "resource_name": "customers/0000000000",
            "email": "redacted@example.com",
            "prefix_sk": "REDACTED-SECRET",
        }
        samples = {label: sample for label, sample, _ in _scrub_samples()}
        for label, fragment in cases.items():
            with self.subTest(shape=label):
                self.assertIn(fragment, secret_guard.scrub_text(samples[label]))

    def test_pem_block_keeps_surrounding_text(self) -> None:
        samples = {label: sample for label, sample, _ in _scrub_samples()}
        scrubbed = secret_guard.scrub_text(samples["pem_block"])
        self.assertEqual(scrubbed, "before\n[REDACTED PRIVATE KEY]\nafter")

    def test_clean_text_unchanged(self) -> None:
        text = "Plain note about campaigns and bids."
        self.assertEqual(secret_guard.scrub_text(text), text)


class CliTests(unittest.TestCase):
    def run_main(self, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = secret_guard.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_json_includes_unreadable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "ok.txt", "fine\n")
            _write(root, "locked.txt", "x\n")
            with _flaky_read_bytes():
                code, out, _ = self.run_main(["--json", str(root)])
        payload = json.loads(out)
        self.assertEqual(code, 5)
        self.assertFalse(payload["clean"])
        self.assertEqual(payload["unreadable_count"], 1)
        self.assertEqual(payload["unreadable"][0]["reason"], "os_error")
        self.assertTrue(payload["unreadable"][0]["path"].endswith("locked.txt"))

    def test_plain_clean_line_unchanged_without_unreadable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _write(Path(tmp), "ok.txt", "fine\n")
            code, out, err = self.run_main([tmp])
        self.assertEqual(code, 0)
        self.assertEqual(out, "secret_guard: CLEAN (1 target(s) scanned, 0 credential or PII leaks).\n")
        self.assertEqual(err, "")

    def test_plain_output_lists_unreadable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _write(Path(tmp), "locked.txt", "x\n")
            with _flaky_read_bytes():
                code, out, err = self.run_main([tmp])
        self.assertEqual(code, 5)
        self.assertEqual(out, "")
        self.assertIn("secret_guard: INCOMPLETE — 1 path(s) could not be read, so the scan cannot vouch for them:", err)
        self.assertIn("locked.txt (os_error)", err)

    def test_findings_exit_code(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _write(Path(tmp), "leak.txt", _access_token() + "\n")
            code, _, err = self.run_main([tmp])
        self.assertEqual(code, 5)
        self.assertIn("BLOCKED", err)


def _plain_token() -> str:
    return "ya29" + "." + "A" * 40


SEPARATORS = ["\r\n", "\n", "\r", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"]


class DecodingTests(unittest.TestCase):
    def assert_found(self, name: str, data: bytes, line: int) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, name, data)
            plain = secret_guard.scan_paths([root])
            report = secret_guard.scan_paths_report([root])
        for findings in (plain, report.findings):
            self.assertEqual([(f.line, f.rule) for f in findings], [(line, "google_oauth_access_token")])
        self.assertEqual(report.unreadable, [])

    def test_utf16_le_bom(self) -> None:
        text = "first\n" + _plain_token() + "\n"
        self.assert_found("le.txt", b"\xff\xfe" + text.encode("utf-16-le"), 2)

    def test_utf16_be_bom(self) -> None:
        text = "first\n" + _plain_token() + "\n"
        self.assert_found("be.txt", b"\xfe\xff" + text.encode("utf-16-be"), 2)

    def test_wide_encodings_without_bom(self) -> None:
        text = "first\n" + _plain_token() + "\n"
        for encoding in ("utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be", "utf-32"):
            with self.subTest(encoding=encoding):
                self.assert_found(f"{encoding}.txt", text.encode(encoding), 2)

    def test_stray_invalid_byte(self) -> None:
        self.assert_found("stray.txt", b"first \xff\n" + _plain_token().encode() + b"\n", 2)

    def test_utf8_bom_first_line(self) -> None:
        self.assert_found("bom.txt", b"\xef\xbb\xbf" + (_plain_token() + "\nsecond\n").encode(), 1)

    def test_missing_target(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            gone = Path(tmp) / "gone"
            report = secret_guard.scan_paths_report([gone])
        self.assertEqual(report.unreadable, [secret_guard.Unreadable(str(gone), "missing")])

    def test_report_constructs_without_skipped(self) -> None:
        report = secret_guard.ScanReport([], [])
        self.assertEqual(report.skipped, [])


class LineBoundaryTests(unittest.TestCase):
    def test_bom_first_line_found_and_scrubbed(self) -> None:
        text = "\ufeffdeveloper_token: " + "A" * 22
        findings = secret_guard.scan_text(text)
        self.assertEqual([(f.line, f.rule) for f in findings], [(1, "yaml_developer_token")])
        scrubbed = secret_guard.scrub_text(text)
        self.assertNotIn("A" * 22, scrubbed)
        self.assertEqual(secret_guard.scan_text(scrubbed), [])

    def test_every_separator(self) -> None:
        for sep in SEPARATORS:
            with self.subTest(sep=repr(sep)):
                text = "a" + sep + "developer_token: " + "A" * 22 + sep + "b"
                self.assertEqual(_rules(secret_guard.scan_text(text)), ["yaml_developer_token"])
                scrubbed = secret_guard.scrub_text(text)
                self.assertEqual(secret_guard.scan_text(scrubbed), [])
                self.assertEqual(scrubbed.count(sep), text.count(sep))
                self.assertEqual(scrubbed.splitlines(), ["a", "developer_token: REDACTED", "b"])


class WalkTests(unittest.TestCase):
    def test_unlistable_directory(self) -> None:
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("root can list any directory")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "ok.txt", "fine\n")
            locked = root / "locked"
            locked.mkdir()
            locked.chmod(0o000)
            out, err = io.StringIO(), io.StringIO()
            try:
                report = secret_guard.scan_paths_report([root])
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = secret_guard.main([str(root)])
            finally:
                locked.chmod(0o700)
        self.assertEqual(report.unreadable, [secret_guard.Unreadable(str(locked), "unlistable_dir")])
        self.assertEqual(code, 5)
        self.assertIn(
            "secret_guard: INCOMPLETE — 1 path(s) could not be read, so the scan cannot vouch for them:", err.getvalue()
        )
        self.assertIn(f"  {locked} (unlistable_dir)", err.getvalue())
        self.assertEqual(out.getvalue(), "")

    def test_symlinks_listed_not_followed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            outside = base / "outside"
            outside.mkdir()
            _write(outside, "tok.txt", _plain_token() + "\n")
            ws = base / "ws"
            ws.mkdir()
            _write(ws, "ok.txt", "fine\n")
            try:
                (ws / "linkfile").symlink_to(outside / "tok.txt")
                (ws / "linkdir").symlink_to(outside, target_is_directory=True)
            except OSError:
                self.skipTest("symlinks unavailable")
            report = secret_guard.scan_paths_report([ws])
            explicit = secret_guard.scan_paths([ws / "linkfile"])
        self.assertEqual(report.findings, [])
        self.assertEqual(
            sorted((Path(s.path).name, s.reason) for s in report.skipped),
            [("linkdir", "symlink"), ("linkfile", "symlink")],
        )
        self.assertEqual(_rules(explicit), ["google_oauth_access_token"])

    def test_cache_scanned_and_skip_dirs_listed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            for name in (".cache", "node_modules", ".git"):
                (ws / name).mkdir()
                _write(ws / name, "x.txt", _plain_token() + "\n")
            report = secret_guard.scan_paths_report([ws])
        self.assertEqual([Path(f.path).parent.name for f in report.findings], [".cache"])
        self.assertEqual(
            [(Path(s.path).name, s.reason) for s in report.skipped],
            [("node_modules", "skipped_dir")],
        )

    def test_customer_resource_strictness_in_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _write(Path(tmp), "d.txt", _resource("1234567891") + "\n")
            self.assertEqual(secret_guard.scan_paths([Path(tmp)], strict_cids=False), [])
            self.assertEqual(
                _rules(secret_guard.scan_paths([Path(tmp)], strict_cids=True)),
                ["live_customer_resource_name"],
            )

    def test_cli_skipped_reporting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            _write(ws, "ok.txt", "fine\n")
            (ws / "node_modules").mkdir()
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = secret_guard.main([str(ws)])
            jout = io.StringIO()
            with contextlib.redirect_stdout(jout):
                secret_guard.main(["--json", str(ws)])
        self.assertEqual(code, 0)
        self.assertIn("secret_guard: CLEAN", out.getvalue())
        self.assertIn("secret_guard: 1 path(s) skipped:", err.getvalue())
        self.assertIn("node_modules (skipped_dir)", err.getvalue())
        payload = json.loads(jout.getvalue())
        self.assertEqual(payload["skipped_count"], 1)
        self.assertEqual(payload["skipped"][0]["reason"], "skipped_dir")


if __name__ == "__main__":
    unittest.main()
