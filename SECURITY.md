# Security

## Reporting a vulnerability

Report vulnerabilities privately through GitHub: open the repository's **Security** tab and choose **Report a vulnerability**. Please don't open a public issue. You'll get a reply within seven days.

Include what you found, how to reproduce it, and what an attacker could do with it. Never include real credentials, customer IDs or account data.

## In scope

- Credential handling: `~/.google-ads.yaml`, environment variables, the OAuth flow in `gads.py auth`, token caching.
- The three write paths: `gads.py mutate`, `gads.py offline-upload` and `conversions.py upload`, which `feedback.py send` also goes through. That covers the dry-run records in `~/.local/state/google-ads-skill/approvals/` (under `$XDG_STATE_HOME` when that is set; single use, 24 hours, bound to the credential, accounts and API version), checksum confirmation, the refusal to turn a campaign on without `--allow-enabled`, and a live request being sent once with an unknown outcome never retried.
- Prompt injection through third-party text: search terms, fetched landing pages, ad-library and forum results.
- `page_check.py` fetching: private-address blocking and redirect handling.
- The local audit log, conversions ledger, approvals and caches: created private to the user (0600 files, 0700 directories the tool creates) and never written through a symlink or into a file another user owns. The audit log, ledger and approvals hold no tokens or personal data. The caches are different: the token cache holds a short-lived access token, and the query cache holds report rows from your account, which can include search terms people typed.

Out of scope: a process that already runs as your user with your credentials. The write checks stop mistakes and replays, not that process; see `skills/google-ads/references/security-and-setup.md`.

## Supported versions

Security fixes go into the latest release only. [CHANGELOG.md](CHANGELOG.md) lists what each release changed, including breaking changes to upgrade past.
