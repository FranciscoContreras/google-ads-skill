# Review Gates

## Why one model should not grade its own work

In paid acquisition the metric and the implementation share a feedback loop. When a single model in a single session is asked to "fix our ads and get us more leads", these failures show up:

- **Soft-conversion inflation.** Unable to make a high-friction landing page convert, the agent marks `page_view`, `scroll_depth` or a free-tool email gate as `primaryForGoal: true`, so conversions rise on paper while revenue stays flat.
- **Brand-defense padding.** The agent launches a Brand campaign for a business that already converts well organically, paying for clicks it would have received for free.
- **Untracked exits before the form.** On the website, an agent adds an external booking link (for example a Calendly or Google Calendar link) to the hero "to reduce friction". Paid visitors leave before `gclid` is captured or a conversion fires.
- **Unverified destinations.** An ads change points RSAs at `http://` URLs, redirect chains or pages whose forms throw validation errors.
- **Self-graded copy.** The model that wrote a generic headline rates it highly without looking at a single live competitor ad.

The gates below do not need a second model. They need a written artifact at each handoff and a deterministic check, [`scripts/triad_router.py`](../scripts/triad_router.py), that the artifact is complete.

## The three lanes

| Lane | Suggested model | Output artifact |
| :--- | :--- | :--- |
| Research | e.g. Codex | `01-research-dossier.json` |
| Site and tracking | e.g. Claude | `02-conversion-surface-manifest.json` |
| Ads changes | e.g. Gemini or Antigravity | `03-mutate-operations.json` |

The models are suggestions: use whatever you have. With one model, run the lanes in order (`--mode solo`, the default). With several, give each lane to a different one (`--mode triad`) so the author of a change is not its only reviewer.

```bash
python3 scripts/triad_router.py plan --workspace ./runs/r1 --mission "Lead generation for commercial HVAC repair"
```

### Research

- Ad libraries: `python3 scripts/research_vault.py ad-libraries --vertical "..." --competitors "..."`, then open the generated Google Ads Transparency Center, Meta and LinkedIn URLs.
- Buyer language: `python3 scripts/research_vault.py mine-anecdotes --query "..."` plus competitor reviews.
- Creative briefs for any display or landing-page imagery.
- Write `01-research-dossier.json`.

### Site and tracking

- Review the GA4 landing-page funnel (`gsuite_telemetry.py ga4-funnel`): form starts, submits and errors.
- Landing pages matched to the ad group, a short mobile form, and tracked click-to-call (a Google Ads call-forwarding number swapped in on paid clicks).
- No outbound booking or scheduling link before the lead form. Put scheduling on the post-conversion page, after the lead form endpoint has returned success and the conversion has fired.
- Run the site's own type checks and tests, then write `02-conversion-surface-manifest.json` listing every verified landing URL and setting `no_untracked_exits_before_conversion` to `true`. The older key `pre_form_calendar_leaks_removed` is still accepted.

### Ads changes

1. Run `gads.py audit`, `gsuite_telemetry.py gsc-organic-moat`, `gsuite_telemetry.py ga4-funnel` and `gads.py keyword-planner`.
2. Clean conversion goals first: demote soft conversions, add call tracking if missing, isolate campaign custom goals, and set overlapping standard `campaign_conversion_goal` rows to `biddable: false`.
3. Assemble `03-mutate-operations.json`: `PRESENCE` geo targeting, a max CPC cap above the top-of-page high estimate for exact terms (a rule of thumb is 1.15 times), negative keywords checked against active keywords, and RSAs that point only at URLs listed in the conversion surface manifest.
4. Pass `research_vault.py lint-rsa`, `triad_router.py verify-gate --gate all` and the `gads.py mutate` dry run (`validateOnly: true`) before `--apply`.

## Gates

| Gate | Command | Passes when |
| :--- | :--- | :--- |
| Research | `verify-gate --gate research` | the dossier lists at least 2 competitor ads and 3 buyer quotes |
| Surface | `verify-gate --gate surface` | the manifest lists landing URLs and `no_untracked_exits_before_conversion` is true |
| Ads | `verify-gate --gate ads` | every RSA in the operations file lints clean and points to an approved URL |

`verify-gate` also runs `secret_guard` on the workspace first. Do not start the next stage until the previous gate exits 0.

## Solo mode

1. Initialize the workspace: `python3 scripts/triad_router.py plan --workspace ./runs/solo-01 --mission "..."`.
2. Finish research, then run `verify-gate --workspace ./runs/solo-01 --gate research`. Do not touch site code or ads changes until it exits 0.
3. Finish the site and tracking work, run the site's checks, write the manifest, then run `verify-gate --gate surface`.
4. Finish the ads changes, run `research_vault.py lint-rsa`, `verify-gate --gate all` and the `gads.py mutate` dry run, apply, then read the result back with `gads.py audit`.
