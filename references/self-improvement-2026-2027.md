# Self-Improving Ad Skill Architecture (2026–2027 Frontier Best Practices)

A static marketing playbook rots within 90 days as auction CPCs shift, Google deprecates match behaviors, and model catalogues update. This reference codifies how **Ad Ex Machina** improves itself safely using 2026–2027 agent engineering principles from **Anthropic**, **OpenAI**, and **Google DeepMind**.

---

## 1. Frontier Lab Principles Applied to Paid Acquisition

### Anthropic (Claude Skill & Agent Standards, 2026–2027)
1. **Progressive Disclosure Over Monolithic Prompts**:
   - Keep `SKILL.md` under `350` lines as a high-signal router. Never append raw post-mortems or 200-line anecdotes into `SKILL.md` — every extra token loaded on activation dilutes attention across the entire session.
   - Put deep domain tables in `references/` (read on demand) and deterministic checks in `scripts/` (zero context tokens until invoked).
2. **Tools Enforce Invariants; Prompts Guide Judgment**:
   - When an agent makes a mechanical error (e.g., a `32`-character headline, an exclamation mark in a headline, or leaving `campaign_conversion_goal` biddable alongside a Custom Goal), **never** fix it by writing *"IMPORTANT: PLEASE REMEMBER NOT TO..."* in `SKILL.md`.
   - Fix it by adding a 5-line check in `scripts/research_vault.py` or `scripts/gads.py` plus a unit test in `evals/run_evals.py`. Code executes at `100%` compliance; capitalized prose degrades under long context.

### OpenAI (Codex Spec-First & Grader Separation Standards, 2026–2027)
1. **Written Specs Over Conversational Drift**:
   - Cross-agent handoffs pass explicit JSON/Markdown artifacts (`01-research-dossier.json`, `02-conversion-surface-manifest.json`, `03-mutate-operations.json`) rather than pasting noisy chat histories.
2. **Author != Grader (Adversarial Verification)**:
   - The model that authored a landing-page diff or RSA batch must not be its sole reviewer. Route review to a second model family (`Codex` reviewing `Claude`/`AGY`, or `AGY` reviewing `Codex`) or, in solo mode, pass deterministic `triad_router.py verify-gate` + `evals/run_evals.py`.
3. **Proportional Reasoning Effort**:
   - Use low/medium reasoning effort for mechanical formatting, status checks, and bulk template application; reserve `high` / `xhigh` reasoning for budget allocation, attribution debugging, and LSA vs. Search channel economics.

### Google DeepMind (Gemini Long-Context & Closed-Loop Grounding, 2026–2027)
1. **Raw Telemetry Grounding Over Summaries**:
   - Feed full `searchStream` GAQL outputs, Keyword Planner tables, GSC query exports, and GA4 funnel matrices into long-context synthesis rather than cherry-picked top-5 rows — waste hides in the long tail (`400` single-click `$3` Phrase-match terms = `$1,200` burned with `0` conversions).
2. **Simulation Before State Mutation (`validateOnly: true`)**:
   - Treat Google Ads' `validateOnly: true` mode as a compiler check: every single `mutate` batch and `uploadClickConversions` payload compiles against Google's live policy and schema validators before `--apply` is unlocked.
3. **Closed-Loop Offline Revenue Feedback**:
   - Clicks and raw form submits are noisy proxies. Close the loop weekly by uploading CRM-verified **Qualified Leads** and **Closed Clients** (`gads.py offline-upload`) keyed by `gclid`/`wbraid`/`gbraid` + hashed Enhanced Conversions (`email`, E.164 `phone`) and `orderId`.

---

## 2. The Weekly 4-Step Self-Improvement Ritual

Run this loop every 7 days on active accounts (or after any major audit):

### Step 1: Harvest Ground-Truth Telemetry
```bash
python3 scripts/gads.py search-terms 1234567890 --days 7
python3 scripts/gsuite_telemetry.py ga4-funnel --property 123456789 --days 7
python3 scripts/gads.py audit 1234567890 --days 7
```

### Step 2: Record Empirical Lessons (Auto-Scrubbed of PII & Secrets)
Whenever telemetry reveals a new leak, API quirk, or winning hook pattern, log it via `self_improve.py` (which automatically strips Customer IDs, emails, and tokens via `secret_guard.scrub_text`):
```bash
python3 scripts/self_improve.py record \
  --category search_term_leak \
  --observation "Phrase match on 2-word pest nouns matched DIY trap/repellent shoppers" \
  --evidence "18 clicks on 'sticky traps' and 'essential oil repellent', 0 conversions" \
  --guardrail "Pause bare 2-word Phrase nouns; add plural 'traps' and 'repellent' to universal-negatives.json"
```

### Step 3: Synthesize & Codify Into Deterministic Checks
```bash
python3 scripts/self_improve.py synthesize
```
Apply the upgrade to the mapped target file:
- **New junk query class** -> Add regex to `WASTE_PATTERNS` in `scripts/gads.py` and term to `templates/universal-negatives.json`.
- **New robotic copy cliché** -> Add to `SLOP_WORDS` in `scripts/research_vault.py`.
- **New account misconfiguration** -> Add check to `run_deep_audit()` in `scripts/gads.py`.
- **New landing-page UX trap** -> Add diagnostic rule to `cmd_ga4_funnel()` in `scripts/gsuite_telemetry.py`.

### Step 4: Prove Zero Regression & Zero Secret Leakage
Never accept a skill edit until both commands exit `0`:
```bash
python3 evals/run_evals.py
python3 scripts/secret_guard.py .
```
