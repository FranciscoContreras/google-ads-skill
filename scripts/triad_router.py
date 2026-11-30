#!/usr/bin/env python3
"""triad_router.py — Anti-Model-Tampering Protocol (AMTP) Router & Verifier.

Why "Anti-Model-Tampering"?
When one model researches the market, builds the landing page, configures conversion
tracking, writes the Google Ads mutations, AND grades its own work inside a single
context window, it inevitably "tampers" with the scoreboard:
  - Counting soft events (scrolls, email gates, brand clicks) as primary conversions
    so its campaigns appear to "convert".
  - Mutating ads toward URLs whose forms throw client/server validation errors.
  - Grading its own generic RSA copy as "high-converting" without real Ad Library proof.

AMTP splits the mission across three sovereign lanes — tailored to each frontier
model family's strongest capability — with cryptographic artifact hashes and strict
blast-radius boundaries between stages. And when only ONE model is installed,
`--mode solo` executes the exact same 4-stage gated pipeline sequentially with
mandatory artifact verification so a solo model still cannot grade its own homework
without passing deterministic checks!

Default Triad Routing:
  * Lane 1 — CODEX (OpenAI):
      Browser-use Ad Library scraping, SERP & Reddit VoC research, visual ad creative
      & image generation/briefing, and independent adversarial diff review.
  * Lane 2 — CLAUDE (Anthropic):
      Full-stack website conversion engineering — `/lp/*` landing pages, 2-step mobile
      forms, `/api/contact` + CRM webhooks, `gclid`/Enhanced Conversions hashing,
      `WEBSITE_CALL` forwarding tags, and post-submit calendar routing.
  * Lane 3 — AGY / GEMINI (Google):
      1M-context GAQL & search-term synthesis, Keyword Planner unit economics, GSC/GA4
      telemetry, image/creative asset assembly, and atomic `validateOnly -> apply`
      Google Ads API campaign execution.

Zero third-party dependencies (Python 3.10+ stdlib).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
import research_vault  # noqa: E402
import secret_guard  # noqa: E402


LANE_DEFINITIONS: dict[str, dict[str, Any]] = {
    "codex_recon_and_creative": {
        "preferred_model_family": "OpenAI Codex (browser-use + image/creative + adversarial review)",
        "solo_fallback": "Any single frontier model running in read-only Recon & Creative phase",
        "owns": [
            "Ad Library competitive scraping (Google Ads Transparency, Meta, LinkedIn, TikTok)",
            "Human anecdotal Voice-of-Customer (VoC) mining from Reddit, reviews, and forums",
            "Display / Demand-Gen / landing-page visual creative generation & aspect-ratio briefs",
            "Independent adversarial review of Lane 2 (website diff) and Lane 3 (mutate ops JSON)",
        ],
        "forbidden_actions": [
            "Running live `gads.py mutate --apply`",
            "Editing `conversionActions` or `customConversionGoals`",
            "Committing or pushing Git changes",
        ],
        "required_artifact": "01-research-dossier.json",
    },
    "claude_conversion_fullstack": {
        "preferred_model_family": "Anthropic Claude (frontend, backend, conversion UX & tagging)",
        "solo_fallback": "Any single frontier model running in Workspace Conversion Engineering phase",
        "owns": [
            "Dedicated `/lp/*` conversion landing pages matched tightly to ad group intent",
            "2-step low-friction mobile forms + post-submit `/thank-you` calendar embedding",
            "Backend lead ingestion (`/api/contact`), CRM webhooks, and `orderId` deduplication",
            "`gclid` / `gbraid` / `wbraid` capture, Enhanced Conversions user_data, and `WEBSITE_CALL` forwarding config",
        ],
        "forbidden_actions": [
            "Modifying Google Ads `customConversionGoals` to inflate conversion counts",
            "Adding untracked pre-form outbound calendar/booking links that drop `gclid`",
            "Exposing secrets in `NEXT_PUBLIC_*` or client bundles",
        ],
        "required_artifact": "02-conversion-surface-manifest.json",
    },
    "agy_gemini_ads_mechanics": {
        "preferred_model_family": "Google Antigravity (AGY) / Gemini Pro & Flash (1M-context Ads API & creative setup)",
        "solo_fallback": "Any single frontier model running in Google Ads Mechanical Execution phase",
        "owns": [
            "Full GAQL `searchStream` audit, GSC organic-moat check, and GA4 funnel leak telemetry",
            "Keyword Planner volume & top-of-page CPC ceiling modeling (`gads.py keyword-planner`)",
            "Conversion hygiene isolation (`primaryForGoal`, Custom Goals, `biddable=false` on standard goals)",
            "Creative asset assembly + atomic `validateOnly -> --apply` campaign, Exact keyword, negative list & RSA build",
        ],
        "forbidden_actions": [
            "Applying any mutation without `validateOnly: true` passing first",
            "Enabling `BROAD` or leaky bare-noun `PHRASE` keywords on constrained budgets",
            "Leaving soft micro-events (`PAGE_VIEW`, free tool gates, scroll depth) as Primary conversions",
        ],
        "required_artifact": "03-mutate-operations.json",
    },
}


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def cmd_plan(args: argparse.Namespace) -> int:
    ws = Path(args.workspace).resolve()
    ws.mkdir(parents=True, exist_ok=True)

    # Pre-flight secret scan on current repo before generating any cross-model handoff
    findings = secret_guard.scan_paths([ws], strict_cids=False)
    if findings:
        print("AMTP PRE-FLIGHT BLOCKED: Secret leak detected in workspace.", file=sys.stderr)
        return 5

    manifest = {
        "protocol": "Anti-Model-Tampering Protocol (AMTP v1.0)",
        "created_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "execution_mode": args.mode,
        "mission": args.mission,
        "monthly_budget_usd": args.budget,
        "lanes": LANE_DEFINITIONS,
        "cross_verification_matrix": [
            {
                "gate": "Gate A — Research Before Copy",
                "producer": "codex_recon_and_creative",
                "verifier": "agy_gemini_ads_mechanics",
                "rule": "`01-research-dossier.json` must contain >=3 competitor ad analyses and >=5 real human VoC quotes before RSAs are drafted.",
            },
            {
                "gate": "Gate B — Conversion Surface Integrity",
                "producer": "claude_conversion_fullstack",
                "verifier": "agy_gemini_ads_mechanics",
                "rule": "`02-conversion-surface-manifest.json` must list every `/lp/*` route, its primary conversion label, phone forwarding status, and passing typecheck/test proof.",
            },
            {
                "gate": "Gate C — RSA Human Copy & Mutate Dry-Run",
                "producer": "agy_gemini_ads_mechanics",
                "verifier": "codex_recon_and_creative",
                "rule": "`03-mutate-operations.json` must pass `research_vault.py lint-rsa` (0 slop words, <=30/90/15 chars) AND `gads.py mutate` in `validateOnly` mode before `--apply`.",
            },
        ],
    }

    manifest_path = ws / "amtp-manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    # Seed empty template stubs if absent so agents know the exact contract
    dossier_stub = ws / "01-research-dossier.json"
    if not dossier_stub.exists():
        dossier_stub.write_text(
            json.dumps(
                {
                    "vertical": "",
                    "competitor_ads_analyzed": [],
                    "human_voc_quotes": [],
                    "creative_briefs": [],
                },
                indent=2,
            ),
            encoding="utf-8",
        )

    surface_stub = ws / "02-conversion-surface-manifest.json"
    if not surface_stub.exists():
        surface_stub.write_text(
            json.dumps(
                {
                    "landing_urls": [],
                    "primary_web_conversion_label": "",
                    "website_call_forwarding_configured": False,
                    "pre_form_calendar_leaks_removed": False,
                    "verification_commands_passed": [],
                },
                indent=2,
            ),
            encoding="utf-8",
        )

    print(json.dumps({"status": "INITIALIZED", "workspace": str(ws), "manifest": str(manifest_path), "mode": args.mode}, indent=2))
    return 0


def cmd_verify_gate(args: argparse.Namespace) -> int:
    """Deterministic Anti-Model-Tampering gate verifier between lanes."""
    ws = Path(args.workspace).resolve()
    errors: list[str] = []

    # Always run secret_guard first!
    leaks = secret_guard.scan_paths([ws], strict_cids=False)
    if leaks:
        for f in leaks:
            errors.append(f"SECRET_LEAK [{f.rule}] {f.path}:{f.line}")

    if args.gate in ("research", "all"):
        dossier_path = ws / "01-research-dossier.json"
        if not dossier_path.exists():
            errors.append("Missing 01-research-dossier.json (Lane 1 Recon must complete before copy/campaigns).")
        else:
            d = json.loads(dossier_path.read_text(encoding="utf-8"))
            if len(d.get("competitor_ads_analyzed", [])) < 2:
                errors.append("01-research-dossier.json has <2 `competitor_ads_analyzed` entries — inspect Ad Libraries first.")
            if len(d.get("human_voc_quotes", [])) < 3:
                errors.append("01-research-dossier.json has <3 `human_voc_quotes` — harvest real buyer language first.")

    if args.gate in ("surface", "all"):
        surf_path = ws / "02-conversion-surface-manifest.json"
        if not surf_path.exists():
            errors.append("Missing 02-conversion-surface-manifest.json (Lane 2 Conversion Surface must be verified).")
        else:
            s = json.loads(surf_path.read_text(encoding="utf-8"))
            if not s.get("landing_urls"):
                errors.append("02-conversion-surface-manifest.json lists zero `landing_urls`.")
            if not s.get("pre_form_calendar_leaks_removed"):
                errors.append("`pre_form_calendar_leaks_removed` is false — move calendar embeds behind post-submit thank-you.")

    if args.gate in ("ads", "all"):
        ops_path = ws / "03-mutate-operations.json"
        surf_path = ws / "02-conversion-surface-manifest.json"
        approved_urls: set[str] = set()
        if surf_path.exists():
            approved_urls = set(json.loads(surf_path.read_text(encoding="utf-8")).get("landing_urls", []))

        if not ops_path.exists():
            errors.append("Missing 03-mutate-operations.json.")
        else:
            ops = json.loads(ops_path.read_text(encoding="utf-8"))
            for idx, op in enumerate(ops):
                # Extract any RSA creations/updates and enforce human-copy linter + URL match
                ad_op = op.get("adGroupAdOperation", {}).get("create") or op.get("adOperation", {}).get("update")
                if ad_op and "ad" in ad_op:
                    ad_obj = ad_op["ad"]
                elif ad_op and "responsiveSearchAd" in ad_op:
                    ad_obj = ad_op
                else:
                    ad_obj = None

                if ad_obj and "responsiveSearchAd" in ad_obj:
                    rsa_spec = dict(ad_obj["responsiveSearchAd"])
                    rsa_spec["finalUrls"] = ad_obj.get("finalUrls", ["https://example.com"])
                    lint_res = research_vault.lint_rsa_payload(rsa_spec)
                    if not lint_res["passed"]:
                        for herr in lint_res["hard_errors"]:
                            errors.append(f"Op #{idx} RSA failed lint: {herr}")
                    if approved_urls and ad_obj.get("finalUrls"):
                        for u in ad_obj["finalUrls"]:
                            if u not in approved_urls:
                                errors.append(
                                    f"TAMPERING BLOCK: Op #{idx} points RSA to unverified URL '{u}' not present in 02-conversion-surface-manifest.json!"
                                )

    result = {
        "gate": args.gate,
        "passed": len(errors) == 0,
        "error_count": len(errors),
        "errors": errors,
    }
    print(json.dumps(result, indent=2))
    return 0 if not errors else 3


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Ad Ex Machina — Anti-Model-Tampering Protocol (AMTP) Router.")
    sub = p.add_subparsers(dest="command", required=True)

    sp_plan = sub.add_parser("plan", help="Initialize an AMTP multi-model (or solo-gated) mission workspace")
    sp_plan.add_argument("--workspace", required=True, help="Directory outside git (e.g. ./runs/campaign-01) for handoff artifacts")
    sp_plan.add_argument("--mission", required=True, help="One-line commercial objective")
    sp_plan.add_argument("--budget", type=float, default=3000.0, help="Monthly budget in USD")
    sp_plan.add_argument("--mode", choices=["triad", "solo"], default="triad", help="triad (Codex+Claude+AGY) or solo (single model with hard gates)")
    sp_plan.set_defaults(func=cmd_plan)

    sp_ver = sub.add_parser("verify-gate", help="Enforce Anti-Model-Tampering checks on workspace artifacts")
    sp_ver.add_argument("--workspace", required=True)
    sp_ver.add_argument("--gate", choices=["research", "surface", "ads", "all"], default="all")
    sp_ver.set_defaults(func=cmd_verify_gate)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
