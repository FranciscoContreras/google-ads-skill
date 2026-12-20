from __future__ import annotations

import contextlib
import io
import json
import multiprocessing
import os
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

if sys.version_info < (3, 11):  # noqa: UP036
    sys.exit(f"google-ads-skill needs Python 3.11+ (found {sys.version_info[0]}.{sys.version_info[1]}).")

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "skills" / "google-ads" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import write_guard  # noqa: E402

POSIX = os.name != "nt"
POSIX_ONLY = unittest.skipUnless(POSIX, "POSIX file modes and symlink flags are not available on Windows")

CHECKSUM = write_guard.payload_checksum("mutate", {"ops": [1, 2, 3]})
CONTEXT_A = {"customer": "1234567890", "api": "v99", "login": "0000000000"}
CONTEXT_B = {"customer": "1234567890", "api": "v98", "login": "0000000000"}


def _claim_worker(env: dict[str, str], queue: multiprocessing.Queue) -> None:
    os.environ.update(env)
    import write_guard as guard

    try:
        guard.claim_validation(CHECKSUM, "mutate", CONTEXT_A)
    except guard.ApprovalRefused as exc:
        queue.put(exc.outcome)
    else:
        queue.put("ok")


def _mode(path: Path) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


class IsolatedStateCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.env = {
            "HOME": str(self.root / "home"),
            "XDG_STATE_HOME": str(self.root / "state"),
            "XDG_CACHE_HOME": str(self.root / "cache"),
        }
        patcher = mock.patch.dict(os.environ, self.env)
        patcher.start()
        self.addCleanup(patcher.stop)
        home = mock.patch.object(Path, "home", return_value=self.root / "home")
        home.start()
        self.addCleanup(home.stop)


class PathTests(IsolatedStateCase):
    def test_state_dir_uses_xdg_state_home(self) -> None:
        self.assertEqual(write_guard.state_dir(), self.root / "state" / "google-ads-skill")
        self.assertEqual(write_guard.approvals_dir(), self.root / "state" / "google-ads-skill" / "approvals")

    def test_state_dir_falls_back_to_home_when_blank(self) -> None:
        for blank in ("", "   "):
            with self.subTest(blank=blank), mock.patch.dict(os.environ, {"XDG_STATE_HOME": blank}):
                self.assertEqual(write_guard.state_dir(), self.root / "home" / ".local" / "state" / "google-ads-skill")


class PrivateFileTests(IsolatedStateCase):
    @POSIX_ONLY
    def test_write_private_bytes_is_0600_under_open_umask(self) -> None:
        target = self.root / "out" / "file.bin"
        old = os.umask(0)
        try:
            write_guard.write_private_bytes(target, b"data")
        finally:
            os.umask(old)
        self.assertEqual(_mode(target), 0o600)
        self.assertEqual(target.read_bytes(), b"data")

    def test_temp_file_name_is_unique_and_cleaned_up(self) -> None:
        target = self.root / "out" / "file.json"
        seen: list[str] = []
        real = write_guard.tempfile.mkstemp

        def spy(*args: object, **kwargs: object) -> tuple[int, str]:
            fd, name = real(*args, **kwargs)
            seen.append(name)
            return fd, name

        with mock.patch.object(write_guard.tempfile, "mkstemp", side_effect=spy):
            write_guard.write_private_bytes(target, b"one")
            write_guard.write_private_bytes(target, b"two")
        self.assertEqual(len(set(seen)), 2)
        for name in seen:
            self.assertNotRegex(Path(name).name, rf"\.tmp\.{os.getpid()}$")
        self.assertEqual([p.name for p in target.parent.iterdir()], ["file.json"])

    def test_injected_write_failure_leaves_no_temp_file(self) -> None:
        target = self.root / "out" / "file.json"
        write_guard.write_private_bytes(target, b"before")
        with mock.patch.object(write_guard.os, "fsync", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                write_guard.write_private_bytes(target, b"after")
        self.assertEqual([p.name for p in target.parent.iterdir()], ["file.json"])
        self.assertEqual(target.read_bytes(), b"before")

    def test_write_private_json_ends_with_newline(self) -> None:
        target = self.root / "out" / "file.json"
        write_guard.write_private_json(target, {"a": 1})
        self.assertEqual(json.loads(target.read_text()), {"a": 1})
        self.assertTrue(target.read_text().endswith("\n"))

    @POSIX_ONLY
    def test_ensure_private_dir_modes(self) -> None:
        parent = self.root / "existing"
        parent.mkdir()
        os.chmod(parent, 0o755)
        old = os.umask(0)
        try:
            write_guard.ensure_private_dir(parent / "a" / "b")
        finally:
            os.umask(old)
        self.assertEqual(_mode(parent), 0o755)
        self.assertEqual(_mode(parent / "a"), 0o700)
        self.assertEqual(_mode(parent / "a" / "b"), 0o700)

    @POSIX_ONLY
    def test_open_private_append_tightens_existing_file_and_prints_notice(self) -> None:
        target = self.root / "logs" / "audit.log"
        target.parent.mkdir()
        target.write_text("old\n")
        os.chmod(target, 0o644)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            handle = write_guard.open_private_append(target)
        with handle:
            handle.write("new\n")
        self.assertEqual(_mode(target), 0o600)
        self.assertEqual(
            err.getvalue(),
            f"[google-ads-skill] {target} was readable by other users; its mode is now 0600.\n",
        )
        self.assertEqual(target.read_text(), "old\nnew\n")

    @POSIX_ONLY
    def test_open_private_append_creates_0600_from_the_first_open(self) -> None:
        target = self.root / "logs" / "audit.log"
        old = os.umask(0)
        try:
            handle = write_guard.open_private_append(target)
        finally:
            os.umask(old)
        with handle:
            self.assertEqual(_mode(target), 0o600)

    @POSIX_ONLY
    def test_open_private_append_refuses_symlink(self) -> None:
        real = self.root / "real.log"
        real.write_text("")
        link = self.root / "link.log"
        link.symlink_to(real)
        with self.assertRaises(OSError):
            write_guard.open_private_append(link)

    @POSIX_ONLY
    def test_open_private_append_refuses_foreign_owner(self) -> None:
        target = self.root / "audit.log"
        target.write_text("")
        with mock.patch.object(write_guard.os, "getuid", return_value=os.getuid() + 1):
            with self.assertRaises(write_guard.PrivateFileError):
                write_guard.open_private_append(target)


class ApprovalTests(IsolatedStateCase):
    def _record(self, context: dict[str, object] = CONTEXT_A, kind: str = "mutate", **kwargs: float) -> Path:
        return write_guard.record_validation(CHECKSUM, kind, context, "1234567890", **kwargs)

    def test_record_then_claim_returns_record(self) -> None:
        path = self._record()
        self.assertEqual(path.name, f"{CHECKSUM}.{write_guard.context_digest(CONTEXT_A)[:16]}.json")
        record = write_guard.claim_validation(CHECKSUM, "mutate", CONTEXT_A)
        self.assertEqual(record["checksum"], CHECKSUM)
        self.assertEqual(record["kind"], "mutate")
        self.assertEqual(record["customer_id"], "1234567890")
        self.assertEqual(record["schema"], 1)
        self.assertEqual(record["context_digest"], write_guard.context_digest(CONTEXT_A))
        self.assertIsInstance(record["created_at"], float)
        self.assertFalse(path.exists())

    def _refusal(self, *args: object, **kwargs: object) -> str:
        with self.assertRaises(write_guard.ApprovalRefused) as caught:
            write_guard.claim_validation(*args, **kwargs)
        self.assertEqual(str(caught.exception), caught.exception.message)
        self.assertNotIn(CHECKSUM, caught.exception.message)
        return caught.exception.outcome

    def test_second_claim_is_replay(self) -> None:
        self._record()
        write_guard.claim_validation(CHECKSUM, "mutate", CONTEXT_A)
        self.assertEqual(self._refusal(CHECKSUM, "mutate", CONTEXT_A), "refused_replay")

    def test_claim_without_record(self) -> None:
        self.assertEqual(self._refusal(CHECKSUM, "mutate", CONTEXT_A), "refused_no_validation")

    def test_malformed_checksum(self) -> None:
        for bad in ("", "abc", CHECKSUM.upper(), "../" + CHECKSUM[3:], CHECKSUM + "\n"):
            with self.subTest(bad=bad):
                self.assertEqual(self._refusal(bad, "mutate", CONTEXT_A), "refused_no_validation")
                with self.assertRaises(ValueError):
                    write_guard.record_validation(bad, "mutate", CONTEXT_A, "1234567890")

    def test_other_context_is_mismatch_and_leaves_record_claimable(self) -> None:
        self._record()
        self.assertEqual(self._refusal(CHECKSUM, "mutate", CONTEXT_B), "refused_context_mismatch")
        record = write_guard.claim_validation(CHECKSUM, "mutate", CONTEXT_A)
        self.assertEqual(record["checksum"], CHECKSUM)

    def test_other_kind_same_context_is_mismatch(self) -> None:
        self._record(kind="offline-upload")
        self.assertEqual(self._refusal(CHECKSUM, "mutate", CONTEXT_A), "refused_context_mismatch")

    def test_stale_after_a_day(self) -> None:
        created = time.time()
        self._record(now=created)
        self.assertEqual(self._refusal(CHECKSUM, "mutate", CONTEXT_A, now=created + 86401), "refused_stale_validation")

    def test_within_a_day_still_claims(self) -> None:
        created = time.time()
        self._record(now=created)
        write_guard.claim_validation(CHECKSUM, "mutate", CONTEXT_A, now=created + 86399)

    def test_record_from_the_future_is_stale(self) -> None:
        created = time.time()
        self._record(now=created)
        self.assertEqual(self._refusal(CHECKSUM, "mutate", CONTEXT_A, now=created - 301), "refused_stale_validation")

    def test_small_future_skew_is_tolerated(self) -> None:
        created = time.time()
        self._record(now=created)
        write_guard.claim_validation(CHECKSUM, "mutate", CONTEXT_A, now=created - 299)

    @POSIX_ONLY
    def test_unsafe_directory(self) -> None:
        self._record()
        directory = write_guard.approvals_dir()
        os.chmod(directory, 0o755)
        with self.assertRaises(write_guard.PrivateFileError) as raised:
            self._record()
        self.assertNotIn(CHECKSUM, str(raised.exception))
        with self.assertRaises(write_guard.ApprovalRefused) as caught:
            write_guard.claim_validation(CHECKSUM, "mutate", CONTEXT_A)
        self.assertEqual(caught.exception.outcome, "refused_no_validation")
        self.assertEqual(caught.exception.message, write_guard.M_UNSAFE_DIR.format(dir=directory))
        self.assertNotIn(CHECKSUM, caught.exception.message)
        os.chmod(directory, 0o700)
        write_guard.claim_validation(CHECKSUM, "mutate", CONTEXT_A)

    @POSIX_ONLY
    def test_world_readable_record_is_refused(self) -> None:
        path = self._record()
        os.chmod(path, 0o644)
        self.assertEqual(self._refusal(CHECKSUM, "mutate", CONTEXT_A), "refused_no_validation")

    def test_garbage_record_is_mismatch(self) -> None:
        path = self._record()
        path.write_text("{not json")
        self.assertEqual(self._refusal(CHECKSUM, "mutate", CONTEXT_A), "refused_context_mismatch")

    def test_tampered_fields_are_mismatch(self) -> None:
        for field, value in (("schema", 2), ("checksum", "0" * 64), ("kind", "other"), ("context_digest", "x")):
            with self.subTest(field=field):
                path = self._record()
                data = json.loads(path.read_text())
                data[field] = value
                path.write_text(json.dumps(data))
                self.assertEqual(self._refusal(CHECKSUM, "mutate", CONTEXT_A), "refused_context_mismatch")

    def test_non_dict_and_bad_created_at(self) -> None:
        path = self._record()
        path.write_text("[1, 2]")
        self.assertEqual(self._refusal(CHECKSUM, "mutate", CONTEXT_A), "refused_context_mismatch")
        path = self._record()
        data = json.loads(path.read_text())
        data["created_at"] = "yesterday"
        path.write_text(json.dumps(data))
        self.assertEqual(self._refusal(CHECKSUM, "mutate", CONTEXT_A), "refused_stale_validation")

    def test_record_content_is_exact(self) -> None:
        stamp = 1_700_000_000.5
        path = self._record(now=stamp)
        self.assertEqual(
            json.loads(path.read_text()),
            {
                "schema": 1,
                "kind": "mutate",
                "checksum": CHECKSUM,
                "context_digest": write_guard.context_digest(CONTEXT_A),
                "created_at": stamp,
                "customer_id": "1234567890",
            },
        )

    def test_two_processes_one_wins(self) -> None:
        self._record()
        ctx = multiprocessing.get_context("spawn")
        queue = ctx.Queue()
        procs = [ctx.Process(target=_claim_worker, args=(dict(self.env), queue)) for _ in range(2)]
        for proc in procs:
            proc.start()
        results = sorted(queue.get(timeout=60) for _ in procs)
        for proc in procs:
            proc.join(timeout=60)
        self.assertEqual(results, ["ok", "refused_replay"])

    def test_pruning_removes_old_files_and_keeps_fresh(self) -> None:
        self._record()
        directory = write_guard.approvals_dir()
        old = directory / "old.consumed"
        fresh = directory / "fresh.consumed"
        old.write_text("x")
        fresh.write_text("x")
        eight_days_ago = time.time() - 8 * 86400
        os.utime(old, (eight_days_ago, eight_days_ago))
        self._record()
        self.assertFalse(old.exists())
        self.assertTrue(fresh.exists())


class MessageTests(unittest.TestCase):
    def test_messages_carry_no_checksum_and_templates_fill(self) -> None:
        names = [n for n in dir(write_guard) if n.startswith("M_")]
        self.assertEqual(len(names), 9)
        for name in names:
            with self.subTest(name=name):
                self.assertNotIn(CHECKSUM, getattr(write_guard, name))
        self.assertIn("/x", write_guard.M_UNSAFE_DIR.format(dir="/x"))
        self.assertIn("boom", write_guard.M_AUDIT.format(error="boom"))

    def test_constants(self) -> None:
        self.assertEqual(len(write_guard.AUDIT_OUTCOMES), 16)
        self.assertEqual(
            (write_guard.EXIT_OK, write_guard.EXIT_REFUSED, write_guard.EXIT_PARTIAL, write_guard.EXIT_UNKNOWN),
            (0, 2, 6, 7),
        )
        self.assertEqual(write_guard.EVENT_SOURCES, ("WEB", "APP", "IN_STORE", "PHONE", "MESSAGE", "OTHER"))


class ConfirmTests(unittest.TestCase):
    def test_confirm_matches(self) -> None:
        cases = [
            (None, "refused_no_confirm"),
            ("", "refused_no_confirm"),
            ("  ", "refused_no_confirm"),
            ("0" * 64, "refused_checksum_mismatch"),
            ("é" * 8, "refused_checksum_mismatch"),
            (CHECKSUM.upper(), None),
            (f"  {CHECKSUM}\n", None),
            (CHECKSUM, None),
        ]
        for confirm, expected in cases:
            with self.subTest(confirm=confirm):
                self.assertEqual(write_guard.confirm_matches(confirm, CHECKSUM), expected)


class ChecksumTests(unittest.TestCase):
    def test_key_order_is_irrelevant(self) -> None:
        a = write_guard.payload_checksum("mutate", {"a": 1, "b": {"c": 2, "d": 3}})
        b = write_guard.payload_checksum("mutate", {"b": {"d": 3, "c": 2}, "a": 1})
        self.assertEqual(a, b)
        self.assertRegex(a, r"^[0-9a-f]{64}$")

    def test_nan_and_infinity_raise(self) -> None:
        for bad in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                write_guard.payload_checksum("mutate", {"v": bad})

    def test_nested_value_and_kind_change_the_checksum(self) -> None:
        base = write_guard.payload_checksum("mutate", {"a": {"b": [1, 2]}})
        self.assertNotEqual(base, write_guard.payload_checksum("mutate", {"a": {"b": [1, 3]}}))
        self.assertNotEqual(base, write_guard.payload_checksum("upload", {"a": {"b": [1, 2]}}))

    def test_canonical_json_escapes_non_ascii(self) -> None:
        self.assertEqual(write_guard.canonical_json({"k": "é"}), b'{"k":"\\u00e9"}')

    def test_context_digest_ignores_key_order(self) -> None:
        self.assertEqual(
            write_guard.context_digest({"a": 1, "b": 2}),
            write_guard.context_digest({"b": 2, "a": 1}),
        )


class StrictJsonTests(unittest.TestCase):
    def test_duplicate_keys(self) -> None:
        for text in ('{"a": 1, "a": 2}', '{"x": {"a": 1, "a": 2}}', '[{"a": 1, "a": 2}]'):
            with self.subTest(text=text), self.assertRaisesRegex(write_guard.StrictJsonError, "duplicate key 'a'"):
                write_guard.loads_strict(text)

    def test_non_finite_tokens(self) -> None:
        for token in ("NaN", "Infinity", "-Infinity"):
            with (
                self.subTest(token=token),
                self.assertRaisesRegex(write_guard.StrictJsonError, f"{token} is not allowed"),
            ):
                write_guard.loads_strict(f'{{"v": {token}}}')

    def test_invalid_json_reports_position(self) -> None:
        with self.assertRaises(write_guard.StrictJsonError) as caught:
            write_guard.loads_strict('{\n  "a": 1,\n  oops\n}')
        self.assertRegex(str(caught.exception), r"^invalid JSON at line 3, column 3: ")

    def test_valid_round_trip(self) -> None:
        value = {"a": [1, 2.5, None, True], "b": {"c": "é"}}
        self.assertEqual(write_guard.loads_strict(json.dumps(value)), value)


class MoneyTests(unittest.TestCase):
    def _error(self, value: object, currency: object) -> write_guard.MoneyError:
        with self.assertRaises(write_guard.MoneyError) as caught:
            write_guard.parse_money(value, currency)
        return caught.exception

    def test_both_absent(self) -> None:
        for value in (None, "", "  "):
            for currency in (None, "", "  "):
                with self.subTest(value=value, currency=currency):
                    self.assertEqual(write_guard.parse_money(value, currency), (None, None))

    def test_one_side_only(self) -> None:
        err = self._error(5, None)
        self.assertEqual(err.field, "currency")
        self.assertEqual(
            err.message,
            "currency is required when a conversion value is given (three-letter ISO 4217 code such as EUR).",
        )
        err = self._error(None, "EUR")
        self.assertEqual(err.field, "value")
        self.assertEqual(err.message, "a conversion value is required when a currency is given; give both or neither.")

    def test_bad_values(self) -> None:
        cases = [
            (True, "conversion value must be a number, not true or false."),
            (False, "conversion value must be a number, not true or false."),
            ("NaN", "conversion value must be a finite number."),
            ("inf", "conversion value must be a finite number."),
            (float("nan"), "conversion value must be a finite number."),
            (float("inf"), "conversion value must be a finite number."),
            ("1e400", "conversion value must be a finite number."),
            ("-1", "conversion value cannot be negative."),
            (-0.01, "conversion value cannot be negative."),
            ("1,000", "conversion value '1,000' is not a number."),
            ("$5", "conversion value '$5' is not a number."),
            ("abc", "conversion value 'abc' is not a number."),
            ("1_0", "conversion value '1_0' is not a number."),
            ([], "conversion value [] is not a number."),
            ({}, "conversion value {} is not a number."),
        ]
        for value, message in cases:
            with self.subTest(value=value):
                err = self._error(value, "USD")
                self.assertEqual(err.field, "value")
                self.assertEqual(err.message, message)

    def test_good_values(self) -> None:
        cases = [(0, 0.0), ("0", 0.0), ("0.00", 0.0), ("12.5", 12.5), (12, 12.0), (" 3 ", 3.0), (2.5, 2.5)]
        for value, expected in cases:
            with self.subTest(value=value):
                amount, currency = write_guard.parse_money(value, "USD")
                self.assertEqual(amount, expected)
                self.assertIsInstance(amount, float)
                self.assertEqual(currency, "USD")

    def test_currency(self) -> None:
        self.assertEqual(write_guard.parse_money(1, "usd"), (1.0, "USD"))
        self.assertEqual(write_guard.parse_money(1, " eur "), (1.0, "EUR"))
        for bad in ("US", "USDX", "U5D", "ÉUR", 840):
            with self.subTest(bad=bad):
                err = self._error(1, bad)
                self.assertEqual(err.field, "currency")
                self.assertEqual(
                    err.message,
                    f"currency {bad!r} is not a three-letter code. "
                    "This is a syntax check only; Google validates the code itself.",
                )


class IdTests(unittest.TestCase):
    def test_customer_ids(self) -> None:
        self.assertEqual(write_guard.normalize_customer_id("1234567890"), "1234567890")
        self.assertEqual(write_guard.normalize_customer_id(" 123-456-7890 "), "1234567890")
        for bad in (
            "123-4567-890",
            "12345678901",
            "123456789",
            "１２３４５６７８９０",
            "123 456 7890",
            "abc",
            "",
            None,
            1234567890,
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError) as caught:
                write_guard.normalize_customer_id(bad)
            self.assertEqual(
                str(caught.exception),
                "not a Google Ads customer id: use ten digits, with or without dashes as 123-456-7890.",
            )

    def test_conversion_action_ids(self) -> None:
        self.assertEqual(write_guard.normalize_conversion_action_id("1"), "1")
        self.assertEqual(write_guard.normalize_conversion_action_id(" 42 "), "42")
        for bad in ("0", "007", "-1", "12a", "customers/1234567890/conversionActions/5", "", None, "٣"):
            with self.subTest(bad=bad), self.assertRaises(ValueError) as caught:
                write_guard.normalize_conversion_action_id(bad)
            self.assertEqual(
                str(caught.exception),
                "not a conversion action id: use the numeric id, not the resource name.",
            )


if __name__ == "__main__":
    unittest.main()
