"""Tests for the review-gate contracts in triad_router.py and the RSA linter input handling.

No model is ever started: `shutil.which` and `subprocess.run` are mocked. Nothing here reads credentials or
writes to the real state directory.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

if sys.version_info < (3, 11):  # noqa: UP036
    sys.exit(f"google-ads-skill needs Python 3.11+ (found {sys.version_info[0]}.{sys.version_info[1]}).")

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "skills" / "google-ads" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import gads  # noqa: E402
import research_vault  # noqa: E402
import triad_router  # noqa: E402

CLEAN_ENV = {k: v for k, v in os.environ.items() if k not in (triad_router.ENV_MODELS, triad_router.ENV_BASE)}
CLEAN_ENV.pop("CLAUDECODE", None)

STATE_DIR = tempfile.TemporaryDirectory()
STATE_ENV = {"XDG_STATE_HOME": STATE_DIR.name, "HOME": STATE_DIR.name}


def tearDownModule() -> None:
    STATE_DIR.cleanup()


def fake_which(available: list[str]) -> Any:
    return lambda name, *a, **k: f"/usr/bin/{name}" if name in available else None


def version_run(available: list[str]) -> Any:
    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if argv[1:] == ["--version"] and argv[0] in available:
            return subprocess.CompletedProcess(argv, 0, stdout=f"{argv[0]} 1.0\n", stderr="")
        return subprocess.CompletedProcess(argv, 1, stdout="", stderr="no")

    return run


@contextlib.contextmanager
def installed(available: list[str], env: dict[str, str] | None = None) -> Any:
    with (
        mock.patch.dict(os.environ, {**CLEAN_ENV, **STATE_ENV, **(env or {})}, clear=True),
        mock.patch.object(triad_router.shutil, "which", fake_which(available)),
        mock.patch.object(triad_router.subprocess, "run", version_run(available)),
    ):
        yield


def call(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            rc = triad_router.main(argv)
        except SystemExit as exc:
            rc = int(exc.code or 0)
    return rc, out.getvalue(), err.getvalue()


def plan(ws: Path, available: list[str], *extra: str) -> tuple[int, str, str]:
    with installed(available):
        return call(["plan", "--workspace", str(ws), "--mission", "m", *extra])


def multi_ws(tmp: str) -> Path:
    ws = Path(tmp) / "w"
    rc, _, _ = plan(ws, ["claude", "codex"], "--base", "claude")
    assert rc == 0
    return ws


def solo_ws(tmp: str) -> Path:
    ws = Path(tmp) / "w"
    rc, _, _ = plan(ws, ["claude"], "--base", "claude", "--mode", "solo")
    assert rc == 0
    return ws


def verify(ws: Path, gate: str) -> tuple[int, dict[str, Any]]:
    with mock.patch.dict(os.environ, STATE_ENV):
        rc, out, _ = call(["verify-gate", "--workspace", str(ws), "--gate", gate])
    return rc, json.loads(out)


def write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data), encoding="utf-8")


def competitor(name: str = "a") -> dict[str, Any]:
    return {
        "competitor": name,
        "longest_running_hooks": ["Same-day service"],
        "dominant_offer": "Free quote",
        "landing_page_weakness": "No phone number above the fold",
        "improved_angle": "Lead with the fixed fee",
    }


def good_dossier() -> dict[str, Any]:
    return {"competitor_ads_analyzed": [competitor("a"), competitor("b")], "human_voc_quotes": ["q1", "q2", "q3"]}


def good_surface() -> dict[str, Any]:
    return {
        "landing_urls": ["https://www.example.org/lp"],
        "primary_web_conversion_label": "LABEL",
        "website_call_forwarding_configured": True,
        triad_router.EXIT_KEY: True,
    }


def rsa_ad(urls: list[str] | None, key: str = "finalUrls") -> dict[str, Any]:
    ad: dict[str, Any] = {
        "responsiveSearchAd": {
            "headlines": [
                {"text": "Fixed Fee Plumbing"},
                {"text": "Same-Day Repairs"},
                {"text": "Rated 4.9 By 300 Homes"},
            ],
            "descriptions": [{"text": "Licensed plumbers on call. Free quote in 10 minutes."}, {"text": "No lock-in."}],
        }
    }
    if urls is not None:
        ad[key] = urls
    return ad


def create_op(ad: dict[str, Any]) -> dict[str, Any]:
    return {"adGroupAdOperation": {"create": {"adGroup": "customers/1/adGroups/2", "ad": ad}}}


def record_checksum(ops_path: Path, ops: Any) -> None:
    record = {"checksum": gads.canonical_checksum("0000000000", ops, False), "customer_id": "0000000000"}
    gads.checksum_sidecar_path(ops_path).write_text(json.dumps(record), encoding="utf-8")


def fake_secret() -> str:
    return "token " + "ya29." + "A" * 40


class BriefTests(unittest.TestCase):
    def all_briefs(self, ws: Path) -> dict[str, str]:
        with installed(["claude", "codex"]):
            for lane in triad_router.LANE_ORDER:
                for extra in ([], ["--review"]):
                    call(["handoff", "--workspace", str(ws), "--lane", lane, *extra])
        return {p.name: p.read_text(encoding="utf-8") for p in sorted((ws / "briefs").glob("*.md"))}

    def test_briefs_use_absolute_paths_and_never_tell_the_model_to_apply(self) -> None:
        bare = re.compile(r"(?<![/\w])(gads|conversions|research_vault|gsuite_telemetry)\.py")
        gads_path = str(triad_router.SCRIPT_DIR / "gads.py")
        with tempfile.TemporaryDirectory() as tmp:
            briefs = self.all_briefs(multi_ws(tmp))
        self.assertEqual(len(briefs), 6)
        safety = triad_router.safety_rules()[1]
        for name, text in briefs.items():
            self.assertIn(gads_path, text, name)
            self.assertIsNone(bare.search(text), name)
            self.assertIn(safety, text, name)
            rest = text.replace(safety, "")
            self.assertNotIn("validateOnly", rest, name)
            self.assertNotIn("--apply", rest, name)

    def test_manifest_gate_rules_use_absolute_paths(self) -> None:
        bare = re.compile(r"(?<![/\w])(gads|conversions|research_vault|gsuite_telemetry)\.py")
        with tempfile.TemporaryDirectory() as tmp:
            manifest = triad_router.load_manifest(multi_ws(tmp)) or {}
        rules = " ".join(g["rule"] for g in manifest["gates"])
        self.assertIn(str(triad_router.SCRIPT_DIR / "research_vault.py"), rules)
        self.assertIsNone(bare.search(rules))
        self.assertNotIn("validateOnly", rules)
        self.assertNotIn("--apply", rules)
        self.assertIsNone(bare.search(json.dumps(manifest["lanes"])))
        self.assertNotIn("validateOnly", json.dumps(manifest["lanes"]))

    def test_checksum_hint_uses_absolute_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ops_path = Path(tmp) / "03-mutate-operations.json"
            ops_path.write_text("[]", encoding="utf-8")
            errors = triad_router.check_validated_checksum(ops_path, [])
        self.assertIn(str(triad_router.SCRIPT_DIR / "gads.py"), errors[0])
        self.assertIn("(dry run)", errors[0])

    def test_review_brief_prefills_artifact_hash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = multi_ws(tmp)
            write_json(ws / "01-research-dossier.json", good_dossier())
            with installed(["claude", "codex"]):
                call(["handoff", "--workspace", str(ws), "--lane", "research", "--review"])
            text = (ws / "briefs" / "research-review.md").read_text(encoding="utf-8")
            digest = triad_router.sha256_file(ws / "01-research-dossier.json")
        self.assertIn(f'"artifact_sha256": "{digest}"', text)
        self.assertIn("Copy artifact_sha256 exactly as given", text)


class ChildEnvTests(unittest.TestCase):
    def test_run_model_strips_credentials_and_keeps_path(self) -> None:
        env = {
            "GOOGLE_ADS_DEVELOPER_TOKEN": "x",
            "GOOGLE_ADS_CLIENT_SECRET": "x",
            "GOOGLE_ADS_PHONE_COUNTRY_CODE": "1",
            "GOOGLE_ADS_DEFAULT_GEO": "2840",
            "GOOGLE_ADS_DEFAULT_LANGUAGE": "1000",
            "GOOGLE_APPLICATION_CREDENTIALS": "/nowhere.json",
            "PATH": "/usr/bin",
        }
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, env):
            with mock.patch.object(triad_router.subprocess, "run") as run:
                run.return_value = subprocess.CompletedProcess(["m"], 0, stdout="", stderr="")
                triad_router.run_model(["m"], Path(tmp), 5, Path(tmp) / "log.txt")
            passed = run.call_args.kwargs["env"]
        self.assertNotIn("GOOGLE_ADS_DEVELOPER_TOKEN", passed)
        self.assertNotIn("GOOGLE_ADS_CLIENT_SECRET", passed)
        self.assertNotIn("GOOGLE_APPLICATION_CREDENTIALS", passed)
        self.assertEqual(passed["GOOGLE_ADS_PHONE_COUNTRY_CODE"], "1")
        self.assertEqual(passed["GOOGLE_ADS_DEFAULT_GEO"], "2840")
        self.assertEqual(passed["GOOGLE_ADS_DEFAULT_LANGUAGE"], "1000")
        self.assertEqual(passed["PATH"], "/usr/bin")

    def test_detect_models_passes_the_filtered_env(self) -> None:
        with (
            mock.patch.dict(os.environ, {"GOOGLE_ADS_DEVELOPER_TOKEN": "x", "PATH": "/usr/bin"}),
            mock.patch.object(triad_router.shutil, "which", fake_which(["claude"])),
            mock.patch.object(triad_router.subprocess, "run") as run,
        ):
            run.return_value = subprocess.CompletedProcess(["claude"], 0, stdout="1.0", stderr="")
            triad_router.detect_models(None)
        self.assertNotIn("GOOGLE_ADS_DEVELOPER_TOKEN", run.call_args.kwargs["env"])


class BudgetTests(unittest.TestCase):
    def test_no_budget_is_null_and_briefs_never_say_budget(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = multi_ws(tmp)
            manifest = triad_router.load_manifest(ws) or {}
            self.assertIsNone(manifest["monthly_budget"])
            self.assertNotIn("monthly_budget_" + "usd", manifest)
            with installed(["claude", "codex"]):
                for lane in triad_router.LANE_ORDER:
                    for extra in ([], ["--review"]):
                        call(["handoff", "--workspace", str(ws), "--lane", lane, *extra])
            for path in (ws / "briefs").glob("*.md"):
                self.assertNotIn("budget", path.read_text(encoding="utf-8").lower(), path.name)

    def test_budget_with_currency_is_recorded_and_in_every_brief(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "w"
            rc, _, _ = plan(ws, ["claude", "codex"], "--base", "claude", "--budget", "1500", "--currency", "EUR")
            self.assertEqual(rc, 0)
            manifest = triad_router.load_manifest(ws) or {}
            self.assertEqual(manifest["monthly_budget"], {"amount": 1500.0, "currency": "EUR"})
            with installed(["claude", "codex"]):
                for lane in triad_router.LANE_ORDER:
                    call(["handoff", "--workspace", str(ws), "--lane", lane])
            for path in (ws / "briefs").glob("*.md"):
                text = path.read_text(encoding="utf-8")
                self.assertIn("\nm\nMonthly budget: 1500 EUR\n", text, path.name)

    def test_budget_amount_text_keeps_real_decimals(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "w"
            plan(ws, ["claude", "codex"], "--base", "claude", "--budget", "1250.5", "--currency", "GBP")
            with installed(["claude", "codex"]):
                call(["handoff", "--workspace", str(ws), "--lane", "research"])
            self.assertIn("Monthly budget: 1250.5 GBP", (ws / "briefs" / "research.md").read_text(encoding="utf-8"))

    def test_invalid_budget_forms_exit_2_and_write_nothing(self) -> None:
        cases = [
            ["--budget", "1500"],
            ["--currency", "EUR"],
            ["--budget", "1500", "--currency", "eur"],
            ["--budget", "1500", "--currency", "EURO"],
            ["--budget", "0", "--currency", "EUR"],
            ["--budget", "-5", "--currency", "EUR"],
            ["--budget", "nan", "--currency", "EUR"],
            ["--budget", "inf", "--currency", "EUR"],
        ]
        for extra in cases:
            with tempfile.TemporaryDirectory() as tmp:
                ws = Path(tmp) / "w"
                rc, _, err = plan(ws, ["claude", "codex"], "--base", "claude", *extra)
                self.assertEqual(rc, 2, extra)
                self.assertTrue(err.strip(), extra)
                self.assertFalse(ws.exists(), extra)

    def test_no_usd_key_remains_in_the_router(self) -> None:
        self.assertNotIn("monthly_budget_" + "usd", (SCRIPTS_DIR / "triad_router.py").read_text(encoding="utf-8"))


class ResearchGateTests(unittest.TestCase):
    def run_gate(self, dossier: Any) -> tuple[int, dict[str, Any]]:
        with tempfile.TemporaryDirectory() as tmp:
            ws = solo_ws(tmp)
            write_json(ws / "01-research-dossier.json", dossier)
            return verify(ws, "research")

    def test_complete_dossier_passes(self) -> None:
        rc, data = self.run_gate(good_dossier())
        self.assertEqual((rc, data["errors"]), (0, []))

    def test_quotes_may_be_objects(self) -> None:
        dossier = good_dossier()
        dossier["human_voc_quotes"] = [{"quote": "a"}, {"excerpt": "b"}, "c"]
        rc, data = self.run_gate(dossier)
        self.assertEqual((rc, data["errors"]), (0, []))

    def test_shape_only_entries_fail(self) -> None:
        for bad in ([{}, {}], ["", ""], ["   ", "   "], "two", {"a": 1, "b": 2}, [1, 2]):
            dossier = good_dossier()
            dossier["competitor_ads_analyzed"] = bad
            rc, data = self.run_gate(dossier)
            self.assertEqual(rc, 3, bad)
            self.assertTrue(any("competitor_ads_analyzed" in e for e in data["errors"]), bad)

    def test_missing_improved_angle_and_string_hooks_fail(self) -> None:
        missing = competitor("a")
        del missing["improved_angle"]
        hooks = competitor("b")
        hooks["longest_running_hooks"] = "hook"
        dossier = good_dossier()
        dossier["competitor_ads_analyzed"] = [missing, hooks, competitor("c")]
        rc, data = self.run_gate(dossier)
        self.assertEqual(rc, 3)
        message = " ".join(data["errors"])
        self.assertIn("has 1 valid entries", message)
        self.assertIn("entry 1 lacks improved_angle", message)
        self.assertIn("entry 2 lacks longest_running_hooks", message)

    def test_reasons_are_capped_at_five(self) -> None:
        dossier = good_dossier()
        dossier["competitor_ads_analyzed"] = [{}] * 9
        _, data = self.run_gate(dossier)
        self.assertNotIn("entry 6", " ".join(data["errors"]))
        self.assertIn("entry 5", " ".join(data["errors"]))

    def test_quotes_that_are_not_real_fail(self) -> None:
        for bad in ("three quotes", {"q": 1}, ["a", "", "  "], [{"quote": ""}, {}, 5], ["a", "b"]):
            dossier = good_dossier()
            dossier["human_voc_quotes"] = bad
            rc, data = self.run_gate(dossier)
            self.assertEqual(rc, 3, bad)
            self.assertTrue(any("human_voc_quotes" in e for e in data["errors"]), bad)

    def test_malformed_dossier_is_an_error_not_a_traceback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = solo_ws(tmp)
            (ws / "01-research-dossier.json").write_text("{not json", encoding="utf-8")
            rc, data = verify(ws, "research")
            self.assertEqual(rc, 3)
            self.assertTrue(any("01-research-dossier.json" in e and "not valid JSON" in e for e in data["errors"]))
            write_json(ws / "01-research-dossier.json", [])
            rc, data = verify(ws, "research")
            self.assertEqual(rc, 3)
            self.assertTrue(any("must be a JSON object" in e for e in data["errors"]))


class SurfaceGateTests(unittest.TestCase):
    def run_gate(self, surface: Any) -> tuple[int, dict[str, Any]]:
        with tempfile.TemporaryDirectory() as tmp:
            ws = solo_ws(tmp)
            write_json(ws / "02-conversion-surface-manifest.json", surface)
            return verify(ws, "surface")

    def test_boolean_true_passes(self) -> None:
        rc, data = self.run_gate(good_surface())
        self.assertEqual((rc, data["errors"]), (0, []))

    def test_alias_key_passes_with_boolean_true(self) -> None:
        surface = good_surface()
        del surface[triad_router.EXIT_KEY]
        surface[triad_router.EXIT_KEY_ALIAS] = True
        rc, data = self.run_gate(surface)
        self.assertEqual((rc, data["errors"]), (0, []))

    def test_current_key_false_beats_alias_true(self) -> None:
        surface = good_surface()
        surface[triad_router.EXIT_KEY] = False
        surface[triad_router.EXIT_KEY_ALIAS] = True
        rc, data = self.run_gate(surface)
        self.assertEqual(rc, 3)
        self.assertTrue(any("boolean true" in e for e in data["errors"]))

    def test_current_key_true_beats_alias_false(self) -> None:
        surface = good_surface()
        surface[triad_router.EXIT_KEY_ALIAS] = False
        rc, data = self.run_gate(surface)
        self.assertEqual((rc, data["errors"]), (0, []))

    def test_non_boolean_exit_flag_fails(self) -> None:
        for bad in ("false", "true", 1, None, False):
            surface = good_surface()
            surface[triad_router.EXIT_KEY] = bad
            rc, data = self.run_gate(surface)
            self.assertEqual(rc, 3, bad)
            self.assertTrue(any("boolean true" in e for e in data["errors"]), bad)

    def test_missing_exit_flag_fails(self) -> None:
        surface = good_surface()
        del surface[triad_router.EXIT_KEY]
        rc, data = self.run_gate(surface)
        self.assertEqual(rc, 3)
        self.assertTrue(any("boolean true" in e for e in data["errors"]))

    def test_bad_landing_urls_fail(self) -> None:
        for bad in ("https://example.com/", [""], [], ["https://a.example.org", 3], None):
            surface = good_surface()
            surface["landing_urls"] = bad
            rc, data = self.run_gate(surface)
            self.assertEqual(rc, 3, bad)
            self.assertTrue(any("landing_urls" in e for e in data["errors"]), bad)

    def test_call_forwarding_must_be_boolean_when_present(self) -> None:
        surface = good_surface()
        surface["website_call_forwarding_configured"] = "yes"
        rc, data = self.run_gate(surface)
        self.assertEqual(rc, 3)
        self.assertTrue(any("website_call_forwarding_configured" in e for e in data["errors"]))
        del surface["website_call_forwarding_configured"]
        rc, _ = self.run_gate(surface)
        self.assertEqual(rc, 0)

    def test_malformed_surface_is_an_error_not_a_traceback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = solo_ws(tmp)
            (ws / "02-conversion-surface-manifest.json").write_text("nope", encoding="utf-8")
            rc, data = verify(ws, "surface")
            self.assertEqual(rc, 3)
            self.assertTrue(any("not valid JSON" in e for e in data["errors"]))
            write_json(ws / "02-conversion-surface-manifest.json", ["x"])
            rc, data = verify(ws, "surface")
            self.assertEqual(rc, 3)
            self.assertTrue(any("must be a JSON object" in e for e in data["errors"]))


class AdsGateTests(unittest.TestCase):
    def run_gate(
        self, ops: Any, surface: Any = "default", checksum: bool = True, raw_ops: str | None = None
    ) -> tuple[int, list[str]]:
        with tempfile.TemporaryDirectory() as tmp:
            ws = solo_ws(tmp)
            if surface == "default":
                surface = good_surface()
            surf_path = ws / "02-conversion-surface-manifest.json"
            if surface is None:
                surf_path.unlink()
            else:
                write_json(surf_path, surface)
            ops_path = ws / "03-mutate-operations.json"
            if raw_ops is not None:
                ops_path.write_text(raw_ops, encoding="utf-8")
            else:
                write_json(ops_path, ops)
                if checksum:
                    record_checksum(ops_path, ops)
            rc, data = verify(ws, "ads")
            return rc, data["errors"]

    def test_valid_create_passes(self) -> None:
        rc, errors = self.run_gate([create_op(rsa_ad(["https://www.example.org/lp"]))])
        self.assertEqual((rc, errors), (0, []))

    def test_rsa_without_final_urls_fails_with_its_own_message(self) -> None:
        _, errors = self.run_gate([create_op(rsa_ad(None))])
        self.assertIn("Op #0 RSA has no finalUrls.", errors)

    def test_router_invents_no_url(self) -> None:
        self.assertNotIn("example.com", (SCRIPTS_DIR / "triad_router.py").read_text(encoding="utf-8"))

    def test_unapproved_create_url_fails(self) -> None:
        rc, errors = self.run_gate([create_op(rsa_ad(["https://www.example.org/other"]))])
        self.assertEqual(rc, 3)
        self.assertTrue(any(e.startswith("UNVERIFIED URL: Op #0 points an RSA to") for e in errors))

    def test_missing_surface_manifest_fails_the_url_check(self) -> None:
        rc, errors = self.run_gate([create_op(rsa_ad(["https://www.example.org/lp"]))], surface=None)
        self.assertEqual(rc, 3)
        self.assertTrue(any("is missing or lists no landing_urls" in e for e in errors))

    def test_surface_without_landing_urls_fails_the_url_check(self) -> None:
        rc, errors = self.run_gate([create_op(rsa_ad(["https://www.example.org/lp"]))], surface={"landing_urls": []})
        self.assertEqual(rc, 3)
        self.assertTrue(any("is missing or lists no landing_urls" in e for e in errors))

    def test_mobile_urls_are_checked_too(self) -> None:
        ad = rsa_ad(["https://www.example.org/lp"])
        ad["finalMobileUrls"] = ["https://www.example.org/m-other"]
        _, errors = self.run_gate([create_op(ad)])
        self.assertTrue(any("m-other" in e for e in errors))

    def test_url_lists_must_be_lists_of_strings(self) -> None:
        ad = rsa_ad(["https://www.example.org/lp"])
        ad["finalMobileUrls"] = "https://www.example.org/lp"
        _, errors = self.run_gate([create_op(ad)])
        self.assertTrue(any("finalMobileUrls must be a list of strings" in e for e in errors))

    def test_ad_update_with_only_final_urls_is_checked(self) -> None:
        bad = [{"adOperation": {"update": {"resourceName": "customers/1/ads/2", "finalUrls": ["https://evil.test/"]}}}]
        rc, errors = self.run_gate(bad)
        self.assertEqual(rc, 3)
        self.assertTrue(
            any(e.startswith("UNVERIFIED URL: Op #0 updates an ad to 'https://evil.test/'") for e in errors)
        )
        good = [
            {
                "adOperation": {
                    "update": {"resourceName": "customers/1/ads/2", "finalUrls": ["https://www.example.org/lp"]}
                }
            }
        ]
        rc, errors = self.run_gate(good)
        self.assertEqual((rc, errors), (0, []))

    def test_ad_group_ad_update_is_not_inspected(self) -> None:
        ops = [
            {
                "adGroupAdOperation": {
                    "update": {"ad": {"resourceName": "customers/1/ads/2", "finalUrls": ["https://evil.test/"]}}
                }
            }
        ]
        rc, errors = self.run_gate(ops)
        self.assertEqual((rc, errors), (0, []))

    def test_rsa_lint_failures_are_reported(self) -> None:
        ad = rsa_ad(["https://www.example.org/lp"])
        ad["responsiveSearchAd"]["headlines"][0] = {"text": "Seamless Plumbing"}
        _, errors = self.run_gate([create_op(ad)])
        self.assertTrue(any("buzzword" in e for e in errors))

    def test_malformed_operations_are_errors_not_tracebacks(self) -> None:
        rc, errors = self.run_gate(None, raw_ops="{not json")
        self.assertEqual(rc, 3)
        self.assertTrue(any("03-mutate-operations.json is not valid JSON" in e for e in errors))
        rc, errors = self.run_gate({"a": 1})
        self.assertEqual(rc, 3)
        self.assertTrue(any("must be a JSON list" in e for e in errors))
        rc, errors = self.run_gate([1, "x"], checksum=False)
        self.assertEqual(rc, 3)
        self.assertTrue(any("Op #0 is not an object" in e for e in errors))

    def test_malformed_surface_does_not_crash_the_ads_gate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = solo_ws(tmp)
            (ws / "02-conversion-surface-manifest.json").write_text("{bad", encoding="utf-8")
            ops = [create_op(rsa_ad(["https://www.example.org/lp"]))]
            write_json(ws / "03-mutate-operations.json", ops)
            record_checksum(ws / "03-mutate-operations.json", ops)
            rc, data = verify(ws, "ads")
        self.assertEqual(rc, 3)
        self.assertTrue(any("is missing or lists no landing_urls" in e for e in data["errors"]))


class ReviewContentTests(unittest.TestCase):
    def setup(self, tmp: str) -> Path:
        ws = multi_ws(tmp)
        write_json(ws / "01-research-dossier.json", good_dossier())
        return ws

    def review(self, ws: Path, **overrides: Any) -> None:
        data = {
            "lane": "research",
            "author": "codex",
            "reviewer": "claude",
            "approved": True,
            "issues": [],
            "artifact_sha256": triad_router.sha256_file(ws / "01-research-dossier.json"),
        }
        data.update(overrides)
        (ws / "reviews").mkdir(exist_ok=True)
        write_json(ws / "reviews" / "research.json", data)

    def test_correct_review_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = self.setup(tmp)
            self.review(ws)
            rc, data = verify(ws, "research")
        self.assertEqual((rc, data["errors"]), (0, []))

    def test_approved_with_open_issues_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = self.setup(tmp)
            self.review(ws, issues=["x"])
            rc, data = verify(ws, "research")
        self.assertEqual(rc, 3)
        self.assertTrue(any("approved but lists 1 unresolved issue(s)" in e for e in data["errors"]))

    def test_issues_must_be_a_list(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = self.setup(tmp)
            self.review(ws, issues="none")
            rc, data = verify(ws, "research")
        self.assertEqual(rc, 3)
        self.assertTrue(any("`issues` must be a list" in e for e in data["errors"]))

    def test_unknown_unassigned_reviewer_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = self.setup(tmp)
            self.review(ws, reviewer="somebody")
            rc, _ = verify(ws, "research")
        self.assertEqual(rc, 3)

    def test_same_family_reviewer_fails_even_when_assigned(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = self.setup(tmp)
            manifest = triad_router.load_manifest(ws) or {}
            manifest["lane_assignments"]["research"].update({"author": "gemini", "reviewer": "agy"})
            triad_router.save_manifest(ws, manifest)
            self.review(ws, author="gemini", reviewer="agy")
            rc, _ = verify(ws, "research")
        self.assertEqual(rc, 3)

    def test_empty_names_fail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = self.setup(tmp)
            for overrides in ({"reviewer": ""}, {"author": ""}, {"reviewer": 5}, {"author": None}):
                self.review(ws, **overrides)
                rc, _ = verify(ws, "research")
                self.assertEqual(rc, 3, overrides)

    def test_missing_hash_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = self.setup(tmp)
            self.review(ws)
            path = ws / "reviews" / "research.json"
            data = json.loads(path.read_text(encoding="utf-8"))
            del data["artifact_sha256"]
            write_json(path, data)
            rc, result = verify(ws, "research")
        self.assertEqual(rc, 3)
        self.assertTrue(any("does not record artifact_sha256" in e for e in result["errors"]))

    def test_review_goes_stale_when_the_artifact_changes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = self.setup(tmp)
            self.review(ws)
            dossier = good_dossier()
            dossier["human_voc_quotes"].append("another")
            write_json(ws / "01-research-dossier.json", dossier)
            rc, data = verify(ws, "research")
        self.assertEqual(rc, 3)
        self.assertTrue(any("approved an earlier version of 01-research-dossier.json" in e for e in data["errors"]))

    def test_review_artifact_problem_requires_a_string_hash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "research.json"
            body = {"approved": True, "issues": [], "author": "codex", "reviewer": "claude"}
            write_json(path, body)
            self.assertIn("artifact_sha256", triad_router.artifact_problem(path, None, True) or "")
            write_json(path, {**body, "artifact_sha256": "abc"})
            self.assertIsNone(triad_router.artifact_problem(path, None, True))


class ManifestRecordTests(unittest.TestCase):
    def test_deleted_manifest_of_a_multi_workspace_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = multi_ws(tmp)
            write_json(ws / "01-research-dossier.json", good_dossier())
            (ws / triad_router.MANIFEST_NAME).unlink()
            rc, data = verify(ws, "research")
        self.assertEqual(rc, 3)
        self.assertIn(
            "This workspace was planned in multi mode but review-gates-manifest.json is missing.", data["errors"]
        )

    def test_garbage_manifest_fails_with_the_unreadable_message(self) -> None:
        for body in ("not json at all", "[1, 2]", ""):
            with tempfile.TemporaryDirectory() as tmp:
                ws = multi_ws(tmp)
                write_json(ws / "01-research-dossier.json", good_dossier())
                (ws / triad_router.MANIFEST_NAME).write_text(body, encoding="utf-8")
                rc, data = verify(ws, "research")
            self.assertEqual(rc, 3, body)
            self.assertIn("review-gates-manifest.json is unreadable or not a JSON object.", data["errors"], body)

    def test_manifest_edited_to_solo_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = multi_ws(tmp)
            write_json(ws / "01-research-dossier.json", good_dossier())
            manifest = triad_router.load_manifest(ws) or {}
            manifest["mode_resolved"] = manifest["execution_mode"] = "solo"
            triad_router.save_manifest(ws, manifest)
            rc, data = verify(ws, "research")
        self.assertEqual(rc, 3)
        self.assertIn(
            "review-gates-manifest.json says solo but this workspace was planned in multi mode.", data["errors"]
        )

    def test_replanning_a_multi_workspace_as_solo_exits_2_and_writes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = multi_ws(tmp)
            before = (ws / triad_router.MANIFEST_NAME).read_text(encoding="utf-8")
            rc, _, err = plan(ws, ["claude", "codex"], "--base", "claude", "--mode", "solo")
            after = (ws / triad_router.MANIFEST_NAME).read_text(encoding="utf-8")
        self.assertEqual(rc, 2)
        self.assertIn("this workspace was planned in multi mode; start a new workspace to work solo.", err)
        self.assertEqual(before, after)

    def test_workspace_without_a_record_is_judged_by_its_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = multi_ws(tmp)
            write_json(ws / "01-research-dossier.json", good_dossier())
            manifest = triad_router.load_manifest(ws) or {}
            manifest["mode_resolved"] = manifest["execution_mode"] = "solo"
            triad_router.save_manifest(ws, manifest)
            with (
                tempfile.TemporaryDirectory() as other,
                mock.patch.dict(os.environ, {"XDG_STATE_HOME": other, "HOME": other}),
            ):
                rc, out, _ = call(["verify-gate", "--workspace", str(ws), "--gate", "research"])
        self.assertEqual((rc, json.loads(out)["errors"]), (0, []))

    def test_record_is_written_outside_the_workspace_with_private_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as state:
            ws = Path(tmp) / "w"
            with installed(["claude", "codex"], {"XDG_STATE_HOME": state}):
                rc, _, _ = call(["plan", "--workspace", str(ws), "--mission", "m", "--base", "claude"])
            self.assertEqual(rc, 0)
            record_dir = Path(state) / "google-ads-skill"
            record = json.loads((record_dir / "review-gates-workspaces.json").read_text(encoding="utf-8"))
            self.assertEqual(record[str(ws.resolve())]["mode"], "multi")
            self.assertTrue(record[str(ws.resolve())]["recorded_at_utc"].endswith("Z"))
            self.assertEqual(stat.S_IMODE(record_dir.stat().st_mode), 0o700)
            self.assertEqual([p.name for p in record_dir.iterdir()], ["review-gates-workspaces.json"])

    def test_multi_plan_fails_when_the_record_cannot_be_written_but_solo_does_not(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as state:
            blocker = Path(state) / "blocker"
            blocker.write_text("file", encoding="utf-8")
            env = {"XDG_STATE_HOME": str(blocker)}
            with installed(["claude", "codex"], env):
                rc, _, err = call(["plan", "--workspace", str(Path(tmp) / "m"), "--mission", "m", "--base", "claude"])
                self.assertEqual(rc, 2)
                self.assertTrue(err.strip())
                rc, _, _ = call(
                    [
                        "plan",
                        "--workspace",
                        str(Path(tmp) / "s"),
                        "--mission",
                        "m",
                        "--base",
                        "claude",
                        "--mode",
                        "solo",
                    ]
                )
                self.assertEqual(rc, 0)

    def test_handoff_with_malformed_manifest_exits_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = multi_ws(tmp)
            (ws / triad_router.MANIFEST_NAME).write_text("garbage", encoding="utf-8")
            with installed(["claude", "codex"]):
                rc, _, err = call(["handoff", "--workspace", str(ws), "--lane", "research"])
            self.assertEqual(rc, 2)
            self.assertIn("unreadable or not a JSON object", err)
            (ws / triad_router.MANIFEST_NAME).unlink()
            with installed(["claude", "codex"]):
                rc, _, err = call(["handoff", "--workspace", str(ws), "--lane", "research"])
            self.assertEqual(rc, 2)
            self.assertIn("run `plan` first", err)


MALFORMED_MANIFEST_CASES: list[tuple[str, Any]] = [
    ("lane_assignments", ["x"]),
    ("lane_assignments", "research"),
    ("lane_assignments", None),
    ("lane_assignments", {"research": "codex"}),
    ("lane_assignments", {"research": ["codex"]}),
    ("lane_assignments", {"research": {"author": 5, "reviewer": "codex"}}),
    ("lane_assignments", {"research": {"author": ["claude"], "reviewer": None}}),
    ("gates", {"a": 1}),
    ("gates", ["research"]),
    ("gates", [{"producer": 3, "rule": "r"}]),
    ("gates", [{"producer": "research", "rule": ["r"]}]),
    ("mission", ["m"]),
    ("base_model", 4),
    ("mode_resolved", ["multi"]),
    ("execution_mode", {"a": 1}),
    ("monthly_budget", "100 EUR"),
    ("monthly_budget", {"amount": "x", "currency": "EUR"}),
    ("monthly_budget", {"amount": 5, "currency": "eur"}),
    ("monthly_budget", {"amount": 0, "currency": "EUR"}),
    ("monthly_budget", {"amount": True, "currency": "EUR"}),
    ("monthly_budget", {"amount": 5}),
    ("models_detected", ["claude"]),
    ("models_detected", {"claude": "yes"}),
    ("lane_status", ["x"]),
]


class ManifestShapeTests(unittest.TestCase):
    def build(self, tmp: str, field: str, value: Any) -> Path:
        ws = multi_ws(tmp)
        manifest = json.loads((ws / triad_router.MANIFEST_NAME).read_text(encoding="utf-8"))
        manifest[field] = value
        write_json(ws / triad_router.MANIFEST_NAME, manifest)
        return ws

    def test_verify_gate_reports_every_malformed_shape(self) -> None:
        for field, value in MALFORMED_MANIFEST_CASES:
            for gate in ("research", "surface", "ads", "all"):
                with self.subTest(field=field, value=value, gate=gate), tempfile.TemporaryDirectory() as tmp:
                    ws = self.build(tmp, field, value)
                    rc, data = verify(ws, gate)
                    self.assertEqual(rc, 3)
                    self.assertFalse(data["passed"])
                    self.assertTrue(any("review-gates-manifest.json" in e and field in e for e in data["errors"]))

    def test_handoff_reports_every_malformed_shape(self) -> None:
        for field, value in MALFORMED_MANIFEST_CASES:
            with self.subTest(field=field, value=value), tempfile.TemporaryDirectory() as tmp:
                ws = self.build(tmp, field, value)
                with installed(["claude", "codex"]):
                    rc, _, err = call(["handoff", "--workspace", str(ws), "--lane", "research"])
                self.assertEqual(rc, 2)
                self.assertIn("review-gates-manifest.json", err)
                self.assertNotIn("Traceback", err)

    def test_handoff_reports_a_missing_lane_or_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = self.build(tmp, "lane_assignments", {})
            with installed(["claude", "codex"]):
                rc, _, err = call(["handoff", "--workspace", str(ws), "--lane", "research"])
            self.assertEqual(rc, 2)
            self.assertIn("lane_assignments.research", err)
        with tempfile.TemporaryDirectory() as tmp:
            ws = self.build(tmp, "lane_assignments", {"research": {"author": "claude"}})
            with installed(["claude", "codex"]):
                rc, _, err = call(["handoff", "--workspace", str(ws), "--lane", "research"])
            self.assertEqual(rc, 2)
            self.assertIn("lane_assignments.research", err)

    def test_dry_run_accepts_models_detected_entries_without_available(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = self.build(tmp, "models_detected", {"claude": {}, "codex": {}})
            with installed(["claude", "codex"]):
                rc, _, err = call(["handoff", "--workspace", str(ws), "--lane", "research"])
        self.assertEqual(rc, 0)
        self.assertNotIn("Traceback", err)

    def test_a_planned_manifest_is_well_formed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = multi_ws(tmp)
            self.assertIsNotNone(triad_router.load_manifest(ws))
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "w"
            rc, _, _ = plan(ws, ["claude", "codex"], "--base", "claude", "--budget", "250", "--currency", "EUR")
            self.assertEqual(rc, 0)
            self.assertIsNotNone(triad_router.load_manifest(ws))


class Utf16TokenTests(unittest.TestCase):
    def write_utf16(self, ws: Path) -> None:
        (ws / "notes.txt").write_text(fake_secret(), encoding="utf-16")

    def test_plan_refuses_a_utf16_token(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "w"
            ws.mkdir()
            self.write_utf16(ws)
            rc, _, err = plan(ws, ["claude", "codex"], "--base", "claude")
            self.assertFalse((ws / triad_router.MANIFEST_NAME).exists())
        self.assertEqual(rc, 5)
        self.assertIn("PRE-FLIGHT BLOCKED: secret leak detected in workspace.", err)

    def test_verify_gate_fails_on_a_utf16_token(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = multi_ws(tmp)
            write_json(ws / "01-research-dossier.json", good_dossier())
            self.write_utf16(ws)
            rc, data = verify(ws, "research")
        self.assertEqual(rc, 3)
        self.assertTrue(any(e.startswith("SECRET_LEAK") and "notes.txt" in e for e in data["errors"]))

    def test_handoff_run_is_blocked_on_a_utf16_token(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = multi_ws(tmp)
            self.write_utf16(ws)
            with installed(["claude", "codex"]), mock.patch.object(triad_router.subprocess, "run") as run:
                rc, _, err = call(["handoff", "--workspace", str(ws), "--lane", "research", "--run"])
        self.assertEqual(rc, 5)
        run.assert_not_called()
        self.assertIn("HANDOFF BLOCKED", err)


class HandoffScanTests(unittest.TestCase):
    def test_run_is_blocked_when_the_workspace_holds_a_secret(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = multi_ws(tmp)
            (ws / "notes.txt").write_text(fake_secret(), encoding="utf-8")
            before = (ws / triad_router.MANIFEST_NAME).read_text(encoding="utf-8")
            with installed(["claude", "codex"]), mock.patch.object(triad_router.subprocess, "run") as run:
                rc, out, err = call(["handoff", "--workspace", str(ws), "--lane", "research", "--run"])
            after = (ws / triad_router.MANIFEST_NAME).read_text(encoding="utf-8")
        self.assertEqual(rc, 5)
        run.assert_not_called()
        self.assertIn("HANDOFF BLOCKED: secret leak detected in workspace.", err)
        self.assertRegex(err, r"SECRET_LEAK \[\w+\] .*notes\.txt:1")
        self.assertEqual(before, after)
        self.assertEqual(json.loads(after)["lane_status"], {})

    def test_dry_run_is_not_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = multi_ws(tmp)
            (ws / "notes.txt").write_text(fake_secret(), encoding="utf-8")
            with installed(["claude", "codex"]):
                rc, _, _ = call(["handoff", "--workspace", str(ws), "--lane", "research"])
        self.assertEqual(rc, 0)


class LintRsaInputTests(unittest.TestCase):
    def test_non_object_and_wrong_types_give_hard_errors(self) -> None:
        cases: list[tuple[Any, str]] = [
            ([], "RSA payload must be a JSON object"),
            ("x", "RSA payload must be a JSON object"),
            ({"headlines": "abc"}, "headlines must be a list"),
            ({"descriptions": {"a": 1}}, "descriptions must be a list"),
            ({"headlines": [1, 2]}, "headlines[0] is not text"),
            ({"headlines": [{"text": 5}]}, "headlines[0] is not text"),
            ({"descriptions": ["ok", None]}, "descriptions[1] is not text"),
        ]
        for payload, expected in cases:
            result = research_vault.lint_rsa_payload(payload)
            self.assertFalse(result["passed"], payload)
            self.assertIn(expected, result["hard_errors"], payload)

    def test_valid_input_still_lints(self) -> None:
        ad = rsa_ad(["https://www.example.org/lp"])["responsiveSearchAd"]
        result = research_vault.lint_rsa_payload({**ad, "finalUrls": ["https://www.example.org/lp"]})
        self.assertTrue(result["passed"], result["hard_errors"])

    def run_cli(self, text: str) -> tuple[int, str, str]:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "in.json"
            path.write_text(text, encoding="utf-8")
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = research_vault.main(["lint-rsa", str(path)])
        return rc, out.getvalue(), err.getvalue()

    def test_invalid_json_prints_a_failed_result(self) -> None:
        rc, out, _ = self.run_cli("{not json")
        self.assertEqual(rc, 1)
        result = json.loads(out)
        self.assertFalse(result["passed"])
        self.assertTrue(result["hard_errors"][0].startswith("input is not valid JSON"))

    def test_odd_payloads_never_traceback(self) -> None:
        for text in ('{"headlines": "abc"}', '{"headlines": [1, 2]}', "[]", '{"headlines": [], "descriptions": 3}'):
            rc, out, err = self.run_cli(text)
            self.assertEqual(rc, 1, text)
            self.assertNotIn("Traceback", out + err, text)


class SmallTruthTests(unittest.TestCase):
    def test_reference_lists_the_code_slop_words_in_order(self) -> None:
        text = (SCRIPTS_DIR.parent / "references" / "ad-library-and-human-copy.md").read_text(encoding="utf-8")
        line = next(ln for ln in text.splitlines() if ln.startswith("`research_vault.py lint-rsa` rejects"))
        listed = re.findall(r"`([^`]+)`", line.split(":", 1)[1])
        code_order = re.findall(r'^    "([^"]+)",$', _slop_block(), flags=re.M)
        self.assertEqual(listed, code_order)
        self.assertEqual(set(listed), research_vault.SLOP_WORDS)
        self.assertEqual(len(listed), 24)

    def test_self_improve_names_the_audit_check_by_id(self) -> None:
        text = (SCRIPTS_DIR / "self_improve.py").read_text(encoding="utf-8")
        self.assertIn("run_deep_audit check cpc_cap_starvation", text)
        self.assertNotIn("run_deep_audit check #4", text)


def _slop_block() -> str:
    source = (SCRIPTS_DIR / "research_vault.py").read_text(encoding="utf-8")
    return source.split("SLOP_WORDS = {", 1)[1].split("}", 1)[0]


if __name__ == "__main__":
    unittest.main()
