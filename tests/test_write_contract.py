"""Tests for the shared write contract of `gads.py mutate` and `gads.py offline-upload`.

Everything is offline: HTTP is faked at urllib.request.urlopen (or gads.api_call where the transport is irrelevant),
and HOME, the state and cache directories and the config path point into a temporary directory.
"""

from __future__ import annotations

import contextlib
import copy
import email.message
import io
import json
import os
import re
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from typing import Any
from unittest import mock

if sys.version_info < (3, 11):  # noqa: UP036
    sys.exit(f"google-ads-skill needs Python 3.11+ (found {sys.version_info[0]}.{sys.version_info[1]}).")

TESTS_DIR = Path(__file__).resolve().parent
SCRIPTS_DIR = TESTS_DIR.parent / "skills" / "google-ads" / "scripts"
ATOMIC_EXAMPLE = TESTS_DIR.parent / "skills" / "google-ads" / "assets" / "atomic-campaign-build.example.json"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import gads  # noqa: E402
import write_guard  # noqa: E402

CID = "1234567890"
OTHER_CID = "0000000000"
CAMPAIGN = f"customers/{CID}/campaigns/55"
AD_GROUP = f"customers/{CID}/adGroups/66"
UPLOAD_PATH = f"customers/{CID}:uploadClickConversions"


def http_error(code: int, body: str = "{}", request_id: str | None = None) -> urllib.error.HTTPError:
    headers = email.message.Message()
    if request_id:
        headers["request-id"] = request_id
    return urllib.error.HTTPError("https://example.invalid", code, "err", headers, io.BytesIO(body.encode()))


class FakeResponse:
    def __init__(self, raw: Any, request_id: str | None = "rid-ok") -> None:
        self._raw = raw if isinstance(raw, bytes) else json.dumps(raw).encode()
        self.headers = {"request-id": request_id} if request_id else {}

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *_a: object) -> None:
        return None

    def read(self) -> bytes:
        return self._raw


def accounted(body: Any, _n: int) -> dict[str, Any]:
    if not isinstance(body, dict) or body.get("validateOnly") is not False:
        return {}
    if "mutateOperations" in body:
        return {
            "mutateOperationResponses": [{"campaignResult": {"resourceName": "c"}} for _ in body["mutateOperations"]]
        }
    if "conversions" in body:
        return {"results": [{"conversionAction": "x"} for _ in body["conversions"]]}
    return {}


class FakeHttp:
    def __init__(self, handler: Any = None) -> None:
        self.handler = handler or accounted
        self.requests: list[dict[str, Any]] = []

    def __call__(self, req: Any, timeout: float = 0) -> Any:
        body = json.loads(req.data) if req.data else None
        self.requests.append({"url": req.full_url, "body": body, "auth": req.get_header("Authorization")})
        result = self.handler(body, len(self.requests))
        if isinstance(result, BaseException):
            raise result
        return result if hasattr(result, "read") else FakeResponse(result)

    def live(self) -> list[dict[str, Any]]:
        return [r for r in self.requests if r["body"] and r["body"].get("validateOnly") is False]

    def validations(self) -> list[dict[str, Any]]:
        return [r for r in self.requests if r["body"] and r["body"].get("validateOnly") is True]


def paused_ops() -> list[dict[str, Any]]:
    return [
        {
            "campaignBudgetOperation": {
                "create": {
                    "resourceName": f"customers/{CID}/campaignBudgets/-1",
                    "name": "B",
                    "amountMicros": "1000000",
                }
            }
        },
        {
            "campaignOperation": {
                "create": {
                    "resourceName": f"customers/{CID}/campaigns/-2",
                    "name": "C",
                    "status": "PAUSED",
                    "campaignBudget": f"customers/{CID}/campaignBudgets/-1",
                }
            }
        },
    ]


def update_ops() -> list[dict[str, Any]]:
    return [
        {
            "campaignBudgetOperation": {
                "update": {"resourceName": f"customers/{CID}/campaignBudgets/7", "name": "one"},
                "updateMask": "name",
            }
        },
        {
            "campaignBudgetOperation": {
                "update": {"resourceName": f"customers/{CID}/campaignBudgets/8", "name": "two"},
                "updateMask": "name",
            }
        },
    ]


def campaign_update(body: dict[str, Any], mask: str | None) -> dict[str, Any]:
    wrapper: dict[str, Any] = {"update": {"resourceName": CAMPAIGN, **body}}
    if mask is not None:
        wrapper["updateMask"] = mask
    return {"campaignOperation": wrapper}


def partial_error(index: int, message: str, field: str = "mutate_operations") -> dict[str, Any]:
    return {
        "message": "Partial failure",
        "details": [
            {
                "errors": [
                    {"message": message, "location": {"fieldPathElements": [{"fieldName": field, "index": index}]}}
                ]
            }
        ],
    }


def lead(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "conversion_action_id": "1111",
        "conversion_date_time": "2026-11-20 14:30:00-08:00",
        "gclid": "gclid-example-1",
    }
    row.update(overrides)
    return row


class WriteBase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.log_path = self.tmp / "audit.jsonl"
        self.cfg: dict[str, str] = {}
        self.fingerprint = "fingerprint-a"
        self.tokens = {"current": "tok-1"}
        env = {k: v for k, v in os.environ.items() if not k.startswith("GOOGLE_ADS_")}
        env.update(
            HOME=str(self.tmp / "home"),
            XDG_STATE_HOME=str(self.tmp / "state"),
            XDG_CACHE_HOME=str(self.tmp / "cache"),
            GOOGLE_ADS_CONFIGURATION_FILE_PATH=str(self.tmp / "none.yaml"),
            GOOGLE_APPLICATION_CREDENTIALS=str(self.tmp / "adc.json"),
        )

        def fake_mint(_cfg: Any, force: bool = False) -> str:
            if force:
                self.tokens["current"] = "tok-2"
            return self.tokens["current"]

        patches = [
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(gads, "acquire_rate_slot", lambda *_a, **_k: 0.0),
            mock.patch.object(gads, "mint_access_token", fake_mint),
            mock.patch.object(gads, "credential_fingerprint", lambda *_a, **_k: self.fingerprint),
            mock.patch.object(gads, "account_info", lambda *_a, **_k: {"currency_code": "EUR"}),
            mock.patch.object(gads.time, "sleep", lambda *_a, **_k: None),
            mock.patch.object(gads, "TOKEN_CACHE", self.tmp / "cache" / "token.json"),
            mock.patch.object(gads, "QUERY_CACHE_DIR", self.tmp / "cache" / "queries"),
            mock.patch.object(gads, "VERSION_CACHE", self.tmp / "cache" / "version.json"),
            mock.patch.object(gads, "RATE_STATE_FILE", self.tmp / "cache" / "rate.json"),
            mock.patch.object(gads, "ADC_PATH", self.tmp / "adc.json"),
            mock.patch.object(gads, "load_config", lambda *_a, **_k: self.cfg),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        gads.AUDIT_LOG_OVERRIDE = str(self.log_path)
        gads.API_VERSION_OVERRIDE = None
        self.addCleanup(setattr, gads, "AUDIT_LOG_OVERRIDE", None)
        self.addCleanup(setattr, gads, "API_VERSION_OVERRIDE", None)

    def log_records(self) -> list[dict[str, Any]]:
        if not self.log_path.exists():
            return []
        return [json.loads(line) for line in self.log_path.read_text(encoding="utf-8").splitlines() if line]

    def approval_files(self, suffix: str = ".json") -> list[Path]:
        directory = write_guard.approvals_dir()
        return sorted(directory.glob(f"*{suffix}")) if directory.exists() else []

    def write_file(self, name: str, payload: Any) -> Path:
        path = self.tmp / name
        path.write_text(payload if isinstance(payload, str) else json.dumps(payload), encoding="utf-8")
        return path

    def cli(self, argv: list[str], http: FakeHttp | None = None) -> tuple[int, str, str]:
        http = http or FakeHttp()
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(gads.urllib.request, "urlopen", http),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            rc = gads.main(["--audit-log", str(self.log_path), *argv])
        return rc, out.getvalue(), err.getvalue()

    def assert_no_checksum_in_refusals(self, checksum: str, *texts: str) -> None:
        for text in texts:
            self.assertNotIn(checksum, text)
        for record in self.log_records():
            if record["outcome"].startswith("refused_"):
                self.assertNotIn(checksum, json.dumps(record))


class MutateBase(WriteBase):
    def dry(self, ops: list[dict[str, Any]], http: FakeHttp | None = None, **kw: Any) -> dict[str, Any]:
        http = http or FakeHttp()
        with mock.patch.object(gads.urllib.request, "urlopen", http):
            return gads.run_mutate(self.cfg, "v26", CID, ops, **kw)

    def apply(
        self, ops: list[dict[str, Any]], confirm: str | None, http: FakeHttp | None = None, **kw: Any
    ) -> dict[str, Any]:
        http = http or FakeHttp()
        with mock.patch.object(gads.urllib.request, "urlopen", http):
            return gads.run_mutate(self.cfg, "v26", CID, ops, apply=True, confirm=confirm, **kw)

    def refused(
        self, ops: list[dict[str, Any]], confirm: str | None, http: FakeHttp | None = None, **kw: Any
    ) -> gads.ConfigError:
        http = http or FakeHttp()
        with self.assertRaises(gads.ConfigError) as ctx:
            self.apply(ops, confirm, http, **kw)
        self.assertEqual(http.live(), [])
        return ctx.exception

    def dry_cli(self, ops: list[dict[str, Any]], *extra: str, http: FakeHttp | None = None) -> tuple[str, Path]:
        path = self.write_file("ops.json", ops)
        rc, out, _err = self.cli(["mutate", CID, "--ops-file", str(path), *extra], http)
        self.assertEqual(rc, 0, out)
        return json.loads(out)["checksum"], path


class ContractTests(MutateBase):
    def test_apply_without_a_dry_run_is_refused_with_zero_requests(self) -> None:
        ops = paused_ops()
        checksum = gads.canonical_checksum(CID, ops, False)
        http = FakeHttp()
        exc = self.refused(ops, checksum, http)
        self.assertEqual(http.requests, [])
        self.assertEqual(str(exc), write_guard.M_NO_VALIDATION)
        self.assertEqual(self.log_records()[-1]["outcome"], "refused_no_validation")
        self.assert_no_checksum_in_refusals(checksum, str(exc))

    def test_dry_run_then_apply_sends_one_validate_and_one_live_request(self) -> None:
        ops = paused_ops()
        dry_http = FakeHttp()
        plan = self.dry(ops, dry_http)
        self.assertEqual(len(dry_http.requests), 1)
        self.assertTrue(dry_http.requests[0]["body"]["validateOnly"])
        self.assertEqual(len(self.approval_files()), 1)
        http = FakeHttp()
        out = self.apply(ops, plan["checksum"], http)
        self.assertEqual(len(http.validations()), 1)
        self.assertEqual(len(http.live()), 1)
        self.assertEqual(len(http.requests), 2)
        self.assertEqual(out["mode"], "APPLIED_LIVE")
        self.assertEqual(self.approval_files(), [])
        self.assertEqual(len(self.approval_files(".consumed")), 1)

    def test_apply_never_writes_an_approval(self) -> None:
        ops = paused_ops()
        checksum = self.dry(ops)["checksum"]
        self.apply(ops, checksum)
        self.assertEqual(self.approval_files(), [])

    def test_second_apply_is_a_replay_with_zero_requests(self) -> None:
        ops = paused_ops()
        checksum = self.dry(ops)["checksum"]
        self.apply(ops, checksum)
        http = FakeHttp()
        exc = self.refused(ops, checksum, http)
        self.assertEqual(http.requests, [])
        self.assertEqual(str(exc), write_guard.M_REPLAY)
        self.assertEqual(self.log_records()[-1]["outcome"], "refused_replay")
        self.assert_no_checksum_in_refusals(checksum, str(exc))

    def test_every_refusal_hides_the_checksum(self) -> None:
        ops = paused_ops()
        checksum = gads.canonical_checksum(CID, ops, False)
        enabled = copy.deepcopy(ops)
        enabled[1]["campaignOperation"]["create"]["status"] = "ENABLED"
        enabled_checksum = gads.canonical_checksum(CID, enabled, False)
        cases = [
            ("no confirm", ops, None, {}),
            ("mismatch", ops, "0" * 64, {}),
            ("no validation", ops, checksum, {}),
            ("activation", enabled, enabled_checksum, {}),
            ("invalid", [{"campaignOperation": {}}], checksum, {}),
        ]
        for label, case_ops, confirm, kw in cases:
            with self.subTest(label):
                http = FakeHttp()
                exc = self.refused(case_ops, confirm, http, **kw)
                for value in (checksum, enabled_checksum):
                    self.assertNotIn(value, str(exc))
        for value in (checksum, enabled_checksum):
            self.assert_no_checksum_in_refusals(value)

    def test_refusals_through_the_cli_print_no_checksum(self) -> None:
        ops = paused_ops()
        checksum = gads.canonical_checksum(CID, ops, False)
        path = self.write_file("ops.json", ops)
        for argv in (
            ["mutate", CID, "--ops-file", str(path), "--apply"],
            ["mutate", CID, "--ops-file", str(path), "--apply", "--confirm", "f" * 64],
            ["mutate", CID, "--ops-file", str(path), "--apply", "--confirm", checksum],
        ):
            http = FakeHttp()
            rc, out, err = self.cli(argv, http)
            self.assertEqual(rc, 2)
            self.assertEqual(http.requests, [])
            self.assertNotIn(checksum, out + err)
        self.assert_no_checksum_in_refusals(checksum)

    def test_context_mismatch_for_login_linked_version_and_credential(self) -> None:
        variants = {
            "login": lambda: self.cfg.update(login_customer_id="9999999999"),
            "linked": lambda: self.cfg.update(linked_customer_id="8888888888"),
            "credential": lambda: setattr(self, "fingerprint", "fingerprint-b"),
        }
        for label, change in variants.items():
            with self.subTest(label):
                self.cfg.clear()
                self.fingerprint = "fingerprint-a"
                ops = paused_ops()
                checksum = self.dry(ops)["checksum"]
                change()
                exc = self.refused(ops, checksum)
                self.assertEqual(str(exc), write_guard.M_CONTEXT)
                self.assertEqual(self.log_records()[-1]["outcome"], "refused_context_mismatch")
                self.assertEqual(len(self.approval_files()), 1)
                self.assertEqual(self.approval_files(".consumed"), [])
                self.approval_files()[0].unlink()

    def test_context_mismatch_for_api_version(self) -> None:
        ops = paused_ops()
        checksum = self.dry(ops)["checksum"]
        http = FakeHttp()
        with mock.patch.object(gads.urllib.request, "urlopen", http), self.assertRaises(gads.ConfigError) as ctx:
            gads.run_mutate(self.cfg, "v25", CID, ops, apply=True, confirm=checksum)
        self.assertEqual(str(ctx.exception), write_guard.M_CONTEXT)
        self.assertEqual(http.requests, [])

    def test_context_mismatch_for_customer_id_in_the_record(self) -> None:
        ops = paused_ops()
        checksum = gads.canonical_checksum(CID, ops, False)
        context = gads.write_context(self.cfg, "v26", "mutate", CID)
        context["customer_id"] = OTHER_CID
        write_guard.record_validation(checksum, "mutate", context, OTHER_CID)
        exc = self.refused(ops, checksum)
        self.assertEqual(str(exc), write_guard.M_CONTEXT)
        self.assertEqual(self.log_records()[-1]["outcome"], "refused_context_mismatch")

    def test_a_dry_run_older_than_24_hours_is_stale(self) -> None:
        ops = paused_ops()
        checksum = self.dry(ops)["checksum"]
        (record_path,) = self.approval_files()
        record = json.loads(record_path.read_text(encoding="utf-8"))
        record["created_at"] -= 90000
        write_guard.write_private_json(record_path, record)
        exc = self.refused(ops, checksum)
        self.assertEqual(str(exc), write_guard.M_STALE)
        self.assertEqual(self.log_records()[-1]["outcome"], "refused_stale_validation")

    def test_failed_dry_run_validation_records_nothing(self) -> None:
        http = FakeHttp(lambda _b, _n: http_error(400, '{"error": {"message": "bad field"}}'))
        with mock.patch.object(gads.urllib.request, "urlopen", http), self.assertRaises(gads.ApiError):
            gads.run_mutate(self.cfg, "v26", CID, paused_ops())
        self.assertEqual(self.approval_files(), [])
        record = self.log_records()[-1]
        self.assertEqual(record["outcome"], "error")
        self.assertIs(record["validate_only"], True)

    def test_partial_failure_error_in_the_validate_response_fails_validation(self) -> None:
        http = FakeHttp(lambda _b, _n: {"partialFailureError": partial_error(0, "nope")})
        with mock.patch.object(gads.urllib.request, "urlopen", http), self.assertRaises(gads.ApiError):
            gads.run_mutate(self.cfg, "v26", CID, update_ops(), partial_failure=True)
        self.assertEqual(self.approval_files(), [])
        self.assertEqual(self.log_records()[-1]["outcome"], "error")

    def test_unsaveable_approval_is_reported_and_apply_is_impossible(self) -> None:
        directory = write_guard.approvals_dir()
        directory.mkdir(parents=True)
        directory.chmod(0o755)
        self.addCleanup(directory.chmod, 0o700)
        with self.assertRaises(gads.ConfigError) as ctx:
            self.dry(paused_ops())
        self.assertTrue(str(ctx.exception).startswith("The dry run passed, but its approval could not be saved ("))
        self.assertIn("run the dry run again.", str(ctx.exception))
        record = self.log_records()[-1]
        self.assertEqual(record["outcome"], "error")
        self.assertIs(record["validate_only"], True)

    def test_dry_run_outputs_the_checksum_and_the_next_step_and_keeps_the_sidecar(self) -> None:
        ops = paused_ops()
        checksum, path = self.dry_cli(ops)
        self.assertEqual(checksum, gads.canonical_checksum(CID, ops, False))
        sidecar = json.loads(gads.checksum_sidecar_path(path).read_text(encoding="utf-8"))
        self.assertEqual(sorted(sidecar), ["checksum", "customer_id", "partial_failure", "validated_at"])
        self.assertEqual(sidecar["checksum"], checksum)
        _rc, out, _err = self.cli(["mutate", CID, "--ops-file", str(path)])
        self.assertEqual(
            json.loads(out)["next"],
            "Review the plan. To apply it once, on this machine, within 24 hours: "
            "add --apply --confirm <the checksum above>.",
        )
        self.assertEqual(self.log_records()[-1]["outcome"], "validated")

    def test_validated_record_is_not_sent_and_refusals_have_no_validate_flag(self) -> None:
        ops = paused_ops()
        self.dry(ops)
        self.assertIs(self.log_records()[-1]["validate_only"], True)
        self.assertIs(self.log_records()[-1]["sent"], False)
        self.refused(ops, None)
        self.assertIsNone(self.log_records()[-1]["validate_only"])
        self.assertIs(self.log_records()[-1]["sent"], False)


class OutcomeTests(MutateBase):
    def live_failure(self, failure: Any) -> FakeHttp:
        return FakeHttp(lambda body, _n: {} if body["validateOnly"] else failure)

    def test_unknown_outcomes_send_once_and_exit_7(self) -> None:
        failures = [
            ("503", http_error(503, request_id="rid-503")),
            ("timeout", TimeoutError("timed out")),
            ("truncated", FakeResponse(b'{"mutateOp')),
        ]
        for label, failure in failures:
            with self.subTest(label):
                checksum, path = self.dry_cli(paused_ops())
                http = self.live_failure(failure)
                rc, _out, err = self.cli(
                    ["mutate", CID, "--ops-file", str(path), "--apply", "--confirm", checksum], http
                )
                self.assertEqual(rc, 7)
                self.assertEqual(len(http.live()), 1)
                record = self.log_records()[-1]
                self.assertEqual(record["outcome"], "unknown")
                self.assertIs(record["sent"], True)
                self.assertIs(record["validate_only"], False)
                self.assertIn("Read the account back", err)

    def test_a_404_on_the_live_request_is_sent_once_with_no_version_probe(self) -> None:
        checksum, path = self.dry_cli(paused_ops())
        http = self.live_failure(http_error(404, request_id="rid-404"))
        rc, _out, _err = self.cli(["mutate", CID, "--ops-file", str(path), "--apply", "--confirm", checksum], http)
        self.assertEqual(rc, 2)
        self.assertEqual(len(http.live()), 1)
        self.assertFalse(any("listAccessibleCustomers" in r["url"] for r in http.requests))
        record = self.log_records()[-1]
        self.assertEqual(record["outcome"], "error")
        self.assertIs(record["sent"], True)

    def test_a_401_on_the_live_request_refreshes_the_token_and_sends_again(self) -> None:
        checksum, path = self.dry_cli(paused_ops())

        def handler(body: Any, _n: int) -> Any:
            if body["validateOnly"]:
                return {}
            return http_error(401) if len(http.live()) == 1 else accounted(body, _n)

        http = FakeHttp(handler)
        rc, _out, _err = self.cli(["mutate", CID, "--ops-file", str(path), "--apply", "--confirm", checksum], http)
        self.assertEqual(rc, 0)
        live = http.live()
        self.assertEqual(len(live), 2)
        self.assertEqual(live[0]["auth"], "Bearer tok-1")
        self.assertEqual(live[1]["auth"], "Bearer tok-2")

    def test_partial_failure_exits_6_with_correct_counts(self) -> None:
        ops = update_ops()
        checksum, path = self.dry_cli(ops, "--partial-failure")
        response = {
            "mutateOperationResponses": [{"campaignBudgetResult": {"resourceName": "x"}}, {}],
            "partialFailureError": partial_error(1, "bad name"),
        }
        http = self.live_failure(response)
        rc, out, _err = self.cli(
            ["mutate", CID, "--ops-file", str(path), "--partial-failure", "--apply", "--confirm", checksum], http
        )
        self.assertEqual(rc, 6)
        result = json.loads(out)["result"]
        self.assertEqual(
            result,
            {
                "submitted": 2,
                "succeeded": 1,
                "failed": 1,
                "failed_operations": [{"index": 1, "message": "bad name"}],
            },
        )
        self.assertNotIn("warning", json.loads(out))
        record = self.log_records()[-1]
        self.assertEqual(record["outcome"], "partial_failure")
        self.assertEqual(record["result_counts"], {"submitted": 2, "succeeded": 1, "failed": 1})

    def test_partial_failure_without_an_index_counts_empty_responses(self) -> None:
        ops = update_ops()
        checksum, path = self.dry_cli(ops, "--partial-failure")
        response = {
            "mutateOperationResponses": [{}, {"campaignBudgetResult": {"resourceName": "x"}}],
            "partialFailureError": {"message": "failed somewhere"},
        }
        rc, out, _err = self.cli(
            ["mutate", CID, "--ops-file", str(path), "--partial-failure", "--apply", "--confirm", checksum],
            self.live_failure(response),
        )
        self.assertEqual(rc, 6)
        result = json.loads(out)["result"]
        self.assertEqual(result["failed_operations"], [{"index": 0, "message": "failed somewhere"}])
        self.assertEqual((result["submitted"], result["succeeded"], result["failed"]), (2, 1, 1))

    def test_full_success_reports_the_same_result_with_zero_failures(self) -> None:
        checksum, path = self.dry_cli(paused_ops())
        entry = {"campaignBudgetResult": {"resourceName": "a"}}
        response = {"mutateOperationResponses": [entry, entry]}
        rc, out, _err = self.cli(
            ["mutate", CID, "--ops-file", str(path), "--apply", "--confirm", checksum], self.live_failure(response)
        )
        self.assertEqual(rc, 0)
        self.assertEqual(
            json.loads(out)["result"],
            {"submitted": 2, "succeeded": 2, "failed": 0, "failed_operations": []},
        )
        record = self.log_records()[-1]
        self.assertEqual(record["outcome"], "applied")
        self.assertEqual(record["result_counts"], {"submitted": 2, "succeeded": 2, "failed": 0})

    def test_unwritable_audit_log_on_apply_refuses_before_any_live_request(self) -> None:
        checksum, path = self.dry_cli(paused_ops())
        blocker = self.tmp / "blocker"
        blocker.write_text("a file, not a directory", encoding="utf-8")
        http = FakeHttp()
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(gads.urllib.request, "urlopen", http),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            rc = gads.main(
                [
                    "--audit-log",
                    str(blocker / "audit.jsonl"),
                    "mutate",
                    CID,
                    "--ops-file",
                    str(path),
                    "--apply",
                    "--confirm",
                    checksum,
                ]
            )
        self.assertEqual(rc, 2)
        self.assertEqual(http.live(), [])
        self.assertIn("Live write refused: the audit log could not be written", err.getvalue())
        self.assertNotIn(checksum, out.getvalue() + err.getvalue())

    def test_refused_audit_unavailable_is_recorded_when_the_log_recovers(self) -> None:
        ops = paused_ops()
        checksum = self.dry(ops)["checksum"]
        real = gads.append_audit
        calls: list[str] = []

        def flaky(record: dict[str, Any], *, required: bool = False) -> bool:
            calls.append(record["outcome"])
            if record["outcome"] == "send_started":
                raise gads.AuditUnavailable("disk full")
            return real(record, required=required)

        http = FakeHttp()
        with mock.patch.object(gads, "append_audit", flaky), self.assertRaises(gads.ConfigError) as ctx:
            self.apply(ops, checksum, http)
        self.assertEqual(str(ctx.exception), write_guard.M_AUDIT.format(error="disk full"))
        self.assertEqual(http.live(), [])
        self.assertEqual(self.log_records()[-1]["outcome"], "refused_audit_unavailable")
        self.assertNotIn(checksum, json.dumps(self.log_records()[-1]))

    def test_a_failing_outcome_write_never_hides_the_remote_result(self) -> None:
        checksum, path = self.dry_cli(paused_ops())
        real = gads.append_audit

        def flaky(record: dict[str, Any], *, required: bool = False) -> bool:
            if record["outcome"] == "applied":
                raise gads.AuditUnavailable("disk full")
            return real(record, required=required)

        http = FakeHttp()
        with mock.patch.object(gads, "append_audit", flaky):
            rc, out, err = self.cli(["mutate", CID, "--ops-file", str(path), "--apply", "--confirm", checksum], http)
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["local_log_error"], "disk full")
        self.assertIn(
            "[gads] The live request finished (applied), but the audit log could not be written: disk full", err
        )
        self.assertEqual(self.log_records()[-1]["outcome"], "send_started")

    def test_a_failing_outcome_write_after_an_error_still_raises_the_remote_error(self) -> None:
        checksum, path = self.dry_cli(paused_ops())
        real = gads.append_audit

        def flaky(record: dict[str, Any], *, required: bool = False) -> bool:
            if record["outcome"] == "unknown":
                raise gads.AuditUnavailable("disk full")
            return real(record, required=required)

        http = self.live_failure(http_error(503))
        with mock.patch.object(gads, "append_audit", flaky):
            rc, _out, err = self.cli(["mutate", CID, "--ops-file", str(path), "--apply", "--confirm", checksum], http)
        self.assertEqual(rc, 7)
        self.assertIn("(unknown), but the audit log could not be written: disk full", err)


class CheckOperationsTests(MutateBase):
    def problems(self, ops: Any, partial_failure: bool = False) -> list[str]:
        return gads.check_operations(ops, partial_failure=partial_failure)

    def test_valid_batches_have_no_problems(self) -> None:
        self.assertEqual(self.problems(paused_ops()), [])
        self.assertEqual(self.problems(update_ops(), True), [])

    def test_activation_and_mask_matrix(self) -> None:
        budget = f"customers/{CID}/campaignBudgets/3"
        cases = [
            ("enable with status mask", {"status": "ENABLED"}, "status", None, True),
            ("pause", {"status": "PAUSED"}, "status", None, False),
            ("enable without a mask", {"status": "ENABLED"}, None, "has no updateMask", False),
            ("wildcard", {"status": "ENABLED"}, "*", "uses a wildcard updateMask; list the fields instead", None),
            ("padded path", {"status": "ENABLED"}, " status", "invalid updateMask path", None),
            ("clear a name", {"status": "PAUSED"}, "status,name", None, False),
            (
                "status not covered",
                {"status": "ENABLED", "name": "n"},
                "name",
                "sets status but updateMask does not include it, so Google would ignore it.",
                False,
            ),
            (
                "mask status, no status in body",
                {"name": "n"},
                "status,name",
                "update clears status; set an explicit status instead.",
                False,
            ),
            ("snake case mask", {"campaignBudget": budget}, "campaign_budget", None, False),
            (
                "nested leaf covered by its parent",
                {"networkSettings": {"targetSearchNetwork": False}},
                "networkSettings",
                None,
                False,
            ),
            (
                "nested leaf not covered",
                {"networkSettings": {"targetSearchNetwork": False}},
                "name",
                "networkSettings.targetSearchNetwork",
                False,
            ),
        ]
        for label, body, mask, expected, activation in cases:
            with self.subTest(label):
                op = campaign_update(body, mask)
                found = self.problems([op])
                if expected is None:
                    self.assertEqual(found, [])
                else:
                    self.assertEqual(len(found), 1, found)
                    self.assertTrue(found[0].startswith("#0 "))
                    self.assertIn(expected, found[0])
                if activation is not None:
                    self.assertIs(gads.is_activation(op), activation)

    def test_cleared_fields_are_shown_in_the_plan(self) -> None:
        plan = gads.build_plan(CID, [campaign_update({"status": "PAUSED"}, "status,name")])
        self.assertEqual(
            plan["operations"], [f"#0 update campaign {CAMPAIGN} mask=status,name status=PAUSED name=(cleared)"]
        )

    def test_two_wrappers_in_one_object(self) -> None:
        op = {"campaignOperation": {"create": {"name": "a"}}, "adGroupOperation": {"create": {"name": "b"}}}
        (problem,) = self.problems([op])
        self.assertTrue(problem.startswith("#0 must have exactly one operation key; found 2"))

    def test_two_actions_in_one_wrapper(self) -> None:
        op = {"campaignOperation": {"create": {"name": "a"}, "remove": f"customers/{CID}/campaigns/1"}}
        (problem,) = self.problems([op])
        self.assertIn("exactly one of create, update or remove; found create, remove", problem)

    def test_update_mask_on_a_create(self) -> None:
        op = {"campaignOperation": {"create": {"name": "a", "status": "PAUSED"}, "updateMask": "name"}}
        (problem,) = self.problems([op])
        self.assertIn("only an update takes one", problem)

    def test_remove_must_be_a_non_empty_string_and_update_needs_a_resource_name(self) -> None:
        self.assertIn(
            "remove must be a non-empty resource name", self.problems([{"campaignOperation": {"remove": ""}}])[0]
        )
        self.assertIn(
            "remove must be a non-empty resource name", self.problems([{"campaignOperation": {"remove": {}}}])[0]
        )
        self.assertIn(
            "update must carry resourceName",
            self.problems([{"campaignOperation": {"update": {"name": "a"}, "updateMask": "name"}}])[0],
        )
        self.assertIn("create must be an object", self.problems([{"campaignOperation": {"create": []}}])[0])

    def test_bad_wrapper_keys_and_unexpected_keys(self) -> None:
        self.assertIn("not an operation key", self.problems([{"Campaign": {}}])[0])
        self.assertIn("unexpected keys: extra", self.problems([{"campaignOperation": {"create": {}, "extra": 1}}])[0])
        self.assertEqual(
            self.problems([{"campaignOperation": {"create": {"name": "a"}, "exemptPolicyViolationKeys": []}}]), []
        )

    def test_duplicate_key_in_the_file_is_a_refusal_naming_it(self) -> None:
        path = self.write_file("dup.json", '[{"campaignOperation": {"create": {"name": "a", "name": "b"}}}]')
        http = FakeHttp()
        rc, _out, err = self.cli(["mutate", CID, "--ops-file", str(path)], http)
        self.assertEqual(rc, 2)
        self.assertEqual(http.requests, [])
        self.assertIn("duplicate key 'name'", err)
        self.assertIn(
            "Refused: the operations file has problems that would make the plan unreliable. Nothing was sent.", err
        )
        self.assertEqual(self.log_records()[-1]["outcome"], "refused_invalid_operation")
        self.assertIsNone(self.log_records()[-1]["validate_only"])

    def test_top_level_geo_target_constant(self) -> None:
        op = {
            "campaignCriterionOperation": {
                "create": {"campaign": CAMPAIGN, "geoTargetConstant": "geoTargetConstants/2840"}
            }
        }
        (problem,) = self.problems([op])
        self.assertEqual(
            problem,
            '#0 campaign criterion has a top-level geoTargetConstant. Google\'s shape is "location": '
            '{"geoTargetConstant": "geoTargetConstants/<id>"}.',
        )

    def test_more_than_5000_operations(self) -> None:
        ops = [{}] * 5001
        self.assertEqual(
            self.problems(ops),
            [
                "this file has 5001 operations; this tool sends at most 5,000 in one request and does not split "
                "files. Split it into smaller files and review each one."
            ],
        )
        path = self.write_file("big.json", ops)
        http = FakeHttp()
        rc, _out, err = self.cli(["mutate", CID, "--ops-file", str(path)], http)
        self.assertEqual(rc, 2)
        self.assertEqual(http.requests, [])
        self.assertNotIn("splits at", err)

    def test_partial_failure_with_temporary_ids_is_refused_with_zero_requests(self) -> None:
        path = self.write_file("ops.json", paused_ops())
        http = FakeHttp()
        rc, _out, err = self.cli(["mutate", CID, "--ops-file", str(path), "--partial-failure"], http)
        self.assertEqual(rc, 2)
        self.assertEqual(http.requests, [])
        self.assertIn("--partial-failure cannot be used with temporary ids", err)
        self.assertEqual(self.log_records()[-1]["outcome"], "refused_invalid_operation")
        self.assertEqual(self.problems(paused_ops(), True), [gads.PARTIAL_TEMP_ID_MESSAGE])
        composite = [{"adGroupAdOperation": {"remove": f"customers/{CID}/adGroupAds/-3~-4"}}]
        self.assertEqual(self.problems(composite, True), [gads.PARTIAL_TEMP_ID_MESSAGE])
        self.assertEqual(
            self.problems([{"adGroupAdOperation": {"remove": f"customers/{CID}/adGroupAds/3~4"}}], True), []
        )

    def test_the_refusal_message_lists_every_problem_with_its_index(self) -> None:
        ops = paused_ops() + [{"campaignOperation": {}}]
        problems = self.problems(ops)
        with self.assertRaises(gads.ConfigError) as ctx:
            self.dry(ops)
        self.assertEqual(
            str(ctx.exception),
            "Refused: the operations file has problems that would make the plan unreliable. Nothing was sent.\n"
            + "\n".join("  " + p for p in problems),
        )
        self.assertTrue(problems[0].startswith("#2 "))

    def test_shipped_example_passes_and_builds_a_plan(self) -> None:
        ops = json.loads(ATOMIC_EXAMPLE.read_text(encoding="utf-8"))
        for op in ops:
            value = op.get("campaignCriterionOperation", {}).get("create")
            if isinstance(value, dict) and "geoTargetConstant" in value:
                value["location"] = {"geoTargetConstant": value.pop("geoTargetConstant")}
        copy_path = self.write_file("example.json", ops)
        parsed = write_guard.loads_strict(copy_path.read_text(encoding="utf-8"))
        self.assertEqual(gads.check_operations(parsed, partial_failure=False), [])
        plan = gads.build_plan(CID, parsed, currency="USD")
        self.assertEqual(plan["operation_count"], len(parsed))
        self.assertEqual(plan["warnings"], [])
        self.assertTrue(any("monthly_limit=1520 USD" in line for line in plan["operations"]))


class ActivationAndWarningTests(MutateBase):
    def test_campaign_update_that_enables_is_refused_without_allow_enabled(self) -> None:
        ops = [campaign_update({"status": "ENABLED"}, "status")]
        self.dry(ops)
        checksum = gads.canonical_checksum(CID, ops, False)
        exc = self.refused(ops, checksum)
        self.assertEqual(
            str(exc),
            f"Refused: this batch turns on a campaign ({CAMPAIGN}). A campaign that is on can spend at once. "
            "Create or keep it PAUSED, or pass --allow-enabled to accept that it serves at once. Nothing was sent.",
        )
        self.assertEqual(self.log_records()[-1]["outcome"], "refused_enabled_campaign")
        self.assertEqual(len(self.approval_files()), 1)
        out = self.apply(ops, checksum, allow_enabled=True)
        self.assertEqual(out["mode"], "APPLIED_LIVE")

    def test_the_refusal_names_the_campaign_by_name_for_a_create(self) -> None:
        ops = paused_ops()
        del ops[1]["campaignOperation"]["create"]["status"]
        exc = self.refused(ops, gads.canonical_checksum(CID, ops, False))
        self.assertIn("(C)", str(exc))

    def test_warnings_for_children_of_existing_parents(self) -> None:
        ops = [{"adGroupOperation": {"create": {"name": "G", "campaign": CAMPAIGN, "status": "ENABLED"}}}]
        (warning,) = gads.build_plan(CID, ops)["warnings"]
        self.assertEqual(
            warning,
            f"#0 creates ad group G ENABLED under existing campaign {CAMPAIGN}: "
            "it serves at once if that campaign is on.",
        )

    def test_children_of_a_paused_new_parent_chain_have_no_warning(self) -> None:
        ops = [
            {"campaignOperation": {"create": {"resourceName": f"customers/{CID}/campaigns/-1", "status": "PAUSED"}}},
            {
                "adGroupOperation": {
                    "create": {
                        "resourceName": f"customers/{CID}/adGroups/-2",
                        "campaign": f"customers/{CID}/campaigns/-1",
                        "status": "PAUSED",
                    }
                }
            },
            {"adGroupAdOperation": {"create": {"adGroup": f"customers/{CID}/adGroups/-2", "status": "ENABLED"}}},
            {
                "adGroupCriterionOperation": {
                    "create": {
                        "adGroup": f"customers/{CID}/adGroups/-2",
                        "keyword": {"text": "k", "matchType": "EXACT"},
                    }
                }
            },
        ]
        self.assertEqual(gads.build_plan(CID, ops)["warnings"], [])

    def test_another_operation_that_enables_the_new_campaign_brings_back_the_child_warnings(self) -> None:
        new_campaign = f"customers/{CID}/campaigns/-1"
        ops = [
            {"campaignOperation": {"create": {"resourceName": new_campaign, "name": "N", "status": "PAUSED"}}},
            {
                "adGroupOperation": {
                    "create": {
                        "resourceName": f"customers/{CID}/adGroups/-2",
                        "name": "G",
                        "campaign": new_campaign,
                        "status": "ENABLED",
                    }
                }
            },
            {
                "campaignOperation": {
                    "update": {"resourceName": new_campaign, "status": "ENABLED"},
                    "updateMask": "status",
                }
            },
        ]
        warnings = gads.build_plan(CID, ops)["warnings"]
        self.assertEqual(len(warnings), 2)
        self.assertTrue(any(w.startswith("#1 creates ad group G ENABLED under existing campaign") for w in warnings))
        self.assertIn(f"#2 turns on campaign {new_campaign}: apply is refused without --allow-enabled.", warnings)

    def test_enabling_an_existing_ad_group_by_update_warns(self) -> None:
        op = {"adGroupOperation": {"update": {"resourceName": AD_GROUP, "status": "ENABLED"}, "updateMask": "status"}}
        (warning,) = gads.build_plan(CID, [op])["warnings"]
        self.assertEqual(warning, f"#0 turns on ad group {AD_GROUP}: it serves at once if its campaign is on.")
        paused = {
            "adGroupOperation": {"update": {"resourceName": AD_GROUP, "status": "PAUSED"}, "updateMask": "status"}
        }
        self.assertEqual(gads.build_plan(CID, [paused])["warnings"], [])

    def test_negative_ad_group_criteria_do_not_warn_and_positive_ones_do(self) -> None:
        negative = {
            "adGroupCriterionOperation": {
                "create": {"adGroup": AD_GROUP, "negative": True, "keyword": {"text": "x", "matchType": "BROAD"}}
            }
        }
        positive = {
            "adGroupCriterionOperation": {
                "create": {"adGroup": AD_GROUP, "keyword": {"text": "x", "matchType": "BROAD"}}
            }
        }
        self.assertEqual(gads.build_plan(CID, [negative])["warnings"], [])
        (warning,) = gads.build_plan(CID, [positive])["warnings"]
        self.assertIn("with no status (defaults to ENABLED) under existing ad group", warning)

    def test_language_and_remove_warnings(self) -> None:
        language = {
            "campaignCriterionOperation": {
                "create": {"campaign": CAMPAIGN, "language": {"languageConstant": "languageConstants/1000"}}
            }
        }
        remove = {"campaignOperation": {"remove": CAMPAIGN}}
        warnings = gads.build_plan(CID, [language, remove])["warnings"]
        self.assertEqual(
            warnings[0],
            "#0 language criterion: Google ends manual language targeting for Search campaigns in January 2027 "
            "(https://developers.google.com/google-ads/api/docs/deprecations); the API can reject this operation.",
        )
        self.assertEqual(warnings[1], f"#1 remove operations cannot be undone: {CAMPAIGN}.")


class PlanLineTests(unittest.TestCase):
    def line(self, op: dict[str, Any], currency: str | None = "EUR") -> str:
        return gads.build_plan(CID, [op], currency=currency)["operations"][0]

    def test_micros_are_exact_and_never_rounded(self) -> None:
        cases = {"1000000": "1", 1234567: "1.234567", "4000": "0.004", 0: "0", "123456789012": "123456.789012"}
        for micros, shown in cases.items():
            with self.subTest(micros):
                op = {
                    "adGroupOperation": {"create": {"campaign": CAMPAIGN, "cpcBidMicros": micros, "status": "PAUSED"}}
                }
                self.assertIn(f"cpc_bid={shown} EUR", self.line(op))
        fractional = {"adGroupOperation": {"create": {"campaign": CAMPAIGN, "cpcBidMicros": 1.5}}}
        self.assertIn("cpc_bid=1.5 (not a whole number of micros)", self.line(fractional))

    def test_budget_amount_and_monthly_limit_in_a_zero_decimal_currency(self) -> None:
        op = {"campaignBudgetOperation": {"create": {"name": "B", "amountMicros": "50000000"}}}
        plan = gads.build_plan(CID, [op], currency="JPY")
        line = plan["operations"][0]
        self.assertIn("amount=50 JPY/day", line)
        self.assertIn("monthly_limit=1520 JPY", line)
        self.assertEqual(plan["currency"], "JPY")
        self.assertEqual(
            plan["notes"],
            [
                "monthly_limit is 30.4 times the average daily budget, Google's monthly charging limit for most "
                "campaigns: https://support.google.com/google-ads/answer/6385083"
            ],
        )

    def test_unknown_currency_is_labelled(self) -> None:
        op = {"campaignBudgetOperation": {"create": {"name": "B", "amountMicros": 2500000}}}
        line = self.line(op, None)
        self.assertIn("amount=2.5 (account currency)/day", line)
        self.assertIn("monthly_limit=76 (account currency)", line)
        self.assertEqual(
            gads.build_plan(CID, [{"campaignOperation": {"create": {"name": "x", "status": "PAUSED"}}}])["notes"], []
        )

    def test_update_remove_and_create_targets(self) -> None:
        update = campaign_update(
            {"status": "PAUSED", "campaignBudget": f"customers/{CID}/campaignBudgets/3"}, "status,campaign_budget"
        )
        self.assertEqual(
            self.line(update),
            f"#0 update campaign {CAMPAIGN} mask=status,campaignBudget status=PAUSED "
            f"campaignBudget=customers/{CID}/campaignBudgets/3",
        )
        self.assertEqual(self.line({"campaignOperation": {"remove": CAMPAIGN}}), f"#0 remove campaign {CAMPAIGN}")
        created = self.line({"campaignOperation": {"create": {"name": "My camp", "status": "PAUSED"}}})
        self.assertEqual(created, '#0 create campaign (new) name="My camp" status=PAUSED')

    def test_update_of_micros_is_shown_with_currency(self) -> None:
        op = {
            "campaignBudgetOperation": {
                "update": {"resourceName": f"customers/{CID}/campaignBudgets/3", "amountMicros": "10000000"},
                "updateMask": "amount_micros",
            }
        }
        self.assertIn("amountMicros=10 EUR", self.line(op))

    def test_criteria_keywords_locations_and_languages(self) -> None:
        negative = {
            "customerNegativeCriterionOperation": {"create": {"keyword": {"text": "free", "matchType": "BROAD"}}}
        }
        self.assertIn('negative=true keyword="free" match=BROAD', self.line(negative))
        positive = {
            "adGroupCriterionOperation": {
                "create": {"adGroup": AD_GROUP, "status": "ENABLED", "keyword": {"text": "shoes", "matchType": "EXACT"}}
            }
        }
        self.assertIn(
            f'adGroup={AD_GROUP} status=ENABLED negative=false keyword="shoes" match=EXACT', self.line(positive)
        )
        location = {
            "campaignCriterionOperation": {
                "create": {"campaign": CAMPAIGN, "location": {"geoTargetConstant": "geoTargetConstants/2840"}}
            }
        }
        self.assertIn("location=geoTargetConstants/2840", self.line(location))
        language = {
            "campaignCriterionOperation": {
                "create": {"campaign": CAMPAIGN, "language": {"languageConstant": "languageConstants/1000"}}
            }
        }
        self.assertIn("language=languageConstants/1000", self.line(language))

    def test_campaign_settings(self) -> None:
        op = {
            "campaignOperation": {
                "create": {
                    "name": "C",
                    "status": "PAUSED",
                    "campaignBudget": f"customers/{CID}/campaignBudgets/3",
                    "networkSettings": {"targetGoogleSearch": True, "targetSearchNetwork": False},
                    "geoTargetTypeSetting": {"positiveGeoTargetType": "PRESENCE", "negativeGeoTargetType": "PRESENCE"},
                    "targetSpend": {"cpcBidCeilingMicros": "24000000"},
                }
            }
        }
        line = self.line(op)
        self.assertIn("campaignBudget=customers/1234567890/campaignBudgets/3", line)
        self.assertIn("bidding=targetSpend", line)
        self.assertIn("cpc_bid_ceiling=24 EUR", line)
        self.assertIn("networks=search:true,search_partners:false,content:?", line)
        self.assertIn("geo_target_type=positive:PRESENCE,negative:PRESENCE", line)
        roas = {
            "campaignOperation": {
                "create": {
                    "name": "R",
                    "status": "PAUSED",
                    "maximizeConversionValue": {"targetRoas": 3.5},
                    "biddingStrategy": f"customers/{CID}/biddingStrategies/2",
                }
            }
        }
        line = self.line(roas)
        self.assertIn("bidding=maximizeConversionValue", line)
        self.assertIn("target_roas=3.5", line)
        self.assertIn(f"biddingStrategy=customers/{CID}/biddingStrategies/2", line)
        cpa = {
            "campaignOperation": {
                "create": {"name": "A", "status": "PAUSED", "targetCpa": {"targetCpaMicros": "5000000"}}
            }
        }
        self.assertIn("target_cpa=5 EUR", self.line(cpa))

    def test_ads_assets_and_conversion_actions(self) -> None:
        rsa = {
            "adGroupAdOperation": {
                "create": {
                    "adGroup": AD_GROUP,
                    "status": "PAUSED",
                    "ad": {
                        "finalUrls": ["https://example.com/a", "https://example.com/b"],
                        "finalUrlSuffix": "a=1",
                        "trackingUrlTemplate": "{lpurl}?x=1",
                        "responsiveSearchAd": {
                            "headlines": [{"text": "H1"}, {"text": "H2"}],
                            "descriptions": [{"text": "D1"}],
                        },
                    },
                }
            }
        }
        line = self.line(rsa)
        self.assertIn("final_urls=https://example.com/a,https://example.com/b", line)
        self.assertIn('final_url_suffix="a=1"', line)
        self.assertIn('tracking_url_template="{lpurl}?x=1"', line)
        self.assertIn('headlines=["H1", "H2"] descriptions=["D1"]', line)
        self.assertIn(
            'text="Free shipping"', self.line({"assetOperation": {"create": {"textAsset": {"text": "Free shipping"}}}})
        )
        self.assertIn(
            'link_text="Visit"', self.line({"assetOperation": {"create": {"sitelinkAsset": {"linkText": "Visit"}}}})
        )
        action = {
            "conversionActionOperation": {
                "create": {"name": "Lead", "primaryForGoal": False, "biddable": True, "countingType": "ONE_PER_CLICK"}
            }
        }
        self.assertIn("primary_for_goal=false biddable=true counting_type=ONE_PER_CLICK", self.line(action))

    def test_activation_create_warning_names_the_resource(self) -> None:
        op = {"campaignOperation": {"create": {"resourceName": f"customers/{CID}/campaigns/-2", "name": "E"}}}
        (warning,) = gads.build_plan(CID, [op])["warnings"]
        self.assertEqual(
            warning,
            f'#0 creates campaign customers/{CID}/campaigns/-2 "E" with no status (defaults to ENABLED): '
            "apply is refused without --allow-enabled.",
        )


class PlanRiskWarningTests(unittest.TestCase):
    BUDGET = f"customers/{CID}/campaignBudgets/77"

    def warnings(self, *ops: dict[str, Any]) -> list[str]:
        return gads.build_plan(CID, list(ops))["warnings"]

    def test_display_network_on_search_create(self) -> None:
        op = {
            "campaignOperation": {
                "create": {
                    "name": "Brand",
                    "status": "PAUSED",
                    "networkSettings": {"targetContentNetwork": True, "targetSearchNetwork": True},
                }
            }
        }
        self.assertEqual(
            self.warnings(op),
            [
                '#0 campaign "Brand" shows ads on the Display Network (networkSettings.targetContentNetwork is true).',
                '#0 campaign "Brand" shows ads on Google search partners '
                "(networkSettings.targetSearchNetwork is true).",
            ],
        )

    def test_display_campaign_create_is_not_flagged(self) -> None:
        op = {
            "campaignOperation": {
                "create": {
                    "status": "PAUSED",
                    "advertisingChannelType": "DISPLAY",
                    "networkSettings": {"targetContentNetwork": True},
                }
            }
        }
        self.assertEqual(self.warnings(op), [])

    def test_network_update_needs_the_mask(self) -> None:
        body = {"resourceName": CAMPAIGN, "networkSettings": {"targetContentNetwork": True}}
        expected = [
            f"#0 campaign {CAMPAIGN} shows ads on the Display Network (networkSettings.targetContentNetwork is true)."
        ]
        for mask in ("network_settings.target_content_network", "network_settings"):
            with self.subTest(mask):
                self.assertEqual(self.warnings({"campaignOperation": {"update": body, "updateMask": mask}}), expected)
        self.assertEqual(self.warnings({"campaignOperation": {"update": body, "updateMask": "name"}}), [])

    def test_criterion_remove_adds_a_warning_after_the_generic_one(self) -> None:
        target = f"customers/{CID}/campaignCriteria/55~9"
        self.assertEqual(
            self.warnings({"campaignCriterionOperation": {"remove": target}}),
            [
                f"#0 remove operations cannot be undone: {target}.",
                f"#0 removes criterion {target}; if it is a negative keyword or an excluded location, "
                "the traffic it blocked can return.",
            ],
        )
        self.assertEqual(len(self.warnings({"campaignOperation": {"remove": CAMPAIGN}})), 1)

    def test_conversion_goal_changes(self) -> None:
        goal = f"customers/{CID}/customConversionGoals/5"
        create = {"customConversionGoalOperation": {"create": {"resourceName": goal}}}
        remove = {"campaignConversionGoalOperation": {"remove": f"customers/{CID}/campaignConversionGoals/1~2"}}
        action = f"customers/{CID}/conversionActions/8"
        primary = {
            "conversionActionOperation": {
                "update": {"resourceName": action, "primaryForGoal": False},
                "updateMask": "primary_for_goal",
            }
        }
        other = {"conversionActionOperation": {"update": {"resourceName": action, "name": "X"}, "updateMask": "name"}}
        tail = "bidding optimises toward the changed goals from this change on."
        self.assertEqual(self.warnings(create), [f"#0 changes conversion goals ({goal}): {tail}"])
        self.assertIn(
            f"#1 changes conversion goals (customers/{CID}/campaignConversionGoals/1~2): {tail}",
            self.warnings(create, remove),
        )
        self.assertEqual(self.warnings(primary), [f"#0 changes conversion goals ({action}): {tail}"])
        self.assertEqual(self.warnings(other), [])

    def test_shared_budget_update(self) -> None:
        update = {
            "campaignBudgetOperation": {
                "update": {"resourceName": self.BUDGET, "amountMicros": "5000000"},
                "updateMask": "amount_micros",
            }
        }
        shared_update = copy.deepcopy(update)
        shared_update["campaignBudgetOperation"]["update"]["explicitlyShared"] = True
        create = {"campaignBudgetOperation": {"create": {"resourceName": self.BUDGET, "explicitlyShared": True}}}
        expected = [f"#0 changes shared budget {self.BUDGET}: every campaign that uses it is affected."]
        self.assertEqual(self.warnings(update), [])
        self.assertEqual(self.warnings(shared_update), expected)
        self.assertEqual(
            self.warnings(create, update),
            [f"#1 changes shared budget {self.BUDGET}: every campaign that uses it is affected."],
        )

    def test_checksum_is_unchanged(self) -> None:
        op = {
            "campaignOperation": {
                "create": {"name": "B", "status": "PAUSED", "networkSettings": {"targetContentNetwork": True}}
            }
        }
        self.assertEqual(gads.build_plan(CID, [op])["checksum"], gads.canonical_checksum(CID, [op], False))


class PrepareUploadTests(unittest.TestCase):
    def prepare(self, rows: Any, **kw: Any) -> dict[str, Any]:
        return gads.prepare_offline_conversions(CID, rows, **kw)

    def test_money_matrix(self) -> None:
        ok_none = self.prepare([lead()])["conversions"][0]
        self.assertNotIn("conversionValue", ok_none)
        self.assertNotIn("currencyCode", ok_none)
        zero = self.prepare([lead(value=0, currency="EUR")])["conversions"][0]
        self.assertEqual((zero["conversionValue"], zero["currencyCode"]), (0.0, "EUR"))
        self.assertIsInstance(zero["conversionValue"], float)
        errors = [
            ("value only", lead(value=10), "currency"),
            ("currency only", lead(currency="EUR"), "value"),
            ("nan", lead(value=float("nan"), currency="EUR"), "value"),
            ("infinity", lead(value=float("inf"), currency="EUR"), "value"),
            ("infinity text", lead(value="Infinity", currency="EUR"), "value"),
            ("true", lead(value=True, currency="EUR"), "value"),
            ("negative", lead(value=-1, currency="EUR"), "value"),
            ("text", lead(value="abc", currency="EUR"), "value"),
        ]
        for label, row, field in errors:
            with self.subTest(label):
                result = self.prepare([row])
                self.assertEqual(result["conversions"], [])
                self.assertEqual([e["field"] for e in result["errors"]], [field])
                self.assertEqual(result["errors"][0]["row"], 1)

    def test_no_default_value_or_currency_is_invented(self) -> None:
        source = (SCRIPTS_DIR / "gads.py").read_text(encoding="utf-8")
        self.assertIsNone(re.search(r'150\.0|"USD"|_usd|"2840"|"1000"', source))

    def test_timestamp_needs_an_offset(self) -> None:
        for value in ("2026-11-20 14:30:00", "2026-11-20T14:30:00-08:00", "2026-13-40 14:30:00-08:00", None, 5):
            with self.subTest(value):
                result = self.prepare([lead(conversion_date_time=value)])
                self.assertEqual(result["errors"][0]["field"], "conversion_date_time")
                self.assertEqual(
                    result["errors"][0]["message"],
                    "conversion_date_time must look like 2026-11-20 14:30:00-08:00 (with the UTC offset).",
                )

    def test_action_id_must_be_numeric(self) -> None:
        result = self.prepare([lead(conversion_action_id="customers/1/conversionActions/2")])
        self.assertEqual(result["errors"][0]["field"], "conversion_action_id")

    def test_all_three_click_ids_are_sent(self) -> None:
        conv = self.prepare([lead(gclid=" g1 ", gbraid="b1", wbraid="w1")])["conversions"][0]
        self.assertEqual((conv["gclid"], conv["gbraid"], conv["wbraid"]), ("g1", "b1", "w1"))
        blank = self.prepare([lead(gclid="  ", gbraid="b1")])["conversions"][0]
        self.assertNotIn("gclid", blank)

    def test_a_row_with_no_click_id_and_no_identifier_is_an_error(self) -> None:
        result = self.prepare([lead(gclid=""), lead(gclid="", email="a@example.com")])
        self.assertEqual([e["row"] for e in result["errors"]], [1])
        self.assertEqual(len(result["conversions"]), 1)
        self.assertEqual(result["row_ids"], [2])

    def test_phone_needs_a_country_code_or_a_plus(self) -> None:
        no_code = self.prepare([lead(phone="020 7946 0958")])
        self.assertNotIn("userIdentifiers", no_code["conversions"][0])
        phone_warning = next(w for w in no_code["warnings"] if w["field"] == "phone")
        self.assertEqual(
            phone_warning["message"],
            "phone was skipped: no country code is set and it has no leading +. Write it with + and the country "
            "code (for example +44 20 7946 0958), or set --country-code or GOOGLE_ADS_PHONE_COUNTRY_CODE.",
        )
        with_code = self.prepare([lead(phone="020 7946 0958")], country_code="44")
        self.assertEqual(
            with_code["conversions"][0]["userIdentifiers"],
            [{"hashedPhoneNumber": gads.sha256_norm("+442079460958")}],
        )
        wrong = self.prepare([lead(phone="12")], country_code="44")
        self.assertIn("it does not fit the rules for country code 44", wrong["warnings"][0]["message"])
        plus = self.prepare([lead(phone="+44 20 7946 0958")])
        self.assertEqual(len(plus["conversions"][0]["userIdentifiers"]), 1)

    def test_country_code_changes_the_checksum(self) -> None:
        rows = [lead(phone="020 7946 0958")]
        sums = set()
        for code in (None, "44", "1"):
            prepared = self.prepare(rows, country_code=code)
            sums.add(gads.offline_upload_checksum(CID, prepared, country_code=code, default_consent=None))
        self.assertEqual(len(sums), 3)
        prepared = self.prepare(rows, country_code="44")
        self.assertNotEqual(
            gads.offline_upload_checksum(CID, prepared, country_code="44", default_consent=None),
            gads.offline_upload_checksum(CID, prepared, country_code="44", default_consent="GRANTED"),
        )

    def test_consent_signals_are_independent(self) -> None:
        rows = [
            lead(consent_ad_user_data="GRANTED", consent_ad_personalization="DENIED"),
            lead(consent_ad_user_data="consent_denied", consent_ad_personalization="GRANTED", gclid="dropped-click"),
            lead(consent_ad_user_data="granted"),
        ]
        result = self.prepare(rows)
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["row_ids"], [1, 3])
        self.assertEqual(result["conversions"][0]["consent"], {"adUserData": "GRANTED", "adPersonalization": "DENIED"})
        self.assertEqual(result["conversions"][1]["consent"], {"adUserData": "GRANTED"})
        self.assertEqual(result["dropped"], [{"row": 2, "reason": "ad_user_data consent is DENIED; not sent"}])
        self.assertNotIn("dropped-click", json.dumps(result["conversions"]))
        self.assertEqual(
            result["consent"],
            {"ad_user_data": {"granted": 2, "denied": 1, "unspecified": 0}, "dropped": 1},
        )
        self.assertEqual(result["warnings"], [])

    def test_only_personalisation_consent_still_warns_about_ad_user_data(self) -> None:
        result = self.prepare([lead(consent_ad_personalization="GRANTED"), lead(consent_ad_user_data="UNSPECIFIED")])
        (warning,) = result["warnings"]
        self.assertEqual(warning["rows"], [1, 2])
        self.assertIsNone(warning["row"])
        self.assertEqual(warning["field"], "consent")
        self.assertTrue(warning["message"].startswith("2 row(s) have no ad_user_data consent. Google may not use them"))
        self.assertEqual(result["conversions"][0]["consent"], {"adPersonalization": "GRANTED"})
        self.assertNotIn("consent", result["conversions"][1])

    def test_default_consent_fills_only_missing_signals(self) -> None:
        result = self.prepare([lead(consent_ad_personalization="DENIED"), lead()], default_consent="GRANTED")
        self.assertEqual(result["conversions"][0]["consent"], {"adUserData": "GRANTED", "adPersonalization": "DENIED"})
        self.assertEqual(result["conversions"][1]["consent"], {"adUserData": "GRANTED", "adPersonalization": "GRANTED"})
        denied = self.prepare([lead()], default_consent="DENIED")
        self.assertEqual(denied["conversions"], [])
        self.assertEqual(len(denied["dropped"]), 1)

    def test_bad_consent_value_is_an_error(self) -> None:
        result = self.prepare([lead(consent_ad_user_data="maybe")])
        self.assertEqual(result["errors"][0]["field"], "consent_ad_user_data")

    def test_input_shape_errors(self) -> None:
        self.assertEqual(
            self.prepare({"a": 1})["errors"][0]["message"], "the leads file must be a JSON array of objects."
        )
        result = self.prepare([lead(), "text", 5])
        self.assertEqual([e["row"] for e in result["errors"]], [2, 3])

    def test_more_than_2000_conversions_are_refused(self) -> None:
        result = self.prepare([lead(gclid=f"g{i}") for i in range(2001)])
        self.assertEqual(
            result["errors"][-1]["message"],
            "Google accepts at most 2,000 click conversions per request "
            "(https://developers.google.com/google-ads/api/docs/best-practices/quotas) and this command does not "
            "split files. Split the file and review each part.",
        )
        self.assertEqual(self.prepare([lead(gclid=f"g{i}") for i in range(2000)])["errors"], [])

    def test_order_id_is_kept(self) -> None:
        self.assertEqual(self.prepare([lead(order_id="A-1")])["conversions"][0]["orderId"], "A-1")


class UploadCommandTests(WriteBase):
    def leads_file(self, rows: list[dict[str, Any]]) -> Path:
        return self.write_file("leads.json", rows)

    def argv(self, path: Path, *extra: str) -> list[str]:
        return ["offline-upload", CID, "--leads-file", str(path), *extra]

    def test_dry_run_apply_and_replay(self) -> None:
        path = self.leads_file([lead(consent_ad_user_data="GRANTED")])
        http = FakeHttp()
        rc, out, _err = self.cli(self.argv(path), http)
        self.assertEqual(rc, 0, out)
        dry = json.loads(out)
        self.assertEqual(dry["mode"], "VALIDATE_ONLY_DRY_RUN")
        self.assertEqual(
            list(dry),
            [
                "mode",
                "checksum",
                "submitted",
                "succeeded",
                "failed",
                "failed_rows",
                "dropped",
                "warnings",
                "consent",
                "request_id",
                "next",
            ],
        )
        (request,) = http.requests
        self.assertTrue(request["url"].endswith(UPLOAD_PATH))
        self.assertEqual(request["body"]["partialFailure"], True)
        self.assertEqual(request["body"]["validateOnly"], True)
        self.assertEqual(len(self.approval_files()), 1)

        live_http = FakeHttp(lambda body, _n: {} if body["validateOnly"] else {"results": [{"conversionAction": "x"}]})
        rc, out, _err = self.cli(self.argv(path, "--apply", "--confirm", dry["checksum"]), live_http)
        self.assertEqual(rc, 0, out)
        applied = json.loads(out)
        self.assertEqual((applied["submitted"], applied["succeeded"], applied["failed"]), (1, 1, 0))
        self.assertEqual(len(live_http.live()), 1)
        record = self.log_records()[-1]
        self.assertEqual((record["outcome"], record["sent"]), ("applied", True))
        self.assertEqual(record["result_counts"], {"submitted": 1, "succeeded": 1, "failed": 0})

        replay = FakeHttp()
        rc, out, err = self.cli(self.argv(path, "--apply", "--confirm", dry["checksum"]), replay)
        self.assertEqual(rc, 2)
        self.assertEqual(replay.requests, [])
        self.assertEqual(self.log_records()[-1]["outcome"], "refused_replay")
        self.assertNotIn(dry["checksum"], out + err)
        self.assert_no_checksum_in_refusals(dry["checksum"])

    def test_apply_without_a_dry_run_is_refused(self) -> None:
        path = self.leads_file([lead()])
        prepared = gads.prepare_offline_conversions(CID, [lead()])
        checksum = gads.offline_upload_checksum(CID, prepared, country_code=None, default_consent=None)
        http = FakeHttp()
        rc, out, err = self.cli(self.argv(path, "--apply", "--confirm", checksum), http)
        self.assertEqual(rc, 2)
        self.assertEqual(http.requests, [])
        self.assertEqual(self.log_records()[-1]["outcome"], "refused_no_validation")
        self.assertNotIn(checksum, out + err)

    def test_changing_the_country_code_invalidates_the_confirmation(self) -> None:
        path = self.leads_file([lead(phone="020 7946 0958")])
        rc, out, _err = self.cli(self.argv(path, "--country-code", "44"))
        checksum = json.loads(out)["checksum"]
        rc, _out, _err = self.cli(self.argv(path, "--country-code", "1", "--apply", "--confirm", checksum), FakeHttp())
        self.assertEqual(rc, 2)
        self.assertEqual(self.log_records()[-1]["outcome"], "refused_checksum_mismatch")

    def test_live_partial_failure_exits_6_and_maps_rows(self) -> None:
        rows = [lead(gclid="a"), lead(gclid="b", consent_ad_user_data="DENIED"), lead(gclid="c"), lead(gclid="d")]
        path = self.leads_file(rows)
        rc, out, _err = self.cli(self.argv(path, "--default-consent", "GRANTED"))
        dry = json.loads(out)
        self.assertEqual(dry["dropped"], [{"row": 2, "reason": "ad_user_data consent is DENIED; not sent"}])
        response = {
            "results": [{"conversionAction": "x"}, {}, {"conversionAction": "x"}],
            "partialFailureError": partial_error(1, "bad click", field="conversions"),
        }
        http = FakeHttp(lambda body, _n: {} if body["validateOnly"] else response)
        rc, out, _err = self.cli(
            self.argv(path, "--default-consent", "GRANTED", "--apply", "--confirm", dry["checksum"]), http
        )
        self.assertEqual(rc, 6)
        applied = json.loads(out)
        self.assertEqual((applied["submitted"], applied["succeeded"], applied["failed"]), (3, 2, 1))
        self.assertEqual(applied["failed_rows"], [{"row": 3, "message": "bad click"}])
        sent_ids = [c["gclid"] for c in http.live()[0]["body"]["conversions"]]
        self.assertEqual(sent_ids, ["a", "c", "d"])
        record = self.log_records()[-1]
        self.assertEqual(record["outcome"], "partial_failure")
        self.assertEqual(record["result_counts"], {"submitted": 3, "succeeded": 2, "failed": 1})

    def test_dry_run_with_a_failed_row_is_a_validation_failure(self) -> None:
        path = self.leads_file([lead(), lead(gclid="z")])
        http = FakeHttp(lambda _b, _n: {"partialFailureError": partial_error(1, "expired click", field="conversions")})
        rc, _out, err = self.cli(self.argv(path), http)
        self.assertEqual(rc, 2)
        self.assertIn("row 2: expired click", err)
        self.assertEqual(self.approval_files(), [])
        record = self.log_records()[-1]
        self.assertEqual((record["outcome"], record["validate_only"]), ("error", True))

    def test_unknown_outcome_on_the_live_upload_exits_7(self) -> None:
        path = self.leads_file([lead()])
        rc, out, _err = self.cli(self.argv(path))
        checksum = json.loads(out)["checksum"]
        http = FakeHttp(lambda body, _n: {} if body["validateOnly"] else http_error(503))
        rc, _out, _err = self.cli(self.argv(path, "--apply", "--confirm", checksum), http)
        self.assertEqual(rc, 7)
        self.assertEqual(len(http.live()), 1)
        record = self.log_records()[-1]
        self.assertEqual((record["outcome"], record["sent"]), ("unknown", True))

    def test_data_errors_refuse_without_a_request_or_lead_data(self) -> None:
        path = self.leads_file([lead(gclid="secret-click-value", value="abc", currency="EUR"), "oops"])
        http = FakeHttp()
        rc, out, err = self.cli(self.argv(path), http)
        self.assertEqual(rc, 2)
        self.assertEqual(http.requests, [])
        printed = json.loads(out)
        self.assertIs(printed["ok"], False)
        self.assertEqual(sorted(printed), ["dropped", "errors", "ok", "warnings"])
        self.assertEqual([e["row"] for e in printed["errors"]], [1, 2])
        self.assertNotIn("secret-click-value", out + err + self.log_path.read_text(encoding="utf-8"))
        self.assertEqual(self.log_records()[-1]["outcome"], "refused_invalid_operation")

    def test_duplicate_keys_and_bad_json_are_reported_without_a_traceback(self) -> None:
        for label, text in (("duplicate", '[{"gclid": "a", "gclid": "b"}]'), ("invalid", "[{")):
            with self.subTest(label):
                path = self.write_file("bad.json", text)
                rc, out, _err = self.cli(self.argv(path), FakeHttp())
                self.assertEqual(rc, 2)
                self.assertIs(json.loads(out)["ok"], False)
        path = self.write_file("bad.json", '[{"gclid": "a", "gclid": "b"}]')
        _rc, out, _err = self.cli(self.argv(path), FakeHttp())
        self.assertIn("duplicate key 'gclid'", json.loads(out)["errors"][0]["message"])

    def test_the_legacy_function_and_its_defaults_are_gone(self) -> None:
        self.assertFalse(hasattr(gads, "upload_offline_conversions"))
        parser = gads.build_parser()
        args = parser.parse_args(["offline-upload", CID, "--leads-file", "x.json", "--default-consent", "granted"])
        self.assertEqual(args.default_consent, "GRANTED")
        self.assertIsNone(args.country_code)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            parser.parse_args(["offline-upload", CID, "--leads-file", "x.json", "--default-consent", "UNSPECIFIED"])


class ParserTests(unittest.TestCase):
    def test_mutate_description_no_longer_says_the_tool_splits(self) -> None:
        parser = gads.build_parser()
        action = next(a for a in parser._actions if getattr(a, "choices", None) and "mutate" in a.choices)
        description = action.choices["mutate"].description
        self.assertNotIn("splits at", description)
        self.assertIn("does not split files", description)

    def test_approval_refusals_exit_2(self) -> None:
        def boom(_args: Any) -> int:
            raise write_guard.ApprovalRefused("refused_replay", "nope")

        with (
            mock.patch.object(gads, "build_parser") as build,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            build.return_value.parse_args.return_value = mock.Mock(api_version=None, audit_log=None, func=boom)
            self.assertEqual(gads.main([]), 2)

    def test_canonical_checksum_is_unchanged(self) -> None:
        ops = [{"campaignOperation": {"create": {"name": "X", "status": "PAUSED"}}}]
        expected = (
            '{"customer_id":"1234567890","operations":[{"campaignOperation":{"create":{"name":"X","status":"PAUSED"}}}],'
            '"partial_failure":false}'
        )
        import hashlib

        self.assertEqual(
            gads.canonical_checksum("123-456-7890", ops, False), hashlib.sha256(expected.encode()).hexdigest()
        )


STATUS_RESOURCES = {
    "campaign": "campaignOperation",
    "ad_group": "adGroupOperation",
    "ad_group_ad": "adGroupAdOperation",
    "ad_group_criterion": "adGroupCriterionOperation",
    "campaign_criterion": "campaignCriterionOperation",
}
BAD_STATUSES = [None, 2, 0, True, "enabled", "Enabled", "BOGUS", "UNSPECIFIED", "UNKNOWN", ""]
NULL_STATUS_OPS = [
    {
        "campaignOperation": {
            "create": {"name": "n", "status": None, "campaignBudget": "customers/1234567890/campaignBudgets/9"}
        }
    }
]


def status_op(key: str, action: str, status: Any) -> dict[str, Any]:
    if action == "create":
        return {key: {"create": {"name": "x", "status": status}}}
    return {key: {"update": {"resourceName": f"customers/{CID}/x/1", "status": status}, "updateMask": "status"}}


class StrictStatusTests(MutateBase):
    def test_bad_status_values_are_refused_for_every_resource_and_action(self) -> None:
        for resource, key in STATUS_RESOURCES.items():
            for action in ("create", "update"):
                for bad in BAD_STATUSES:
                    with self.subTest(resource=resource, action=action, status=bad):
                        problems = gads.check_operations([status_op(key, action, bad)], partial_failure=False)
                        label = gads._resource_label(key)
                        expected = (
                            f"#0 {label} status must be one of ENABLED, PAUSED or REMOVED (exact text); "
                            f"found {json.dumps(bad)}."
                        )
                        self.assertIn(expected, problems)

    def test_exact_status_names_are_accepted(self) -> None:
        for resource, key in STATUS_RESOURCES.items():
            for action in ("create", "update"):
                for good in ("ENABLED", "PAUSED", "REMOVED"):
                    with self.subTest(resource=resource, action=action, status=good):
                        problems = gads.check_operations([status_op(key, action, good)], partial_failure=False)
                        self.assertEqual([p for p in problems if "status must be" in p], [])

    def test_a_campaign_create_is_an_activation_unless_exactly_paused_or_removed(self) -> None:
        key = "campaignOperation"
        for bad in BAD_STATUSES + ["ENABLED"]:
            with self.subTest(status=bad):
                op = status_op(key, "create", bad)
                self.assertTrue(gads.is_activation(op))
                self.assertTrue(gads.is_enabled_campaign_create(op))
        absent = {key: {"create": {"name": "x"}}}
        self.assertTrue(gads.is_activation(absent))
        self.assertTrue(gads.is_enabled_campaign_create(absent))
        for quiet in ("PAUSED", "REMOVED"):
            op = status_op(key, "create", quiet)
            self.assertFalse(gads.is_activation(op))
            self.assertFalse(gads.is_enabled_campaign_create(op))

    def test_a_campaign_update_is_an_activation_unless_exactly_paused_or_removed(self) -> None:
        key = "campaignOperation"
        for bad in BAD_STATUSES + ["ENABLED"]:
            with self.subTest(status=bad):
                self.assertTrue(gads.is_activation(status_op(key, "update", bad)))
        for quiet in ("PAUSED", "REMOVED"):
            self.assertFalse(gads.is_activation(status_op(key, "update", quiet)))
        unmasked = campaign_update({"status": None, "name": "n"}, "name")
        self.assertFalse(gads.is_activation(unmasked))

    def test_interpreted_booleans_must_be_real_booleans(self) -> None:
        cases = [
            ("campaignCriterionOperation", "negative"),
            ("adGroupCriterionOperation", "negative"),
            ("customerNegativeCriterionOperation", "negative"),
            ("campaignBudgetOperation", "explicitlyShared"),
        ]
        for key, field in cases:
            for bad in ("false", "true", None, 0, 1, []):
                with self.subTest(key=key, field=field, value=bad):
                    op = {key: {"create": {"name": "x", field: bad}}}
                    problems = gads.check_operations([op], partial_failure=False)
                    label = gads._resource_label(key)
                    self.assertIn(f"#0 {label} {field} must be true or false; found {json.dumps(bad)}.", problems)
            for good in (True, False):
                op = {key: {"create": {"name": "x", field: good}}}
                self.assertEqual(gads.check_operations([op], partial_failure=False), [])

    def test_network_flags_must_be_real_booleans(self) -> None:
        for field in ("targetGoogleSearch", "targetSearchNetwork", "targetContentNetwork"):
            for bad in ("false", None, 0, 1):
                with self.subTest(field=field, value=bad):
                    op = {"campaignOperation": {"create": {"name": "x", "networkSettings": {field: bad}}}}
                    problems = gads.check_operations([op], partial_failure=False)
                    self.assertIn(
                        f"#0 campaign networkSettings.{field} must be true or false; found {json.dumps(bad)}.",
                        problems,
                    )
            op = {"campaignOperation": {"create": {"name": "x", "networkSettings": {field: False}}}}
            self.assertEqual(gads.check_operations([op], partial_failure=False), [])

    def test_channel_type_must_be_an_upper_case_name(self) -> None:
        for bad in ("search", 3, None, True, "UNSPECIFIED", "UNKNOWN", "SEARCH ADS", ""):
            with self.subTest(value=bad):
                op = {"campaignOperation": {"create": {"name": "x", "advertisingChannelType": bad}}}
                problems = gads.check_operations([op], partial_failure=False)
                self.assertIn(
                    f"#0 campaign advertisingChannelType must be a channel type name such as SEARCH; "
                    f"found {json.dumps(bad)}.",
                    problems,
                )
        for good in ("SEARCH", "PERFORMANCE_MAX"):
            op = {"campaignOperation": {"create": {"name": "x", "advertisingChannelType": good}}}
            self.assertEqual(gads.check_operations([op], partial_failure=False), [])

    def test_children_serve_at_once_unless_the_status_is_exactly_paused_or_removed(self) -> None:
        for status, warns in (
            ("enabled", True),
            (None, True),
            ("ENABLED", True),
            ("PAUSED", False),
            ("REMOVED", False),
        ):
            with self.subTest(status=status):
                op = {
                    "adGroupOperation": {
                        "create": {"name": "g", "campaign": CAMPAIGN, "status": status},
                    }
                }
                plan = gads.build_plan(CID, [op])
                self.assertEqual(any("serves at once" in w for w in plan["warnings"]), warns)

    def test_a_removed_parent_holds_its_children_back(self) -> None:
        ops = [
            {
                "campaignOperation": {
                    "create": {"resourceName": f"customers/{CID}/campaigns/-2", "name": "c", "status": "REMOVED"}
                }
            },
            {"adGroupOperation": {"create": {"name": "g", "campaign": f"customers/{CID}/campaigns/-2"}}},
        ]
        plan = gads.build_plan(CID, ops)
        self.assertFalse(any("serves at once" in w for w in plan["warnings"]))

    def test_a_string_negative_does_not_silence_the_serves_warning(self) -> None:
        op = {
            "adGroupCriterionOperation": {
                "create": {"adGroup": AD_GROUP, "negative": "false", "keyword": {"text": "k", "matchType": "EXACT"}}
            }
        }
        plan = gads.build_plan(CID, [op])
        self.assertTrue(any("serves at once" in w for w in plan["warnings"]))

    def test_a_null_status_file_is_refused_in_a_dry_run(self) -> None:
        with self.assertRaises(gads.ConfigError):
            self.dry(copy.deepcopy(NULL_STATUS_OPS))
        self.assertEqual(self.log_records()[-1]["outcome"], "refused_invalid_operation")
        self.assertEqual(self.approval_files(), [])

    def test_a_null_status_is_refused_by_the_cli_in_the_dry_run_and_the_live_run(self) -> None:
        ops = copy.deepcopy(NULL_STATUS_OPS)
        path = self.write_file("ops.json", ops)
        for label, extra in (
            ("dry", []),
            ("live", ["--apply", "--confirm", gads.canonical_checksum(CID, ops, False)]),
        ):
            with self.subTest(label):
                http = FakeHttp()
                rc, _out, err = self.cli(["mutate", CID, "--ops-file", str(path), *extra], http)
                self.assertEqual(rc, 2)
                self.assertEqual(http.requests, [])
                self.assertIn("status must be one of ENABLED, PAUSED or REMOVED", err)
                self.assertEqual(self.log_records()[-1]["outcome"], "refused_invalid_operation")
                self.assertEqual(self.approval_files(), [])


class UnexpectedResponseTests(MutateBase):
    SHAPES = [
        ("strings and null", {"mutateOperationResponses": ["oops", None]}),
        ("list", []),
        ("string", "oops"),
        ("null", None),
        ("number", 5),
        ("non-list responses", {"mutateOperationResponses": "oops"}),
        ("dict responses", {"mutateOperationResponses": {"a": 1}}),
    ]

    def live(self, response: Any, failure: Any = None) -> tuple[int, FakeHttp, str]:
        checksum, path = self.dry_cli(paused_ops())
        http = FakeHttp(lambda body, _n: {} if body["validateOnly"] else (failure or response))
        rc, _out, err = self.cli(["mutate", CID, "--ops-file", str(path), "--apply", "--confirm", checksum], http)
        return rc, http, err

    def test_an_unexpected_response_shape_is_an_unknown_outcome_with_exit_7(self) -> None:
        for label, response in self.SHAPES:
            with self.subTest(label):
                before = len(self.log_records())
                rc, http, err = self.live(response)
                self.assertEqual(rc, 7)
                self.assertEqual(len(http.live()), 1)
                self.assertIn("error:", err)
                self.assertIn("Read the account back", err)
                records = self.log_records()[before:]
                self.assertEqual([r["outcome"] for r in records][-2:], ["send_started", "unknown"])
                self.assertIs(records[-1]["sent"], True)

    def test_a_keyboard_interrupt_after_the_send_started_is_recorded_and_exits_7(self) -> None:
        rc, http, err = self.live(None, failure=KeyboardInterrupt())
        self.assertEqual(rc, 7)
        self.assertEqual(len(http.live()), 1)
        self.assertEqual([r["outcome"] for r in self.log_records()][-2:], ["send_started", "unknown"])
        self.assertIn("error:", err)

    def test_interpret_failures_are_an_unknown_outcome(self) -> None:
        checksum, path = self.dry_cli(paused_ops())
        http = FakeHttp(lambda body, _n: {} if body["validateOnly"] else {"mutateOperationResponses": []})
        with mock.patch.object(gads, "_mutate_result", side_effect=RuntimeError("boom")):
            rc, _out, err = self.cli(["mutate", CID, "--ops-file", str(path), "--apply", "--confirm", checksum], http)
        self.assertEqual(rc, 7)
        self.assertEqual(self.log_records()[-1]["outcome"], "unknown")
        self.assertIn("error:", err)

    def test_a_good_response_is_still_applied(self) -> None:
        entry = {"campaignBudgetResult": {"resourceName": "b"}}
        response = {"mutateOperationResponses": [entry, entry]}
        rc, _http, _err = self.live(response)
        self.assertEqual(rc, 0)
        self.assertEqual(self.log_records()[-1]["outcome"], "applied")

    def test_the_live_flag_is_released_after_every_send(self) -> None:
        self.live({"mutateOperationResponses": []})
        self.assertIs(gads._LIVE_SEND_ACTIVE.get(), False)
        self.live(None, failure=http_error(400))
        self.assertIs(gads._LIVE_SEND_ACTIVE.get(), False)


class UploadUnexpectedResponseTests(WriteBase):
    def test_an_unexpected_upload_response_is_unknown_and_exits_7(self) -> None:
        path = self.write_file("leads.json", [lead(consent_ad_user_data="GRANTED")])
        shapes = [[], "oops", None, 5, {"results": "oops"}, {"results": ["oops"]}, {"results": 5}]
        for response in shapes:
            with self.subTest(response=response):
                rc, out, _err = self.cli(["offline-upload", CID, "--leads-file", str(path)], FakeHttp())
                checksum = json.loads(out)["checksum"]
                http = FakeHttp(lambda body, _n, r=response: {} if body["validateOnly"] else r)
                argv = ["offline-upload", CID, "--leads-file", str(path), "--apply", "--confirm", checksum]
                rc, _out, err = self.cli(argv, http)
                self.assertEqual(rc, 7)
                self.assertIn("error:", err)
                self.assertEqual([r["outcome"] for r in self.log_records()][-2:], ["send_started", "unknown"])

    def test_a_good_upload_response_is_applied(self) -> None:
        path = self.write_file("leads.json", [lead(consent_ad_user_data="GRANTED")])
        _rc, out, _err = self.cli(["offline-upload", CID, "--leads-file", str(path)], FakeHttp())
        checksum = json.loads(out)["checksum"]
        http = FakeHttp(lambda body, _n: {} if body["validateOnly"] else {"results": [{"conversionAction": "x"}]})
        rc, _out, _err = self.cli(
            ["offline-upload", CID, "--leads-file", str(path), "--apply", "--confirm", checksum], http
        )
        self.assertEqual(rc, 0)
        self.assertEqual(self.log_records()[-1]["outcome"], "applied")


class IdentifierTypeTests(unittest.TestCase):
    def prepare(self, **overrides: Any) -> dict[str, Any]:
        return gads.prepare_offline_conversions(CID, [lead(**overrides)])

    def test_non_text_identifiers_are_row_errors(self) -> None:
        for field in ("gclid", "gbraid", "wbraid", "order_id"):
            for bad, type_name in (
                (1.2e21, "float"),
                (True, "bool"),
                (False, "bool"),
                (["a"], "list"),
                ({"a": 1}, "dict"),
            ):
                with self.subTest(field=field, type=type_name):
                    prepared = self.prepare(**{field: bad})
                    self.assertEqual(prepared["conversions"], [])
                    messages = [e["message"] for e in prepared["errors"]]
                    self.assertIn(f"row 1: {field} must be text; found {type_name}.", messages)
                    self.assertEqual([e["row"] for e in prepared["errors"]], [1])

    def test_text_and_integer_identifiers_are_converted(self) -> None:
        prepared = self.prepare(gclid=12345, order_id=77)
        self.assertEqual(prepared["errors"], [])
        (conv,) = prepared["conversions"]
        self.assertEqual((conv["gclid"], conv["orderId"]), ("12345", "77"))

    def test_absent_identifiers_stay_absent(self) -> None:
        for blank in (None, "", "   "):
            prepared = self.prepare(gbraid=blank, wbraid=blank, order_id=blank)
            self.assertEqual(prepared["errors"], [])
            (conv,) = prepared["conversions"]
            self.assertNotIn("gbraid", conv)
            self.assertNotIn("wbraid", conv)
            self.assertNotIn("orderId", conv)

    def test_error_numbering_follows_the_rows(self) -> None:
        prepared = gads.prepare_offline_conversions(CID, [lead(), lead(gclid=1.5)])
        self.assertEqual([e["row"] for e in prepared["errors"]], [2])
        self.assertIn("row 2: gclid must be text; found float.", prepared["errors"][0]["message"])


class OfflineUploadDroppedTests(WriteBase):
    def test_nothing_sendable_is_refused_before_any_request_or_approval(self) -> None:
        path = self.write_file("leads.json", [lead(consent_ad_user_data="DENIED")])
        http = FakeHttp()
        rc, _out, err = self.cli(["offline-upload", CID, "--leads-file", str(path)], http)
        self.assertEqual(rc, 2)
        self.assertEqual(http.requests, [])
        self.assertIn("error: no sendable rows: every row was dropped (see the row errors above).", err)
        self.assertEqual(self.approval_files(), [])
        self.assertEqual(self.log_records()[-1]["outcome"], "refused_invalid_operation")

    def test_the_live_run_is_refused_too(self) -> None:
        path = self.write_file("leads.json", [lead(consent_ad_user_data="DENIED")])
        http = FakeHttp()
        rc, _out, err = self.cli(
            ["offline-upload", CID, "--leads-file", str(path), "--apply", "--confirm", "0" * 64], http
        )
        self.assertEqual(rc, 2)
        self.assertEqual(http.requests, [])
        self.assertIn("no sendable rows", err)

    def test_the_time_pattern_matches_ascii_digits_only(self) -> None:
        self.assertIsNone(gads.CONVERSION_TIME_RE.fullmatch("٢٠٢٦-11-20 14:30:00-08:00"))
        self.assertIsNotNone(gads.CONVERSION_TIME_RE.fullmatch("2026-11-20 14:30:00-08:00"))
        prepared = gads.prepare_offline_conversions(CID, [lead(conversion_date_time="٢٠٢٦-11-20 14:30:00-08:00")])
        self.assertEqual(prepared["conversions"], [])
        self.assertEqual(prepared["errors"][0]["field"], "conversion_date_time")

    def test_digits_are_ascii_only(self) -> None:
        self.assertEqual(gads.digits("١٢٣-456"), "456")


class SidecarTests(MutateBase):
    def test_the_checksum_sidecar_is_private_and_unchanged_in_content(self) -> None:
        checksum, path = self.dry_cli(paused_ops())
        sidecar = gads.checksum_sidecar_path(path)
        self.assertEqual(oct(sidecar.stat().st_mode & 0o777), oct(0o600))
        data = json.loads(sidecar.read_text(encoding="utf-8"))
        self.assertEqual(sorted(data), ["checksum", "customer_id", "partial_failure", "validated_at"])
        self.assertEqual(data["checksum"], checksum)
        self.assertEqual(data["customer_id"], CID)
        self.assertIs(data["partial_failure"], False)


class PlanNestedMicrosTests(unittest.TestCase):
    def test_nested_micros_are_formatted_as_amounts(self) -> None:
        op = {
            "campaignOperation": {
                "update": {"resourceName": CAMPAIGN, "targetSpend": {"cpcBidCeilingMicros": "1500000"}},
                "updateMask": "targetSpend",
            }
        }
        line = gads.build_plan(CID, [op], currency="EUR")["operations"][0]
        self.assertIn(gads.format_micros("1500000", "EUR"), line)
        self.assertNotIn("1500000", line)

    def test_other_nested_values_keep_their_rendering(self) -> None:
        self.assertEqual(gads._plan_value("a", {"b": [1, "x"], "c": None}, "EUR"), '{"b":[1,"x"],"c":null}')
        rendered = gads._plan_value("a", {"x": [{"targetCpaMicros": 2000000}], "y": "t"}, "EUR")
        self.assertIn(gads.format_micros(2000000, "EUR"), rendered)
        self.assertIn('"y":"t"', rendered)


class UnaccountedResponseTests(MutateBase):
    def live(self, response: Any) -> tuple[int, str]:
        checksum, path = self.dry_cli(paused_ops())
        http = FakeHttp(lambda body, _n: {} if body["validateOnly"] else response)
        rc, _out, err = self.cli(["mutate", CID, "--ops-file", str(path), "--apply", "--confirm", checksum], http)
        return rc, err

    def test_a_response_that_does_not_account_for_every_operation_is_unknown(self) -> None:
        entry = {"campaignBudgetResult": {"resourceName": "b"}}
        shapes = [
            ("empty object", {}),
            ("empty list", {"mutateOperationResponses": []}),
            ("one empty entry", {"mutateOperationResponses": [{}]}),
            ("two empty entries", {"mutateOperationResponses": [{}, {}]}),
            ("one empty of two", {"mutateOperationResponses": [entry, {}]}),
            ("three entries", {"mutateOperationResponses": [entry, entry, entry]}),
            ("null entries", {"mutateOperationResponses": None}),
        ]
        for label, response in shapes:
            with self.subTest(label):
                rc, err = self.live(response)
                self.assertEqual(rc, 7)
                self.assertIn("Read the account back", err)
                self.assertEqual([r["outcome"] for r in self.log_records()][-2:], ["send_started", "unknown"])

    def test_two_proper_entries_are_applied(self) -> None:
        entry = {"campaignBudgetResult": {"resourceName": "b"}}
        rc, _err = self.live({"mutateOperationResponses": [entry, entry]})
        self.assertEqual(rc, 0)
        self.assertEqual(self.log_records()[-1]["outcome"], "applied")


class UnaccountedUploadResponseTests(WriteBase):
    def live(self, response: Any, rows: int = 2) -> tuple[int, str]:
        path = self.write_file("leads.json", [lead(consent_ad_user_data="GRANTED") for _ in range(rows)])
        _rc, out, _err = self.cli(["offline-upload", CID, "--leads-file", str(path)], FakeHttp())
        checksum = json.loads(out)["checksum"]
        http = FakeHttp(lambda body, _n: {} if body["validateOnly"] else response)
        argv = ["offline-upload", CID, "--leads-file", str(path), "--apply", "--confirm", checksum]
        rc, _out, err = self.cli(argv, http)
        return rc, err

    def test_an_upload_response_that_does_not_account_for_every_row_is_unknown(self) -> None:
        item = {"conversionAction": "x"}
        shapes = [
            ("empty object", {}),
            ("empty list", {"results": []}),
            ("fewer results", {"results": [item]}),
            ("an empty item", {"results": [item, {}]}),
            ("too many", {"results": [item, item, item]}),
        ]
        for label, response in shapes:
            with self.subTest(label):
                rc, err = self.live(response)
                self.assertEqual(rc, 7)
                self.assertIn("error:", err)
                self.assertEqual([r["outcome"] for r in self.log_records()][-2:], ["send_started", "unknown"])

    def test_full_results_are_applied(self) -> None:
        item = {"conversionAction": "x"}
        rc, _err = self.live({"results": [item, item]})
        self.assertEqual(rc, 0)
        self.assertEqual(self.log_records()[-1]["outcome"], "applied")


class UserDataTypeTests(unittest.TestCase):
    def prepare(self, **overrides: Any) -> dict[str, Any]:
        return gads.prepare_offline_conversions(CID, [lead(**overrides)], country_code="44")

    def test_non_text_email_is_never_hashed(self) -> None:
        for bad, type_name in (
            (["a@example.com"], "list"),
            ({"a": "a@example.com"}, "dict"),
            (True, "bool"),
            (1.5, "float"),
            (12345, "int"),
        ):
            with self.subTest(type=type_name):
                prepared = self.prepare(email=bad)
                (conv,) = prepared["conversions"]
                self.assertNotIn("userIdentifiers", conv)
                self.assertIn(
                    {"row": 1, "field": "email", "message": f"row 1: email must be text; found {type_name}."},
                    prepared["warnings"],
                )

    def test_non_text_phone_is_never_hashed(self) -> None:
        for bad, type_name in (
            (["+442079460958"], "list"),
            ({"a": 1}, "dict"),
            (True, "bool"),
            (1.5, "float"),
        ):
            with self.subTest(type=type_name):
                prepared = self.prepare(phone=bad)
                (conv,) = prepared["conversions"]
                self.assertNotIn("userIdentifiers", conv)
                self.assertIn(
                    {"row": 1, "field": "phone", "message": f"row 1: phone must be text; found {type_name}."},
                    prepared["warnings"],
                )

    def test_an_integer_phone_is_accepted(self) -> None:
        as_int = self.prepare(phone=2079460958)["conversions"][0]["userIdentifiers"]
        as_text = self.prepare(phone="2079460958")["conversions"][0]["userIdentifiers"]
        self.assertEqual(as_int, as_text)

    def test_a_row_with_nothing_usable_is_dropped(self) -> None:
        prepared = self.prepare(gclid=None, email=["a@example.com"])
        self.assertEqual(prepared["conversions"], [])
        messages = [e["message"] for e in prepared["errors"]]
        self.assertIn("row has no click id (gclid, gbraid, wbraid) and no usable email or phone.", messages)

    def test_a_usable_value_survives_an_unusable_one(self) -> None:
        prepared = self.prepare(gclid=None, email=["a@example.com"], phone="+442079460958")
        (conv,) = prepared["conversions"]
        self.assertEqual([next(iter(i)) for i in conv["userIdentifiers"]], ["hashedPhoneNumber"])

    def test_absent_values_raise_no_warning(self) -> None:
        for blank in (None, "", "   "):
            prepared = self.prepare(email=blank, phone=blank)
            self.assertEqual(prepared["errors"], [])
            self.assertEqual([w for w in prepared["warnings"] if w["field"] in ("email", "phone")], [])


if __name__ == "__main__":
    unittest.main()
