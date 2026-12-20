#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""self_improve.py - record scrubbed lessons from real accounts and map them to code changes.

Workflow:
  - `record` stores a lesson (a search-term leak, a negative-keyword self-block, a
    form_error spike, a losing headline) as a structured, secret-free JSON line.
  - `synthesize` maps recent lessons to the script, asset or test where the fix
    belongs, so a recurring problem becomes a deterministic check instead of more
    prose in SKILL.md.
  - Every lesson passes through `secret_guard.scrub_text` first, so emails, tokens
    and live 10-digit customer IDs never touch disk.

The ledger lives outside the skill folder (and outside any repository):
  $XDG_STATE_HOME/google-ads-skill/lessons.jsonl
  (default ~/.local/state/google-ads-skill/lessons.jsonl). Use --ledger to override.

Zero third-party dependencies (Python 3.11+ stdlib).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

if sys.version_info < (3, 11):  # noqa: UP036
    sys.exit(f"google-ads-skill needs Python 3.11+ (found {sys.version_info[0]}.{sys.version_info[1]}).")

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
import secret_guard  # noqa: E402


def default_ledger_path() -> Path:
    state_home = os.environ.get("XDG_STATE_HOME", "").strip()
    base = Path(state_home) if state_home else Path.home() / ".local" / "state"
    return base / "google-ads-skill" / "lessons.jsonl"


VALID_CATEGORIES = (
    "search_term_leak",
    "conversion_leak",
    "cpc_starvation",
    "copy_winner",
    "copy_loser",
    "api_constraint",
    "cannibalization",
)


def cmd_record(args: argparse.Namespace) -> int:
    ledger = Path(args.ledger)
    ledger.parent.mkdir(parents=True, exist_ok=True)

    entry = {
        "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "category": args.category,
        "observation": secret_guard.scrub_text(args.observation.strip()),
        "evidence": secret_guard.scrub_text(args.evidence.strip()),
        "proposed_guardrail": secret_guard.scrub_text(args.guardrail.strip()),
    }

    # Double-check scrubbed entry passes secret_guard
    findings = secret_guard.scan_text(json.dumps(entry), source_label="lesson_entry", strict_cids=True)
    if findings:
        print(f"Blocked recording lesson due to residual secret pattern: {findings[0].rule}", file=sys.stderr)
        return 5

    with ledger.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")

    print(json.dumps({"status": "RECORDED", "ledger": str(ledger), "entry": entry}, indent=2))
    return 0


def cmd_synthesize(args: argparse.Namespace) -> int:
    ledger = Path(args.ledger)
    if not ledger.exists():
        print(json.dumps({"lessons_count": 0, "message": "No local lessons recorded yet."}))
        return 0

    rows: list[dict[str, Any]] = []
    for line in ledger.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))

    by_cat = Counter(r.get("category", "unknown") for r in rows)
    proposals: list[dict[str, str]] = []
    for r in rows[-25:]:
        cat = r.get("category", "")
        target = {
            "search_term_leak": "scripts/gads.py -> WASTE_PATTERNS & assets/universal-negatives.json",
            "conversion_leak": "scripts/gsuite_telemetry.py -> cmd_ga4_funnel diagnostic_flags",
            "cpc_starvation": "scripts/gads.py -> run_deep_audit check cpc_cap_starvation",
            "copy_loser": "scripts/research_vault.py -> SLOP_WORDS / lint_rsa_payload",
            "copy_winner": "references/ad-library-and-human-copy.md -> headline buckets",
            "api_constraint": "scripts/gads.py -> NON_RETRYABLE_ADS_CODES / query validator",
            "cannibalization": "scripts/gsuite_telemetry.py -> cmd_gsc_organic_moat thresholds",
        }.get(cat, "tests/test_skill.py")
        proposals.append(
            {
                "category": cat,
                "target_component": target,
                "guardrail_to_codify": r.get("proposed_guardrail", ""),
            }
        )

    print(
        json.dumps(
            {
                "total_lessons": len(rows),
                "by_category": dict(by_cat),
                "rule": (
                    "Promote recurring lessons into executable code inside `scripts/` plus an offline test in "
                    "`tests/test_skill.py`, not prose paragraphs in `SKILL.md`."
                ),
                "codification_queue": proposals,
            },
            indent=2,
        )
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="google-ads-skill: record scrubbed lessons and map them to code changes.")
    p.add_argument(
        "--ledger",
        default=str(default_ledger_path()),
        help="Ledger path (default: $XDG_STATE_HOME/google-ads-skill/lessons.jsonl)",
    )
    sub = p.add_subparsers(dest="command", required=True)

    sp_rec = sub.add_parser("record", help="Record an empirical campaign/API lesson (auto-scrubbed of PII/secrets)")
    sp_rec.add_argument("--category", choices=VALID_CATEGORIES, required=True)
    sp_rec.add_argument("--observation", required=True, help="What happened in production")
    sp_rec.add_argument(
        "--evidence", required=True, help="Metric or error proof (e.g. '16 form_start -> 0 form_submit on mobile')"
    )
    sp_rec.add_argument("--guardrail", required=True, help="Deterministic check or negative pattern to add")
    sp_rec.set_defaults(func=cmd_record)

    sp_syn = sub.add_parser("synthesize", help="Map recorded lessons to script, asset and test changes")
    sp_syn.set_defaults(func=cmd_synthesize)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
