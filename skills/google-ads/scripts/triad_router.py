#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""triad_router.py - review gates between research, site work and ad changes.

When one model researches the market, builds the landing page, configures conversion
tracking, writes the Google Ads changes and grades its own work in a single context,
nothing independent checks the result. Common failures:
  - Soft events (scrolls, email gates, brand clicks) get counted as primary
    conversions, so campaigns look like they convert.
  - Ads get pointed at URLs whose forms throw validation errors.
  - The model grades its own generic ad copy as good without looking at real
    competitor ads.

This tool splits the work into three lanes with a written artifact handed from each
lane to the next, and deterministic gates (`verify-gate`) that check those artifacts:

  * Research          (e.g. Codex)                  -> 01-research-dossier.json
  * Site and tracking (e.g. Claude)                 -> 02-conversion-surface-manifest.json
  * Ads changes       (e.g. Gemini or Antigravity)  -> 03-mutate-operations.json

The models named are suggestions. With `--mode solo` (the default) one model works
through the same stages in order and must pass each gate before starting the next, so
it still cannot grade its own work without the deterministic checks.

Zero third-party dependencies (Python 3.11+ stdlib).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path
from typing import Any

if sys.version_info < (3, 11):  # noqa: UP036
    sys.exit(f"google-ads-skill needs Python 3.11+ (found {sys.version_info[0]}.{sys.version_info[1]}).")

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
import gads  # noqa: E402
import research_vault  # noqa: E402
import secret_guard  # noqa: E402

MANIFEST_NAME = "review-gates-manifest.json"
EXIT_KEY = "no_untracked_exits_before_conversion"
EXIT_KEY_ALIAS = "pre_form_calendar_leaks_removed"  # accepted for older workspaces

LANE_DEFINITIONS: dict[str, dict[str, Any]] = {
    "research": {
        "label": "Research",
        "suggested_model": "e.g. Codex (browser use, creative, independent review)",
        "solo_fallback": "Any single model going through the Research stage on its own",
        "owns": [
            "Ad library review (Google Ads Transparency Center, Meta, LinkedIn, TikTok)",
            "Voice-of-customer research from public forums and reviews",
            "Visual creative briefs for display, Demand Gen and landing pages",
            "Independent review of the site diff and of the mutate operations JSON",
        ],
        "forbidden_actions": [
            "Running live `gads.py mutate --apply`",
            "Editing conversion actions or custom conversion goals",
            "Committing or pushing Git changes",
        ],
        "required_artifact": "01-research-dossier.json",
    },
    "site_and_tracking": {
        "label": "Site and tracking",
        "suggested_model": "e.g. Claude (site code, forms, conversion tracking)",
        "solo_fallback": "Any single model going through the Site and tracking stage on its own",
        "owns": [
            "Landing pages matched to ad group intent",
            "Low-friction mobile lead forms and the post-conversion page",
            "Lead form endpoint, CRM webhooks and `orderId` deduplication",
            "`gclid` / `gbraid` / `wbraid` capture, Enhanced Conversions user data and call-forwarding tags",
        ],
        "forbidden_actions": [
            "Modifying Google Ads custom conversion goals to inflate conversion counts",
            "Adding outbound booking or scheduling links before the lead form that drop `gclid`",
            "Exposing secrets in client-side bundles",
        ],
        "required_artifact": "02-conversion-surface-manifest.json",
    },
    "ads_changes": {
        "label": "Ads changes",
        "suggested_model": "e.g. Gemini or Antigravity (large-context account analysis and Ads API changes)",
        "solo_fallback": "Any single model going through the Ads changes stage on its own",
        "owns": [
            "GAQL audit, Search Console organic check and GA4 funnel check",
            "Keyword Planner volume and top-of-page CPC modelling (`gads.py keyword-planner`)",
            "Conversion hygiene (`primaryForGoal`, custom goals, `biddable=false` on standard goals)",
            "Campaign, exact keyword, negative list and RSA build as `validateOnly` then `--apply`",
        ],
        "forbidden_actions": [
            "Applying any mutation without `validateOnly: true` passing first",
            "Enabling BROAD or bare-noun PHRASE keywords on constrained budgets",
            "Leaving soft micro-events (page views, free tool gates, scroll depth) as primary conversions",
        ],
        "required_artifact": "03-mutate-operations.json",
    },
}


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_validated_checksum(ops_path: Path, ops: Any) -> list[str]:
    """The ops file must still match the checksum `gads.py mutate` recorded when it last validated the file."""
    record_path = gads.checksum_sidecar_path(ops_path)
    hint = f"Run `gads.py mutate <CID> --ops-file {ops_path.name}` (validate only) and review the plan."
    if not record_path.exists():
        return [f"{ops_path.name} has no recorded validation ({record_path.name} is missing). {hint}"]
    try:
        record = json.loads(record_path.read_text(encoding="utf-8"))
        recorded = str(record["checksum"])
        now = gads.canonical_checksum(str(record["customer_id"]), ops, bool(record.get("partial_failure", False)))
    except (OSError, ValueError, KeyError, TypeError):
        return [f"{record_path.name} is unreadable or incomplete. {hint}"]
    if now != recorded:
        return [f"{ops_path.name} changed after it was validated (recorded {recorded[:12]}, now {now[:12]}). {hint}"]
    return []


def cmd_plan(args: argparse.Namespace) -> int:
    ws = Path(args.workspace).resolve()
    ws.mkdir(parents=True, exist_ok=True)

    # Pre-flight secret scan before generating any handoff between lanes
    findings = secret_guard.scan_paths([ws], strict_cids=False)
    if findings:
        print("PRE-FLIGHT BLOCKED: secret leak detected in workspace.", file=sys.stderr)
        return 5

    manifest = {
        "created_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "execution_mode": args.mode,
        "mission": args.mission,
        "monthly_budget_usd": args.budget,
        "lanes": LANE_DEFINITIONS,
        "gates": [
            {
                "gate": "Gate A: research before copy",
                "producer": "research",
                "verifier": "ads_changes",
                "rule": (
                    "`01-research-dossier.json` must contain at least 2 competitor ad analyses and at least 3 real "
                    "buyer quotes before RSAs are drafted."
                ),
            },
            {
                "gate": "Gate B: conversion surface",
                "producer": "site_and_tracking",
                "verifier": "ads_changes",
                "rule": (
                    f"`02-conversion-surface-manifest.json` must list every landing URL, its primary conversion "
                    f"label, call forwarding status and `{EXIT_KEY}: true`."
                ),
            },
            {
                "gate": "Gate C: RSA copy and mutate dry-run",
                "producer": "ads_changes",
                "verifier": "research",
                "rule": (
                    "`03-mutate-operations.json` must pass `research_vault.py lint-rsa` (no buzzwords, at most "
                    "30/90/15 characters) and `gads.py mutate` in `validateOnly` mode before `--apply`; the gate "
                    "also requires the file to still match the checksum recorded by that validation."
                ),
            },
        ],
    }

    manifest_path = ws / MANIFEST_NAME
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    # Seed empty stubs if absent so each lane knows the exact contract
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
                    EXIT_KEY: False,
                    "verification_commands_passed": [],
                },
                indent=2,
            ),
            encoding="utf-8",
        )

    print(
        json.dumps(
            {"status": "INITIALIZED", "workspace": str(ws), "manifest": str(manifest_path), "mode": args.mode}, indent=2
        )
    )
    return 0


def cmd_verify_gate(args: argparse.Namespace) -> int:
    """Deterministic gate verifier between lanes."""
    ws = Path(args.workspace).resolve()
    errors: list[str] = []

    # Always run secret_guard first
    leaks = secret_guard.scan_paths([ws], strict_cids=False)
    if leaks:
        for f in leaks:
            errors.append(f"SECRET_LEAK [{f.rule}] {f.path}:{f.line}")

    if args.gate in ("research", "all"):
        dossier_path = ws / "01-research-dossier.json"
        if not dossier_path.exists():
            errors.append(
                "Missing 01-research-dossier.json (the Research stage must complete before copy or campaigns)."
            )
        else:
            d = json.loads(dossier_path.read_text(encoding="utf-8"))
            if len(d.get("competitor_ads_analyzed", [])) < 2:
                errors.append("01-research-dossier.json needs at least 2 `competitor_ads_analyzed` entries.")
            if len(d.get("human_voc_quotes", [])) < 3:
                errors.append(
                    "01-research-dossier.json has fewer than 3 `human_voc_quotes`; collect real buyer language first."
                )

    if args.gate in ("surface", "all"):
        surf_path = ws / "02-conversion-surface-manifest.json"
        if not surf_path.exists():
            errors.append("Missing 02-conversion-surface-manifest.json (the conversion surface must be verified).")
        else:
            s = json.loads(surf_path.read_text(encoding="utf-8"))
            if not s.get("landing_urls"):
                errors.append("02-conversion-surface-manifest.json lists zero `landing_urls`.")
            if not (s.get(EXIT_KEY) or s.get(EXIT_KEY_ALIAS)):
                errors.append(
                    f"`{EXIT_KEY}` is false: move external booking or scheduling links behind the post-conversion page."
                )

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
            errors.extend(check_validated_checksum(ops_path, ops))
            for idx, op in enumerate(ops):
                # Extract any RSA creations/updates and enforce the copy linter + URL match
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
                                    f"UNVERIFIED URL: Op #{idx} points an RSA to '{u}', which is not in "
                                    f"02-conversion-surface-manifest.json."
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
    p = argparse.ArgumentParser(
        description="google-ads-skill: review gates between research, site work and ad changes."
    )
    sub = p.add_subparsers(dest="command", required=True)

    sp_plan = sub.add_parser("plan", help="Initialize a workspace with the three lanes and gate artifacts")
    sp_plan.add_argument(
        "--workspace", required=True, help="Directory outside git (e.g. ./runs/campaign-01) for handoff artifacts"
    )
    sp_plan.add_argument("--mission", required=True, help="One-line commercial objective")
    sp_plan.add_argument("--budget", type=float, default=3000.0, help="Monthly budget in USD")
    sp_plan.add_argument(
        "--mode",
        choices=["triad", "solo"],
        default="solo",
        help=(
            "solo (default): one model works through the stages and passes each gate; triad: a different model per lane"
        ),
    )
    sp_plan.set_defaults(func=cmd_plan)

    sp_ver = sub.add_parser("verify-gate", help="Check workspace artifacts against the gates")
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
