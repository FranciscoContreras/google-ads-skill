# Send offline conversions

A form submit is a guess at value; a qualified lead or a closed deal is the real thing. Sending those outcomes back to Google Ads lets bidding learn which clicks turn into revenue. Since June 15, 2026, Google only accepts the old Google Ads API upload (`UploadClickConversions`) from projects that were already using it, and sends new integrations to the **Data Manager API**. This tutorial uses that path.

You need landing pages that save click IDs and consent with each lead ([Track conversions on a landing page](track-landing-page-conversions.md)), a connected account ([Connect your account](connect-your-account.md)), and Python 3.11. Run the commands from the skill folder.

## Prepare the account

1. **Create a conversion action for the outcome** in Google Ads, for example "Qualified lead" or "Closed deal", with the source set to imports from clicks. Note its ID: the number at the end of the conversion action's URL in Google Ads, or the `conversion_action.id` from `gads.py query`.
2. **Find the operating account.** It is the Google Ads account that owns that conversion action. A manager account ID doesn't work here.
3. **Enable the Data Manager API** in the Cloud project behind your OAuth client (APIs & Services → Library, or `gcloud services enable datamanager.googleapis.com`). Without it the first upload fails with a permission error.
4. **Make sure your token has the Data Manager scope.** If you authorized before this feature existed, run `gads.py auth` again; it now requests the scope.

## Export the leads

Export one row per conversion from your CRM or lead store, as CSV or JSON Lines. `assets/examples/leads.csv` is a sample with made-up leads whose header row is every column the tool reads; `assets/tracking/lead-schema.md` shows how to build those columns from a lead table. The columns:

| Column | Notes |
| --- | --- |
| `event_time` | When the outcome happened, RFC 3339 with an offset: `2026-11-20T14:30:00-08:00` |
| `transaction_id` | Unique per conversion, for example `lead-4821:closed`. Sending the same id again replaces the recorded value, so it is not a safe retry |
| `gclid`, `gbraid`, `wbraid` | Whichever click ID the lead arrived with |
| `email`, `phone`, `first_name`, `last_name`, `postal_code`, `country` | Raw values; the tool normalises and hashes them before anything leaves your machine |
| `conversion_value`, `currency` | Deal value in currency units (not micros) and a three-letter code such as `EUR`, both or neither |
| `consent_ad_user_data`, `consent_ad_personalization` | `GRANTED` or `DENIED`, as captured on the form |
| `event_source` | Optional: `WEB`, `APP`, `IN_STORE`, `PHONE`, `MESSAGE` or `OTHER`; `upload --event-source` fills empty cells |

Each row needs at least one click ID or one usable identifier.

Phone numbers are safest stored with `+` and the country code. For numbers stored in national format, tell the tool the country with `--country-code` (for example `--country-code 44`), or set `phone_country_code` in `~/.google-ads.yaml`. Without it, those numbers are skipped with a warning; the tool never assumes a country. Some shapes are skipped rather than guessed: `+31 (0)6 ...` with a zero in brackets and Brazilian numbers written with a leading `0` (store them in `+` format without the zero), and UK service numbers shorter than nine digits, which are always skipped.

## Check the file offline

```bash
python3 scripts/conversions.py lint --input leads.csv --country-code 44
```

To see what it reports before you have an export, run it on the sample: `python3 scripts/conversions.py lint --input assets/examples/leads.csv`. Three of its five rows are broken on purpose.

`lint` makes no network calls and reads no credentials. It stops on rows with a future time, no identifier, a missing or duplicate `transaction_id`, a value without a currency (or a currency without a value), or an unknown consent value. Rows whose `consent_ad_user_data` is `DENIED` are dropped and counted. It warns about GCLIDs older than 85 days and identifier-only rows older than 60 days, which may no longer import, about rows without ad user data consent, and about phone numbers it skipped. If your file has no consent columns, pass `--default-consent GRANTED` or `DENIED` only when you know the answer for every row; it fills in each signal a row leaves empty. Whether you need consent for a given person is for your consent records and Google's policies to answer, not the tool.

To see exactly what would be sent, with identifiers already hashed:

```bash
python3 scripts/conversions.py build --input leads.csv --country-code 44 \
  --operating-account 1234567890 --conversion-action-id 987654321
```

## Validate with Google, then send

```bash
python3 scripts/conversions.py upload --input leads.csv --country-code 44 \
  --operating-account 1234567890 --conversion-action-id 987654321
```

Without `--send`, every request goes to Google with `validateOnly: true`. Google checks it and nothing is ingested. Large files are split into requests of 2,000 events, and all of them are validated before any is sent. The output ends with a summary (rows, events, consent counts) and a checksum. When the validation is clean and you've approved the upload, send it with that checksum:

```bash
python3 scripts/conversions.py upload --input leads.csv --country-code 44 \
  --operating-account 1234567890 --conversion-action-id 987654321 --send --confirm <checksum>
```

The send needs the same file and flags as the dry run, within 24 hours, and works once. Each request is written to a local ledger (`~/.local/state/google-ads-skill/conversions-ledger.jsonl`) before and after it is sent, with row numbers but no personal data. Each request is sent once, and the upload stops at the first one that is not accepted:

- Exit 0: every request was accepted.
- Exit 6: some requests were accepted and a later one was rejected. The output lists the accepted rows and the rows never sent.
- Exit 7: a request timed out or got no clear answer, so it may or may not have been ingested.

After exit 6 or 7, do not run the same upload again: Google would treat the accepted rows as adjustments and replace their values. Run `status`, then send only the rows that were not accepted, as a new file with its own dry run.

## Check that Google processed it

"Accepted" means Google received the request, not that every row was matched. A few minutes later:

```bash
python3 scripts/conversions.py status --last
```

`status` reports Google's processing state and lists errors and warnings with the input row numbers they belong to. Its `records_submitted` is the number of events sent, including any that failed. Over the next day, the audit's `conversion_upload_health` check and the conversion action's diagnostics page in Google Ads show the import status too.

## Make it a routine

Run the export and upload on a schedule, daily or weekly. Keep one `transaction_id` per lead and stage, and send each stage as its own conversion action so bidding can tell a qualified lead from a closed deal. When a deal's value changes after you've sent it, see the restatement notes in the [offline conversions reference](../../skills/google-ads/references/offline-conversions.md).
