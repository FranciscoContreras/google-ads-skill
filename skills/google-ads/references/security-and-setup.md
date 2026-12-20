# Security and setup

How this skill holds credentials, what it writes to disk, what its write checks protect against, and what to do when something leaks. Written for the person who runs the skill against real accounts.

## Set up the OAuth client

`python3 scripts/gads.py onboarding` prints the steps. In short:

1. In a Google Cloud project you control, enable the Google Ads API, the Data Manager API if you will send offline conversions or use `feedback.py`, and, if you want those checks, the Search Console, Analytics Admin and Analytics Data APIs.
2. Configure the OAuth consent screen. If the app is **External** and its publishing status is **Testing**, Google issues refresh tokens that expire after 7 days ([Google: refresh token expiration](https://developers.google.com/identity/protocols/oauth2#expiration)). Set it to **In production**, or run `auth` again every week.
3. Create an OAuth client of type **Desktop app** and download its JSON.
4. Run `python3 scripts/gads.py auth --client-secret-file <downloaded JSON>`. A browser opens, the code comes back to `127.0.0.1`, and the refresh token is written to `~/.google-ads.yaml`. The token covers Google Ads, read-only Search Console and GA4, and the Data Manager API; `--ads-only` asks for the Google Ads scope alone.

`--ads-only` narrows the scopes. It does not make the token read-only: the Google Ads API scope, `https://www.googleapis.com/auth/adwords` ([Google: OAuth for the Google Ads API](https://developers.google.com/google-ads/api/docs/oauth/internals)), is the same one the tool uses to change campaigns, and what a token can do on an account follows the signed-in user's access level on that account ([Google Ads Help: access levels](https://support.google.com/google-ads/answer/9978556)). A user with Standard or Admin access can change the account through this skill.

## Check an install

- `python3 scripts/gads.py setup` prints a checklist as JSON and changes nothing: no network, no browser, no file written, no secret printed. It covers where the config file is and its mode, whether the OAuth configuration is complete and where it comes from, whether a matching access token is cached, which APIs and scopes each script needs, which market settings are set, and the modes of the state, approvals and cache folders. Each check is `pass`, `action_required`, `unknown` or `not_applicable` with the fix next to it. It also says plainly that this release does not enforce any spend limit.
- `python3 scripts/gads.py doctor` connects to Google Ads and lists the accounts you can reach. `doctor --offline` does the local checks only. Both list `security_warnings`: a config file or log other users can read, state folders that are not private, credentials coming from application-default credentials, or `GOOGLE_ADS_*` credential variables that are ignored because a config file exists.

## Where credentials live

The skill reads credentials from one place per run, in this order:

1. The config file: `--config`, else `GOOGLE_ADS_CONFIGURATION_FILE_PATH`, else `~/.google-ads.yaml`.
2. Only when that file does not exist: `GOOGLE_ADS_CLIENT_ID`, `GOOGLE_ADS_CLIENT_SECRET`, `GOOGLE_ADS_REFRESH_TOKEN` (and `GOOGLE_ADS_LOGIN_CUSTOMER_ID`). The file and the environment are never mixed: when the file exists, these variables are ignored.
3. Only when none of the three OAuth values is set anywhere: Google application-default credentials (`gcloud auth application-default login`).

If some OAuth values are set but not all, the command stops and names what is missing. It does not fall through to application-default credentials, which could belong to a different Google account.

The locale settings are different: `GOOGLE_ADS_PHONE_COUNTRY_CODE`, `GOOGLE_ADS_DEFAULT_GEO` and `GOOGLE_ADS_DEFAULT_LANGUAGE` override `phone_country_code`, `default_geo` and `default_language` in the config file, and a command-line flag overrides both.

The config file must sit outside every Git work tree. The skill refuses to read or write it inside one, checks both the path you gave and the place a symlink points to, and writes it with mode 0600. `gads.py setup` and `gads.py doctor` report a config file other users can read.

## What the skill writes to disk

| Path (defaults) | Contents | Mode |
| --- | --- | --- |
| `~/.google-ads.yaml` | OAuth client id and secret, refresh token, optional ids and locale | 0600 |
| `~/.cache/google-ads-skill/oauth_token.json` | The current access token, its expiry, and a SHA-256 fingerprint of the client id and refresh token it belongs to | 0600 |
| `~/.cache/google-ads-skill/queries/` | Cached query results, only when you pass `--cache-ttl`, keyed by credential, login account, linked account and exact query. Report rows can include search terms people typed | 0600 |
| `~/.local/state/google-ads-skill/audit.jsonl` | One line per dry run, refusal, live request and outcome: time, command, customer id, checksum, operation counts, request id, outcome, resource names, a redacted error summary | 0600 |
| `~/.local/state/google-ads-skill/conversions-ledger.jsonl` | One line per Data Manager chunk sent: time, chunk, input row numbers, account, conversion action, request id, outcome | 0600 |
| `~/.local/state/google-ads-skill/feedback/` | The feedback loop's state per config: transaction ids, lead ids, stage keys and labels, conversion action ids, request ids, outcomes, times, value digests, the last plan, a lock file, and `schedule.log` if you install the schedule. No email, phone, name or address | 0600, directory 0700 |
| `~/.local/state/google-ads-skill/approvals/` | One small file per successful dry run: checksum, a digest of the context, time, customer id | 0600, directory 0700 |

`XDG_CACHE_HOME` and `XDG_STATE_HOME` move the two directories. `--audit-log` (or `GOOGLE_ADS_AUDIT_LOG`) moves the audit log and `--ledger` moves the ledger; neither moves the approvals. None of these files holds an access token in the logs, a refresh token outside the config, or lead data: emails and phone numbers are hashed before they leave the machine and never written locally.

Files are created private from the first byte (an exclusive temporary file, then an atomic rename). Directories the skill creates are 0700; a directory that already existed keeps its mode. If the audit log or the ledger already exists and other users can read it, the skill sets it to 0600 and says so; if the file belongs to another user it refuses to write. If the approvals directory is not private to you, live writes are refused until you fix it (`chmod 700`). On Windows the mode and owner checks are skipped; keep these folders in your own profile.

## What the write checks protect against

Three commands can change an account or send conversions: `gads.py mutate --apply`, `gads.py offline-upload --apply` and `conversions.py upload --send`. Each one:

- needs a dry run of exactly that plan, with the same accounts, credential and API version, that Google validated on this machine in the last 24 hours;
- uses that dry run once: a second live run of the same plan is refused, and two runs racing for one dry run cannot both proceed;
- needs `--confirm` with the checksum the dry run printed, and never prints that checksum in a refusal;
- writes an intent line to the audit log before the live request, and sends nothing if it cannot;
- sends the live request once, and records a timeout, a server error or an unreadable answer as `unknown` instead of trying again.

This stops accidental replays, drift between the plan someone reviewed and what gets applied, a live write Google never validated, and a second attempt that could double a change after an ambiguous failure. A checksum is a change detector, not a signature.

It does not stop a process that controls your credentials and your state directory. Such a process can run the dry run itself, or write its own approval record. No environment variable changes that either: removing `GOOGLE_ADS_*` variables from a helper process is good hygiene, but a process that can read `~/.google-ads.yaml` can still use it. Real separation means the account access itself: give the Google user behind the token only the access level the work needs.

Applying from another machine is refused by design, because the approval lives on the machine that ran the dry run. Run the dry run where you will apply.

## After an unknown outcome

Exit 7 means the request left the machine and no definite answer came back. The change may or may not have happened.

1. Do not run the command again.
2. Read the account back: `gads.py changes <CID> --days 1` for `mutate`, Google Ads' conversion action diagnostics and `conversions.py status --last` for uploads.
3. Write a new operations or input file with only what is still missing, and dry-run it.

For Data Manager uploads this matters for money: Google treats a repeated transaction id for the same conversion action as an adjustment and replaces the recorded value ([Google: conversion adjustments](https://developers.google.com/data-manager/api/devguides/events/google-ads/conversion-adjustments)).

## Rotating credentials

1. In Google Cloud Console, open **APIs & Services → Credentials**, open the OAuth client, and add a new client secret (or create a new client).
2. Run `python3 scripts/gads.py auth --client-secret-file <new JSON>`. It writes the new values and deletes the cached access token.
3. Remove the old secret from the client in Cloud Console.
4. Run `python3 scripts/gads.py doctor` to confirm.

Cached access tokens and approvals tied to the old credential stop matching automatically: the next run mints a new token, and old dry runs are refused as made in another context.

## After a leak

If a refresh token, client secret or the config file was exposed (committed, pasted into a chat, shared in a log):

1. Revoke the refresh token ([Google: revoking a token](https://developers.google.com/identity/protocols/oauth2/web-server#tokenrevoke)), or remove the app's access from the Google Account that authorised it.
2. Reset the OAuth client secret in Cloud Console, then follow "Rotating credentials".
3. Delete `~/.cache/google-ads-skill/oauth_token.json`.
4. Read the account's change history for the exposure window: `gads.py changes <CID> --days 30` and Google Ads' own change history.
5. If the file was committed, rewriting Git history does not un-leak it; treat the values as public and rotate them.
6. Run `python3 scripts/secret_guard.py .` on the repository and anything you shared.
