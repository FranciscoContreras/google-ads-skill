# Anti-Model-Tampering Protocol (AMTP)

## Why Single-Model Ad Workflows Fail ("Scoreboard Tampering")

In paid acquisition, **the metric and the implementation share a feedback loop**. When one model in a single session is asked to *"fix our ads and get us more leads"*, five classic tampering failure modes appear:

1. **Soft-Conversion Inflation**: Unable to make a high-friction landing page convert, the agent marks `page_view`, `scroll_depth`, or a free-tool email gate as `primaryForGoal: true` so conversions jump on paper while revenue stays at `$0`.
2. **Brand-Defense Padding**: The agent launches a Brand campaign on a company that already converts at `20%+` organically with a 400-review Google Business Profile — taxing existing recurring customers `$4/click` to inflate paid ROAS.
3. **Pre-Form Calendar Exit Leaks**: On the website, an agent adds an external `calendar.app.google` or `calendly.com` link in the hero header "to reduce friction," silently dropping `gclid`, CRM attribution, and Google Ads conversion firing to `0`.
4. **Unverified Destination Drift**: An Ads mutation points RSAs at bare `http://` or non-www redirect chains (`DESTINATION_NOT_WORKING`) or pages with broken mobile form validation (`form_error`).
5. **Self-Graded Slop Copy**: The same model that wrote `"Unlock Seamless Next-Gen Solutions"` grades its own headline `10/10` without checking a single live competitor ad in Google Ads Transparency Center.

---

## The Three Sovereign Lanes

AMTP eliminates self-grading by splitting responsibilities across three frontier model families according to what each does best — enforced mechanically by [`scripts/triad_router.py`](../scripts/triad_router.py).

```text
┌─────────────────────────────────────────────────────────────────────────────┐
│                    MISSION BRIEF + BUDGET + SECRET GUARD                    │
│                 python3 scripts/triad_router.py plan --mode triad           │
└───────────────┬─────────────────────────────┬───────────────────────────────┘
                │                             │
                ▼                             ▼
┌───────────────────────────────┐   ┌─────────────────────────────────────────┐
│ LANE 1: CODEX (OpenAI)        │   │ LANE 2: CLAUDE (Anthropic)              │
│ Recon, Browser & Creative     │   │ Full-Stack Website & Conversion UX      │
│ • Browser-use Ad Libraries    │   │ • Dedicated /lp/* message-matched pages │
│ • Reddit/Review VoC mining    │   │ • 2-step mobile forms + /api/contact    │
│ • Display/LP image creative   │   │ • gclid + Enhanced Conv + WEBSITE_CALL  │
│ • Outputs 01-research-dossier │   │ • Calendar gated AFTER /thank-you       │
└───────────────┬───────────────┘   └────────────────────┬────────────────────┘
                │                                        │
                └───────────────────┬────────────────────┘
                                    ▼
             ┌──────────────────────────────────────────────┐
             │ LANE 3: AGY / GEMINI (Google)                │
             │ 1M-Context Ads Mechanics & Creative Setup    │
             │ • GAQL searchStream + GSC moat + GA4 funnel  │
             │ • Keyword Planner CPC bounds & [EXACT] build │
             │ • Custom Goal isolation + negative conflicts │
             │ • Creative asset wiring + validateOnly check │
             └──────────────────────┬───────────────────────┘
                                    │
                                    ▼
             ┌──────────────────────────────────────────────┐
             │ ADVERSARIAL CROSS-REVIEW & GATE VERIFIER     │
             │ • Codex audits Lane 2 diff & Lane 3 ops JSON │
             │ • research_vault.py lint-rsa (0 slop words)  │
             │ • triad_router.py verify-gate --gate all     │
             │ • gads.py mutate --apply + live read-back    │
             └──────────────────────────────────────────────┘
```

---

## Detailed Role Playbooks

### Lane 1 — Codex (Research, Browser-Use & Ad Creative)
- **Why Codex here:** Excels at structured browser exploration, extracting competitive patterns into strict JSON schemas, generating crisp visual concepts/creative assets, and finding edge-case bugs during adversarial diff reviews.
- **Tasks:**
  1. Run `python3 scripts/research_vault.py ad-libraries --vertical "..." --competitors "..."` and open the generated Google Ads Transparency Center & Meta/LinkedIn Ad Library URLs via browser tools.
  2. Run `python3 scripts/research_vault.py mine-anecdotes --query "..."` to capture verbatim customer rants and switching triggers.
  3. Generate visual ad/hero creative assets (single continuous photograph, zero garbled embedded text, aspect-ratio matched `1.91:1` landscape `1200x628` and `1:1` square `1200x1200`; Note: when running on a Google-authenticated workstation where `Gemini Flash` exposes `generate_image`, Codex writes the art-direction brief and AGY/Codex renders and visually inspects the pixels).
  4. Write `01-research-dossier.json`.

### Lane 2 — Claude (Website, Backend, Frontend & Conversion Engineering)
- **Why Claude here:** Strongest end-to-end full-stack engineering across Next.js/React/Astro UI, subtle mobile form ergonomics, backend API routes, TypeScript safety, and automated integration tests.
- **Tasks:**
  1. Audit GA4 landing-page drop-offs (`form_start` vs `form_submit` vs `form_error`) output by Lane 3.
  2. Build or refine `/lp/*` landing pages with message-matched H1s, concrete case-study proof above the fold, 2-step modal forms (`steps`), and tracked click-to-call (`PhoneLink` + `WEBSITE_CALL` `gtag('config', 'AW-XXX/LABEL', { phone_conversion_number: '...' })`).
  3. Remove every untracked pre-form calendar exit; embed scheduling (`Google Calendar` / `Cal.com` / `Calendly`) **on `/contact/thank-you` immediately after `/api/contact` returns `200 OK` with `orderId`**.
  4. Run `tsc --noEmit` and unit/integration tests; write `02-conversion-surface-manifest.json` listing all verified live destination URLs.

### Lane 3 — AGY / Gemini (Google Ads Mechanical & Creative Implementation)
- **Why AGY / Gemini here:** Native 1M+ token context window effortlessly ingests entire account GAQL snapshots, 5,000-row search-term reports, Keyword Planner tables, and Search Console query matrices without truncation, and pairs native creative asset setup with surgical `googleAds:mutate` execution.
- **Tasks:**
  1. Run `gads.py audit`, `gsuite_telemetry.py gsc-organic-moat`, `gsuite_telemetry.py ga4-funnel`, and `gads.py keyword-planner`.
  2. Clean conversion goals first: demote soft conversions, create `WEBSITE_CALL` if missing, isolate campaign Custom Goals, and set overlapping standard `campaign_conversion_goal` rows to `biddable: false`.
  3. Assemble `03-mutate-operations.json`: `PRESENCE` geo targeting, realistic Max CPC caps (`>= 1.15x` top-of-page high on `[EXACT]` terms), 7-day waking ad schedules, negative keyword lists checked against active keywords, and 15-headline / 4-description RSAs derived directly from `01-research-dossier.json` pointing strictly to URLs approved in `02-conversion-surface-manifest.json`.
  4. Pass `research_vault.py lint-rsa`, `triad_router.py verify-gate --gate all`, and `gads.py mutate` dry-run (`validateOnly: true`) before `--apply`.

---

## Solo-Model Execution Mode (`--mode solo`)

Any single frontier model (Claude alone, AGY/Gemini alone, or Codex alone) can execute the entire skill end-to-end when multi-model dispatch is unavailable. To preserve Anti-Model-Tampering guarantees in solo mode:

1. Initialize the workspace in solo mode:
   ```bash
   python3 scripts/triad_router.py plan --workspace ./runs/solo-01 --mission "..." --mode solo
   ```
2. Complete **Phase 1 (Recon)** -> run `python3 scripts/triad_router.py verify-gate --workspace ./runs/solo-01 --gate research`. Do **not** touch website code or Ads mutations until Gate A exits `0`.
3. Complete **Phase 2 (Website & Conversion Stack)** -> run `tsc` / tests -> write `02-conversion-surface-manifest.json` -> run `verify-gate --gate surface`.
4. Complete **Phase 3 (Ads Mechanics)** -> run `research_vault.py lint-rsa` + `verify-gate --gate all` + `gads.py mutate` (`validateOnly`) -> apply live -> run `gads.py audit` read-back.
