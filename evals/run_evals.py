#!/usr/bin/env python3
"""run_evals.py — Offline deterministic test & security suite for Ad Ex Machina.

Runs completely offline with zero third-party dependencies (Python 3.10+ stdlib `unittest`).
Verifies:
  1. Zero credential or PII leakage across the entire repository (`secret_guard.py`).
  2. Secret Guard detection accuracy (OAuth tokens, developer tokens, CIDs, git-inside blocks).
  3. Google Ads error classifier, rate-bucket math, and Enhanced Conversion SHA-256 normalization.
  4. Ad Library dossier builder & Human-First RSA Linter (catches slop, `!`, >30 chars, passes clean template).
  5. Anti-Model-Tampering Protocol (`triad_router.py`) blocking unverified destination URL tampering.
  6. Self-Improvement ledger PII scrubbing & synthesis (`self_improve.py`).
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

EVALS_DIR = Path(__file__).resolve().parent
REPO_ROOT = EVALS_DIR.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import gads  # noqa: E402
import gsuite_telemetry  # noqa: E402
import research_vault  # noqa: E402
import secret_guard  # noqa: E402
import self_improve  # noqa: E402
import triad_router  # noqa: E402


class AdExMachinaEvalSuite(unittest.TestCase):
    def test_repository_is_100_percent_clean_of_secrets(self) -> None:
        findings = secret_guard.scan_paths([REPO_ROOT], strict_cids=True)
        self.assertEqual(
            findings,
            [],
            f"Repository failed secret_guard scan: {findings}",
        )

    def test_secret_guard_catches_real_token_shapes(self) -> None:
        # Constructed dynamically so neither secret_guard nor GitHub Push Protection flags this test file
        sample = "\n".join(
            [
                "client_secret: " + "GOCSPX-" + "AbCdEfGhIjKlMnOpQrStUvWxYz12",
                "refresh_token: " + "1//" + "0gAbCdEfGhIjKlMnOpQrStUvWxYz0123456789AbCdEf",
                "developer_token: " + "aBcDeFgHiJkLmNoPqRsTuV",
                "account: " + "888" + "-777-6666",
                "contact: founder" + "@" + "realcompany.io",
            ]
        )
        hits = secret_guard.scan_text(sample, "synthetic_test")
        rules = {h.rule for h in hits}
        self.assertIn("google_oauth_client_secret", rules)
        self.assertIn("google_oauth_refresh_token", rules)
        self.assertIn("yaml_developer_token", rules)
        self.assertIn("live_customer_id_pattern", rules)
        self.assertIn("non_placeholder_email", rules)

    def test_secret_guard_blocks_credentials_inside_git_repo(self) -> None:
        fake_cred = REPO_ROOT / "templates" / "google-ads.yaml.example"
        ok, msg = secret_guard.ensure_outside_git(fake_cred)
        self.assertFalse(ok)
        self.assertIn("SECURITY BLOCK", msg)

    def test_gads_enhanced_conversion_normalization(self) -> None:
        gmail_addr = "  Jane.Doe+ads" + "@" + "Gmail.com "
        corp_addr = "Ops.Team" + "@" + "acme.example"
        self.assertEqual(gads.normalize_email_for_ec(gmail_addr), "janedoe" + "@" + "gmail.com")
        self.assertEqual(gads.normalize_email_for_ec(corp_addr), "ops.team" + "@" + "acme.example")
        self.assertEqual(gads.normalize_phone_e164("(415) 555-0199"), "+14155550199")
        self.assertEqual(gads.normalize_phone_e164("+44 20 7946 0958"), "+442079460958")

    def test_gads_error_classifier_distinguishes_transient_vs_permanent(self) -> None:
        # Permanent QUERY_ERROR must NOT be retried
        perm_payload = json.dumps(
            {
                "error": {
                    "message": "Invalid argument",
                    "details": [{"errors": [{"errorCode": {"queryError": "UNRECOGNIZED_FIELD"}, "message": "Bad field"}]}],
                }
            }
        )
        err_perm = gads._parse_google_ads_error(400, perm_payload, {})
        self.assertFalse(err_perm.retryable)

        # Daily quota ceiling (retryDelay > 120s) must fail fast instead of hanging
        daily_cap_payload = json.dumps(
            {
                "error": {
                    "message": "Quota exceeded",
                    "details": [
                        {"retryDelay": "3600s"},
                        {"errors": [{"errorCode": {"quotaError": "RESOURCE_EXHAUSTED"}, "message": "Too many ops"}]},
                    ],
                }
            }
        )
        err_daily = gads._parse_google_ads_error(429, daily_cap_payload, {})
        self.assertFalse(err_daily.retryable)
        self.assertEqual(err_daily.retry_after, 3600.0)

        # Short QPS burst (retryDelay = 4s) SHOULD retry
        burst_payload = json.dumps(
            {
                "error": {
                    "message": "Rate exceeded",
                    "details": [
                        {"retryDelay": "4s"},
                        {"errors": [{"errorCode": {"quotaError": "RESOURCE_EXHAUSTED"}, "message": "Burst QPS"}]},
                    ],
                }
            }
        )
        err_burst = gads._parse_google_ads_error(429, burst_payload, {})
        self.assertTrue(err_burst.retryable)
        self.assertEqual(err_burst.retry_after, 4.0)

    def test_atomic_template_rsa_passes_human_copy_linter(self) -> None:
        ops = json.loads((REPO_ROOT / "templates" / "atomic-campaign-build.example.json").read_text(encoding="utf-8"))
        ad_op = next(op["adGroupAdOperation"]["create"]["ad"] for op in ops if "adGroupAdOperation" in op)
        spec = dict(ad_op["responsiveSearchAd"])
        spec["finalUrls"] = ad_op["finalUrls"]
        res = research_vault.lint_rsa_payload(spec)
        self.assertTrue(res["passed"], f"Template RSA failed lint: {res}")
        self.assertGreaterEqual(res["human_conversion_score"], 90)

    def test_rsa_linter_rejects_slop_exclamations_and_overlength(self) -> None:
        bad_rsa = {
            "finalUrls": ["http://insecure.example.com"],
            "path1": "way-too-long-display-path",
            "headlines": [
                "Unlock Seamless Synergy!",
                "This Headline Is Way Over Thirty Characters Long",
                {"text": "Pinned Brand Only", "pinnedField": "HEADLINE_1"},
            ],
            "descriptions": [
                "Leverage our cutting-edge holistic paradigm today!!",
                "Valid second description with 5.0* across 200 reviews.",
            ],
        }
        res = research_vault.lint_rsa_payload(bad_rsa)
        self.assertFalse(res["passed"])
        joined = "\n".join(res["hard_errors"] + res["warnings"])
        self.assertIn("path1", joined)
        self.assertIn("https://", joined)
        self.assertIn("contains '!'", joined)
        self.assertIn("max 30", joined)
        self.assertIn("buzzword", joined)
        self.assertIn("HEADLINE_1", joined)

    def test_ad_library_dossier_generates_all_four_platforms(self) -> None:
        dossier = research_vault.build_ad_library_dossier("emergency plumber", ["rotorooter.com"], "US")
        self.assertIn("adstransparency.google.com", dossier["competitor_targets"][0]["google_ads_transparency_center"])
        self.assertIn("facebook.com/ads/library", dossier["competitor_targets"][0]["meta_ad_library"])
        self.assertIn("linkedin.com/ad-library", dossier["competitor_targets"][0]["linkedin_ad_library"])
        self.assertIn("tiktok.com", dossier["category_ad_libraries"]["tiktok_top_ads_inspiration"])

    def test_anti_model_tampering_router_blocks_unapproved_urls_and_passes_valid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "mission-01"
            rc = triad_router.main(["plan", "--workspace", str(ws), "--mission", "Test AMTP", "--mode", "solo"])
            self.assertEqual(rc, 0)

            # Populate valid research & conversion surface
            (ws / "01-research-dossier.json").write_text(
                json.dumps(
                    {
                        "vertical": "seo",
                        "competitor_ads_analyzed": [{"c": "a"}, {"c": "b"}],
                        "human_voc_quotes": ["q1", "q2", "q3"],
                    }
                ),
                encoding="utf-8",
            )
            (ws / "02-conversion-surface-manifest.json").write_text(
                json.dumps(
                    {
                        "landing_urls": ["https://www.example.com/lp/seo-services"],
                        "primary_web_conversion_label": "TEST_LABEL",
                        "website_call_forwarding_configured": True,
                        "pre_form_calendar_leaks_removed": True,
                    }
                ),
                encoding="utf-8",
            )

            # 1. Tampered mutation pointing to an unverified free-tool URL must FAIL Gate C
            tampered_ops = json.loads((REPO_ROOT / "templates" / "atomic-campaign-build.example.json").read_text(encoding="utf-8"))
            for op in tampered_ops:
                if "adGroupAdOperation" in op:
                    op["adGroupAdOperation"]["create"]["ad"]["finalUrls"] = ["https://www.example.com/free-untracked-tool"]
            (ws / "03-mutate-operations.json").write_text(json.dumps(tampered_ops), encoding="utf-8")
            self.assertEqual(triad_router.main(["verify-gate", "--workspace", str(ws), "--gate", "all"]), 3)

            # 2. Clean mutation pointing to approved conversion surface must PASS Gate C
            clean_ops = json.loads((REPO_ROOT / "templates" / "atomic-campaign-build.example.json").read_text(encoding="utf-8"))
            (ws / "03-mutate-operations.json").write_text(json.dumps(clean_ops), encoding="utf-8")
            self.assertEqual(triad_router.main(["verify-gate", "--workspace", str(ws), "--gate", "all"]), 0)

    def test_self_improve_scrubs_pii_and_synthesizes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "lessons.jsonl"
            synthetic_cid = "999" + "-888-7777"
            synthetic_email = "ops" + "@" + "clientdomain.io"
            rc = self_improve.main(
                [
                    "--ledger",
                    str(ledger),
                    "record",
                    "--category",
                    "search_term_leak",
                    "--observation",
                    f"Account {synthetic_cid} leaked clicks for {synthetic_email}",
                    "--evidence",
                    "customers/" + "9998887777 spent $42",
                    "--guardrail",
                    "Add negative keyword [free template]",
                ]
            )
            self.assertEqual(rc, 0)
            saved = ledger.read_text(encoding="utf-8")
            self.assertNotIn(synthetic_cid, saved)
            self.assertNotIn("9998887777", saved)
            self.assertNotIn("clientdomain.io", saved)
            self.assertEqual(self_improve.main(["--ledger", str(ledger), "synthesize"]), 0)

    def test_cli_guides_render_cleanly(self) -> None:
        self.assertEqual(gads.main(["onboarding"]), 0)
        self.assertEqual(gsuite_telemetry.main(["auth-guide"]), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
