# Google Ads API Access and Rate Limits

Two topics: how to get access to the Google Ads API (and Search Console and GA4 with the same login), and how this skill stays inside Google's limits.

## Part 1: Getting access

Access belongs to the **Google Cloud project that owns your OAuth client**. Developer tokens were sunset on 2026-09-09: sending one is optional and ignored, and Google will reject them in a future major version. This tool does not require or send one. A manager (MCC) account is no longer required either; `login_customer_id` is only needed when you reach accounts through a manager account, and the header is sent only when it is set.

1. **Create a Google Cloud project** at https://console.cloud.google.com/.
2. **Enable the Google Ads API** (APIs & Services, Library). This gives Test access, which works on test accounts only. For `conversions.py` and `feedback.py` also enable the Data Manager API, and for `gsuite_telemetry.py` the Search Console API, Google Analytics Admin API and Google Analytics Data API:
   ```bash
   gcloud services enable \
     googleads.googleapis.com \
     datamanager.googleapis.com \
     searchconsole.googleapis.com \
     analyticsadmin.googleapis.com \
     analyticsdata.googleapis.com
   ```
3. **Set the OAuth consent screen to "In production"** (APIs & Services, OAuth consent screen). Refresh tokens issued while the app is in Testing status expire after 7 days.
4. **Create a Desktop OAuth client** (Credentials, Create credentials, OAuth client ID, Desktop app) and download the JSON.
5. **Authorize:**
   ```bash
   python3 scripts/gads.py auth --client-secret-file ~/Downloads/client_secret_XXX.json
   ```
   This opens a browser, receives the code on a loopback address (`127.0.0.1`, random port, PKCE), and writes `refresh_token` to `~/.google-ads.yaml` with mode 0600. It refuses a config path inside a Git work tree and never prints the token. By default it also requests the Search Console and GA4 read scopes and the Data Manager scope (`https://www.googleapis.com/auth/datamanager`, used by `scripts/conversions.py`), so one token serves all scripts; pass `--ads-only` to request Google Ads alone.
6. **Apply for Basic access** on the Google Ads API Overview page in Cloud Console: https://console.cloud.google.com/google/ads-apis/overview
7. **Verify:** `python3 scripts/gads.py doctor`.
8. Grant the same Google user access in Google Ads, in Search Console (Settings, Users and permissions) and in GA4 (Admin, Property access management, Viewer is enough).

### Access levels

| Level | Operations per day | How you get it |
| :--- | :--- | :--- |
| Test | Test accounts only | Enable the API |
| Explorer | 2,880 on production accounts | Lowest production level |
| Basic | 15,000 | Automated review within minutes, after brand verification of the Cloud project |
| Standard | Unlimited | Manual audit, about 10 business days |

Explorer blocks `KeywordPlanService`, `KeywordPlanIdeaService` and the other `KeywordPlan*` services, `AudienceInsightsService`, `ReachPlanService`, plus account creation and linking, user management and billing. **Keyword Planner needs Basic or Standard access; Explorer cannot use it.** When `gads.py keyword-planner` fails with a permission or authorization error it says so.

### Required Minimum Functionality

Required Minimum Functionality (RMF) applies to tools offered to third-party advertisers. Internal-only tools, used by your own team on your own or your clients' accounts, are exempt.

### Errors you may see

- `CLOUD_PROJECT_NOT_APPROVED_FOR_PRODUCTION` (API v25 and later): the Cloud project has no production access level. Apply for Basic on the Overview page above. Not retried.
- `CUSTOMER_NOT_ALLOWLISTED_FOR_THIS_FEATURE`: see offline uploads below. Not retried.
- `DEVELOPER_TOKEN_NOT_APPROVED`, `DEVELOPER_TOKEN_INVALID`: only older API versions return these; treated as non-retryable.

### Offline click uploads

Since 2026-06-15, `UploadClickConversions` fails with `NotAllowlistedError.CUSTOMER_NOT_ALLOWLISTED_FOR_THIS_FEATURE` for Cloud projects (or legacy tokens) that had no offline click upload activity between 2025-12-17 and 2026-06-15. Google directs new integrations to the Data Manager API. `gads.py offline-upload` still works for allowlisted projects. For the Data Manager path see `scripts/conversions.py` and [`offline-conversions.md`](offline-conversions.md).

## Part 2: Staying inside the limits

Google Ads applies several limits at once:

1. **Daily operation quota** by access level (see the table). Each `search` or `searchStream` request counts as one operation; next-page requests that use a valid page token do not count. A mutate request can hold up to 10,000 operations.
2. **Burst limits** (`RESOURCE_EXHAUSTED`, HTTP 429) per customer and per project.
3. **Service-specific throttles**, notably `KeywordPlanIdeaService` at roughly 1 request per second.

`scripts/gads.py` applies these patterns in its transport layer.

### API version

`gads.py` pins `DEFAULT_API_VERSION = "v26"` (released 2026-10-14). Use `--api-version` or `api_version` in the config to override it. Only when the pinned version answers 404 (it has been sunset) does the tool probe older versions, warn on stderr to update the pin, and cache the result for a day. An explicit version never falls back, and neither does a write: the dry run and the live run of `mutate` and `offline-upload` use exactly the version they resolved, and the dry run's record names it, so a plan validated on one version is never applied on another.

### Use searchStream

`googleAds:searchStream` returns the whole result set in one request, with no paging round trips. The audit shares and caches its queries for the run (about a dozen requests, one per resource, whatever the number of campaigns or ad groups), and a failing query only affects the checks that use it. See [`account-audit.md`](account-audit.md).

### Filter in GAQL

Push status filters into the query instead of fetching every removed row and filtering in Python. Note that fields used in `WHERE` for some views must also appear in `SELECT`:
```sql
SELECT campaign.id, campaign.name, ad_group.id, ad_group_criterion.keyword.text
FROM keyword_view
WHERE campaign.status = 'ENABLED'
  AND ad_group.status = 'ENABLED'
  AND ad_group_criterion.status = 'ENABLED'
  AND ad_group_criterion.negative = FALSE
```

### Batch mutations with temporary IDs

Create a budget, campaign, ad group and keywords in one `googleAds:mutate` request using temporary negative resource IDs (`customers/{CID}/campaignBudgets/-1`, `customers/{CID}/campaigns/-2`, `customers/{CID}/adGroups/-3`). The request is atomic: if one operation fails, none are applied. Google allows 10,000 operations per request (https://developers.google.com/google-ads/api/docs/best-practices/quotas); **this tool refuses a file with more than 5,000**, a self-imposed cap, and does not split it for you: split it into files you review one by one. See [`assets/atomic-campaign-build.example.json`](../assets/atomic-campaign-build.example.json).

### Batch Keyword Planner input

Do not call `keyword-planner` in a loop. Pass many keywords in one `generateKeywordHistoricalMetrics` request (`--mode metrics --keywords "kw1,kw2,kw3"`). The tool also keeps a persistent token bucket at about 0.75 requests per second in `$XDG_CACHE_HOME/google-ads-skill/rate_buckets.json` (default `~/.cache/google-ads-skill/`), shared across parallel agent processes. Each process reserves its slot under a file lock and waits after releasing it; on a platform without a file lock the tool says so on stderr.

### Classify errors before retrying

Retries follow Google's rules (https://developers.google.com/google-ads/api/docs/best-practices/error-types and https://developers.google.com/google-ads/api/docs/best-practices/quotas), at most 5 attempts with exponential backoff and jitter (5, 10, 20, 40 seconds plus up to 2 seconds of random delay, longer when Google sends a `retryDelay`).

- **Retry:** `TRANSIENT_ERROR`, `INTERNAL_ERROR`, `QuotaError.RESOURCE_TEMPORARILY_EXHAUSTED`, and HTTP 429 or 5xx responses that carry no other error code.
- **Never retry:** `QuotaError.RESOURCE_EXHAUSTED` without a retry delay or with one above 120 seconds (the daily operation limit is spent; the error says it resets after the daily reset, so wait for that). With a delay of 120 seconds or less it is a short burst limit and is retried after that delay. Also never retry authentication, permission, validation or policy errors (`USER_PERMISSION_DENIED`, `AUTHENTICATION_ERROR`, `QUERY_ERROR`, `UNRECOGNIZED_FIELD`, `POLICY_FINDING`, `IMMUTABLE_FIELD`, `CLOUD_PROJECT_NOT_APPROVED_FOR_PRODUCTION`, `CUSTOMER_NOT_ALLOWLISTED_FOR_THIS_FEATURE`, the `DEVELOPER_TOKEN_*` codes). Retrying a permanent error only burns quota.
- A 401 triggers one token refresh and one more attempt, nothing more.
- **Live writes are different.** The retries above apply to reads and to `validateOnly` calls. A live `mutate`, `offline-upload` or Data Manager send is made once: only a 401 (token refresh) and a retryable 429 are repeated, because in both cases Google refused the request before processing it. A 5xx, a timeout, a dropped connection or an unreadable answer is recorded as `unknown` (exit 7) and never retried, because the change may already have happened. A live write is never switched to another API version either; the version fallback below applies to reads only.
- Where Google sends `Retry-After` or a `retryDelay`, the tool waits at least that long (up to 120 seconds).

### Request IDs and the audit log

Every response's `request-id` header is kept. It appears in error output and in the audit log record of each `mutate` and `offline-upload`. Quote it when you contact Google support. The log schema and the propose-and-confirm flow for writes are in [`account-audit.md`](account-audit.md).
