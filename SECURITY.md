# Security

## Reporting a vulnerability

Report vulnerabilities privately through GitHub: open the repository's **Security** tab and choose **Report a vulnerability**. Please don't open a public issue. You'll get a reply within seven days.

Include what you found, how to reproduce it, and what an attacker could do with it. Never include real credentials, customer IDs or account data.

## In scope

- Credential handling: `~/.google-ads.yaml`, environment variables, the OAuth flow in `gads.py auth`, token caching.
- The write paths: `gads.py mutate` (dry run, checksum confirmation, paused creates) and `conversions.py upload`.
- Prompt injection through third-party text: search terms, fetched landing pages, ad-library and forum results.
- `page_check.py` fetching: private-address blocking and redirect handling.
- The local audit log and conversions ledger, which must never contain tokens or personal data.

## Supported versions

Security fixes go into the latest release only.
