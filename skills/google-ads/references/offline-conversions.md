# Offline conversions (closed deals back to Google Ads)

How to send lead stages and revenue back to Google Ads so bidding learns which clicks became customers. Written
against Google's pages as fetched on 2026-11-29. "(not confirmed)" marks a claim that came from a search summary or
that no Google page stated.

Tools: `scripts/conversions.py` (Data Manager API upload) and the copyable lead capture in `assets/tracking/`. The
front-end half is in `references/conversion-tracking.md`.

## Why the Data Manager API

Google's May 2026 post says new offline click-conversion integrations must use the Data Manager API; the Google Ads
API upload fails with `CUSTOMER_NOT_ALLOWLISTED_FOR_THIS_FEATURE` for projects that had no upload activity between
2025-12-17 and 2026-06-15 (https://developers.google.com/ads/blog/posts/2026/05/changes-to-offline-click-conversion).
The post describes the allowlist by developer token; the task that prompted this tool described it by Cloud project.
The exact eligibility rule is not confirmed. Existing integrations may continue on the Ads API.

`gads.py offline-upload` is the older Ads API path and stays as a fallback for accounts that already use it.

## Choosing the path

| Need | Path |
| --- | --- |
| Offline click conversion (GCLID, GBRAID or WBRAID) | Data Manager `events:ingest` through `conversions.py` |
| Enhanced conversions for leads (identifiers only, no click id) | Same call with `userData` only (not confirmed: whether the conversion action type or fields differ) |
| Retract or restate a conversion value | Restate through `events:ingest` with the same `transaction_id`. Retraction is not supported by Data Manager; the Ads API adjustment service is the route, and whether new adopters can still use it is not confirmed |
| Feed GA4 from a server | GA4 Measurement Protocol (https://developers.google.com/analytics/devguides/collection/protocol/ga4). It feeds GA4, not Google Ads click conversions |
| Calls | `callInfo` exists on the Data Manager event schema; this tool does not build it |

## Prerequisites

- A conversion action of the type Google's send-events guide names for offline clicks
  (https://developers.google.com/data-manager/api/devguides/events/google-ads/offline/send-events). The research notes
  say `UPLOAD_CLICKS` ("Website, import from clicks"); confirm the label in your account.
- Auto-tagging on, so ads carry click ids (https://support.google.com/google-ads/answer/9744275).
- The Data Manager API enabled in the Cloud project, and the credential's user listed on the Ads account
  (https://developers.google.com/data-manager/api/get-started/set-up-access). No developer token is needed there.
- OAuth scope `https://www.googleapis.com/auth/datamanager`. A refresh token created for the Ads scope only will be
  refused; rerun `gads.py auth` to consent again.
- The operating account must be the Ads account that owns the conversion action. A manager account is not accepted
  there. The login account is the account where the credential is a user.

## Capture at the front end

Store the click ids, capture time and consent state with every lead. The columns are in
`assets/tracking/lead-schema.md`; the browser code is in `assets/tracking/landing-page.html` and
`assets/tracking/nextjs/`.

## Stages and transaction ids

Upload one event per stage change (lead, qualified, closed won), each with its own timestamp and, once known, its
value. Use `<lead_id>:<stage>` as `transaction_id`. The tool requires one, although the API marks it optional,
because it makes resends and duplicates safe.

For long sales cycles, upload an earlier stage too so bidding gets a signal before the deal closes.

## Data preparation

`conversions.py` normalises with the same helpers as `gads.py`, so web and API hashing match
(https://developers.google.com/data-manager/api/devguides/concepts/formatting).

- Email: trim, lowercase. For gmail.com and googlemail.com, remove dots and any `+tag` in the local part. SHA-256, hex.
- Phone: E.164 (`+` and digits). SHA-256, hex. A number with no country code is read as a US number.
- Names: trim, lowercase, SHA-256, hex.
- Postal code and country (region code): sent as plain text, never hashed. An address is sent only when first name,
  last name, postal code and country are all present.
- Timestamps: RFC 3339 with an offset in the input; sent as UTC.
- Click ids: only one is sent per event, in the order GCLID, WBRAID, GBRAID. The research notes say the Ads API refuses
  a GCLID together with GBRAID or WBRAID in one row, and that user identifiers are ignored when only GBRAID or WBRAID
  is sent (not re-confirmed on the Data Manager pages).

Test vectors: `ada.lovelace@example.com` hashes to
`e814ff3dc480a94c7ce9334062ec4733c75a002f4bcec0197f62ffea64059e2f`; `+15550100100` hashes to
`e54d0c436486638a52c63894af2b2c2d5fa395441fa879df310cdbe87db907e9`.

## Request anatomy

Field names are taken from the discovery document at `https://datamanager.googleapis.com/$discovery/rest?version=v1`.

```json
{
  "destinations": [{
    "reference": "d1",
    "operatingAccount": {"accountType": "GOOGLE_ADS", "accountId": "1234567890"},
    "loginAccount": {"accountType": "GOOGLE_ADS", "accountId": "1234567890"},
    "productDestinationId": "555"
  }],
  "encoding": "HEX",
  "validateOnly": true,
  "events": [{
    "destinationReferences": ["d1"],
    "eventTimestamp": "2026-11-20T22:30:00Z",
    "transactionId": "L-1042:closed_won",
    "eventSource": "WEB",
    "conversionValue": 1500.5,
    "currency": "USD",
    "adIdentifiers": {"gclid": "EXAMPLE_GCLID"},
    "userData": {"userIdentifiers": [{"emailAddress": "<sha256 hex>"}, {"phoneNumber": "<sha256 hex>"}]},
    "consent": {"adUserData": "CONSENT_GRANTED", "adPersonalization": "CONSENT_GRANTED"}
  }]
}
```

`productDestinationId` is the numeric conversion action id, not the resource name.

## Using conversions.py

```
python3 skills/google-ads/scripts/conversions.py lint   --input leads.csv
python3 skills/google-ads/scripts/conversions.py build  --input leads.csv --operating-account 1234567890 --conversion-action-id 555
python3 skills/google-ads/scripts/conversions.py upload --input leads.csv --operating-account 1234567890 --conversion-action-id 555
python3 skills/google-ads/scripts/conversions.py upload --input leads.csv --operating-account 1234567890 --conversion-action-id 555 --send
python3 skills/google-ads/scripts/conversions.py status --last
```

- Input is CSV or JSON Lines, one row per conversion. Required: `event_time`, `transaction_id`, and at least one of
  `gclid`, `gbraid`, `wbraid`, `email`, `phone` or a full address. Optional: `conversion_value` with `currency`,
  `consent_ad_user_data`, `consent_ad_personalization` (`GRANTED`, `DENIED`, `UNSPECIFIED`).
- `lint` and `build` make no network calls. `upload` without `--send` calls `events:ingest` with `validateOnly: true`.
  Nothing is ingested until `--send` is added. Run the validate pass first.
- Local errors exit 2: a future `event_time`, no identifier, a missing or duplicate `transaction_id`, a value without a
  currency, an unrecognised consent value. A row with `consent_ad_user_data` set to `DENIED` is dropped and reported;
  `lint` exits 2 when any row was dropped, and `build` and `upload` carry on with the remaining rows.
- Warnings: a GCLID row older than 85 days, an identifier-only row older than 60 days, and rows with no consent
  columns. Rows with no consent columns need `--default-consent GRANTED|DENIED` or per-row values. Consent signals are
  required for users in the EEA and the UK. Do not default unknown consent to `GRANTED`.
- Requests hold at most 2,000 events (https://developers.google.com/data-manager/api/limits), so a large file becomes
  several requests. Each event carries at most 10 identifiers.
- Exit codes: 0 ok, 2 local validation, 3 API error (also an ambiguous or server-error send), 4 quota, 5 auth. Missing
  Data Manager scope exits 5 with the instruction to rerun `gads.py auth`.
- `--ledger` defaults to `$XDG_STATE_HOME/google-ads-skill/conversions-ledger.jsonl` (`~/.local/state` when unset).
  Each real send appends the request id, chunk index, input row numbers, time and outcome. The ledger holds no
  identifiers.

## Validate, send, then status

The API fails fast: one bad event can reject a request. `validateOnly: true` runs the same basic checks without
ingesting, returns errors and field warnings, and returns no request id you can poll
(https://developers.google.com/data-manager/api/devguides/events/google-ads/offline/send-events).

A successful ingest response means the request was accepted, not that every event was processed. Poll
`requestStatus:retrieve?requestId=...` later (https://developers.google.com/data-manager/api/devguides/diagnostics).
`conversions.py status --last` does this once and maps `errorCounts[].recordIndices` (zero-based positions in the
request) to your input row numbers through the ledger. Run it after a few minutes, not in a loop. Google keeps
request status for about 50 days (from the research notes, not re-confirmed).

Common error reasons in the discovery document's enum: `PROCESSING_ERROR_REASON_INVALID_GCLID`,
`..._DUPLICATE_GCLID`, `..._DUPLICATE_TRANSACTION_ID`, `..._CLICK_NOT_FOUND`, `..._EXPIRED_CLICK`,
`..._CONVERSION_PRECEDES_CLICK`, `..._DENIED_CONSENT`, `..._EVENT_TOO_OLD`.

Retries: validate calls retry HTTP 429 and 5xx with exponential backoff and jitter (up to 5 attempts). A real send
retries 429 only. A timeout or a 5xx on a real send is written to the ledger as `unknown`, nothing is retried, and the
output says to run `status`. A resend is safe because `transaction_id` de-duplicates.

## Timing

- Google Help Center states that GCLID conversions uploaded more than 90 days after the click are not imported, and
  that identifier-only (enhanced conversions for leads) uploads are limited to about 63 days
  (https://support.google.com/google-ads/answer/15081888 and https://support.google.com/google-ads/answer/10029210;
  both from search snippets, not fully read). The tool warns at 85 and 60 days. Verify the figures when you upload.
- A conversion cannot be dated before its click. If you see `CONVERSION_PRECEDES_CLICK`, check time zones and add a day
  of margin.
- Reports can lag by 24 to 48 hours (not confirmed). Upload at least daily.
- The Data Manager docs do not state an event-age limit; `EVENT_TOO_OLD` exists as an error reason.

## Duplicates and restatement

`transaction_id` de-duplicates within one conversion action. Research notes (not re-confirmed):
the first event wins, and a later event with the same id is treated as an adjustment that overwrites the value and
currency without changing the count (https://developers.google.com/data-manager/api/devguides/events/google-ads/conversion-adjustments).
Do not change the click id of an existing conversion by resending it.

## Limits and quotas

Per the limits page (https://developers.google.com/data-manager/api/limits): 2,000 events per request, 10 identifiers
per event, 10 destinations per request, up to 10 concurrent requests. The research notes add 300 requests per minute
and 100,000 per day for ingestion (not re-read). For a daily quota error, stop until midnight Pacific. Google's sample
code uses batches of 10,000 in places; the documented event limit is 2,000, so this tool uses 2,000.

## GA4 Measurement Protocol

Use it only to send server-side or offline events to GA4 against a web client id and session. Limits from the research
notes: 25 events per request, backdating up to 72 hours. It does not upload Google Ads click conversions. A GA4 key
event imported into Ads is attributed through GA4, not through a GCLID upload.

## Troubleshooting

| Symptom | Likely cause |
| --- | --- |
| Exit 5, "Missing the Data Manager scope" | Token was issued for the Ads scope only. Rerun `gads.py auth`. |
| Exit 5, permission error | The credential's user is not on the operating account, or the API is not enabled in the project. |
| HTTP 400 on validate | Read `error.details`; the tool prints them. Often a wrong account id or conversion action id, or a conversion action of the wrong type. |
| Validate passes, `status` shows `INVALID_GCLID` | The click id was truncated or altered in your store. |
| `DUPLICATE_TRANSACTION_ID` | The id was already uploaded. Expected on a resend. |
| `DENIED_CONSENT` | The lead's consent was denied. The tool drops these rows before sending. |
| Nothing in the Ads UI after a day | Check `status` first, then the conversion action's status. Reports lag. |

Migration from the Ads API field names: `conversionDateTime` to `eventTimestamp`, `orderId` to `transactionId`,
`conversionAction` resource name to `productDestinationId`, `userIdentifiers[].hashedEmail` to
`userIdentifiers[].emailAddress`, `hashedPhoneNumber` to `phoneNumber`, `gclid` to `adIdentifiers.gclid`.

## First run in about 30 minutes

- Submit a test lead on your page and confirm the row has click ids, consent and a lead id.
- Export it to a CSV with the upload columns, `lint` it, then `build` to read the request.
- Run `upload` without `--send` and read the output for errors and field warnings.
- Run `upload --send`, then `status --last` after a few minutes.
- Find the conversion in the Ads UI the next day.
