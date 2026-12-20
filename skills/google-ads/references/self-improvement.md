# Keeping the Skill Current

Auction costs shift, Google changes match behavior and API rules, and playbooks age. This is how this project turns what you learn on real accounts into checks that run every time, instead of prose that gets skipped.

## Principles

- **Keep SKILL.md short.** It is loaded every time the skill activates. Put long tables in `references/` (read on demand) and mechanical checks in `scripts/` (no context cost until run).
- **Checks enforce, prose guides.** If an agent keeps making a mechanical mistake, such as a 32-character headline, an exclamation mark in a headline, or a campaign with a custom goal and overlapping standard goals, add a few lines to `scripts/research_vault.py` or `scripts/gads.py` and a test in `tests/test_skill.py`. Do not add another warning to SKILL.md.
- **Hand over written artifacts.** Pass the research dossier, the conversion surface manifest and the mutate operations file between stages, not chat history. See [`review-gates.md`](./review-gates.md).
- **Validate before you change state.** `validateOnly: true` checks every mutate batch and upload payload against Google's validators, and a live run needs that dry run's checksum.
- **Read the whole report.** Waste hides in the long tail of a search-term report, so feed the full output into your analysis, not the top five rows.
- **Close the loop with real outcomes.** Clicks and form submits are proxies. Upload qualified leads and closed deals with `conversions.py` through the Data Manager API, which Google directs new integrations to; see [`offline-conversions.md`](./offline-conversions.md). `gads.py offline-upload` remains for Cloud projects Google still allows on the older path (since 2026-06-15 that call is limited to allowlisted projects).

## Weekly loop

Run it every 7 days on active accounts, or after a major audit.

1. Collect data:
   ```bash
   python3 scripts/gads.py search-terms 1234567890 --days 7
   python3 scripts/gsuite_telemetry.py ga4-funnel --property 123456789 --days 7
   python3 scripts/gads.py audit 1234567890 --days 7
   ```
2. Record each new lesson. `self_improve.py` strips customer IDs, emails and tokens before writing:
   ```bash
   python3 scripts/self_improve.py record \
     --category search_term_leak \
     --observation "Phrase match on two-word product nouns matched DIY shoppers" \
     --evidence "18 clicks on 'sticky traps' and 'essential oil repellent', 0 conversions" \
     --guardrail "Pause bare two-word phrase keywords; add 'traps' and 'repellent' to universal-negatives.json"
   ```
   The ledger is `$XDG_STATE_HOME/google-ads-skill/lessons.jsonl` (default `~/.local/state/google-ads-skill/lessons.jsonl`), outside the skill folder. Use `--ledger` to choose another path.
3. Map lessons to code:
   ```bash
   python3 scripts/self_improve.py synthesize
   ```
   Then apply each one where it belongs:
   - New junk query class: add a pattern to `WASTE_PATTERNS` in `scripts/gads.py` and a term to `assets/universal-negatives.json`.
   - New copy cliche: add it to `SLOP_WORDS` in `scripts/research_vault.py`.
   - New account misconfiguration: add a check to `run_deep_audit()` in `scripts/gads.py`.
   - New landing-page problem: add a rule to `analyze_funnel()` in `scripts/gsuite_telemetry.py`.
4. Confirm nothing regressed and nothing leaked before accepting the change:
   ```bash
   python3 -m unittest discover -s tests -v
   python3 skills/google-ads/scripts/secret_guard.py .
   ```
