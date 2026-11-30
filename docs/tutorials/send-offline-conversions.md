# Send offline conversions

A form submit is a guess at value; a qualified lead or a closed deal is the real thing. Sending those outcomes back to Google Ads lets bidding learn which clicks turn into revenue. Since June 15, 2026, Google only accepts the old Google Ads API upload (`UploadClickConversions`) from projects that were already using it, and sends new integrations to the **Data Manager API**. This tutorial uses that path.

You need landing pages that save click IDs and consent with each lead ([Track conversions on a landing page](track-landing-page-conversions.md)), a connected account ([Connect your account](connect-your-account.md)), and Python 3.11. Run the commands from the skill folder.

## Prepare the account

1. **Create a conversion action for the outcome** in Google Ads, for example "Qualified lead" or "Closed deal", with the source set to imports from clicks. Note its ID: the number at the end of the conversion action's URL in Google Ads, or the `conversion_action.id` from `gads.py query`.
2. **Find the operating account.** It is the Google Ads account that owns that conversion action. A manager account ID doesn't work here.
3. **Make sure your token has the Data Manager scope.** If you authorized before this feature existed, run `gads.py auth` again; it now requests the scope.

## Export the leads

Export one row per conversion from your CRM or lead store, as CSV or JSON Lines. The full column list is in `assets/tracking/lead-schema.md`; the essentials:

| Column | Notes |
| --- | --- |
| `event_time` | When the outcome happened, RFC 3339 with an offset: `2026-11-20T14:30:00-08:00` |
| `transaction_id` | Unique per conversion, for example `lead-4821:closed`. It makes a resend safe |
| `gclid`, `gbraid`, `wbraid` | Whichever click ID the lead arrived with |
| `email`, `phone`, `first_name`, `last_name`, `postal_code`, `country` | Raw values; the tool normalises and hashes them before anything leaves your machine |
| `conversion_value`, `currency` | Deal value in currency units (not micros) and an ISO code such as `USD` |
| `consent_ad_user_data`, `consent_ad_personalization` | `GRANTED` or `DENIED`, as captured on the form |

Each row needs at least one click ID or one usable identifier.

## Check the file offline

```bash
python3 scripts/conversions.py lint --input leads.csv
```

`lint` makes no network calls. It stops on rows with a future time, no identifier, a missing or duplicate `transaction_id`, or a value without a currency. Rows whose `consent_ad_user_data` is `DENIED` are dropped and listed. It warns about GCLIDs older than 85 days and identifier-only rows older than 60 days, which may no longer import, and about rows with no consent columns. Visitors in the EEA and the UK need consent signals; if your file has none, pass `--default-consent GRANTED` or `DENIED` only when you know the answer for every row.

To see exactly what would be sent, with identifiers already hashed:

```bash
python3 scripts/conversions.py build --input leads.csv \
  --operating-account 1234567890 --conversion-action-id 987654321
```

## Validate with Google, then send

```bash
python3 scripts/conversions.py upload --input leads.csv \
  --operating-account 1234567890 --conversion-action-id 987654321
```

Without `--send`, the request goes to Google with `validateOnly: true`. Google checks it and nothing is ingested. Large files are split into requests of 2,000 events. When the validation is clean and you've approved the upload, send it:

```bash
python3 scripts/conversions.py upload --input leads.csv \
  --operating-account 1234567890 --conversion-action-id 987654321 --send
```

Each request ID is written to a local ledger (`~/.local/state/google-ads-skill/conversions-ledger.jsonl`), which records row numbers but no personal data. If a send times out, the tool doesn't retry on its own, because the request may already have been processed. Check its status first; because of `transaction_id`, resending the same rows is safe.

## Check that Google processed it

"Accepted" means Google received the request, not that every row was matched. A few minutes later:

```bash
python3 scripts/conversions.py status --last
```

`status` reports how many events were ingested and lists errors and warnings with the input row numbers they belong to. Over the next day, the audit's `conversion_upload_health` check and the conversion action's diagnostics page in Google Ads show the import status too.

## Make it a routine

Run the export and upload on a schedule, daily or weekly. Keep one `transaction_id` per lead and stage, and send each stage as its own conversion action so bidding can tell a qualified lead from a closed deal. When a deal's value changes after you've sent it, see the restatement notes in the [offline conversions reference](../../skills/google-ads/references/offline-conversions.md).
