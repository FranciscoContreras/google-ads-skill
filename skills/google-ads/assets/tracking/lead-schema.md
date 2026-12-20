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
| `gclid` | string | the page's attribution snapshot | Preferred click id. |
| `gbraid` | string | the page's attribution snapshot | Present when someone clicks an ad on the web and is sent to your iOS app. Only one click id is sent per row (GCLID, then WBRAID, then GBRAID). |
| `wbraid` | string | the page's attribution snapshot | Present when someone clicks an ad in an iOS app and is sent to your web page. |
| `click_captured_at` | RFC 3339 timestamp | the page's attribution snapshot | When the click landed. Kept from the first visit with the same click id. A conversion cannot precede its click. |
| `landing_page_url` | string | page origin and path, plus `utm_*`, `gclid`, `gbraid`, `wbraid` and `gad_source` only | Debugging and campaign analysis. Other query parameters and the fragment are not stored. |
| `consent_ad_user_data` | `GRANTED`, `DENIED`, `UNSPECIFIED` | consent state at submit | Sent per event. `DENIED` rows are dropped by `conversions.py`. Required for EEA and UK users. `UNSPECIFIED` means the visitor made no choice. |
| `consent_ad_personalization` | `GRANTED`, `DENIED`, `UNSPECIFIED` | consent state at submit | Sent per event. |
| `email` | string | form | Raw value stored encrypted at rest; normalised and hashed at send time. |
| `phone` | string | form | Same. Converted to E.164 at send time. |
| `first_name`, `last_name`, `postal_code`, `country` | strings | form | An address identifier needs all four. `country` is a two-letter region code; postal code and country are not hashed. |
| `dropped_fields` | list of field names | lead endpoint | Submitted values that were malformed or too long and were not stored, for example an oversized click id. They are dropped, never shortened into a different value. |
| `stage` | string | CRM | `lead`, `qualified`, `closed_won` or your own. |
| `stage_changed_at` | RFC 3339 timestamp | CRM | Becomes `event_time` for that stage. |
| `value` | number, currency units (not micros) | CRM | Becomes `conversion_value`. |
| `currency` | ISO 4217 code | CRM | Required whenever `value` is set. |

The `gbraid` and `wbraid` descriptions follow Google's upload guide
(https://developers.google.com/google-ads/api/docs/conversions/upload-offline). The page templates in this folder
take one attribution snapshot when the page loads and submit that, so a second tab with a different click cannot
change which click a lead carries. They write click-id cookies only after `ad_storage` consent; before that the
click id travels with the lead together with the two consent states above.

## Upload row

The columns above are what you store. The file `conversions.py` reads uses different names, one row per stage change, in CSV or JSON Lines. Its header row is exactly the one in [`../examples/leads.csv`](../examples/leads.csv):

```text
event_time,transaction_id,gclid,gbraid,wbraid,email,phone,first_name,last_name,postal_code,country,conversion_value,currency,consent_ad_user_data,consent_ad_personalization,event_source
```

Each upload column is built from the stored columns like this:

| Upload column | Built from |
| --- | --- |
| `event_time` | `stage_changed_at` |
| `transaction_id` | `lead_id` plus the stage, for example `L-1042:closed_won`. Stable, so each stage is one conversion. Sending the same id again restates that conversion's value, so it is not a safe retry (see `references/offline-conversions.md`). |
| `gclid` / `gbraid` / `wbraid` | the click ids above |
| `email`, `phone`, `first_name`, `last_name`, `postal_code`, `country` | the raw identifiers (hashed by the tool) |
| `conversion_value`, `currency` | `value`, `currency` |
| `consent_ad_user_data`, `consent_ad_personalization` | the consent columns |
| `event_source` | where the conversion happened: `WEB`, `APP`, `IN_STORE`, `PHONE`, `MESSAGE` or `OTHER`. A web form lead is `WEB`. Optional; `conversions.py upload --event-source` sets it for every row that leaves it empty. |

## Mapping for feedback.py

`scripts/feedback.py` reads an export of this table without any reshaping, through a mapping file you write once
(`feedback.py init --output feedback.toml` copies the template). For an export that uses the column names above, one
row per stage change, the whole file is:

```toml
version = 1

[accounts]
operating_account = "1234567890"
login_account = ""

[defaults]
phone_country_code = ""
consent = ""
event_source = "WEB"

[export]
path = "exports/leads.csv"
format = "csv"
shape = "history"

[columns]
lead_id = "lead_id"
stage = "stage"
stage_time = "stage_changed_at"
gclid = "gclid"
gbraid = "gbraid"
wbraid = "wbraid"
click_time = "click_captured_at"
email = "email"
phone = "phone"
first_name = "first_name"
last_name = "last_name"
postal_code = "postal_code"
country = "country"
value = "value"
currency = "currency"
consent_ad_user_data = "consent_ad_user_data"
consent_ad_personalization = "consent_ad_personalization"
event_source = ""

[stages.qualified]
match = ["qualified"]
conversion_action_id = "0000000000"
value = "none"

[stages.closed_won]
match = ["closed_won"]
conversion_action_id = "0000000000"
value = "column"
```

Put your own account in `operating_account`, and replace each `0000000000` with the id of a conversion action whose
source is "Website (Import from clicks)"; the tool refuses the placeholder. The upload `transaction_id` is `lead_id`, a colon and the stage key (`L-1042:closed_won`), so a stage key
is never renamed once something has been sent. Rows at the `lead` stage match no stage table and are counted as
unmapped, not sent. `references/conversion-feedback-loop.md` covers the rest of the file and the plan and send steps.

Normalisation used by the tool before SHA-256 (lowercase hex):

- Email: trim and lowercase. For `gmail.com` and `googlemail.com` addresses only, remove every dot before the `@`,
  and remove a `+` and everything after it up to the `@`. Other domains keep their dots and plus signs. This is the
  rule on Google's formatting guide (https://developers.google.com/data-manager/api/devguides/concepts/formatting)
  and the enhanced conversions for leads guide
  (https://developers.google.com/google-ads/api/docs/conversions/enhanced-conversions/leads).
- Phone: E.164. A number written with a leading `+` is used as written; a number without one is read only with a
  country code you supply (`--country-code`, `GOOGLE_ADS_PHONE_COUNTRY_CODE` or `phone_country_code`), only for the
  countries in the tool's table, and only when it has exactly one valid reading. Anything else is left out rather
  than guessed, because a wrong country prefix can match a different person.

## Rules of thumb

- Store the consent state with the lead, not only in the browser. Do not default unknown consent to `GRANTED`.
- Keep raw identifiers only as long as the upload window needs them and your privacy policy allows.
- Upload at least daily. For a long sales cycle, upload an earlier stage (qualified) so bidding learns sooner.
- Retractions are not supported by the Data Manager API (unconfirmed for new Ads API adopters); see
  `references/offline-conversions.md`.
