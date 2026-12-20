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

`gads.py offline-upload` is the older Ads API path and stays for accounts that already use it, under the same write
rules as everything else (see "The legacy uploader" below).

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
value. Use `<lead_id>:<stage>` as `transaction_id`. The tool requires one, although the API marks it optional, so
that each event has a stable identity within its conversion action. That identity is also why a blind resend is
risky: Google treats a second event with the same `transaction_id` as an adjustment and replaces the recorded value
(see "Duplicates and restatement").

For long sales cycles, upload an earlier stage too so bidding gets a signal before the deal closes.

## Data preparation

`conversions.py` normalises with the same helpers as `gads.py`, so web and API hashing match
(https://developers.google.com/data-manager/api/devguides/concepts/formatting).

- Email: trim, lowercase. For gmail.com and googlemail.com, remove dots and any `+tag` in the local part. SHA-256, hex.
- Phone: E.164 (`+` and digits), then SHA-256, hex. A number written with `+` and its country code is used as
  written, after a length check against the table below when its country is in it. A number without `+` is converted only when a country code is set (`--country-code`, then
  `GOOGLE_ADS_PHONE_COUNTRY_CODE`, then `phone_country_code` in the config file) and that country is in the skill's
  table of national formats (1, 31, 33, 34, 39, 44, 49, 52, 55, 61, 81, 91; trunk prefixes and lengths from Google's
  libphonenumber metadata). An input that could be read two ways, such as `4930123456` under Germany, is skipped.
  Skipped phones are reported as row warnings that say why. The tool never guesses a country.
  Numbers the table cannot read are skipped, never guessed. A parenthesised zero such as `+31 (0)6 1234 5678` and a
  Brazilian number written with a leading `0` are skipped; store them in `+` format without the zero and they go
  through. UK service numbers shorter than nine digits after the country code are always skipped.
- Names: trim, lowercase, SHA-256, hex.
- Postal code and country (region code): sent as plain text, never hashed. An address is sent only when first name,
  last name, postal code and country are all present.
- Timestamps: RFC 3339 with an offset in the input; sent as UTC.
- Click ids: `conversions.py` sends one per event, in the order GCLID, WBRAID, GBRAID, because the Data Manager pages
  state no rule for sending several. The Google Ads API is different: its upload guide says to include every click id
  you captured, in the precedence gclid, wbraid, gbraid, and that user identifiers are not used when only a GBRAID or
  WBRAID is present (https://developers.google.com/google-ads/api/docs/conversions/upload-clicks).
  `gads.py offline-upload` therefore sends all of them.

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
    "currency": "EUR",
    "adIdentifiers": {"gclid": "EXAMPLE_GCLID"},
    "userData": {"userIdentifiers": [{"emailAddress": "<sha256 hex>"}, {"phoneNumber": "<sha256 hex>"}]},
    "consent": {"adUserData": "CONSENT_GRANTED", "adPersonalization": "CONSENT_GRANTED"}
  }]
}
```

`productDestinationId` is the numeric conversion action id, not the resource name.

## Using conversions.py

For routine use, run the feedback loop instead of these commands by hand: it maps your CRM export once, remembers
which stages were sent and sends through this same guarded path. See
[conversion-feedback-loop.md](conversion-feedback-loop.md). The commands below remain the way to send a one-off file.

```
python3 skills/google-ads/scripts/conversions.py lint   --input leads.csv --country-code 44
python3 skills/google-ads/scripts/conversions.py build  --input leads.csv --country-code 44 --operating-account 1234567890 --conversion-action-id 555
python3 skills/google-ads/scripts/conversions.py upload --input leads.csv --country-code 44 --operating-account 1234567890 --conversion-action-id 555
python3 skills/google-ads/scripts/conversions.py upload --input leads.csv --country-code 44 --operating-account 1234567890 --conversion-action-id 555 --send --confirm <checksum>
python3 skills/google-ads/scripts/conversions.py status --last --operating-account 1234567890
```

- Input is CSV or JSON Lines, one row per conversion. Required: `event_time`, `transaction_id`, and at least one of
  `gclid`, `gbraid`, `wbraid`, `email`, `phone` or a full address. Optional: `conversion_value` and `currency`
  (together or not at all), `event_source`, `consent_ad_user_data`, `consent_ad_personalization` (`GRANTED`,
  `DENIED`, `UNSPECIFIED`). Column names are trimmed and lower-cased; two columns that end up with the same name, a
  row with more cells than the header, a JSON row that is not an object and a repeated JSON key are errors with the
  row number.
- `--country-code` only matters for phone numbers written without `+`. `lint` and `build` read a config file only
  when you pass `--config`; they never open the default credential file.
- `--event-source` sets Google's event source for every row: `WEB` (default), `APP`, `IN_STORE`, `PHONE`, `MESSAGE`
  or `OTHER` (https://developers.google.com/data-manager/api/reference/rest/v1/events/ingest). A row's `event_source`
  column overrides it; an invalid row value is an error.
- `lint` and `build` make no network calls. `upload` without `--send` is the dry run: it validates every chunk with
  `validateOnly: true`, prints a summary and a checksum, and records the dry run on this machine. `upload --send
  --confirm <checksum>` sends it, once, within 24 hours, with the same input, flags, accounts and credential. A second
  `--send` of the same dry run is refused; run the dry run again.
- Money: the value must be a finite, non-negative number and the currency three letters (checked for shape only;
  Google checks the code). Zero with a currency is sent as zero. A value without a currency, or a currency without a
  value, is an error. The tool never fills in a value or a currency.
- Local errors exit 2: a future `event_time`, no identifier, a missing or duplicate `transaction_id`, a money problem,
  an unrecognised consent value or event source.
- Consent: the two columns are read separately; neither implies the other. `--default-consent GRANTED|DENIED` fills
  in each signal a row leaves empty. A row whose ad user data consent is `DENIED` is dropped and never sent. Rows with
  no ad user data consent get a warning, also when they carry only personalisation consent: Google may not use them
  for ads (https://developers.google.com/data-manager/api/reference/rest/v1/Consent). The summary counts granted,
  denied, unspecified and dropped rows. Whether you need consent for a given person is a question for your own
  consent records and Google's EU user consent policy, not for this tool. Do not default unknown consent to `GRANTED`.
- Warnings: a GCLID row older than 85 days, an identifier-only row older than 60 days, rows without ad user data
  consent, and phone numbers that were skipped.
- Requests hold at most 2,000 events (https://developers.google.com/data-manager/api/limits), so a large file becomes
  several requests. Each event carries at most 10 identifiers.
- Exit codes: 0 ok, 2 local validation or a refused send, 3 API rejected the request, 4 quota, 5 auth, 6 partial
  failure, 7 outcome unknown. Missing Data Manager scope exits 5 with the instruction to rerun `gads.py auth`.
- `--ledger` defaults to `$XDG_STATE_HOME/google-ads-skill/conversions-ledger.jsonl` (`~/.local/state` when unset).
  Before each chunk is sent it records the attempt, and after it the outcome, with the request id, chunk index, input
  row numbers and time. The ledger holds no identifiers and is created with mode 0600.

## Validate, send, then status

The API fails fast: one bad event can reject a request. `validateOnly: true` runs the same basic checks without
ingesting, returns errors and field warnings, and returns no request id you can poll
(https://developers.google.com/data-manager/api/devguides/events/google-ads/offline/send-events).

A successful ingest response means the request was accepted, not that every event was processed. Poll
`requestStatus:retrieve?requestId=...` later (https://developers.google.com/data-manager/api/devguides/diagnostics).
`conversions.py status --last` does this once and maps `errorCounts[].recordIndices` (zero-based positions in the
request) to your input row numbers through the ledger. Run it after a few minutes, not in a loop. Google keeps
request status for about 50 days (from the research notes, not re-confirmed).

`records_submitted` is Google's `recordCount`: every event in the request, including the ones that failed
(https://developers.google.com/data-manager/api/reference/rest/v1/requestStatus/retrieve). It is not a count of
successes. `status` exits 3 when a destination `FAILED`, 6 for `PARTIAL_SUCCESS`, 7 when the status is unknown, and 0
for `SUCCESS` or `PROCESSING`. When the newest attempt in the ledger has no request id (its send ended with an unknown
outcome), `status --last` says so and exits 7; it does not report an older request instead.

Common error reasons in the discovery document's enum: `PROCESSING_ERROR_REASON_INVALID_GCLID`,
`..._DUPLICATE_GCLID`, `..._DUPLICATE_TRANSACTION_ID`, `..._CLICK_NOT_FOUND`, `..._EXPIRED_CLICK`,
`..._CONVERSION_PRECEDES_CLICK`, `..._DENIED_CONSENT`, `..._EVENT_TOO_OLD`.

Retries: validate calls retry HTTP 429 and 5xx with exponential backoff and jitter (up to 5 attempts), waiting at
least as long as a `Retry-After` header asks. A real send is made once: it retries a 429 (the request was refused, not
processed) and refreshes the token once after a 401, and nothing else.

Every chunk is validated before any chunk is sent, so a bad row in the last chunk stops the whole upload. Chunks are
then sent in order, and the upload stops at the first chunk that is not accepted:

- A timeout, a 5xx or an unreadable answer is `unknown` (exit 7): the chunk may have been ingested.
- A rejection after earlier chunks were accepted is `partial_failure` (exit 6).

In both cases the output lists the row ranges that were accepted, the chunk that stopped, and the rows never sent. Do
not re-run the whole file: the accepted rows would be sent again as adjustments. Run `status --last`, check the
conversion action in Google Ads, and send only the rows that were not accepted, as a new file with its own dry run.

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

When an event arrives with a `transaction_id` that already exists in the same conversion action, Google treats it as
a conversion adjustment: the new `conversionValue` and `currency` replace the recorded ones
(https://developers.google.com/data-manager/api/devguides/events/google-ads/conversion-adjustments). Do not try to
change the click id of an existing conversion by resending it. A resend is therefore never a harmless retry. Use it on
purpose, to restate a value, and only after reading what was recorded.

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
| `DUPLICATE_TRANSACTION_ID` | The id was already uploaded. Check what Google recorded before sending it again. |
| Exit 7 after `--send` | The outcome is unknown. Run `status --last`, check the conversion action, do not resend the file. |
| Exit 2, "Live write refused" | No usable dry run: run `upload` without `--send` again and confirm with the checksum it prints. |
| `DENIED_CONSENT` | The lead's consent was denied. The tool drops these rows before sending. |
| Nothing in the Ads UI after a day | Check `status` first, then the conversion action's status. Reports lag. |

Migration from the Ads API field names: `conversionDateTime` to `eventTimestamp`, `orderId` to `transactionId`,
`conversionAction` resource name to `productDestinationId`, `userIdentifiers[].hashedEmail` to
`userIdentifiers[].emailAddress`, `hashedPhoneNumber` to `phoneNumber`, `gclid` to `adIdentifiers.gclid`.

## First run in about 30 minutes

- Submit a test lead on your page and confirm the row has click ids, consent and a lead id.
- Export it to a CSV with the upload columns, `lint` it, then `build` to read the request.
- Run `upload` without `--send` and read the output for errors, field warnings and the consent summary.
- Run `upload --send --confirm <checksum>`, then `status --last` after a few minutes.
- Find the conversion in the Ads UI the next day.

## The legacy uploader

`gads.py offline-upload` sends `uploadClickConversions` through the Google Ads API, for projects Google still allows on
that path. It follows the same write rules as `mutate` and `conversions.py upload`:

```
python3 skills/google-ads/scripts/gads.py offline-upload 1234567890 --leads-file leads.json --country-code 44
python3 skills/google-ads/scripts/gads.py offline-upload 1234567890 --leads-file leads.json --country-code 44 --apply --confirm <checksum>
```

- Input is a JSON array of objects with `conversion_action_id` (numeric), `conversion_date_time` in Google's format
  with its UTC offset (`2026-11-20 14:30:00-08:00`, https://developers.google.com/google-ads/api/reference/rpc/v26/ClickConversion),
  any of `gclid`, `gbraid`, `wbraid`, `email`, `phone`, and optionally `value` with `currency`, `order_id`,
  `consent_ad_user_data`, `consent_ad_personalization`. A repeated key is an error.
- Money, phone numbers and consent follow the same rules as above: no default value or currency, phones converted
  only with a country code, ad user data `DENIED` rows dropped and counted, `--default-consent` per signal.
- Every click id in a row is sent.
- At most 2,000 rows: Google accepts 2,000 click conversions per request
  (https://developers.google.com/google-ads/api/docs/best-practices/quotas), and this command does not split files.
- The checksum covers what is sent after hashing and conversion, so changing `--country-code` or the consent default
  between the dry run and the apply changes it.
- Google requires partial failure on this call. The tool reads Google's answer row by row: when some rows fail, it
  lists them, reports submitted, succeeded and failed counts, and exits 6. On the dry run, any failed row stops the
  upload before anything is recorded.
