# Changelog

All notable changes to this project are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses [Semantic Versioning](https://semver.org/).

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
