from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.request
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from unittest import mock

if sys.version_info < (3, 11):  # noqa: UP036
    sys.exit(f"google-ads-skill needs Python 3.11+ (found {sys.version_info[0]}.{sys.version_info[1]}).")

TESTS_DIR = Path(__file__).resolve().parent
SCRIPTS_DIR = TESTS_DIR.parent / "skills" / "google-ads" / "scripts"
PHONE_CASES = TESTS_DIR / "fixtures" / "phone_cases.json"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import gads  # noqa: E402

CID = "1234567890"
CFG = {"client_id": "client-a", "client_secret": "secret-a", "refresh_token": "refresh-a"}
WARNING_HEURISTIC = (
    "recommended_max_cpc_cap is this skill's heuristic (the larger of 1.15 x the high and 1.5 x the low "
    "top-of-page bid), not a Google estimate. Google's low and high top-of-page figures are the 20th and 80th "
    "percentiles of historical top-of-page bids "
    "(https://developers.google.com/google-ads/api/reference/rpc/v26/KeywordPlanHistoricalMetrics)."
)
NEEDS_LOCALE = (
    "Keyword Planner needs a location and a language, and this skill has no default. "
    "Pass --geo <geoTargetConstant ids> and --language <languageConstant id>, "
    "or set GOOGLE_ADS_DEFAULT_GEO and GOOGLE_ADS_DEFAULT_LANGUAGE, "
    "or default_geo and default_language in the config file. "
    'Look ids up with: python3 gads.py query <CID> "SELECT geo_target_constant.id, geo_target_constant.name '
    "FROM geo_target_constant WHERE geo_target_constant.name = 'Germany'\""
)


class LocaleBase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        env = {k: v for k, v in os.environ.items() if not k.startswith("GOOGLE_ADS_")}
        env.update(
            HOME=str(self.tmp / "home"),
            XDG_CACHE_HOME=str(self.tmp / "cache"),
            XDG_STATE_HOME=str(self.tmp / "state"),
            GOOGLE_APPLICATION_CREDENTIALS=str(self.tmp / "adc.json"),
        )
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        gads.AUDIT_LOG_OVERRIDE = str(self.tmp / "audit.jsonl")
        self.addCleanup(setattr, gads, "AUDIT_LOG_OVERRIDE", None)
        patches = [
            mock.patch.object(gads, "TOKEN_CACHE", self.tmp / "cache" / "token.json"),
            mock.patch.object(gads, "QUERY_CACHE_DIR", self.tmp / "cache" / "queries"),
            mock.patch.object(gads, "VERSION_CACHE", self.tmp / "cache" / "version.json"),
            mock.patch.object(gads, "RATE_STATE_FILE", self.tmp / "cache" / "rate.json"),
            mock.patch.object(gads, "ADC_PATH", self.tmp / "adc.json"),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def fake_api(self, responders: dict[str, Any]) -> Any:
        self.requests: list[tuple[str, dict[str, Any] | None]] = []

        def fake(_cfg: Any, _version: Any, path: str, body: Any = None, **_k: Any) -> Any:
            self.requests.append((path, body))
            for marker, responder in responders.items():
                if marker in path or (isinstance(body, dict) and marker in str(body.get("query", ""))):
                    if isinstance(responder, BaseException):
                        raise responder
                    return responder(body) if callable(responder) else responder
            raise AssertionError(f"unexpected request {path}")

        return mock.patch.object(gads, "api_call", fake)

    def run_main(self, argv: list[str], cfg: dict[str, str]) -> tuple[int, str]:
        out = io.StringIO()
        with (
            mock.patch.object(gads, "load_config", return_value=cfg),
            contextlib.redirect_stdout(out),
        ):
            code = gads.main(argv)
        return code, out.getvalue()


class PhoneTests(unittest.TestCase):
    def test_fixture_cases(self) -> None:
        cases = json.loads(PHONE_CASES.read_text(encoding="utf-8"))
        self.assertTrue(cases)
        for case in cases:
            with self.subTest(input=case["input"], country_code=case["country_code"]):
                self.assertEqual(gads.normalize_phone_e164(case["input"], case["country_code"]), case["expected"])

    def test_rules_shape(self) -> None:
        keys = {"trunk", "idd", "nsn_min", "nsn_max", "reject_leading_zero"}
        for code, row in gads.PHONE_RULES.items():
            with self.subTest(code=code):
                self.assertRegex(code, r"^[0-9]{1,3}$")
                self.assertEqual(set(row), keys)
                self.assertIn(row["trunk"], ("", "0"))
                self.assertIn(row["idd"], ("", "00"))
                self.assertLessEqual(row["nsn_min"], row["nsn_max"])
                self.assertIsInstance(row["reject_leading_zero"], bool)

    def test_fixture_covers_every_table_row(self) -> None:
        cases = json.loads(PHONE_CASES.read_text(encoding="utf-8"))
        for code in gads.PHONE_RULES:
            with self.subTest(code=code):
                accepted = [c for c in cases if c["expected"].startswith(f"+{code}")]
                national = [c for c in cases if c["country_code"] in (code, f"+{code}")]
                self.assertGreaterEqual(len([c for c in accepted if c["input"].strip().startswith("+")]), 2)
                self.assertTrue(any(c["expected"] for c in national))
                self.assertTrue(any(not c["expected"] for c in national))

    def test_never_raises_and_never_guesses(self) -> None:
        for text in ("", " ", "+", "abc", "+++", "٣٤٥٦٧٨٩٠١٢", "12\n34", "\x00"):
            for country in (None, "", "1", "+44", "999", "abc"):
                with self.subTest(text=text, country=country):
                    self.assertEqual(gads.normalize_phone_e164(text, country), "")
        self.assertEqual(gads.normalize_phone_e164("2025550123"), "")


class ResolveLocaleTests(LocaleBase):
    NAMES = {
        "phone_country_code": ("GOOGLE_ADS_PHONE_COUNTRY_CODE", "44", "49", "1", "44"),
        "default_geo": ("GOOGLE_ADS_DEFAULT_GEO", "2276,2250", "2840", "2826", "2276,2250"),
        "default_language": ("GOOGLE_ADS_DEFAULT_LANGUAGE", "1001", "1000", "1002", "1001"),
    }

    def test_precedence_matrix(self) -> None:
        for name, (env_name, flag, env_value, cfg_value, expected_flag) in self.NAMES.items():
            with self.subTest(name=name):
                self.assertEqual(gads.resolve_locale(name, None, {}), (None, "unset"))
                self.assertEqual(gads.resolve_locale(name, "  ", {name: "   "}), (None, "unset"))
                self.assertEqual(gads.resolve_locale(name, None, {name: cfg_value}), (cfg_value, "config"))
                with mock.patch.dict(os.environ, {env_name: env_value}):
                    self.assertEqual(gads.resolve_locale(name, None, {name: cfg_value}), (env_value, "environment"))
                    self.assertEqual(gads.resolve_locale(name, flag, {name: cfg_value}), (expected_flag, "flag"))
                    self.assertEqual(gads.resolve_locale(name, "", {name: cfg_value}), (env_value, "environment"))

    def test_country_code_drops_one_plus(self) -> None:
        self.assertEqual(gads.resolve_locale("phone_country_code", "+44", {}), ("44", "flag"))

    def test_geo_is_stripped_and_joined(self) -> None:
        self.assertEqual(gads.resolve_locale("default_geo", " 2276 , 2250 ", {}), ("2276,2250", "flag"))

    def test_invalid_values_name_the_source_and_the_setting(self) -> None:
        bad = {
            "phone_country_code": ["1234", "4a", "++44", "-1", ""],
            "default_geo": ["abc", "1,,2", "0", "-5", "1.5"],
            "default_language": ["1,2", "abc", "0", "-1"],
        }
        for name, values in bad.items():
            env_name = self.NAMES[name][0]
            for value in values:
                if not value.strip():
                    continue
                with self.subTest(name=name, value=value):
                    with self.assertRaises(gads.ConfigError) as flag_ctx:
                        gads.resolve_locale(name, value, {})
                    self.assertIn("(flag)", str(flag_ctx.exception))
                    with mock.patch.dict(os.environ, {env_name: value}), self.assertRaises(gads.ConfigError) as env_ctx:
                        gads.resolve_locale(name, None, {})
                    self.assertIn(env_name, str(env_ctx.exception))
                    self.assertIn("(environment)", str(env_ctx.exception))
                    with self.assertRaises(gads.ConfigError) as cfg_ctx:
                        gads.resolve_locale(name, None, {name: value})
                    self.assertIn(f"{name} in the config file", str(cfg_ctx.exception))
                    self.assertIn("(config)", str(cfg_ctx.exception))


def metrics_item(**metrics: str) -> dict[str, Any]:
    return {"text": "kw", "keywordMetrics": {"avgMonthlySearches": "100", "competition": "HIGH", **metrics}}


CUSTOMER_ROW = {
    "customer": {
        "currencyCode": "EUR",
        "timeZone": "UTC",
        "descriptiveName": "Example",
        "autoTaggingEnabled": True,
    }
}


class PlannerTests(LocaleBase):
    def test_nothing_set_is_the_locale_error_and_no_request(self) -> None:
        with (
            mock.patch.object(urllib.request, "urlopen", side_effect=AssertionError("no request expected")),
            mock.patch.object(gads, "load_config", return_value=dict(CFG)),
            self.assertRaises(gads.ConfigError) as ctx,
        ):
            gads.cmd_keyword_planner(gads.build_parser().parse_args(["keyword-planner", CID, "--keywords", "a"]))
        self.assertEqual(str(ctx.exception), NEEDS_LOCALE)

    def test_one_side_missing_is_the_same_error(self) -> None:
        with (
            mock.patch.object(gads, "load_config", return_value=dict(CFG)),
            self.assertRaises(gads.ConfigError) as ctx,
        ):
            gads.cmd_keyword_planner(
                gads.build_parser().parse_args(["keyword-planner", CID, "--keywords", "a", "--geo", "2276"])
            )
        self.assertEqual(str(ctx.exception), NEEDS_LOCALE)

    def test_helpers_reject_empty_geo_and_non_numeric_ids(self) -> None:
        with self.fake_api({}):
            for geos, language in (([], "1001"), (["abc"], "1001"), (["2276"], ""), (["2276"], "en")):
                with self.subTest(geos=geos, language=language):
                    with self.assertRaises(gads.ConfigError):
                        gads.keyword_planner_metrics(CFG, "v26", CID, ["a"], geos, language)
                    with self.assertRaises(gads.ConfigError):
                        gads.keyword_planner_ideas(CFG, "v26", CID, ["a"], None, geos, language)
        self.assertEqual(self.requests, [])

    def metrics_run(self, items: list[dict[str, Any]], customer: Any, extra: list[str] | None = None) -> dict[str, Any]:
        responders = {
            "generateKeywordHistoricalMetrics": {"results": items},
            "FROM customer": customer,
        }
        argv = ["keyword-planner", CID, "--keywords", "kw", "--geo", "2276", "--language", "1001", *(extra or [])]
        with self.fake_api(responders):
            code, text = self.run_main(argv, dict(CFG))
        self.assertEqual(code, 0)
        return json.loads(text)

    def test_metrics_envelope_with_known_currency(self) -> None:
        item = metrics_item(lowTopOfPageBidMicros="4000", highTopOfPageBidMicros="1000000", competitionIndex="80")
        out = self.metrics_run([item], [{"results": [CUSTOMER_ROW]}])
        self.assertEqual(list(out), ["schema_version", "currency", "results", "warnings"])
        self.assertEqual(out["schema_version"], 2)
        self.assertEqual(out["currency"], "EUR")
        self.assertEqual(out["warnings"], [WARNING_HEURISTIC])
        (row,) = out["results"]
        self.assertEqual(row["top_of_page_cpc_low"], 0.004)
        self.assertEqual(row["top_of_page_cpc_high"], 1.0)
        self.assertEqual(row["recommended_max_cpc_cap"], 1.15)
        self.assertEqual(row["avg_monthly_searches"], 100)
        self.assertEqual(row["competition_index"], 80)
        self.assertFalse([key for key in row if key.endswith("_usd")])

    def test_metrics_envelope_with_unknown_currency(self) -> None:
        item = metrics_item(lowTopOfPageBidMicros="4000", highTopOfPageBidMicros="1000000")
        out = self.metrics_run([item], gads.ApiError(403, "denied"))
        self.assertIsNone(out["currency"])
        self.assertEqual(len(out["warnings"]), 2)
        self.assertTrue(out["warnings"][0].startswith("The account currency could not be read (HTTP 403: denied"))
        self.assertTrue(out["warnings"][0].endswith("); amounts are in the account's currency."))
        self.assertEqual(out["warnings"][1], WARNING_HEURISTIC)

    def test_missing_bids_are_null_and_sorting_survives(self) -> None:
        items = [
            {"text": "a", "keywordMetrics": {"avgMonthlySearches": "10"}},
            {"text": "b", "keywordMetrics": {"avgMonthlySearches": "50", "highTopOfPageBidMicros": "2000000"}},
            {"text": "c", "keywordMetrics": {"avgMonthlySearches": "30", "lowTopOfPageBidMicros": "500000"}},
        ]
        out = self.metrics_run(items, [{"results": [CUSTOMER_ROW]}])
        by_key = {r["keyword"]: r for r in out["results"]}
        self.assertEqual([r["keyword"] for r in out["results"]], ["b", "c", "a"])
        self.assertIsNone(by_key["a"]["top_of_page_cpc_low"])
        self.assertIsNone(by_key["a"]["top_of_page_cpc_high"])
        self.assertIsNone(by_key["a"]["recommended_max_cpc_cap"])
        self.assertIsNone(by_key["b"]["top_of_page_cpc_low"])
        self.assertEqual(by_key["b"]["recommended_max_cpc_cap"], 2.3)
        self.assertEqual(by_key["c"]["top_of_page_cpc_low"], 0.5)
        self.assertIsNone(by_key["c"]["recommended_max_cpc_cap"])

    def test_cap_uses_the_larger_bound(self) -> None:
        item = metrics_item(lowTopOfPageBidMicros="2000000", highTopOfPageBidMicros="2100000")
        out = self.metrics_run([item], [{"results": [CUSTOMER_ROW]}])
        self.assertEqual(out["results"][0]["recommended_max_cpc_cap"], 3.0)

    def test_ideas_envelope(self) -> None:
        responders = {
            "generateKeywordIdeas": {
                "results": [
                    {
                        "text": "idea",
                        "keywordIdeaMetrics": {
                            "avgMonthlySearches": "7",
                            "lowTopOfPageBidMicros": "4000",
                            "highTopOfPageBidMicros": "9000",
                        },
                    }
                ]
            },
            "FROM customer": [{"results": [CUSTOMER_ROW]}],
        }
        argv = ["keyword-planner", CID, "--mode", "ideas", "--keywords", "kw", "--geo", "2276", "--language", "1001"]
        with self.fake_api(responders):
            code, text = self.run_main(argv, dict(CFG))
        out = json.loads(text)
        self.assertEqual(code, 0)
        self.assertEqual(out["warnings"], [])
        self.assertEqual(out["currency"], "EUR")
        self.assertEqual(out["results"][0]["top_of_page_cpc_low"], 0.004)
        self.assertEqual(out["results"][0]["top_of_page_cpc_high"], 0.009)
        self.assertNotIn("recommended_max_cpc_cap", out["results"][0])

    def test_locale_comes_from_the_environment_and_the_config(self) -> None:
        item = metrics_item(highTopOfPageBidMicros="1000000")
        responders = {
            "generateKeywordHistoricalMetrics": {"results": [item]},
            "FROM customer": [{"results": [CUSTOMER_ROW]}],
        }
        cfg = {**CFG, "default_language": "1001"}
        with (
            mock.patch.dict(os.environ, {"GOOGLE_ADS_DEFAULT_GEO": "2276, 2250"}),
            self.fake_api(responders),
        ):
            code, _text = self.run_main(["keyword-planner", CID, "--keywords", "kw"], cfg)
        self.assertEqual(code, 0)
        body = next(b for p, b in self.requests if "generateKeywordHistoricalMetrics" in p)
        self.assertEqual(body["geoTargetConstants"], ["geoTargetConstants/2276", "geoTargetConstants/2250"])
        self.assertEqual(body["language"], "languageConstants/1001")


class SearchTermsTests(LocaleBase):
    ROW = {
        "searchTermView": {"searchTerm": "red shoes"},
        "campaign": {"name": "C"},
        "adGroup": {"name": "G"},
        "segments": {"searchTermMatchType": "BROAD"},
        "metrics": {"impressions": "5", "clicks": "1", "costMicros": "4000", "conversions": 0},
    }

    def run_terms(self, customer: Any) -> dict[str, Any]:
        responders = {"FROM customer": customer, "FROM search_term_view": [{"results": [self.ROW]}]}
        with self.fake_api(responders):
            code, text = self.run_main(["search-terms", CID], dict(CFG))
        self.assertEqual(code, 0)
        return json.loads(text)

    def test_envelope_and_exact_cost(self) -> None:
        out = self.run_terms([{"results": [CUSTOMER_ROW]}])
        self.assertEqual(list(out), ["schema_version", "untrusted", "notice", "currency", "warnings", "search_terms"])
        self.assertEqual(out["schema_version"], 2)
        self.assertIs(out["untrusted"], True)
        self.assertEqual(out["notice"], gads.UNTRUSTED_NOTICE)
        self.assertEqual(out["currency"], "EUR")
        self.assertEqual(out["warnings"], [])
        (row,) = out["search_terms"]
        self.assertEqual(row["cost"], 0.004)
        self.assertNotIn("cost_usd", row)
        self.assertEqual(
            set(row),
            {
                "search_term",
                "campaign",
                "ad_group",
                "match_type",
                "impressions",
                "clicks",
                "cost",
                "conversions",
                "waste_flags",
            },
        )

    def test_unknown_currency_and_zone_add_warnings(self) -> None:
        out = self.run_terms(gads.ApiError(403, "denied"))
        self.assertIsNone(out["currency"])
        self.assertEqual(len(out["warnings"]), 2)
        self.assertEqual(
            out["warnings"][0], "The account time zone is unknown, so the date window uses this machine's date."
        )
        self.assertIn("The account currency could not be read", out["warnings"][1])

    def test_changes_and_audit_carry_a_warnings_list(self) -> None:
        responders = {"FROM customer": [{"results": [CUSTOMER_ROW]}], "FROM change_event": [{"results": []}]}
        with self.fake_api(responders):
            code, text = self.run_main(["changes", CID, "--days", "2"], dict(CFG))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(text)["warnings"], [])
        with self.fake_api({"FROM customer": gads.ApiError(403, "denied"), "FROM change_event": [{"results": []}]}):
            code, text = self.run_main(["changes", "0000000000"], dict(CFG))
        self.assertEqual(len(json.loads(text)["warnings"]), 1)

        def fake_search(_c: Any, _v: Any, _cid: Any, query: str, **_k: Any) -> list[dict[str, Any]]:
            return [CUSTOMER_ROW] if "FROM customer" in query else []

        with mock.patch.object(gads, "search_stream", fake_search):
            code, text = self.run_main(["audit", CID], dict(CFG))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(text)["warnings"], [])
        with mock.patch.object(gads, "search_stream", return_value=[]):
            code, text = self.run_main(["audit", CID], dict(CFG))
        self.assertEqual(len(json.loads(text)["warnings"]), 1)


class AccountInfoTests(LocaleBase):
    def test_false_stays_false_and_missing_fields_are_none(self) -> None:
        response = [{"results": [{"customer": {"autoTaggingEnabled": False}}]}]
        with self.fake_api({"searchStream": response}):
            info = gads.account_info(CFG, "v26", CID)
        self.assertEqual(
            info,
            {
                "currency_code": None,
                "time_zone": None,
                "name": None,
                "auto_tagging_enabled": False,
                "error": None,
            },
        )

    def test_full_row(self) -> None:
        with self.fake_api({"searchStream": [{"results": [CUSTOMER_ROW]}]}):
            info = gads.account_info(CFG, "v26", CID)
        self.assertEqual(info["currency_code"], "EUR")
        self.assertEqual(info["time_zone"], "UTC")
        self.assertEqual(info["name"], "Example")
        self.assertIs(info["auto_tagging_enabled"], True)

    def test_error_gives_all_none_and_is_not_cached(self) -> None:
        with self.fake_api({"searchStream": gads.ApiError(403, "denied for jane@example.com")}):
            info = gads.account_info(CFG, "v26", CID)
            gads.account_info(CFG, "v26", CID)
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(
            {k: v for k, v in info.items() if k != "error"},
            dict.fromkeys(("currency_code", "time_zone", "name", "auto_tagging_enabled")),
        )
        self.assertIn("denied", info["error"])
        self.assertNotIn("jane@example.com", info["error"])

    def test_success_is_cached_for_the_ttl(self) -> None:
        with self.fake_api({"searchStream": [{"results": [CUSTOMER_ROW]}]}):
            gads.account_info(CFG, "v26", CID)
            gads.account_info(CFG, "v26", CID)
        self.assertEqual(len(self.requests), 1)

    def test_query_text(self) -> None:
        with self.fake_api({"searchStream": [{"results": []}]}):
            info = gads.account_info(CFG, "v26", CID, cache_ttl=0)
        self.assertEqual(
            self.requests[0][1],
            {
                "query": "SELECT customer.currency_code, customer.time_zone, customer.descriptive_name, "
                "customer.auto_tagging_enabled FROM customer LIMIT 1"
            },
        )
        self.assertIsNone(info["currency_code"])


class FixedClock:
    instant = datetime(2026, 3, 28, 12, 0, tzinfo=UTC)

    @classmethod
    def now(cls, tz: Any = None) -> datetime:
        return cls.instant.astimezone(tz)


class DateTests(unittest.TestCase):
    def test_one_day_covers_one_date(self) -> None:
        clause = gads.date_clause(1, today=date(2026, 3, 29))
        self.assertEqual(clause, "segments.date >= '2026-03-29' AND segments.date <= '2026-03-29'")

    def test_window_is_inclusive(self) -> None:
        clause = gads.date_clause(7, today=date(2026, 3, 29))
        self.assertIn(">= '2026-03-23'", clause)
        self.assertIn("<= '2026-03-29'", clause)

    def test_days_below_one_or_not_whole_raise(self) -> None:
        for bad in (0, -3, 1.5, "7", True, None):
            with self.subTest(bad=bad), self.assertRaises(gads.ConfigError) as ctx:
                gads.date_clause(bad)  # type: ignore[arg-type]
            self.assertEqual(str(ctx.exception), "--days must be a whole number of at least 1.")

    def test_default_today_is_the_machine_date(self) -> None:
        today = date.today().isoformat()
        self.assertIn(f"<= '{today}'", gads.date_clause(1))

    def test_account_today_follows_the_account_zone(self) -> None:
        with mock.patch.object(gads, "datetime", FixedClock):
            auckland, auckland_warning = gads.account_today({"time_zone": "Pacific/Auckland"})
            los_angeles, la_warning = gads.account_today({"time_zone": "America/Los_Angeles"})
        self.assertEqual(auckland, date(2026, 3, 29))
        self.assertEqual(los_angeles, date(2026, 3, 28))
        self.assertIsNone(auckland_warning)
        self.assertIsNone(la_warning)

    def test_unknown_zone_uses_the_machine_date_with_a_warning(self) -> None:
        for info in ({"time_zone": "Mars/Base"}, {"time_zone": None}, {"time_zone": ""}, {}):
            with self.subTest(info=info):
                today, warning = gads.account_today(info)
                self.assertEqual(today, date.today())
                self.assertEqual(
                    warning, "The account time zone is unknown, so the date window uses this machine's date."
                )

    def test_audit_threads_today_to_its_date_clause(self) -> None:
        seen: list[str] = []

        def fake_search(_c: Any, _v: Any, _cid: Any, query: str, **_k: Any) -> list[dict[str, Any]]:
            seen.append(query)
            return []

        with mock.patch.object(gads, "search_stream", fake_search):
            gads.run_deep_audit({}, "v26", CID, days=2, today=date(2026, 3, 29))
        window = [q for q in seen if "ai_max_search_term_ad_combination_view" in q]
        for query in window:
            self.assertIn(">= '2026-03-28'", query)
            self.assertIn("<= '2026-03-29'", query)


if __name__ == "__main__":
    unittest.main()
