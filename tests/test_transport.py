from __future__ import annotations

import contextlib
import email.message
import http.client
import io
import json
import os
import ssl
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
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import gads  # noqa: E402

REAL_MINT = gads.mint_access_token
REAL_ACQUIRE = gads.acquire_rate_slot

CID = "1234567890"
SEARCH_PATH = f"customers/{CID}/googleAds:searchStream"
MUTATE_PATH = f"customers/{CID}/googleAds:mutate"


def http_error(code: int, body: str = "{}", request_id: str | None = None) -> urllib.error.HTTPError:
    headers = email.message.Message()
    if request_id:
        headers["request-id"] = request_id
    return urllib.error.HTTPError("https://example.invalid", code, "err", headers, io.BytesIO(body.encode()))


class FakeResponse:
    def __init__(
        self, raw: bytes | str | dict | list, request_id: str | None = "rid-ok", fail: Exception | None = None
    ):
        if isinstance(raw, (dict, list)):
            raw = json.dumps(raw)
        self._raw = raw.encode() if isinstance(raw, str) else raw
        self._fail = fail
        self.headers = {"request-id": request_id} if request_id else {}

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *_a: object) -> None:
        return None

    def read(self) -> bytes:
        if self._fail:
            raise self._fail
        return self._raw


class Scripted:
    def __init__(self, steps: list[Any]) -> None:
        self.steps = list(steps)
        self.requests: list[tuple[str, str | None]] = []

    def __call__(self, req: Any, timeout: float = 0) -> Any:
        self.requests.append((req.full_url, req.get_header("Authorization")))
        step = self.steps.pop(0) if len(self.steps) > 1 else self.steps[0]
        if isinstance(step, BaseException):
            raise step
        return step


class TransportBase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        env = {k: v for k, v in os.environ.items() if not k.startswith("GOOGLE_ADS_")}
        env.update(
            HOME=str(self.tmp / "home"),
            XDG_CACHE_HOME=str(self.tmp / "cache"),
            XDG_STATE_HOME=str(self.tmp / "state"),
            GOOGLE_ADS_CONFIGURATION_FILE_PATH=str(self.tmp / "none.yaml"),
            GOOGLE_APPLICATION_CREDENTIALS=str(self.tmp / "adc.json"),
        )
        env.pop("GOOGLE_ADS_CLIENT_ID", None)
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tokens = {"current": "tok-1"}

        def fake_mint(_cfg: Any, force: bool = False) -> str:
            if force:
                self.tokens["current"] = "tok-2"
            return self.tokens["current"]

        patches = [
            mock.patch.object(gads, "acquire_rate_slot", lambda *_a, **_k: 0.0),
            mock.patch.object(gads, "mint_access_token", fake_mint),
            mock.patch.object(gads.time, "sleep", lambda *_a, **_k: None),
            mock.patch.object(gads, "TOKEN_CACHE", self.tmp / "cache" / "token.json"),
            mock.patch.object(gads, "QUERY_CACHE_DIR", self.tmp / "cache" / "queries"),
            mock.patch.object(gads, "VERSION_CACHE", self.tmp / "cache" / "version.json"),
            mock.patch.object(gads, "RATE_STATE_FILE", self.tmp / "cache" / "rate.json"),
            mock.patch.object(gads, "ADC_PATH", self.tmp / "adc.json"),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        live_token = gads._LIVE_SEND_ACTIVE.set(True)
        self.addCleanup(gads._LIVE_SEND_ACTIVE.reset, live_token)

    def run_call(self, steps: list[Any], **kwargs: Any) -> tuple[Any, Scripted]:
        fake = Scripted(steps)
        with mock.patch.object(gads.urllib.request, "urlopen", fake):
            result = gads.api_call({}, "v26", kwargs.pop("path", MUTATE_PATH), {"q": 1}, **kwargs)
        return result, fake

    def run_failing(self, steps: list[Any], exc_type: type[BaseException], **kwargs: Any) -> tuple[Any, Scripted]:
        fake = Scripted(steps)
        with (
            mock.patch.object(gads.urllib.request, "urlopen", fake),
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaises(exc_type) as ctx,
        ):
            gads.api_call({}, "v26", kwargs.pop("path", MUTATE_PATH), {"q": 1}, **kwargs)
        return ctx.exception, fake


class LiveWriteTests(TransportBase):
    def test_503_is_sent_once_and_unknown(self) -> None:
        exc, fake = self.run_failing([http_error(503, request_id="rid-503")], gads.OutcomeUnknownError, live_write=True)
        self.assertEqual(len(fake.requests), 1)
        self.assertEqual(exc.status, 503)
        self.assertEqual(exc.request_id, "rid-503")
        self.assertIn("(request-id: rid-503)", str(exc))

    def test_timeout_is_sent_once_and_unknown(self) -> None:
        _exc, fake = self.run_failing([TimeoutError("timed out")], gads.OutcomeUnknownError, live_write=True)
        self.assertEqual(len(fake.requests), 1)

    def test_url_error_and_connection_error_are_unknown(self) -> None:
        for failure in (urllib.error.URLError("refused"), ConnectionResetError("reset")):
            _exc, fake = self.run_failing([failure], gads.OutcomeUnknownError, live_write=True)
            self.assertEqual(len(fake.requests), 1)

    def test_truncated_body_is_unknown(self) -> None:
        response = FakeResponse("{}", fail=http.client.IncompleteRead(b"ab", 10))
        _exc, fake = self.run_failing([response], gads.OutcomeUnknownError, live_write=True)
        self.assertEqual(len(fake.requests), 1)

    def test_non_json_200_is_unknown(self) -> None:
        _exc, fake = self.run_failing([FakeResponse("<html>oops</html>")], gads.OutcomeUnknownError, live_write=True)
        self.assertEqual(len(fake.requests), 1)

    def test_non_utf8_200_is_unknown(self) -> None:
        _exc, fake = self.run_failing([FakeResponse(b"\xff\xfe\x00")], gads.OutcomeUnknownError, live_write=True)
        self.assertEqual(len(fake.requests), 1)

    def test_404_is_one_request_with_no_version_probe(self) -> None:
        exc, fake = self.run_failing([http_error(404)], gads.ApiError, live_write=True)
        self.assertEqual(exc.status, 404)
        self.assertEqual(len(fake.requests), 1)

    def test_other_4xx_is_an_api_error_at_once(self) -> None:
        exc, fake = self.run_failing([http_error(400)], gads.ApiError, live_write=True)
        self.assertEqual(exc.status, 400)
        self.assertEqual(len(fake.requests), 1)

    def test_401_then_200_refreshes_once_and_uses_the_new_token(self) -> None:
        result, fake = self.run_call([http_error(401), FakeResponse({"ok": True})], live_write=True)
        self.assertEqual(result, {"ok": True})
        self.assertEqual([auth for _url, auth in fake.requests], ["Bearer tok-1", "Bearer tok-2"])

    def test_401_then_401_is_an_api_error_after_two_requests(self) -> None:
        exc, fake = self.run_failing([http_error(401)], gads.ApiError, live_write=True)
        self.assertEqual(exc.status, 401)
        self.assertEqual(len(fake.requests), 2)

    def test_401_refresh_works_with_a_single_attempt(self) -> None:
        result, fake = self.run_call([http_error(401), FakeResponse({})], live_write=True, max_attempts=1)
        self.assertEqual(result, {})
        self.assertEqual(len(fake.requests), 2)

    def test_refresh_failure_raises_its_config_error(self) -> None:
        def failing_mint(_cfg: Any, force: bool = False) -> str:
            if force:
                raise gads.ConfigError("OAuth token refresh failed (HTTP 400): bad")
            return "tok-1"

        fake = Scripted([http_error(401)])
        with (
            mock.patch.object(gads, "mint_access_token", failing_mint),
            mock.patch.object(gads.urllib.request, "urlopen", fake),
            self.assertRaises(gads.ConfigError),
        ):
            gads.api_call({}, "v26", MUTATE_PATH, {}, live_write=True)
        self.assertEqual(len(fake.requests), 1)

    def test_429_then_200_is_retried(self) -> None:
        burst = json.dumps({"error": {"message": "slow", "details": [{"retryDelay": "30s"}]}})
        quota = {"errors": [{"errorCode": {"quotaError": "RESOURCE_TEMPORARILY_EXHAUSTED"}}]}
        body = json.dumps({"error": {"message": "slow", "details": [quota]}})
        for first in (http_error(429, body), http_error(429, burst)):
            result, fake = self.run_call([first, FakeResponse({"ok": 1})], live_write=True)
            self.assertEqual(result, {"ok": 1})
            self.assertEqual(len(fake.requests), 2)

    def test_daily_quota_429_is_not_retried(self) -> None:
        body = json.dumps(
            {"error": {"message": "q", "details": [{"errors": [{"errorCode": {"quotaError": "RESOURCE_EXHAUSTED"}}]}]}}
        )
        _exc, fake = self.run_failing([http_error(429, body)], gads.ApiError, live_write=True)
        self.assertEqual(len(fake.requests), 1)

    def test_unknown_error_text(self) -> None:
        plain = gads.OutcomeUnknownError("timed out")
        self.assertEqual(
            str(plain),
            "The request was sent but no definite answer came back (timed out). It may or may not have been applied.",
        )
        self.assertIsNone(plain.status)
        self.assertIsNone(plain.request_id)


class ReadTests(TransportBase):
    def test_503_three_times_then_200_takes_four_requests(self) -> None:
        steps = [http_error(503), http_error(503), http_error(503), FakeResponse([{"results": []}])]
        result, fake = self.run_call(steps, path=SEARCH_PATH)
        self.assertEqual(result, [{"results": []}])
        self.assertEqual(len(fake.requests), 4)

    def test_timeout_twice_then_200_succeeds(self) -> None:
        result, fake = self.run_call([TimeoutError("t"), TimeoutError("t"), FakeResponse({"ok": 1})], path=SEARCH_PATH)
        self.assertEqual(result, {"ok": 1})
        self.assertEqual(len(fake.requests), 3)

    def test_connection_and_http_exceptions_are_retried(self) -> None:
        steps = [ConnectionResetError("r"), http.client.RemoteDisconnected("gone"), FakeResponse({"ok": 1})]
        result, fake = self.run_call(steps, path=SEARCH_PATH)
        self.assertEqual(result, {"ok": 1})
        self.assertEqual(len(fake.requests), 3)

    def test_bad_body_is_retried_then_succeeds(self) -> None:
        result, fake = self.run_call([FakeResponse("not json"), FakeResponse({"ok": 1})], path=SEARCH_PATH)
        self.assertEqual(result, {"ok": 1})
        self.assertEqual(len(fake.requests), 2)

    def test_network_error_without_retry_is_a_config_error(self) -> None:
        exc, fake = self.run_failing(
            [TimeoutError("timed out")], gads.ConfigError, path=SEARCH_PATH, retry_network_errors=False
        )
        self.assertIn("Not retried", str(exc))
        self.assertEqual(len(fake.requests), 1)

    def test_network_error_exhausts_the_bound(self) -> None:
        exc, fake = self.run_failing([TimeoutError("timed out")], gads.ConfigError, path=SEARCH_PATH)
        self.assertEqual(len(fake.requests), gads.MAX_ATTEMPTS)
        self.assertIn("Network error", str(exc))

    def test_version_fallback_forwards_retry_network_errors(self) -> None:
        def fake_urlopen(req: Any, timeout: float = 0) -> Any:
            url = req.full_url
            calls.append(url)
            if "/v26/" in url:
                raise http_error(404)
            if "listAccessibleCustomers" in url:
                return FakeResponse({})
            raise TimeoutError("timed out")

        calls: list[str] = []
        with (
            mock.patch.object(gads.urllib.request, "urlopen", fake_urlopen),
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaises(gads.ConfigError),
        ):
            gads.api_call({}, "v26", SEARCH_PATH, {"query": "x"}, retry_network_errors=False)
        self.assertEqual(len([u for u in calls if "/v25/" in u and "searchStream" in u]), 1)


class BackoffTests(unittest.TestCase):
    def test_retry_after_is_a_floor(self) -> None:
        for _ in range(50):
            self.assertGreaterEqual(gads.backoff_delay(1, 30), 30)
        self.assertGreaterEqual(gads.backoff_delay(1, 500), 120)

    def test_jitter_is_never_negative(self) -> None:
        for attempt in range(1, 6):
            self.assertGreaterEqual(gads.backoff_delay(attempt), min(60.0, 5.0 * 2 ** (attempt - 1)))


class CommandLineTests(TransportBase):
    def test_unknown_outcome_exits_7_with_guidance(self) -> None:
        error = gads.OutcomeUnknownError("HTTP 503", 503, "rid-1")
        stderr = io.StringIO()
        with (
            mock.patch.object(gads, "cmd_query", side_effect=error),
            contextlib.redirect_stderr(stderr),
        ):
            code = gads.main(["query", CID, "SELECT 1"])
        self.assertEqual(code, 7)
        text = stderr.getvalue()
        self.assertIn("error: The request was sent but no definite answer came back (HTTP 503)", text)
        self.assertIn("Read the account back (python3 gads.py changes <CID>) before doing anything else.", text)
        self.assertIn("Do not run the command again until you know what happened.", text)

    def test_config_error_still_exits_2(self) -> None:
        with (
            mock.patch.object(gads, "cmd_query", side_effect=gads.ConfigError("x")),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(gads.main(["query", CID, "SELECT 1"]), 2)

    def test_abbreviations_are_rejected(self) -> None:
        cases = (
            ["mutate", CID, "--ops-file", "x", "--appl"],
            ["--conf", "x", "doctor"],
            ["doctor", "--refresh"],
        )
        for argv in cases:
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as ctx:
                    gads.build_parser().parse_args(argv)
                self.assertEqual(ctx.exception.code, 2)

    def test_customer_ids_are_validated_at_parse_time(self) -> None:
        parsed = gads.build_parser().parse_args(["query", "123-456-7890", "SELECT 1", "--login-customer", "0000000000"])
        self.assertEqual(parsed.customer_id, CID)
        self.assertEqual(parsed.login_customer, "0000000000")
        for argv in (["query", "123", "SELECT 1"], ["accounts", "--mcc", "abc"], ["audit", "12345678901"]):
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as ctx:
                    gads.build_parser().parse_args(argv)
                self.assertEqual(ctx.exception.code, 2)

    def test_days_below_one_are_rejected(self) -> None:
        for command in ("search-terms", "audit"):
            for bad in ("0", "-3"):
                with self.subTest(command=command, bad=bad), contextlib.redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit):
                        gads.build_parser().parse_args([command, CID, "--days", bad])


class CacheShapeTests(TransportBase):
    def acquire(self) -> float:
        with (
            mock.patch.object(gads, "acquire_rate_slot", REAL_ACQUIRE),
            mock.patch.object(gads, "CACHE_DIR", self.tmp / "cache"),
        ):
            return gads.acquire_rate_slot("general")

    def test_a_rate_state_of_the_wrong_shape_is_treated_as_empty(self) -> None:
        bad_states = [
            "[]",
            '{"general": 5}',
            '{"general": {"tokens": "x"}}',
            '{"general": {"tokens": true}}',
            '{"general": {"updated_at": []}}',
            '{"general": {"tokens": NaN}}',
            '{"general": []}',
            '"text"',
            "null",
        ]
        for text in bad_states:
            with self.subTest(text=text):
                gads.RATE_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
                gads.RATE_STATE_FILE.write_text(text, encoding="utf-8")
                self.assertEqual(self.acquire(), 0.0)
                state = json.loads(gads.RATE_STATE_FILE.read_text(encoding="utf-8"))
                self.assertIsInstance(state["general"]["tokens"], float)
                self.assertIsInstance(state["general"]["updated_at"], float)

    def test_a_good_rate_state_is_kept(self) -> None:
        gads.RATE_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        now = gads.time.time()
        gads.RATE_STATE_FILE.write_text(
            json.dumps({"keyword_planner": {"tokens": 1.0, "updated_at": now}}), encoding="utf-8"
        )
        self.acquire()
        state = json.loads(gads.RATE_STATE_FILE.read_text(encoding="utf-8"))
        self.assertIn("keyword_planner", state)
        self.assertIn("general", state)

    def test_a_version_cache_of_the_wrong_shape_is_a_miss(self) -> None:
        future = gads.time.time() + 1000
        bad_caches = [
            "[]",
            '"v25"',
            "null",
            json.dumps({"version": 5, "pinned": gads.DEFAULT_API_VERSION, "expires_at": future}),
            json.dumps({"version": "v25", "pinned": gads.DEFAULT_API_VERSION, "expires_at": "soon"}),
            json.dumps({"version": "v25", "pinned": gads.DEFAULT_API_VERSION, "expires_at": [1]}),
            json.dumps({"version": "v25", "pinned": 26, "expires_at": future}),
        ]
        for text in bad_caches:
            with self.subTest(text=text):
                gads.VERSION_CACHE.parent.mkdir(parents=True, exist_ok=True)
                gads.VERSION_CACHE.write_text(text, encoding="utf-8")
                with mock.patch.object(gads, "API_VERSION_OVERRIDE", None):
                    self.assertEqual(gads.detect_version({}), gads.DEFAULT_API_VERSION)

    def test_a_good_version_cache_is_used(self) -> None:
        gads.VERSION_CACHE.parent.mkdir(parents=True, exist_ok=True)
        gads.VERSION_CACHE.write_text(
            json.dumps({"version": "v25", "pinned": gads.DEFAULT_API_VERSION, "expires_at": gads.time.time() + 1000}),
            encoding="utf-8",
        )
        with mock.patch.object(gads, "API_VERSION_OVERRIDE", None):
            self.assertEqual(gads.detect_version({}), "v25")


class MintTokenTests(TransportBase):
    CFG = {
        "client_id": "client-placeholder",
        "client_secret": "secret-placeholder",
        "refresh_token": "refresh-placeholder",
    }

    def mint(self, step: Any) -> Any:
        with (
            mock.patch.object(gads, "mint_access_token", REAL_MINT),
            mock.patch.object(gads.urllib.request, "urlopen", Scripted([step])),
        ):
            return gads.mint_access_token(self.CFG, force=True)

    def test_network_failures_end_as_a_config_error_naming_the_endpoint(self) -> None:
        failures = [
            urllib.error.URLError("refused"),
            TimeoutError("timed out"),
            ConnectionResetError("reset"),
            OSError("boom"),
            ssl.SSLError("bad certificate"),
            http.client.RemoteDisconnected("gone"),
            http.client.IncompleteRead(b"ab", 10),
            FakeResponse("{}", fail=http.client.IncompleteRead(b"ab", 10)),
            FakeResponse("{}", fail=TimeoutError("slow")),
        ]
        for failure in failures:
            with self.subTest(failure=repr(failure)):
                with self.assertRaises(gads.ConfigError) as ctx:
                    self.mint(failure)
                text = str(ctx.exception)
                self.assertIn(gads.TOKEN_URI, text)
                for secret in self.CFG.values():
                    self.assertNotIn(secret, text)

    def test_a_bad_body_ends_as_a_config_error(self) -> None:
        bodies = [
            FakeResponse("<html>no</html>"),
            FakeResponse(b"\xff\xfe\x00"),
            FakeResponse(""),
            FakeResponse([]),
            FakeResponse("null"),
            FakeResponse({}),
            FakeResponse({"access_token": ""}),
            FakeResponse({"access_token": "   "}),
            FakeResponse({"access_token": 5}),
            FakeResponse({"access_token": None}),
            FakeResponse({"access_token": ["x"]}),
        ]
        for body in bodies:
            with self.subTest(body=body._raw):
                with self.assertRaises(gads.ConfigError) as ctx:
                    self.mint(body)
                self.assertIn(gads.TOKEN_URI, str(ctx.exception))
                self.assertFalse(gads.TOKEN_CACHE.exists())

    def test_the_failure_exits_2_from_the_command_line(self) -> None:
        with (
            mock.patch.object(gads, "cmd_query", side_effect=lambda _a: self.mint(TimeoutError("t"))),
            contextlib.redirect_stderr(io.StringIO()) as err,
        ):
            self.assertEqual(gads.main(["query", CID, "SELECT 1"]), 2)
        self.assertIn("error:", err.getvalue())
        self.assertIn(gads.TOKEN_URI, err.getvalue())

    def test_a_bad_expires_in_falls_back_to_a_short_lifetime(self) -> None:
        for bad in ("abc", None, [], True, -5, 0, "9" * 400, float("nan")):
            with self.subTest(expires_in=bad):
                token = self.mint(FakeResponse({"access_token": "tok-new", "expires_in": bad}))
                self.assertEqual(token, "tok-new")
                cached = json.loads(gads.TOKEN_CACHE.read_text(encoding="utf-8"))
                self.assertLessEqual(cached["expires_at"] - gads.time.time(), 600)
                self.assertGreater(cached["expires_at"] - gads.time.time(), 0)

    def test_a_good_expires_in_is_used(self) -> None:
        self.mint(FakeResponse({"access_token": "tok-new", "expires_in": 1800}))
        cached = json.loads(gads.TOKEN_CACHE.read_text(encoding="utf-8"))
        self.assertAlmostEqual(cached["expires_at"] - gads.time.time(), 1800, delta=30)

    def test_a_missing_expires_in_keeps_the_usual_lifetime(self) -> None:
        self.mint(FakeResponse({"access_token": "tok-new"}))
        cached = json.loads(gads.TOKEN_CACHE.read_text(encoding="utf-8"))
        self.assertAlmostEqual(cached["expires_at"] - gads.time.time(), 3600, delta=30)


class SearchStreamCacheTests(TransportBase):
    def stream(self, fake: Scripted, linked: str | None) -> list[dict[str, Any]]:
        cfg = {} if linked is None else {"linked_customer_id": linked}
        with (
            mock.patch.object(gads.urllib.request, "urlopen", fake),
            mock.patch.object(gads, "credential_fingerprint", lambda *_a, **_k: "fp"),
        ):
            return gads.search_stream(cfg, "v26", CID, "SELECT customer.id FROM customer", cache_ttl=60)

    def test_accounts_that_differ_only_in_the_linked_customer_never_share_an_entry(self) -> None:
        fake = Scripted([FakeResponse([{"results": [{"n": 1}]}])])
        self.stream(fake, "1111111111")
        self.stream(fake, "2222222222")
        self.stream(fake, None)
        self.assertEqual(len(fake.requests), 3)

    def test_the_same_linked_customer_shares_an_entry_however_it_is_written(self) -> None:
        fake = Scripted([FakeResponse([{"results": [{"n": 1}]}])])
        first = self.stream(fake, "123-456-7890")
        second = self.stream(fake, "1234567890")
        self.assertEqual(first, second)
        self.assertEqual(len(fake.requests), 1)


class SearchStreamErrorChunkTests(TransportBase):
    def stream(self, body: Any) -> list[dict[str, Any]]:
        with mock.patch.object(gads.urllib.request, "urlopen", Scripted([FakeResponse(body)])):
            return gads.search_stream({}, "v26", CID, "SELECT customer.id FROM customer")

    def test_a_chunk_with_none_of_the_known_keys_is_an_unexpected_shape(self) -> None:
        for body in ([{"weird": 1}], {"weird": 1}, [{}], {}, [{"results": []}, {"weird": 1}]):
            with self.subTest(body=body):
                with self.assertRaises(gads.ConfigError) as ctx:
                    self.stream(body)
                self.assertEqual(str(ctx.exception), "The search answer had an unexpected shape.")

    def test_a_chunk_with_only_a_field_mask_or_request_id_is_a_valid_empty_result(self) -> None:
        for body in (
            [{"fieldMask": "x", "requestId": "r"}],
            [{"fieldMask": "x"}],
            [{"requestId": "r"}],
            [{"summaryRow": {}}],
            [{"results": [{"n": 1}]}, {"requestId": "r"}],
        ):
            with self.subTest(body=body):
                rows = self.stream(body)
                self.assertEqual(rows, [{"n": 1}] if len(body) == 2 else [])

    def test_an_error_chunk_raises_an_api_error_with_the_redacted_message(self) -> None:
        for body in (
            [{"error": {"code": 400, "message": "Bad query for user@example.com"}}],
            [{"results": [{"n": 1}]}, {"error": {"code": 500, "message": "Bad query for user@example.com"}}],
            {"error": {"message": "Bad query for user@example.com"}},
        ):
            with self.subTest(body=body):
                with self.assertRaises(gads.ApiError) as ctx:
                    self.stream(body)
                self.assertIn("The search answer contained an error.", str(ctx.exception))
                self.assertIn("Bad query for [redacted]", str(ctx.exception))
                self.assertNotIn("user@example.com", str(ctx.exception))

    def test_an_error_chunk_without_a_message_still_raises(self) -> None:
        with self.assertRaises(gads.ApiError) as ctx:
            self.stream([{"error": {}}])
        self.assertIn("The search answer contained an error.", str(ctx.exception))

    def test_a_chunk_without_results_or_error_is_an_empty_part(self) -> None:
        self.assertEqual(self.stream([{"fieldMask": "customer.id"}]), [])
        self.assertEqual(self.stream([{"requestId": "r"}, {"results": [{"n": 1}]}]), [{"n": 1}])


class GuardedWritePathTests(TransportBase):
    def setUp(self) -> None:
        super().setUp()
        token = gads._LIVE_SEND_ACTIVE.set(False)
        self.addCleanup(gads._LIVE_SEND_ACTIVE.reset, token)

    def refuse(self, path: str, body: Any, **kwargs: Any) -> None:
        fake = Scripted([FakeResponse({})])
        minted: list[bool] = []

        def counting_mint(_cfg: Any, force: bool = False) -> str:
            minted.append(force)
            return "tok-1"

        with (
            mock.patch.object(gads.urllib.request, "urlopen", fake),
            mock.patch.object(gads, "mint_access_token", counting_mint),
            self.assertRaises(gads.ConfigError) as ctx,
        ):
            gads.api_call({}, "v26", path, body, **kwargs)
        self.assertEqual(str(ctx.exception), "refused: a live write must go through the guarded write path.")
        self.assertEqual(fake.requests, [])
        self.assertEqual(minted, [])

    def test_unguarded_writes_are_refused_before_any_network_or_token_call(self) -> None:
        paths = [
            MUTATE_PATH,
            f"customers/{CID}:uploadClickConversions",
            f"customers/{CID}:uploadCallConversions",
            f"customers/{CID}/campaigns:mutate",
            f"customers/{CID}/campaigns/mutate",
            f"customers/{CID}/googleAds:mutateAnything",
        ]
        bodies = [{"q": 1}, {}, None, {"validateOnly": False}, {"validateOnly": "true"}, {"validateOnly": 1}]
        for path in paths:
            for body in bodies:
                with self.subTest(path=path, body=body):
                    self.refuse(path, body)

    def test_other_spellings_of_a_write_are_refused(self) -> None:
        paths = [
            f"customers/{CID}/googleAds%3Amutate",
            f"customers/{CID}/googleAds%3amutate",
            f"customers/{CID}/googleAds%3AsearchStream",
            f"customers/{CID}:createCustomerClient",
            f"customers/{CID}/googleAds:MUTATE",
            f"customers/{CID}/campaigns:mutate",
            f"customers/{CID}:uploadClickConversions",
            f"customers/{CID}/googleAds:SearchStream",
            f"customers/{CID}/googleAds",
            f"customers/{CID}/googleAds:searchStream:mutate",
        ]
        for path in paths:
            for body in (None, {"q": 1}, {"validateOnly": False}):
                with self.subTest(path=path, body=body):
                    self.refuse(path, body)

    def test_an_encoded_path_is_refused_whatever_the_body(self) -> None:
        for body in ({"validateOnly": True}, None):
            for method in ("POST", "GET"):
                with self.subTest(body=body, method=method):
                    self.refuse(f"customers/{CID}/googleAds%3Amutate", body, method=method)
        token = gads._LIVE_SEND_ACTIVE.set(True)
        try:
            self.refuse(f"customers/{CID}/googleAds%3Amutate", {"validateOnly": True})
        finally:
            gads._LIVE_SEND_ACTIVE.reset(token)

    def test_a_query_or_fragment_suffix_does_not_disguise_a_write(self) -> None:
        for suffix in ("?x=y:search", "#:search", "?q=a:searchStream"):
            for body in (None, {"mutateOperations": []}, {"validateOnly": True}):
                with self.subTest(suffix=suffix, body=body):
                    self.refuse(f"{MUTATE_PATH}{suffix}", body)

    def test_validate_only_lets_any_endpoint_through(self) -> None:
        for path in (f"customers/{CID}:createCustomerClient", f"customers/{CID}/campaigns:mutate"):
            with self.subTest(path=path):
                fake = Scripted([FakeResponse({"ok": 1})])
                with mock.patch.object(gads.urllib.request, "urlopen", fake):
                    self.assertEqual(gads.api_call({}, "v26", path, {"validateOnly": True}), {"ok": 1})
                self.assertEqual(len(fake.requests), 1)

    def test_every_allow_listed_verb_is_sent(self) -> None:
        self.assertEqual(
            gads.READ_ENDPOINT_METHODS,
            frozenset({"search", "searchStream", "generateKeywordIdeas", "generateKeywordHistoricalMetrics"}),
        )
        for verb in sorted(gads.READ_ENDPOINT_METHODS):
            with self.subTest(verb=verb):
                fake = Scripted([FakeResponse({"ok": 1})])
                with mock.patch.object(gads.urllib.request, "urlopen", fake):
                    result = gads.api_call({}, "v26", f"customers/{CID}/googleAds:{verb}", {"q": 1})
                self.assertEqual(result, {"ok": 1})
                self.assertEqual(len(fake.requests), 1)

    def test_a_get_is_sent(self) -> None:
        fake = Scripted([FakeResponse({"ok": 1})])
        with mock.patch.object(gads.urllib.request, "urlopen", fake):
            result = gads.api_call({}, "v26", "customers:listAccessibleCustomers", None, method="GET")
        self.assertEqual(result, {"ok": 1})
        self.assertEqual(len(fake.requests), 1)

    def test_live_write_alone_does_not_lift_the_refusal(self) -> None:
        self.refuse(MUTATE_PATH, {"mutateOperations": []}, live_write=True)

    def test_validate_only_writes_and_reads_are_not_affected(self) -> None:
        allowed = [
            (MUTATE_PATH, {"validateOnly": True}),
            (f"customers/{CID}:uploadClickConversions", {"validateOnly": True}),
            (SEARCH_PATH, {"query": "SELECT 1"}),
            (f"customers/{CID}:generateKeywordIdeas", {"x": 1}),
            ("customers:generateKeywordHistoricalMetrics", {"x": 1}),
            ("customers:listAccessibleCustomers", None),
        ]
        for path, body in allowed:
            with self.subTest(path=path):
                fake = Scripted([FakeResponse({"ok": 1})])
                method = "GET" if body is None else "POST"
                with mock.patch.object(gads.urllib.request, "urlopen", fake):
                    self.assertEqual(gads.api_call({}, "v26", path, body, method=method), {"ok": 1})
                self.assertEqual(len(fake.requests), 1)

    def test_the_guarded_flag_lifts_the_refusal(self) -> None:
        token = gads._LIVE_SEND_ACTIVE.set(True)
        try:
            result, fake = self.run_call([FakeResponse({"ok": 1})], live_write=True)
        finally:
            gads._LIVE_SEND_ACTIVE.reset(token)
        self.assertEqual(result, {"ok": 1})
        self.assertEqual(len(fake.requests), 1)

    def test_the_command_line_prints_the_refusal_and_exits_2(self) -> None:
        def attempt(_args: Any) -> int:
            gads.api_call({}, "v26", MUTATE_PATH, {"mutateOperations": []})
            return 0

        with (
            mock.patch.object(gads, "cmd_query", attempt),
            mock.patch.object(gads.urllib.request, "urlopen", Scripted([FakeResponse({})])) as opener,
            contextlib.redirect_stderr(io.StringIO()) as err,
        ):
            self.assertEqual(gads.main(["query", CID, "SELECT 1"]), 2)
        self.assertIn("error: refused: a live write must go through the guarded write path.", err.getvalue())
        self.assertEqual(opener.requests, [])


class ResponseShapeTests(TransportBase):
    def run_cli(self, argv: list[str], body: Any) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(gads.urllib.request, "urlopen", Scripted([FakeResponse(json.dumps(body))])),
            mock.patch.object(gads, "load_config", lambda *_a, **_k: {}),
            mock.patch.object(gads, "oauth_credentials", lambda *_a, **_k: ({}, "test")),
            mock.patch.object(gads, "account_info", lambda *_a, **_k: {"currency_code": "EUR"}),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            rc = gads.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def test_doctor_rejects_an_accessible_customers_answer_of_the_wrong_shape(self) -> None:
        for body in ([], None, {"resourceNames": None}, {"resourceNames": "x"}, {"resourceNames": ["a", 1]}, "x", 5):
            with self.subTest(body=body):
                rc, out, err = self.run_cli(["doctor"], body)
                self.assertEqual(rc, 2)
                self.assertEqual(out, "")
                self.assertIn("error: The accessible-customers answer had an unexpected shape.", err)
                self.assertNotIn("Traceback", err)

    def test_doctor_reports_only_strings_from_a_good_answer(self) -> None:
        for body, names in (({}, []), ({"resourceNames": ["customers/1234567890"]}, ["customers/1234567890"])):
            with self.subTest(body=body):
                rc, out, _err = self.run_cli(["doctor"], body)
                self.assertEqual(rc, 0)
                report = json.loads(out)
                self.assertEqual(report["accessible_customers"], names)
                self.assertEqual(report["accessible_customers_count"], len(names))

    def test_search_commands_reject_a_response_of_the_wrong_shape(self) -> None:
        bodies = [None, "x", 5, ["x"], [None], [{"results": None}], [{"results": "x"}], [{"results": ["x"]}]]
        bodies += [{"results": 5}, {"results": [1]}]
        commands = [
            ["query", CID, "SELECT customer.id FROM customer"],
            ["accounts", "--mcc", CID],
            ["search-terms", CID],
            ["changes", CID],
        ]
        for argv in commands:
            for body in bodies:
                with self.subTest(command=argv[0], body=body):
                    rc, _out, err = self.run_cli(argv, body)
                    self.assertEqual(rc, 2)
                    self.assertIn("error: The search answer had an unexpected shape.", err)
                    self.assertNotIn("Traceback", err)

    def test_keyword_planner_rejects_a_response_of_the_wrong_shape(self) -> None:
        for mode in ("metrics", "ideas"):
            for body in ([], None, "x", {"results": None}, {"results": "x"}, {"results": ["x"]}, {"results": [1]}):
                with self.subTest(mode=mode, body=body):
                    argv = ["keyword-planner", CID, "--keywords", "shoes", "--geo", "2276", "--language", "1001"]
                    rc, _out, err = self.run_cli([*argv, "--mode", mode], body)
                    self.assertEqual(rc, 2)
                    self.assertIn("error: The keyword planner answer had an unexpected shape.", err)
                    self.assertNotIn("Traceback", err)

    def test_good_shapes_still_work(self) -> None:
        query = ["query", CID, "SELECT customer.id FROM customer"]
        rc, out, _err = self.run_cli(query, [{"results": [{"a": 1}]}, {"requestId": "r"}])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out), [{"a": 1}])
        rc, out, _err = self.run_cli(query, {"fieldMask": "customer.id"})
        self.assertEqual((rc, json.loads(out)), (0, []))


if __name__ == "__main__":
    unittest.main()
