#!/usr/bin/env python3
"""gsuite_telemetry.py — Google Search Console (GSC) & GA4 Funnel Telemetry CLI.

Zero third-party dependencies (Python 3.10+ stdlib). Connects to:
  1. Google Search Console API (`webmasters/v3`) — detects organic rank/CTR moats
     so you NEVER waste paid budget on Brand Defense or queries you already dominate
     organically, and mines high-converting organic queries missing from Exact Match.
  2. Google Analytics 4 Admin & Data APIs (`v1beta`) — audits landing-page conversion
     leaks (`form_start` vs `form_submit` vs `form_error`, click-to-call drop-offs,
     and paid traffic leaking onto non-commercial free tools or blog posts).

Shares OAuth credentials with `gads.py` (`~/.google-ads.yaml` or `gcloud` ADC).
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, timedelta
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
import gads  # noqa: E402

GSC_BASE = "https://searchconsole.googleapis.com/webmasters/v3"
GA4_ADMIN_BASE = "https://analyticsadmin.googleapis.com/v1beta"
GA4_DATA_BASE = "https://analyticsdata.googleapis.com/v1beta"

GSUITE_ACCESS_GUIDE = """
================================================================================
GSC & GA4 API ACCESS + PERMISSION GRANTING PLAYBOOK
================================================================================

1. ENABLE APIS IN YOUR GOOGLE CLOUD PROJECT
   Enable these three APIs alongside the Google Ads API:
     gcloud services enable \\
       searchconsole.googleapis.com \\
       analyticsadmin.googleapis.com \\
       analyticsdata.googleapis.com

2. GRANT PROPERTY ACCESS TO YOUR OAUTH / SERVICE IDENTITY
   - Google Search Console (https://search.google.com/search-console):
       Settings -> Users and permissions -> Add user -> grant "Full" or "Restricted"
       permission on `sc-domain:yourdomain.com` to the Google user (or service account
       email) you authenticate with.
   - Google Analytics 4 (https://analytics.google.com):
       Admin (gear icon) -> Property -> Property access management -> `+` -> Add users
       -> grant "Viewer" (for funnel audits) or "Editor" (to register custom dimensions
       or key events).

3. MINT UNIFIED OAUTH CREDENTIALS (ONE LOGIN FOR ADS + GSC + GA4)
     gcloud auth application-default login \\
       --scopes=https://www.googleapis.com/auth/adwords,https://www.googleapis.com/auth/webmasters.readonly,https://www.googleapis.com/auth/analytics.readonly,https://www.googleapis.com/auth/cloud-platform

   NOTE: If `gcloud` prompts for a quota project on GA4/GSC calls, set:
     gcloud auth application-default set-quota-project YOUR_GCP_PROJECT_ID
================================================================================
""".strip()


def _rest_json(
    token: str,
    url: str,
    body: dict[str, Any] | None = None,
    *,
    method: str = "GET",
    quota_project: str | None = None,
) -> Any:
    gads.acquire_rate_slot("general")
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    if quota_project:
        headers["x-goog-user-project"] = quota_project
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        raise gads.ApiError(exc.code, err_body[:600]) from None


def _token_and_project(config_path: str) -> tuple[str, str | None]:
    # Support ADC even before ~/.google-ads.yaml exists when auditing GSC/GA4 first
    cfg: dict[str, str] = {}
    p = Path(config_path)
    if p.exists():
        cfg = gads.load_config(p)
    token = gads.mint_access_token(cfg)
    quota_proj = cfg.get("quota_project_id")
    if not quota_proj and gads.ADC_PATH.exists():
        try:
            quota_proj = json.loads(gads.ADC_PATH.read_text(encoding="utf-8")).get("quota_project_id")
        except (OSError, json.JSONDecodeError):
            quota_proj = None
    return token, quota_proj


# ---------------------------------------------------------------- Search Console


def cmd_gsc_sites(args: argparse.Namespace) -> int:
    token, qproj = _token_and_project(args.config)
    res = _rest_json(token, f"{GSC_BASE}/sites", method="GET", quota_project=qproj)
    print(json.dumps(res.get("siteEntry", []), indent=2))
    return 0


def cmd_gsc_organic_moat(args: argparse.Namespace) -> int:
    """Identify queries you already dominate organically vs paid expansion opportunities."""
    token, qproj = _token_and_project(args.config)
    end = date.today() - timedelta(days=3)
    start = end - timedelta(days=max(7, args.days))
    encoded_site = urllib.parse.quote(args.site, safe="")
    body = {
        "startDate": start.isoformat(),
        "endDate": end.isoformat(),
        "dimensions": ["query"],
        "rowLimit": min(max(10, args.limit), 5000),
    }
    res = _rest_json(
        token,
        f"{GSC_BASE}/sites/{encoded_site}/searchAnalytics/query",
        body,
        method="POST",
        quota_project=qproj,
    )
    moat_queries: list[dict[str, Any]] = []
    expansion_candidates: list[dict[str, Any]] = []

    for row in res.get("rows", []):
        query = row["keys"][0]
        clicks = int(row.get("clicks", 0))
        impressions = int(row.get("impressions", 0))
        ctr = float(row.get("ctr", 0.0))
        pos = float(row.get("position", 99.0))
        entry = {
            "query": query,
            "clicks": clicks,
            "impressions": impressions,
            "ctr_pct": round(ctr * 100, 2),
            "avg_position": round(pos, 2),
        }
        # Organic Moat: Rank <= 2.2 and CTR >= 18% -> paid ads risk cannibalizing free organic clicks!
        if pos <= 2.2 and ctr >= 0.18 and clicks >= 5:
            entry["recommendation"] = "DO_NOT_BID_BRAND_OR_MOAT (Organic already captures clicks for free)"
            moat_queries.append(entry)
        # Expansion Candidate: High impressions on commercial positions 3.5..15 where organic loses top fold
        elif 3.5 <= pos <= 18.0 and impressions >= 30:
            entry["recommendation"] = "TEST_EXACT_MATCH_PAID (High search demand where organic misses top slot)"
            expansion_candidates.append(entry)

    print(
        json.dumps(
            {
                "site": args.site,
                "window": f"{start.isoformat()}..{end.isoformat()}",
                "organic_moat_do_not_cannibalize": moat_queries[:50],
                "paid_exact_expansion_candidates": expansion_candidates[:50],
            },
            indent=2,
        )
    )
    return 0


# ---------------------------------------------------------------- GA4 Admin & Funnel Audit


def cmd_ga4_properties(args: argparse.Namespace) -> int:
    token, qproj = _token_and_project(args.config)
    res = _rest_json(token, f"{GA4_ADMIN_BASE}/accountSummaries?pageSize=200", method="GET", quota_project=qproj)
    summaries: list[dict[str, str]] = []
    for acct in res.get("accountSummaries", []):
        for prop in acct.get("propertySummaries", []):
            summaries.append(
                {
                    "account": acct.get("displayName", ""),
                    "property_id": prop.get("property", "").replace("properties/", ""),
                    "property_name": prop.get("displayName", ""),
                }
            )
    print(json.dumps(summaries, indent=2))
    return 0


def cmd_ga4_funnel(args: argparse.Namespace) -> int:
    """Audit Paid vs Organic channel conversion rates AND landing-page form_error/leak bottlenecks."""
    token, qproj = _token_and_project(args.config)
    prop_id = gads.digits(args.property)

    channels_res = _rest_json(
        token,
        f"{GA4_DATA_BASE}/properties/{prop_id}:runReport",
        {
            "dateRanges": [{"startDate": f"{args.days}daysAgo", "endDate": "today"}],
            "dimensions": [{"name": "sessionDefaultChannelGroup"}],
            "metrics": [{"name": "sessions"}, {"name": "engagedSessions"}, {"name": "keyEvents"}],
        },
        method="POST",
        quota_project=qproj,
    )

    events_res = _rest_json(
        token,
        f"{GA4_DATA_BASE}/properties/{prop_id}:runReport",
        {
            "dateRanges": [{"startDate": f"{args.days}daysAgo", "endDate": "today"}],
            "dimensions": [{"name": "pagePath"}, {"name": "eventName"}],
            "dimensionFilter": {
                "andGroup": {
                    "expressions": [
                        {
                            "filter": {
                                "fieldName": "sessionDefaultChannelGroup",
                                "stringFilter": {"matchType": "EXACT", "value": "Paid Search"},
                            }
                        },
                        {
                            "filter": {
                                "fieldName": "eventName",
                                "inListFilter": {
                                    "values": [
                                        "session_start",
                                        "form_start",
                                        "form_submit",
                                        "generate_lead",
                                        "form_error",
                                        "phone_call_click",
                                        "booking_calendar_click",
                                    ]
                                },
                            }
                        },
                    ]
                }
            },
            "metrics": [{"name": "eventCount"}, {"name": "totalUsers"}],
            "limit": 500,
        },
        method="POST",
        quota_project=qproj,
    )

    channel_rows = []
    for row in channels_res.get("rows", []):
        ch = row["dimensionValues"][0]["value"]
        sess = int(row["metricValues"][0]["value"])
        eng = int(row["metricValues"][1]["value"])
        ke = float(row["metricValues"][2]["value"])
        channel_rows.append(
            {
                "channel": ch,
                "sessions": sess,
                "engaged_sessions": eng,
                "key_events": ke,
                "key_event_rate_pct": round((ke / sess) * 100, 2) if sess else 0.0,
            }
        )

    by_page: dict[str, dict[str, int]] = {}
    for row in events_res.get("rows", []):
        path = row["dimensionValues"][0]["value"]
        ev = row["dimensionValues"][1]["value"]
        users = int(row["metricValues"][1]["value"])
        by_page.setdefault(path, {})[ev] = users

    leaks: list[dict[str, Any]] = []
    for path, evs in sorted(by_page.items(), key=lambda kv: kv[1].get("session_start", 0), reverse=True):
        starts = evs.get("form_start", 0)
        submits = max(evs.get("form_submit", 0), evs.get("generate_lead", 0))
        errors = evs.get("form_error", 0)
        cal_exits = evs.get("booking_calendar_click", 0)
        sessions = evs.get("session_start", 0)

        flags: list[str] = []
        if starts >= 5 and submits == 0:
            flags.append("ZERO_SUBMIT_FORM_FRICTION (Users start form but 0 complete — switch to 2-step progressive form)")
        if errors >= 2 and starts > 0 and (errors / max(1, starts)) >= 0.15:
            flags.append("HIGH_FORM_VALIDATION_ERROR_RATE (Inspect client/server validation on this route)")
        if cal_exits > submits and cal_exits >= 2:
            flags.append("UNTRACKED_CALENDAR_EXIT_LEAK (Move calendar embed behind /thank-you post-submit redirect)")
        if sessions >= 10 and any(tok in path.lower() for tok in ("/blog", "/free-", "/tool", "/calculator", "/glossary")):
            flags.append("NON_BUYER_SURFACE_LEAK (Paid Search clicks landing on free tool or informational content)")

        leaks.append({"page_path": path, "paid_search_users_by_event": evs, "diagnostic_flags": flags})

    print(
        json.dumps(
            {
                "property_id": prop_id,
                "window_days": args.days,
                "channel_comparison": channel_rows,
                "paid_search_landing_diagnostics": leaks,
            },
            indent=2,
        )
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Ad Ex Machina — Search Console & GA4 Funnel Telemetry CLI.")
    p.add_argument("--config", default=str(gads.DEFAULT_CONFIG_PATH))
    sub = p.add_subparsers(dest="command", required=True)

    sp_guide = sub.add_parser("auth-guide", help="Show how to grant & connect GSC and GA4 API access")
    sp_guide.set_defaults(func=lambda _a: (print(GSUITE_ACCESS_GUIDE), 0)[1])

    sp_sites = sub.add_parser("gsc-sites", help="List accessible Google Search Console properties")
    sp_sites.set_defaults(func=cmd_gsc_sites)

    sp_moat = sub.add_parser("gsc-organic-moat", help="Find organic rank moats (avoid paid cannibalization) & paid Exact gaps")
    sp_moat.add_argument("--site", required=True, help="GSC property URL, e.g. sc-domain:example.com or https://www.example.com/")
    sp_moat.add_argument("--days", type=int, default=90)
    sp_moat.add_argument("--limit", type=int, default=1000)
    sp_moat.set_defaults(func=cmd_gsc_organic_moat)

    sp_props = sub.add_parser("ga4-properties", help="List accessible GA4 properties")
    sp_props.set_defaults(func=cmd_ga4_properties)

    sp_fun = sub.add_parser("ga4-funnel", help="Audit Paid Search vs Organic conversion rates & landing-page leaks")
    sp_fun.add_argument("--property", required=True, help="Numeric GA4 Property ID")
    sp_fun.add_argument("--days", type=int, default=90)
    sp_fun.set_defaults(func=cmd_ga4_funnel)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (gads.ConfigError, gads.ApiError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
