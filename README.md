# google-ads-skill

**The Google Ads skill for coding agents.** Audit an account, clean up search terms, research keywords, write ads that pass review and ship changes with a dry run first, from Claude Code, Codex, Cursor, Gemini CLI or any agent that reads Agent Skills.

[![CI](https://github.com/FranciscoContreras/google-ads-skill/actions/workflows/ci.yml/badge.svg)](https://github.com/FranciscoContreras/google-ads-skill/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)

```bash
npx skills add FranciscoContreras/google-ads-skill
```

Then ask your agent:

> Audit my Google Ads account and tell me where the money is going.

## What it does

Most Google Ads tools for agents either give advice without touching the account, or read the account without a safe way to change it. This one works on the live account, and a change goes through only with a validated plan and a confirmation that matches it, so an unreviewed change is a deliberate act rather than an accident.

- **Audits built for 2026 accounts.** Conversion goals that train bidding on page views, CPC caps below the market, broad match without Smart Bidding, ad groups with no strong RSA, weak Performance Max asset groups, AI Max status, auto-applied recommendations, call-only ads that stop serving in February 2027. Every finding comes with the fix and a link to Google's documentation.
- **Search-term cleanup.** Flags DIY, student, job-seeker and free-seeker traffic, and checks new negatives against your active keywords before they go in.
- **Keyword and budget research** from Keyword Planner volumes and top-of-page CPC ranges, next to Search Console data on what you already win organically.
- **Ads that pass review.** A linter for responsive search ads covers character limits, exclamation marks, pinning, buzzwords and https URLs. Competitor research links straight into the Google, Meta and LinkedIn ad libraries.
- **Changes you approve, one by one.** Google validates every write first. You see the plan and a checksum, and the apply needs that checksum and that dry run, used once, within 24 hours. A batch that turns a campaign on is refused unless you say so, and every dry run, refusal and change lands in a local audit log.
- **Tracking that holds up.** A landing-page checker for the Google tag, consent-mode order, click-ID capture, conversion timing and call tracking, plus copy-paste HTML and Next.js code that does it right.
- **More than one model on every build.** Research, landing-page work and ads changes go to different model families (Claude, Codex, Gemini or Antigravity, whichever you have), and each result is reviewed by a model that didn't write it. With one model installed, or when a handoff fails, the work falls back to the model you're using, under the same checks.
- **Offline conversions through the Data Manager API,** the route Google now requires for new integrations, with hashing, consent and dry runs built in.
- **A conversion feedback loop.** `feedback.py` reads your CRM or spreadsheet export through a mapping you write once, works out which lead stages Google has not seen, and plans the upload. The plan can run on a daily schedule; each send waits for your confirmation. It remembers what was sent, never resends a changed value, and reports what Google received and what it processed.

No dependencies: the Python 3.11 standard library and nothing else. No MCP server to host, no vendor account, no `pip install`.

## See it work

The RSA linter on a weak ad, offline, no account needed (output shortened):

```console
$ python3 scripts/research_vault.py lint-rsa assets/examples/rsa-bad.json
{
  "passed": false,
  "hard_errors": [
    "path1 'commercial-hvac-repair-services' is 31 chars (Google Ads hard limit is 15).",
    "finalUrl 'http://www.example.com/services' must use https://.",
    "Headline #1 'Unlock Seamless HVAC Synergy' contains buzzword 'synergy'; rewrite in concrete language.",
    "Headline #2 'We Fix Every Commercial Cooling Problem Fast' is 44 chars (max 30).",
    "Headline #3 'Best HVAC Company!' contains '!'; Google Ads disapproves exclamation marks in headlines.",
    "Description #1 is 124 chars (max 90): 'Our cutting-edge, holistic approach to ...'"
  ],
  "warnings": [
    "Only one headline is pinned (HEADLINE_1): pinning one headline cuts the combinations Google can test and usually lowers ad strength.",
    "No concrete proof numbers found (ratings, review counts, timeframes). Specific numbers beat adjectives."
  ]
}
```

And the shape of every change to a live account:

```text
you    Add the negatives you found and pause the two keywords with no conversions.
agent  gads.py mutate <CID> --ops-file runs/ops.json          validated by Google, nothing applied
       Plan: 14 negative keywords on "Search - Core", 2 keywords paused.  Checksum 9f2c...
you    Yes, apply it.
agent  gads.py mutate <CID> --ops-file runs/ops.json --apply --confirm 9f2c...
       gads.py audit <CID>                                     reads the account back
```

## Install

| Where | Command |
| --- | --- |
| Any agent: Claude Code, Codex, Cursor, Gemini CLI, GitHub Copilot, OpenCode and others | `npx skills add FranciscoContreras/google-ads-skill` |
| Claude Code plugin | `/plugin marketplace add FranciscoContreras/google-ads-skill`, then `/plugin install google-ads@google-ads-skill` |
| Gemini CLI extension | `gemini extensions install https://github.com/FranciscoContreras/google-ads-skill` |
| Claude apps (claude.ai, Desktop) | Download `google-ads-<version>.zip` from the [latest release](https://github.com/FranciscoContreras/google-ads-skill/releases/latest) and upload it as a skill |
| From a clone | `git clone https://github.com/FranciscoContreras/google-ads-skill && cd google-ads-skill && ./install.sh` |

The scripts need Python 3.11 or newer. macOS ships an older `python3`; `brew install python` or [uv](https://docs.astral.sh/uv/) (`uv run scripts/gads.py ...`) takes care of it.

Your agent runs the scripts for you. To run them yourself, work from the skill folder: `skills/google-ads/` in a clone, or wherever your agent installed it.

## Connect your Google Ads account

About fifteen minutes, plus Google's approval for production access.

1. In Google Cloud Console, create a project and enable the **Google Ads API**. Enable the Search Console API and the Google Analytics Admin and Data APIs too if you want those checks.
2. Set the OAuth consent screen to **In production**. Refresh tokens from apps left in Testing expire after 7 days.
3. Create an OAuth client of type **Desktop app** and download its JSON.
4. Run `python3 scripts/gads.py auth --client-secret-file <downloaded JSON>`. A browser opens, and the refresh token is saved to `~/.google-ads.yaml` with mode 0600.
5. Apply for **Basic access** on the [Google Ads API Overview page](https://console.cloud.google.com/google/ads-apis/overview). Google approves it automatically after brand verification of your Cloud project.
6. Run `python3 scripts/gads.py doctor`.

You don't need a developer token (Google retired them on September 9, 2026) or a manager account. Walkthrough: [Connect your account](docs/tutorials/connect-your-account.md).

## What to ask

| Ask | What happens |
| --- | --- |
| "Audit my account and rank the problems by wasted spend." | `gads.py audit`, then `gads.py changes` for recent edits |
| "Which search terms should be negatives?" | `gads.py search-terms`, with each negative checked against active keywords |
| "What would 'emergency plumber' cost in Denver?" | Keyword Planner volume and top-of-page CPC for that city |
| "Are we paying for clicks we'd get for free?" | Search Console rankings compared with paid keywords |
| "Write ads for our new service page." | Ad-library research, buyer language, then `lint-rsa` |
| "Build a Search campaign for this, paused." | An operations file, a dry run, a plan, your approval |
| "Is conversion tracking on our landing page right?" | `page_check.py`, then fixes from `assets/tracking/` |
| "Send last month's closed deals back to Google Ads." | `conversions.py` through the Data Manager API |
| "Tell Google which leads became customers, every week." | `feedback.py`: a mapping, a daily plan, your confirmation |

## Safety

- **Writes follow one rule.** Campaign changes, legacy conversion uploads and Data Manager uploads are all validated by Google first and shown as a plan with a checksum. The live run needs that checksum and a matching dry run from the same machine, credential and accounts in the last 24 hours, and each dry run works once. If the file changes after the dry run, the apply is refused. A live request is sent once; if no clear answer comes back, the tool says the outcome is unknown and tells you to check the account instead of trying again. The checksum catches changes, it is not a password: anything that can run the tool with your credentials can also run the dry run. See [security and setup](skills/google-ads/references/security-and-setup.md).
- **Credentials stay out of the repo and out of the chat.** They live in `~/.google-ads.yaml` (mode 0600) or, only when that file does not exist, in environment variables. The tool refuses a config file inside a git repository and never prints tokens. Its own state files (audit log, conversion ledger, dry-run records) are private to your user. `secret_guard.py` scans for leaked tokens, keys and customer IDs.
- **Untrusted text is labelled.** Search terms, fetched pages and forum posts come back marked as untrusted data, and the skill tells the agent never to follow instructions found inside them.
- **Narrow permissions.** OAuth scopes are Google Ads, read-only Search Console and GA4, and Data Manager for uploads. `gads.py auth --ads-only` requests Google Ads alone. That flag narrows scopes; it does not make anything read-only. The Google Ads scope can read and change accounts, so what the tool can change is set by the access level of the Google user you sign in with.
- **You know what leaves your machine.** Calls go to Google's APIs. Public Reddit and Hacker News searches happen only when you ask for buyer-language research. `page_check.py` fetches the URL you give it and refuses private network addresses.
- **Every write is logged** to `~/.local/state/google-ads-skill/audit.jsonl`.

Found a vulnerability? See [SECURITY.md](SECURITY.md).

## How it works

```text
skills/google-ads/
├── SKILL.md       what the agent reads: rules, workflows and account defaults
├── scripts/       the tools, Python 3.11 standard library only
├── references/    loaded on demand: API access, audit checks, tracking, conversions, ad copy
└── assets/        example operations, RSA examples, tracking code, starter negative lists
```

The agent reads `SKILL.md` when a Google Ads task comes up, runs the scripts, and opens a reference only when it needs the detail. For builds, `triad_router.py` hands research, site work and ads changes to different installed models, has each result reviewed by another model family, and gates every stage; set `GOOGLE_ADS_SKILL_MODELS=claude` (or `none`) to keep everything on one model. The scripts call the Google Ads REST API (v26), Search Console, GA4 and the Data Manager API directly, with rate limiting, retries on transient errors for reads only, and a dry run before every write.

## Tutorials

- [Connect your account](docs/tutorials/connect-your-account.md): Cloud project, OAuth and access level, through your first read-only audit.
- [Turn search terms into negatives](docs/tutorials/search-terms-to-negatives.md): find waste, build the negatives, approve and apply them.
- [Launch a Search campaign safely](docs/tutorials/launch-a-search-campaign.md): research, keywords, ads, a paused build, then go live.
- [Track conversions on a landing page](docs/tutorials/track-landing-page-conversions.md): consent mode, click IDs and conversions fired on confirmed leads.
- [Send offline conversions](docs/tutorials/send-offline-conversions.md): from CRM export to Data Manager upload and status check.
- [Close the loop](docs/tutorials/close-the-loop.md): a CRM export mapped once, a daily plan, a confirmed send and a weekly status check.

## FAQ

**Is this an official Google product?**
No. It is an independent open-source project that works with the Google Ads API. Google Ads is a trademark of Google LLC.

**Do I need a developer token?**
No. Google retired developer tokens on September 9, 2026. Access belongs to the Google Cloud project behind your OAuth client.

**What access level do I need?**
Explorer (2,880 operations a day) covers audits and reports on real accounts. Keyword Planner needs Basic (15,000 a day), which Google approves automatically after brand verification.

**Does it work with manager (MCC) accounts?**
Yes. Set `login_customer_id` to the manager account's ID. Leave it out for a single account.

**Can the agent change my account on its own?**
It can, if it runs the steps itself. The tool requires a validated plan and a matching confirmation: an apply needs the checksum from a recent dry run, each dry run works once, and a batch that turns a campaign on is refused unless you pass `--allow-enabled`. That makes an unreviewed change a deliberate act rather than an accident, but the tool cannot make an agent stop and ask you. Tell your agent to show you the plan before it applies anything, and give the signed-in Google user only the access the work needs.

**Does it really use several models?**
Yes, when you have them. `triad_router.py models` shows what it found. Each build stage goes to a different model family and is reviewed by another; with a single model it falls back to that model under the same gates. Handed-off models never change your account.

**Which agents does it work with?**
Any agent that reads Agent Skills (`SKILL.md`): Claude Code, Codex, Cursor, Gemini CLI, GitHub Copilot, OpenCode and others.

## Contributing

Issues and pull requests are welcome. Run `python3 -m unittest discover -s tests` before you open one; [CONTRIBUTING.md](CONTRIBUTING.md) has the details.

## License

MIT. Built by [Machina](https://wearemachina.com).
