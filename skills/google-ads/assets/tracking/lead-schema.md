# Lead record for offline conversion import

What a CRM or lead table must store so that `scripts/conversions.py` can send closed deals back to Google Ads.
Field names and rules follow the Data Manager API events guide
(https://developers.google.com/data-manager/api/devguides/events/google-ads/offline/send-events) and the
formatting rules (https://developers.google.com/data-manager/api/devguides/concepts/formatting).
Click-id retention windows come from https://support.google.com/google-ads/answer/15081888 and should be verified at
upload time.

Capture everything at form submit. A click id that was not stored with the lead cannot be recovered later.

## Columns stored per lead

| Column | Type | Source | Why |
| --- | --- | --- | --- |
| `lead_id` | string, unique, never reused | your system | Becomes the on-page `transaction_id` and the base of the upload `transaction_id`. |
| `captured_at` | RFC 3339 timestamp with offset | server clock at submit | Anchors the click window and the order of events. |
| `gclid` | string | hidden form field | Preferred click id. |
| `gbraid` | string | hidden form field | iOS app-to-web clicks. Only one click id is sent per row (GCLID, then WBRAID, then GBRAID). |
| `wbraid` | string | hidden form field | iOS web-to-app clicks. |
| `click_captured_at` | RFC 3339 timestamp | click-id cookie | When the click landed. A conversion cannot precede its click. |
| `landing_page_url` | string | `location.href` at submit | Debugging and campaign analysis. |
| `consent_ad_user_data` | `GRANTED`, `DENIED`, `UNSPECIFIED` | consent state at submit | Sent per event. `DENIED` rows are dropped by `conversions.py`. Required for EEA and UK users. |
| `consent_ad_personalization` | `GRANTED`, `DENIED`, `UNSPECIFIED` | consent state at submit | Sent per event. |
| `email` | string | form | Raw value stored encrypted at rest; normalised and hashed at send time. |
| `phone` | string | form | Same. Converted to E.164 at send time. |
| `first_name`, `last_name`, `postal_code`, `country` | strings | form | An address identifier needs all four. `country` is a two-letter region code; postal code and country are not hashed. |
| `stage` | string | CRM | `lead`, `qualified`, `closed_won` or your own. |
| `stage_changed_at` | RFC 3339 timestamp | CRM | Becomes `event_time` for that stage. |
| `value` | number, currency units (not micros) | CRM | Becomes `conversion_value`. |
| `currency` | ISO 4217 code | CRM | Required whenever `value` is set. |

## Upload row

One row per stage change, in the CSV or JSON Lines that `conversions.py` reads:

| Upload column | Built from |
| --- | --- |
| `event_time` | `stage_changed_at` |
| `transaction_id` | `lead_id` plus the stage, for example `L-1042:closed_won`. Stable, so a resend is safe. |
| `gclid` / `gbraid` / `wbraid` | the click ids above |
| `email`, `phone`, `first_name`, `last_name`, `postal_code`, `country` | the raw identifiers (hashed by the tool) |
| `conversion_value`, `currency` | `value`, `currency` |
| `consent_ad_user_data`, `consent_ad_personalization` | the consent columns |

Hashing rule used by the tool: trim and lowercase, then SHA-256 as lowercase hex. Gmail and Googlemail addresses lose
dots and any `+tag` in the local part first. Phone numbers are E.164 before hashing.

## Rules of thumb

- Store the consent state with the lead, not only in the browser. Do not default unknown consent to `GRANTED`.
- Keep raw identifiers only as long as the upload window needs them and your privacy policy allows.
- Upload at least daily. For a long sales cycle, upload an earlier stage (qualified) so bidding learns sooner.
- Retractions are not supported by the Data Manager API (unconfirmed for new Ads API adopters); see
  `references/offline-conversions.md`.
