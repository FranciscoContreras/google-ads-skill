#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""gsuite_telemetry.py - Google Search Console and GA4 funnel checks.

Zero third-party dependencies (Python 3.11+ stdlib). Connects to:
  1. Google Search Console API (`webmasters/v3`): finds queries you already rank for
     so paid budget is not spent on brand defense or terms organic already wins, and
     surfaces organic queries that could be tested as Exact Match.
  2. Google Analytics 4 Admin and Data APIs (`v1beta`): checks landing-page conversion
     leaks (form start vs form submit vs form error, outbound exits, and paid traffic
     landing on non-commercial pages). Event names are flags; an event that never
     appears in the property is reported as `not_tracked`, never as zero.

Shares OAuth credentials with `gads.py` (`~/.google-ads.yaml`, written by
`gads.py auth`, or `gcloud` ADC).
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

if sys.version_info < (3, 11):  # noqa: UP036
    sys.exit(f"google-ads-skill needs Python 3.11+ (found {sys.version_info[0]}.{sys.version_info[1]}).")

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
import gads  # noqa: E402

GSC_BASE = "https://searchconsole.googleapis.com/webmasters/v3"
GA4_ADMIN_BASE = "https://analyticsadmin.googleapis.com/v1beta"
GA4_DATA_BASE = "https://analyticsdata.googleapis.com/v1beta"

GSUITE_ACCESS_GUIDE = """
================================================================================
SEARCH CONSOLE AND GA4 API ACCESS
================================================================================

Enable these APIs in the same Google Cloud project as the Google Ads API:
  gcloud services enable \\
    searchconsole.googleapis.com \\
    analyticsadmin.googleapis.com \\
    analyticsdata.googleapis.com

Grant the Google user you authorize with access to the properties:
  - Search Console (https://search.google.com/search-console):
      Settings -> Users and permissions -> Add user -> "Full" or "Restricted"
      on the property (for example sc-domain:yourdomain.com).
  - Google Analytics 4 (https://analytics.google.com):
      Admin -> Property -> Property access management -> + -> Add users ->
      "Viewer" is enough for funnel checks.

One login covers Ads, Search Console and GA4. `gads.py auth` requests all three
read scopes by default (pass --ads-only to request Ads alone):
  python3 gads.py auth --client-secret-file ~/Downloads/client_secret_XXX.json

If GA4 or Search Console calls ask for a quota project, set `quota_project_id`
in ~/.google-ads.yaml to your Cloud project ID.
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


NON_BUYER_PATH_TOKENS = ("/blog", "/free-", "/tool", "/calculator", "/glossary")


def analyze_funnel(
    by_page: dict[str, dict[str, int]],
    tracked_events: set[str],
    *,
    start_event: str,
    submit_events: list[str],
    error_event: str,
    exit_event: str = "",
) -> tuple[dict[str, str], list[dict[str, Any]]]:
    """Return (event_tracking, per-page diagnostics).

    `tracked_events` is the set of event names seen anywhere in the property for the
    window. A configured event outside that set is `not_tracked`: it is never counted
    as 0 and no flag that depends on it is raised.
    """
    configured = [start_event, *submit_events, error_event, *([exit_event] if exit_event else [])]
    event_tracking = {e: ("tracked" if e in tracked_events else "not_tracked") for e in configured}
    submit_tracked = [e for e in submit_events if e in tracked_events]

    leaks: list[dict[str, Any]] = []
    for path, evs in sorted(by_page.items(), key=lambda kv: kv[1].get("session_start", 0), reverse=True):
        starts = evs.get(start_event, 0)
        submits = max((evs.get(e, 0) for e in submit_tracked), default=0)
        errors = evs.get(error_event, 0)
        exits = evs.get(exit_event, 0) if exit_event else 0
        sessions = evs.get("session_start", 0)

        flags: list[str] = []
        if event_tracking[start_event] == "not_tracked":
            flags.append(f"NOT_TRACKED:{start_event} (event never appears in this property; form checks skipped)")
        elif starts >= 5 and submit_tracked and submits == 0:
            flags.append(
                "ZERO_SUBMIT_FORM_FRICTION (users start the form but none complete it; try a shorter or 2-step form)"
            )
        if not submit_tracked:
            flags.append(f"NOT_TRACKED:{','.join(submit_events)} (no submit event appears in this property)")
        if event_tracking[error_event] == "not_tracked":
            flags.append(f"NOT_TRACKED:{error_event} (event never appears in this property; validation errors unknown)")
        elif errors >= 2 and starts > 0 and (errors / max(1, starts)) >= 0.15:
            flags.append("HIGH_FORM_VALIDATION_ERROR_RATE (inspect client and server validation on this route)")
        if exit_event:
            if event_tracking[exit_event] == "not_tracked":
                flags.append(f"NOT_TRACKED:{exit_event} (event never appears in this property; exit check skipped)")
            elif exits > submits and exits >= 2:
                flags.append(
                    "UNTRACKED_EXIT_BEFORE_CONVERSION (visitors leave through an outbound booking link "
                    "before any conversion fires; move it behind the post-conversion page)"
                )
        if sessions >= 10 and any(tok in path.lower() for tok in NON_BUYER_PATH_TOKENS):
            flags.append("NON_BUYER_SURFACE_LEAK (paid search clicks landing on free tool or informational content)")

        leaks.append({"page_path": path, "paid_search_users_by_event": evs, "diagnostic_flags": flags})
    return event_tracking, leaks


def cmd_ga4_funnel(args: argparse.Namespace) -> int:
    """Compare Paid vs Organic channel conversion rates and find landing-page form and exit leaks."""
    token, qproj = _token_and_project(args.config)
    prop_id = gads.digits(args.property)

    submit_events = [e.strip() for e in args.submit_events.split(",") if e.strip()]
    start_event = args.start_event.strip()
    error_event = args.error_event.strip()
    exit_event = (args.exit_event or "").strip()
    watched = ["session_start", start_event, *submit_events, error_event, *([exit_event] if exit_event else [])]
    date_range = [{"startDate": f"{args.days}daysAgo", "endDate": "today"}]
    run_report = f"{GA4_DATA_BASE}/properties/{prop_id}:runReport"

    channels_res = _rest_json(
        token,
        run_report,
        {
            "dateRanges": date_range,
            "dimensions": [{"name": "sessionDefaultChannelGroup"}],
            "metrics": [{"name": "sessions"}, {"name": "engagedSessions"}, {"name": "keyEvents"}],
        },
        method="POST",
        quota_project=qproj,
    )

    # Property-wide presence check: which watched events exist at all in this window
    presence_res = _rest_json(
        token,
        run_report,
        {
            "dateRanges": date_range,
            "dimensions": [{"name": "eventName"}],
            "dimensionFilter": {"filter": {"fieldName": "eventName", "inListFilter": {"values": watched}}},
            "metrics": [{"name": "eventCount"}],
            "limit": 100,
        },
        method="POST",
        quota_project=qproj,
    )
    tracked_events = {
        row["dimensionValues"][0]["value"]
        for row in presence_res.get("rows", [])
        if float(row["metricValues"][0]["value"]) > 0
    }

    events_res = _rest_json(
        token,
        run_report,
        {
            "dateRanges": date_range,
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
                        {"filter": {"fieldName": "eventName", "inListFilter": {"values": watched}}},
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

    event_tracking, leaks = analyze_funnel(
        by_page,
        tracked_events,
        start_event=start_event,
        submit_events=submit_events,
        error_event=error_event,
        exit_event=exit_event,
    )

    print(
        json.dumps(
            {
                "property_id": prop_id,
                "window_days": args.days,
                "event_tracking": event_tracking,
                "channel_comparison": channel_rows,
                "paid_search_landing_diagnostics": leaks,
            },
            indent=2,
        )
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="google-ads-skill: Search Console and GA4 funnel checks.")
    p.add_argument("--config", default=str(gads.DEFAULT_CONFIG_PATH))
    sub = p.add_subparsers(dest="command", required=True)

    sp_guide = sub.add_parser("auth-guide", help="Show how to grant and connect Search Console and GA4 API access")
    sp_guide.set_defaults(func=lambda _a: (print(GSUITE_ACCESS_GUIDE), 0)[1])

    sp_sites = sub.add_parser("gsc-sites", help="List accessible Google Search Console properties")
    sp_sites.set_defaults(func=cmd_gsc_sites)

    sp_moat = sub.add_parser(
        "gsc-organic-moat", help="Find queries you already rank for (avoid paid overlap) and Exact Match gaps"
    )
    sp_moat.add_argument(
        "--site", required=True, help="GSC property URL, e.g. sc-domain:example.com or https://www.example.com/"
    )
    sp_moat.add_argument("--days", type=int, default=90)
    sp_moat.add_argument("--limit", type=int, default=1000)
    sp_moat.set_defaults(func=cmd_gsc_organic_moat)

    sp_props = sub.add_parser("ga4-properties", help="List accessible GA4 properties")
    sp_props.set_defaults(func=cmd_ga4_properties)

    sp_fun = sub.add_parser(
        "ga4-funnel",
        help="Compare Paid Search vs Organic conversion rates and find landing-page form and exit leaks",
        description=(
            "form_start and form_submit are recorded by GA4 enhanced measurement (form interactions) when it is "
            "switched on for the web stream. An event that never appears in the property is reported as "
            "not_tracked, never as zero."
        ),
    )
    sp_fun.add_argument("--property", required=True, help="Numeric GA4 Property ID")
    sp_fun.add_argument("--days", type=int, default=90)
    sp_fun.add_argument(
        "--start-event",
        default="form_start",
        help="Event fired when a visitor starts a form (default: form_start, from GA4 enhanced measurement)",
    )
    sp_fun.add_argument(
        "--submit-events",
        default="form_submit,generate_lead",
        help=(
            "Comma-separated events that count as a completed form (default: form_submit,generate_lead; form_submit "
            "comes from GA4 enhanced measurement)"
        ),
    )
    sp_fun.add_argument(
        "--error-event", default="form_error", help="Event fired on form validation errors (default: form_error)"
    )
    sp_fun.add_argument(
        "--exit-event",
        default="",
        help=(
            "Optional event for leaving through an outbound booking link (for example your own custom event, or "
            "`click` "
            "for GA4 enhanced-measurement outbound clicks). When set, flags pages where visitors leave through it "
            "before any conversion fires. Off by default."
        ),
    )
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
