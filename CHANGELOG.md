# Changelog

All notable changes to this project are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses [Semantic Versioning](https://semver.org/).

## [2.0.1] - 2026-12-20

A documentation release. The README and the docs said several things the code does not do; this release makes the words match the code and adds tests that keep the README's printed output true.

### Corrected

- **Negative keywords.** The README said new negatives are "checked against your active keywords before they go in". Nothing in the tool does that. It now says the skill tells the agent to make that check, that `mutate` does not enforce it, and that the audit's `negative_blocks_active_keyword` check reports a conflict after the change. SKILL.md, the search-terms tutorial and the review-gates reference say the same.
- **Handed-off models.** The README said they "never change your account", and SKILL.md that they "never write to the account". They run as your user and can read `~/.google-ads.yaml`; what keeps the apply step with you is their brief and the dry-run-and-checksum rule. The README, SKILL.md and the review-gates reference now say that, and that a handoff sends the stage's brief to that model's vendor. The README names exactly what is removed from their environment (`GOOGLE_APPLICATION_CREDENTIALS` and every `GOOGLE_ADS_*` variable except the three locale settings) and what is kept.
- **Multi-model builds.** The wording promised a different model family for every stage. It now says what happens with three families installed (each stage its own), two (site work and ads changes on different families, research sharing one, every stage reviewed by the other family) and one (the base model does every stage, the gates check the files, no second-family review), in the README, SKILL.md and the review-gates reference. `GOOGLE_ADS_SKILL_MODELS` is described as the allow-list it is.
- **Supported agents.** The README named Cursor, GitHub Copilot and OpenCode, which nothing in the repository shows. It now names the routes the repository carries files for (the Claude Code plugin, the Gemini CLI extension manifest and `install.sh` with its two install paths), leads with the third-party `npx skills add` route, checked with version 1.11.0, which installs the skill folder only, and says what any other agent needs to use the skill.
- **The linter demo.** The README showed 6 hard errors and 2 warnings where the linter prints 12 and 4. It now shows the full output and the exit status.
- **The Data Manager API** was missing from every list of APIs to enable. It is now in the README, the connect tutorial and its `gcloud` command, the offline-conversions tutorial, the access and security references, and the `gads.py onboarding` steps.
- **Lead columns.** `lead-schema.md` listed the stored lead columns and the offline-conversions tutorial the upload columns, without saying which file the tool reads. Both now point at one header row.
- **The opening promise.** The first sentence said nothing changes until "you have confirmed it", which the tool cannot enforce on an agent. It now says what the tool enforces: a change applies only with a plan Google has validated and the checksum of that plan. The social preview carries the same sentence.
- **Search Console and GA4.** `gsuite_telemetry.py` was said to compare its data "with paid keywords"; no subcommand reads them. The README now says it lists the queries a site ranks for and compares paid and organic conversion rates, and that the agent does the comparison with paid keywords.
- **After exit 7 from `feedback.py send`** the README gave the general advice; it now gives the feedback loop's own procedure: check the account, then `feedback.py resolve` each held item, never resend.
- **Smaller statements.** Developer tokens are described as the reference does (sunset on September 9, 2026, ignored if sent, to be rejected in a future version, never sent by this tool) in the README, SKILL.md and the connect tutorial. Keyword Planner needs Basic or Standard. An unsourced definition of AI Max is gone. Two feedback stages may share a conversion action (the plan warns), consent may come from a mapping default, only the lead conversion waits for the server, the linter checks rules without predicting Google's review, and `human_conversion_score` is explained.
- **The illustrative safe-write example** sat inside the section that promises every command runs offline from a clone; it now has its own section next to Safety.
- `CONTRIBUTING.md` gives paths from the repository root and says how to update a README output block.
- The Claude apps archive is named after the tag (`google-ads-vX.Y.Z.zip`), the feedback schedule is described as printing a job rather than installing one, the live-request rule names its two exceptions (a 401 and a retryable 429), and the README gives the exit codes and what to do after 6 or 7.

### Added

- `skills/google-ads/assets/examples/leads.csv`, a sample offline-conversions file with made-up leads, and a "Try it without an account" section in the README with three offline commands and their real output.
- `tests/test_readme.py`, which runs every command the README prints and compares the output with the page, replays the illustrative safe-write run through the offline test transport, and checks that every relative link in the Markdown files resolves.
- `CODE_OF_CONDUCT.md` (Contributor Covenant 3.0), an issue-template `config.yml` that routes vulnerabilities to private reporting, a terminal capture and a social preview image under `docs/assets/`.

### Changed

- `page_check.py` treats placeholder ids and labels (X runs in either case, all zeros, words such as `YOUR_ID`, `LABEL` and `CALL_CLICK_LABEL`) as unfilled: the Google tag, conversion id and conversion event checks name the placeholder they found, never pass without a real id, and mention a placeholder left beside a real one.
- CI runs `ruff format --check`, which CONTRIBUTING already required. The pull request template lists the secret scan CI runs, and the bug form asks for the skill version and the agent.

## [2.0.0] - 2026-12-20

A safety and correctness release. Existing commands no longer invent money, mix credentials, turn campaigns on unnoticed, accept a live write that was never validated, repeat an ambiguous live write, or report a partial failure as success, and nothing assumes a US, USD or English account. Output shapes and the write rules change, hence the major version.

### Breaking changes

- **A live write needs a recorded dry run of exactly that plan, and each dry run allows one live run.** `gads.py mutate --apply`, `gads.py offline-upload --apply` and `conversions.py upload --send` are refused unless a dry run of the same input, accounts, credential and API version succeeded on this machine in the last 24 hours and has not been used yet. Computing the checksum yourself no longer works. To apply again, run the dry run again. Applying from another machine is refused.
- **`--confirm <checksum>` is required on both uploaders**: `gads.py offline-upload --apply --confirm <checksum>` and `conversions.py upload --send --confirm <checksum>`. No refusal message prints the checksum any more; take it from the dry run's output.
- **No implicit market.** Keyword Planner needs `--geo` and `--language` (or `GOOGLE_ADS_DEFAULT_GEO` / `GOOGLE_ADS_DEFAULT_LANGUAGE`, or `default_geo` / `default_language` in the config file); the old US and English defaults are gone. Phone numbers without a leading `+` need a country code (`--country-code`, `GOOGLE_ADS_PHONE_COUNTRY_CODE` or `phone_country_code`); without one they are skipped with a warning instead of being read as North American.
- **No invented money.** The legacy uploader no longer sends 150.0 USD when a row has no value. Value and currency travel as a pair in both uploaders: give both or neither.
- **Renamed money keys and a planner envelope.** `cost_usd` is now `cost`; `top_of_page_cpc_low_usd`, `top_of_page_cpc_high_usd` and `recommended_max_cpc_cap_usd` drop the `_usd`. `keyword-planner` prints `{"schema_version": 2, "currency", "results", "warnings"}` in both modes, and `search-terms` adds `schema_version`, `currency` and `warnings`. A missing CPC estimate is `null`, not `0`, and amounts are no longer rounded to cents.
- **Strict customer ids.** Account arguments accept ten digits or `123-456-7890` and nothing else, in both scripts. Conversion action ids must be positive whole numbers.
- **New exit codes.** `6` partial failure and `7` outcome unknown, in `gads.py` and `conversions.py`. Exit 7 means the request went out and no definite answer came back: read the account back before doing anything else.
- **No abbreviated flags.** `--appl`, `--conf` or `--s` are errors; spell flags out.
- **Operations are checked before a plan is built.** An update needs an `updateMask` that covers every field it sets; wildcard masks, two wrappers or two actions in one operation, duplicate JSON keys, a top-level `geoTargetConstant` on a campaign criterion, and `--partial-failure` with temporary ids are refused.
- **Status and flag values are checked.** On campaigns, ad groups, ads, keywords and campaign criteria, `status` must be exactly `ENABLED`, `PAUSED` or `REMOVED`; `null`, numbers, lower case and unknown names are refused before a plan is built. A new campaign counts as turned on unless its status is `PAUSED` or `REMOVED`. `negative`, `explicitlyShared` and the `networkSettings` flags must be `true` or `false`, and `advertisingChannelType` must be a channel name such as `SEARCH`.
- **Telemetry output is wrapped.** `gsuite_telemetry.py gsc-sites` prints its list under `sites` and `ga4-properties` under `properties`, and both, with `ga4-funnel`, mark their output as untrusted third-party text.
- **Audit outcomes.** `applied_with_partial_failure` is now `partial_failure`, and the vocabulary is closed (see `references/account-audit.md`). Refusals record `validate_only: null`.
- **`conversions.py status`** renames `events_ingested` to `records_submitted`, reports the newest attempt even when its outcome is unknown, and exits non-zero for a failed or partially failed request.

### Added

- `write_guard.py`: shared approval records, private-file helpers and input checks for every live write.
- `feedback.py`, a conversion feedback loop. It reads a CRM or spreadsheet export through a mapping written once (`init` writes a commented template), works out which lead stages Google has not received, and plans one Data Manager batch per conversion action with a single plan checksum (exit 8 when a plan is waiting). The plan shows per stage and currency the exact count, total, smallest, median and largest value, and flags a largest value over 100 times the median; it lists rejected, changed and held items even when nothing is new, and warns on every plan that starts with no send history, when two stages share a conversion action, and when sent stages now name another action. `send` needs that checksum and goes through `conversions.py`'s guarded path. State per transaction id, one history per operating account, records what was received, holds anything unknown for a decision (`resolve`), reports a changed value instead of resending it, and remembers every label a stage key has matched, so a key renamed in one step or several is refused unless the new stage declares `takes_over`. `status --online` follows each request until Google gives a final answer. `setup` is a read-only checklist that prints no export text unless asked with `--list-columns`, and `schedule` prints a daily plan job for launchd, systemd, cron or Task Scheduler without installing it. See `references/conversion-feedback-loop.md` and `docs/tutorials/close-the-loop.md`.
- `conversions.py` exposes `make_plan`, `dry_run`, `live_run` and `fetch_request_status` for use in process. The command-line behaviour and output are unchanged; `live_run` recomputes the checksum of what it is about to send and refuses a plan changed after its dry run.
- Next.js template: an opt-in lead forwarder (`lib/lead-forwarder.ts`). With `LEAD_WEBHOOK_URL` and `LEAD_WEBHOOK_SECRET` set, `saveLead` posts the lead to an HTTPS webhook with a bearer secret and accepts it only on a 2xx reply of at most 64 KB carrying a short printable id; without them it still fails until connected.
- `assets/tracking/lead-schema.md` shows the `feedback.py` mapping for an export of the lead table.
- `--event-source` on `conversions.py lint`, `build` and `upload` (`WEB`, `APP`, `IN_STORE`, `PHONE`, `MESSAGE`, `OTHER`; default `WEB`), overridable per row.
- `references/security-and-setup.md`: setting up the OAuth client, where credentials live, rotation, what the write checks protect against and what they do not, and what to do after a leak.
- Plan lines name every target resource, show each masked field with its new value or as cleared, and show bids, budgets with their monthly charging limit, networks, location settings, goal flags, URLs and ad text, with exact amounts in the account currency when known.
- Plan warnings for turning on an existing campaign, ad group, ad or keyword, and for new children created on under an existing campaign.
- Plan warnings for a Search campaign on the Display Network or search partners, a removed criterion that may be a negative or an exclusion, a change to conversion goals, and a change to a budget the batch shows is shared.
- `gads.py setup` (and `setup --non-interactive`): an offline JSON checklist of the install, with a fix for each open item. It reads no input, opens nothing, writes nothing and makes no request, and it states that spend limits are not enforced in this release.
- `gads.py doctor --offline`, and `security_warnings` and `notes` in both doctor modes.
- `page_check.py` reports the page's HTTP status and redirect chain as `http_status`; a 404 or 500 fails the run even when every tag is in place.
- The review gates hash the reviewed artifact (`artifact_sha256`), record the run mode outside the workspace, take a monthly budget only with its currency, and rescan the workspace before a handoff.
- `AttributionCapture` for the Next.js template, so the click id survives navigation from the landing page to the form.

### Changed

- A live request is sent once. A 5xx, timeout, dropped connection or unreadable response is recorded as `unknown`, never retried and never sent to another API version. A 401 refreshes the token once.
- Partial failure is reported with submitted, succeeded and failed counts and the failing operations or rows, for `mutate` and both uploaders.
- The audit log records the intent before every live request; if it cannot be written, nothing is sent.
- A Data Manager upload validates every chunk before sending any, and stops at the first chunk that is not accepted, saying which rows were sent.
- Consent: the two signals are read independently in both uploaders; a row with ad user data denied is never sent; rows without ad user data consent get a warning and the summary counts granted, denied, unspecified and dropped rows.
- The legacy uploader sends every click id it has, requires a UTC offset on conversion times, refuses more than 2,000 rows, and reads Google's partial-failure response instead of reporting the input count.
- The access-token cache and the query cache are tied to the credential in use; an incomplete OAuth configuration is an error instead of falling back to application-default credentials.
- Private files (token cache, audit log, ledger, approvals, credential file) are created with mode 0600 from the first byte; directories the tool creates are 0700, and existing directories keep their mode. A group- or world-readable audit log or ledger is tightened to 0600.
- `secret_guard.py` detects `customers/<ten digits>` resource names in strict mode, scrubs every token shape it detects on every line ending it recognises, and exempts only its own file. It now reads UTF-16 and other non-UTF-8 files instead of skipping them, scans `.cache/`, lists the symlinks and directories it skipped, and exits 5 with `INCOMPLETE` when a file or directory could not be read.
- Phone numbers without a leading `+` become E.164 only when a country code is set and the number has exactly one valid reading, from one table of national formats shared by the upload tools and the tracking templates.
- The tracking templates write click-id cookies only once `ad_storage` is granted, set `user_data` only once `ad_user_data` is granted, take one attribution snapshot per page and send both consent states with the lead.
- In the tracking templates, call conversions and phone-number clicks are separate settings, both off by default.
- `gsuite_telemetry.py` windows cover exactly the requested number of days, and the GA4 metric is `key_events_per_100_sessions`, which can no longer be read as a rate above 100%.
- `--days N` covers exactly N dates, in the account's time zone when known.
- The location criterion in `assets/atomic-campaign-build.example.json` uses Google's `location.geoTargetConstant` shape and `PRESENCE` for exclusions.
- Audit wording follows what each check can know: overlapping custom and standard goals are a MEDIUM item to review, a CPC cap below top-of-page estimates is HIGH and no longer described as junk auctions, a disapproved ad no longer counts towards RSA coverage, and an empty upload-diagnostics result no longer reads as "no uploads". Campaigns are grouped by id, so two campaigns with one name are reported separately.
- The Keyword Planner CPC-cap heuristic warning explains that Google's low and high figures are the 20th and 80th percentiles of historical top-of-page bids.
- The rate limiter reserves its slot under a file lock and sleeps outside it.
- The language-criterion warning names January 2027, the month Google's deprecations page gives, with the link.
- `page_check.py`'s `form_click_ids` check requires hidden `gclid`, `gbraid` and `wbraid` inputs on every form that can submit a lead, not just one; search and login forms are skipped, and a check that depends on a `<script>` left open at the end of the page reports `unknown`.
- `page_check.py` matches click-id inputs by exact name, case-insensitively, including nested names such as `lead[gclid]`; look-alikes such as `gclid_field` no longer count.
- `page_check.py` ignores forms inside `<noscript>`.

### Removed

- The advice that resending a Data Manager upload is safe because of the transaction id. Google treats a repeated transaction id as an adjustment that can overwrite the recorded value.

### Fixed

- The tracking templates fire a conversion only for a 2xx response with a real lead id, and a tracking error can no longer turn a saved lead into an error shown to the visitor.
- The lead endpoint drops malformed or oversized click ids and lists them in `dropped_fields` instead of truncating them.
- `page_check.py` no longer counts Google tags, conversions or consent defaults found only in HTML or JavaScript comments, non-JavaScript script blocks, `<template>` (nested ones included), `<textarea>` or attribute values, and a `tel:` link inside `<template>` is not counted as a phone link. A result that depends on a JavaScript construct it cannot read reports `unknown` instead of `pass`.
- `page_check.py` reads each page in one linear pass of its own, so a page of repeated unclosed tags or attribute quotes can no longer hang it. On Python 3.11 the standard HTML parser it used before could take minutes on such a page.
- `page_check.py` counts inputs tied to a form by the `form` attribute, and a malformed URL in a page no longer crashes it.
- `triad_router.py verify-gate` and `handoff` report a malformed `review-gates-manifest.json` field instead of crashing.
- In the conversion-surface manifest, `no_untracked_exits_before_conversion: false` can no longer be overridden by the older `pre_form_calendar_leaks_removed` key.
- In the tracking templates, a click timestamp cookie that is unreadable or dated in the future no longer stops new click ids being saved.
- `research_vault.py lint-rsa` returns a failed result instead of raising on malformed input.
- `gsuite_telemetry.py` uses credentials from the environment when no config file exists, and falls back to gcloud application-default credentials only when there are none.
- A phone number with a leading `+` and a country code from the national-format table is checked against that country's format: a trunk zero after the country code, or too many or too few digits, rejects it.
- Click ids and transaction ids must be text or whole numbers in both uploaders; any other JSON value rejects the row.
- A TLS error, or any unexpected error after a Data Manager chunk was sent, ends the run as `unknown` (exit 7) with the sent, unknown and not-sent rows named, instead of a traceback.
- `conversions.py status --login-account` is checked like the other account flags.
- A response of an unexpected shape after a live `mutate` or legacy upload is recorded as `unknown` (exit 7) instead of ending in a traceback.
- A token request that fails on the network or returns no access token ends with an `error:` line instead of a traceback.
- A damaged rate-limit or API-version cache file is ignored and rebuilt instead of stopping every command.
- The query cache keeps answers for different linked accounts apart.
- The legacy uploader refuses a file in which every row was dropped, and reads only ASCII digits in conversion times and ids.
- The checksum file written beside an operations file is private (0600).
- In an update plan, micros amounts nested under a masked field show as amounts in the account currency.
- `gads.py` and `conversions.py` send a request that changes something only from the checked write path, even when called from other code: any other POST must be a validate-only call or a known read, and a percent-encoded request path is refused.
- `mutate` and the legacy uploader report `applied` only when Google's answer accounts for every operation or row; any other answer is `unknown` (exit 7). A Data Manager chunk answered without a request id is `unknown` too.
- Email, phone, name, postal code and country fields must be text (a whole number is accepted for phone and postal code); a list or object is skipped with a row warning instead of being hashed as text, in both uploaders.
- `secret_guard.py` also finds tokens in UTF-16 and UTF-32 files that have no byte-order mark.
- `doctor`, the search commands and `keyword-planner` end with an `error:` line when Google's answer has an unexpected shape.

## [1.1.0] - 2026-11-30

### Added

- Multi-model builds by default. `triad_router.py` detects Claude Code, Codex, Gemini CLI and Antigravity (`models`), gives research, site and tracking work, and ads changes to different model families, and assigns each stage a reviewer from another family. `handoff --run` starts the assigned model headless with its sandbox and approvals on; a missing or failing model falls back to the base model (exit 10). In multi mode every gate needs an approved review from a different family.
- `GOOGLE_ADS_SKILL_MODELS` and `--models` limit which models are used; `none` forces the base model alone.

### Changed

- `plan` defaults to `--mode auto` (multi-model when two or more families are available, otherwise the base model). `triad` remains an alias of `multi`.
- GitHub Actions bumped to checkout v7.0.1, setup-python v7.1.0 and ruff-action v4.1.0; Dependabot now groups action updates into one weekly pull request.

## [1.0.0] - 2026-11-29

First release as `google-ads-skill` (previously `ad-ex-machina`).

### Added

- Agent Skills layout in `skills/google-ads/`, a Claude Code plugin marketplace, a Gemini CLI extension manifest, `npx skills add` support, and `install.sh` for clones.
- `gads.py auth`: browser sign-in with a loopback redirect and PKCE that saves the refresh token to `~/.google-ads.yaml` with mode 0600. One token covers Google Ads, read-only Search Console and GA4, and the Data Manager API.
- Propose and confirm for every write: `gads.py mutate` validates with Google and prints a plan and checksum, applies only with `--apply --confirm <checksum>`, and refuses to create an enabled campaign without `--allow-enabled`.
- A local audit log of every dry run and change, with Google request IDs, at `~/.local/state/google-ads-skill/audit.jsonl`.
- `gads.py changes` for the last 30 days of change history.
- Audit checks for broad match outside Smart Bidding, RSA coverage, AI Max status and search terms, Performance Max asset group strength, recommendation auto-apply, call-only ads before their February 2027 shutdown, and offline upload health. Each check runs on its own and cites a Google source.
- `page_check.py`: a landing-page tracking checker for the Google tag, consent-mode order, conversion setup and timing, click-ID capture, call tracking and tag loading, with private-address blocking.
- `conversions.py`: offline conversion uploads through the Data Manager API, with local checks, hashing, consent handling, validate-only by default, a request ledger and status lookups.
- Copyable tracking code in `assets/tracking/` for plain HTML and the Next.js App Router, plus a lead schema for CRMs.
- `lint-rsa` accepts one spec, a list of specs or a mutate file, with good and bad example ads.
- Five tutorials in `docs/tutorials/`.
- CI on Python 3.11 to 3.14 with pinned actions, Dependabot, issue and pull request templates, and a release workflow that attaches `google-ads-<version>.zip` for the Claude apps.

### Changed

- Developer tokens are no longer required or sent. Google retired them on 2026-09-09; access now follows the Google Cloud project of the OAuth client.
- Setup follows Google's Cloud Console access flow (Test, Explorer, Basic, Standard), including Explorer's Keyword Planner restriction.
- The Google Ads API version is pinned to v26, with a fallback when a pinned version is sunset.
- Retries follow Google's rules: transient errors and short rate limits are retried, a spent daily quota is not, and a live write is never retried after a network error.
- Search terms and other third-party text come back marked as untrusted data.
- GA4 funnel event names are flags, and an event the property never records is reported as `not_tracked` instead of zero.
- Review gates default to solo mode and use plain names.
- Python 3.11 is the minimum version.

### Removed

- The Basic access application template, which targeted a Google form retired on 2026-09-09.
- Manual language targeting from the example campaign, which Google no longer supports on Search campaigns.
- Agency-specific examples and unsourced claims about vendor standards.
