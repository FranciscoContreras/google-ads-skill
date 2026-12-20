from __future__ import annotations

import contextlib
import copy
import dataclasses
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from datetime import UTC, datetime
from email.message import Message
from pathlib import Path
from typing import Any
from unittest import mock

if sys.version_info < (3, 11):  # noqa: UP036
    sys.exit("google-ads-skill needs Python 3.11+.")

TESTS_DIR = Path(__file__).resolve().parent
SCRIPTS_DIR = TESTS_DIR.parent / "skills" / "google-ads" / "scripts"
GOLDEN = TESTS_DIR / "fixtures" / "conversions_golden.json"
sys.path.insert(0, str(SCRIPTS_DIR))

import conversions  # noqa: E402
import gads  # noqa: E402

TOKEN = "<TMP>"
FROZEN = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
CONFIG_TEXT = (
    "client_id: placeholder-client-id\nclient_secret: placeholder-client-secret\nrefresh_token: placeholder-refresh\n"
)


class FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz: Any = None) -> datetime:
        return FROZEN if tz is not None else FROZEN.replace(tzinfo=None)


def http_error(status: int, payload: Any = None) -> urllib.error.HTTPError:
    body = json.dumps(payload if payload is not None else {"error": {"message": "placeholder"}}).encode()
    return urllib.error.HTTPError("https://example.com", status, "placeholder", Message(), io.BytesIO(body))


class FakeResponse:
    def __init__(self, raw: bytes) -> None:
        self.raw = raw

    def read(self) -> bytes:
        return self.raw

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


class FakeHttp:
    def __init__(self, script: list[Any] | None = None) -> None:
        self.script = list(script or [])
        self.requests: list[dict[str, Any]] = []

    def __call__(self, req: Any, timeout: float | None = None) -> FakeResponse:
        body = json.loads(req.data) if req.data else None
        self.requests.append({"url": req.full_url, "method": req.get_method(), "body": body})
        item = self.script.pop(0) if self.script else {}
        if isinstance(item, BaseException):
            raise item
        return FakeResponse(json.dumps(item).encode())

    @property
    def live(self) -> list[dict[str, Any]]:
        return [r for r in self.requests if r["body"] and r["body"]["validateOnly"] is False]


def good_row(**overrides: str) -> dict[str, str]:
    row = {
        "event_time": "2026-11-20T10:00:00Z",
        "transaction_id": "t-1",
        "gclid": "gclid-example-1",
        "consent_ad_user_data": "GRANTED",
        "consent_ad_personalization": "GRANTED",
    }
    row.update(overrides)
    return row


def write_rows(path: Path, rows: list[dict[str, str]]) -> None:
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")


def two_rows() -> list[dict[str, str]]:
    return [
        good_row(transaction_id="t-1", gclid="gclid-example-1"),
        good_row(transaction_id="t-2", gclid="gclid-example-2"),
    ]


class Harness(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        env = mock.patch.dict(
            os.environ,
            {
                "HOME": str(self.root / "home"),
                "XDG_STATE_HOME": str(self.root / "state"),
                "XDG_CACHE_HOME": str(self.root / "cache"),
            },
        )
        env.start()
        self.addCleanup(env.stop)
        for key in [k for k in os.environ if k.startswith("GOOGLE_ADS_")]:
            del os.environ[key]
        self.http = FakeHttp()
        self.sleeps: list[float] = []
        patches = [
            mock.patch.object(gads, "mint_access_token", side_effect=lambda cfg, force=False: "token-1"),
            mock.patch("urllib.request.urlopen", self.http),
            mock.patch.object(conversions.time, "sleep", side_effect=self.sleeps.append),
            mock.patch.object(conversions, "datetime", FrozenDatetime),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.config = self.root / "google-ads.yaml"
        self.config.write_text(CONFIG_TEXT, encoding="utf-8")
        self.config.chmod(0o600)
        self.ledger = self.root / "ledger.jsonl"
        self.input = self.root / "rows.jsonl"
        write_rows(self.input, two_rows())

    def base(self) -> list[str]:
        return [
            "--operating-account", "1234567890", "--login-account", "0000000000", "--conversion-action-id", "555",
            "--config", str(self.config), "--ledger", str(self.ledger),
        ]  # fmt: skip

    def argv(self, *extra: str) -> list[str]:
        return ["upload", "--input", str(self.input), *self.base(), *extra]

    def run_main(self, argv: list[str]) -> tuple[int, str]:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            code = conversions.main(argv)
        return code, buf.getvalue()

    def normalise(self, text: str) -> str:
        return text.replace(str(self.root), TOKEN)


def checksum_of(stdout: str) -> str | None:
    try:
        return json.loads(stdout).get("checksum")
    except ValueError:
        return None


def run_case(name: str) -> dict[str, Any]:
    case = Harness()
    case.setUp()
    try:
        return _CASES[name](case)
    finally:
        case.tearDown()
        case.doCleanups()


def record(case: Harness, argv: list[str], code: int, stdout: str, checksum: str | None) -> dict[str, Any]:
    return {
        "argv": [case.normalise(a) for a in argv],
        "exit_code": code,
        "stdout": case.normalise(stdout),
        "checksum": checksum,
    }


def dry_then_send(case: Harness, confirm: str | None, send_script: list[Any]) -> dict[str, Any]:
    dry_code, dry_out = case.run_main(case.argv())
    checksum = checksum_of(dry_out)
    argv = case.argv("--send", "--confirm", confirm if confirm is not None else checksum)
    case.http.script = send_script
    code, out = case.run_main(argv)
    return record(case, argv, code, out, checksum)


def case_dry_run(case: Harness) -> dict[str, Any]:
    argv = case.argv()
    code, out = case.run_main(argv)
    return record(case, argv, code, out, checksum_of(out))


def case_live_run(case: Harness) -> dict[str, Any]:
    return dry_then_send(case, None, [{}, {"requestId": "req-placeholder-1"}])


def case_wrong_confirm(case: Harness) -> dict[str, Any]:
    return dry_then_send(case, "0" * 64, [])


def case_row_error(case: Harness) -> dict[str, Any]:
    write_rows(case.input, [good_row(gclid="")])
    return case_dry_run(case)


def case_all_dropped(case: Harness) -> dict[str, Any]:
    write_rows(
        case.input,
        [good_row(consent_ad_user_data="DENIED"), good_row(transaction_id="t-2", consent_ad_user_data="DENIED")],
    )
    return case_dry_run(case)


def case_validate_400(case: Harness) -> dict[str, Any]:
    case.http.script = [http_error(400, {"error": {"code": 400, "status": "INVALID_ARGUMENT", "message": "bad"}})]
    return case_dry_run(case)


def case_live_503(case: Harness) -> dict[str, Any]:
    return dry_then_send(case, None, [{}, http_error(503)])


_CASES = {
    "dry_run": case_dry_run,
    "live_run": case_live_run,
    "wrong_confirm": case_wrong_confirm,
    "row_error": case_row_error,
    "all_dropped": case_all_dropped,
    "validate_400": case_validate_400,
    "live_503": case_live_503,
}


def capture_all() -> dict[str, Any]:
    return {"cases": {name: run_case(name) for name in _CASES}}


class GoldenReplayTests(unittest.TestCase):
    def test_every_case_matches_the_fixture(self) -> None:
        golden = json.loads(GOLDEN.read_text(encoding="utf-8"))["cases"]
        self.assertEqual(set(golden), set(_CASES))
        for name in _CASES:
            with self.subTest(name):
                got = run_case(name)
                want = golden[name]
                self.assertEqual(got["argv"], want["argv"])
                self.assertEqual(got["exit_code"], want["exit_code"])
                self.assertEqual(got["stdout"], want["stdout"])
                self.assertEqual(got["checksum"], want["checksum"])


class PublicEntryPointTests(Harness):
    def plan(self) -> conversions._Plan:
        rows, errors = conversions.load_rows(self.input)
        self.assertEqual(errors, [])
        result = conversions.prepare_rows(rows, country_code=None, event_source="WEB")
        return conversions.make_plan(
            result,
            cfg=gads.load_config(self.config),
            operating="1234567890",
            login="0000000000",
            action="555",
            country_code=None,
            event_source="WEB",
            default_consent=None,
            ledger=self.ledger,
        )

    def test_make_plan_checksum_matches_the_cli_dry_run(self) -> None:
        _, out = self.run_main(self.argv())
        self.assertEqual(self.plan().checksum, checksum_of(out))

    def test_dry_run_returns_the_payload_and_prints_nothing(self) -> None:
        plan = self.plan()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            result = conversions.dry_run(plan)
        self.assertEqual(buf.getvalue(), "")
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual(result["payload"]["checksum"], plan.checksum)

    def test_live_run_with_the_right_checksum_sends(self) -> None:
        plan = self.plan()
        self.assertEqual(conversions.dry_run(plan)["exit_code"], 0)
        self.http.script = [{}, {"requestId": "req-placeholder-1"}]
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            result = conversions.live_run(plan, plan.checksum)
        self.assertEqual(buf.getvalue(), "")
        self.assertEqual(result["exit_code"], 0)
        chunks = result["payload"]["chunks"]
        self.assertEqual([c["outcome"] for c in chunks], ["accepted"])
        self.assertEqual([c["request_id"] for c in chunks], ["req-placeholder-1"])
        self.assertEqual(len(self.http.live), 1)

    def test_live_run_with_a_wrong_checksum_is_refused_and_sends_nothing(self) -> None:
        plan = self.plan()
        self.assertEqual(conversions.dry_run(plan)["exit_code"], 0)
        self.http.requests.clear()
        result = conversions.live_run(plan, "0" * 64)
        self.assertEqual(result["exit_code"], 2)
        self.assertFalse(result["payload"]["ok"])
        self.assertEqual(self.http.requests, [])

    def test_live_run_refuses_a_plan_whose_requests_were_replaced(self) -> None:
        plan = self.plan()
        self.assertEqual(conversions.dry_run(plan)["exit_code"], 0)
        changed = copy.deepcopy(plan.requests)
        changed[0]["body"]["events"][0]["conversionValue"] = 99999.0
        mutated = dataclasses.replace(plan, requests=changed)
        self.http.requests.clear()
        result = conversions.live_run(mutated, plan.checksum)
        self.assertEqual(result["exit_code"], 2)
        self.assertFalse(result["payload"]["ok"])
        self.assertEqual(self.http.requests, [])

    def test_live_run_refuses_a_plan_mutated_in_place_after_the_dry_run(self) -> None:
        plan = self.plan()
        self.assertEqual(conversions.dry_run(plan)["exit_code"], 0)
        plan.requests[0]["body"]["events"][0]["conversionValue"] = 77.0
        self.http.requests.clear()
        result = conversions.live_run(plan, plan.checksum)
        self.assertEqual(result["exit_code"], 2)
        self.assertFalse(result["payload"]["ok"])
        self.assertEqual(self.http.requests, [])

    def test_fetch_request_status_returns_the_response(self) -> None:
        response = {"requestStatusPerDestination": [{"requestStatus": "SUCCESS"}]}
        self.http.script = [response]
        got = conversions.fetch_request_status(gads.load_config(self.config), "req-placeholder-1")
        self.assertEqual(got, response)
        self.assertEqual(self.http.requests[0]["method"], "GET")
        self.assertIn("requestStatus:retrieve?requestId=req-placeholder-1", self.http.requests[0]["url"])


if __name__ == "__main__":
    unittest.main()
