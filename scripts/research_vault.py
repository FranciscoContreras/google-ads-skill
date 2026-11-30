#!/usr/bin/env python3
"""research_vault.py — Ad Library Intelligence, Human VoC Harvester & RSA Copy Linter.

"Good artists borrow, great artists steal."
High-converting campaigns are won in research BEFORE a single keyword or headline
is uploaded. This engine provides three built-in capabilities:

  1. `ad-libraries`: Generates deep-linked public Ad Library URLs (Google Ads
     Transparency Center, Meta Ad Library, LinkedIn Ad Library, TikTok Creative
     Center) plus a structured browser-automation extraction schema for stealing
     proven market angles, offers, and landing-page structures ethically.
  2. `mine-anecdotes`: Pulls real, unvarnished human buyer language from public
     discussion APIs (Reddit JSON & Hacker News Algolia) so ad copy echoes what
     frustrated customers actually say, never synthetic corporate filler.
  3. `lint-rsa`: Deterministic Google Ads RSA policy & human-conversion linter.
     Enforces exact 30/90/15 character limits, Google exclamation/caps policies,
     anti-POOR pinning rules, and bans robotic AI-slop words.

Zero third-party dependencies (Python 3.10+ stdlib).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

# Words that scream "robotic ad copy" and kill click-through & trust
SLOP_WORDS = {
    "unlock",
    "elevate",
    "seamless",
    "seamlessly",
    "synergy",
    "cutting-edge",
    "next-gen",
    "next-generation",
    "empower",
    "empowering",
    "supercharge",
    "turbocharge",
    "delve",
    "tapestry",
    "revolutionary",
    "game-changing",
    "game changer",
    "tailored solutions",
    "bespoke solutions",
    "holistic",
    "paradigm",
    "leverage",
    "transformative",
    "unleash",
}

PROOF_RE = re.compile(r"(\d+(?:\.\d+)?[%xX★*]|\$\d+|\b\d{2,}[,+]?|\b24/7\b|\b#\d+\b)")
RISK_REVERSAL_RE = re.compile(
    r"\b(no lock-in|month-to-month|same-day|same day|free|guarantee|guaranteed|cancel anytime|you own|fixed fee|upfront)\b",
    re.I,
)


# ---------------------------------------------------------------- 1. Free Ad Libraries


def build_ad_library_dossier(
    vertical: str,
    competitors: list[str],
    country: str = "US",
) -> dict[str, Any]:
    cc = country.upper().strip() or "US"
    q_vert = urllib.parse.quote_plus(vertical)

    comp_targets: list[dict[str, Any]] = []
    for raw in competitors:
        item = raw.strip()
        if not item:
            continue
        is_domain = "." in item and " " not in item
        clean_dom = item.lower().replace("https://", "").replace("http://", "").split("/")[0].removeprefix("www.")
        q_item = urllib.parse.quote_plus(clean_dom if is_domain else item)
        comp_targets.append(
            {
                "target": item,
                "google_ads_transparency_center": (
                    f"https://adstransparency.google.com/?region={cc}&domain={urllib.parse.quote_plus(clean_dom)}"
                    if is_domain
                    else f"https://adstransparency.google.com/?region={cc}&query={q_item}"
                ),
                "meta_ad_library": (
                    f"https://www.facebook.com/ads/library/?active_status=active&ad_type=all&country={cc}&q={q_item}&search_type=keyword_unordered"
                ),
                "linkedin_ad_library": f"https://www.linkedin.com/ad-library/search?accountOwner={q_item}",
                "reddit_switching_pain_search": f"https://www.reddit.com/search/?q={q_item}+%28review+OR+alternative+OR+expensive+OR+fired%29&sort=relevance",
            }
        )

    return {
        "vertical": vertical,
        "country": cc,
        "category_ad_libraries": {
            "google_transparency_vertical": f"https://adstransparency.google.com/?region={cc}&query={q_vert}",
            "meta_ad_library_vertical": (
                f"https://www.facebook.com/ads/library/?active_status=active&ad_type=all&country={cc}&q={q_vert}&search_type=keyword_unordered"
            ),
            "linkedin_ad_library_vertical": f"https://www.linkedin.com/ad-library/search?keyword={q_vert}",
            "tiktok_top_ads_inspiration": (
                f"https://ads.tiktok.com/business/creativecenter/inspiration/topads/pc/en?region={cc}&keyword={q_vert}"
            ),
        },
        "competitor_targets": comp_targets,
        "browser_extraction_protocol": [
            "1. LONGEVITY FILTER: Sort/filter for ads running >= 60 days. Advertisers kill losing ads fast; old active ads print money.",
            "2. HOOK ANATOMY: Record the exact first 30 characters — do they lead with price, speed ('Same-Day'), credential ('Licensed #'), or enemy ('No 12-Month Contracts')?",
            "3. OFFER & FRICTION: Open the ad's live landing URL — count form fields above the fold, check click-to-call placement, and inspect what happens AFTER submit.",
            "4. GAP STEALING: Steal the proven structural mechanism (e.g. concrete proof + zero-lock-in offer), then beat every generic claim they make with a verifiable number.",
        ],
        "required_dossier_schema": {
            "competitor": "string",
            "longest_running_hooks": ["<=30 char observed hook patterns"],
            "dominant_offer": "string (e.g. Free Inspection / Teardown / $X Off)",
            "landing_page_weakness_to_exploit": "string (e.g. slow 9-field form, stock photos, hidden pricing)",
            "stolen_and_upgraded_angle": "string",
        },
    }


# ---------------------------------------------------------------- 2. Human Anecdotal VoC Mining


def _fetch_json(url: str) -> Any:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "ad-ex-machina-research/1.0 (public-voc-harvester)",
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def mine_public_anecdotes(query: str, limit: int = 15) -> dict[str, Any]:
    """Pull real human phrasing from public Hacker News Algolia & Reddit JSON search."""
    q_enc = urllib.parse.quote_plus(query)
    anecdotes: list[dict[str, str]] = []
    errors: list[str] = []

    # Source A: Hacker News Algolia API (fast, public, zero auth, rich B2B/software/agency rants)
    try:
        hn_url = f"https://hn.algolia.com/api/v1/search?query={q_enc}&tags=comment&hitsPerPage={min(limit, 20)}"
        hn_data = _fetch_json(hn_url)
        for hit in hn_data.get("hits", [])[:limit]:
            raw_txt = re.sub(r"<[^>]+>", " ", hit.get("comment_text") or "")
            clean_txt = " ".join(raw_txt.split())
            if len(clean_txt) >= 40:
                anecdotes.append(
                    {
                        "source": "hacker_news",
                        "author": hit.get("author", "anon"),
                        "excerpt": clean_txt[:360],
                        "url": f"https://news.ycombinator.com/item?id={hit.get('objectID')}",
                    }
                )
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        errors.append(f"hn_algolia: {exc}")

    # Source B: Reddit public search JSON
    try:
        rd_url = f"https://www.reddit.com/search.json?q={q_enc}&sort=relevance&t=year&limit={min(limit, 20)}"
        rd_data = _fetch_json(rd_url)
        for child in rd_data.get("data", {}).get("children", [])[:limit]:
            post = child.get("data", {})
            title = (post.get("title") or "").strip()
            selftext = " ".join((post.get("selftext") or "").split())
            if title:
                anecdotes.append(
                    {
                        "source": f"r/{post.get('subreddit', 'reddit')}",
                        "title": title[:160],
                        "excerpt": selftext[:320],
                        "url": f"https://www.reddit.com{post.get('permalink', '')}",
                    }
                )
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        errors.append(f"reddit_json: {exc}")

    return {
        "query": query,
        "anecdotes_collected": len(anecdotes),
        "anecdotes": anecdotes[: limit * 2],
        "network_notes": errors,
        "copywriting_synthesis_prompt": (
            "Extract: (1) exact words buyers use when angry at their current provider, "
            "(2) the urgent trigger moment that made them search today, and "
            "(3) what makes them distrust ads in this category. Turn those into <=30-char headlines."
        ),
    }


# ---------------------------------------------------------------- 3. Human-First RSA Copy Linter


def lint_rsa_payload(rsa: dict[str, Any]) -> dict[str, Any]:
    """Validate an RSA spec against Google Ads technical limits, policy rules & human-copy standards.

    Expected input shape:
      {
        "headlines": ["...", {"text": "...", "pinnedField": "HEADLINE_1"}],
        "descriptions": ["..."],
        "path1": "optional",
        "path2": "optional",
        "finalUrls": ["https://..."]
      }
    """
    raw_headlines = rsa.get("headlines", [])
    raw_descriptions = rsa.get("descriptions", [])
    path1 = str(rsa.get("path1") or "")
    path2 = str(rsa.get("path2") or "")
    final_urls = rsa.get("finalUrls", [])

    hard_errors: list[str] = []
    warnings: list[str] = []

    headlines: list[dict[str, str]] = [
        {"text": h} if isinstance(h, str) else dict(h) for h in raw_headlines
    ]
    descriptions: list[dict[str, str]] = [
        {"text": d} if isinstance(d, str) else dict(d) for d in raw_descriptions
    ]

    if not (3 <= len(headlines) <= 15):
        hard_errors.append(f"RSA requires 3..15 headlines; got {len(headlines)}.")
    elif len(headlines) < 10:
        warnings.append(f"Only {len(headlines)} headlines supplied — target 12..15 distinct headlines for GOOD/EXCELLENT Ad Strength.")

    if not (2 <= len(descriptions) <= 4):
        hard_errors.append(f"RSA requires 2..4 descriptions; got {len(descriptions)}.")
    elif len(descriptions) < 4:
        warnings.append(f"Only {len(descriptions)} descriptions supplied — use all 4 slots (<=90 chars each).")

    if len(path1) > 15:
        hard_errors.append(f"path1 '{path1}' is {len(path1)} chars (Google Ads hard limit is 15).")
    if len(path2) > 15:
        hard_errors.append(f"path2 '{path2}' is {len(path2)} chars (Google Ads hard limit is 15).")

    if not final_urls:
        hard_errors.append("finalUrls is empty.")
    for u in final_urls:
        if not str(u).startswith("https://"):
            hard_errors.append(f"finalUrl '{u}' must use https://.")

    seen_h: set[str] = set()
    h1_pins = 0
    proof_hits = 0
    risk_hits = 0

    for idx, h in enumerate(headlines, start=1):
        txt = str(h.get("text", "")).strip()
        if not txt:
            hard_errors.append(f"Headline #{idx} is empty.")
            continue
        if len(txt) > 30:
            hard_errors.append(f"Headline #{idx} '{txt}' is {len(txt)} chars (max 30).")
        if "!" in txt:
            hard_errors.append(f"Headline #{idx} '{txt}' contains '!' — Google Ads disapproves exclamation marks in headlines.")
        low = txt.lower()
        if low in seen_h:
            hard_errors.append(f"Duplicate headline #{idx}: '{txt}'.")
        seen_h.add(low)

        if h.get("pinnedField") == "HEADLINE_1":
            h1_pins += 1

        for slop in SLOP_WORDS:
            if re.search(rf"\b{re.escape(slop)}\b", low):
                hard_errors.append(f"Headline #{idx} '{txt}' contains synthetic buzzword '{slop}' — rewrite in concrete human language.")
        if "—" in txt:
            warnings.append(f"Headline #{idx} '{txt}' uses an em-dash ('—') — wastes scarce char width and reads synthetic; prefer '&', ',', or ':'.")

        # Check ALL-CAPS words (>4 letters, excluding common acronyms)
        for word in re.findall(r"\b[A-Z]{5,}\b", txt):
            if word not in {"HTTPS", "HVAC", "HIPAA", "SOCII", "SAAS", "ROAS", "GPDR", "CCPA"}:
                hard_errors.append(f"Headline #{idx} '{txt}' contains ALL-CAPS word '{word}' (Google Editorial policy violation).")

        if PROOF_RE.search(txt):
            proof_hits += 1
        if RISK_REVERSAL_RE.search(txt):
            risk_hits += 1

    if h1_pins == 1:
        warnings.append(
            "Exactly 1 headline is pinned to HEADLINE_1 — Google's Ad Strength grader penalizes single-pin RSAs to POOR. "
            "Either unpin or pin 2–3 distinct keyword-aligned headlines to HEADLINE_1."
        )

    for idx, d in enumerate(descriptions, start=1):
        txt = str(d.get("text", "")).strip()
        if not txt:
            hard_errors.append(f"Description #{idx} is empty.")
            continue
        if len(txt) > 90:
            hard_errors.append(f"Description #{idx} is {len(txt)} chars (max 90): '{txt}'")
        if txt.count("!") > 1:
            hard_errors.append(f"Description #{idx} contains multiple '!' characters (policy violation).")
        low = txt.lower()
        for slop in SLOP_WORDS:
            if re.search(rf"\b{re.escape(slop)}\b", low):
                hard_errors.append(f"Description #{idx} contains synthetic buzzword '{slop}' — replace with specific proof or outcome.")
        if PROOF_RE.search(txt):
            proof_hits += 1
        if RISK_REVERSAL_RE.search(txt):
            risk_hits += 1

    if proof_hits == 0:
        warnings.append("Zero concrete proof numbers found (ratings, review counts, timeframes, % lift, license #). Specific numbers beat adjectives.")
    if risk_hits == 0:
        warnings.append("Zero risk-reversal / speed cues found (e.g. 'Same-Day', 'Month-to-Month', 'Free Inspection').")

    # Compute Human Conversion Score (0..100)
    score = 100
    score -= len(hard_errors) * 20
    score -= len(warnings) * 7
    score += min(10, proof_hits * 3)
    score += min(8, risk_hits * 4)
    score = max(0, min(100, score))

    return {
        "passed": len(hard_errors) == 0,
        "human_conversion_score": score,
        "headline_count": len(headlines),
        "description_count": len(descriptions),
        "proof_signals_detected": proof_hits,
        "risk_reversal_signals_detected": risk_hits,
        "hard_errors": hard_errors,
        "warnings": warnings,
    }


# ---------------------------------------------------------------- CLI


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Ad Ex Machina — Ad Library Research, VoC Harvester & Human RSA Linter.")
    sub = p.add_subparsers(dest="command", required=True)

    sp_lib = sub.add_parser("ad-libraries", help="Generate deep-linked free Ad Library URLs & extraction schema")
    sp_lib.add_argument("--vertical", required=True, help="Core market vertical, e.g. 'emergency pest control' or 'b2b seo agency'")
    sp_lib.add_argument("--competitors", default="", help="Comma-separated competitor domains or brand names")
    sp_lib.add_argument("--country", default="US", help="2-letter ISO country code (default: US)")

    sp_voc = sub.add_parser("mine-anecdotes", help="Harvest real human buyer complaints & phrasing from public forums")
    sp_voc.add_argument("--query", required=True, help="Buyer pain query, e.g. 'fired seo agency' or 'termite tenting cost'")
    sp_voc.add_argument("--limit", type=int, default=10)

    sp_lint = sub.add_parser("lint-rsa", help="Validate RSA JSON against char limits, Google policy & anti-slop rules")
    sp_lint.add_argument("rsa_file", help="Path to JSON file containing RSA headlines/descriptions/paths/finalUrls (or '-')")

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "ad-libraries":
        comps = [c.strip() for c in args.competitors.split(",") if c.strip()]
        print(json.dumps(build_ad_library_dossier(args.vertical, comps, args.country), indent=2))
        return 0

    if args.command == "mine-anecdotes":
        print(json.dumps(mine_public_anecdotes(args.query, args.limit), indent=2))
        return 0

    if args.command == "lint-rsa":
        raw = Path(args.rsa_file).read_text(encoding="utf-8") if args.rsa_file != "-" else sys.stdin.read()
        data = json.loads(raw)
        items = data if isinstance(data, list) else [data]
        results = [lint_rsa_payload(item) for item in items]
        all_passed = all(r["passed"] for r in results)
        print(json.dumps(results if isinstance(data, list) else results[0], indent=2))
        return 0 if all_passed else 1

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
