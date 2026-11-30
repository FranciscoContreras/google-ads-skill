# Ad Ex Machina ⚙️

> **Ads out of the Machine.**
> A zero-dependency, credential-safe Google Ads, Keyword Planner, Search Console, GA4 & Ad-Library engineering skill for **Claude Code**, **Antigravity / Gemini CLI**, and **OpenAI Codex**.

Most "AI Google Ads" prompts burn budgets on Phrase-match student queries, starve Max CPC caps below real buyer auctions, leak `gclid`s out to untracked calendar tabs, or inflate ROAS by taxing existing brand customers.

**Ad Ex Machina** replaces guesswork with **executable Python 3.10+ stdlib machinery** — built-in rate-limit shielding, public Ad Library & human voice-of-customer reconnaissance, deterministic RSA anti-slop linting, **Anti-Model-Tampering** cross-model routing, and a 2026–2027 eval-driven self-improvement loop.

---

## ✨ What's Built Inside (Not Just Prose — Working Code)

- 🛡️ **Zero-Credential Exposure (`scripts/secret_guard.py`)** — Pre-flight scanner blocks developer tokens, OAuth secrets, PEM keys, non-placeholder emails, and live Customer IDs from ever entering Git or prompts. `gads.py` refuses to load any credential file sitting inside a Git repository.
- ⚡ **Rate-Shielded Google Ads & Keyword Planner CLI (`scripts/gads.py`)** — Pure Python stdlib (`0` pip packages). Uses `googleAds:searchStream` (1 API operation for 50,000 rows), persistent dual token-bucket rate limiting (respecting `KeywordPlanIdeaService`'s ~1 QPS ceiling), jittered exponential backoff, atomic negative-ID `googleAds:mutate` batching, mandatory `validateOnly: true` dry-runs, 10-point account hygiene audits, and SHA-256 Enhanced Conversions offline uploads.
- 🔭 **Search Console & GA4 Funnel Telemetry (`scripts/gsuite_telemetry.py`)** — Detects organic rank/CTR moats (`gsc-organic-moat`) so you never waste budget on cannibalized Brand Defense, and diagnoses paid landing-page leaks (`form_start` vs `form_submit` vs `form_error` & pre-form calendar exits).
- 🎨 **"Good Artists Borrow, Great Artists Steal" (`scripts/research_vault.py`)** — Generates deep-linked public Ad Library targets (Google Ads Transparency Center, Meta, LinkedIn, TikTok), harvests real human complaints/switching triggers from public forums, and enforces a strict **Human-First RSA Linter** (`<=30`/`90`/`15` chars, `0` exclamation marks in headlines, `0` single-pin `POOR` traps, `0` synthetic AI buzzwords).
- ⚖️ **Anti-Model-Tampering Protocol (`scripts/triad_router.py`)** — Splits research/creative (**Codex**), full-stack conversion surfaces (**Claude**), and 1M-context Ads API mechanics (**AGY / Gemini**) across sovereign lanes so no model grades its own homework — with a `--mode solo` gated fallback when running on a single model.
- 🔁 **2026–2027 Self-Improvement Engine (`scripts/self_improve.py` + `evals/run_evals.py`)** — Turns weekly search-term and funnel telemetry into PII-scrubbed structured lessons and deterministic code assertions without bloating `SKILL.md`.

---

## 🚀 Quickstart

### 1. Install into Claude Code, Antigravity / Gemini, and Codex

```bash
git clone https://github.com/FranciscoContreras/ad-ex-machina.git
cd ad-ex-machina
./scripts/install.sh
```

Or install via the `skills` CLI:

```bash
npx skills add FranciscoContreras/ad-ex-machina
```

### 2. Get API Access & Configure Credentials Outside Git

Don't have a Google Ads Developer Token or GSC/GA4 OAuth set up yet? Run the built-in onboarding guides (covering MCC creation, Explorer vs. Basic vs. Standard tiers, RMF Internal-Use exemptions, and required compliance documents):

```bash
python3 scripts/gads.py onboarding
python3 scripts/gsuite_telemetry.py auth-guide
```

Then copy the example config **outside** all repositories and lock permissions to `0600`:

```bash
cp templates/google-ads.yaml.example ~/.google-ads.yaml
chmod 600 ~/.google-ads.yaml
python3 scripts/gads.py doctor
```

---

## 🧠 Anti-Model-Tampering Routing

Any single frontier model can run the entire skill via `--mode solo`, but separating duties across model families produces the highest conversion rates and eliminates self-grading bias:

| Sovereign Lane | Default Model Family | Core Responsibility |
| :--- | :--- | :--- |
| **Lane 1: Recon & Creative** | **OpenAI Codex** | Browser-use scraping of public Ad Libraries, Reddit/review VoC harvesting, ad image/creative generation, and adversarial diff/ops review (`01-research-dossier.json`). |
| **Lane 2: Website & Conversion Stack** | **Anthropic Claude** | `/lp/*` landing pages, 2-step mobile forms, `/api/contact` + CRM webhooks, `gclid` + Enhanced Conversions, `WEBSITE_CALL` phone forwarding, and post-submit `/thank-you` calendar embeds (`02-conversion-surface-manifest.json`). |
| **Lane 3: Ads Mechanics & Telemetry** | **Google AGY / Gemini** | 1M-context GAQL `searchStream` audits, Keyword Planner CPC modeling, GSC organic-moat & GA4 funnel telemetry, creative asset setup, and atomic `validateOnly -> --apply` execution (`03-mutate-operations.json`). |

---

## 🛠️ Core CLI Reference

```bash
# 1. Full 10-point Google Ads conversion, match-type & CPC-starvation audit
python3 scripts/gads.py audit 1234567890

# 2. Keyword Planner search volume & top-of-page CPC bounds (throttled safely)
python3 scripts/gads.py keyword-planner 1234567890 \
  --mode metrics \
  --keywords "website redesign agency,technical seo agency,b2b seo company" \
  --geo 2840

# 3. Check Search Console organic moats & GA4 landing-page form leaks
python3 scripts/gsuite_telemetry.py gsc-organic-moat --site sc-domain:example.com
python3 scripts/gsuite_telemetry.py ga4-funnel --property 123456789

# 4. Generate free Ad Library URLs & harvest real human buyer phrasing
python3 scripts/research_vault.py ad-libraries --vertical "emergency pest control" --competitors "orkin.com,terminix.com"
python3 scripts/research_vault.py mine-anecdotes --query "hired seo agency waste of money"

# 5. Lint RSA copy for policy, char limits & zero synthetic buzzwords
python3 scripts/research_vault.py lint-rsa templates/atomic-campaign-build.example.json

# 6. Validate (dry-run) then atomically apply Google Ads mutations
python3 scripts/gads.py mutate 1234567890 --ops-file ops.json
python3 scripts/gads.py mutate 1234567890 --ops-file ops.json --apply

# 7. Run offline test suite & zero-credential repository guard
python3 evals/run_evals.py
python3 scripts/secret_guard.py .
```

---

## 📂 Repository Map

```text
ad-ex-machina/
├── SKILL.md                                  # Progressive-disclosure skill entrypoint
├── scripts/
│   ├── gads.py                               # Google Ads REST, Keyword Planner & Offline Upload CLI
│   ├── gsuite_telemetry.py                   # Search Console & GA4 Funnel Telemetry CLI
│   ├── research_vault.py                     # Ad Libraries, VoC Harvester & Human RSA Linter
│   ├── triad_router.py                       # Anti-Model-Tampering Protocol (AMTP) Router
│   ├── self_improve.py                       # PII-scrubbed Empirical Self-Improvement Loop
│   ├── secret_guard.py                       # Credential & Customer-ID Leak Scanner
│   └── install.sh                            # Symlink installer for Claude, AGY/Gemini & Codex
├── references/
│   ├── api-access-and-rate-limits.md         # MCC, Developer Token Tiers, RMF & Quota Survival
│   ├── anti-model-tampering.md               # Triad & Solo-Mode Separation of Duties
│   ├── ad-library-and-human-copy.md          # Ethical Ad Stealing, 5-Bucket RSAs & LP UX
│   └── self-improvement-2026-2027.md         # Anthropic, OpenAI & Google 2026-2027 Standards
├── templates/
│   ├── google-ads.yaml.example               # Safe placeholder config (copy to ~/.google-ads.yaml)
│   ├── atomic-campaign-build.example.json    # Single-transaction negative-ID campaign template
│   ├── universal-negatives.json              # Starter DIY/student/free-seeker negative lists
│   └── basic-access-application.md           # Copy-paste Google API Compliance application
└── evals/
    └── run_evals.py                          # Deterministic offline test & security suite
```

---

## License

MIT — Built with precision by **Machina**.
