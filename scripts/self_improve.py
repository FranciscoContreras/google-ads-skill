#!/usr/bin/env python3
"""self_improve.py — Telemetry-Driven Skill Self-Improvement Engine (2026–2027).

Implements frontier agent self-improvement best practices across Anthropic,
OpenAI, and Google DeepMind:
  - Empirical Eval-First Evolution: Every real-world failure mode (a search-term
    leak, a negative-keyword self-block, a form_error spike, a losing headline)
    is recorded as a scrubbed, secret-free structured lesson and converted into
    deterministic linter/audit assertions — never vague prose bloat in SKILL.md!
  - Context-Window Hygiene (Progressive Disclosure): Keeps `SKILL.md` lean and
    pushes domain rules into `scripts/` checks or `references/` tables.
  - Zero-PII Scrubbing: Passes every recorded lesson through `secret_guard.scrub_text`
    so client emails, tokens, and live 10-digit Customer IDs never touch disk.

Zero third-party dependencies (Python 3.10+ stdlib).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
import secret_guard  # noqa: E402

DEFAULT_LEDGER = REPO_ROOT / "memory" / "lessons.local.jsonl"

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
            "search_term_leak": "scripts/gads.py -> WASTE_PATTERNS & templates/universal-negatives.json",
            "conversion_leak": "scripts/gsuite_telemetry.py -> cmd_ga4_funnel diagnostic_flags",
            "cpc_starvation": "scripts/gads.py -> run_deep_audit check #4",
            "copy_loser": "scripts/research_vault.py -> SLOP_WORDS / lint_rsa_payload",
            "copy_winner": "references/human-copy-architecture.md -> Proven Hook Library",
            "api_constraint": "scripts/gads.py -> NON_RETRYABLE_ADS_CODES / query validator",
            "cannibalization": "scripts/gsuite_telemetry.py -> cmd_gsc_organic_moat thresholds",
        }.get(cat, "evals/run_evals.py")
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
                "2026_2027_rule": (
                    "Promote recurring lessons into executable code inside `scripts/` + an offline test in `evals/run_evals.py`, "
                    "NOT prose paragraphs in `SKILL.md` (protect token efficiency & deterministic enforcement)."
                ),
                "codification_queue": proposals,
            },
            indent=2,
        )
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Ad Ex Machina — Telemetry-Driven Skill Self-Improvement Engine.")
    p.add_argument("--ledger", default=str(DEFAULT_LEDGER))
    sub = p.add_subparsers(dest="command", required=True)

    sp_rec = sub.add_parser("record", help="Record an empirical campaign/API lesson (auto-scrubbed of PII/secrets)")
    sp_rec.add_argument("--category", choices=VALID_CATEGORIES, required=True)
    sp_rec.add_argument("--observation", required=True, help="What happened in production")
    sp_rec.add_argument("--evidence", required=True, help="Metric or error proof (e.g. '16 form_start -> 0 form_submit on mobile')")
    sp_rec.add_argument("--guardrail", required=True, help="Deterministic check or negative pattern to add")
    sp_rec.set_defaults(func=cmd_record)

    sp_syn = sub.add_parser("synthesize", help="Map recorded lessons to deterministic script & eval upgrades")
    sp_syn.set_defaults(func=cmd_synthesize)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
